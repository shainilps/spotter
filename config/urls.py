from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from fuel.views import map_page

urlpatterns = [
    # query_string=True keeps ?start=&finish= (Django drops it by default).
    path('', RedirectView.as_view(pattern_name='map', query_string=True)),
    path('admin/', admin.site.urls),
    path('api/', include('fuel.urls')),
    path('map/', map_page, name='map'),
]
