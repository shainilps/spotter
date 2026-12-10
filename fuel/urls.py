from django.urls import path

from fuel.views import PlaceSearchView, RouteView

# Included under /api/ by config/urls.py (like FastAPI's include_router(prefix="/api")).
urlpatterns = [
    path("route/", RouteView.as_view(), name="route"),
    path("places/", PlaceSearchView.as_view(), name="places"),
]
