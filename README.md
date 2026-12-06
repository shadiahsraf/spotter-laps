# US Fuel-Optimal Route Planner API

A high-performance **Django 6 + Django REST Framework** API that calculates cost-optimal fuel stops along any US driving route using `fuel-prices-for-be-assessment.csv`, assuming a **500-mile max range** (**50-gallon tank at 10 MPG**).

---

## Engineering Highlights & Architecture

- **1 External Routing Call per Uncached Request:** Uses a persistent HTTP keep-alive `requests.Session()` to query OSRM (`overview=full&geometries=polyline6`) once per uncached route, decoding `polyline6` in pure Python and computing cumulative route mileage via vectorized NumPy.
- **Zero-API-Call Offline Geocoding:**
  - Bundles `29,542` US city centroids (`routing/data/us_city_centroids.json.gz`), matching **100.00% (`3,813 / 3,813`)** of unique US `(City, State)` pairs in the CSV with **0 external API calls** (`6,626` unique US stations after filtering `620` Canadian rows and merging `905` duplicate `OPIS Truckstop ID` rows).
  - Resolves `"City, ST"`, `"City, Full State Name"`, and `"lat,lon"` inputs locally in `< 3 ms`, falling back to cached Nominatim only for arbitrary street addresses.
- **Sub-Millisecond Spatial Corridor Indexing:** Loads all `6,626` US stations into an in-memory 3D ECEF `scipy.spatial.cKDTree` (`SpatialIndex`), querying route corridors in `~1–11 ms` with automatic radius widening (`15 → 25 → 45 mi`) on sparse highway segments.
- **Provably Optimal Carry-Over Fuel Optimizer:** Uses next-cheaper-station lookahead within 500 miles + full-tank carry-over when no cheaper station is in range, skipping pass-through stations and detecting infeasible `> 500 mi` gaps (`422 Unprocessable Entity`).
- **Interactive Map + Compact GeoJSON:** Returns a downsampled GeoJSON `FeatureCollection` (`<= 400` `LineString` vertices) plus a `map_url` rendering an XSS-safe (`json_script`) **Leaflet.js + OpenStreetMap** preview.

---

## Quickstart

```bash
# 1. Create and activate virtual environment
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run migrations & ingest fuel stations (offline, ~2.2s)
python manage.py migrate
python manage.py load_fuel_stations

# 4. Run the automated test suite (24 deterministic tests)
python manage.py test

# 5. Start the development server
python manage.py runserver
```

---

## API Reference

### 1. Compute Optimal Fuel Route
- **`POST /api/v1/route/`** (JSON body) or **`GET /api/v1/route/?start=...&finish=...`**

#### Request Example (`curl`)
```bash
curl -X POST http://127.0.0.1:8000/api/v1/route/ \
  -H "Content-Type: application/json" \
  -d '{"start": "New York, NY", "finish": "Los Angeles, CA"}'
```

#### Response Structure (`200 OK`)
```json
{
  "route": {
    "start": "New York, NY",
    "finish": "Los Angeles, CA",
    "total_miles": 2798.99,
    "duration_minutes": 2483.1,
    "map_url": "http://127.0.0.1:8000/api/v1/routes/209da2a82326984adac8cd40/map/",
    "route_geojson": { "type": "FeatureCollection", "features": ["..."] }
  },
  "fuel_summary": {
    "assumption": "Vehicle starts with a full 500-mile (50-gallon) tank at 10 MPG; stops reflect exact fuel purchased en route using optimal carry-over.",
    "total_stops": 17,
    "fuel_purchased_gallons": 229.9,
    "fuel_purchased_en_route_usd": 694.85,
    "total_trip_gallons_consumed": 279.8989,
    "estimated_full_trip_fuel_cost_usd": 845.97,
    "average_price_per_gallon_usd": 3.0224
  },
  "fuel_stops": [
    {
      "truckstop_name": "SHEETZ #639",
      "address": "I-80, EXIT 234 & SR-7",
      "city": "Youngstown",
      "state": "OH",
      "retail_price": 3.059,
      "mile_marker": 396.09,
      "detour_miles": 4.2,
      "gallons_purchased": 5.501,
      "cost_usd": 16.83,
      "fuel_on_arrival_gal": 10.39,
      "fuel_on_departure_gal": 15.89,
      "lat": 41.0998,
      "lon": -80.6495
    }
  ],
  "meta": {
    "external_api_calls": 1,
    "cache_hit": false,
    "processing_time_ms": 1115.36
  }
}
```

### 2. Interactive Map Preview
- **`GET /api/v1/routes/<cache_key>/map/`**
- Open the `map_url` returned by `/api/v1/route/` in any browser to view the Leaflet.js route polyline, start/finish pins, and clickable fuel-stop popups.

### Error Codes
| Status | Meaning |
| :--- | :--- |
| `400 Bad Request` | Missing/blank fields, unresolvable location, or non-US location (e.g., `Toronto, ON`). |
| `422 Unprocessable Entity` | Route contains a gap `> 500` miles with no reachable fuel station. |
| `502 Bad Gateway` | Upstream OSRM routing service error. |
| `504 Gateway Timeout` | Upstream OSRM routing request timed out. |

---

## Performance Benchmarks

| Route | Distance | Stops | En-Route Fuel Cost | External Calls | Cold Latency | Cached Latency |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `New York, NY` → `Los Angeles, CA` | `2,798.99 mi` | `17` | `$694.85` (`$3.0224/gal`) | `1` (cold) / `0` (warm) | `~1,115 ms` | `0.5 ms` |
| `Seattle, WA` → `Fargo, ND` | `1,425.72 mi` | `5` | `$316.21` | `1` | `717 ms` | `< 1 ms` |
| `Miami, FL` → `Atlanta, GA` | `669.62 mi` | `2` | `$50.27` | `1` | `1,121 ms` | `< 1 ms` |
| `Austin, TX` → `Austin, TX` | `0.00 mi` | `0` | `$0.00` | `0` | `1.54 ms` | `< 1 ms` |

---

## Trade-offs & Future Improvements

- **Offline City-Centroid Geocoding vs. Exact Highway-Exit Coordinates:** The assessment CSV contains `City, State` and highway exit descriptions (`"I-44, EXIT 283"`) without lat/lon. To guarantee zero API rate-limit risk and 100% reproducible offline setup, stations are geocoded to their `(City, State)` centroid. In production, a one-time batch geocoding pass against a highway-exit / POI dataset (e.g., Pelias or OpenAddresses) would snap each station to its exact interstate ramp.
- **Detour Fuel Penalty & Minimum Fill Thresholds:** `optimizer.py` currently treats corridor stations as zero-detour along the route, which can produce small top-up stops (`~1.5 gal`) on monotonically rising price corridors. Adding a round-trip detour fuel penalty (`2 * detour_miles / 10`) and a configurable minimum purchase threshold (e.g., `5 gal` or state-space DP) would model real-world trucking stops even more realistically.
- **Persistent Cache & Spatial DB:** Currently uses `LocMemCache` + in-memory `cKDTree` over SQLite for zero-infra local evaluation. In multi-worker production, swap `LocMemCache` for Redis and optionally back `FuelStation` with PostGIS.
