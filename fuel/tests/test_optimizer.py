import random
from decimal import Decimal

from django.test import SimpleTestCase

from fuel.matching import match_stations
from fuel.optimizer import (
    NoFeasiblePlan, PricePoint, Purchase, _plan_with_stop_penalty, cheapest_per_mile, min_stops, plan_fuel,
    summarize,
)
from fuel.routing import parse_osrm_route
from fuel.tests import osrm_fixtures, station_fixtures

RANGE, MPG = 500, 10


def stations(*mile_price):
    return [PricePoint(mile, price, key) for key, (mile, price) in enumerate(mile_price)]


def raw_cost(purchases: list[Purchase]) -> float:
    return sum(p.gallons * p.price for p in purchases)


def naive_hop_by_hop(points, distance, range_miles, mpg, start_fuel):
    """Buy only enough to reach the next stop (the common approach)."""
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


def exhaustive_optimum(points, distance, tank, start_fuel, penalty=0.0):
    """Exact optimum by trying every whole-gallon purchase (mpg 1, whole miles)."""
    best = {start_fuel: 0.0}  # fuel -> cost
    here = 0
    for s in sorted(points, key=lambda s: s.mile):
        d = s.mile - here
        here = s.mile
        arrived = {f - d: c for f, c in best.items() if f - d >= 0}
        best = {}
        for f, c in arrived.items():
            for buy in range(tank - f + 1):
                g = f + buy
                cost = c + buy * s.price + (penalty if buy else 0)
                if cost < best.get(g, float("inf")):
                    best[g] = cost
    finals = [c for f, c in best.items() if f >= distance - here]
    return min(finals) if finals else None


