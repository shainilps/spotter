import random
from decimal import Decimal

from django.test import SimpleTestCase

from fuel.matching import match_stations
from fuel.optimizer import NoFeasiblePlan, PricePoint, Purchase, plan_fuel, summarize
from fuel.routing import parse_osrm_route
from fuel.tests import osrm_fixtures, station_fixtures

RANGE, MPG = 500, 10  # the API's vehicle: 50-gallon tank


def stations(*mile_price):
    return [PricePoint(mile, price, key) for key, (mile, price) in enumerate(mile_price)]


def raw_cost(purchases: list[Purchase]) -> float:
    return sum(p.gallons * p.price for p in purchases)


def naive_hop_by_hop(points, distance, range_miles, mpg, start_fuel):
    """The common approach: at each station buy only enough to reach the next stop."""
    on_trip = [s for s in points if s.mile < distance]
    stops = sorted(on_trip, key=lambda s: s.mile) + [PricePoint(distance, 0, -1)]
    fuel, here, cost = start_fuel, 0.0, 0.0
    for nxt in stops:
        fuel -= (nxt.mile - here) / mpg
        here = nxt.mile
        if nxt.key == -1:
            break
        following = next(s.mile for s in stops if s.mile > here)
        buy = max((following - here) / mpg - fuel, 0)
        cost += buy * nxt.price
        fuel += buy
    return cost


def check_feasible(test, purchases, points, distance, range_miles, mpg, start_fuel):
    """Replay the plan: the tank never runs dry or overflows, and the trip is completed."""
    tank = range_miles / mpg
    bought = {(p.mile, p.key): p.gallons for p in purchases}
    fuel, here = start_fuel, 0.0
    for s in sorted(points, key=lambda s: (s.mile, s.key)) + [PricePoint(distance, 0, -1)]:
        if s.mile > distance:
            continue
        fuel -= (s.mile - here) / mpg
        here = s.mile
        test.assertGreaterEqual(fuel, -1e-6, f"ran dry before mile {s.mile}")
        fuel += bought.pop((s.mile, s.key), 0.0)
        test.assertLessEqual(fuel, tank + 1e-6, f"tank overflows at mile {s.mile}")
    test.assertEqual(bought, {}, "bought at a station that isn't on the trip")


def exhaustive_optimum(points, distance, tank, start_fuel):
    """Exact cheapest cost by trying every whole-gallon purchase at every station.

    mpg = 1 and whole-mile positions, so gallons are whole numbers too. Every station is
    considered separately (no "cheapest per mile" shortcut). None = no feasible plan.
    """
    best = {start_fuel: 0.0}  # fuel in tank -> cheapest cost so far
    here = 0
    for s in sorted(points, key=lambda s: s.mile):
        d = s.mile - here
        here = s.mile
        arrived = {f - d: c for f, c in best.items() if f - d >= 0}
        best = {}
        for f, c in arrived.items():
            for buy in range(tank - f + 1):
                g = f + buy
                cost = c + buy * s.price
                if cost < best.get(g, float("inf")):
                    best[g] = cost
    finals = [c for f, c in best.items() if f >= distance - here]
    return min(finals) if finals else None


class WorkedExampleTests(SimpleTestCase):
    """The example from planning: A $3.00 @0 (empty tank), B $4.50 @450, C $3.20 @800, end 1000."""

    POINTS = stations((0, 3.00), (450, 4.50), (800, 3.20))

    def test_greedy_carries_cheap_fuel_past_the_expensive_station(self):
        plan = summarize(plan_fuel(self.POINTS, 1000, RANGE, MPG, start_fuel=0))
        self.assertEqual([(p.mile, p.gallons) for p in plan.purchases], [(0, 50), (450, 30), (800, 20)])
        self.assertEqual(plan.costs, [Decimal("150.00"), Decimal("135.00"), Decimal("64.00")])
        self.assertEqual(plan.total_cost, Decimal("349.00"))
        self.assertEqual(plan.purchases[1].fuel_on_arrival, 5)

    def test_naive_hop_by_hop_costs_more(self):
        self.assertAlmostEqual(naive_hop_by_hop(self.POINTS, 1000, RANGE, MPG, 0), 356.50)


