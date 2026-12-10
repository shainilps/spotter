"""Cheapest fuel plan along a fixed route: where to stop and how many gallons to buy.

"Fill or not" greedy (Khuller, Malekian & Mestre, "To fill or not to fill: the gas station
problem", 2007), optimal for a fixed route. Drive past the stations in order; at each one,
looking only as far as a full tank reaches:

1. A cheaper station is in reach -> buy just enough to get to the first one (maybe nothing).
2. Otherwise the destination is in reach -> buy just enough to finish.
3. Otherwise this is the cheapest fuel in reach -> fill the tank.

Rule 3 is what carries cheap fuel forward past expensive stations; buying only enough to
reach the next station each time cannot do that.

The vehicle starts with a full tank (free fuel), so a trip shorter than the range has no stops.
Money is rounded only when building the output (`summarize`). No Django imports.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from itertools import takewhile

EPS = 1e-9  # float slack when comparing fuel amounts
CENT = Decimal("0.01")


@dataclass(frozen=True)
class PricePoint:
    """A station on the route, as the optimizer sees it."""

    mile: float
    price: float  # $/gallon
    key: int  # caller's id for the station (index into the StationIndex)


@dataclass(frozen=True)
class Purchase:
    mile: float
    price: float
    key: int
    gallons: float
    fuel_on_arrival: float  # gallons left in the tank when reaching this station


@dataclass(frozen=True)
class FuelPlan:
    purchases: list[Purchase]
    costs: list[Decimal]  # per purchase, rounded to cents
    total_gallons: float
    total_cost: Decimal  # sum of the rounded per-stop costs, like adding up receipts


class NoFeasiblePlan(Exception):
    """Some stretch of the route is longer than the range and has no station."""

    def __init__(self, from_mile: float, to_mile: float, range_miles: float):
        self.from_mile, self.to_mile, self.range_miles = from_mile, to_mile, range_miles
        super().__init__(
            f"No fuel station between mile {from_mile:.0f} and mile {to_mile:.0f} "
            f"({to_mile - from_mile:.0f} miles); the vehicle's range is {range_miles:.0f} miles."
        )


def cheapest_per_mile(stations: list[PricePoint]) -> list[PricePoint]:
    """Sorted by mile, keeping only the cheapest station at each mile (same town)."""
    best: dict[float, PricePoint] = {}
    for s in stations:
        if s.mile not in best or (s.price, s.key) < (best[s.mile].price, best[s.mile].key):
            best[s.mile] = s
    return [best[m] for m in sorted(best)]


def check_gaps(
    stations: list[PricePoint], distance: float, range_miles: float, start_range: float | None = None
) -> None:
    """Raise NoFeasiblePlan for the first stretch the vehicle can't cover (start/end included).

    `start_range`: miles the starting fuel covers (default: a full tank).
    """
    stops = [0.0] + [s.mile for s in stations if 0 <= s.mile <= distance] + [distance]
    for k, (a, b) in enumerate(zip(stops, stops[1:])):
        limit = range_miles if k or start_range is None else min(start_range, range_miles)
        if b - a > limit + EPS:
            raise NoFeasiblePlan(a, b, limit)


def plan_fuel(
    stations: list[PricePoint],
    distance: float,
    range_miles: float,
    mpg: float,
    start_fuel: float | None = None,
) -> list[Purchase]:
    """The cheapest purchases for the trip. Raises NoFeasiblePlan if a gap is too long.

    `start_fuel`: gallons in the tank at mile 0; default (None) = full, the API's assumption.
    """
    tank = range_miles / mpg
    fuel = tank if start_fuel is None else min(start_fuel, tank)
    stations = [s for s in cheapest_per_mile(stations) if 0 <= s.mile < distance]
    check_gaps(stations, distance, range_miles, start_range=fuel * mpg)

    position = 0.0
    purchases: list[Purchase] = []

    for i, here in enumerate(stations):
        fuel -= (here.mile - position) / mpg
        position = here.mile
        arrival = max(fuel, 0.0)
        reach = here.mile + range_miles

        in_reach = takewhile(lambda s: s.mile <= reach + EPS, stations[i + 1:])
        cheaper = next((s for s in in_reach if s.price < here.price), None)
        if cheaper is not None:  # rule 1
            need = (cheaper.mile - here.mile) / mpg
        elif distance <= reach + EPS:  # rule 2
            need = (distance - here.mile) / mpg
        else:  # rule 3
            need = tank
        buy = min(max(need - fuel, 0.0), tank - fuel)

        if buy > EPS:
            purchases.append(Purchase(here.mile, here.price, here.key, buy, arrival))
            fuel += buy

    return purchases


def summarize(purchases: list[Purchase]) -> FuelPlan:
    """Round money once, at the output: cost per stop to cents, total = sum of those."""
    costs = [
        (Decimal(repr(p.gallons)) * Decimal(repr(p.price))).quantize(CENT, ROUND_HALF_UP)
        for p in purchases
    ]
    return FuelPlan(
        purchases=purchases,
        costs=costs,
        total_gallons=sum(p.gallons for p in purchases),
        total_cost=sum(costs, Decimal("0.00")),
    )
