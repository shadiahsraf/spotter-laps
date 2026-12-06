from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from routing.services.osrm_client import RouteData
from routing.services.spatial_index import (
    StationRecord,
    haversine_miles,
    latlon_to_ecef_miles,
    station_index,
)


@dataclass(frozen=True, slots=True)
class CorridorCandidate:
    station: StationRecord
    mile_marker: float
    detour_miles: float


def sample_route_points(
    points: list[tuple[float, float]],
    cumulative_miles: list[float],
    step_miles: float = 5.0,
) -> list[tuple[float, float, float]]:
    """Sample (lat, lon, mile_marker) along the route roughly every `step_miles`."""
    if not points:
        return []

    sampled: list[tuple[float, float, float]] = [(points[0][0], points[0][1], cumulative_miles[0])]
    last_mile = cumulative_miles[0]

    for i in range(1, len(points) - 1):
        m = cumulative_miles[i]
        if m - last_mile >= step_miles:
            sampled.append((points[i][0], points[i][1], m))
            last_mile = m

    if len(points) > 1:
        sampled.append((points[-1][0], points[-1][1], cumulative_miles[-1]))

    return sampled


def _query_samples(
    samples: list[tuple[float, float, float]],
    radius_miles: float,
) -> dict[int, tuple[float, float]]:
    """Return {station_idx: (min_detour_miles, mile_marker)} for all samples within `radius_miles`."""
    station_index.ensure_loaded()
    if station_index._tree is None or not samples:
        return {}

    coords = np.asarray([(s[0], s[1]) for s in samples], dtype=np.float64)
    query_ecef = latlon_to_ecef_miles(coords[:, 0], coords[:, 1])
    # Slightly pad chord radius by 0.5% to avoid missing boundary points
    neighbor_lists = station_index._tree.query_ball_point(query_ecef, r=radius_miles * 1.005)

    best_by_station: dict[int, tuple[float, float]] = {}
    stations = station_index._stations

    for sample_idx, st_indices in enumerate(neighbor_lists):
        if not st_indices:
            continue
        s_lat, s_lon, s_mile = samples[sample_idx]
        for st_idx in st_indices:
            st = stations[st_idx]
            detour = haversine_miles(s_lat, s_lon, st.latitude, st.longitude)
            if detour <= radius_miles:
                prev = best_by_station.get(st_idx)
                if prev is None or detour < prev[0]:
                    best_by_station[st_idx] = (detour, s_mile)

    return best_by_station


def find_corridor_candidates(
    route: RouteData,
    radius_miles: float = 15.0,
    step_miles: float = 5.0,
    max_gap_miles: float = 450.0,
) -> list[CorridorCandidate]:
    """Find deduplicated corridor stations sorted by mile_marker, widening on sparse segments."""
    samples = sample_route_points(route.points, route.cumulative_miles, step_miles=step_miles)
    best_by_station = _query_samples(samples, radius_miles=radius_miles)

    # Sparse-segment fallback: widen radius on any gap > max_gap_miles
    for fallback_radius in (25.0, 45.0):
        if fallback_radius <= radius_miles:
            continue
        markers = sorted(v[1] for v in best_by_station.values())
        checkpoints = [0.0, *markers, route.total_miles]
        sparse_ranges = [
            (checkpoints[i], checkpoints[i + 1])
            for i in range(len(checkpoints) - 1)
            if checkpoints[i + 1] - checkpoints[i] > max_gap_miles
        ]
        if not sparse_ranges:
            break

        sparse_samples = [
            s for s in samples
            if any(lo <= s[2] <= hi for lo, hi in sparse_ranges)
        ]
        extra = _query_samples(sparse_samples, radius_miles=fallback_radius)
        for st_idx, (detour, mile_marker) in extra.items():
            prev = best_by_station.get(st_idx)
            if prev is None or detour < prev[0]:
                best_by_station[st_idx] = (detour, mile_marker)

    stations = station_index._stations
    candidates = [
        CorridorCandidate(
            station=stations[st_idx],
            mile_marker=mile_marker,
            detour_miles=detour,
        )
        for st_idx, (detour, mile_marker) in best_by_station.items()
    ]
    candidates.sort(key=lambda c: c.mile_marker)
    return candidates
