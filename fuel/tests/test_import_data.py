import tempfile
import zipfile
from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase

from fuel.models import FuelStation, Place


class ImportDataCommandTests(TestCase):
    CSV = (
        "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"
        '7,WOODSHED OF BIG CABIN,"I-44, EXIT 283 & US-69",Big Cabin,OK,307,3.00733333\n'
        '20,PILOT TRAVEL CENTER #1243,"I-8, EXIT 119",Gila Bend,AZ,930,3.899\n'
        '20,PILOT #1243,"I-8, EXIT 119",Gila Bend,AZ,930,3.799\n'
        "99,SOME CANADIAN STOP,HWY-1,Calgary,AB,1,4.10\n"
        "50,MYSTERY STOP,SR-9,Nowhere,OK,1,3.50\n"
    )

    def _zip(self, folder: Path, name: str, header: str, lines: list[str]) -> Path:
        path = folder / f"{name}.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(f"{name}.txt", "\n".join([header, *lines]) + "\n")
        return path

    def test_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "prices.csv").write_text(self.CSV)
            places = self._zip(folder, "places", "USPS|NAME|LSAD|FUNCSTAT|ALAND_SQMI|INTPTLAT|INTPTLONG", [
                "OK|Big Cabin town|43|A|1.2|36.5|-95.2",
                "AZ|Gila Bend town|43|A|30.0|32.9|-112.7",
            ])
            cousubs = self._zip(folder, "cousubs", "USPS|NAME|FUNCSTAT|ALAND_SQMI|INTPTLAT|INTPTLONG", [
                "NJ|Mahwah township|A|25.6|41.1|-74.1",
                "PR|Adjuntas barrio|A|1.0|18.2|-66.7",  # territory: not saved
            ])
            for _ in range(2):  # re-running replaces the tables, never duplicates rows
                call_command("import_data", csv=folder / "prices.csv",
                             places=places, cousubs=cousubs, stdout=StringIO())

        places = {(p.state, p.name_key): p for p in Place.objects.all()}
        self.assertEqual(set(places), {("OK", "bigcabin"), ("AZ", "gilabend"), ("NJ", "mahwah")})
        self.assertEqual(places[("NJ", "mahwah")].name, "Mahwah township")
        self.assertEqual(places[("NJ", "mahwah")].source, "county_subdivision")

        self.assertEqual(FuelStation.objects.count(), 3)  # Canada dropped, duplicate merged
        self.assertFalse(FuelStation.objects.filter(state="AB").exists())

        pilot = FuelStation.objects.get(opis_id=20)
        self.assertEqual(pilot.price, Decimal("3.799"))  # lowest price wins

        cabin = FuelStation.objects.get(opis_id=7)
        self.assertEqual(cabin.highways, ["I44", "US69"])
        self.assertEqual((cabin.lat, cabin.lon, cabin.city_area_sqmi), (36.5, -95.2, 1.2))
        self.assertEqual(cabin.location_source, "place")

        mystery = FuelStation.objects.get(opis_id=50)
        self.assertIsNone(mystery.lat)
        self.assertEqual(mystery.location_source, "")
