from __future__ import annotations

from dataclasses import dataclass

from routing.services.corridor import CorridorCandidate
from routing.services.spatial_index import StationRecord

MAX_RANGE_MILES = 500.0
MPG = 10.0
TANK_CAPACITY_GALLONS = MAX_RANGE_MILES / MPG  # 50.0 gallons
_EPS = 1e-6
_MIN_PURCHASE_GALLONS = 1e-5

FUEL_ASSUMPTION_TEXT = (
    'Vehicle starts with a full 500-mile (50-gallon) tank at 10 MPG; '
    'stops reflect exact fuel purchased en route using optimal carry-over.'
)


class RouteInfeasibleError(Exception):
    """Raised when a gap along the route exceeds the vehicle's 500-mile range."""

    def __init__(self, gap_start_mile: float, gap_end_mile: float) -> None:
        self.gap_start_mile = gap_start_mile
        self.gap_end_mile = gap_end_mile
        gap = gap_end_mile - gap_start_mile
        super().__init__(
            f'Route is infeasible: no reachable fuel station between mile '
            f'{gap_start_mile:.1f} and mile {gap_end_mile:.1f} (gap {gap:.1f} mi > {MAX_RANGE_MILES:.0f} mi).'
        )


@dataclass(frozen=True, slots=True)
class FuelStop:
    station: StationRecord
    mile_marker: float
    detour_miles: float
    gallons_purchased: float
    price_per_gallon: float
    cost_usd: float
    fuel_on_arrival_gal: float
    fuel_on_departure_gal: float


@dataclass(frozen=True, slots=True)
class OptimizationResult:
    stops: list[FuelStop]
    fuel_purchased_en_route_usd: float
    fuel_purchased_gallons: float
    total_trip_gallons_consumed: float
    total_miles: float
    assumption: str = FUEL_ASSUMPTION_TEXT


def optimize_fuel_stops(
    candidates: list[CorridorCandidate],
    total_miles: float,
) -> OptimizationResult:
    """Compute the provably optimal sequence of fuel stops with carry-over fuel."""
    total_trip_gallons = round(total_miles / MPG, 4)

    if total_miles <= MAX_RANGE_MILES + _EPS:
        return OptimizationResult(
            stops=[],
            fuel_purchased_en_route_usd=0.0,
            fuel_purchased_gallons=0.0,
            total_trip_gallons_consumed=total_trip_gallons,
            total_miles=round(total_miles, 2),
        )

    if not candidates:
        raise RouteInfeasibleError(0.0, total_miles)

    ordered = sorted(candidates, key=lambda c: c.mile_marker)
    n = len(ordered)

    stops: list[FuelStop] = []
    current_mile = 0.0
    fuel_gal = TANK_CAPACITY_GALLONS

    for i, cand in enumerate(ordered):
        dist_to_station = cand.mile_marker - current_mile
        if dist_to_station < -_EPS:
            dist_to_station = 0.0

        fuel_needed_to_arrive = dist_to_station / MPG
        if fuel_needed_to_arrive > fuel_gal + _EPS:
            raise RouteInfeasibleError(current_mile, cand.mile_marker)

        fuel_gal = max(0.0, fuel_gal - fuel_needed_to_arrive)
        current_mile = cand.mile_marker
        fuel_on_arrival = fuel_gal

        # Find the first strictly cheaper station within MAX_RANGE_MILES ahead
        cheaper_mile: float | None = None
        for j in range(i + 1, n):
            ahead = ordered[j]
            if ahead.mile_marker - current_mile > MAX_RANGE_MILES + _EPS:
                break
            if ahead.station.retail_price < cand.station.retail_price - 1e-9:
                cheaper_mile = ahead.mile_marker
                break

        if cheaper_mile is not None:
            target_fuel = (cheaper_mile - current_mile) / MPG
        elif total_miles - current_mile <= MAX_RANGE_MILES + _EPS:
            target_fuel = (total_miles - current_mile) / MPG
        else:
            target_fuel = TANK_CAPACITY_GALLONS

        target_fuel = min(TANK_CAPACITY_GALLONS, max(0.0, target_fuel))
        buy_gal = max(0.0, target_fuel - fuel_gal)

        if buy_gal >= _MIN_PURCHASE_GALLONS:
            fuel_gal = min(TANK_CAPACITY_GALLONS, fuel_gal + buy_gal)
            cost = buy_gal * cand.station.retail_price
            stops.append(
                FuelStop(
                    station=cand.station,
                    mile_marker=round(current_mile, 2),
                    detour_miles=round(cand.detour_miles, 2),
                    gallons_purchased=round(buy_gal, 3),
                    price_per_gallon=round(cand.station.retail_price, 4),
                    cost_usd=round(cost, 2),
                    fuel_on_arrival_gal=round(fuel_on_arrival, 3),
                    fuel_on_departure_gal=round(fuel_gal, 3),
                )
            )

    # Verify we can reach the finish from the last station
    remaining_miles = total_miles - current_mile
    if remaining_miles / MPG > fuel_gal + _EPS:
        raise RouteInfeasibleError(current_mile, total_miles)

    total_cost = round(sum(s.cost_usd for s in stops), 2)
    total_gallons_bought = round(sum(s.gallons_purchased for s in stops), 3)

    return OptimizationResult(
        stops=stops,
        fuel_purchased_en_route_usd=total_cost,
        fuel_purchased_gallons=total_gallons_bought,
        total_trip_gallons_consumed=total_trip_gallons,
        total_miles=round(total_miles, 2),
    )
