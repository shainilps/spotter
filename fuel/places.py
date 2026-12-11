"""start/finish text -> coordinates, offline: "City, ST", "City, State" or "lat,lon"."""

import re
from dataclasses import dataclass

from fuel.gazetteer import display_name, name_key
from fuel.states import state_code

# The 50 states incl. Hawaii and the Aleutians; also catches swapped lon,lat.
US_LAT = (18.0, 72.0)
US_LON = (-180.0, -66.0)

_COORDS = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")

FORMAT_HINT = 'Use "City, ST" (e.g. "Chicago, IL") or "lat,lon" (e.g. "41.88,-87.63").'

# Needs a separator before it so "Columbus" keeps its "us".
_COUNTRY = re.compile(r"[,\s]\s*(?:usa|us|u\.s\.a\.?|u\.s\.?|united states(?: of america)?)$", re.IGNORECASE)


class PlaceError(ValueError):
    """Messages are safe to show the user."""


@dataclass(frozen=True)
class ResolvedPlace:
    query: str
    label: str
    lat: float
    lon: float


def parse_coordinates(text: str) -> tuple[float, float] | None:
    match = _COORDS.match(text)
    if match is None:
        return None
    lat, lon = float(match[1]), float(match[2])
    if not (US_LAT[0] <= lat <= US_LAT[1] and US_LON[0] <= lon <= US_LON[1]):
        raise PlaceError(f'"{text}" is not in the USA (send latitude first). {FORMAT_HINT}')
    return lat, lon


def parse_city_state(text: str) -> tuple[str, str]:
    """Also accepts trailing commas, a trailing "USA" and "Chicago IL" (2-letter code only)."""
    s = " ".join(text.split()).strip(" ,")
    s = _COUNTRY.sub("", s).strip(" ,")
    if not s:
        raise PlaceError(f"Enter a place. {FORMAT_HINT}")

    city, comma, state = s.rpartition(",")
    if not comma:
        city, _, state = s.rpartition(" ")
        if len(state) != 2 or state_code(state) is None:
            if state_code(s):
                raise PlaceError(f'Add the city before the state, e.g. "Chicago, IL". {FORMAT_HINT}')
            raise PlaceError(f'Add the state to "{s}", e.g. "{s}, IL". {FORMAT_HINT}')
    city = city.strip(" ,")
    if not city:
        raise PlaceError(f'Add the city before the state, e.g. "Chicago, IL". {FORMAT_HINT}')
    code = state_code(state)
    if code is None:
        raise PlaceError(f'"{state.strip()}" is not a US state. {FORMAT_HINT}')
    return city, code


def resolve_place(text: str) -> ResolvedPlace:
    if coords := parse_coordinates(text):
        lat, lon = coords
        near = nearest_place(lat, lon)
        label = f"{lat}, {lon}" + (f" (near {near})" if near else "")
        return ResolvedPlace(query=text, label=label, lat=lat, lon=lon)

    city, code = parse_city_state(text)
    from fuel.models import Place

    place = Place.objects.filter(state=code, name_key=name_key(city)).first()
    if place is None:
        raise PlaceError(f'Could not find "{city}, {code}". Check the spelling, or send "lat,lon".')
    return ResolvedPlace(query=text, label=f"{place.name}, {code}", lat=place.lat, lon=place.lon)


SEARCH_LIMIT = 8


def _split_state(text: str) -> tuple[str, str | None]:
    s = _COUNTRY.sub("", " ".join(text.split()).strip(" ,")).strip(" ,")
    city, comma, rest = s.rpartition(",")
    if comma:
        return city.strip(), state_code(rest)
    city, _, last = s.rpartition(" ")
    if city and len(last) == 2 and state_code(last):
        return city, state_code(last)
    return s, None


# The Gazetteer has no population, and area alone ranks "Chicken CDP, AK" above real cities.
_CITY_WORDS = (" city", " town", " village", " borough", " municipality", " city and borough")
_TOWNSHIP_WORDS = (" township", " charter township", " plantation")


def _tier():
    from django.db.models import Case, IntegerField, Q, Value, When

    def ends_with_any(words):
        q = Q()
        for word in words:
            q |= Q(name__iendswith=word)
        return q

    return Case(
        When(ends_with_any(_CITY_WORDS), then=Value(0)),
        When(ends_with_any(_TOWNSHIP_WORDS), then=Value(1)),
        default=Value(2),
        output_field=IntegerField(),
    )


def search_places(text: str, limit: int = SEARCH_LIMIT) -> list[dict]:
    """Every result's `query` resolves back to the same place."""
    from django.db.models import Case, IntegerField, Value, When

    from fuel.models import Place

    city, state = _split_state(text)
    key = name_key(city)
    if len(key) < 2:
        return []
    rows = Place.objects.filter(name_key__startswith=key)
    if state:
        rows = rows.filter(state=state)
    exact = Case(When(name_key=key, then=Value(0)), default=Value(1), output_field=IntegerField())
    rows = (rows.annotate(exact=exact, tier=_tier())
            .order_by("exact", "tier", "-area_sqmi")
            .values_list("state", "name_key", "name", "lat", "lon")[: limit * 3])

    # A record is stored under several names ("boisecity", "boise"): suggest it once.
    results: dict[tuple, dict] = {}
    for st, row_key, name, lat, lon in rows:
        record = (st, name, lat, lon)
        typed = display_name(name, row_key)
        query = f"{typed}, {st}" if typed else f"{lat},{lon}"
        if record not in results:
            if len(results) == limit:
                continue
            results[record] = {"label": f"{name}, {st}", "query": query, "lat": lat, "lon": lon,
                               "_typed": bool(typed)}
        elif typed and not results[record]["_typed"]:
            results[record].update(query=query, _typed=True)
    return [{k: v for k, v in r.items() if k != "_typed"} for r in results.values()]


NEAR_BOX_DEG = 0.5
CITY_PREFERENCE_MILES = 10


def nearest_place(lat: float, lon: float) -> str | None:
    """Prefers a real city unless it is CITY_PREFERENCE_MILES farther than a CDP/township."""
    from fuel.geo import haversine_miles
    from fuel.models import Place

    rows = Place.objects.filter(
        lat__range=(lat - NEAR_BOX_DEG, lat + NEAR_BOX_DEG),
        lon__range=(lon - 1.5 * NEAR_BOX_DEG, lon + 1.5 * NEAR_BOX_DEG),
    ).values_list("state", "name_key", "name", "lat", "lon")

    def score(row):
        st, key, name, plat, plon = row
        is_city = name.lower().endswith(_CITY_WORDS)
        return float(haversine_miles(lat, lon, plat, plon)) + (0 if is_city else CITY_PREFERENCE_MILES)

    best = min(rows, key=score, default=None)
    if best is None:
        return None
    st, key, name, _, _ = best
    return f"{display_name(name, key) or name}, {st}"
