from __future__ import annotations

import hashlib
import statistics
import time

from django.core.cache import cache
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.views import View
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from routing.serializers import RouteRequestSerializer
from routing.services.corridor import find_corridor_candidates
from routing.services.geocoding import GeocodingError, geocode_location
from routing.services.geojson import build_route_geojson
from routing.services.optimizer import (
    TANK_CAPACITY_GALLONS,
    RouteInfeasibleError,
    optimize_fuel_stops,
)
from routing.services.osrm_client import RouteData, RoutingError, fetch_route
from routing.services.spatial_index import haversine_miles

ROUTE_CACHE_TTL_SECONDS = 60 * 60 * 24  # 24 hours


def _make_route_cache_key(start: str, finish: str) -> str:
    raw = f"{' '.join(start.lower().split())}|{' '.join(finish.lower().split())}"
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


class RouteOptimizationView(APIView):
    """Compute optimal US fuel stops, total fuel cost, GeoJSON, and interactive map URL."""

    def get(self, request: Request) -> Response:
        return self._handle_request(request, request.query_params)

    def post(self, request: Request) -> Response:
        return self._handle_request(request, request.data)

    def _handle_request(self, request: Request, raw_data) -> Response:
        t0 = time.perf_counter()

        serializer = RouteRequestSerializer(data=raw_data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        start_input = serializer.validated_data['start']
        finish_input = serializer.validated_data['finish']
        route_key = _make_route_cache_key(start_input, finish_input)
        cache_storage_key = f'route:{route_key}'
        map_url = request.build_absolute_uri(
            reverse('routing:route-map', kwargs={'cache_key': route_key})
        )

        cached = cache.get(cache_storage_key)
        if cached is not None:
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            response_payload = {
                'route': {**cached['route'], 'map_url': map_url},
                'fuel_summary': cached['fuel_summary'],
                'fuel_stops': cached['fuel_stops'],
                'meta': {
                    'external_api_calls': 0,
                    'cache_hit': True,
                    'processing_time_ms': elapsed_ms,
                },
            }
            return Response(response_payload, status=status.HTTP_200_OK)

        try:
            start_loc = geocode_location(start_input)
            finish_loc = geocode_location(finish_input)
        except GeocodingError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        same_location = (
            haversine_miles(
                start_loc.latitude,
                start_loc.longitude,
                finish_loc.latitude,
                finish_loc.longitude,
            )
            < 0.1
        )

        if same_location:
            route_data = RouteData(
                total_miles=0.0,
                duration_seconds=0.0,
                points=[
                    (start_loc.latitude, start_loc.longitude),
                    (finish_loc.latitude, finish_loc.longitude),
                ],
                cumulative_miles=[0.0, 0.0],
                encoded_polyline='',
            )
            candidates = []
            osrm_calls = 0
        else:
            try:
                route_data = fetch_route(
                    start_loc.latitude,
                    start_loc.longitude,
                    finish_loc.latitude,
                    finish_loc.longitude,
                )
            except RoutingError as exc:
                http_status = (
                    status.HTTP_504_GATEWAY_TIMEOUT
                    if 'timed out' in str(exc).lower()
                    else status.HTTP_502_BAD_GATEWAY
                )
                return Response({'detail': str(exc)}, status=http_status)

            candidates = find_corridor_candidates(route_data, radius_miles=15.0)
            osrm_calls = 1

        try:
            opt = optimize_fuel_stops(candidates, route_data.total_miles)
        except RouteInfeasibleError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

        route_geojson = build_route_geojson(
            points=route_data.points,
            start_loc=start_loc,
            finish_loc=finish_loc,
            stops=opt.stops,
            max_line_points=400,
        )

        avg_price = (
            round(opt.fuel_purchased_en_route_usd / opt.fuel_purchased_gallons, 4)
            if opt.fuel_purchased_gallons > 0
            else 0.0
        )
        if opt.total_miles <= 0.0:
            est_full_trip_cost = 0.0
        elif opt.fuel_purchased_gallons > 0:
            est_full_trip_cost = round(
                opt.fuel_purchased_en_route_usd + TANK_CAPACITY_GALLONS * avg_price, 2
            )
        elif candidates:
            median_price = statistics.median(c.station.retail_price for c in candidates)
            est_full_trip_cost = round(opt.total_trip_gallons_consumed * median_price, 2)
        else:
            est_full_trip_cost = 0.0

        fuel_stops_data = [
            {
                'truckstop_name': s.station.name,
                'address': s.station.address,
                'city': s.station.city,
                'state': s.station.state,
                'retail_price': s.price_per_gallon,
                'mile_marker': s.mile_marker,
                'detour_miles': s.detour_miles,
                'gallons_purchased': s.gallons_purchased,
                'cost_usd': s.cost_usd,
                'fuel_on_arrival_gal': s.fuel_on_arrival_gal,
                'fuel_on_departure_gal': s.fuel_on_departure_gal,
                'lat': round(s.station.latitude, 5),
                'lon': round(s.station.longitude, 5),
            }
            for s in opt.stops
        ]

        core_payload = {
            'route': {
                'start': start_loc.resolved_label,
                'finish': finish_loc.resolved_label,
                'total_miles': opt.total_miles,
                'duration_minutes': round(route_data.duration_seconds / 60.0, 1),
                'map_url': map_url,
                'route_geojson': route_geojson,
            },
            'fuel_summary': {
                'assumption': opt.assumption,
                'total_stops': len(opt.stops),
                'fuel_purchased_gallons': opt.fuel_purchased_gallons,
                'fuel_purchased_en_route_usd': opt.fuel_purchased_en_route_usd,
                'total_trip_gallons_consumed': opt.total_trip_gallons_consumed,
                'estimated_full_trip_fuel_cost_usd': est_full_trip_cost,
                'average_price_per_gallon_usd': avg_price,
            },
            'fuel_stops': fuel_stops_data,
        }

        cache.set(cache_storage_key, core_payload, timeout=ROUTE_CACHE_TTL_SECONDS)

        external_calls = start_loc.external_calls + finish_loc.external_calls + osrm_calls
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

        return Response(
            {
                **core_payload,
                'meta': {
                    'external_api_calls': external_calls,
                    'cache_hit': False,
                    'processing_time_ms': elapsed_ms,
                },
            },
            status=status.HTTP_200_OK,
        )


class RouteMapView(View):
    """Render an interactive Leaflet.js map preview for a cached route."""

    def get(self, request, cache_key: str):
        cached = cache.get(f'route:{cache_key}')
        if cached is None:
            raise Http404('Route map not found or cache expired. Please re-run the route API request.')

        return render(
            request,
            'routing/map_preview.html',
            {'route_payload': cached},
        )
