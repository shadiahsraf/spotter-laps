from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

import requests
from django.core.cache import cache

from routing.models import CityCentroid


class GeocodingError(Exception):
    """Base exception for location resolution failures."""


class LocationNotFoundError(GeocodingError):
    """Raised when a location string cannot be resolved."""


class OutsideUSBoundsError(GeocodingError):
    """Raised when resolved coordinates fall outside the United States."""


US_STATE_NAMES: dict[str, str] = {
    'alabama': 'AL', 'alaska': 'AK', 'arizona': 'AZ', 'arkansas': 'AR',
    'california': 'CA', 'colorado': 'CO', 'connecticut': 'CT', 'delaware': 'DE',
    'florida': 'FL', 'georgia': 'GA', 'hawaii': 'HI', 'idaho': 'ID',
    'illinois': 'IL', 'indiana': 'IN', 'iowa': 'IA', 'kansas': 'KS',
    'kentucky': 'KY', 'louisiana': 'LA', 'maine': 'ME', 'maryland': 'MD',
    'massachusetts': 'MA', 'michigan': 'MI', 'minnesota': 'MN', 'mississippi': 'MS',
    'missouri': 'MO', 'montana': 'MT', 'nebraska': 'NE', 'nevada': 'NV',
    'new hampshire': 'NH', 'new jersey': 'NJ', 'new mexico': 'NM', 'new york': 'NY',
    'north carolina': 'NC', 'north dakota': 'ND', 'ohio': 'OH', 'oklahoma': 'OK',
    'oregon': 'OR', 'pennsylvania': 'PA', 'rhode island': 'RI', 'south carolina': 'SC',
    'south dakota': 'SD', 'tennessee': 'TN', 'texas': 'TX', 'utah': 'UT',
    'vermont': 'VT', 'virginia': 'VA', 'washington': 'WA', 'west virginia': 'WV',
    'wisconsin': 'WI', 'wyoming': 'WY', 'district of columbia': 'DC',
    'washington dc': 'DC', 'washington d.c.': 'DC', 'd.c.': 'DC',
}

US_STATE_CODES: set[str] = set(US_STATE_NAMES.values())
NON_US_PROVINCE_CODES: set[str] = {
    'AB', 'BC', 'MB', 'NB', 'NL', 'NS', 'NT', 'NU', 'ON', 'PE', 'QC', 'SK', 'YT',
}

_LATLON_RE = re.compile(r'^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$')
_NOMINATIM_URL = 'https://nominatim.openstreetmap.org/search'
_USER_AGENT = 'SpotterLapsFuelRouter/1.0 (take-home-assessment)'


@dataclass(frozen=True, slots=True)
class GeoLocation:
    latitude: float
    longitude: float
    resolved_label: str
    source: str  # 'coordinates' | 'local_db' | 'cache' | 'nominatim'
    external_calls: int = 0


def is_within_us_bounds(lat: float, lon: float) -> bool:
    """Validate whether (lat, lon) lies within US geographic bounding boxes."""
    # Contiguous US
    if 24.3 <= lat <= 49.5 and -125.0 <= lon <= -66.8:
        return True
    # Alaska
    if 51.0 <= lat <= 71.5 and -179.5 <= lon <= -129.9:
        return True
    # Hawaii
    if 18.8 <= lat <= 22.3 and -160.5 <= lon <= -154.7:
        return True
    return False


def _normalize_state(raw_state: str) -> str | None:
    cleaned = re.sub(r'\s+', ' ', raw_state.strip()).lower()
    # Strip trailing zip code if provided (e.g. "TX 78701")
    cleaned = re.sub(r'\s+\d{5}(?:-\d{4})?$', '', cleaned).strip()
    upper = cleaned.upper()
    if upper in US_STATE_CODES:
        return upper
    return US_STATE_NAMES.get(cleaned)


