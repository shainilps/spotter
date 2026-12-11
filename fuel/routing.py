"""OSRM routing. steps=true gives each step's highway `ref`, used for station matching."""

from dataclasses import dataclass

import httpx
import numpy as np

from fuel.highways import parse_highways

METERS_PER_MILE = 1609.344


class RoutingError(Exception):
    """Messages are safe to show the user."""


class NoRouteFound(RoutingError):
    pass


class RoutingUnavailable(RoutingError):
    pass


@dataclass(frozen=True)
class HighwayStretch:
    start_mile: float
    end_mile: float
    highways: tuple[str, ...]


@dataclass(frozen=True)
class Route:
    distance_miles: float
    duration_hours: float
    lat: np.ndarray
    lon: np.ndarray
    stretches: list[HighwayStretch]
    geometry: str = ""  # polyline6, as OSRM sent it


def decode_polyline(encoded: str, precision: int = 6) -> list[tuple[float, float]]:
    """Google encoded polyline -> [(lat, lon)]; OSRM's polyline6 uses precision 6."""
    factor = 10**precision
    points: list[tuple[float, float]] = []
    index = lat = lon = 0
    length = len(encoded)
    while index < length:
        deltas = []
        for _ in range(2):
            result = shift = 0
            while True:
                byte = ord(encoded[index]) - 63
                index += 1
                result |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            deltas.append(~(result >> 1) if result & 1 else result >> 1)
        lat += deltas[0]
        lon += deltas[1]
        points.append((lat / factor, lon / factor))
    return points


def _stretches(steps: list[dict]) -> list[HighwayStretch]:
    stretches: list[HighwayStretch] = []
    mile = 0.0
    for step in steps:
        length = step.get("distance", 0.0) / METERS_PER_MILE
        highways = tuple(parse_highways(step.get("ref") or ""))
        if stretches and stretches[-1].highways == highways:
            last = stretches.pop()
            stretches.append(HighwayStretch(last.start_mile, mile + length, highways))
        elif length > 0:
            stretches.append(HighwayStretch(mile, mile + length, highways))
        mile += length
    return stretches


def parse_osrm_route(data: dict) -> Route:
    code = data.get("code")
    if code in {"NoRoute", "NoSegment"}:
        # NoSegment: a point is too far from any road to snap to.
        raise NoRouteFound("No driving route exists between these places.")
    if code != "Ok" or not data.get("routes"):
        raise RoutingUnavailable(f"The routing service returned an error ({code or 'unknown'}).")

    route = data["routes"][0]
    points = np.array(decode_polyline(route["geometry"], precision=6), dtype=float)
    steps = [step for leg in route["legs"] for step in leg["steps"]]
    return Route(
        distance_miles=route["distance"] / METERS_PER_MILE,
        duration_hours=route["duration"] / 3600,
        lat=points[:, 0],
        lon=points[:, 1],
        stretches=_stretches(steps),
        geometry=route["geometry"],
    )


def route_url(base_url: str, start: tuple[float, float], finish: tuple[float, float]) -> str:
    """OSRM wants lon,lat."""
    coords = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in (start, finish))
    return f"{base_url}/route/v1/driving/{coords}"


ROUTE_PARAMS = {"overview": "full", "geometries": "polyline6", "steps": "true"}


def fetch_route(
    client: httpx.Client,
    base_url: str,
    start: tuple[float, float],
    finish: tuple[float, float],
) -> Route:
    try:
        response = client.get(route_url(base_url, start, finish), params=ROUTE_PARAMS)
    except httpx.TimeoutException as exc:
        raise RoutingUnavailable("The routing service timed out. Try again.") from exc
    except httpx.HTTPError as exc:
        raise RoutingUnavailable("Could not reach the routing service.") from exc

    if response.status_code == 429:
        raise RoutingUnavailable("The routing service is rate-limiting requests. Try again shortly.")
    try:
        data = response.json()  # NoRoute comes as HTTP 400 with a JSON body
    except ValueError as exc:
        raise RoutingUnavailable(
            f"The routing service returned an unreadable response (HTTP {response.status_code})."
        ) from exc
    return parse_osrm_route(data)


def make_client(timeout_seconds: float) -> httpx.Client:
    return httpx.Client(timeout=timeout_seconds, headers={"User-Agent": "fuel-route-planner/0.1"})


def route_to_cache(route: Route) -> dict:
    """Stores the encoded line instead of the point arrays (~3x smaller)."""
    return {
        "distance_miles": route.distance_miles,
        "duration_hours": route.duration_hours,
        "geometry": route.geometry,
        "stretches": [(s.start_mile, s.end_mile, list(s.highways)) for s in route.stretches],
    }


def route_from_cache(data: dict) -> Route:
    points = np.array(decode_polyline(data["geometry"], precision=6), dtype=float)
    return Route(
        distance_miles=data["distance_miles"],
        duration_hours=data["duration_hours"],
        lat=points[:, 0],
        lon=points[:, 1],
        stretches=[HighwayStretch(a, b, tuple(h)) for a, b, h in data["stretches"]],
        geometry=data["geometry"],
    )
