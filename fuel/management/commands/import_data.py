"""Build the Place and FuelStation tables from data/ (offline, ~4 s, safe to re-run)."""

import csv
from collections import Counter
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from fuel.caching import new_data_version
from fuel.gazetteer import Gazetteer
from fuel.highways import parse_highways
from fuel.models import FuelStation, Place
from fuel.states import US_STATES

DATA_DIR = Path(settings.BASE_DIR) / "data"


class Command(BaseCommand):
    help = "Build the Place table from the Census Gazetteer and the FuelStation table from the price CSV."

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

        places = [
            Place(state=state, name_key=key, name=loc.name, lat=loc.lat, lon=loc.lon,
                  area_sqmi=loc.area_sqmi, source=loc.source)
            for (state, key), loc in gazetteer.entries().items()
            if state in US_STATES
        ]

        with transaction.atomic():
            Place.objects.all().delete()
            Place.objects.bulk_create(places, batch_size=2000)
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations, batch_size=1000)
        new_data_version()

        total = len(stations)
        with_highway = sum(1 for s in stations if s.highways)
        self.stdout.write(f"Place names saved:       {len(places)}")
        self.stdout.write(f"CSV rows read:           {len(rows) + non_us}")
        self.stdout.write(f"Non-US rows dropped:     {non_us}")
        self.stdout.write(f"Duplicate rows merged:   {len(rows) - total}")
        self.stdout.write(f"Stations saved:          {total}")
        for source in ("place", "county_subdivision", "not found"):
            n = sources[source]
            self.stdout.write(f"  located via {source:<19} {n:5d} ({n / total:.1%})")
        self.stdout.write(f"  with an I-/US- highway   {with_highway:5d} ({with_highway / total:.1%})")
        self.stdout.write("Cached plans invalidated (cached routes kept). Restart the server.")
        self.stdout.write(self.style.SUCCESS("Import complete."))

    @staticmethod
    def _read_us_rows(path: Path) -> tuple[list[dict], int]:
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
        """When an OPIS ID is listed more than once, keep its lowest price."""
        cheapest: dict[str, dict] = {}
        for row in rows:
            opis_id = row["OPIS Truckstop ID"]
            if opis_id not in cheapest or Decimal(row["Retail Price"]) < Decimal(
                cheapest[opis_id]["Retail Price"]
            ):
                cheapest[opis_id] = row
        return list(cheapest.values())
