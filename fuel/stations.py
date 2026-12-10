"""In-memory station index with a lat/lon grid for fast "stations near this point" lookups.

Matching (step 4) checks thousands of route points per request, so stations are loaded
from the database once per process and bucketed into ~10-mile grid cells. A lookup then
reads only the few cells around a point instead of scanning all ~6,450 stations.

Everything here is plain Python/numpy except `get_station_index()`, which reads the
`FuelStation` table (the Django import is inside it, so this module imports without Django).

Loaded once, never reloaded: after `manage.py import_stations`, restart the server.
"""

import functools
import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from fuel.geo import MILES_PER_DEG_LAT

CELL_DEG = 0.15  # ~10 miles north-south; narrower east-west the further north you go


@dataclass(frozen=True)
class Station:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    price: float  # $/gallon; money is rounded with Decimal only at the output
    highways: tuple[str, ...]  # normalized, e.g. ("I44", "US69")
    lat: float
    lon: float
    city_area_sqmi: float


def _cell(lat: float, lon: float) -> tuple[int, int]:
    return math.floor(lat / CELL_DEG), math.floor(lon / CELL_DEG)


class StationIndex:
    """Stations as parallel numpy arrays (for vectorized math) plus a grid of cell -> indexes.

    Index `i` means the same station everywhere: `stations[i]`, `lat[i]`, `price[i]`, ...
    """

    def __init__(self, stations: list[Station]):
        self.stations = stations
        self.lat = np.array([s.lat for s in stations], dtype=float)
        self.lon = np.array([s.lon for s in stations], dtype=float)
        self.price = np.array([s.price for s in stations], dtype=float)
        self.city_area_sqmi = np.array([s.city_area_sqmi for s in stations], dtype=float)

        cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        for i, s in enumerate(stations):
            cells[_cell(s.lat, s.lon)].append(i)
        self._grid = {key: np.array(idx, dtype=np.intp) for key, idx in cells.items()}

    def __len__(self) -> int:
        return len(self.stations)

    def candidates(self, lat: float, lon: float, radius_miles: float) -> np.ndarray:
        """Indexes of every station within `radius_miles` of (lat, lon), plus some extras.

        Returns the contents of all cells overlapping the box around the circle. It never
        misses a station inside the radius, but it also returns stations up to roughly one
        cell further away: the caller does the exact distance check.
        """
        dlat = radius_miles / MILES_PER_DEG_LAT
        # A degree of longitude shrinks with cos(latitude). Use the box's poleward edge,
        # where degrees are narrowest, so the box is wide enough at every latitude in it.
        edge_lat = min(abs(lat) + dlat, 89.0)
        dlon = radius_miles / (MILES_PER_DEG_LAT * math.cos(math.radians(edge_lat)))

        lat_lo, lon_lo = _cell(lat - dlat, lon - dlon)
        lat_hi, lon_hi = _cell(lat + dlat, lon + dlon)
        found = [
            self._grid[key]
            for cell_lat in range(lat_lo, lat_hi + 1)
            for cell_lon in range(lon_lo, lon_hi + 1)
            if (key := (cell_lat, cell_lon)) in self._grid
        ]
        return np.concatenate(found) if found else np.empty(0, dtype=np.intp)


@functools.cache
def get_station_index() -> StationIndex:
    """The process-wide index, built from the database on first call and reused after.

    Only stations with coordinates are included (~6,450 of 6,626). `cache_clear()` is for
    tests; a running server needs a restart to see a re-import.
    """
    from fuel.models import FuelStation  # local import keeps this module Django-free

    rows = (
        FuelStation.objects.filter(lat__isnull=False)
        .order_by("opis_id")
        .values_list(
            "opis_id", "name", "address", "city", "state", "price", "highways",
            "lat", "lon", "city_area_sqmi",
        )
    )
    return StationIndex([
        Station(
            opis_id=opis_id, name=name, address=address, city=city, state=state,
            price=float(price), highways=tuple(highways), lat=lat, lon=lon,
            city_area_sqmi=area or 0.0,
        )
        for opis_id, name, address, city, state, price, highways, lat, lon, area in rows
    ])
