"""Turn a request's start/finish text into coordinates, offline.

Accepted forms:
    "Chicago, IL"          city, state code
    "Chicago, Illinois"    city, state name
    "41.88,-87.63"         latitude,longitude (anything else in the US)

City names come from the Place table (US Census Gazetteer, built by `import_data`),
so resolving a place is one indexed query, not a call to an online geocoder.
"""

import re
from dataclasses import dataclass

from fuel.gazetteer import name_key
from fuel.states import state_code

# Box around the 50 states (Hawaii's south tip to Alaska's north coast and the Aleutians).
# Rejects swapped "lon,lat" input and points elsewhere in the world.
US_LAT = (18.0, 72.0)
US_LON = (-180.0, -66.0)

_COORDS = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")

FORMAT_HINT = 'Use "City, ST" (e.g. "Chicago, IL") or "lat,lon" (e.g. "41.88,-87.63").'


class PlaceError(ValueError):
    """The text is not a place we can locate. The message is safe to show the user."""


@dataclass(frozen=True)
class ResolvedPlace:
    query: str  # what the user sent
    label: str  # what we understood, e.g. "Chicago city, IL" or "41.88, -87.63"
    lat: float
    lon: float


def parse_coordinates(text: str) -> tuple[float, float] | None:
    """(lat, lon) if the text is "lat,lon", else None. PlaceError if it is outside the US."""
    match = _COORDS.match(text)
    if match is None:
        return None
    lat, lon = float(match[1]), float(match[2])
    if not (US_LAT[0] <= lat <= US_LAT[1] and US_LON[0] <= lon <= US_LON[1]):
        raise PlaceError(f'"{text}" is not in the USA (send latitude first). {FORMAT_HINT}')
    return lat, lon


def parse_city_state(text: str) -> tuple[str, str]:
    """ "Chicago, Illinois" -> ("Chicago", "IL"). The last comma separates the state."""
    city, comma, state = text.rpartition(",")
    city = " ".join(city.split())
    if not comma or not city:
        raise PlaceError(f'Could not read "{text}". {FORMAT_HINT}')
    code = state_code(state)
    if code is None:
        raise PlaceError(f'"{state.strip()}" is not a US state. {FORMAT_HINT}')
    return city, code


def resolve_place(text: str) -> ResolvedPlace:
    """Coordinates for the text, or PlaceError with a message for the user."""
    if coords := parse_coordinates(text):
        lat, lon = coords
        return ResolvedPlace(query=text, label=f"{lat}, {lon}", lat=lat, lon=lon)

    city, code = parse_city_state(text)
    from fuel.models import Place  # local import: the parsers above work without Django

    place = Place.objects.filter(state=code, name_key=name_key(city)).first()
    if place is None:
        raise PlaceError(f'Could not find "{city}, {code}". Check the spelling, or send "lat,lon".')
    return ResolvedPlace(query=text, label=f"{place.name}, {code}", lat=place.lat, lon=place.lon)