class WorkedExampleTests(SimpleTestCase):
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
        self.assertEqual(plan_fuel(stations((100, 3.0)), 499, RANGE, MPG), [])
        self.assertEqual(plan_fuel(stations((100, 3.0)), 500, RANGE, MPG), [])
        self.assertEqual(plan_fuel([], 300, RANGE, MPG), [])

    def test_just_over_the_range_buys_a_little(self):
        [p] = plan_fuel(stations((250, 3.0)), 501, RANGE, MPG)
        self.assertAlmostEqual(p.gallons, 0.1)

    def test_forced_to_buy_expensive_fuel(self):
        plan = summarize(plan_fuel(stations((450, 5.00), (900, 3.00)), 1300, RANGE, MPG))
        self.assertEqual([(p.price, p.gallons) for p in plan.purchases], [(5.00, 40), (3.00, 40)])
        self.assertEqual(plan.total_cost, Decimal("320.00"))

    def test_fills_up_when_this_is_the_cheapest_in_reach(self):
        purchases = plan_fuel(stations((400, 3.00), (800, 4.00)), 1200, RANGE, MPG)
        self.assertEqual([(p.mile, round(p.gallons, 6)) for p in purchases], [(400, 40), (800, 30)])

    def test_same_mile_keeps_the_cheapest(self):
        [p] = plan_fuel(stations((450, 3.50), (450, 3.20), (450, 3.90)), 700, RANGE, MPG)
        self.assertEqual((p.key, p.price), (1, 3.20))

    def test_stations_at_or_past_the_destination_are_ignored(self):
        # Targeting the $1 station past the end would buy 25.
        [p] = plan_fuel(stations((300, 3.0), (700, 1.0), (750, 1.0)), 700, RANGE, MPG)
        self.assertEqual((p.mile, round(p.gallons, 6)), (300, 20))

    def test_gap_errors_name_the_miles(self):
        for points, distance, gap in [
            (stations((600, 3.0)), 900, (0, 600)),
            (stations((300, 3.0), (900, 3.0)), 1000, (300, 900)),
            (stations((300, 3.0)), 1000, (300, 1000)),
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
        self.assertEqual(plan.total_cost, Decimal("0.76"))
        self.assertEqual(summarize([]).total_cost, Decimal("0.00"))


class RandomizedAgainstExhaustiveSearch(SimpleTestCase):
    def test_greedy_matches_the_exact_optimum(self):
        rng = random.Random(2026)
        checked = infeasible = 0
        for _ in range(5000):
            tank = rng.randint(3, 12)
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
        # Guards against a test that quietly checks nothing (seeded: 1,909 / 3,091).
        self.assertGreater(checked, 1500)
        self.assertGreater(infeasible, 1000)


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

                total = sum(p.gallons for p in purchases)
                self.assertAlmostEqual(total, (route.distance_miles - RANGE) / MPG, places=6)
                naive = naive_hop_by_hop(points, route.distance_miles, RANGE, MPG, RANGE / MPG)
                self.assertLessEqual(raw_cost(purchases), naive + 1e-6)


def objective(purchases, penalty):
    return raw_cost(purchases) + penalty * len(purchases)


class StopPenaltyTests(SimpleTestCase):
    # Cheapest: 0.5 gal at A + 48.5 at B = $144.58; one stop: 49 at A = $147.00 (diff $2.43).
    POINTS = stations((495, 3.00), (505, 2.95))

    def plan(self, penalty):
        return summarize(plan_fuel(self.POINTS, 990, RANGE, MPG, stop_penalty=penalty))

    def test_penalty_trades_money_for_fewer_stops(self):
        cheapest, small, big = self.plan(0), self.plan(1), self.plan(5)
        self.assertEqual((len(cheapest.purchases), cheapest.total_cost), (2, Decimal("144.58")))
        self.assertEqual(len(small.purchases), 2)
        self.assertEqual((len(big.purchases), big.total_cost), (1, Decimal("147.00")))
        self.assertEqual(big.purchases[0].mile, 495)

    def test_min_stops(self):
        self.assertEqual(min_stops(self.POINTS, 990, RANGE), 1)
        self.assertEqual(min_stops(self.POINTS, 400, RANGE), 0)
        self.assertEqual(min_stops(stations((400, 1), (800, 1), (1200, 1)), 1600, RANGE), 3)
        with self.assertRaises(NoFeasiblePlan):
            min_stops(stations((600, 1)), 900, RANGE)

    def test_dp_with_zero_penalty_matches_greedy(self):
        rng = random.Random(7)
        for _ in range(1500):
            tank = rng.randint(3, 12)
            distance = rng.randint(1, 45)
            start_fuel = rng.randint(0, tank)
            points = [PricePoint(rng.randint(0, distance), rng.choice([1.0, 1.5, 2.0, 3.0]), k)
                      for k in range(rng.randint(0, 12))]
            try:
                greedy = plan_fuel(points, distance, tank, 1, start_fuel=start_fuel)
            except NoFeasiblePlan:
                continue
            clean = [s for s in cheapest_per_mile(points) if s.mile < distance]
            dp = _plan_with_stop_penalty(clean, distance, 1, tank, start_fuel, 0.0)
            self.assertAlmostEqual(raw_cost(dp), raw_cost(greedy), places=6)

    def test_dp_matches_the_exact_optimum(self):
        rng = random.Random(2027)
        checked = 0
        for _ in range(4000):
            tank = rng.randint(3, 12)
            distance = rng.randint(1, 45)
            start_fuel = rng.randint(0, tank)
            penalty = rng.choice([0.5, 1.0, 2.5, 5.0, 10.0, 40.0])
            points = [PricePoint(rng.randint(0, distance), rng.choice([1.0, 1.5, 2.0, 2.25, 3.0, 4.0]), k)
                      for k in range(rng.randint(0, 12))]
            expected = exhaustive_optimum(points, distance, tank, start_fuel, penalty)
            if expected is None:
                continue
            purchases = plan_fuel(points, distance, tank, 1, start_fuel=start_fuel, stop_penalty=penalty)
            self.assertAlmostEqual(objective(purchases, penalty), expected, places=6,
                                   msg=f"{points=} {distance=} {tank=} {start_fuel=} {penalty=}")
            check_feasible(self, purchases, points, distance, tank, 1, start_fuel)
            checked += 1
        self.assertGreater(checked, 1200)

    def test_real_routes_fewer_stops_as_the_penalty_grows(self):
        index = station_fixtures.load_index()
        for name in ("chicago_dallas", "nyc_la", "seattle_miami"):
            with self.subTest(name):
                route = parse_osrm_route(osrm_fixtures.load(name)["body"])
                points = [PricePoint(m.mile, float(index.price[m.index]), m.index)
                          for m in match_stations(route, index)]
                fewest = min_stops(points, route.distance_miles, RANGE)
                previous = None
                for penalty in (0, 2, 10, 50, 1000):
                    purchases = plan_fuel(points, route.distance_miles, RANGE, MPG, stop_penalty=penalty)
                    check_feasible(self, purchases, points, route.distance_miles, RANGE, MPG, RANGE / MPG)
                    stops, cost = len(purchases), raw_cost(purchases)
                    self.assertGreaterEqual(stops, fewest)
                    if previous:
                        self.assertLessEqual(stops, previous[0])
                        self.assertGreaterEqual(cost, previous[1] - 1e-6)
                    previous = (stops, cost)
                self.assertEqual(previous[0], fewest)


class PerformanceGuardTests(SimpleTestCase):
    """~10x the 2026-12-10 baselines (greedy 0.28 ms, DP 4.9 ms on Seattle→Miami)."""

    def test_optimizer_stays_fast_on_the_longest_route(self):
        import time

        index = station_fixtures.load_index()
        route = parse_osrm_route(osrm_fixtures.load("seattle_miami")["body"])
        points = [PricePoint(m.mile, float(index.price[m.index]), m.index)
                  for m in match_stations(route, index)]
        for penalty, limit_ms in [(0, 5), (20, 50)]:
            best = float("inf")
            for _ in range(5):
                started = time.perf_counter()
                plan_fuel(points, route.distance_miles, RANGE, MPG, stop_penalty=penalty)
                best = min(best, (time.perf_counter() - started) * 1000)
            self.assertLess(best, limit_ms, f"stop_penalty={penalty}: {best:.1f} ms")
