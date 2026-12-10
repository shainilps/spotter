"""Load the OPIS fuel price CSV into the FuelStation table.

    uv run python manage.py import_stations

Steps: read CSV -> keep US rows -> merge duplicate station IDs (lowest price
wins) -> parse highways from the address -> look up coordinates in the Census
Gazetteer -> replace the table contents in one transaction.

Runs fully offline in a few seconds, so it is safe to re-run any time.
"""

import csv
from collections import Counter
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from fuel.gazetteer import Gazetteer
from fuel.highways import parse_highways
from fuel.models import FuelStation

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL",
    "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE",
    "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD",
    "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
}

DATA_DIR = Path(settings.BASE_DIR) / "data"


class Command(BaseCommand):
    help = "Import fuel stations from the OPIS price CSV and locate them with the Census Gazetteer."

    def add_arguments(self, parser):
        parser.add_argument(
            "--csv",
            type=Path,
            default=DATA_DIR / "fuel-prices-for-be-assessment.csv",
            help="Path to the fuel price CSV.",
        )
        parser.add_argument(
            "--places", type=Path, default=DATA_DIR / "gazetteer" / "2025_Gaz_place_national.zip"
        )
        parser.add_argument(
            "--cousubs", type=Path, default=DATA_DIR / "gazetteer" / "2025_Gaz_cousubs_national.zip"
        )

    def handle(self, *args, **options):
        for key in ("csv", "places", "cousubs"):
            if not options[key].exists():
                raise CommandError(f"File not found: {options[key]}")

        rows, non_us = self._read_us_rows(options["csv"])
        merged = self._merge_duplicates(rows)
        gazetteer = Gazetteer.from_zip_files(options["places"], options["cousubs"])

        stations = []
        sources: Counter[str] = Counter()
        for row in merged:
            location = gazetteer.lookup(row["City"], row["State"])
            sources[location.source if location else "not found"] += 1
            stations.append(
                FuelStation(
                    opis_id=int(row["OPIS Truckstop ID"]),
                    name=row["Truckstop Name"],
                    address=row["Address"],
                    city=row["City"],
                    state=row["State"],
                    price=Decimal(row["Retail Price"]),
                    highways=parse_highways(row["Address"]),
                    lat=location.lat if location else None,
                    lon=location.lon if location else None,
                    city_area_sqmi=location.area_sqmi if location else None,
                    location_source=location.source if location else "",
                )
            )

        with transaction.atomic():  # all or nothing: never leave a half-imported table
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations, batch_size=1000)

        total = len(stations)
        with_highway = sum(1 for s in stations if s.highways)
        self.stdout.write(f"CSV rows read:           {len(rows) + non_us}")
        self.stdout.write(f"Non-US rows dropped:     {non_us}")
        self.stdout.write(f"Duplicate rows merged:   {len(rows) - total}")
        self.stdout.write(f"Stations saved:          {total}")
        for source in ("place", "county_subdivision", "not found"):
            n = sources[source]
            self.stdout.write(f"  located via {source:<19} {n:5d} ({n / total:.1%})")
        self.stdout.write(f"  with an I-/US- highway   {with_highway:5d} ({with_highway / total:.1%})")
        self.stdout.write(self.style.SUCCESS("Import complete."))

    @staticmethod
    def _read_us_rows(path: Path) -> tuple[list[dict], int]:
        """Return (US rows with whitespace stripped, number of non-US rows skipped)."""
        rows, non_us = [], 0
        with path.open(newline="", encoding="utf-8") as f:
            for raw in csv.DictReader(f):
                row = {k.strip(): (v or "").strip() for k, v in raw.items()}
                if row["State"].upper() in US_STATES:
                    rows.append(row)
                else:
                    non_us += 1
        return rows, non_us

    @staticmethod
    def _merge_duplicates(rows: list[dict]) -> list[dict]:
        """One row per OPIS ID; when an ID is listed more than once, keep its lowest price."""
        cheapest: dict[str, dict] = {}
        for row in rows:
            opis_id = row["OPIS Truckstop ID"]
            if opis_id not in cheapest or Decimal(row["Retail Price"]) < Decimal(
                cheapest[opis_id]["Retail Price"]
            ):
                cheapest[opis_id] = row
        return list(cheapest.values())
