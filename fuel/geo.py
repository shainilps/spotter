"""Distance helpers on a spherical Earth (plenty accurate for fuel planning)."""

import math

import numpy as np

EARTH_RADIUS_MILES = 3958.8
MILES_PER_DEG_LAT = EARTH_RADIUS_MILES * math.pi / 180  # ~69.1 everywhere


def haversine_miles(lat1, lon1, lat2, lon2):
    """Great-circle distance in miles. Works on floats or numpy arrays (broadcasts)."""
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = (
        np.sin((lat2 - lat1) / 2) ** 2
        + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(a))
