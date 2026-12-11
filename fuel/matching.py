"""Stations on the route and their mile markers.

Stations are geocoded to town centres, so a station counts only if the route drives on one of
its highways within 3 mi + the town's radius (no highway in the address: town within 3 mi).
"""

from dataclasses import dataclass

import numpy as np

from fuel.geo import haversine_miles
from fuel.routing import Route
from fuel.stations import StationIndex

BASE_RADIUS_MILES = 3.0
MAX_TOWN_RADIUS_MILES = 15.0
NO_HIGHWAY_RADIUS_MILES = 3.0
SPACING_MILES = 1.0


@dataclass(frozen=True)
class RoutePoints:
    miles: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    highways: list[frozenset[str]]


@dataclass(frozen=True)
class MatchedStation:
    index: int
    mile: float
    off_route_miles: float
    highway: str | None  # None = distance-only match
    lat: float  # the route point at `mile`, not the town centre
    lon: float


def resample(route: Route, spacing: float = SPACING_MILES) -> RoutePoints:
    """Mile markers are scaled to OSRM's distance so they line up with the highway stretches."""
    seg = haversine_miles(route.lat[:-1], route.lon[:-1], route.lat[1:], route.lon[1:])
    along = np.concatenate([[0.0], np.cumsum(seg)])
    if along[-1] > 0:
        along *= route.distance_miles / along[-1]

    total = float(along[-1])
    miles = np.append(np.arange(0.0, total, spacing), total)
    lat = np.interp(miles, along, route.lat)
    lon = np.interp(miles, along, route.lon)

    ends = np.array([s.end_mile for s in route.stretches])
    which = np.minimum(np.searchsorted(ends, miles, side="left"), len(ends) - 1)
    highways = [frozenset(route.stretches[k].highways) if len(ends) else frozenset() for k in which]
    return RoutePoints(miles=miles, lat=lat, lon=lon, highways=highways)


def station_radii(index: StationIndex, use_highways: bool = True) -> np.ndarray:
    town = np.minimum(np.sqrt(index.city_area_sqmi / np.pi), MAX_TOWN_RADIUS_MILES)
    has_highway = np.array([bool(s.highways) for s in index.stations], dtype=bool)
    if not use_highways:
        has_highway[:] = False
    return np.where(has_highway, BASE_RADIUS_MILES + town, NO_HIGHWAY_RADIUS_MILES)


def match_stations(route: Route, index: StationIndex) -> list[MatchedStation]:
    if len(index) == 0 or len(route.lat) < 2:
        return []
    points = resample(route)
    # No highway names at all (e.g. another provider): distance only for every station.
    use_highways = any(points.highways)
    radii = station_radii(index, use_highways)
    search_radius = float(radii.max())

    per_point = [index.candidates(la, lo, search_radius) for la, lo in zip(points.lat, points.lon)]
    station = np.concatenate(per_point)
    point = np.repeat(np.arange(len(per_point)), [len(c) for c in per_point])

    dist = haversine_miles(index.lat[station], index.lon[station], points.lat[point], points.lon[point])
    inside = dist <= radii[station]
    station, point, dist = station[inside], point[inside], dist[inside]

    shared: list[str | None] = []
    keep = np.ones(len(station), dtype=bool)
    for k, (s, p) in enumerate(zip(station.tolist(), point.tolist())):
        station_highways = index.stations[s].highways
        if use_highways and station_highways:
            common = [h for h in station_highways if h in points.highways[p]]
            keep[k] = bool(common)
            shared.append(common[0] if common else None)
        else:
            shared.append(None)
    station, point, dist = station[keep], point[keep], dist[keep]
    shared = [h for h, k in zip(shared, keep) if k]

    order = np.lexsort((dist, station))  # closest qualifying point per station
    _, first = np.unique(station[order], return_index=True)
    best = order[first]

    matches = [
        MatchedStation(
            index=int(station[b]),
            mile=float(points.miles[point[b]]),
            off_route_miles=float(dist[b]),
            highway=shared[b],
            lat=float(points.lat[point[b]]),
            lon=float(points.lon[point[b]]),
        )
        for b in best
    ]
    matches.sort(key=lambda m: (m.mile, m.index))
    return matches
