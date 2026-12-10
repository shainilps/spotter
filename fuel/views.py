"""HTTP layer: validate input, resolve places, make the one routing call, build the response.

The planning logic lives in plain modules (`places`, `routing`, `matching`, `optimizer`);
this file only translates between HTTP and those modules.
"""

import functools
from urllib.parse import urlencode

import httpx
from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from fuel.caching import plan_key, route_key
from fuel.matching import MatchedStation, match_stations
from fuel.optimizer import FuelPlan, NoFeasiblePlan, PricePoint, plan_fuel, summarize
from fuel.places import PlaceError, ResolvedPlace, resolve_place, search_places
from fuel.routing import (
    NoRouteFound, Route, RoutingUnavailable, fetch_route, make_client, route_from_cache, route_to_cache,
)
from fuel.serializers import RouteRequestSerializer
from fuel.stations import StationIndex, get_station_index


@functools.cache
def routing_client() -> httpx.Client:
    """One HTTP client per process, so the TLS connection to OSRM is reused."""
    return make_client(settings.ROUTING_TIMEOUT_SECONDS)


def _error(message: str, http_status: int, **extra) -> Response:
    return Response({"error": message, **extra}, status=http_status)


def _stops_json(plan: FuelPlan, index: StationIndex, matches: list[MatchedStation]) -> list[dict]:
    by_station = {m.index: m for m in matches}
    stops = []
    for purchase, cost in zip(plan.purchases, plan.costs):
        s = index.stations[purchase.key]
        on_route = by_station[purchase.key]
        stops.append({
            "mile": round(purchase.mile, 1),
            "name": s.name,
            "address": s.address,
            "city": s.city,
            "state": s.state,
            # The point on the route at this mile. The CSV has no coordinates; the town centre
            # (what we geocoded) can be miles off the highway, so the route point is closer.
            "lat": round(on_route.lat, 6),
            "lon": round(on_route.lon, 6),
            "price_per_gallon": round(purchase.price, 3),
            "gallons": round(purchase.gallons, 2),
            "cost": cost,
            "fuel_on_arrival_gallons": round(purchase.fuel_on_arrival, 2),
        })
    return stops


class RouteView(APIView):
    """`/api/route/`: GET with query params, or POST with a JSON body. Same result.

    GET  /api/route/?start=Chicago, IL&finish=Dallas, TX
    POST /api/route/  {"start": "Chicago, IL", "finish": "Dallas, TX"}
    """

    def get(self, request: Request) -> Response:
        return self._plan(request.query_params)

    def post(self, request: Request) -> Response:
        return self._plan(request.data)

    def _plan(self, data) -> Response:
        serializer = RouteRequestSerializer(data=data)
        if not serializer.is_valid():
            return _error("Invalid input.", status.HTTP_400_BAD_REQUEST, fields=serializer.errors)

        try:
            start = resolve_place(serializer.validated_data["start"])
            finish = resolve_place(serializer.validated_data["finish"])
        except PlaceError as exc:
            return _error(str(exc), status.HTTP_400_BAD_REQUEST)

        a, b = (start.lat, start.lon), (finish.lat, finish.lon)
        key = plan_key(a, b)
        body = cache.get(key)
        cache_status = "plan-hit"
        if body is None:
            try:
                route, cache_status = _route(a, b)
                body = _plan_body(route, start, finish)
            except NoRouteFound as exc:
                return _error(str(exc), status.HTTP_422_UNPROCESSABLE_ENTITY)
            except RoutingUnavailable as exc:
                return _error(str(exc), status.HTTP_502_BAD_GATEWAY)
            except NoFeasiblePlan as exc:
                gap = {"from_mile": round(exc.from_mile, 1), "to_mile": round(exc.to_mile, 1)}
                return _error(str(exc), status.HTTP_422_UNPROCESSABLE_ENTITY, gap=gap)
            cache.set(key, body)

        # Only these depend on how the places were typed; everything cached depends on coordinates.
        response = Response({
            "start": {"query": start.query, **body["start"]},
            "finish": {"query": finish.query, **body["finish"]},
            **{k: v for k, v in body.items() if k not in ("start", "finish")},
            "map_url": self.request.build_absolute_uri(
                reverse("map") + "?" + urlencode({"start": start.query, "finish": finish.query})
            ),
        })
        response["X-Cache"] = cache_status  # plan-hit / route-hit / miss
        return response


def _route(a: tuple[float, float], b: tuple[float, float]) -> tuple[Route, str]:
    """The route from the cache, else from OSRM (the one external call). Failures aren't cached."""
    key = route_key(a, b)
    cached = cache.get(key)
    if cached is not None:
        return route_from_cache(cached), "route-hit"
    route = fetch_route(routing_client(), settings.OSRM_BASE_URL, a, b)
    cache.set(key, route_to_cache(route))
    return route, "miss"


def _plan_body(route: Route, start: ResolvedPlace, finish: ResolvedPlace) -> dict:
    """Matching + optimizer -> the cacheable part of the response. Raises NoFeasiblePlan."""
    index = get_station_index()
    matches = match_stations(route, index)
    points = [PricePoint(m.mile, float(index.price[m.index]), m.index) for m in matches]
    plan = summarize(plan_fuel(
        points, route.distance_miles, settings.VEHICLE_RANGE_MILES, settings.VEHICLE_MPG,
    ))
    return {
        "start": {"resolved": start.label, "lat": start.lat, "lon": start.lon},
        "finish": {"resolved": finish.label, "lat": finish.lat, "lon": finish.lon},
        "distance_miles": round(route.distance_miles, 1),
        "duration_hours": round(route.duration_hours, 2),
        "vehicle": {
            "range_miles": settings.VEHICLE_RANGE_MILES,
            "mpg": settings.VEHICLE_MPG,
            "starts_with_full_tank": True,
        },
        "fuel_stops": _stops_json(plan, index, matches),
        "total_gallons": round(plan.total_gallons, 2),
        "total_cost": plan.total_cost,
        "stations_on_route": len(matches),
        # Google encoded polyline with 6 decimals (as OSRM sends it): decode to [lat, lon].
        "geometry": {"encoding": "polyline6", "polyline": route.geometry},
    }


class PlaceSearchView(APIView):
    """`/api/places/?q=chic`: suggestions for the start/finish boxes (offline, Place table)."""

    def get(self, request: Request) -> Response:
        return Response({"results": search_places(request.query_params.get("q", "")[:100])})


def map_page(request: HttpRequest) -> HttpResponse:
    """`/map/?start=...&finish=...`: an HTML page that calls `/api/route/` and draws the result.

    No planning happens here; the page is just another client of the JSON API.
    """
    return render(request, "fuel/map.html", {
        "start": request.GET.get("start", ""),
        "finish": request.GET.get("finish", ""),
        "api_url": reverse("route"),
        "places_url": reverse("places"),
    })
