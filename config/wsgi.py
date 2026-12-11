import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

application = get_wsgi_application()

# Load the station grid at server start. manage.py commands never import this file.
from django.db import connections  # noqa: E402

from fuel.stations import get_station_index  # noqa: E402

get_station_index()
# gunicorn --preload forks after this: a SQLite connection must not cross the fork.
connections.close_all()