class RuleTests(SimpleTestCase):
    def test_short_trip_needs_no_fuel(self):
        # Starts with a full tank: anything up to 500 miles is free.
        self.assertEqual(plan_fuel(stations((100, 3.0)), 499, RANGE, MPG), [])
        self.assertEqual(plan_fuel(stations((100, 3.0)), 500, RANGE, MPG), [])
        self.assertEqual(plan_fuel([], 300, RANGE, MPG), [])

    def test_just_over_the_range_buys_a_little(self):
        [p] = plan_fuel(stations((250, 3.0)), 501, RANGE, MPG)
        self.assertAlmostEqual(p.gallons, 0.1)

    def test_forced_to_buy_expensive_fuel(self):
        # The only station reachable from the start is expensive; buy only what reaches cheap Y.
        plan = summarize(plan_fuel(stations((450, 5.00), (900, 3.00)), 1300, RANGE, MPG))
        self.assertEqual([(p.price, p.gallons) for p in plan.purchases], [(5.00, 40), (3.00, 40)])
        self.assertEqual(plan.total_cost, Decimal("320.00"))

    def test_fills_up_when_this_is_the_cheapest_in_reach(self):
        # Cheap at 400, dear at 800; destination 1200. Arrive at 400 with 10 gal, fill up (+40).
        # Arrive at 800 with 10 gal; 400 mi to go needs 40, so buy only the missing 30 there.
        purchases = plan_fuel(stations((400, 3.00), (800, 4.00)), 1200, RANGE, MPG)
        self.assertEqual([(p.mile, round(p.gallons, 6)) for p in purchases], [(400, 40), (800, 30)])

    def test_same_mile_keeps_the_cheapest(self):
        [p] = plan_fuel(stations((450, 3.50), (450, 3.20), (450, 3.90)), 700, RANGE, MPG)
        self.assertEqual((p.key, p.price), (1, 3.20))

    def test_stations_at_or_past_the_destination_are_ignored(self):
        # Trip of 700: at mile 300 buy just enough to finish (20 gal). Treating the $1 station
        # past the destination (mile 750) as a target would buy 25.
        [p] = plan_fuel(stations((300, 3.0), (700, 1.0), (750, 1.0)), 700, RANGE, MPG)
        self.assertEqual((p.mile, round(p.gallons, 6)), (300, 20))

    def test_gap_errors_name_the_miles(self):
        for points, distance, gap in [
            (stations((600, 3.0)), 900, (0, 600)),  # start -> first station
            (stations((300, 3.0), (900, 3.0)), 1000, (300, 900)),  # between stations
            (stations((300, 3.0)), 1000, (300, 1000)),  # last station -> destination
        ]:
            with self.subTest(gap=gap), self.assertRaises(NoFeasiblePlan) as caught:
                plan_fuel(points, distance, RANGE, MPG)
            self.assertEqual((caught.exception.from_mile, caught.exception.to_mile), gap)
            self.assertIn(f"mile {gap[0]} and mile {gap[1]}", str(caught.exception))

    def test_exactly_one_range_apart_is_reachable(self):
        purchases = plan_fuel(stations((500, 3.0), (1000, 3.0)), 1500, RANGE, MPG)
        self.assertAlmostEqual(sum(p.gallons for p in purchases), 100)


class SummarizeTests(SimpleTestCase):
    def test_costs_round_half_up_and_total_adds_the_rounded_costs(self):
        purchases = [Purchase(100, 3.00, 0, 0.125, 0), Purchase(200, 3.00, 1, 0.125, 0)]
        plan = summarize(purchases)
        self.assertEqual(plan.costs, [Decimal("0.38"), Decimal("0.38")])  # 0.375 each
        self.assertEqual(plan.total_cost, Decimal("0.76"))  # what the receipts add up to
        self.assertEqual(summarize([]).total_cost, Decimal("0.00"))


class RandomizedAgainstExhaustiveSearch(SimpleTestCase):
    def test_greedy_matches_the_exact_optimum(self):
        rng = random.Random(2026)
        checked = infeasible = 0
        for _ in range(5000):
            tank = rng.randint(3, 12)  # mpg 1: tank gallons = range miles
            distance = rng.randint(1, 45)
            start_fuel = rng.randint(0, tank)
            points = [PricePoint(rng.randint(0, distance), rng.choice([1.0, 1.5, 2.0, 2.25, 3.0, 4.0]), k)
                      for k in range(rng.randint(0, 12))]

            expected = exhaustive_optimum(points, distance, tank, start_fuel)
            if expected is None:
                with self.assertRaises(NoFeasiblePlan):
                    plan_fuel(points, distance, tank, 1, start_fuel=start_fuel)
                infeasible += 1
                continue
            purchases = plan_fuel(points, distance, tank, 1, start_fuel=start_fuel)
            self.assertAlmostEqual(raw_cost(purchases), expected, places=6,
                                   msg=f"{points=} {distance=} {tank=} {start_fuel=}")
            check_feasible(self, purchases, points, distance, tank, 1, start_fuel)
            checked += 1
        # Seeded, so the counts are fixed (1,909 / 3,091); these only guard against a test that
        # quietly checks nothing.
        self.assertGreater(checked, 1500)
        self.assertGreater(infeasible, 1000)  # the error path is exercised too


class RealRouteTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.index = station_fixtures.load_index()

    def test_plans_on_real_routes(self):
        for name in ("chicago_dallas", "nyc_la", "seattle_miami"):
            with self.subTest(name):
                route = parse_osrm_route(osrm_fixtures.load(name)["body"])
                points = [PricePoint(m.mile, float(self.index.price[m.index]), m.index)
                          for m in match_stations(route, self.index)]
                purchases = plan_fuel(points, route.distance_miles, RANGE, MPG)
                check_feasible(self, purchases, points, route.distance_miles, RANGE, MPG, RANGE / MPG)

                # Starts full and arrives empty: buys exactly the fuel beyond the first tank.
                total = sum(p.gallons for p in purchases)
                self.assertAlmostEqual(total, (route.distance_miles - RANGE) / MPG, places=6)
                # Never worse than buying just enough to reach the next station each time.
                naive = naive_hop_by_hop(points, route.distance_miles, RANGE, MPG, RANGE / MPG)
                self.assertLessEqual(raw_cost(purchases), naive + 1e-6)
