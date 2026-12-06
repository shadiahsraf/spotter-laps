from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from routing.models import CityCentroid
from routing.services.geocoding import (
    LocationNotFoundError,
    OutsideUSBoundsError,
    geocode_location,
)


class GeocodingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        CityCentroid.objects.create(
            city='Austin',
            state='TX',
            normalized_key='austin|TX',
            latitude=30.2672,
            longitude=-97.7431,
        )
        CityCentroid.objects.create(
            city='St. Louis',
            state='MO',
            normalized_key='st. louis|MO',
            latitude=38.6270,
            longitude=-90.1994,
        )

    def setUp(self):
        cache.clear()

    def test_city_state_abbreviation_resolves_locally(self):
        with patch('routing.services.geocoding.requests.get') as mock_get:
            loc = geocode_location('Austin, TX')
        mock_get.assert_not_called()
        self.assertEqual(loc.source, 'local_db')
        self.assertEqual(loc.external_calls, 0)
        self.assertAlmostEqual(loc.latitude, 30.2672, places=4)

    def test_city_full_state_name_resolves_locally(self):
        with patch('routing.services.geocoding.requests.get') as mock_get:
            loc = geocode_location('austin, Texas')
        mock_get.assert_not_called()
        self.assertEqual(loc.source, 'local_db')
        self.assertEqual(loc.external_calls, 0)
        self.assertEqual(loc.resolved_label, 'Austin, TX')

    def test_city_punctuation_fuzzy_match_resolves_locally(self):
        with patch('routing.services.geocoding.requests.get') as mock_get:
            loc = geocode_location('St Louis, MO')
        mock_get.assert_not_called()
        self.assertEqual(loc.source, 'local_db')
        self.assertEqual(loc.external_calls, 0)

    def test_lat_lon_string_resolves_locally(self):
        with patch('routing.services.geocoding.requests.get') as mock_get:
            loc = geocode_location('30.2672, -97.7431')
        mock_get.assert_not_called()
        self.assertEqual(loc.source, 'coordinates')
        self.assertEqual(loc.external_calls, 0)
        self.assertAlmostEqual(loc.latitude, 30.2672, places=4)
        self.assertAlmostEqual(loc.longitude, -97.7431, places=4)

    def test_out_of_bounds_coordinates_raise_error(self):
        with self.assertRaises(OutsideUSBoundsError):
            geocode_location('19.4326, -99.1332')  # Mexico City

        with self.assertRaises(OutsideUSBoundsError):
            geocode_location('51.5074, -0.1278')  # London, UK

    def test_non_us_city_nominatim_result_rejected(self):
        class FakeResp:
            def raise_for_status(self):
                pass

            def json(self):
                return [{
                    'lat': '43.6532',
                    'lon': '-79.3832',
                    'display_name': 'Toronto, ON, Canada',
                    'address': {'country_code': 'ca'},
                }]

        with patch('routing.services.geocoding.requests.get', return_value=FakeResp()):
            with self.assertRaises(OutsideUSBoundsError):
                geocode_location('Toronto, ON')

    def test_empty_input_raises_not_found(self):
        with self.assertRaises(LocationNotFoundError):
            geocode_location('   ')
