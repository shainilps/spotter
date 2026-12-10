from django.test import SimpleTestCase

from fuel.gazetteer import COUNTY_SUBDIVISION, PLACE, Gazetteer, name_key


def place(usps, name, lat, lon, area=1.0, lsad="25", funcstat="A"):
    return {"USPS": usps, "NAME": name, "LSAD": lsad, "FUNCSTAT": funcstat,
            "INTPTLAT": str(lat), "INTPTLONG": str(lon), "ALAND_SQMI": str(area)}


def cousub(usps, name, lat, lon, area=10.0):
    return {"USPS": usps, "NAME": name, "FUNCSTAT": "A",
            "INTPTLAT": str(lat), "INTPTLONG": str(lon), "ALAND_SQMI": str(area)}


class NameKeyTests(SimpleTestCase):
    def test_normalization(self):
        self.assertEqual(name_key("Ft. Smith"), name_key("Fort Smith"))
        self.assertEqual(name_key("Mc Calla"), name_key("McCalla"))
        self.assertEqual(name_key("St Louis"), name_key("Saint Louis"))

    def test_accents_are_ignored(self):
        self.assertEqual(name_key("Cañon City"), name_key("Canon City"))
        self.assertEqual(name_key("Española"), "espanola")


class GazetteerTests(SimpleTestCase):
    def setUp(self):
        self.gazetteer = Gazetteer(
            place_rows=[
                place("OK", "Big Cabin town", 36.5, -95.2),
                place("OK", "Oklahoma City city", 35.4, -97.5, area=606.0),
                place("TX", "Town of Pecos city", 31.4, -103.5),
                place("ID", "Boise City city", 43.6, -116.2),
                place("NV", "Carson City", 39.1, -119.7, lsad="00"),
                place("TN", "Nashville-Davidson metropolitan government (balance)", 36.1, -86.7),
                place("OR", "Salem city", 44.9, -123.0, area=48.0),
                place("OR", "Salem CDP", 1.0, 1.0, area=2.0, funcstat="S"),
            ],
            cousub_rows=[
                cousub("NJ", "Mahwah township", 41.1, -74.1),
                cousub("OK", "Big Cabin CCD", 0.0, 0.0),  # must not beat the place
            ],
        )

    def test_simple_place(self):
        loc = self.gazetteer.lookup("Big Cabin", "OK")
        self.assertEqual((loc.lat, loc.lon, loc.source), (36.5, -95.2, PLACE))

    def test_names_containing_city(self):
        self.assertEqual(self.gazetteer.lookup("Oklahoma City", "OK").area_sqmi, 606.0)
        self.assertIsNotNone(self.gazetteer.lookup("Carson City", "NV"))
        self.assertIsNotNone(self.gazetteer.lookup("Boise", "ID"))

    def test_official_name_variants(self):
        self.assertIsNotNone(self.gazetteer.lookup("Pecos", "TX"))
        self.assertIsNotNone(self.gazetteer.lookup("Nashville", "TN"))

    def test_incorporated_place_preferred_over_cdp(self):
        self.assertEqual(self.gazetteer.lookup("Salem", "OR").area_sqmi, 48.0)

    def test_township_fallback(self):
        self.assertEqual(self.gazetteer.lookup("Mahwah", "NJ").source, COUNTY_SUBDIVISION)

    def test_unknown_city(self):
        self.assertIsNone(self.gazetteer.lookup("Nowhere", "OK"))

    def test_state_must_match(self):
        self.assertIsNone(self.gazetteer.lookup("Big Cabin", "TX"))


class GazetteerEntriesTests(SimpleTestCase):
    def test_entries_match_lookup_and_places_win(self):
        g = Gazetteer(
            place_rows=[place("NJ", "Mahwah village", 1.0, 1.0)],
            cousub_rows=[cousub("NJ", "Mahwah township", 2.0, 2.0), cousub("NJ", "Teaneck township", 3.0, 3.0)],
        )
        entries = g.entries()
        self.assertEqual(entries[("NJ", "mahwah")].source, PLACE)
        self.assertEqual(entries[("NJ", "teaneck")].source, COUNTY_SUBDIVISION)
        self.assertEqual(entries[("NJ", "teaneck")].name, "Teaneck township")
        for (state, key), location in entries.items():
            self.assertEqual(g.lookup(key, state), location)
