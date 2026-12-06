from __future__ import annotations

from routing.services.geocoding import GeoLocation
from routing.services.optimizer import FuelStop


def downsample_points(
    points: list[tuple[float, float]],
    max_points: int = 400,
) -> list[tuple[float, float]]:
    """Uniformly downsample (lat, lon) points to at most `max_points`, preserving endpoints."""
    n = len(points)
    if n <= max_points or max_points < 2:
        return points

    indices = [round(i * (n - 1) / (max_points - 1)) for i in range(max_points)]
    return [points[idx] for idx in indices]


def build_route_geojson(
    points: list[tuple[float, float]],
    start_loc: GeoLocation,
    finish_loc: GeoLocation,
    stops: list[FuelStop],
    max_line_points: int = 400,
) -> dict:
    """Build a compact GeoJSON FeatureCollection for the route LineString and key Point markers."""
    sampled = downsample_points(points, max_points=max_line_points)
    line_coords = [[round(lon, 5), round(lat, 5)] for lat, lon in sampled]

    features: list[dict] = [
        {
            'type': 'Feature',
            'properties': {
                'kind': 'route',
                'start': start_loc.resolved_label,
                'finish': finish_loc.resolved_label,
            },
            'geometry': {
                'type': 'LineString',
                'coordinates': line_coords,
            },
        },
        {
            'type': 'Feature',
            'properties': {
                'kind': 'start',
                'label': start_loc.resolved_label,
            },
            'geometry': {
                'type': 'Point',
                'coordinates': [round(start_loc.longitude, 5), round(start_loc.latitude, 5)],
            },
        },
        {
            'type': 'Feature',
            'properties': {
                'kind': 'finish',
                'label': finish_loc.resolved_label,
            },
            'geometry': {
                'type': 'Point',
                'coordinates': [round(finish_loc.longitude, 5), round(finish_loc.latitude, 5)],
            },
        },
    ]

    for idx, stop in enumerate(stops, start=1):
        features.append(
            {
                'type': 'Feature',
                'properties': {
                    'kind': 'fuel_stop',
                    'stop_number': idx,
                    'truckstop_name': stop.station.name,
                    'address': stop.station.address,
                    'city': stop.station.city,
                    'state': stop.station.state,
                    'retail_price': stop.price_per_gallon,
                    'gallons_purchased': stop.gallons_purchased,
                    'cost_usd': stop.cost_usd,
                    'mile_marker': stop.mile_marker,
                },
                'geometry': {
                    'type': 'Point',
                    'coordinates': [round(stop.station.longitude, 5), round(stop.station.latitude, 5)],
                },
            }
        )

    return {
        'type': 'FeatureCollection',
        'features': features,
    }
