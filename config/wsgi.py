"""
WSGI config for config project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

application = get_wsgi_application()

# Warm-up: load the stations + grid now (~80 ms) instead of on the first request.
# Only the web server imports this file (runserver, gunicorn), never manage.py commands.
from fuel.stations import get_station_index  # noqa: E402  (needs Django set up first)

get_station_index()
