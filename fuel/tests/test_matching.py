import math

import numpy as np
from django.test import SimpleTestCase

from fuel.geo import MILES_PER_DEG_LAT, haversine_miles
from fuel.matching import (
    BASE_RADIUS_MILES, NO_HIGHWAY_RADIUS_MILES, match_stations, resample, station_radii,
)
from fuel.routing import HighwayStretch, Route, parse_osrm_route
from fuel.stations import Station, StationIndex
from fuel.tests import osrm_fixtures, station_fixtures

LAT = 35.0
MILES_PER_DEG_LON = MILES_PER_DEG_LAT * math.cos(math.radians(LAT))  # ~56.6 at 35°N


def straight_route(stretches=((None, None, ("I40",)),), lon_from=-100.0, lon_to=-95.0, back_lat=None):
    """A route along latitude 35 from lon_from to lon_to (~283 mi), optionally coming back.

    stretches: (start_mile, end_mile, highways); None means "start" / "end of route".
    back_lat: if set, the route returns west along this latitude (passes towns twice).
    """
    lon = np.linspace(lon_from, lon_to, 600)
    lat = np.full_like(lon, LAT)
    if back_lat is not None:
        lat = np.concatenate([lat, [back_lat], np.full(600, back_lat)])
        lon = np.concatenate([lon, [lon_to], np.linspace(lon_to, lon_from, 600)])
    total = float(np.sum(haversine_miles(lat[:-1], lon[:-1], lat[1:], lon[1:])))
    parts = [HighwayStretch(a or 0.0, b if b is not None else total, tuple(h)) for a, b, h in stretches]
    return Route(distance_miles=total, duration_hours=total / 60, lat=lat, lon=lon, stretches=parts)


def station(opis_id, lat, lon, highways=("I40",), area=1.0):
    return Station(opis_id=opis_id, name=f"S{opis_id}", address="", city="", state="", price=3.5,
                   highways=tuple(highways), lat=lat, lon=lon, city_area_sqmi=area)


def north(miles):
    """Degrees of latitude for `miles` north of the route."""
    return miles / MILES_PER_DEG_LAT


def matched(route, stations):
    """{opis_id: MatchedStation} for convenience."""
    index = StationIndex(stations)
    return {index.stations[m.index].opis_id: m for m in match_stations(route, index)}


class ResampleTests(SimpleTestCase):
    def test_one_point_per_mile_ending_at_the_destination(self):
        route = straight_route()
        points = resample(route)
        self.assertEqual(points.miles[0], 0)
        self.assertAlmostEqual(points.miles[-1], route.distance_miles)
        steps = np.diff(points.miles)
        self.assertTrue(np.allclose(steps[:-1], 1.0))
        self.assertLessEqual(steps[-1], 1.0)
        self.assertAlmostEqual(points.lon[-1], -95.0)

    def test_highways_per_point_follow_the_stretches(self):
        route = straight_route(((None, 100, ("I40",)), (100, 100.5, ()), (100.5, None, ("US69",))))
        points = resample(route)
        self.assertEqual(points.highways[50], {"I40"})
        self.assertEqual(points.highways[100], {"I40"})  # end of a stretch belongs to it
        self.assertEqual(points.highways[101], {"US69"})
        self.assertEqual(points.highways[-1], {"US69"})


class StationRadiiTests(SimpleTestCase):
    def test_radius_grows_with_town_size_and_is_capped(self):
        index = StationIndex([
            station(1, LAT, -99, area=math.pi * 4),  # town radius 2 mi
            station(2, LAT, -99, area=50_000),  # absurd area: capped at 15
            station(3, LAT, -99, highways=(), area=600),  # no highway: fixed radius
        ])
        self.assertTrue(np.allclose(station_radii(index), [BASE_RADIUS_MILES + 2, BASE_RADIUS_MILES + 15,
                                                           NO_HIGHWAY_RADIUS_MILES]))


