from __future__ import annotations

import math
import threading
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from routing.models import FuelStation

EARTH_RADIUS_MILES = 3958.7613


@dataclass(frozen=True, slots=True)
class StationRecord:
    """Lightweight immutable representation of a fuel station for fast routing optimization."""

    opis_id: int
    name: str
    address: str
    city: str
    state: str
    retail_price: float
    latitude: float
    longitude: float


def latlon_to_ecef_miles(lats_deg: np.ndarray, lons_deg: np.ndarray) -> np.ndarray:
    """Convert arrays of (lat, lon) in degrees to 3D ECEF coordinates in miles."""
    lats = np.radians(lats_deg)
    lons = np.radians(lons_deg)
    cos_lat = np.cos(lats)
    x = EARTH_RADIUS_MILES * cos_lat * np.cos(lons)
    y = EARTH_RADIUS_MILES * cos_lat * np.sin(lons)
    z = EARTH_RADIUS_MILES * np.sin(lats)
    return np.column_stack((x, y, z))


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in miles between two (lat, lon) points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))


class SpatialIndex:
    """Thread-safe in-memory cKDTree index over all US FuelStation records."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loaded = False
        self._stations: list[StationRecord] = []
        self._tree: cKDTree | None = None

    @property
    def station_count(self) -> int:
        return len(self._stations)

    def ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if not self._loaded:
                self._build_index()

    def reload(self) -> None:
        with self._lock:
            self._build_index()

    def _build_index(self) -> None:
        rows = list(
            FuelStation.objects.values_list(
                'opis_id',
                'name',
                'address',
                'city',
                'state',
                'retail_price',
                'latitude',
                'longitude',
            )
        )
        self._stations = [
            StationRecord(
                opis_id=r[0],
                name=r[1],
                address=r[2],
                city=r[3],
                state=r[4],
                retail_price=float(r[5]),
                latitude=float(r[6]),
                longitude=float(r[7]),
            )
            for r in rows
        ]
        if self._stations:
            lats = np.array([s.latitude for s in self._stations], dtype=np.float64)
            lons = np.array([s.longitude for s in self._stations], dtype=np.float64)
            ecef = latlon_to_ecef_miles(lats, lons)
            self._tree = cKDTree(ecef)
            self._loaded = True
        else:
            self._tree = None
            self._loaded = False

    def query_corridor(
        self,
        route_points_latlon: list[tuple[float, float]],
        radius_miles: float = 15.0,
    ) -> list[StationRecord]:
        """Return unique stations within `radius_miles` of any point in `route_points_latlon`."""
        self.ensure_loaded()
        if self._tree is None or not route_points_latlon:
            return []

        pts = np.asarray(route_points_latlon, dtype=np.float64)
        query_ecef = latlon_to_ecef_miles(pts[:, 0], pts[:, 1])
        # Chord distance is slightly <= arc distance; query with small margin then verify if needed.
        neighbor_lists = self._tree.query_ball_point(query_ecef, r=radius_miles)

        seen_indices: set[int] = set()
        for idxs in neighbor_lists:
            seen_indices.update(idxs)

        return [self._stations[i] for i in seen_indices]


station_index = SpatialIndex()
