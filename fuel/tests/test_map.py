from unittest import mock

from django.test import SimpleTestCase


class MapPageTests(SimpleTestCase):
    """Rendering the page must never plan or route."""

    def get(self, params=None):
        with mock.patch("fuel.views.routing_client") as client, \
             mock.patch("fuel.views.get_station_index") as stations:
            response = self.client.get("/map/", params or {})
        client.assert_not_called()
        stations.assert_not_called()
        return response

    def test_page_loads_leaflet_and_points_at_the_api(self):
        response = self.get({"start": "Chicago, IL", "finish": "Dallas, TX"})
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("https://unpkg.com/leaflet@1.9.4/dist/leaflet.js", html)
        self.assertIn('integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="', html)
        self.assertIn("OpenStreetMap", html)
        self.assertEqual(response.headers["Referrer-Policy"], "same-origin")
        self.assertIn('referrerPolicy: "strict-origin-when-cross-origin"', html)
        self.assertIn('<script id="api-url" type="application/json">"/api/route/"</script>', html)
        self.assertIn('<script id="places-url" type="application/json">"/api/places/"</script>', html)
        self.assertIn('value="Chicago, IL"', html)
        self.assertIn('map.on("click"', html)
        self.assertIn('id="stop-penalty"', html)

    def test_without_a_trip_it_is_just_the_form(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertIn('value=""', response.content.decode())

    def test_input_is_escaped(self):
        html = self.get({"start": '"><script>alert(1)</script>', "finish": "x"}).content.decode()
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&quot;&gt;&lt;script&gt;", html)

    def test_home_redirects_to_the_map(self):
        response = self.client.get("/")
        self.assertRedirects(response, "/map/", fetch_redirect_response=False)

    def test_home_redirect_keeps_the_trip(self):
        response = self.client.get("/", {"start": "New York, NY", "finish": "Los Angeles, CA"})
        self.assertRedirects(response, "/map/?start=New+York%2C+NY&finish=Los+Angeles%2C+CA",
                             fetch_redirect_response=False)
