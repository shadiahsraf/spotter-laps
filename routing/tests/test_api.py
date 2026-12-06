from unittest.mock import patch

import requests
from django.core.cache import cache
from django.test import Client, TestCase
from rest_framework.test import APIClient

from routing.models import CityCentroid, FuelStation
from routing.services.osrm_client import RouteData
from routing.services.spatial_index import station_index


def _build_mock_route(
    start_lat: float = 30.2672,
    start_lon: float = -97.7431,
    finish_lat: float = 32.7767,
    finish_lon: float = -96.7970,
    total_miles: float = 700.0,
    num_points: int = 600,
) -> RouteData:
    points = [
        (
            start_lat + (finish_lat - start_lat) * (i / (num_points - 1)),
            start_lon + (finish_lon - start_lon) * (i / (num_points - 1)),
        )
        for i in range(num_points)
    ]
    cumulative = [total_miles * (i / (num_points - 1)) for i in range(num_points)]
    return RouteData(
        total_miles=total_miles,
        duration_seconds=36000.0,
        points=points,
        cumulative_miles=cumulative,
        encoded_polyline='mock_polyline',
    )


class RouteAPIIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        CityCentroid.objects.create(
            city='Austin', state='TX', normalized_key='austin|TX',
            latitude=30.2672, longitude=-97.7431,
        )
        CityCentroid.objects.create(
            city='Dallas', state='TX', normalized_key='dallas|TX',
            latitude=32.7767, longitude=-96.7970,
        )
        # Place a midpoint fuel station right along the Austin -> Dallas line
        FuelStation.objects.create(
            opis_id=1001,
            name='MIDWAY TRUCK STOP',
            address='I-35 Exit 335',
            city='Waco',
            state='TX',
            rack_id=10,
            retail_price='2.89900',
            latitude=31.5220,
            longitude=-97.2700,
        )

    def setUp(self):
        cache.clear()
        station_index.reload()
        self.api = APIClient()

    def test_post_route_success_and_cache_hit(self):
        mock_route = _build_mock_route(total_miles=700.0, num_points=600)
        with patch('routing.views.fetch_route', return_value=mock_route) as mock_osrm:
            # Cold request
            r1 = self.api.post('/api/v1/route/', {'start': 'Austin, TX', 'finish': 'Dallas, TX'}, format='json')
            self.assertEqual(r1.status_code, 200)
            d1 = r1.json()
            self.assertEqual(d1['meta']['external_api_calls'], 1)
            self.assertFalse(d1['meta']['cache_hit'])
            self.assertEqual(d1['fuel_summary']['total_stops'], 1)
            self.assertEqual(d1['fuel_summary']['fuel_purchased_gallons'], 20.0)
            self.assertAlmostEqual(d1['fuel_summary']['fuel_purchased_en_route_usd'], 57.98, places=2)
            # GeoJSON LineString downsampled to <= 400 vertices
            coords = d1['route']['route_geojson']['features'][0]['geometry']['coordinates']
            self.assertLessEqual(len(coords), 400)
            self.assertIn('map_url', d1['route'])

            # Warm cached request
            r2 = self.api.post('/api/v1/route/', {'start': 'austin, tx', 'finish': 'dallas, tx'}, format='json')
            self.assertEqual(r2.status_code, 200)
            d2 = r2.json()
            self.assertEqual(d2['meta']['external_api_calls'], 0)
            self.assertTrue(d2['meta']['cache_hit'])

        mock_osrm.assert_called_once()

    def test_get_route_endpoint_works(self):
        mock_route = _build_mock_route(total_miles=200.0, num_points=50)
        with patch('routing.views.fetch_route', return_value=mock_route):
            r = self.api.get('/api/v1/route/?start=Austin,%20TX&finish=Dallas,%20TX')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['fuel_summary']['total_stops'], 0)

    def test_invalid_payload_returns_400(self):
        r = self.api.post('/api/v1/route/', {'start': '', 'finish': 'Dallas, TX'}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_outside_us_coordinates_return_400(self):
        r = self.api.post('/api/v1/route/', {'start': '51.5074,-0.1278', 'finish': 'Dallas, TX'}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_infeasible_route_returns_422(self):
        # 1200-mile route with only one midpoint station at ~600 miles (> 500mi gap)
        mock_route = _build_mock_route(total_miles=1200.0, num_points=100)
        with patch('routing.views.fetch_route', return_value=mock_route):
            r = self.api.post('/api/v1/route/', {'start': 'Austin, TX', 'finish': 'Dallas, TX'}, format='json')
        self.assertEqual(r.status_code, 422)

    def test_osrm_timeout_returns_504(self):
        with patch('routing.services.osrm_client._session.get', side_effect=requests.Timeout('Request timed out')):
            r = self.api.post('/api/v1/route/', {'start': 'Austin, TX', 'finish': 'Dallas, TX'}, format='json')
        self.assertEqual(r.status_code, 504)

    def test_osrm_error_returns_502(self):
        with patch('routing.services.osrm_client._session.get', side_effect=requests.ConnectionError('Connection refused')):
            r = self.api.post('/api/v1/route/', {'start': 'Austin, TX', 'finish': 'Dallas, TX'}, format='json')
        self.assertEqual(r.status_code, 502)

    def test_same_start_and_finish_short_circuits_without_osrm(self):
        with patch('routing.views.fetch_route') as mock_osrm:
            r = self.api.post('/api/v1/route/', {'start': 'Austin, TX', 'finish': 'Austin, TX'}, format='json')
        mock_osrm.assert_not_called()
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d['route']['total_miles'], 0.0)
        self.assertEqual(d['fuel_summary']['total_stops'], 0)
        self.assertEqual(d['fuel_summary']['estimated_full_trip_fuel_cost_usd'], 0.0)
        self.assertEqual(d['meta']['external_api_calls'], 0)

    def test_map_preview_endpoint_valid_and_404(self):
        mock_route = _build_mock_route(total_miles=200.0, num_points=50)
        with patch('routing.views.fetch_route', return_value=mock_route):
            r = self.api.post('/api/v1/route/', {'start': 'Austin, TX', 'finish': 'Dallas, TX'}, format='json')
        map_url = r.json()['route']['map_url']
        map_path = map_url.replace('http://testserver', '')

        client = Client()
        r_map = client.get(map_path)
        self.assertEqual(r_map.status_code, 200)
        self.assertIn('leaflet', r_map.content.decode('utf-8').lower())

        r_404 = client.get('/api/v1/routes/nonexistentkey123/map/')
        self.assertEqual(r_404.status_code, 404)
