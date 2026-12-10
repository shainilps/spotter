from django.test import SimpleTestCase, TestCase

from fuel.models import Place
from fuel.places import PlaceError, parse_city_state, parse_coordinates, resolve_place
from fuel.states import state_code


class StateCodeTests(SimpleTestCase):
    def test_codes_and_names(self):
        self.assertEqual(state_code("IL"), "IL")
        self.assertEqual(state_code(" il "), "IL")
        self.assertEqual(state_code("Illinois"), "IL")
        self.assertEqual(state_code("new   york"), "NY")
        self.assertEqual(state_code("District of Columbia"), "DC")

    def test_not_a_state(self):
        self.assertIsNone(state_code("PR"))  # territories are out
        self.assertIsNone(state_code("Ontario"))
        self.assertIsNone(state_code(""))


class ParseTests(SimpleTestCase):
    def test_coordinates(self):
        self.assertEqual(parse_coordinates("41.88,-87.63"), (41.88, -87.63))
        self.assertEqual(parse_coordinates(" 61.2 , -149.9 "), (61.2, -149.9))  # Anchorage
        self.assertIsNone(parse_coordinates("Chicago, IL"))

    def test_coordinates_outside_us(self):
        with self.assertRaisesMessage(PlaceError, "latitude first"):
            parse_coordinates("-87.63,41.88")  # swapped
        with self.assertRaises(PlaceError):
            parse_coordinates("51.5,-0.12")  # London

    def test_city_state(self):
        self.assertEqual(parse_city_state("Chicago, IL"), ("Chicago", "IL"))
        self.assertEqual(parse_city_state("  Fort   Smith ,arkansas"), ("Fort Smith", "AR"))
        # Only the last comma splits off the state.
        self.assertEqual(parse_city_state("Washington, D.C. area, DC"), ("Washington, D.C. area", "DC"))

    def test_city_state_errors(self):
        for text, message in [
            ("Chicago", "Could not read"),
            (", IL", "Could not read"),
            ("Toronto, ON", "is not a US state"),
        ]:
            with self.subTest(text=text), self.assertRaisesMessage(PlaceError, message):
                parse_city_state(text)


class ResolvePlaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Place.objects.create(state="CO", name_key="canoncity", name="Cañon City city",
                             lat=38.44, lon=-105.22, area_sqmi=13.0, source="place")

    def test_city(self):
        place = resolve_place("Canon City, Colorado")
        self.assertEqual((place.label, place.lat, place.lon), ("Cañon City city, CO", 38.44, -105.22))
        self.assertEqual(place.query, "Canon City, Colorado")

    def test_coordinates_skip_the_database(self):
        with self.assertNumQueries(0):
            place = resolve_place("41.88,-87.63")
        self.assertEqual((place.lat, place.lon), (41.88, -87.63))

    def test_one_query_per_city(self):
        with self.assertNumQueries(1):
            resolve_place("Cañon City, CO")

    def test_unknown_city(self):
        with self.assertRaisesMessage(PlaceError, 'Could not find "Atlantis, CO"'):
            resolve_place("Atlantis, CO")
