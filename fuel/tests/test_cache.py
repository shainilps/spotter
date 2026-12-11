import tempfile
import zipfile
from io import StringIO
from pathlib import Path
from unittest import mock

import httpx
import numpy as np
from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from fuel.caching import data_version, new_data_version, plan_key, route_key
from fuel.models import Place
from fuel.routing import parse_osrm_route, route_from_cache, route_to_cache
from fuel.tests import osrm_fixtures, station_fixtures

URL = "/api/route/"
CHICAGO_DALLAS = {"start": "Chicago, IL", "finish": "Dallas, TX"}


class RouteCacheFormTests(SimpleTestCase):
    def test_round_trip_keeps_everything_matching_needs(self):
        route = parse_osrm_route(osrm_fixtures.load("chicago_dallas")["body"])
        back = route_from_cache(route_to_cache(route))
        self.assertEqual(back.distance_miles, route.distance_miles)
        self.assertEqual(back.stretches, route.stretches)
        self.assertTrue(np.array_equal(back.lat, route.lat))
        self.assertTrue(np.array_equal(back.lon, route.lon))
        self.assertEqual(back.geometry, route.geometry)


class CacheKeyTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_keys_round_coordinates_to_about_a_metre(self):
        self.assertEqual(route_key((41.8370451, -87.6849391), (32.79, -96.77)),
                         route_key((41.837045, -87.684939), (32.79, -96.77)))
        self.assertNotEqual(route_key((41.83704, -87.68494), (32.79, -96.77)),
                            route_key((41.83714, -87.68494), (32.79, -96.77)))

    def test_plan_key_changes_with_vehicle_and_data_version(self):
        a, b = (41.84, -87.68), (32.79, -96.77)
        first = plan_key(a, b)
        self.assertEqual(plan_key(a, b), first)
        with self.settings(VEHICLE_MPG=8):
            self.assertNotEqual(plan_key(a, b), first)
        new_data_version()
        self.assertNotEqual(plan_key(a, b), first)

    def test_lost_data_version_never_reuses_old_plans(self):
        before = data_version()
        cache.clear()  # e.g. evicted
        self.assertNotEqual(data_version(), before)


class CachedApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Place.objects.bulk_create([
            Place(state="IL", name_key="chicago", name="Chicago city", lat=41.837045, lon=-87.684939,
                  area_sqmi=227, source="place"),
            Place(state="TX", name_key="dallas", name="Dallas city", lat=32.793333, lon=-96.766513,
                  area_sqmi=340, source="place"),
        ])

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stations = station_fixtures.load_index()

    def setUp(self):
        cache.clear()
        self.api = APIClient()
        self.osrm_calls = []
        self.osrm_down = False
        fixture = osrm_fixtures.load("chicago_dallas")

        def handler(request):
            self.osrm_calls.append(request)
            if self.osrm_down:
                raise httpx.ConnectTimeout("down", request=request)
            return httpx.Response(200, json=fixture["body"])

        for target, value in [("fuel.views.routing_client", osrm_fixtures.mock_client(handler=handler)),
                              ("fuel.views.get_station_index", self.stations)]:
            patcher = mock.patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def get(self, params=CHICAGO_DALLAS):
        return self.api.get(URL, params)

    def test_second_request_is_a_plan_hit_with_no_routing_call(self):
        first, second = self.get(), self.get()
        self.assertEqual((first["X-Cache"], second["X-Cache"]), ("miss", "plan-hit"))
        self.assertEqual(len(self.osrm_calls), 1)
        self.assertEqual(first.json(), second.json())

    def test_same_place_typed_differently_shares_the_entry(self):
        self.get()
        other = self.get({"start": "chicago, illinois", "finish": "Dallas, Texas, USA"})
        self.assertEqual(other["X-Cache"], "plan-hit")
        self.assertEqual(len(self.osrm_calls), 1)
        self.assertEqual(other.json()["start"]["query"], "chicago, illinois")
        self.assertIn("start=chicago%2C+illinois", other.json()["map_url"])

    def test_opening_the_map_costs_no_routing_call(self):
        data = self.get().json()
        map_query = data["map_url"].split("?", 1)[1]
        again = self.api.get(URL + "?" + map_query)
        self.assertEqual(again["X-Cache"], "plan-hit")
        self.assertEqual(len(self.osrm_calls), 1)

    def test_new_prices_reuse_the_cached_route(self):
        first = self.get().json()
        new_data_version()  # what import_data does
        again = self.get()
        self.assertEqual(again["X-Cache"], "route-hit")
        self.assertEqual(len(self.osrm_calls), 1)
        self.assertEqual(again.json()["total_cost"], first["total_cost"])

    def test_different_vehicle_recomputes_from_the_cached_route(self):
        normal = self.get().json()
        with self.settings(VEHICLE_RANGE_MILES=400):
            smaller = self.get()
        self.assertEqual(smaller["X-Cache"], "route-hit")
        self.assertEqual(len(self.osrm_calls), 1)
        self.assertGreater(smaller.json()["total_gallons"], normal["total_gallons"])

    def test_each_penalty_has_its_own_plan_but_shares_the_route(self):
        self.get()
        penalized = self.get({**CHICAGO_DALLAS, "stop_penalty": "20"})
        self.assertEqual(penalized["X-Cache"], "route-hit")
        self.assertEqual(self.get({**CHICAGO_DALLAS, "stop_penalty": "20.00"})["X-Cache"], "plan-hit")
        self.assertEqual(self.get()["X-Cache"], "plan-hit")
        self.assertEqual(len(self.osrm_calls), 1)

    def test_failures_are_not_cached(self):
        self.osrm_down = True
        self.assertEqual(self.get().status_code, 502)
        self.osrm_down = False
        response = self.get()
        self.assertEqual((response.status_code, response["X-Cache"]), (200, "miss"))
        self.assertEqual(len(self.osrm_calls), 2)


class ImportInvalidatesPlansTests(TestCase):
    def test_import_data_sets_a_new_data_version(self):
        cache.clear()
        before = data_version()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "prices.csv").write_text(
                "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"
                '7,STOP,"I-44, EXIT 283",Big Cabin,OK,307,3.00\n'
            )
            paths = {}
            for name, header in [("places", "USPS|NAME|LSAD|FUNCSTAT|ALAND_SQMI|INTPTLAT|INTPTLONG"),
                                 ("cousubs", "USPS|NAME|FUNCSTAT|ALAND_SQMI|INTPTLAT|INTPTLONG")]:
                paths[name] = folder / f"{name}.zip"
                with zipfile.ZipFile(paths[name], "w") as z:
                    z.writestr(f"{name}.txt", header + "\n")
            call_command("import_data", csv=folder / "prices.csv", stdout=StringIO(), **paths)
        self.assertNotEqual(data_version(), before)
