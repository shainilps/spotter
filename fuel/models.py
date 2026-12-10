from django.db import models


class FuelStation(models.Model):
    """A truck stop and its retail fuel price, from the OPIS price list."""

    class LocationSource(models.TextChoices):
        # Values match fuel.gazetteer.PLACE / COUNTY_SUBDIVISION.
        PLACE = "place", "Census place (city, town, CDP)"
        COUNTY_SUBDIVISION = "county_subdivision", "Census county subdivision (township)"

    opis_id = models.IntegerField(unique=True)
    name = models.CharField(max_length=100)
    address = models.CharField(max_length=150)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2, db_index=True)
    price = models.DecimalField(max_digits=10, decimal_places=8)
    highways = models.JSONField(default=list, blank=True)
    lat = models.FloatField(null=True, blank=True)
    lon = models.FloatField(null=True, blank=True)
    city_area_sqmi = models.FloatField(null=True, blank=True)
    location_source = models.CharField(
        max_length=20, choices=LocationSource.choices, blank=True
    )

    class Meta:
        ordering = ["state", "city", "name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state}) ${self.price}"


class Place(models.Model):
    """A US city/town/township with its coordinates, from the Census Gazetteer.

    Used to turn a request's "Chicago, IL" into coordinates without an online geocoder.
    One row per (state, name_key); a Census record appears under each name it is known by
    ("Boise City city" is stored as both "boisecity" and "boise").
    """

    state = models.CharField(max_length=2)
    name_key = models.CharField(max_length=100)  # fuel.gazetteer.name_key(), e.g. "fortsmith"
    name = models.CharField(max_length=150)  # official Census name, e.g. "Fort Smith city"
    lat = models.FloatField()
    lon = models.FloatField()
    area_sqmi = models.FloatField()
    source = models.CharField(max_length=20)  # fuel.gazetteer.PLACE or COUNTY_SUBDIVISION

    class Meta:
        # The unique constraint is also the index the lookup uses.
        constraints = [
            models.UniqueConstraint(fields=["state", "name_key"], name="unique_place_key"),
        ]

    def __str__(self) -> str:
        return f"{self.name}, {self.state}"
