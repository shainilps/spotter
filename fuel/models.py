from django.db import models


class FuelStation(models.Model):
    class LocationSource(models.TextChoices):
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
    state = models.CharField(max_length=2)
    name_key = models.CharField(max_length=100)  # fuel.gazetteer.name_key()
    name = models.CharField(max_length=150)
    lat = models.FloatField()
    lon = models.FloatField()
    area_sqmi = models.FloatField()
    source = models.CharField(max_length=20)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["state", "name_key"], name="unique_place_key"),
        ]

    def __str__(self) -> str:
        return f"{self.name}, {self.state}"
