import httpx
from django.test import SimpleTestCase

from fuel.routing import (
    NoRouteFound, RoutingUnavailable, decode_polyline, fetch_route, parse_osrm_route, route_url,
)
from fuel.tests import osrm_fixtures

CHICAGO, DALLAS = (41.84, -87.68), (32.79, -96.77)


class DecodePolylineTests(SimpleTestCase):
    def test_google_reference_example(self):
        # The example from Google's polyline format documentation (precision 5).
        self.assertEqual(
            decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@", precision=5),
            [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)],
        )

    def test_empty(self):
        self.assertEqual(decode_polyline(""), [])


class RouteUrlTests(SimpleTestCase):
    def test_longitude_comes_first(self):
        self.assertEqual(
            route_url("https://osrm.test", CHICAGO, DALLAS),
            "https://osrm.test/route/v1/driving/-87.680000,41.840000;-96.770000,32.790000",
        )


class ParseOsrmRouteTests(SimpleTestCase):
    def test_real_routes(self):
        # (fixture, expected miles, highways that must appear on the route)
        for name, miles, expected in [
            ("chicago_dallas", 961, {"I57", "I55", "I40", "I30"}),
            ("nyc_la", 2810, {"I80", "I70", "I15"}),
            ("seattle_miami", 3326, {"I90", "I84", "I80", "I75"}),
        ]:
            with self.subTest(name):
                route = parse_osrm_route(osrm_fixtures.load(name)["body"])
                self.assertAlmostEqual(route.distance_miles, miles, delta=1)
                self.assertEqual(len(route.lat), len(route.lon))
                self.assertGreater(len(route.lat), 1000)

                # Stretches are contiguous and cover the whole route.
                self.assertAlmostEqual(route.stretches[0].start_mile, 0)
                self.assertAlmostEqual(route.stretches[-1].end_mile, route.distance_miles, delta=0.5)
                for a, b in zip(route.stretches, route.stretches[1:]):
                    self.assertAlmostEqual(a.end_mile, b.start_mile, places=6)
                    self.assertNotEqual(a.highways, b.highways)  # equal neighbors are merged

                found = {h for s in route.stretches for h in s.highways}
                self.assertLessEqual(expected, found)
                on_highway = sum(s.end_mile - s.start_mile for s in route.stretches if s.highways)
                self.assertGreater(on_highway / route.distance_miles, 0.85)

    def test_route_starts_and_ends_at_the_places(self):
        route = parse_osrm_route(osrm_fixtures.load("chicago_dallas")["body"])
        self.assertAlmostEqual(route.lat[0], CHICAGO[0], delta=0.05)
        self.assertAlmostEqual(route.lon[-1], DALLAS[1], delta=0.05)

    def test_no_route(self):
        with self.assertRaises(NoRouteFound):
            parse_osrm_route(osrm_fixtures.load("honolulu_la")["body"])

    def test_other_error_codes(self):
        with self.assertRaises(RoutingUnavailable):
            parse_osrm_route({"code": "InvalidQuery", "message": "bad"})
        with self.assertRaises(RoutingUnavailable):
            parse_osrm_route({"code": "Ok", "routes": []})


class FetchRouteTests(SimpleTestCase):
    def fetch(self, client):
        return fetch_route(client, "https://osrm.test", CHICAGO, DALLAS)

    def test_success_and_request_shape(self):
        seen = []
        fixture = osrm_fixtures.load("chicago_dallas")

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=fixture["body"])

        route = self.fetch(osrm_fixtures.mock_client(handler=handler))
        self.assertAlmostEqual(route.distance_miles, 961, delta=1)
        self.assertEqual(len(seen), 1)  # exactly one external call
        params = dict(seen[0].url.params)
        self.assertEqual(params, {"overview": "full", "geometries": "polyline6", "steps": "true"})

    def test_no_route_is_http_400_with_json(self):
        with self.assertRaises(NoRouteFound):
            self.fetch(osrm_fixtures.mock_client("honolulu_la"))

    def test_failures_become_routing_unavailable(self):
        def timeout(request):
            raise httpx.ReadTimeout("slow", request=request)

        def refused(request):
            raise httpx.ConnectError("refused", request=request)

        cases = {
            "timeout": timeout,
            "connection refused": refused,
            "rate limited": lambda r: httpx.Response(429, text="Too Many Requests"),
            "html error page": lambda r: httpx.Response(502, text="<html>Bad Gateway</html>"),
        }
        for label, handler in cases.items():
            with self.subTest(label), self.assertRaises(RoutingUnavailable):
                self.fetch(osrm_fixtures.mock_client(handler=handler))
