"""Fuel plan along a fixed route.

stop_penalty == 0: "fill or not" greedy (Khuller, Malekian & Mestre 2007), optimal for cost.
stop_penalty > 0: dynamic programming over fuel cost + penalty x stops.
"""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from itertools import takewhile

EPS = 1e-9
CENT = Decimal("0.01")


@dataclass(frozen=True)
class PricePoint:
    mile: float
    price: float
    key: int


@dataclass(frozen=True)
class Purchase:
    mile: float
    price: float
    key: int
    gallons: float
    fuel_on_arrival: float


@dataclass(frozen=True)
class FuelPlan:
    purchases: list[Purchase]
    costs: list[Decimal]
    total_gallons: float
    total_cost: Decimal


class NoFeasiblePlan(Exception):
    def __init__(self, from_mile: float, to_mile: float, range_miles: float):
        self.from_mile, self.to_mile, self.range_miles = from_mile, to_mile, range_miles
        super().__init__(
            f"No fuel station between mile {from_mile:.0f} and mile {to_mile:.0f} "
            f"({to_mile - from_mile:.0f} miles); the vehicle's range is {range_miles:.0f} miles."
        )


def cheapest_per_mile(stations: list[PricePoint]) -> list[PricePoint]:
    best: dict[float, PricePoint] = {}
    for s in stations:
        if s.mile not in best or (s.price, s.key) < (best[s.mile].price, best[s.mile].key):
            best[s.mile] = s
    return [best[m] for m in sorted(best)]


def check_gaps(
    stations: list[PricePoint], distance: float, range_miles: float, start_range: float | None = None
) -> None:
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
    stop_penalty: float = 0.0,
) -> list[Purchase]:
    """start_fuel=None means a full tank."""
    tank = range_miles / mpg
    fuel = tank if start_fuel is None else min(start_fuel, tank)
    stations = [s for s in cheapest_per_mile(stations) if 0 <= s.mile < distance]
    check_gaps(stations, distance, range_miles, start_range=fuel * mpg)
    if stop_penalty > 0:
        return _plan_with_stop_penalty(stations, distance, mpg, tank, fuel, stop_penalty)

    position = 0.0
    purchases: list[Purchase] = []

    for i, here in enumerate(stations):
        fuel -= (here.mile - position) / mpg
        position = here.mile
        arrival = max(fuel, 0.0)
        reach = here.mile + range_miles

        in_reach = takewhile(lambda s: s.mile <= reach + EPS, stations[i + 1:])
        cheaper = next((s for s in in_reach if s.price < here.price), None)
        if cheaper is not None:
            need = (cheaper.mile - here.mile) / mpg
        elif distance <= reach + EPS:
            need = (distance - here.mile) / mpg
        else:
            need = tank
        buy = min(max(need - fuel, 0.0), tank - fuel)

        if buy > EPS:
            purchases.append(Purchase(here.mile, here.price, here.key, buy, arrival))
            fuel += buy

    return purchases


@dataclass
class _State:
    station: int  # -1 = start, len(stations) = destination
    fuel: float
    cost: float
    parent: "_State | None"
    bought: float  # at the parent's station


def _plan_with_stop_penalty(
    stations: list[PricePoint], distance: float, mpg: float, tank: float, start_fuel: float,
    penalty: float,
) -> list[Purchase]:
    """Optimal plans only ever fill the tank or buy just enough to arrive empty at the next
    stop, so arrival fuel is 0 or "full minus distance since the last fill": few states."""
    n = len(stations)
    miles = [s.mile for s in stations]
    reach_miles = tank * mpg
    arrivals: list[list[_State]] = [[] for _ in range(n)]
    best_finish: _State | None = None

    def finish_with(state: _State) -> None:
        nonlocal best_finish
        if best_finish is None or state.cost < best_finish.cost - EPS:
            best_finish = state

    start = _State(-1, start_fuel, 0.0, None, 0.0)
    for m in range(bisect_right(miles, start_fuel * mpg + EPS)):
        arrivals[m].append(_State(m, start_fuel - miles[m] / mpg, 0.0, start, 0.0))
    if distance / mpg <= start_fuel + EPS:
        finish_with(_State(n, start_fuel - distance / mpg, 0.0, start, 0.0))

    for j in range(n):
        here = arrivals[j]
        if not here:
            continue
        price, mile = stations[j].price, miles[j]
        last = bisect_right(miles, mile + reach_miles + EPS)

        filler = min(here, key=lambda s: s.cost + price * (tank - s.fuel))
        fill = tank - filler.fuel
        if fill > EPS:
            fill_cost = filler.cost + price * fill + penalty
            for m in range(j + 1, last):
                arrivals[m].append(_State(m, tank - (miles[m] - mile) / mpg, fill_cost, filler, fill))

        # Buying just enough costs (s.cost - price*s.fuel) + price*need: prefix-min over fuel.
        by_fuel = sorted(here, key=lambda s: s.fuel)
        fuels = [s.fuel for s in by_fuel]
        prefix: list[_State] = []
        for s in by_fuel:
            if not prefix or s.cost - price * s.fuel < prefix[-1].cost - price * prefix[-1].fuel:
                prefix.append(s)
            else:
                prefix.append(prefix[-1])

        def cheapest_short_of(need: float) -> _State | None:
            k = bisect_left(fuels, need - EPS)
            return prefix[k - 1] if k else None

        for m in range(j + 1, last):
            need = (miles[m] - mile) / mpg
            if (s := cheapest_short_of(need)) is not None:
                cost = s.cost + price * (need - s.fuel) + penalty
                arrivals[m].append(_State(m, 0.0, cost, s, need - s.fuel))

        # No "drive through to the finish" case: the fuel's source could buy just enough instead.
        need = (distance - mile) / mpg
        if need <= tank + EPS and (s := cheapest_short_of(need)) is not None:
            finish_with(_State(n, 0.0, s.cost + price * (need - s.fuel) + penalty, s, need - s.fuel))

    if best_finish is None:
        raise NoFeasiblePlan(0.0, distance, reach_miles)

    purchases: list[Purchase] = []
    state = best_finish
    while state.parent is not None:
        parent = state.parent
        if state.bought > EPS and parent.station >= 0:
            s = stations[parent.station]
            purchases.append(Purchase(s.mile, s.price, s.key, state.bought, max(parent.fuel, 0.0)))
        state = parent
    purchases.reverse()
    return purchases


def min_stops(stations: list[PricePoint], distance: float, range_miles: float) -> int:
    miles = sorted({s.mile for s in stations if 0 <= s.mile < distance})
    position, stops = 0.0, 0
    while position + range_miles < distance - EPS:
        k = bisect_right(miles, position + range_miles + EPS) - 1
        if k < 0 or miles[k] <= position:
            raise NoFeasiblePlan(position, distance, range_miles)
        position, stops = miles[k], stops + 1
    return stops


def summarize(purchases: list[Purchase]) -> FuelPlan:
    """Total = sum of the per-stop costs rounded to cents, like adding up receipts."""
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