class MatchRuleTests(SimpleTestCase):
    def test_station_on_the_route_highway(self):
        m = matched(straight_route(), [station(1, LAT + north(1), -99.0)])
        self.assertIn(1, m)
        self.assertAlmostEqual(m[1].mile, MILES_PER_DEG_LON * 1.0, delta=1.0)  # 1° east of start
        self.assertAlmostEqual(m[1].off_route_miles, 1.0, delta=0.1)
        self.assertEqual(m[1].highway, "I40")

    def test_wrong_highway_is_dropped_even_when_close(self):
        # e.g. a station at an I-35 exit in a town the route crosses on I-40
        self.assertEqual(matched(straight_route(), [station(1, LAT + north(0.5), -98, ("I35",))]), {})

    def test_any_of_the_station_highways_can_match(self):
        m = matched(straight_route(), [station(1, LAT, -98, ("I35", "I40"))])
        self.assertEqual(m[1].highway, "I40")

    def test_too_far_for_a_small_town(self):
        # small town (radius ~0.6 mi) -> match radius ~3.6 mi; this one is 6 mi away
        self.assertEqual(matched(straight_route(), [station(1, LAT + north(6), -98)]), {})

    def test_big_city_gets_a_wider_radius(self):
        big = station(1, LAT + north(10), -97, area=600)  # town radius ~13.8 -> ~16.8 mi
        small = station(2, LAT + north(10), -96, area=1)
        m = matched(straight_route(), [big, small])
        self.assertEqual(set(m), {1})
        self.assertAlmostEqual(m[1].off_route_miles, 10, delta=0.1)

    def test_no_highway_in_address_uses_distance_only(self):
        close = station(1, LAT + north(2), -98, highways=())
        far = station(2, LAT + north(5), -97, highways=(), area=600)  # big town doesn't help
        m = matched(straight_route(), [close, far])
        self.assertEqual(set(m), {1})
        self.assertIsNone(m[1].highway)

    def test_highway_must_be_driven_near_the_town(self):
        # The route is on I-40 for the first 100 miles, then US-69. A station listed on I-40
        # near mile 170 is next to the route but not on the road the route uses there.
        route = straight_route(((None, 100, ("I40",)), (100, None, ("US69",))))
        lon_at_170 = -100 + 170 / MILES_PER_DEG_LON
        m = matched(route, [station(1, LAT, lon_at_170, ("I40",)), station(2, LAT, lon_at_170, ("US69",))])
        self.assertEqual(set(m), {2})

    def test_route_passing_a_town_twice_uses_the_closest_pass(self):
        # Out along 35.00, back along 35.06 (~4.1 mi north). Town at 35.05: 3.5 mi from the
        # outbound line, 0.7 mi from the return line.
        route = straight_route(back_lat=LAT + north(4.1))
        m = matched(route, [station(1, LAT + north(3.5), -98, area=math.pi * 4)])  # radius 5
        self.assertEqual(len(m), 1)
        self.assertGreater(m[1].mile, route.distance_miles / 2)  # on the way back
        self.assertAlmostEqual(m[1].off_route_miles, 0.6, delta=0.1)

    def test_route_without_highway_names_falls_back_to_distance(self):
        route = straight_route(((None, None, ()),))
        near = station(1, LAT + north(2), -98, ("I40",))
        wide = station(2, LAT + north(8), -97, ("I40",), area=600)  # would match with highways
        self.assertEqual(set(matched(route, [near, wide])), {1})

    def test_results_sorted_by_mile(self):
        stations = [station(i, LAT, lon) for i, lon in enumerate([-96, -99.5, -97, -98.2])]
        miles = [m.mile for m in matched(straight_route(), stations).values()]
        self.assertEqual(miles, sorted(miles))

    def test_empty_inputs(self):
        self.assertEqual(matched(straight_route(), []), {})


def brute_force(route: Route, index: StationIndex) -> dict[int, float]:
    """The same rule written the slow, obvious way: every station against every point,
    no grid. {station index: mile}."""
    points = resample(route)
    radii = station_radii(index)
    out = {}
    for i, s in enumerate(index.stations):
        d = haversine_miles(s.lat, s.lon, points.lat, points.lon)
        candidates = np.flatnonzero(d <= radii[i])
        if s.highways:
            candidates = np.array([p for p in candidates if set(s.highways) & points.highways[p]], dtype=int)
        if len(candidates):
            out[i] = float(points.miles[candidates[np.argmin(d[candidates])]])
    return out


class RealRouteTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.index = station_fixtures.load_index()  # snapshot of the real 6,451 stations

    def test_matches_the_brute_force_rule_exactly(self):
        for name in ("chicago_dallas", "nyc_la"):
            with self.subTest(name):
                route = parse_osrm_route(osrm_fixtures.load(name)["body"])
                fast = {m.index: m.mile for m in match_stations(route, self.index)}
                self.assertEqual(fast, brute_force(route, self.index))

    def test_sanity_on_real_routes(self):
        for name, low, high in [("chicago_dallas", 100, 170), ("nyc_la", 190, 300),
                                ("seattle_miami", 250, 400)]:
            with self.subTest(name):
                route = parse_osrm_route(osrm_fixtures.load(name)["body"])
                matches = match_stations(route, self.index)
                self.assertTrue(low <= len(matches) <= high, len(matches))
                radii = station_radii(self.index)
                for m in matches:
                    self.assertTrue(0 <= m.mile <= route.distance_miles + 1e-6)
                    self.assertLessEqual(m.off_route_miles, radii[m.index] + 1e-9)
                    if m.highway:
                        self.assertIn(m.highway, self.index.stations[m.index].highways)
                highway_share = sum(1 for m in matches if m.highway) / len(matches)
                self.assertGreater(highway_share, 0.85)
