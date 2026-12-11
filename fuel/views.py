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
from fuel.optimizer import FuelPlan, NoFeasiblePlan, PricePoint, min_stops, plan_fuel, summarize
from fuel.places import PlaceError, ResolvedPlace, resolve_place, search_places
from fuel.routing import (
    NoRouteFound, Route, RoutingUnavailable, fetch_route, make_client, route_from_cache, route_to_cache,
)
from fuel.serializers import RouteRequestSerializer
from fuel.stations import StationIndex, get_station_index


@functools.cache
def routing_client() -> httpx.Client:
    """One per process so the TLS connection to OSRM is reused."""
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
            # Route point at this mile: the geocoded town centre can be miles off the highway.
            "lat": round(on_route.lat, 6),
            "lon": round(on_route.lon, 6),
            "price_per_gallon": round(purchase.price, 3),
            "gallons": round(purchase.gallons, 2),
            "cost": cost,
            "fuel_on_arrival_gallons": round(purchase.fuel_on_arrival, 2),
        })
    return stops


class RouteView(APIView):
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
        penalty = float(serializer.validated_data["stop_penalty"])
        key = plan_key(a, b, penalty)
        body = cache.get(key)
        cache_status = "plan-hit"
        if body is None:
            try:
                route, cache_status = _route(a, b)
                body = _plan_body(route, start, finish, penalty)
            except NoRouteFound as exc:
                return _error(str(exc), status.HTTP_422_UNPROCESSABLE_ENTITY)
            except RoutingUnavailable as exc:
                return _error(str(exc), status.HTTP_502_BAD_GATEWAY)
            except NoFeasiblePlan as exc:
                gap = {"from_mile": round(exc.from_mile, 1), "to_mile": round(exc.to_mile, 1)}
                return _error(str(exc), status.HTTP_422_UNPROCESSABLE_ENTITY, gap=gap)
            cache.set(key, body)

        # query and map_url depend on the typed text; the cached body only on coordinates.
        response = Response({
            "start": {"query": start.query, **body["start"]},
            "finish": {"query": finish.query, **body["finish"]},
            **{k: v for k, v in body.items() if k not in ("start", "finish")},
            "map_url": self.request.build_absolute_uri(
                reverse("map") + "?" + urlencode({
                    "start": start.query, "finish": finish.query,
                    **({"stop_penalty": f"{penalty:g}"} if penalty else {}),
                })
            ),
        })
        response["X-Cache"] = cache_status
        return response


def _route(a: tuple[float, float], b: tuple[float, float]) -> tuple[Route, str]:
    key = route_key(a, b)
    cached = cache.get(key)
    if cached is not None:
        return route_from_cache(cached), "route-hit"
    route = fetch_route(routing_client(), settings.OSRM_BASE_URL, a, b)
    cache.set(key, route_to_cache(route))
    return route, "miss"


def _plan_body(route: Route, start: ResolvedPlace, finish: ResolvedPlace, penalty: float) -> dict:
    index = get_station_index()
    matches = match_stations(route, index)
    points = [PricePoint(m.mile, float(index.price[m.index]), m.index) for m in matches]
    range_miles, mpg = settings.VEHICLE_RANGE_MILES, settings.VEHICLE_MPG
    plan = summarize(plan_fuel(points, route.distance_miles, range_miles, mpg, stop_penalty=penalty))
    body = {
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
        "total_cost": plan.total_cost,  # fuel only; the penalty isn't money paid
        "stop_count": len(plan.purchases),
        "stop_penalty": penalty,
        "stations_on_route": len(matches),
        "geometry": {"encoding": "polyline6", "polyline": route.geometry},
    }
    if penalty:
        body["penalty_effect"] = _penalty_effect(plan, points, route.distance_miles, range_miles, mpg)
    return body


def _penalty_effect(plan: FuelPlan, points, distance: float, range_miles: float, mpg: float) -> dict:
    cheapest = summarize(plan_fuel(points, distance, range_miles, mpg))
    fewest = min_stops(points, distance, range_miles)
    effect = {
        "cheapest_plan_stops": len(cheapest.purchases),
        "cheapest_plan_cost": cheapest.total_cost,
        "stops_saved": len(cheapest.purchases) - len(plan.purchases),
        "extra_fuel_cost": plan.total_cost - cheapest.total_cost,
        "fewest_possible_stops": fewest,
    }
    if len(plan.purchases) == fewest:
        effect["note"] = (f"This is already the fewest stops possible for this trip ({fewest}); "
                          "a higher stop penalty won't reduce them further.")
    return effect


class PlaceSearchView(APIView):
    def get(self, request: Request) -> Response:
        return Response({"results": search_places(request.query_params.get("q", "")[:100])})


def map_page(request: HttpRequest) -> HttpResponse:
    """No planning here: the page itself calls /api/route/."""
    return render(request, "fuel/map.html", {
        "start": request.GET.get("start", ""),
        "finish": request.GET.get("finish", ""),
        "stop_penalty": request.GET.get("stop_penalty", ""),
        "api_url": reverse("route"),
        "places_url": reverse("places"),
    })
