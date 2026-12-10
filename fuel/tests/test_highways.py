from django.test import SimpleTestCase

from fuel.highways import parse_highways


class ParseHighwaysTests(SimpleTestCase):
    def test_csv_address(self):
        self.assertEqual(parse_highways("I-44, EXIT 283 & US-69"), ["I44", "US69"])

    def test_osrm_ref(self):
        self.assertEqual(parse_highways("I 30; US 70"), ["I30", "US70"])

    def test_letter_suffix_is_dropped(self):
        # Direction (I-81N) and branch (I-69E) both reduce to the base number.
        self.assertEqual(parse_highways("I-81N, EXIT 2W & I-81S, EXIT 3"), ["I81"])
        self.assertEqual(parse_highways("I-69E/US-77 & SR-107"), ["I69", "US77"])

    def test_state_routes_and_business_routes_ignored(self):
        self.assertEqual(parse_highways("SR-21 & FM-2812"), [])
        self.assertEqual(parse_highways("BUS-41"), [])
