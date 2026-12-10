"""Find the fuel stations that are on the route, and how far along the route each one is.

Stations are geocoded to their town's centre, not their real spot, so "distance from the
route" is mostly town-size error. The rule therefore uses the town's size and the highway in
the station's address:

* Station address names an I-/US- highway ("I-44, EXIT 283"):
  keep it if a route point within  3 mi + town radius  (town radius = sqrt(area / pi),
  capped at 15 mi) drives on that highway. Its mile = the closest such point to the town.
* No I-/US- highway in the address (~6% of stations), or a route with no highway names:
  keep it if the town centre is within 3 mi of the route. Its mile = the closest point.

The route is resampled to one point per mile first, so a point's index is its mile marker.
No Django imports: takes a `Route` (fuel.routing) and a `StationIndex` (fuel.stations).
"""

from dataclasses import dataclass

import numpy as np

from fuel.geo import haversine_miles
from fuel.routing import Route
from fuel.stations import StationIndex

BASE_RADIUS_MILES = 3.0  # slack for "the exit is a bit outside town" and route-line error
MAX_TOWN_RADIUS_MILES = 15.0  # biggest real one is 15.4 mi; caps odd Census areas
NO_HIGHWAY_RADIUS_MILES = 3.0  # distance-only fallback stays tight
SPACING_MILES = 1.0


@dataclass(frozen=True)
class RoutePoints:
    """The route resampled to evenly spaced points, each with its mile marker and highways."""

    miles: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    highways: list[frozenset[str]]  # highways the route drives on at each point


@dataclass(frozen=True)
class MatchedStation:
    index: int  # position in the StationIndex
    mile: float  # where along the route the stop is
    off_route_miles: float  # town centre -> that route point (geocoding error, not a detour)
    highway: str | None  # the shared highway, None for a distance-only match
    lat: float  # the route point at `mile`: where the stop is drawn on the map
    lon: float


def resample(route: Route, spacing: float = SPACING_MILES) -> RoutePoints:
    """Points every `spacing` miles along the route line, plus the exact end point.

    Mile markers are scaled to OSRM's own distance so they line up with the highway
    stretches, which are measured from OSRM's step distances.
    """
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
    """Match radius per station, in miles."""
    town = np.minimum(np.sqrt(index.city_area_sqmi / np.pi), MAX_TOWN_RADIUS_MILES)
    has_highway = np.array([bool(s.highways) for s in index.stations], dtype=bool)
    if not use_highways:
        has_highway[:] = False
    return np.where(has_highway, BASE_RADIUS_MILES + town, NO_HIGHWAY_RADIUS_MILES)


def match_stations(route: Route, index: StationIndex) -> list[MatchedStation]:
    """Stations on the route, sorted by mile."""
    if len(index) == 0 or len(route.lat) < 2:
        return []
    points = resample(route)
    # A route with no highway names at all (e.g. another provider) can't use the highway
    # rule, so every station falls back to distance only.
    use_highways = any(points.highways)
    radii = station_radii(index, use_highways)
    search_radius = float(radii.max())

    # 1. Candidate (station, point) pairs from the grid: only nearby stations per point.
    per_point = [index.candidates(la, lo, search_radius) for la, lo in zip(points.lat, points.lon)]
    station = np.concatenate(per_point)
    point = np.repeat(np.arange(len(per_point)), [len(c) for c in per_point])

    # 2. Exact distance, then the station's own radius.
    dist = haversine_miles(index.lat[station], index.lon[station], points.lat[point], points.lon[point])
    inside = dist <= radii[station]
    station, point, dist = station[inside], point[inside], dist[inside]

    # 3. The highway rule: the route must drive on one of the station's highways at that point.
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

    # 4. One match per station: the qualifying point closest to the town centre.
    order = np.lexsort((dist, station))  # by station, then distance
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
