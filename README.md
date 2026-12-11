# Fuel route planner

A Django API that takes a start and a finish in the US and returns the route, where to buy fuel
along it, and what the fuel costs. The vehicle has a 500-mile range, does 10 mpg and starts with a
full tank. Prices come from `data/fuel-prices-for-be-assessment.csv`.

Each request makes one call to an external service: the route from OSRM. Everything else (place
lookup, station matching, the fuel plan) runs locally.

## Running it

Python 3.14. No API keys needed.

With uv:

```bash
uv sync
uv run python manage.py migrate
uv run python manage.py import_data
uv run python manage.py runserver
```

With pip:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py import_data
python manage.py runserver
```

With Docker (the database is built into the image):

```bash
docker compose up --build        # http://localhost:8080
```

`import_data` builds the station and place tables from the files in `data/`. It runs offline in
about 4 seconds and can be re-run; restart the server afterwards, since stations are loaded into
memory at startup.

The home page is a map: search for two places or click two points.

## API

```
GET  /api/route/?start=Chicago, IL&finish=Dallas, TX
POST /api/route/   {"start": "Chicago, IL", "finish": "Dallas, TX"}
```

`start` and `finish` accept `"City, ST"`, `"City, State"` or `"lat,lon"`. `stop_penalty` is
optional, see below.

Response, shortened:

```json
{
  "start": {
    "query": "Chicago, IL",
    "resolved": "Chicago city, IL",
    "lat": 41.837045,
    "lon": -87.684939
  },
  "finish": {
    "query": "Dallas, TX",
    "resolved": "Dallas city, TX",
    "lat": 32.793333,
    "lon": -96.766513
  },
  "distance_miles": 961.5,
  "duration_hours": 17.08,
  "fuel_stops": [
    {
      "mile": 313.0,
      "name": "HUCKS FOOD & FUEL #379",
      "address": "I-57, EXIT 53",
      "city": "Marion",
      "state": "IL",
      "lat": 37.736578,
      "lon": -88.958918,
      "price_per_gallon": 2.929,
      "gallons": 28.9,
      "cost": 84.65,
      "fuel_on_arrival_gallons": 18.7
    }
  ],
  "total_gallons": 46.15,
  "total_cost": 133.22,
  "stop_count": 4,
  "map_url": "http://localhost:8000/map/?start=Chicago%2C+IL&finish=Dallas%2C+TX",
  "geometry": { "encoding": "polyline6", "polyline": "..." }
}
```

Errors return `{"error": "..."}`:

- 400: missing or unreadable input, or a place that isn't found
- 422: no road route (e.g. to Hawaii), or a stretch longer than 500 miles with no station (the
  response says which miles)
- 502: the routing service is down or timed out

The `X-Cache` header says whether the answer was computed (`miss`), reused a cached route
(`route-hit`) or was fully cached (`plan-hit`).

`GET /api/places/?q=chic` returns the suggestions used by the map's search boxes.

## How it works

**Places.** Start and finish are resolved offline from the US Census Gazetteer files in
`data/gazetteer/`, which keeps routing to a single external call. The same files give each fuel
station its coordinates, since the price list only has an address and a city.

**Route.** OSRM is asked for turn-by-turn steps because each step names the highway it is on
(`I 57`, `US 70`).

**Matching.** A station's coordinates are its town's centre, which can be miles from the actual
exit, so distance alone is a poor test. A station counts as on the route if the route drives on a
highway named in its address within 3 miles plus the town's radius. Stations whose address names no
interstate or US highway need their town within 3 miles. On Chicago to Dallas a plain 10-mile radius
would take 189 stations; this rule keeps 131.

**Fuel plan.** The "fill or not" greedy from Khuller, Malekian and Mestre (2007): at each station,
if a cheaper one is within reach buy just enough to get there; otherwise, if the destination is
within reach, buy just enough to finish; otherwise fill up. It is optimal for a fixed route. Buying
only enough to reach the next station, the obvious approach, is not: it can't carry cheap fuel past
an expensive stretch.

| Trip                    | Stops | Fuel cost | Next-station approach |
| ----------------------- | ----- | --------- | --------------------- |
| Chicago to Dallas       | 4     | $133.22   | $148.61               |
| New York to Los Angeles | 16    | $705.78   | $802.46               |
| Seattle to Miami        | 18    | $844.50   | $950.59               |

**Cache.** Two layers: the OSRM route by coordinates, and the finished plan by coordinates, vehicle
and stop penalty. Re-importing prices invalidates the plans but keeps the routes. The cache is
file-based so all gunicorn workers share it; Django's in-memory cache is per process.

## Fewer stops

The cheapest plan often stops to buy a gallon or two to save a few cents. `stop_penalty` puts a
dollar cost on each stop, and the optimizer then minimises fuel cost plus penalty times stops. The
greedy is no longer optimal with a per-stop cost, so this uses dynamic programming. `total_cost` is
still the actual fuel cost.

New York to Los Angeles: 16 stops and $705.78 without a penalty; with `"stop_penalty": 5`, 6 stops
and $710.39. Six is the minimum for 2,810 miles on a 500-mile tank. The response's `penalty_effect`
shows this comparison.

## Assumptions

- The vehicle starts full, so trips under 500 miles need no stops and cost $0. Trips are one way.
- Stations listed more than once in the CSV keep their lowest price.
- Non-US rows (620, all Canadian) are dropped. 175 stations whose town isn't in the Census files are
  left out, leaving 6,451.
- No detour cost: a matched station is treated as being on the route.
- The CSV has only 8 stations in California, so trips into California buy their last fuel in Nevada
  or Arizona, and some trips inside California fail with a gap error.

## Performance

Measured on a laptop, gunicorn with 2 workers:

- first request for a trip: 1.8 to 2.2 s, almost all of it the OSRM call
- the same trip again: 3 to 6 ms
- a cached route with new prices or a new stop penalty: about 25 ms

Matching takes 8 to 24 ms, the optimizer under 1 ms (about 5 ms with a stop penalty).

## Tests

```bash
uv run python manage.py test
```

117 tests, none of which touch the network: OSRM responses are saved in `fuel/tests/fixtures/`. The
optimizer is compared with an exhaustive search on 5,000 random small trips, and the stop-penalty
version on 4,000 more. Matching is compared with a brute-force version on real routes.
