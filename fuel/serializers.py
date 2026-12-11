from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    """Input validation only; responses are plain dicts (faster than serializers)."""

    start = serializers.CharField(max_length=200, help_text='"City, ST" or "lat,lon"')
    finish = serializers.CharField(max_length=200, help_text='"City, ST" or "lat,lon"')
    stop_penalty = serializers.DecimalField(
        max_digits=7, decimal_places=2, min_value=0, max_value=1000, required=False, default=0,
        help_text="Dollars added per fuel stop: trade a little fuel money for fewer stops (0 = cheapest)",
    )
