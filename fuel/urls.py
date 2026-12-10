from django.urls import path

from fuel.views import RouteView

# Included under /api/ by config/urls.py (like FastAPI's include_router(prefix="/api")).
urlpatterns = [
    path("route/", RouteView.as_view(), name="route"),
]
