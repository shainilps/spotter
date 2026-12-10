"""HTTP layer: validate input, resolve places, make the one routing call, build the response.

The planning logic lives in plain modules (`places`, `routing`, later matching/optimizer);
this file only translates between HTTP and those modules.
"""

import functools

import httpx
from django.conf import settings
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from fuel.matching import match_stations
from fuel.places import PlaceError, resolve_place
from fuel.routing import NoRouteFound, Route, RoutingUnavailable, fetch_route, make_client
from fuel.serializers import RouteRequestSerializer
from fuel.stations import get_station_index


@functools.cache
def routing_client() -> httpx.Client:
    """One HTTP client per process, so the TLS connection to OSRM is reused."""
    return make_client(settings.ROUTING_TIMEOUT_SECONDS)


def _error(message: str, http_status: int, **extra) -> Response:
    return Response({"error": message, **extra}, status=http_status)


def _route_json(route: Route) -> dict:
    return {
        "distance_miles": round(route.distance_miles, 1),
        "duration_hours": round(route.duration_hours, 2),
        "points": len(route.lat),
        "highways": [
            {
                "from_mile": round(s.start_mile, 1),
                "to_mile": round(s.end_mile, 1),
                "highways": list(s.highways),
            }
            for s in route.stretches
        ],
    }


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

        try:
            route = fetch_route(
                routing_client(), settings.OSRM_BASE_URL,
                (start.lat, start.lon), (finish.lat, finish.lon),
            )
        except NoRouteFound as exc:
            return _error(str(exc), status.HTTP_422_UNPROCESSABLE_ENTITY)
        except RoutingUnavailable as exc:
            return _error(str(exc), status.HTTP_502_BAD_GATEWAY)

        matches = match_stations(route, get_station_index())

        return Response({
            "start": {"query": start.query, "resolved": start.label, "lat": start.lat, "lon": start.lon},
            "finish": {"query": finish.query, "resolved": finish.label, "lat": finish.lat, "lon": finish.lon},
            "route": _route_json(route),
            "stations_on_route": len(matches),  # step 5 turns these into the chosen fuel stops
        })
