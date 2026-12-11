"""Cache keys. Routes are keyed by coordinates; plans also by vehicle, stop penalty and data
version. import_data sets a new data version, so old plans stop matching but routes survive.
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
    """Recreated if evicted: that can only cause recomputation, never a stale plan."""
    return cache.get_or_set(DATA_VERSION_KEY, lambda: uuid.uuid4().hex, timeout=None)


def new_data_version() -> str:
    version = uuid.uuid4().hex
    cache.set(DATA_VERSION_KEY, version, timeout=None)
    return version


def plan_key(start: tuple[float, float], finish: tuple[float, float], stop_penalty: float = 0.0) -> str:
    vehicle = f"{settings.VEHICLE_RANGE_MILES}:{settings.VEHICLE_MPG}"
    return (f"fuel:plan:v2:{data_version()}:{vehicle}:{stop_penalty:.2f}:"
            f"{_point(*start)};{_point(*finish)}")
