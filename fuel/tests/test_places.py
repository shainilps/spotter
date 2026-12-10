from django.test import SimpleTestCase, TestCase

from fuel.models import Place
from fuel.places import PlaceError, parse_city_state, parse_coordinates, resolve_place, search_places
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

    def test_forgiving_input(self):
        for text, expected in [
            ("Dallas, TX,", ("Dallas", "TX")),  # trailing comma (e.g. copied with a link)
            (" Dallas , TX , ", ("Dallas", "TX")),
            ("Chicago, IL, USA", ("Chicago", "IL")),  # how map apps write it
            ("Chicago, Illinois, United States", ("Chicago", "IL")),
            ("Chicago IL USA", ("Chicago", "IL")),
            ("Chicago IL", ("Chicago", "IL")),  # no comma, 2-letter code
            ("New York NY", ("New York", "NY")),
            ("Columbus, OH", ("Columbus", "OH")),  # "us" inside a name is not a country
            ("Washington DC", ("Washington", "DC")),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_city_state(text), expected)

    def test_city_state_errors(self):
        for text, message in [
            ("Chicago", 'Add the state to "Chicago"'),
            ("Chicago,", 'Add the state to "Chicago"'),
            ("Kansas City Missouri", "Add the state"),  # full name needs the comma
            (", IL", "Add the city before the state"),
            ("Illinois", "Add the city before the state"),
            ("Toronto, ON", "is not a US state"),
            (" , ", "Enter a place"),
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

    def test_coordinates_get_a_nearby_name(self):
        Place.objects.bulk_create([
            Place(state="IL", name_key="joliet", name="Joliet city", lat=41.52, lon=-88.12,
                  area_sqmi=65.0, source="place"),
            Place(state="IL", name_key="prestonheights", name="Preston Heights CDP", lat=41.49,
                  lon=-88.07, area_sqmi=1.0, source="place"),
        ])
        with self.assertNumQueries(1):
            place = resolve_place("41.50,-88.08")
        self.assertEqual((place.lat, place.lon), (41.50, -88.08))  # the clicked point, not moved
        # The CDP is closer, but a real city within 10 more miles reads better.
        self.assertEqual(place.label, "41.5, -88.08 (near Joliet, IL)")

    def test_coordinates_far_from_any_place(self):
        self.assertEqual(resolve_place("41.88,-87.63").label, "41.88, -87.63")

    def test_one_query_per_city(self):
        with self.assertNumQueries(1):
            resolve_place("Cañon City, CO")

    def test_unknown_city(self):
        with self.assertRaisesMessage(PlaceError, 'Could not find "Atlantis, CO"'):
            resolve_place("Atlantis, CO")


class SearchPlacesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        def row(state, key, name, lat, lon, area):
            return Place(state=state, name_key=key, name=name, lat=lat, lon=lon, area_sqmi=area,
                         source="place")

        Place.objects.bulk_create([
            row("IL", "chicago", "Chicago city", 41.84, -87.68, 227),
            row("IL", "chicagoheights", "Chicago Heights city", 41.51, -87.64, 10),
            row("AK", "chicken", "Chicken CDP", 64.07, -141.94, 400),  # huge, but a CDP
            row("CA", "chico", "Chico city", 39.75, -121.83, 33),
            row("ID", "boisecity", "Boise City city", 43.6, -116.2, 85),  # one record, two names
            row("ID", "boise", "Boise City city", 43.6, -116.2, 85),
            row("TX", "dallas", "Dallas city", 32.79, -96.77, 340),
            row("GA", "dallas", "Dallas city", 33.92, -84.84, 7),
        ])

    def labels(self, q):
        return [r["label"] for r in search_places(q)]

    def test_cities_first_then_larger(self):
        self.assertEqual(self.labels("chic"),
                         ["Chicago city, IL", "Chico city, CA", "Chicago Heights city, IL", "Chicken CDP, AK"])

    def test_exact_name_first(self):
        self.assertEqual(self.labels("chicago")[0], "Chicago city, IL")

    def test_state_filter(self):
        self.assertEqual(self.labels("dallas, ga"), ["Dallas city, GA"])
        self.assertEqual(self.labels("dallas tx"), ["Dallas city, TX"])
        self.assertEqual(len(self.labels("dallas, t")), 2)  # unfinished state is ignored

    def test_one_suggestion_per_record_with_a_typeable_name(self):
        [result] = search_places("boise")
        self.assertEqual(result["query"], "Boise City, ID")

    def test_every_suggestion_resolves_to_itself(self):
        for q in ("chic", "boise", "dallas"):
            for result in search_places(q):
                place = resolve_place(result["query"])
                self.assertEqual((place.lat, place.lon), (result["lat"], result["lon"]), result)

    def test_too_short_or_empty(self):
        self.assertEqual(search_places("c"), [])
        self.assertEqual(search_places("  "), [])

    def test_endpoint(self):
        response = self.client.get("/api/places/", {"q": "chic"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0],
                         {"label": "Chicago city, IL", "query": "Chicago, IL", "lat": 41.84, "lon": -87.68})
