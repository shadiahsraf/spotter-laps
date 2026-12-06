import csv
import gzip
import json
import re
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from routing.models import CityCentroid, FuelStation

US_STATES = {
    'AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DE', 'FL', 'GA',
    'HI', 'ID', 'IL', 'IN', 'IA', 'KS', 'KY', 'LA', 'ME', 'MD',
    'MA', 'MI', 'MN', 'MS', 'MO', 'MT', 'NE', 'NV', 'NH', 'NJ',
    'NM', 'NY', 'NC', 'ND', 'OH', 'OK', 'OR', 'PA', 'RI', 'SC',
    'SD', 'TN', 'TX', 'UT', 'VT', 'VA', 'WA', 'WV', 'WI', 'WY',
    'DC',
}

_STRIP_RE = re.compile(r"[\s\-\.']")


def normalize_city_compact(city: str) -> str:
    """Return lowercase city name stripped of spaces, hyphens, periods, and apostrophes."""
    return _STRIP_RE.sub('', city.strip().lower())


def load_offline_centroids() -> tuple[dict[tuple[str, str], tuple[float, float]], dict[tuple[str, str], tuple[float, float]]]:
    """Load bundled US city centroids into exact and compact lookup dictionaries."""
    data_path = Path(settings.BASE_DIR) / 'routing' / 'data' / 'us_city_centroids.json.gz'
    if data_path.exists():
        with gzip.open(data_path, 'rt', encoding='utf-8') as f:
            raw = json.load(f)
        exact: dict[tuple[str, str], tuple[float, float]] = {}
        compact: dict[tuple[str, str], tuple[float, float]] = {}
        for key, coords in raw.items():
            city_lower, state = key.rsplit('|', 1)
            lat, lon = float(coords[0]), float(coords[1])
            exact[(city_lower, state)] = (lat, lon)
            compact.setdefault((normalize_city_compact(city_lower), state), (lat, lon))
        return exact, compact

    # Fallback to pgeocode if bundled file is absent
    import pgeocode
    nomi = pgeocode.Nominatim('us')
    df = nomi._data[['place_name', 'state_code', 'latitude', 'longitude']].dropna()
    grouped: dict[tuple[str, str], list[tuple[float, float]]] = {}
    for name, state, lat, lon in df.itertuples(index=False):
        c = str(name).strip().lower()
        s = str(state).strip().upper()
        if c and s:
            grouped.setdefault((c, s), []).append((float(lat), float(lon)))
    exact = {
        k: (sum(p[0] for p in v) / len(v), sum(p[1] for p in v) / len(v))
        for k, v in grouped.items()
    }
    compact = {}
    for (c, s), coords in exact.items():
        compact.setdefault((normalize_city_compact(c), s), coords)
    return exact, compact


