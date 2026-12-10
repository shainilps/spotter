import random
from decimal import Decimal

import numpy as np
from django.test import SimpleTestCase, TestCase

from fuel.geo import haversine_miles
from fuel.models import FuelStation
from fuel.stations import CELL_DEG, Station, StationIndex, get_station_index


def station(opis_id, lat, lon, **extra):
    fields = dict(opis_id=opis_id, name=f"S{opis_id}", address="", city="", state="",
                  price=3.5, highways=(), lat=lat, lon=lon, city_area_sqmi=1.0)
    return Station(**(fields | extra))


class HaversineTests(SimpleTestCase):
    def test_known_distance(self):
        # Chicago -> Dallas is ~800 miles as the crow flies.
        self.assertAlmostEqual(float(haversine_miles(41.88, -87.63, 32.78, -96.80)), 802, delta=5)

    def test_one_degree_of_latitude(self):
        self.assertAlmostEqual(float(haversine_miles(40, -100, 41, -100)), 69.1, delta=0.1)


class StationIndexTests(SimpleTestCase):
    def test_never_misses_a_station_inside_the_radius(self):
        # Compare against checking every station, across the US (incl. Alaska, where a degree
        # of longitude is only ~30 miles) and with points sitting exactly on cell edges.
        rng = random.Random(42)
        points = [(rng.uniform(24, 49), rng.uniform(-125, -67)) for _ in range(3000)]
        points += [(rng.uniform(55, 71), rng.uniform(-165, -141)) for _ in range(500)]
        points += [(k * CELL_DEG, -(k + 300) * CELL_DEG) for k in range(200, 300)]
        index = StationIndex([station(i, lat, lon) for i, (lat, lon) in enumerate(points)])

        queries = rng.sample(points, 200)
        queries += [(rng.uniform(24, 71), rng.uniform(-165, -67)) for _ in range(200)]
        for lat, lon in queries:
            for radius in (2, 10, 25, 60):
                expected = set(np.flatnonzero(haversine_miles(lat, lon, index.lat, index.lon) <= radius))
                got = set(index.candidates(lat, lon, radius).tolist())
                self.assertLessEqual(expected, got, f"missed stations near {lat}, {lon} r={radius}")

    def test_far_away_cells_are_not_returned(self):
        index = StationIndex([station(1, 35.0, -97.0), station(2, 40.0, -97.0)])
        self.assertEqual(index.candidates(35.01, -97.01, 10).tolist(), [0])

    def test_empty_index(self):
        index = StationIndex([])
        self.assertEqual(len(index), 0)
        self.assertEqual(index.candidates(35.0, -97.0, 10).size, 0)

    def test_arrays_line_up_with_stations(self):
        index = StationIndex([station(7, 36.5, -95.2, price=3.0), station(9, 32.9, -112.7, price=3.8)])
        self.assertEqual(index.stations[1].opis_id, 9)
        self.assertEqual((index.lat[1], index.lon[1], index.price[1]), (32.9, -112.7, 3.8))


class GetStationIndexTests(TestCase):
    def setUp(self):
        get_station_index.cache_clear()
        self.addCleanup(get_station_index.cache_clear)
        common = dict(name="X", address="I-44, EXIT 283", city="Big Cabin", state="OK")
        FuelStation.objects.create(opis_id=7, price=Decimal("3.00733333"), highways=["I44", "US69"],
                                   lat=36.5, lon=-95.2, city_area_sqmi=1.2, **common)
        FuelStation.objects.create(opis_id=50, price=Decimal("3.5"), **common)  # not located

    def test_loads_only_located_stations(self):
        index = get_station_index()
        self.assertEqual(len(index), 1)
        s = index.stations[0]
        self.assertEqual((s.opis_id, s.highways, s.lat, s.lon, s.city_area_sqmi),
                         (7, ("I44", "US69"), 36.5, -95.2, 1.2))
        self.assertAlmostEqual(s.price, 3.00733333)

    def test_loaded_once(self):
        self.assertIs(get_station_index(), get_station_index())
