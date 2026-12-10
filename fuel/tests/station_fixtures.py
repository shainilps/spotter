"""A snapshot of the real station table, so matching tests run on real data without a DB.

Regenerate after changing the import (cleaning rules, Gazetteer matching):

    uv run python manage.py shell -c "from fuel.tests.station_fixtures import dump; dump()"
"""

import gzip
import json
from dataclasses import asdict
from pathlib import Path

from fuel.stations import Station, StationIndex

PATH = Path(__file__).parent / "fixtures" / "stations.json.gz"


def load_index() -> StationIndex:
    rows = json.loads(gzip.decompress(PATH.read_bytes()))
    return StationIndex([Station(**{**row, "highways": tuple(row["highways"])}) for row in rows])


def dump() -> None:
    """Write the current database's located stations to the fixture file."""
    from fuel.stations import get_station_index

    rows = [asdict(s) for s in get_station_index().stations]
    PATH.write_bytes(gzip.compress(json.dumps(rows, separators=(",", ":")).encode()))
    print(f"wrote {len(rows)} stations to {PATH} ({PATH.stat().st_size / 1e3:.0f} KB)")