class Command(BaseCommand):
    help = 'Clean, deduplicate, and offline-geocode fuel-prices-for-be-assessment.csv into the database.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--csv',
            type=str,
            default=str(Path(settings.BASE_DIR) / 'fuel-prices-for-be-assessment.csv'),
            help='Path to fuel prices CSV file.',
        )

    def handle(self, *args, **options):
        t0 = time.perf_counter()
        csv_path = Path(options['csv'])
        if not csv_path.exists():
            raise CommandError(f'CSV file not found: {csv_path}')

        exact_centroids, compact_centroids = load_offline_centroids()

        total_rows = 0
        non_us_rows = 0
        invalid_price_rows = 0
        duplicate_opis_rows = 0
        deduped: dict[int, dict] = {}
        unique_us_city_states: set[tuple[str, str]] = set()

        with csv_path.open('r', encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                total_rows += 1
                state = (row.get('State') or '').strip().upper()
                if state not in US_STATES:
                    non_us_rows += 1
                    continue

                city = ' '.join((row.get('City') or '').split())
                name = ' '.join((row.get('Truckstop Name') or '').split())
                address = ' '.join((row.get('Address') or '').split())

                try:
                    opis_id = int(str(row.get('OPIS Truckstop ID') or '').strip())
                    price = Decimal(str(row.get('Retail Price') or '').strip())
                except (ValueError, InvalidOperation):
                    invalid_price_rows += 1
                    continue

                if price <= 0 or price > Decimal('20.00'):
                    invalid_price_rows += 1
                    continue

                rack_raw = str(row.get('Rack ID') or '').strip()
                rack_id = int(rack_raw) if rack_raw.isdigit() else None

                unique_us_city_states.add((city, state))

                existing = deduped.get(opis_id)
                if existing is not None:
                    duplicate_opis_rows += 1
                    if price < existing['retail_price']:
                        deduped[opis_id] = {
                            'opis_id': opis_id,
                            'name': name,
                            'address': address,
                            'city': city,
                            'state': state,
                            'rack_id': rack_id,
                            'retail_price': price,
                        }
                else:
                    deduped[opis_id] = {
                        'opis_id': opis_id,
                        'name': name,
                        'address': address,
                        'city': city,
                        'state': state,
                        'rack_id': rack_id,
                        'retail_price': price,
                    }

        # Geocode unique US (City, State) pairs offline
        city_coords: dict[tuple[str, str], tuple[float, float]] = {}
        unmatched_cities: list[tuple[str, str]] = []

        for city, state in sorted(unique_us_city_states):
            coords = exact_centroids.get((city.lower(), state))
            if coords is None:
                coords = compact_centroids.get((normalize_city_compact(city), state))
            if coords is not None:
                city_coords[(city, state)] = coords
            else:
                unmatched_cities.append((city, state))

        stations_to_create: list[FuelStation] = []
        skipped_unmatched_stations = 0
        for rec in deduped.values():
            coords = city_coords.get((rec['city'], rec['state']))
            if coords is None:
                skipped_unmatched_stations += 1
                continue
            stations_to_create.append(
                FuelStation(
                    opis_id=rec['opis_id'],
                    name=rec['name'],
                    address=rec['address'],
                    city=rec['city'],
                    state=rec['state'],
                    rack_id=rec['rack_id'],
                    retail_price=rec['retail_price'],
                    latitude=coords[0],
                    longitude=coords[1],
                )
            )

        centroids_by_key: dict[str, CityCentroid] = {}
        for (city_lower, state), (lat, lon) in exact_centroids.items():
            key = f'{city_lower}|{state}'
            if key not in centroids_by_key:
                centroids_by_key[key] = CityCentroid(
                    city=city_lower.title(),
                    state=state,
                    normalized_key=key,
                    latitude=lat,
                    longitude=lon,
                )
        for (c, s), (lat, lon) in city_coords.items():
            key = f'{c.lower()}|{s}'
            if key not in centroids_by_key:
                centroids_by_key[key] = CityCentroid(
                    city=c,
                    state=s,
                    normalized_key=key,
                    latitude=lat,
                    longitude=lon,
                )
        centroids_to_create = list(centroids_by_key.values())

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations_to_create, batch_size=1000)

            CityCentroid.objects.all().delete()
            CityCentroid.objects.bulk_create(centroids_to_create, batch_size=1000)

        elapsed = time.perf_counter() - t0
        matched_pairs = len(city_coords)
        total_us_pairs = len(unique_us_city_states)
        match_pct = (matched_pairs / total_us_pairs * 100.0) if total_us_pairs else 0.0

        self.stdout.write(self.style.SUCCESS('=== Fuel Station Ingestion Complete ==='))
        self.stdout.write(f'Total CSV rows read:           {total_rows}')
        self.stdout.write(f'Non-US (Canada) rows skipped:  {non_us_rows}')
        self.stdout.write(f'Invalid price/ID rows skipped: {invalid_price_rows}')
        self.stdout.write(f'Duplicate OPIS rows merged:    {duplicate_opis_rows}')
        self.stdout.write(f'Unique US (City, State) pairs: {total_us_pairs}')
        self.stdout.write(f'Offline geocoded pairs:        {matched_pairs} ({match_pct:.2f}%)')
        self.stdout.write(f'Unmatched US pairs:            {len(unmatched_cities)}')
        if unmatched_cities:
            self.stdout.write(f'Unmatched examples:            {unmatched_cities[:10]}')
        self.stdout.write(f'Stations skipped (unmatched):  {skipped_unmatched_stations}')
        self.stdout.write(f'Unique US stations loaded:     {len(stations_to_create)}')
        self.stdout.write(f'Elapsed time:                  {elapsed:.3f}s')
