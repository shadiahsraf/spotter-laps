from django.test import SimpleTestCase

from routing.services.corridor import CorridorCandidate
from routing.services.optimizer import RouteInfeasibleError, optimize_fuel_stops
from routing.services.spatial_index import StationRecord


def _make_station(opis_id: int, name: str, price: float) -> StationRecord:
    return StationRecord(
        opis_id=opis_id,
        name=name,
        address=f'Exit {opis_id}',
        city='TestCity',
        state='TX',
        retail_price=price,
        latitude=30.0,
        longitude=-97.0,
    )


class OptimizerTests(SimpleTestCase):
    def test_short_trip_under_500_miles_requires_zero_stops(self):
        cands = [CorridorCandidate(_make_station(1, 'Stop A', 3.10), mile_marker=100.0, detour_miles=1.0)]
        res = optimize_fuel_stops(cands, total_miles=250.0)
        self.assertEqual(len(res.stops), 0)
        self.assertEqual(res.fuel_purchased_en_route_usd, 0.0)
        self.assertEqual(res.fuel_purchased_gallons, 0.0)
        self.assertEqual(res.total_trip_gallons_consumed, 25.0)

    def test_exact_500_mile_boundary_requires_zero_stops(self):
        res = optimize_fuel_stops([], total_miles=500.0)
        self.assertEqual(len(res.stops), 0)
        self.assertEqual(res.fuel_purchased_en_route_usd, 0.0)
        self.assertEqual(res.total_trip_gallons_consumed, 50.0)

    def test_500_point_1_mile_boundary_requires_stop(self):
        cands = [CorridorCandidate(_make_station(1, 'Boundary Stop', 3.00), mile_marker=250.0, detour_miles=0.5)]
        res = optimize_fuel_stops(cands, total_miles=500.1)
        self.assertEqual(len(res.stops), 1)
        self.assertAlmostEqual(res.fuel_purchased_gallons, 0.01, places=2)
        self.assertAlmostEqual(res.fuel_purchased_en_route_usd, 0.03, places=2)

    def test_carry_over_beats_naive_zero_arrival(self):
        # Cheap station at 100 ($2.50), expensive at 450 ($4.50), finish at 800.
        # Optimal: buy 10 gal at 100 (fill to 50 gal), carry 15 gal to 450, buy 20 gal at 450 = $115.00.
        # Naive 0-arrival-fuel would buy 0 at 100 and 30 gal at 450 = $135.00.
        cands = [
            CorridorCandidate(_make_station(1, 'Cheap', 2.50), mile_marker=100.0, detour_miles=0.0),
            CorridorCandidate(_make_station(2, 'Expensive', 4.50), mile_marker=450.0, detour_miles=0.0),
        ]
        res = optimize_fuel_stops(cands, total_miles=800.0)
        self.assertEqual(len(res.stops), 2)
        self.assertEqual(res.fuel_purchased_en_route_usd, 115.0)
        self.assertEqual(res.stops[0].fuel_on_departure_gal, 50.0)
        self.assertEqual(res.stops[1].fuel_on_arrival_gal, 15.0)
        self.assertEqual(res.stops[1].gallons_purchased, 20.0)

    def test_pass_through_expensive_station_is_skipped(self):
        # Expensive at 100 ($4.50), cheaper at 200 ($2.50), finish at 600.
        cands = [
            CorridorCandidate(_make_station(1, 'Expensive', 4.50), mile_marker=100.0, detour_miles=0.0),
            CorridorCandidate(_make_station(2, 'Cheap', 2.50), mile_marker=200.0, detour_miles=0.0),
        ]
        res = optimize_fuel_stops(cands, total_miles=600.0)
        self.assertEqual(len(res.stops), 1)
        self.assertEqual(res.stops[0].station.name, 'Cheap')
        self.assertEqual(res.fuel_purchased_gallons, 10.0)
        self.assertEqual(res.fuel_purchased_en_route_usd, 25.0)

    def test_infeasible_gap_raises_route_infeasible_error(self):
        cands = [
            CorridorCandidate(_make_station(1, 'Early Stop', 3.00), mile_marker=100.0, detour_miles=0.0),
            CorridorCandidate(_make_station(2, 'Too Far', 3.00), mile_marker=650.0, detour_miles=0.0),
        ]
        with self.assertRaises(RouteInfeasibleError) as ctx:
            optimize_fuel_stops(cands, total_miles=700.0)
        self.assertEqual(ctx.exception.gap_start_mile, 100.0)
        self.assertEqual(ctx.exception.gap_end_mile, 650.0)

    def test_dust_purchase_under_threshold_is_filtered(self):
        # 500.000005 miles needs 5e-7 gal (< 1e-5 threshold) after 50 gal tank
        cands = [CorridorCandidate(_make_station(1, 'Stop', 3.00), mile_marker=250.0, detour_miles=0.0)]
        res = optimize_fuel_stops(cands, total_miles=500.000005)
        self.assertEqual(len(res.stops), 0)
