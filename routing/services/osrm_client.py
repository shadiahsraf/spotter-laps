from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import requests

from routing.services.spatial_index import EARTH_RADIUS_MILES

OSRM_BASE_URL = 'https://router.project-osrm.org/route/v1/driving'
METERS_TO_MILES = 0.000621371192237334
_session = requests.Session()


class RoutingError(Exception):
    """Raised when the external routing provider fails or returns no route."""


@dataclass(frozen=True, slots=True)
class RouteData:
    total_miles: float
    duration_seconds: float
    points: list[tuple[float, float]]
    cumulative_miles: list[float]
    encoded_polyline: str


def decode_polyline6(encoded: str) -> list[tuple[float, float]]:
    """Decode an OSRM polyline6 string into a list of (lat, lon) tuples."""
    points: list[tuple[float, float]] = []
    index = 0
    lat = 0
    lon = 0
    length = len(encoded)

    while index < length:
        for is_lon in (False, True):
            shift = 0
            result = 0
            while True:
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if is_lon:
                lon += delta
            else:
                lat += delta
        points.append((lat / 1e6, lon / 1e6))

    return points


def _compute_cumulative_miles(
    points: list[tuple[float, float]],
    target_total_miles: float,
) -> list[float]:
    """Compute cumulative distance along `points` via vectorized NumPy, scaled to OSRM distance."""
    if len(points) < 2:
        return [0.0] * len(points)

    arr = np.radians(np.asarray(points, dtype=np.float64))
    lat1, lon1 = arr[:-1, 0], arr[:-1, 1]
    lat2, lon2 = arr[1:, 0], arr[1:, 1]

    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2.0) ** 2
    segs = 2.0 * EARTH_RADIUS_MILES * np.arcsin(np.minimum(1.0, np.sqrt(a)))

    raw_cum = np.concatenate(([0.0], np.cumsum(segs)))
    raw_total = float(raw_cum[-1])
    if raw_total > 0.0:
        raw_cum *= target_total_miles / raw_total
    return raw_cum.tolist()


def fetch_route(
    start_lat: float,
    start_lon: float,
    finish_lat: float,
    finish_lon: float,
    timeout: float = 10.0,
) -> RouteData:
    """Fetch driving route geometry and distance from OSRM in exactly 1 HTTP GET call."""
    url = f'{OSRM_BASE_URL}/{start_lon:.6f},{start_lat:.6f};{finish_lon:.6f},{finish_lat:.6f}'
    try:
        resp = _session.get(
            url,
            params={
                'overview': 'full',
                'geometries': 'polyline6',
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except requests.RequestException as exc:
        raise RoutingError(f'OSRM routing request failed: {exc}') from exc

    if payload.get('code') != 'Ok' or not payload.get('routes'):
        raise RoutingError(f"OSRM returned no valid route: {payload.get('message', payload.get('code'))}")

    route = payload['routes'][0]
    total_miles = float(route['distance']) * METERS_TO_MILES
    duration_seconds = float(route['duration'])
    encoded_polyline = route['geometry']

    points = decode_polyline6(encoded_polyline)
    if len(points) < 2:
        raise RoutingError('OSRM returned a degenerate route geometry.')

    cumulative_miles = _compute_cumulative_miles(points, total_miles)

    return RouteData(
        total_miles=total_miles,
        duration_seconds=duration_seconds,
        points=points,
        cumulative_miles=cumulative_miles,
        encoded_polyline=encoded_polyline,
    )
