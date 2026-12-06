from django.test import TestCase

from routing.models import FuelStation
from routing.services.spatial_index import SpatialIndex


class SpatialIndexTests(TestCase):
    def test_empty_db_does_not_lock_loaded_state(self):
        idx = SpatialIndex()
        idx.ensure_loaded()
        self.assertFalse(idx._loaded)
        self.assertEqual(idx.station_count, 0)
        self.assertEqual(idx.query_corridor([(30.2672, -97.7431)], radius_miles=15.0), [])

        # Simulate load_fuel_stations running after server startup
        FuelStation.objects.create(
            opis_id=9999,
            name='LATE LOADED STOP',
            address='I-35 Exit 1',
            city='Austin',
            state='TX',
            rack_id=1,
            retail_price='2.99900',
            latitude=30.2672,
            longitude=-97.7431,
        )

        res = idx.query_corridor([(30.2672, -97.7431)], radius_miles=15.0)
        self.assertTrue(idx._loaded)
        self.assertEqual(idx.station_count, 1)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].opis_id, 9999)
