"""Cache keys for the two layers, both in Django's cache (`settings.CACHES`).

* Route layer: the OSRM route, keyed by the start/finish coordinates. Roads don't depend on fuel
  prices, so these survive a re-import: no new OSRM calls after `import_data`.
* Plan layer: the finished response body (stops, costs, geometry), keyed by the coordinates, the
  vehicle settings and the **data version**. `import_data` sets a new data version, so plans made
  from old prices simply stop matching (and expire later); nothing has to be deleted.

Coordinates are rounded to 5 decimals (~1 m): "Chicago, IL" and "chicago, illinois" resolve to the
same point and share both entries.
"""

import uuid

from django.conf import settings
from django.core.cache import cache

DATA_VERSION_KEY = "fuel:data-version"


def _point(lat: float, lon: float) -> str:
    return f"{lat:.5f},{lon:.5f}"


def route_key(start: tuple[float, float], finish: tuple[float, float]) -> str:
    return f"fuel:route:v1:{_point(*start)};{_point(*finish)}"


def data_version() -> str:
    """The current station-data version. If it was ever evicted, a fresh one is made, which can
    only cause recomputation, never a stale plan."""
    return cache.get_or_set(DATA_VERSION_KEY, lambda: uuid.uuid4().hex, timeout=None)


def new_data_version() -> str:
    """Called by `import_data`: every plan computed from the old data stops matching."""
    version = uuid.uuid4().hex
    cache.set(DATA_VERSION_KEY, version, timeout=None)
    return version


def plan_key(start: tuple[float, float], finish: tuple[float, float]) -> str:
    vehicle = f"{settings.VEHICLE_RANGE_MILES}:{settings.VEHICLE_MPG}"
    return f"fuel:plan:v1:{data_version()}:{vehicle}:{_point(*start)};{_point(*finish)}"
