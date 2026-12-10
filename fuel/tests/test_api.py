from unittest import mock

import httpx
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from fuel.models import Place
from fuel.stations import StationIndex
from fuel.tests import osrm_fixtures, station_fixtures

URL = "/api/route/"


def place(state, key, name, lat, lon):
    return Place(state=state, name_key=key, name=name, lat=lat, lon=lon, area_sqmi=100.0, source="place")


class RouteApiTests(TestCase):
    """End to end through Django's test client; OSRM is replaced by saved responses."""

    @classmethod
    def setUpTestData(cls):
        Place.objects.bulk_create([
            place("IL", "chicago", "Chicago city", 41.837045, -87.684939),
            place("TX", "dallas", "Dallas city", 32.793333, -96.766513),
            place("HI", "honolulu", "Urban Honolulu CDP", 21.3, -157.8),
        ])

    def setUp(self):
        self.api = APIClient()
        # The test DB has no stations: use the snapshot of the real ones.
        patcher = mock.patch("fuel.views.get_station_index", return_value=self.stations)
        patcher.start()
        self.addCleanup(patcher.stop)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stations = station_fixtures.load_index()

    def use_osrm(self, name=None, *, handler=None):
        """Point the view at a mock OSRM; returns the list of requests it received."""
        seen = []
        fixture = osrm_fixtures.load(name) if name else None

        def record(request):
            seen.append(request)
            if handler:
                return handler(request)
            return httpx.Response(fixture["status"], json=fixture["body"])

        client = osrm_fixtures.mock_client(handler=record)
        patcher = mock.patch("fuel.views.routing_client", return_value=client)
        patcher.start()
        self.addCleanup(patcher.stop)
        return seen

    def test_get_and_post_give_the_same_result(self):
        self.use_osrm("chicago_dallas")
        body = {"start": "Chicago, IL", "finish": "Dallas, Texas"}
        got = self.api.get(URL, body)
        posted = self.api.post(URL, body, format="json")
        self.assertEqual(got.status_code, 200, got.content)
        self.assertEqual(posted.status_code, 200, posted.content)
        self.assertEqual(got.json(), posted.json())

    def test_response_shape(self):
        seen = self.use_osrm("chicago_dallas")
        data = self.api.post(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"}, format="json").json()

        self.assertEqual(len(seen), 1)  # one routing call per request
        self.assertIn("-87.684939,41.837045", str(seen[0].url))  # lon,lat order
        self.assertEqual(data["start"]["resolved"], "Chicago city, IL")
        self.assertEqual(data["finish"]["query"], "Dallas, TX")
        self.assertAlmostEqual(data["distance_miles"], 961.5, delta=0.1)
        self.assertEqual(data["vehicle"], {"range_miles": 500, "mpg": 10, "starts_with_full_tank": True})
        self.assertGreater(data["stations_on_route"], 100)

        stops = data["fuel_stops"]
        self.assertGreater(len(stops), 0)
        self.assertEqual(set(stops[0]), {"mile", "name", "address", "city", "state", "lat", "lon",
                                         "price_per_gallon", "gallons", "cost", "fuel_on_arrival_gallons"})
        self.assertEqual([s["mile"] for s in stops], sorted(s["mile"] for s in stops))
        # Starts full, arrives empty: buys the fuel for the miles beyond the first tank.
        self.assertAlmostEqual(data["total_gallons"], (961.5 - 500) / 10, delta=0.05)
        # The total is the sum of the per-stop costs (money as exact cents).
        self.assertEqual(Decimal(str(data["total_cost"])),
                         sum((Decimal(str(s["cost"])) for s in stops), Decimal("0")))

    def test_short_trip_costs_nothing(self):
        # A real 961-mile route, but pretend the tank holds 1,000 miles: no stops needed.
        self.use_osrm("chicago_dallas")
        with self.settings(VEHICLE_RANGE_MILES=1000):
            data = self.api.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"}).json()
        self.assertEqual((data["fuel_stops"], data["total_cost"], data["total_gallons"]), ([], 0, 0))

    def test_gap_longer_than_the_range_is_422(self):
        self.use_osrm("chicago_dallas")
        with mock.patch("fuel.views.get_station_index", return_value=StationIndex([])):
            response = self.api.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["gap"], {"from_mile": 0.0, "to_mile": 961.5})
        self.assertIn("No fuel station between mile 0 and mile 961", response.json()["error"])

    def test_coordinates_as_input(self):
        self.use_osrm("chicago_dallas")
        response = self.api.get(URL, {"start": "41.84,-87.68", "finish": "Dallas, TX"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["start"]["lat"], 41.84)

    def test_missing_field_is_400(self):
        seen = self.use_osrm("chicago_dallas")
        response = self.api.post(URL, {"start": "Chicago, IL"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("finish", response.json()["fields"])
        self.assertEqual(seen, [])  # bad input never reaches OSRM

    def test_unknown_place_is_400(self):
        seen = self.use_osrm("chicago_dallas")
        response = self.api.get(URL, {"start": "Atlantis, IL", "finish": "Dallas, TX"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Atlantis", response.json()["error"])
        self.assertEqual(seen, [])

    def test_no_road_route_is_422(self):
        self.use_osrm("honolulu_la")
        response = self.api.get(URL, {"start": "Honolulu, HI", "finish": "Dallas, TX"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("No driving route", response.json()["error"])

    def test_routing_down_is_502(self):
        def down(request):
            raise httpx.ConnectTimeout("down", request=request)

        self.use_osrm(handler=down)
        response = self.api.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"})
        self.assertEqual(response.status_code, 502)
        self.assertIn("timed out", response.json()["error"])
