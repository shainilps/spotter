from django.urls import path

from fuel.views import PlaceSearchView, RouteView

urlpatterns = [
    path("route/", RouteView.as_view(), name="route"),
    path("places/", PlaceSearchView.as_view(), name="places"),
]
