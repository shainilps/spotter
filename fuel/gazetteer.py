"""US Census Gazetteer lookup: places first, then county subdivisions (townships)."""

import csv
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path

PLACE = "place"
COUNTY_SUBDIVISION = "county_subdivision"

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
    """"Ft. Smith" -> "fortsmith", "Cañon City" -> "canoncity"."""
    # NFKD splits "ñ" into "n" + a combining tilde, which the ASCII encode drops.
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = s.lower().replace(".", " ")
    for pattern, replacement in _ABBREVIATIONS:
        s = re.sub(pattern, replacement, s)
    return re.sub(r"[^a-z0-9]", "", s)


def _place_names(name: str, lsad: str) -> list[str]:
    """"Boise City city" -> ["boise city", "boise"]; best first."""
    base = re.sub(r"\s*\(balance\)$", "", name.lower().strip())
    if lsad != "00":
        base = _PLACE_SUFFIX.sub("", base)
    base = re.sub(r"^(town|city|village) of\s+", "", base)
    names = [base]
    first_part = re.split(r"[-/]", base)[0].strip()  # "Nashville-Davidson"
    if first_part != base:
        names.append(first_part)
    if base.endswith(" city"):
        names.append(base.removesuffix(" city"))
    return names


def display_name(census_name: str, key: str) -> str | None:
    """"Chicago city" -> "Chicago", or None if no form looks up to `key` again."""
    base = re.sub(r"\s*\(balance\)$", "", census_name.strip(), flags=re.IGNORECASE)
    base = re.sub(r"^(town|city|village) of\s+", "", base, flags=re.IGNORECASE)
    options = [
        re.sub(_PLACE_SUFFIX.pattern, "", base, flags=re.IGNORECASE),
        re.sub(_COUSUB_SUFFIX.pattern, "", base, flags=re.IGNORECASE),
        base,
    ]
    first_part = re.split(r"[-/]", options[0])[0].strip()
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
    source: str
    name: str = ""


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
        return self._cousubs | self._places

    @staticmethod
    def _index(rows, names_of, source: str) -> dict[tuple[str, str], Location]:
        """Primary names beat aliases; then active governments; then larger area."""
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
    with zipfile.ZipFile(path) as archive:
        (member,) = [n for n in archive.namelist() if n.endswith(".txt")]
        with archive.open(member) as raw:
            text = io.TextIOWrapper(raw, encoding="utf-8")
            reader = csv.DictReader(text, delimiter="|")
            return [{k.strip(): v.strip() for k, v in row.items()} for row in reader]
