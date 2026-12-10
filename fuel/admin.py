from django.contrib import admin

from .models import FuelStation


@admin.register(FuelStation)
class FuelStationAdmin(admin.ModelAdmin):
    list_display = ("name", "city", "state", "price", "highways", "location_source")
    list_filter = ("location_source", "state")
    search_fields = ("name", "city", "address", "opis_id")
