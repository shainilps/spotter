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

from fuel.gazetteer import display_name, name_key
from fuel.states import state_code

# Box around the 50 states (Hawaii's south tip to Alaska's north coast and the Aleutians).
# Rejects swapped "lon,lat" input and points elsewhere in the world.
US_LAT = (18.0, 72.0)
US_LON = (-180.0, -66.0)

_COORDS = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")

FORMAT_HINT = 'Use "City, ST" (e.g. "Chicago, IL") or "lat,lon" (e.g. "41.88,-87.63").'

# A trailing country, as map apps write it: "Chicago, IL, USA". Needs a comma or space before it,
# so a city ending in "us" ("Columbus") is left alone.
_COUNTRY = re.compile(r"[,\s]\s*(?:usa|us|u\.s\.a\.?|u\.s\.?|united states(?: of america)?)$", re.IGNORECASE)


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
    """City and state code from what people type.

    "Chicago, Illinois" -> ("Chicago", "IL"). The last comma separates the state. Also accepted:
    trailing commas ("Dallas, TX,"), a trailing country ("Chicago, IL, USA") and no comma when
    the last word is a state code ("Chicago IL", "New York NY").
    """
    s = " ".join(text.split()).strip(" ,")
    s = _COUNTRY.sub("", s).strip(" ,")
    if not s:
        raise PlaceError(f"Enter a place. {FORMAT_HINT}")

    city, comma, state = s.rpartition(",")
    if not comma:
        city, _, state = s.rpartition(" ")
        if len(state) != 2 or state_code(state) is None:  # no comma: only a 2-letter code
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
    """Coordinates for the text, or PlaceError with a message for the user."""
    if coords := parse_coordinates(text):
        lat, lon = coords
        near = nearest_place(lat, lon)
        label = f"{lat}, {lon}" + (f" (near {near})" if near else "")
        return ResolvedPlace(query=text, label=label, lat=lat, lon=lon)

    city, code = parse_city_state(text)
    from fuel.models import Place  # local import: the parsers above work without Django

    place = Place.objects.filter(state=code, name_key=name_key(city)).first()
    if place is None:
        raise PlaceError(f'Could not find "{city}, {code}". Check the spelling, or send "lat,lon".')
    return ResolvedPlace(query=text, label=f"{place.name}, {code}", lat=place.lat, lon=place.lon)


SEARCH_LIMIT = 8


def _split_state(text: str) -> tuple[str, str | None]:
    """ "dallas, tx" / "dallas tx" -> ("dallas", "TX"); an unfinished state is ignored."""
    s = _COUNTRY.sub("", " ".join(text.split()).strip(" ,")).strip(" ,")
    city, comma, rest = s.rpartition(",")
    if comma:
        return city.strip(), state_code(rest)
    city, _, last = s.rpartition(" ")
    if city and len(last) == 2 and state_code(last):
        return city, state_code(last)
    return s, None


# Ranking tiers by the Census type word at the end of the name. The Gazetteer has no population,
# and land area alone puts huge rural areas ("Chicken CDP", Alaska) above real cities.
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
        When(ends_with_any(_CITY_WORDS), then=Value(0)),  # incorporated cities/towns/villages
        When(ends_with_any(_TOWNSHIP_WORDS), then=Value(1)),  # townships (common in the Midwest/NE)
        default=Value(2),  # CDPs, CCDs, precincts: statistical areas
        output_field=IntegerField(),
    )


def search_places(text: str, limit: int = SEARCH_LIMIT) -> list[dict]:
    """Suggestions while typing: names starting with the text. Exact name first, then cities
    before townships before statistical areas (CDP/CCD), then larger first.

    Each result's `query` resolves back to the same place with `resolve_place`.
    """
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

    # One suggestion per Census record (a record is stored under several names, e.g. "Boise City
    # city" as both "boisecity" and "boise"); use a name that types back to it when there is one.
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


NEAR_BOX_DEG = 0.5  # search box around a point (~35 mi north-south)
CITY_PREFERENCE_MILES = 10  # a real city this much farther still beats a closer CDP/township


def nearest_place(lat: float, lon: float) -> str | None:
    """A readable name for a clicked point, e.g. "Joliet, IL". None if nothing within ~35 mi.

    Prefers an incorporated city/town over a statistical area (CDP, CCD) unless the city is
    more than CITY_PREFERENCE_MILES farther away. One query on a lat/lon box, no index needed
    (~5 ms on 47k rows).
    """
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
