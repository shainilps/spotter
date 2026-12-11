"""Stations in memory plus a ~10-mile lat/lon grid, loaded once per process (restart after import_data)."""

import functools
import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from fuel.geo import MILES_PER_DEG_LAT

CELL_DEG = 0.15


@dataclass(frozen=True)
class Station:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    price: float
    highways: tuple[str, ...]
    lat: float
    lon: float
    city_area_sqmi: float


def _cell(lat: float, lon: float) -> tuple[int, int]:
    return math.floor(lat / CELL_DEG), math.floor(lon / CELL_DEG)


class StationIndex:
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
        """Every station within the radius, plus some up to a cell further: callers check distance."""
        dlat = radius_miles / MILES_PER_DEG_LAT
        # Longitude degrees are narrowest at the box's poleward edge.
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
    from fuel.models import FuelStation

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
