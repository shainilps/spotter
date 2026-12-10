"""Offline city -> coordinates lookup using the US Census Gazetteer files.

Two Census files are used (both free, public domain, in data/gazetteer/):

* Places: incorporated cities/towns/villages plus CDPs (unincorporated
  communities). Tried first.
* County subdivisions: townships and similar (e.g. Mahwah township, NJ),
  which are not "places". Used as the fallback.

Each record gives an "internal point" (a representative lat/lon inside the
place) and the land area, which later widens the match radius for big cities.
"""

import csv
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path

PLACE = "place"
COUNTY_SUBDIVISION = "county_subdivision"

# Type words the Census appends to names: "Houston city", "Jarrell CDP", "Mahwah township".
_PLACE_SUFFIX = re.compile(
    r"\s+(city and borough|consolidated government|metropolitan government|metro government"
    r"|unified government|urban county|municipality|borough|city|town|village|cdp)$"
)
_COUSUB_SUFFIX = re.compile(
    r"\s+(charter township|township|town|ccd|cdp|plantation|precinct|district|borough"
    r"|city|village|ut|gore|grant|location|purchase)$"
)
_ABBREVIATIONS = [
    (r"\bft\b", "fort"),
    (r"\bst\b", "saint"),
    (r"\bste\b", "sainte"),
    (r"\bmt\b", "mount"),
    (r"\bpt\b", "port"),
]


def name_key(name: str) -> str:
    """Comparison key: strip accents, lowercase, expand abbreviations, keep letters and digits.

    "Ft. Smith" -> "fortsmith", "Mc Calla" -> "mccalla", "Cañon City" -> "canoncity".
    """
    # NFKD splits "ñ" into "n" + a combining tilde; dropping non-ASCII then drops the tilde.
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = s.lower().replace(".", " ")
    for pattern, replacement in _ABBREVIATIONS:
        s = re.sub(pattern, replacement, s)
    return re.sub(r"[^a-z0-9]", "", s)


def _place_names(name: str, lsad: str) -> list[str]:
    """Names a place record should be findable by, best first.

    "Houston city"                                    -> ["houston"]
    "Carson City" (LSAD 00, no type suffix)           -> ["carson city"]
    "Town of Pecos city"                              -> ["pecos"]
    "Boise City city"                                 -> ["boise city", "boise"]
    "Nashville-Davidson metropolitan government (balance)" -> [..., "nashville"]
    """
    base = re.sub(r"\s*\(balance\)$", "", name.lower().strip())
    if lsad != "00":
        base = _PLACE_SUFFIX.sub("", base)
    base = re.sub(r"^(town|city|village) of\s+", "", base)
    names = [base]
    first_part = re.split(r"[-/]", base)[0].strip()  # consolidated city-counties
    if first_part != base:
        names.append(first_part)
    if base.endswith(" city"):  # official name already contains "City"
        names.append(base.removesuffix(" city"))
    return names


def display_name(census_name: str, key: str) -> str | None:
    """A typeable name for a Census record that looks up to `key` again, or None.

    "Chicago city" -> "Chicago", "Mahwah township" -> "Mahwah", "Carson City" -> "Carson City".
    Keeps the original capitalization; tries the same suffix rules the index uses.
    """
    base = re.sub(r"\s*\(balance\)$", "", census_name.strip(), flags=re.IGNORECASE)
    base = re.sub(r"^(town|city|village) of\s+", "", base, flags=re.IGNORECASE)
    options = [
        re.sub(_PLACE_SUFFIX.pattern, "", base, flags=re.IGNORECASE),
        re.sub(_COUSUB_SUFFIX.pattern, "", base, flags=re.IGNORECASE),
        base,
    ]
    first_part = re.split(r"[-/]", options[0])[0].strip()  # consolidated city-counties
    options.append(first_part)
    for option in options:
        if option and name_key(option) == key:
            return option
    return None


@dataclass(frozen=True)
class Location:
    lat: float
    lon: float
    area_sqmi: float
    source: str  # PLACE or COUNTY_SUBDIVISION
    name: str = ""  # official Census name, e.g. "Chicago city", "Mahwah township"


class Gazetteer:
    def __init__(self, place_rows: list[dict], cousub_rows: list[dict]):
        self._places = self._index(
            place_rows, lambda r: _place_names(r["NAME"], r.get("LSAD", "")), PLACE
        )
        self._cousubs = self._index(
            cousub_rows, lambda r: [_COUSUB_SUFFIX.sub("", r["NAME"].lower().strip())],
            COUNTY_SUBDIVISION,
        )

    @classmethod
    def from_zip_files(cls, place_zip: Path, cousub_zip: Path) -> "Gazetteer":
        return cls(_read_zipped_table(place_zip), _read_zipped_table(cousub_zip))

    def lookup(self, city: str, state: str) -> Location | None:
        key = (state.strip().upper(), name_key(city))
        return self._places.get(key) or self._cousubs.get(key)

    def entries(self) -> dict[tuple[str, str], Location]:
        """Every (state, name_key) -> Location that `lookup` can return, places winning.

        Saved to the Place table so request-time lookups give exactly the same answers.
        """
        return self._cousubs | self._places

    @staticmethod
    def _index(rows, names_of, source: str) -> dict[tuple[str, str], Location]:
        """Map (state, name_key) -> Location.

        A record's primary name always wins over another record's alias. When two
        records share a primary name (e.g. "Salem city" and "Salem CDP"), prefer an
        active government (FUNCSTAT "A") and then the larger land area.
        """
        best: dict[tuple[str, str], tuple[tuple, Location]] = {}
        for row in rows:
            location = Location(
                lat=float(row["INTPTLAT"]),
                lon=float(row["INTPTLONG"]),
                area_sqmi=float(row["ALAND_SQMI"]),
                source=source,
                name=row["NAME"],
            )
            for rank, name in enumerate(names_of(row)):
                key = (row["USPS"], name_key(name))
                score = (rank == 0, row.get("FUNCSTAT") == "A", location.area_sqmi)
                if key not in best or score > best[key][0]:
                    best[key] = (score, location)
        return {key: location for key, (_, location) in best.items()}


def _read_zipped_table(path: Path) -> list[dict]:
    """Read the single pipe-delimited .txt table inside a Census Gazetteer zip."""
    with zipfile.ZipFile(path) as archive:
        (member,) = [n for n in archive.namelist() if n.endswith(".txt")]
        with archive.open(member) as raw:
            text = io.TextIOWrapper(raw, encoding="utf-8")
            reader = csv.DictReader(text, delimiter="|")
            return [{k.strip(): v.strip() for k, v in row.items()} for row in reader]