def _lookup_local_city(city: str, state: str) -> CityCentroid | None:
    norm_city = re.sub(r'\s+', ' ', city.strip()).lower()
    key = f'{norm_city}|{state}'
    centroid = CityCentroid.objects.filter(normalized_key=key).first()
    if centroid is not None:
        return centroid

    # Fallback: handle minor punctuation differences (e.g. "St. Louis" vs "St Louis")
    compact = re.sub(r"[\s\-\.']", '', norm_city)
    candidates = CityCentroid.objects.filter(state=state)
    for cand in candidates:
        if re.sub(r"[\s\-\.']", '', cand.city.lower()) == compact:
            return cand
    return None


def geocode_location(location: str, timeout: float = 5.0) -> GeoLocation:
    """Resolve a US location ('lat,lon', 'City, ST', or street address) with minimal external calls."""
    if not location or not isinstance(location, str):
        raise LocationNotFoundError('Location must be a non-empty string.')

    raw = location.strip()

    # 1. Direct "lat,lon" fast path (0 external calls)
    m = _LATLON_RE.match(raw)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if not is_within_us_bounds(lat, lon):
            raise OutsideUSBoundsError(f'Coordinates ({lat}, {lon}) are outside the USA.')
        return GeoLocation(
            latitude=lat,
            longitude=lon,
            resolved_label=f'{lat:.5f}, {lon:.5f}',
            source='coordinates',
            external_calls=0,
        )

    # 2. Local CityCentroid fast path for "City, State" (0 external calls)
    parts = [p.strip() for p in raw.split(',') if p.strip()]
    if len(parts) == 2:
        city_part, state_part = parts[0], parts[1]
        if state_part.upper() in NON_US_PROVINCE_CODES:
            raise OutsideUSBoundsError(f'Location "{raw}" is outside the USA.')
        state_code = _normalize_state(state_part)
        if state_code:
            centroid = _lookup_local_city(city_part, state_code)
            if centroid is not None:
                return GeoLocation(
                    latitude=centroid.latitude,
                    longitude=centroid.longitude,
                    resolved_label=f'{centroid.city}, {centroid.state}',
                    source='local_db',
                    external_calls=0,
                )

    # 3. Django cache lookup (0 external calls)
    cache_key = 'geo:' + hashlib.sha256(raw.lower().encode('utf-8')).hexdigest()[:24]
    cached = cache.get(cache_key)
    if cached is not None:
        lat, lon, label = cached
        if not is_within_us_bounds(lat, lon):
            raise OutsideUSBoundsError(f'Location "{raw}" resolved outside the USA.')
        return GeoLocation(
            latitude=lat,
            longitude=lon,
            resolved_label=label,
            source='cache',
            external_calls=0,
        )

    # 4. Cached Nominatim fallback (1 external call on cache miss)
    try:
        resp = requests.get(
            _NOMINATIM_URL,
            params={
                'q': raw,
                'countrycodes': 'us',
                'format': 'json',
                'addressdetails': 1,
                'limit': 1,
            },
            headers={'User-Agent': _USER_AGENT},
            timeout=timeout,
        )
        resp.raise_for_status()
        results = resp.json()
    except requests.RequestException as exc:
        raise GeocodingError(f'Geocoding service failed for "{raw}": {exc}') from exc

    if not results:
        raise LocationNotFoundError(f'Could not resolve US location: "{raw}".')

    top = results[0]
    lat = float(top['lat'])
    lon = float(top['lon'])
    label = top.get('display_name', raw)
    country_code = (top.get('address') or {}).get('country_code', '').lower()

    if (country_code and country_code != 'us') or not is_within_us_bounds(lat, lon):
        raise OutsideUSBoundsError(f'Location "{raw}" ({lat}, {lon}) is outside the USA.')

    cache.set(cache_key, (lat, lon, label), timeout=60 * 60 * 24 * 7)
    return GeoLocation(
        latitude=lat,
        longitude=lon,
        resolved_label=label,
        source='nominatim',
        external_calls=1,
    )
