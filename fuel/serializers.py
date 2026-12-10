from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    """Validates the request input only (like a FastAPI/pydantic request model).

    The response is built as a plain dict in the view: DRF serializers are slow for output.
    """

    start = serializers.CharField(max_length=200, help_text='"City, ST" or "lat,lon"')
    finish = serializers.CharField(max_length=200, help_text='"City, ST" or "lat,lon"')
