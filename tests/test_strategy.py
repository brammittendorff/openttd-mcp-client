"""Tests for the assessment, the choice of a first line, the loan and the paired track layout. No real game is contacted."""
import argparse
import concurrent.futures
import json
import os
import sys
import tempfile
import types
import unittest.mock
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent / "trainbot")]
BOX = tempfile.TemporaryDirectory()
os.environ.update(BOT_ENV=str(Path(BOX.name) / "none"), BOT_DATA=BOX.name, OTTD_SERVER="127.0.0.1:3999", OTTD_COMPANY="3", BOT_RAILTYPE="", BOT_LINE_BUDGET="", BOT_RESERVE="")

import numpy as np

import accept
import check_planner
import config
import economy
import lines
import planner
import strategy
import world
from builder import Halt
from lanes import lane_problems
from test_builder import FakeGame

COAL = {"id": 1, "name": "Coal", "label": "COAL", "payment": 5916, "days": [7, 255], "weight": 16, "freight": True, "town": False}
GOODS = COAL | {"id": 5, "name": "Goods", "label": "GOOD", "payment": 6144, "days": [5, 28], "weight": 8}
PEOPLE = COAL | {"id": 0, "name": "Passengers", "label": "PASS", "payment": 3185, "days": [0, 24], "weight": 1, "freight": False, "town": True}
WOOD = COAL | {"id": 7, "name": "Wood", "label": "WOOD", "payment": 5005, "days": [15, 255]}


def engine(i, name, speed, power, cost, running, **kw):
    return {"id": i, "name": name, "wagon": False, "railtypes": 1, "cargo": 0, "speed": speed, "capacity": 0, "cost": cost, "power": power, "running": running,
            "weight": 100, "tractive": 300_000, "reliability": 80, "life": 5490, "dual": False, "length": 8, "refit": 0} | kw


def wagon(i, name, cargo):
    return engine(i, name, 0, 0, 1000, 0, wagon=True, cargo=cargo, capacity=30, weight=18, tractive=0, life=7320)


def industry(i, name, xy, made=(), takes=()):
    return {"id": i, "name": name, "tile": list(xy), "w": 4, "h": 4, "produces": [list(m) for m in made], "accepts": list(takes), "own_stations": 0, "other_stations": 0, "platform": False}


class Island(FakeGame):
    """A flat map with industries, a bank and steam trains, on top of the fake game of the builder tests."""
    SIZE = 160

    def __init__(self, money=100_000, industries=None, **kw):
        super().__init__(money=money, delay=1, **kw)
        self.stops = {}; self.loan, self.most, self.cost, self.years = 100_000, 300_000, 200, []
        self.prices |= {"clone": 20_000, "order_service": 0}
        self.places, self.wants = [{"name": "Town", "population": 900, "tile": [60, 60]}], []
        self.works = industries or [industry(0, "Mine", (20, 20), [(1, 160, 0)]), industry(1, "Plant", (120, 100), takes=[1])]
        for q in self.works:
            for x in range(q["tile"][0], q["tile"][0] + 4):
                for y in range(q["tile"][1], q["tile"][1] + 4): self.row(x, y)[0] = 0x80

    def __enter__(self): return self
    def __exit__(self, *_): pass

    def status(self):
        return super().status() | {"map": [self.SIZE] * 2, "year": 1950, "month": 1, "day": 1, "tick": 1000, "loan": self.loan, "max_loan": self.most, "loan_interval": 10_000, "railtypes": 1,
                "limits": {"train_length": 7, "trains": 500, "station_spread": 12, "breakdowns": 1, "slope": 3, "interest": 2}}

    def engines(self):
        return [engine(1, "Slow", 64, 300, 8000, 800), engine(2, "Quick", 112, 1000, 15000, 2000), wagon(5, "Hopper", 1), wagon(6, "Log car", 7), wagon(7, "Van", 5), wagon(8, "Coach", 0)]

    def vehicles(self):
        return [{"running": 1000, "profit": 0, "profit_last": 0, "shared": 0, "stops": self.stops.get(v["id"], [])} | v for v in super().vehicles()]

    def stations(self): return [s | {"cargo": []} for s in super().stations()]

    def _exchange(self, q): return {"ok": True, **self.call(q["op"], **{k: v for k, v in q.items() if k != "op"})}

    def call(self, op, **a):
        if op == "tiles": return {"tiles": self.tiles(**a)}
        if op == "tiles_at": self._tick(); return {"tiles": [list(self.row(*t)) for t in a["list"]]}
        if op == "cargos": return {"cargos": [COAL, WOOD, GOODS, PEOPLE]}
        if op == "industries": return {"industries": self.works}
        if op == "towns": return {"towns": self.places}
        if op == "bridges": return {"bridges": [[0, 32, 0, 64, 80], [2, 64, 0, 5, 144]]}
        if op == "companies": return {"companies": [{"id": 2, "ours": True, "vehicles": 0, "value": 1}], "years": self.years}
        if op == "post_many": return {"results": [self.cmd(q["name"], q["args"], False) for q in a["cmds"]]}
        if op == "catchment":
            assert len(a["list"]) <= 256, "too many areas"
            def area(x, y, w, h):
                near = [q for q in self.works if q["tile"][0] - w - 4 < x < q["tile"][0] + 8 and q["tile"][1] - h - 4 < y < q["tile"][1] + 8]
                homes = any(t["tile"][0] - w - 6 < x < t["tile"][0] + 6 and t["tile"][1] - h - 6 < y < t["tile"][1] + 6 for t in self.places)
                return {"industries": [q["id"] for q in near], "accepts": {str(c): 8 for q in near for c in q["accepts"]} | ({str(c): 8 for c in self.wants} if homes else {})}
            return {"areas": [area(*r) for r in a["list"]]}
        raise AssertionError(op)

    def cmd(self, name, a, test=True):
        if name in ("borrow", "repay"):
            n = a["amount"] * (1 if name == "borrow" else -1); ok = 0 <= self.loan + n <= self.most
            if ok and not test: self.posts.append((name, a)); self.loan += n; self.money += n
            return {"ok": ok, "cost": 0, "posted": not test, "error": "no"}
        return super().cmd(name, a, test)

    def apply(self, name, a, t):
        if name == "track_line":
            (x, y), (u, v), k = a["tile"], a["end"], a["track"]; pair = {2: 3, 3: 2, 4: 5, 5: 4}
            ends = {0: (0, 2), 1: (1, 3), 2: (0, 3), 3: (1, 2), 4: (2, 3), 5: (0, 1)}; steps = [(-1, 0), (0, 1), (1, 0), (0, -1)]
            while True:
                super().apply("track", {"track": k}, (x, y))
                if (x, y) == (u, v): return
                gap = lambda q: abs(u - q[0]) + abs(v - q[1])
                e = min(ends[k], key=lambda d: gap((x + steps[d][0], y + steps[d][1]))); x += steps[e][0]; y += steps[e][1]; k = pair.get(k, k)
        if name == "order_station": self.stops.setdefault(a["vehicle"], []).append(a["station"])
        if name == "clone": self.stops[self.next + 1] = self.stops.get(a["vehicle"], [])
        if name == "order_service": self.veh[a["vehicle"]]["orders"] += 1; return
        if name == "buy" and a["engine"] in (1, 2): self.new(tile=list(t), engine=a["engine"], parts=1); return
        if name == "station": self.row(*t); super().apply(name, a, t); return
        super().apply(name, a, t)


class Money(unittest.TestCase):
    def test_payment_formula(self):
        self.assertAlmostEqual(economy.income(COAL, 100, 60, 17.5), 100 * 60 * 255 * 5916 / 2 ** 21)
        self.assertLess(economy.income(COAL, 100, 60, 100), economy.income(COAL, 100, 60, 20))
        self.assertGreater(economy.income(COAL, 1, 60, 5000), 0)

    def test_hills_slow_a_weak_engine(self):
        slow, quick = Island().engines()[:2]
        self.assertEqual(economy.speed_on(quick, 200, 0, 3), 112)
        self.assertLess(economy.speed_on(slow, 400, 150, 3), 40)

    def test_reserve_grows_with_the_company(self):
        g = Island(); s = g.status(); small = world.reserve_for(s, g.engines(), 0, 0)
        self.assertEqual(small, 8000)
        self.assertGreater(world.reserve_for(s | {"money": 50_000_000}, g.engines(), 900_000, 90), 1_000_000)

    def test_poor_wants_return_and_rich_wants_profit(self):
        def pick(money):
            w = world.World(Island(money=money))
            return economy.best(o for n in (3, 5, 7) for o in economy.offers(w, 0, 1, 1200, 100, 110, lambda double: 150_000 if double else 60_000, n))
        poor, rich = pick(20_000), pick(20_000_000)
        self.assertLessEqual(poor.capital, 220_000)
        self.assertGreater(rich.net, poor.net); self.assertGreater(rich.capital, poor.capital)
        self.assertIsNone(economy.best(economy.offers(world.World(Island(money=-195_000)), 0, 1, 200, 100, 110, lambda d: 60_000, 4)))


class Threads:
    """Stands in for the threads. now: a route is ready at once; otherwise when run() is called."""
    def __init__(self, now=True): self.now, self.todo = now, []
    def submit(self, plan):
        f = concurrent.futures.Future(); self.todo.append((f, plan))
        if self.now: self.run()
        return f
    def run(self):
        for f, plan in self.todo:
            try: f.set_result(plan())
            except Exception as e: f.set_exception(e)
        self.todo = []


class FirstLine(unittest.TestCase):
    def setUp(self):
        strategy.PLANS.clear(); strategy.AHEAD.clear(); strategy.POOL = Threads()
        for f in Path(BOX.name).iterdir(): f.unlink()
        self.said = []

    def start(self, g, act=True):
        import builtins
        old = builtins.print; builtins.print = lambda *a, **k: self.said.append(" ".join(map(str, a)))
        try: return strategy.start(g, act)
        finally: builtins.print = old

    def test_dry_run_changes_nothing(self):
        g = Island(); self.assertFalse(self.start(g, act=False))
        self.assertEqual((g.posts, strategy.STATE.exists()), ([], False))
        text = "\n".join(self.said); self.assertIn("It is 1-1-1950", text); self.assertIn("Choice: Mine - Plant", text)

    def test_coal_line_is_built_and_loads_fully_at_the_mine_only(self):
        g = Island(); self.assertTrue(self.start(g))
        line = strategy.load()["lines"][0]
        self.assertEqual((line["state"], len(g.veh)), ("running", line["trains"]))
        orders = [(n, a.get("full_load", False)) for n, a in g.posts if n.startswith("order")]
        self.assertEqual(orders, [("order_station", True), ("order_service", False), ("order_station", False)])
        self.assertFalse(any(v["stopped"] for v in g.veh.values()))
        self.assertGreaterEqual(g.money, 8000)
        n = len(g.posts); self.start(g); self.assertEqual(len(g.posts), n)  # a second start builds nothing more
        log = [json.loads(x) for x in (config.DATA / f"build_log_{config.PORT}.jsonl").read_text().splitlines()]
        self.assertTrue(all(q["server"] == "127.0.0.1:3999" for q in log if q["event"].startswith("post")))

    def test_everything_may_have_number_0(self):
        class Zero(Island):  # the first vehicle, station, mine and town of the game
            def stations(self): return [s | {"id": s["id"] - 7} for s in super().stations()]
        for first in (-1, -2):  # the engine or the wagon
            self.setUp(); g = Zero(money=900_000); g.next = first; g.places[0]["id"] = 0; self.assertTrue(self.start(g)); q = strategy.load()["lines"][0]
            self.assertEqual((q["state"], q["src"], q["stations"], len(g.veh)), ("running", 0, [0, 1], q["trains"])); self.assertEqual(len(strategy.trains_of(world.World(g), q)), q["trains"])
            n = q["trains"]
            strategy.grow(g, strategy.load(), {}); self.assertGreaterEqual(strategy.load()["lines"][0]["trains"], n)

    def test_a_first_line_without_trains_does_not_halt_the_bot(self):
        g = Island(); g.prices["sell"] = 0; real = g.apply; g.apply = lambda name, a, t: None if name in ("buy", "sell") else real(name, a, t)
        import builder; old = strategy.crew; strategy.crew = lambda *a, **k: (b := old(*a, **k), setattr(b, "appear_timeout", .05))[0]; self.addCleanup(setattr, strategy, "crew", old)
        for _ in range(builder.VAIN - 1): self.assertRaises(Halt, self.start, g)
        self.assertTrue(self.start(g)); q = strategy.load()["lines"][0]; self.assertEqual((q["state"], q["trains"]), ("running", 0)); self.assertEqual(sum(n == "buy" for n, _ in g.posts), builder.VAIN)
        self.start(g); strategy.grow(g, strategy.load(), {}); depot = json.loads((config.DATA / "line_1.json").read_text())["stations"][0]["depot"]
        self.assertEqual(sum(n == "buy" and list(a["tile"]) == depot for n, a in g.posts), builder.VAIN)

    def test_a_new_company_first_takes_the_maximum_loan(self):
        g = Island(); self.start(g, act=False); self.assertIn("would take the maximum loan first: 300,000", "\n".join(self.said)); self.assertEqual(g.posts, [])
        self.start(g); self.assertEqual(g.posts[0], ("borrow", {"amount": 200_000})); self.assertEqual(g.loan, 300_000); self.assertGreaterEqual(g.money, 8000)

    def test_an_endless_loan_has_a_limit(self):
        g = Island(); g.most = 10 ** 15; self.assertEqual(world.World(g).most_loan, 4_000_000)

    def test_a_company_with_income_or_wealth_does_not_borrow(self):
        g = Island(money=900_000); self.start(g); self.assertNotIn("borrow", [n for n, _ in g.posts]); self.assertEqual(g.loan, 100_000)
        g = Island(); g.years = [{}, {"train_income": 90_000, "property": -5000}]; self.assertEqual(world.World(g).borrowable, 0)

    def apart(self):
        """For tests about other things: a second mine may have a line of its own to the same plant."""
        import gather
        for n in ("held", "join"): old = getattr(gather, n); setattr(gather, n, lambda *k: False); self.addCleanup(setattr, gather, n, old)

    def test_a_second_mine_joins_the_first_line_instead_of_getting_its_own(self):
        import gather, hook
        self.addCleanup(setattr, gather, 'EARLY', gather.EARLY); gather.EARLY = True
        g = Island(industries=[industry(0, "Mine A", (20, 20), [(1, 160, 0)]), industry(1, "Mine B", (45, 45), [(1, 160, 0)]), industry(2, "Plant", (125, 78), takes=[1])]); joined = []
        def options_(c, w_, main, ids, say, most, whole=None, goal=None):
            at = next(i for i in g.works if i["id"] == ids[0]); return [type("O", (), {"cargo": 1, "src": at, "profit": 80_000, "capital": 40_000, "reason": "near", "offer": type("F", (), {"need": 40_000, "worth": 60_000, "net": 80_000, "capital": 40_000, "payback": .5})})] if not joined else []
        def build(c, o, state): joined.append(o.src["name"]); state["lines"].append({"id": 9, "state": "running", "src": o.src["id"], "dst": 2, "cargo": 1, "double": True, "hook": "h", "main": 1, "a": o.src["name"], "b": "Plant", "stations": [8, state["lines"][0]["stations"][1]], "expected": 1, "trains": 1, "train": {}}); strategy.save(state)
        for m, n, v in ((hook, "hook_options", options_), (hook, "hook", build), (gather, "widen", lambda *a: None)): old = getattr(m, n); setattr(m, n, v); self.addCleanup(setattr, m, n, old)
        self.start(g); q = strategy.load()["lines"]; self.assertEqual([(x["src"], x["dst"], bool(x.get("hook"))) for x in q], [(q[0]["src"], 2, False), (1 - q[0]["src"], 2, True)]); self.assertEqual(len(joined), 1)

    def test_starts_with_long_double_lines_for_the_whole_loan(self):
        g = Island(industries=[industry(0, "Mine A", (20, 20), [(1, 160, 0)]), industry(1, "Mine B", (20, 135), [(1, 160, 0)]), industry(2, "Plant", (125, 78), takes=[1])])
        self.start(g); state = strategy.load(); q = state["lines"]; self.assertTrue(all(x["state"] == "running" and x["double"] for x in q), q)
        self.assertEqual((state["main"], state["goals"]), (1, {"1": [2]})); self.assertIn("track_price", state); self.assertEqual(g.loan, 300_000); self.assertGreaterEqual(g.money, 8000)
        self.assertEqual(json.loads((config.DATA / "line_1.json").read_text())["stations"][0]["length"], 7)

    def test_a_round_of_the_growth_loop_ends_well_after_a_source_joined(self):
        import gather
        g = self.two_mines(); left = [True]; real = strategy.choose; strategy.choose = lambda *a, **k: ([], "No line can be built with this money."); self.addCleanup(setattr, strategy, "choose", real)
        for n, v in (("join", lambda c, state, limit=9: limit > 0 and bool(left and left.pop())),): old = getattr(gather, n); setattr(gather, n, v); self.addCleanup(setattr, gather, n, old)
        g.money = 60_000; strategy.grow(g, strategy.load(), {}); self.assertEqual(left, [])

    def test_a_single_line_gets_its_second_lane_when_another_source_can_join(self):
        import gather, hook
        self.addCleanup(setattr, gather, 'EARLY', gather.EARLY); gather.EARLY = True
        g = self.single_line(); q = strategy.load()["lines"][0]; self.assertFalse(q["double"]); g.works.append(industry(7, "Mine C", (45, 45), [(1, 200, 0)])); g.money = 9_000
        old = hook.hook_options; hook.hook_options = lambda *a, **k: []; self.addCleanup(setattr, hook, "hook_options", old); self.assertFalse(gather.join(g, strategy.load())); self.assertFalse(strategy.load()["lines"][0]["double"])
        self.assertEqual(gather.load()["refused"][f"7,1,{q['id']}"]["how"], "money"); self.assertTrue(gather.held(strategy.load(), 7, 1, q["dst"])); gather.save({"groups": [], "asked": {}})
        g.money = 400_000; self.assertFalse(gather.join(g, strategy.load())); self.assertFalse(strategy.load()["lines"][0]["double"]); gather.save({"groups": [], "asked": {}})  # no way for the branch: nothing is paid
        asked = []; offer = types.SimpleNamespace(need=30_000, capital=40_000, net=30_000, payback=1.4, worth=9)
        hook.hook_options = lambda c, w, main, ids, *a, **k: asked.append(main) or [types.SimpleNamespace(offers=[offer], offer=offer, src={"id": ids[0], "name": "Mine C"}, dst={"id": 0}, cargo=1, shared=True, reason="")]
        self.assertFalse(gather.join(g, strategy.load(), 1.6)); self.assertEqual(gather.load()["refused"][f"7,1,{q['id']}"]["how"], "later"); gather.save({"groups": [], "asked": {}})  # with the lane it takes longer than what else there is
        grid = planner.grid_from_bridge(g._exchange, tuple(g.status()["map"])); paper = asked[-1]; self.assertEqual(paper["built"], ["out"]); ends = [{"id": n, "name": str(n)} for n in (0, 1)]
        M = hook.on_paper(grid, world.World(g), paper, ends); self.assertFalse(M.single); self.assertTrue(M.ways["back"]); self.assertTrue(all(grid["type"][p["tile"][1], p["tile"][0]] >> 4 in (1, 9) for w in M.ways.values() for p in w))
        self.assertNotEqual(g.row(*M.ways["back"][20]["tile"])[0] >> 4, 1)  # only the copy is drawn on
        self.assertTrue(gather.join(g, strategy.load())); q = strategy.load()["lines"][0]; self.assertEqual((q["state"], q["double"], strategy.load()["mains"]), ("running", True, [q["id"]]))

    def test_a_single_line_when_no_double_one_can_be_paid(self):
        g = Island(money=-160_000); self.start(g); self.assertFalse(any(x["double"] for x in strategy.load()["lines"])); self.assertNotIn("main", strategy.load())

    def test_one_shared_destination_for_a_cargo_unless_it_earns_clearly_less(self):
        strategy.save({"lines": [], "goals": {"1": [2]}}); o = lambda net: type("O", (), {"net": net}); at = lambda i, n: {"id": i, "name": n}
        rows = lambda shared: [((0, 1, at(5, "Mine"), at(2, "Plant"), 9, o(shared)), 0), ((0, 1, at(5, "Mine"), at(3, "Other"), 9, o(100)), 0)]
        self.assertEqual([r[0][3]["name"] for r in strategy.one_goal(None, rows(80), self.said.append)], ["Plant"])
        self.assertEqual([r[0][3]["name"] for r in strategy.one_goal(None, rows(40), self.said.append)], ["Other"]); self.assertIn("does not go to the shared destination", self.said[-1])

    def test_plugged_in_modules_are_ranked_with_the_rest(self):
        self.apart()
        import options
        O = options.Option; a, b, big = O("trains", "a", 10_000, 20_000), O("hook", "b", 30_000, 90_000, 90), O("station", "c", 100_000, 900_000)
        self.assertEqual(options.rank([a, b], 50_000, 100)[:2], (a, None)); self.assertEqual(options.rank([a, big], 90_000, 1000), (a, big, 10)); self.assertEqual(options.rank([b, big], 90_000, 1)[0], b)
        done = []; m = type(sys)("hook"); found = type("H", (), {"cargo": 1, "src": {"id": 1, "name": "Mine B"}, "dst": {"id": 2}, "reason": "near", "capital": 20_000, "profit": 80_000, "offer": type("F", (), {"first": 50})})
        m.hook_options = lambda c, w_, main, ids: [found]; m.hook = lambda c, o, state: done.append(o.src["name"])
        g = self.two_mines(); g.money = 200_000; g.works[1]["produces"] = [[1, 160, 0]]; strategy.joining, near = lambda *a: [1], strategy.joining; sys.modules["hook"] = m
        try: strategy.grow(g, strategy.load(), {})
        finally: del sys.modules["hook"]; strategy.joining = near
        self.assertEqual(done, ["Mine B"])
        # A farm has more than one cargo: the one with a line is not offered again because the other one is still free.
        g = self.two_mines(); state = strategy.load(); state["lines"].append({"id": 9, "state": "running", "src": 1, "cargo": 1, "a": "Mine B", "b": "X", "double": True}); sys.modules["hook"] = m; strategy.joining = lambda *a: [1]
        try:
            memory = {}; self.assertEqual(options.hooks(g, world.World(g), state, memory), []); self.assertEqual(memory["hooks"], {}); self.assertTrue(memory["asked"])
            with self.assertRaises(Halt): options.do(g, O("hook", "again", 1, 1, 0, "hook", {"option": found}), state)
        finally: del sys.modules["hook"]; strategy.joining = near

    def test_the_best_source_is_not_hooked_on_for_a_fraction_of_what_it_can_earn(self):
        g = self.two_mines(); g.works[1]["produces"] = [[1, 160, 0]]; w_ = world.World(g); src = next(i for i in w_.industries if i["id"] == 1)
        far = max(strategy.apart(i, j) for q, i, j, a in w_.routes() if i["id"] == 1)
        hook = lambda distance, room: type("H", (), {"cargo": 1, "src": src, "plan": {"railtype": 0, "cost": 20_000, "distance": distance, "fits": 5, "room": room, "summary": {"round_trip": 2.2 * distance}}})
        g.money = 900_000; rich = world.World(g); self.assertEqual(strategy.better_alone(g, rich, [hook(far // 4, 1)], self.said.append), {1}); self.assertIn("is not hooked on", self.said[-1])
        self.assertEqual(strategy.better_alone(g, rich, [hook(far, 6)]), set())  # the same distance with enough trains: the cheap hook-up wins
        g.money = -290_000; self.assertEqual(strategy.better_alone(g, world.World(g), [hook(far // 4, 1)]), set())  # its own line cannot be paid soon

    def test_one_more_train_is_not_judged_as_if_it_were_alone(self):
        import economy
        w_ = world.World(self.two_mines()); best = lambda **k: max((o for o in economy.offers(w_, 0, 1, 40, 150, 170, lambda double: 0, 5, 1, **k) if o.double and o.net > 0), key=lambda o: o.net, default=None)
        self.assertGreater(best(rated=.75).carried, 1.5 * best().carried); self.assertAlmostEqual(best(rated=.75).carried, 40 * 12 * .75, delta=80)

    def test_land_of_an_unfinished_hook_up_is_kept_and_farm_fields_are_dear(self):
        import shutil; (config.DATA / "merge").mkdir(parents=True, exist_ok=True); self.addCleanup(shutil.rmtree, config.DATA / "merge"); (config.DATA / "merge" / "hook_9_9.json").write_text(json.dumps({"steps": [{"name": "track", "args": {"tile": [9, 9], "track": 1}}]}))
        line = {"id": 77, "state": "building", "hook": "hook_9_9", "double": True}; strategy.save({"lines": [line]}); self.assertIn((9, 9), strategy.reserved())
        strategy.save({"lines": [line | {"state": "given up"}]}); self.assertNotIn((9, 9), strategy.reserved())
        (config.DATA / "mainline_78.json").write_text(json.dumps({"built": ["out"], "lanes": {"out": [], "back": [[30, 30, 0, 0, 0]]}})); strategy.save({"lines": [{"id": 78, "state": "running", "double": False}, line]})
        g = Island(); self.assertIn((30, 30), strategy.reserved(world.World(g))); g.money = 5_000_000; rich = strategy.reserved(world.World(g)); self.assertNotIn((30, 30), rich); self.assertIn((9, 9), rich)
        import numpy as np
        g = {"type": np.array([[0, 0, 0x40, 0]]), "m5": np.array([[3, 3 << 2 | 3, 0, 2 << 2]])}; self.assertEqual(planner.ground(g).tolist(), [[0, 20, 3, 7]])

    def test_lost_track_is_laid_again_only_on_open_land(self):
        g = self.two_mines(); w_ = world.World(g); q = strategy.load()["lines"][0]; plan = json.loads((config.DATA / f"line_{q['id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(strategy.mend(g, w_, q), 0); x, y = next(s["args"]["tile"] for s in plan["steps"][60:] if s["name"] == "track"); row = g.row(x, y); old = list(row)
        n = sum(s["name"] == "track" and s["args"]["tile"] == [x, y] for s in plan["steps"]); row[0] = 0x30; self.assertEqual(strategy.mend(g, w_, q), 0); self.assertEqual(row[0], 0x30)
        row[:] = [0] * len(row); self.assertEqual(strategy.mend(g, w_, q), n); self.assertEqual(g.row(x, y)[0] >> 4, 1); self.assertEqual(g.row(x, y)[0], old[0])

    def test_a_route_is_planned_once(self):
        self.apart()
        g = self.two_mines(); g.works[1]["produces"] = [[1, 160, 0]]; real, n = planner.plan_route, []
        planner.plan_route = lambda *a, **k: n.append(1) or real(*a, **k)
        try:
            first = strategy.choose(g, world.World(g), self.said.append)[0]; had = len(n); again = strategy.choose(g, world.World(g), self.said.append)[0]
        finally: planner.plan_route = real
        self.assertGreater(had, 0); self.assertEqual(len(n), had); self.assertEqual([(d.src["id"], round(d.offer.net)) for d in first], [(d.src["id"], round(d.offer.net)) for d in again])
        d = first[0]; self.assertIsNotNone(strategy.again(g, world.World(g), d)); x, y = d.plan["mainline"]["lanes"]["out"][9][:2]; strategy.reserved, real = lambda *a: {(x, y)}, strategy.reserved
        try: self.assertIsNone(strategy.again(g, world.World(g), d, False))
        finally: strategy.reserved = real

    def test_no_line_is_begun_where_the_council_refuses_a_station(self):
        self.apart(); self.addCleanup(strategy.ANGRY.clear)
        g = self.two_mines(); g.works[1]["produces"] = [[1, 160, 0]]; d = strategy.choose(g, world.World(g), self.said.append)[0][0]; keep, dry = g.cmd, strategy.lines.Pipe.estimate
        x, y = d.plan["stations"][0]["tile"]; town = {"id": 3, "name": "Town", "population": 2000, "tile": [x, y], "supply": [], "rating": -910}; g.places = [town]; room = [98]; planted = []
        strategy.lines.Pipe.estimate = lambda *a: {"failures": [], "cost": 1000, "unpriced": 0}; self.addCleanup(setattr, strategy.lines.Pipe, "estimate", dry)
        def plant(c, w_, t, crew): n, room[0] = room[0], 0; planted.append(n); town["rating"] += 7 * n; return n
        plant, accept.plant = accept.plant, plant; self.addCleanup(setattr, accept, "plant", plant)
        g.cmd = lambda name, a, test=True: {"ok": False, "error": "local authority refuses to allow this"} if name == "station" and town["rating"] <= -200 else keep(name, a, test)
        ask = lambda: strategy.again(g, world.World(g), d); had = len(g.posts); real, strategy.w.log = strategy.w.log, lambda *a: said.append(" ".join(map(str, a))); said = []; self.addCleanup(setattr, strategy.w, "log", real)
        self.assertIsNone(ask()); self.assertIsNone(ask()); self.assertEqual((planted, sum("council" in s for s in said), len(g.posts)), ([98, 0], 1, had))  # trees once, said once, nothing built
        town["rating"] = -190; self.assertIsNotNone(ask()); strategy.ANGRY.clear()
        town["rating"], room[0] = -300, 20; self.assertIsNotNone(ask()); self.assertEqual(planted[2:], [20])  # here the trees were enough

    def test_a_kept_route_is_dropped_when_we_built_there_since(self):
        self.apart()
        g = self.two_mines(); g.works[1]["produces"] = [[1, 160, 0]]; pick = lambda: strategy.choose(g, world.World(g), self.said.append)[0][0]
        d = pick(); (x, y), s = d.plan["stations"][0]["tile"], d.plan["stations"][0]; w_, h = (s["platforms"], s["length"]) if s["axis"] else (s["length"], s["platforms"])
        track = d.plan["mainline"]["lanes"]["out"][9][:2]; dry = strategy.lines.Pipe.estimate
        for tile, kind, word in (((x, y), 0x50, "station on"), ((x + w_, y + h - 1), 0x50, "station next to"), (track, 0x10, "track on its way")):
            row = g.row(*tile); old = row[0]; row[0] = kind
            strategy.lines.Pipe.estimate = lambda *a: {"failures": [], "cost": 1000, "unpriced": 0}  # the price of the game sees no harm
            try: self.assertIn(word, strategy.taken(g, d.plan)); self.assertIsNone(strategy.again(g, world.World(g), d, False))
            finally: row[0] = old; strategy.lines.Pipe.estimate = dry
            self.assertEqual(strategy.taken(g, d.plan), "")
        row = g.row(*track); row[0] = 0x10; new = strategy.again(g, world.World(g), d); self.assertEqual(strategy.taken(g, new.plan), "")  # the same line goes around it
        self.assertEqual((new.src, new.dst, new.offer.double, new.offer.trains), (d.src, d.dst, d.offer.double, d.offer.trains)); self.assertNotIn(tuple(track), strategy.footprint(new.plan))

    def test_what_fails_makes_room_for_the_next(self):
        import options
        g = self.two_mines(); g.money = 2_000_000; O = options.Option; real, add = strategy.train_options, strategy.add_trains; done = []
        strategy.train_options = lambda *a: [O("trains", n, 9_000, gain, data={"line": n}) for n, gain in (("A", 90_000), ("B", 50_000), ("C", 40_000))]
        def buy(c, o, state):
            done.append(o.text)
            if o.text == "A": raise Halt("failed", "in the way")
        strategy.add_trains = buy; memory = {}
        try: strategy.grow(g, strategy.load(), memory); self.assertEqual(done[:3], ["A", "B", "C"]); strategy.grow(g, strategy.load(), memory); self.assertEqual(done[-2:], ["B", "C"]); self.assertNotIn("A", done[1:])
        finally: strategy.train_options, strategy.add_trains = real, add

    def test_trains_that_cannot_find_their_depot_go_on(self):
        g = self.two_mines(); real, sent = g.vehicles, []; state, memory = strategy.load(), {}; orders, lost = {v["id"]: 3 for v in real()}, [True]
        g.vehicles = lambda: [v | {"lost": lost[0], "to_depot": orders[v["id"]] == 3, "orders": orders[v["id"]], "order": 1, "stopped": False} for v in real()]
        def post(self_, q): sent.append(q["name"]); orders[q["args"]["vehicle"]] = 2
        old, strategy.Crew._post = strategy.Crew._post, post
        try:
            self.assertFalse(strategy.astray(g, world.World(g), state, memory)); self.assertEqual(sent, [])  # a moment is no reason
            w_ = world.World(g); w_.status = w_.status | {"month": 4}; self.assertTrue(strategy.astray(g, w_, state, memory)); self.assertEqual(sent, ["order_delete_depot"] * len(orders))
            self.assertFalse(strategy.astray(g, w_, state, memory)); self.assertTrue(state["lines"][0]["astray"])
            # A loading station with a separate way out: at once, before any train is lost, and new trains do not get the stop at all.
            sent.clear(); lost[0] = False; orders.update(dict.fromkeys(orders, 3)); f = config.DATA / "line_1.json"; plan = json.loads(f.read_text()); self.assertEqual(len(strategy.orders(state["lines"][0], plan)), 3)
            plan["stations"][0]["kind"] = "through"; f.write_text(json.dumps(plan)); self.assertTrue(strategy.astray(g, world.World(g), state, {})); self.assertEqual(len(sent), len(orders))
            self.assertEqual([q["name"] for q in strategy.orders(state["lines"][0], plan)], ["order_station", "order_station"])
            plan["stations"][0]["ring"] = 2; self.assertEqual(len(strategy.orders(state["lines"][0], plan)), 3)  # mended: the depot can be reached again
        finally: strategy.Crew._post = old

    def test_no_slow_engine_on_a_track_with_fast_ones(self):
        g = self.two_mines(); state = strategy.load(); q = state["lines"][0]; w_ = world.World(g); speeds = sorted({e["speed"] for e in w_.engines if e["power"]}); self.assertGreater(len(speeds), 1)
        engine = {s: next(e["id"] for e in w_.engines if e["power"] and e["speed"] == s) for s in speeds}; mine = strategy.trains_of(w_, q)
        for v in mine: v["engine"] = engine[speeds[-1]]
        least, slow = strategy.pace(w_, state, q); self.assertEqual((least, slow), (speeds[-1], [])); self.assertEqual({e["speed"] for e in strategy.fast_only(w_, least).locomotives(0)}, {speeds[-1]})
        mine[0]["engine"] = engine[speeds[0]]; self.assertEqual(strategy.pace(w_, state, q), (speeds[-1], [mine[0]["id"]]))
        self.assertEqual(len({e["speed"] for e in w_.locomotives(0)}), len(speeds))  # elsewhere everything can still be bought

    def test_old_trains_are_replaced_only_where_that_is_allowed(self):
        import renewal
        g = self.two_mines(); state = strategy.load(); self.assertTrue(state["own"]); self.assertTrue(strategy.renews(state)); self.assertFalse(strategy.renews({"lines": []}))  # taken over: ask first
        old, config.RENEW = config.RENEW, "0"
        try: self.assertFalse(strategy.renews(state)); config.RENEW = "1"; self.assertTrue(strategy.renews({}))
        finally: config.RENEW = old
        q = state["lines"][0]; w_ = world.World(g); fast = max((e for e in w_.engines if e["power"]), key=lambda e: e["speed"]) | {"for_sale": True, "speed": 200}; tank = fast | {"id": 90, "speed": 64}
        car = next(e for e in w_.engines if e["wagon"]) | {"for_sale": True}; trains = [{"id": 1, "engine": fast["id"], "profit": 0, "profit_last": 40_000}, {"id": 2, "engine": 90, "profit": 0, "profit_last": 9_000}]
        A = type("A", (), {"q": q, "trains": trains, "specs": {fast["id"]: fast, 90: tank, car["id"]: car}, "days": 50, "make": lambda s, v: (s.specs[v["engine"]], car, 4), "change": lambda s, v, e, *r: 0 if v["engine"] == e["id"] else 15_000})
        real, pace, renewal.look, strategy.pace = renewal.look, strategy.pace, lambda *a: [A()], lambda *a: (200, [2])
        try:
            o, = strategy.same_pace(g, w_, state); self.assertEqual((o.price, o.maker, o.data["todo"][str(q["id"])]), (15_000, "renewal", {"engine": fast["id"], "wagon": car["id"], "wagons": 4})); self.assertAlmostEqual(o.gain, .5 * .68 * 40_000)
            w_.renewing = {q["id"]}; self.assertEqual(strategy.same_pace(g, w_, state), []); self.assertEqual(strategy.same_pace(g, w_, {"lines": state["lines"]}), [])
        finally: renewal.look, strategy.pace = real, pace

    def test_long_lines_are_judged_on_profit_and_not_on_length(self):
        w_ = world.World(self.two_mines()); fast = max(e["speed"] for e in w_.engines if e["power"])
        self.assertTrue(strategy.sensible(w_, 400)); self.assertFalse(strategy.sensible(w_, 15)); self.assertFalse(strategy.sensible(w_, 11 * fast))

    def test_a_company_with_money_takes_the_longest_of_trains_that_earn_the_same(self):
        import types
        offer = lambda wagons, net, double=True: types.SimpleNamespace(wagons=wagons, net=net, double=double, need=100, payback=1)
        d = types.SimpleNamespace(src={"id": 0}, offer=offer(4, 1000), all=[offer(4, 1000), offer(7, 980), offer(9, 910), offer(12, 700)]); W = types.SimpleNamespace(spendable=10 ** 7, most_loan=300_000)
        with unittest.mock.patch.object(strategy, "patience", lambda w_: 4):
            self.assertEqual(strategy.roomy(W, d).wagons, 9); W.spendable = 200_000; self.assertEqual(strategy.roomy(W, d).wagons, 4)  # short of money: the best return

    def test_a_rich_company_starts_with_the_fastest_rail_type(self):
        import types
        row = lambda rt, speed, net, score: ((score, 1, {"id": 0}, {"id": 1}, 100, types.SimpleNamespace(net=net, need=400_000, engine={"speed": speed})), rt)
        rows = [row(0, 200, 640_000, 9), row(2, 336, 650_000, 5), row(3, 640, 620_000, 3)]; W = types.SimpleNamespace(spendable=5_000_000, most_loan=300_000)
        self.assertEqual([t for _, t in strategy.modern(W, rows)], [3]); self.assertEqual([t for _, t in strategy.modern(W, [*rows[:2], row(3, 640, 300_000, 3)])], [2])
        W.spendable = 200_000; self.assertEqual(strategy.modern(W, rows), rows)  # a small company takes the best return

    def test_of_many_routes_the_promising_ones_are_worked_out(self):
        import types
        cargo = {"days": [7, 255], "payment": 5916}; place = lambda n, x: {"id": n, "tile": [x, 0], "w": 1, "h": 1, "accepts": [1], "other_stations": 0, "produces": []}
        W = types.SimpleNamespace(cargos={1: cargo}, engines=[{"wagon": False, "speed": 112}], limits={"train_length": 7, "station_spread": 12}, routes=lambda: [], places=lambda: {}, full=7)
        with unittest.mock.patch.object(strategy, "full_length", lambda w_: 7), unittest.mock.patch.object(strategy, "beyond", lambda *a: 0):
            one = [(1, place(0, 0), place(100 + n, 30 + 5 * n), 100) for n in range(40)]; few = strategy.shortlist(W, one)
            self.assertLessEqual(len(few), strategy.MANY); self.assertEqual((few[0][2]["id"], few[-1][2]["id"]), (100, 139)); self.assertEqual(strategy.shortlist(W, one[:10]), one[:10])
            rows = [(1, place(n, 0), place(5000, 60), 10 + n) for n in range(2000)]; best = strategy.shortlist(W, rows)
            self.assertLessEqual(len(best), strategy.ROUTES); self.assertIn(rows[-1], best); self.assertNotIn(rows[0], best)

    def test_money_that_stays_idle_may_take_longer_to_come_back(self):
        world_ = lambda money, day=0: types.SimpleNamespace(spendable=money, most_loan=300_000, status={'year': 1953, 'month': 1, 'day': day})
        start = strategy.day_of(world_(0).status); self.addCleanup(setattr, strategy, 'EMPTY', None)
        self.assertEqual(strategy.patience(world_(600_000, 180)), 4); self.assertIsNone(strategy.World.limit(world_(600_000)))
        strategy.EMPTY = start
        self.assertEqual([strategy.patience(world_(600_000, d)) for d in (0, 90, 180, 900)], [4, 7, 10, strategy.LASTS])
        self.assertEqual(strategy.patience(world_(200_000, 900)), 4); self.assertIsNone(strategy.World.limit(world_(200_000, 900)))  # money is short again
        strategy.spent(world_(600_000), 9_000, .5); self.assertIsNotNone(strategy.EMPTY)  # one train does not use up the money
        strategy.spent(world_(600_000), 90_000, 8); self.assertIsNotNone(strategy.EMPTY)  # nor is a slow line a sign that better ones are back
        strategy.spent(world_(600_000), 90_000, 2); self.assertIsNone(strategy.EMPTY)

    def test_goes_on_looking_before_it_rests_and_says_why_money_is_idle(self):
        g = self.two_mines(); g.works[1]["produces"] = []; g.money = 3_000_000; memory, told = {}, []; real, log = strategy.expand, strategy.w.log
        def nothing(c, act, state, say, most, mem, *a): say("  Coal: X - Y: no flat free land"); say("No line pays back soon enough."); say("Nothing is built."); mem["unseen"] = left[0]; return False
        left = [5]; strategy.expand = nothing; strategy.w.log = lambda *a: told.append(" ".join(map(str, a)))
        try:
            state = strategy.load(); strategy.grow(g, state, memory); self.assertNotIn("looked", memory); left[0] = 0; strategy.grow(g, state, memory); self.assertIn("looked", memory)
        finally: strategy.expand = real; strategy.w.log = log
        self.assertTrue(any("lies idle" in t for t in told)); self.assertTrue(any("no flat free land" in t for t in told))

    def test_no_more_trains_where_trains_stand_still(self):
        g = self.two_mines(); w_ = world.World(g); q = strategy.load()["lines"][0]
        for v in w_.trains: v.update(speed=0, tile=[70, 70], stopped=False)
        self.assertEqual(strategy.stuck(w_, q), "")  # it may be a breakdown
        w_.status = w_.status | {"month": 3}; self.assertIn("stand still", strategy.stuck(w_, q)); [v.update(speed=50) for v in w_.trains]; self.assertEqual(strategy.stuck(w_, q), "")
        q["per_train"] = [[1951, 4, 9000], [1952, 8, 5000]]; self.assertIn("earn much less", strategy.stuck(w_, q))

    def test_interrupted_build_is_finished(self):
        g = Island(); g.on_post = lambda: len(g.posts) == 9 and config.STOP.touch()
        self.assertRaises(Halt, self.start, g); self.assertEqual(strategy.load()["lines"][0]["state"], "building")
        config.STOP.unlink(); g.on_post = None; self.start(g)
        lines_ = strategy.load()["lines"]; self.assertEqual((len(lines_), lines_[0]["state"], len(g.st)), (1, "running", 2))

    def test_waits_while_the_game_is_paused(self):
        g = Island(); calls = []; status = g.status
        g.status = lambda: calls.append(1) or status() | {"paused": len(calls) < 4}
        old, strategy.time.sleep = strategy.time.sleep, lambda s: self.assertEqual(g.posts, []) if len(calls) < 4 else old(s)
        try: self.assertTrue(self.start(g))
        finally: strategy.time.sleep = old

    def test_a_line_whose_train_fails_is_kept_and_finished(self):
        g = Island(); cmd = g.cmd
        g.cmd = lambda n, a, test=True: {"ok": False, "error": "no engine"} if n == "buy" else cmd(n, a, test)
        self.assertRaises(Halt, self.start, g); self.assertEqual([q["state"] for q in strategy.load()["lines"]], ["building"])
        g.cmd = cmd; self.start(g); self.assertEqual([q["state"] for q in strategy.load()["lines"]], ["running"])

    def test_other_freight_when_there_is_no_coal(self):
        g = Island(industries=[industry(0, "Forest", (20, 20), [(7, 160, 0)]), industry(1, "Sawmill", (120, 100), takes=[7])]); self.start(g, act=False)
        text = "\n".join(self.said); self.assertIn("Choice: Forest - Sawmill", text)

    def test_repays_only_when_the_income_is_steady(self):
        g = Island(money=190_000, industries=[industry(0, "Mine", (20, 20), [(1, 0, 0)])]); g.most = 100_000; g.years = [{"train_income": 40_000}]
        strategy.grow(g, {"lines": []}, {}); self.assertEqual(g.loan, 100_000)
        g.years.append({"train_income": 90_000}); strategy.grow(g, {"lines": []}, {}); self.assertEqual((g.loan, g.money), (0, 90_000))

    def two_mines(self):
        """A company with one running line and another mine without a station."""
        g = Island(industries=[industry(0, "Mine A", (20, 20), [(1, 160, 0)]), industry(1, "Mine B", (20, 120), [(1, 0, 0)]), industry(2, "Plant", (125, 70), takes=[1])])
        self.start(g); self.assertEqual(len(strategy.load()["lines"]), 1); return g

    def test_new_money_builds_the_next_line_by_itself(self):
        g = self.two_mines(); g.works[1]["produces"] = [[1, 160, 0]]; g.works[0]["produces"] = [[1, 160, 100]]
        g.money = 15_000; strategy.grow(g, strategy.load(), {}); self.assertEqual(len(strategy.load()["lines"]), 1)
        g.money = 400_000; strategy.grow(g, strategy.load(), {}); q = strategy.load()["lines"]
        self.assertEqual([(x["a"], x["state"]) for x in q], [("Mine A", "running"), ("Mine B", "running")]); self.assertGreaterEqual(g.money, 8000)

    def test_more_trains_only_while_cargo_waits(self):
        g = self.two_mines(); g.money = 100_000; q = strategy.load()["lines"][0]; had = len(g.veh); real = g.stations
        pile = lambda n, rating=70: setattr(g, "stations", lambda: [s | {"cargo": [[1, n, rating, 0]]} for s in real()])
        pile(10); strategy.grow(g, strategy.load(), {}); self.assertEqual(len(g.veh), had)
        pile(900); strategy.grow(g, strategy.load(), {}); self.assertGreater(len(g.veh), had); now = len(g.veh)
        self.assertEqual(strategy.load()["lines"][0]["trains"], now); self.assertFalse(any(v["stopped"] for v in g.veh.values()))
        strategy.grow(g, strategy.load(), {}); self.assertEqual(len(g.veh), now)  # the new ones make their first round first

    def test_a_weak_station_comes_before_a_new_line(self):
        """Mine B could have a line for the money there is, but the trains on the line of Mine A come first, also when the bot must save for them."""
        g = self.single_line(); self.owned(g); g.works[1]["produces"] = [[1, 160, 0]]; state = strategy.load(); q = state["lines"][0]; q["added"] = -9999; strategy.save(state); real = g.stations; self.away(g, 1)
        g.stations = lambda: [s | {"cargo": [[1, 900, 40, 0]]} for s in real()]; g.money = 400_000; w_ = world.World(g); o, = strategy.train_options(w_, strategy.load()); self.assertEqual(o.data["weak"], 40)
        memory = {}; old = strategy.daily; strategy.daily = lambda w: 1_000; self.addCleanup(setattr, strategy, "daily", old)
        g.money -= int(w_.spendable - o.price * .9); w_ = world.World(g)
        self.assertLess(w_.spendable, o.price)
        more = strategy.train_options(w_, strategy.load()); self.assertEqual([x.data.get("weak") for x in more], [40])
        done, keep = strategy.weak_first(g, w_, strategy.load(), memory, more); self.assertEqual((done, keep), ([], True)); self.assertIn("saving", memory)
        memory["weak"][1] = strategy.day_of(w_.status) - strategy.WEAK_WAIT - 1; self.assertFalse(strategy.weak_first(g, w_, strategy.load(), memory, more)[1])  # not for ever
        g.stations = lambda: [s | {"cargo": [[1, 900, 75, 0]]} for s in real()]; self.assertFalse([x for x in strategy.train_options(world.World(g), strategy.load()) if "weak" in x.data])
        g.stations = lambda: [s | {"cargo": [[1, 900, 40, 0]]} for s in real()]; g.money = 400_000; strategy.grow(g, strategy.load(), {}); self.assertEqual(len(strategy.load()["lines"]), 1); self.assertTrue(strategy.load()["lines"][0]["double"])

    def test_a_mine_without_a_branch_gets_platforms_at_the_station_that_is_there(self):
        """One station at the plant with four tracks, not a second one; and when it may not grow, a station of its own."""
        import gather
        for wide in (12, 4):
            self.setUp(); g = Island(industries=[industry(0, "Mine A", (20, 20), [(1, 160, 0)]), industry(1, "Mine B", (20, 120), [(1, 0, 0)]), industry(2, "Plant", (125, 70), takes=[1])]); self.start(g)
            first = strategy.load()["lines"][0]; w_ = world.World(g); at = strategy.home(w_, 1, w_.places()[2]); self.assertEqual(at["id"], first["stations"][1]); self.assertIsNone(strategy.home(w_, 2, w_.places()[2]))
            grid = planner.grid_from_bridge(g._exchange, tuple(g.status()["map"])); old = strategy.spread; strategy.spread = lambda c: wide
            try: sites = strategy.annex(g, grid, (), at, (20, 120), 7)
            finally: strategy.spread = old
            self.assertEqual(bool(sites), wide == 12)
            for q in sites:
                t = [q.at(u, v) for u in range(7) for v in (0, 1)] + [tuple(at["tile"]), (at["tile"][0] + at["w"] - 1, at["tile"][1] + at["h"] - 1)]
                for k in (0, 1): self.assertLess(max(p[k] for p in t) - min(p[k] for p in t), 12)

    def test_a_part_leaves_room_for_the_platforms_that_are_still_to_come(self):
        import stations
        g = self.g if hasattr(self, "g") and isinstance(self.g, Island) else Island(industries=[industry(0, "Mine A", (20, 20), [(1, 160, 0)]), industry(1, "Mine B", (20, 120), [(1, 0, 0)]), industry(2, "Plant", (125, 70), takes=[1])]); self.start(g)
        q = strategy.load()["lines"][0]; w_ = world.World(g); at = strategy.home(w_, 1, w_.places()[2]); grid = planner.grid_from_bridge(g._exchange, tuple(g.status()["map"])); info = json.loads((config.DATA / f"line_{q['id']}.json").read_text())["stations"][1]
        q["double"] = True; state = strategy.load(); state["lines"] = [q]; strategy.save(state)
        n = stations.notes(); n[str(at["id"])] = {"land": [[1, 1]], "shape": {"full_length": info["length"], "stages": [[0, 1], [0, 1, 2], [0, 1, 2, 3, 4]]}}; stations.keep(n)
        far = stations.to_come(at["id"]); self.assertEqual(len(far), 4); self.assertEqual(strategy.own_land(at["id"]), set())
        old = strategy.spread; strategy.spread = lambda c: 12
        try: sites = strategy.annex(g, grid, (), at, (20, 120), 7)
        finally: strategy.spread = old
        for s in sites:
            t = [s.at(u, v) for u in range(7) for v in (0, 1)] + far
            for k in (0, 1): self.assertLess(max(p[k] for p in t) - min(p[k] for p in t), 12)
        n[str(at["id"])]["shape"]["stages"] = [[0, 1]]; n[str(at["id"])]["land"] = [[1, 1]]; stations.keep(n)
        info["kind"], info["rows"] = "through", [0, 1]; f = config.DATA / f"line_{q['id']}.json"; plan = json.loads(f.read_text()); plan["stations"][1] = info; f.write_text(json.dumps(plan))
        self.assertEqual(stations.to_come(at["id"]), []); self.assertEqual(strategy.own_land(at["id"]), {(1, 1)})

    def test_a_part_keeps_its_own_corner_and_is_found_again(self):
        plan = {"stations": [{"tile": [5, 5]}, {"tile": [40, 40], "part": 9}]}; w_ = types.SimpleNamespace(stations=[{"id": 1, "tile": [6, 5]}, {"id": 9, "tile": [40, 30]}])
        self.assertTrue(strategy.stands(w_, plan, {"stations": [1, 9]})); self.assertEqual([p["tile"] for p in plan["stations"]], [[6, 5], [40, 40]])
        self.assertTrue(strategy.foot({"args": {"join": 9, "platforms": 1, "length": 1}})); self.assertFalse(strategy.foot({"args": {"join": 9, "platforms": 2, "length": 7}})); self.assertFalse(strategy.foot({"args": {"platforms": 1, "length": 1}}))

    def test_trains_fit_the_shorter_end_of_the_line(self):
        plan = {"stations": [{"length": 7}, {"length": 3}]}; own = {"id": 60, "stations": [1, 2]}; hook = {"id": 61, "hook": "h", "stations": [3, 2]}; state = {"lines": [own, hook]}
        for q in (own, hook): (config.DATA / f"line_{q['id']}.json").write_text(json.dumps(plan))
        self.assertEqual([strategy.fits(q, plan, state) for q in (own, hook)], [3, 3]); self.assertEqual(strategy.fits(hook, plan, {"lines": [hook]}), 7)

    def test_a_low_rating_alone_buys_one_train_a_round(self):
        g = self.two_mines(); g.money = 300_000; state = strategy.load(); q = state["lines"][0]; q["added"] = -9999; real = g.stations; g.stations = lambda: [s | {"cargo": [[1, 0, 20, 0]]} for s in real()]
        q["adds"] = []; w_ = world.World(g); o, = strategy.train_options(w_, state); self.assertIn("0 waiting", o.text); self.assertGreaterEqual(2 * o.data["offer"].wagons, q["train"]["wagons"])
        q["adds"] = [strategy.day_of(w_.status) - 20]; self.assertEqual(strategy.train_options(w_, state), []); q["adds"] = [strategy.day_of(w_.status) - 400]; self.assertEqual(len(strategy.train_options(w_, state)), 1)

    def single_line(self):
        """A company whose only line is single track."""
        real = economy.offers
        economy.offers = lambda *a, **k: (o for o in real(*a, **k) if not o.double)
        try: g = self.two_mines()
        finally: economy.offers = real
        self.assertFalse(strategy.load()["lines"][0]["double"]); return g

    def owned(self, g):
        """Give the station tiles their owner and number, so that routes can be followed on this map."""
        plan = json.loads((config.DATA / "line_1.json").read_text())
        for s, p in zip(g.st, plan["stations"]):
            for x in range(s["tile"][0], s["tile"][0] + s["w"]):
                for y in range(s["tile"][1], s["tile"][1] + s["h"]): r = g.row(x, y); r[0], r[2], r[3], r[6] = 0x50, s["id"], 2, p["axis"]

    def away(self, g, id_):
        """The trains there are now are halfway their line."""
        lane = json.loads((config.DATA / f"mainline_{id_}.json").read_text())["lanes"]["out"]; mid = list(lane[len(lane) // 2][:2])
        for v in g.veh.values(): v["tile"], v["stopped"] = mid, False

    def test_passing_places_let_more_trains_use_a_single_line(self):
        import passing, planner
        g = self.single_line(); self.owned(g); g.money = 300_000; state = strategy.load(); q = state["lines"][0]; passing.KNOWN.clear(); w_ = world.World(g); had = len(g.veh)
        cost, where, todo = (found := passing.offer(g, w_, q))[1]; self.assertGreater(cost, 0); self.assertTrue(all(s["line"] == "loop" for s in todo)); (i, j), = where
        self.assertEqual([s["name"] for s in todo[-2:]], ["signal", "signal"])  # until the very last one the old train can drive on in both directions
        lane = json.loads((config.DATA / "line_1.json").read_text())["mainline"]["lanes"]["out"]; self.assertGreaterEqual(sum(passing.size(p) for p in lane[i + 1:j]), 16 * 5)
        step, at, d = planner.step, tuple(lane[i][:2]), None  # the second track leads from the first point to the last one
        track = {tuple(s["args"]["tile"]): s["args"]["track"] for s in todo if s["name"] == "track"}; self.assertIn(at, track); self.assertIn(tuple(lane[j][:2]), track)
        for v in g.veh.values(): v["tile"], v["stopped"] = list(lane[1][:2]), False
        self.assertTrue(passing.lay(g, q, state, where, todo, 2)); q = strategy.load()["lines"][0]; self.assertEqual((q["double"], q["loops"], q["settle"]["more"]), (False, [[i, j]], 2)); plan = json.loads((config.DATA / "line_1.json").read_text())
        b = strategy.crew(g, 0, 0); b.use(plan); self.assertEqual([s for s in strategy.single(plan) if s["name"] in ("track", "signal") and not b.exists(s)], [])  # repairs know them too
        state = strategy.load(); strategy.settle(g, state); self.assertEqual(len(g.veh), had)  # the old train holds no path yet
        for v in g.veh.values(): v["tile"] = list(lane[i][:2])
        strategy.settle(g, state); self.assertEqual(len(g.veh), had)  # in the middle of it is not through it
        for v in g.veh.values(): v["tile"] = list(lane[-2][:2])
        strategy.settle(g, state); self.assertGreater(len([v for v in g.veh.values() if v["primary"]]), 1); self.assertNotIn("settle", strategy.load()["lines"][0])
        # One place more goes into the longest part that is left, and with no new trains nothing has to be waited for.
        state = strategy.load(); q = state["lines"][0]; passing.KNOWN.clear(); had = passing.widest(lane, q["loops"]); _, extra, todo = passing.offer(g, world.World(g), q)[1]; (u, v), = extra; n = len(g.veh)
        self.assertTrue(v < i or u > j); self.assertLess(passing.widest(lane, [*q["loops"], *extra]), had + 1e-9)
        for t in g.veh.values(): t["tile"] = list(lane[1][:2])
        self.assertTrue(passing.lay(g, q, state, extra, todo, 0)); q = strategy.load()["lines"][0]; self.assertEqual(q["loops"], sorted([[i, j], [u, v]])); self.assertNotIn("settle", q); self.assertEqual(len(g.veh), n)

    def test_a_passing_place_without_a_way_through_is_taken_away(self):
        import passing
        self.assertTrue(passing.smooth([(0, 0), (0, 1), (1, 0)])); self.assertFalse(passing.smooth([(0, 3), (3, 0), (0, 1)])); self.assertFalse(passing.smooth([(0, 1), (1, 2)]))  # the game knows no corners of 90 degrees
        g = self.single_line(); self.owned(g); g.money = 300_000; state = strategy.load(); q = state["lines"][0]; passing.KNOWN.clear(); w_ = world.World(g); _, where, todo = passing.offer(g, w_, q)[1]; plan = json.loads((config.DATA / "line_1.json").read_text())
        self.assertEqual(passing.groups([*todo, *todo]), [todo, todo]); self.assertTrue(passing.through(g, q, plan, [])); self.assertFalse(passing.through(g, q, plan, todo[-1:]))  # one-way without the other side
        lane = plan["mainline"]["lanes"]["out"]
        for v in g.veh.values(): v["tile"], v["stopped"] = list(lane[1][:2]), False
        old = passing.through; passing.through = lambda *a: False; sent = len(g.posts)
        try: self.assertFalse(passing.lay(g, q, state, where, todo, 2))
        finally: passing.through = old
        self.assertFalse(any(n == "signal" and a["tile"] == todo[-1]["args"]["tile"] for n, a in g.posts[sent:]))  # the old side never became one-way
        q = strategy.load()["lines"][0]; self.assertNotIn("loops", q); self.assertEqual(passing.offer(g, w_, q), {})  # and it is not tried again at once

    def test_a_passing_place_that_fails_leaves_the_line_as_it_was(self):
        import passing
        g = self.single_line(); self.owned(g); g.money = 300_000; state = strategy.load(); q = state["lines"][0]; passing.KNOWN.clear(); _, where, todo = passing.offer(g, world.World(g), q)[1]
        lane = json.loads((config.DATA / "line_1.json").read_text())["mainline"]["lanes"]["out"]
        for v in g.veh.values(): v["tile"], v["stopped"] = list(lane[1][:2]), False
        bad, first = todo[-1]["args"]["tile"], todo[0]["args"]["tile"]; old = g.cmd
        def cmd(n, a, test=True):
            if n == "signal" and a["tile"] == bad and g.row(*first)[0] >> 4 == 1: return {"ok": False, "cost": 0, "error": "no"}
            if n != "remove_track": return old(n, a, test)
            if not test: r = g.row(*a["tile"]); r[6] &= 63 & ~(1 << a["track"]); r[0] = r[0] if r[6] else 0
            return {"ok": True, "cost": 0}
        g.cmd = cmd
        self.assertFalse(passing.lay(g, q, state, where, todo, 2)); q = strategy.load()["lines"][0]; self.assertNotIn("loops", q); self.assertNotIn("settle", q)
        g.cmd = old; plan = json.loads((config.DATA / "line_1.json").read_text()); b = strategy.crew(g, 0, 0); b.use(plan | {"steps": plan["steps"] + todo})
        self.assertFalse(any(b.exists(s) for s in todo if s["name"] == "track")); self.assertEqual([s for s in strategy.single(plan) if s["name"] == "track" and not b.exists(s)], [])

    def test_no_more_trains_when_one_waits_behind_two_that_load(self):
        at = lambda **k: {"loading": False, "last_station": 8, "speed": 0, "stopped": False, "load": 0, "room": 60, "order": 0, "stops": [7, 8]} | k; line = {"id": 1, "src": 3, "cargo": 1, "stations": [7, 8]}; two = [at(loading=True, last_station=7)] * 2
        ask = lambda *trains: strategy.workless.queued(line, trains, [{"id": 7, "cargo": [[1, 0, 80, 0]]}], {})
        self.assertTrue(ask(*two, at()))
        for other in (at(speed=40), at(load=20, order=2), at(stopped=True)): self.assertFalse(ask(*two, other))
        self.assertFalse(ask(two[0], at()))

    def test_a_hook_up_without_a_destination_takes_that_of_the_line_it_ends_with(self):
        g = self.two_mines(); state = strategy.load(); q = state["lines"][0]; other = json.loads(json.dumps(q)) | {"id": 99, "dst": None, "b": "Some Station"}; state["lines"].append(other)
        strategy.watch(g, state, None); self.assertEqual((other["dst"], other["b"]), (q["dst"], q["b"])); self.assertNotIn("closed", other.get("trouble", ""))

    def test_the_tracks_before_the_platforms_belong_to_the_line(self):
        plan = {"mainline": {"lanes": {}}, "stations": [], "steps": [{"name": "track", "args": {"tile": [5, 6], "track": 0}}, {"name": "bridge", "args": {"tile": [9, 6], "end": [12, 6]}}]}
        self.assertEqual(strategy.footprint(plan), {(5, 6), (9, 6), (12, 6)})

    def test_a_station_that_does_not_reach_its_mine_gets_a_tile_beside_it(self):
        g = Island(); mine = g.works[0]; x, y = mine["tile"]; g.st = [{"id": 7, "tile": [x + 10, y], "w": 2, "h": 2, "name": "Mine", "cargo": []}]; line = {"id": 1, "cargo": 1, "src": mine["id"], "stations": [7, 8], "a": mine["name"], "b": "Plant"}
        g.stations = lambda: g.st; self.assertTrue(accept.apart_from_source(g, world.World(g), line)); self.assertTrue(accept.widen(g, world.World(g), line, strategy.crew, 1000, True))
        name, a = g.posts[-1]; self.assertEqual((name, a["join"]), ("station", 7)); self.assertIn(mine["id"], g.call("catchment", list=[[*a["tile"], 1, 1]])["areas"][0]["industries"]); self.assertNotIn("refused", line)
        g.st[0]["tile"] = [x + 5, y]; self.assertFalse(accept.apart_from_source(g, world.World(g), line))

    def test_a_town_that_stops_taking_goods_gets_one_more_station_tile(self):
        g = Island(); g.wants = [5]; g.places = [{"id": 3, "name": "Town", "population": 2000, "tile": [60, 60], "supply": []}]; g.st = [{"id": 8, "tile": [68, 58], "w": 2, "h": 4, "name": "Town"}]
        takes, own = [], dict(g.st[0]); g.stations = lambda: [own | {"cargo": list(takes)}]; line = {"id": 1, "cargo": 5, "stations": [7, 8], "a": "Works", "b": "Town"}
        ask, since = g.call, [0]; joined = lambda: 5 in g.wants and any(n == "station" for n, _ in g.posts[since[0]:])
        g.call = lambda op, **a: {"areas": [{"accepts": {"5": 8} if joined() else {}, "industries": []}]} if op == "catchment" and a["list"] == [[68, 58, 1, 1]] else ask(op, **a)
        w_ = world.World(g); self.assertTrue(accept.missing(w_, line)); takes.append([5, 0, 0, False]); self.assertTrue(accept.missing(world.World(g), line))
        self.assertTrue(accept.widen(g, w_, line, strategy.crew, 1000)); name, a = g.posts[-1]; self.assertEqual((name, a["join"], a["platforms"], a["length"]), ("station", 8, 1, 1))
        self.assertTrue(all(abs(p - q) < 12 for p, q in zip(a["tile"], (68, 58)))); had = len(g.posts)
        self.assertFalse(accept.widen(g, w_, line, strategy.crew, 1030)); self.assertEqual(len(g.posts), had)  # not again and again
        g.wants = []; self.assertFalse(accept.widen(g, world.World(g), line, strategy.crew, 2000)); self.assertEqual(len(g.posts), had); self.assertTrue(line["refused"])
        # An angry council refuses: trees first, and the tile at the next look.
        since[0] = len(g.posts); g.wants = [5]; g.places[0]["rating"] = -400; line["dst"] = "t3"; real = g.cmd
        g.cmd = lambda name, a, test=True: {"ok": False, "error": "local authority refuses to allow this"} if name == "station" and g.places[0]["rating"] < -200 else {"ok": True, "cost": 20, "posted": True} if name == "trees" and not g.posts.append((name, a)) else real(name, a, test)
        self.assertFalse(accept.widen(g, world.World(g), line, strategy.crew, 3000)); trees = [a["tile"] for n, a in g.posts if n == "trees"]; self.assertEqual(len({tuple(t) for t in trees}), 36)
        line["shut"] = g.status()["tick"] - 100 * accept.DAY; accept.widen(g, world.World(g), line, strategy.crew, 3000 + accept.WAIT); self.assertFalse(line["refused"])  # new trees may still help
        line["shut"] -= 100 * accept.DAY; accept.widen(g, world.World(g), line, strategy.crew, 3000 + 2 * accept.WAIT); self.assertTrue(line["refused"])  # half a year is enough
        g.places[0]["rating"] = -148; self.assertTrue(accept.widen(g, world.World(g), line, strategy.crew, 3001 + 2 * accept.WAIT))
        # The tile beside an industry, refused after the track cost trees: trees, and at once again.
        g.places[0]["rating"] = -300; keep = g.cmd; g.cmd = lambda name, a, test=True: (g.places[0].update(rating=-150) if name == "trees" else None) or keep(name, a, test)
        strategy.lay_feet(strategy.crew(g, 20_000, 0), {"railtype": 0, "stations": [{"foot": [50, 90]}]}, line | {"stations": [8]}); self.assertEqual(g.posts[-1][1]["join"], 8)
        takes[:] = [[5, 0, 0, True]]; self.assertFalse(accept.missing(world.World(g), line))

    def test_several_tiles_together_where_no_single_one_is_enough(self):
        """Fort Methill took no goods for three years: every tile added a little, none of them enough, so nothing was built."""
        g = Island(); g.places = [{"id": 3, "name": "Town", "population": 2000, "tile": [60, 60], "supply": []}]; g.st = [{"id": 8, "tile": [68, 58], "w": 2, "h": 4, "name": "Town"}]; real, each = g.call, [2]
        own = dict(g.st[0]); g.stations = lambda: [own | {"cargo": [[5, 0, 0, False]]}]; line = {"id": 1, "cargo": 5, "stations": [7, 8], "a": "Works", "b": "Town", "dst": "t3"}; built = lambda: sum(n == "station" for n, _ in g.posts)
        now = lambda: 4 + each[0] * built()
        g.call = lambda op, **a: {"areas": [{"accepts": {"5": now() if q[:2] == [68, 58] else now() + each[0]}, "industries": []} for q in a["list"]]} if op == "catchment" else real(op, **a)
        self.assertTrue(accept.widen(g, world.World(g), line, strategy.crew, 1000)); self.assertEqual(built(), 2); self.assertEqual(line["paid"], 1000)
        g.posts.clear(); each[0] = 1; line.pop("widened"); self.assertFalse(accept.widen(g, world.World(g), line, strategy.crew, 2000)); self.assertEqual(built(), accept.TILES)  # never more than a few at a time

    def test_a_town_station_with_hardly_a_house_to_spare_gets_a_tile_in_time(self):
        g = Island(); g.places = [{"id": 3, "name": "Town", "population": 2000, "tile": [60, 60], "supply": []}]; g.st = [{"id": 8, "tile": [68, 58], "w": 2, "h": 4, "name": "Town"}]; have, best = [9], 14; real = g.call
        g.stations = lambda: [s | {"cargo": [[5, 0, 0, True]]} for s in g.st]; line = {"id": 1, "cargo": 5, "stations": [7, 8], "a": "Works", "b": "Town", "dst": "t3"}
        g.call = lambda op, **a: {"areas": [{"accepts": {"5": have[0] if q[:2] == [68, 58] else best}, "industries": []} for q in a["list"]]} if op == "catchment" else real(op, **a)
        self.assertTrue(accept.strengthen(g, world.World(g), line, strategy.crew)); self.assertEqual((g.posts[-1][0], g.posts[-1][1]["join"]), ("station", 8)); had = len(g.posts)
        best = 9; self.assertFalse(accept.strengthen(g, world.World(g), line, strategy.crew)); have[0], best = 12, 30; self.assertFalse(accept.strengthen(g, world.World(g), line, strategy.crew)); self.assertEqual(len(g.posts), had)

    def test_a_source_whose_town_takes_nothing_any_more_gets_a_new_line(self):
        g = self.two_mines(); state = strategy.load(); q = state["lines"][0]; g.works[0]["produces"] = [[1, 160, 150]]; left = lambda: next((r[3] for r in world.World(g).routes() if r[1]["id"] == 0), 0); self.assertEqual(left(), 10)
        q.update(trouble="Plant does not accept Coal any more", refused=True); strategy.save(state); self.assertEqual(left(), 160); self.assertEqual(world.stranded(state["lines"]), {(0, 1)})
        state["lines"].append(q | {"id": 2, "trouble": "", "refused": False}); strategy.save(state); self.assertEqual(left(), 10)  # it has one

    def test_the_day_since_which_nobody_takes_the_cargo_is_written_down(self):
        g = self.two_mines(); real, no = accept.missing, [True]; accept.missing = lambda *a: no[0]; self.addCleanup(setattr, accept, "missing", real); self.addCleanup(setattr, accept, "widen", accept.widen); accept.widen = lambda *a: False
        def look(**k): state = strategy.load(); q = state["lines"][0]; q.update(k); strategy.watch(g, state, None); return q.get("shut")
        now = g.status()["tick"]; self.assertEqual(look(), now); self.assertEqual(look(shut=5), 5); no[0] = False; self.assertIsNone(look()); no[0] = True
        self.assertEqual(look(trouble="Plant does not accept Coal any more", paid=strategy.day_of(g.status()) - 100), now - 100 * accept.DAY)  # noticed by an older version

    def test_a_rich_company_without_a_line_plans_its_first_one_at_once(self):
        g = Island(); g.money = 5_000_000; strategy.PLANS.clear(); strategy.POOL = threads = Threads(False)
        self.assertTrue(strategy.survey(g, world.World(g), 1, self.said.append)); self.assertEqual(threads.todo, [])

    def test_a_rich_company_plans_its_routes_in_the_background(self):
        p = unittest.mock.patch.object(strategy, 'fresh', lambda state: False); p.start(); self.addCleanup(p.stop)  # it has a line that runs
        g = Island(); w_ = world.World(g); now = strategy._survey(g, w_, 9, self.said.append); self.assertTrue(now); strategy.PLANS.clear()
        g.money = 5_000_000; w_ = world.World(g); strategy.POOL = threads = Threads(False); found, looks, most = [], 0, 0
        while not found and looks < 20:
            found = strategy.survey(g, w_, 9, self.said.append); most = max(most, len(threads.todo))
            if not looks: self.assertEqual(found, []); self.assertGreater(w_.unseen, 0)  # so the bot looks again soon
            threads.run(); looks += 1
        self.assertTrue(found); self.assertLessEqual(most, 2 * strategy.THREADS)
        for _ in range(20): strategy.survey(g, w_, 9, self.said.append); threads.run()
        self.assertEqual(w_.unseen, 0); self.assertEqual(strategy.AHEAD, {})  # every route has its answer, and nothing stays behind

    def test_extra_trains_do_not_wait_for_the_planning_of_routes(self):
        g = self.two_mines(); g.money = 90_000; state, memory = strategy.load(), {"trains": strategy.day_of(g.status())}; q = state["lines"][0]; q["added"] = -9999; q["adds"] = []; strategy.save(state)
        real, plan = g.stations, strategy.detail; g.stations = lambda: [s | {"cargo": [[1, 900, 50, 0]]} for s in real()]; had = len(g.veh); seen = []
        def slow(*a, **k): memory["trains"] = -99; seen.append(len(g.veh)); return "no way"
        strategy.detail = slow; strategy.PLANS.clear()
        try: strategy.grow(g, state, memory)
        finally: strategy.detail, g.stations = plan, real; strategy.MEANWHILE = lambda: None
        self.assertGreater(len(g.veh), had); self.assertLess(memory["trains"], strategy.day_of(g.status()) + 1)

    def test_a_station_farther_away_reaches_its_industry_with_one_joined_tile(self):
        g = Island(); g.money = 600_000; mine = g.works[0]; x, y = mine["tile"]
        for i in range(x - 8, x + 12):  # a ring of our own things leaves only single tiles beside the mine
            for j in range(y - 8, y + 12):
                if not (x <= i < x + mine["w"] and y <= j < y + mine["h"]) and (i + j) % 3 == 0 and abs(i - x - 2) + abs(j - y - 2) > 6: g.row(i, j)[0] = 0x20
        w_ = world.World(g); d = next(d for d in strategy.survey(g, w_, 9, self.said.append) if d.src["id"] == mine["id"]); a = d.plan["stations"][0]; self.assertIn("foot", a)
        r = [*a["tile"], *((a["platforms"], a["length"]) if a["axis"] else (a["length"], a["platforms"]))]; self.assertTrue(strategy.within(r, a["foot"], 12)); self.assertIn(tuple(a["foot"]), strategy.footprint(d.plan))
        d.offer = max((o for o in d.offers if o.need <= w_.spendable), key=lambda o: o.worth); state = strategy.load(); line = strategy.open_line(w_, d, state); strategy.build(g, line, state)
        self.assertEqual(line["state"], "running"); self.assertTrue(any(n == "station" and p.get("join") == line["stations"][0] and list(p["tile"]) == a["foot"] for n, p in g.posts))

    def test_the_loan_goes_back_as_soon_as_it_is_not_needed(self):
        g = self.two_mines(); self.assertGreater(g.loan, 0); g.money = 650_000 + g.loan; strategy.grow(g, strategy.load(), {}); self.assertEqual(g.loan, 0)

    def test_a_line_that_is_never_paid_gets_no_more_trains(self):
        g = self.two_mines(); old = strategy.accept.missing; strategy.accept.missing = lambda *_: False; self.addCleanup(setattr, strategy.accept, "missing", old); real = g.vehicles; g.now = [-100, 0]; g.vehicles = lambda: [v | {"profit": g.now[0], "profit_last": g.now[1]} for v in real()]
        y = {"n": 0}; status = g.status
        def later(): s = status(); m = s["month"] - 1 + y["n"]; return s | {"month": m % 12 + 1, "year": s["year"] + m // 12}
        g.status = later; line = lambda: strategy.load()["lines"][0]
        def month(profit, last): y["n"] += 1; g.now = [profit, last]; strategy.watch(g, strategy.load(), None); return line().get("trouble", "")
        self.assertEqual([month(-200 - 50 * i, 0) for i in range(3)], ["", "", ""]); self.assertEqual(month(900, 0), "")
        said = [month(800 - 50 * i, 0) for i in range(12)]; self.assertEqual(said[1], ""); self.assertIn("no income", said[-1]); self.assertEqual(len({t for t in said if t}), 1)
        self.assertEqual(strategy.train_options(world.World(g), strategy.load()), [])
        self.assertIn("no income", month(-40, 200)); self.assertEqual(month(700, 200), "")

    def test_what_a_failed_line_built_is_cleared_with_its_joined_tile(self):
        g = Island(); b = strategy.crew(g, 50_000, 0); one = {"name": "station", "line": "station_a", "args": {"tile": [40, 40], "railtype": 0, "axis": 0, "platforms": 2, "length": 4}}
        b.build({"steps": [one]}); sid = g.st[-1]["id"]; more = {"name": "station", "args": {"tile": [47, 46], "railtype": 0, "axis": 0, "platforms": 1, "length": 1, "join": sid}}; g.cmd("station", more["args"], test=False); b.log_built.append(more)
        gone = []; real = g.cmd
        def cmd(name, a, test=True):
            if name == "clear" and not test: gone.append(tuple(a["tile"])); g.row(*a["tile"])[0] = 0; g.st[-1].update(tile=[40, 40], w=4, h=2); return {"ok": True, "posted": True}
            return real(name, a, test)
        g.cmd = cmd; strategy.scrap(b, {}); self.assertEqual(gone[0], (47, 46)); self.assertEqual(len(gone), 9)

    def test_a_line_whose_trains_are_replaced_gets_new_ones_of_the_new_kind(self):
        g = self.two_mines(); g.money = 300_000; state = strategy.load(); q = state["lines"][0]; q["added"] = -9999; q["adds"] = []; real = g.stations; g.stations = lambda: [s | {"cargo": [[1, 900, 50, 0]]} for s in real()]
        w_ = world.World(g); o, = strategy.train_options(w_, state); o = o.data["offer"]; w_.renewing = {q["id"]}; self.assertEqual(strategy.train_options(w_, state), [])  # other rails are on their way
        w_.wishes = {q["id"]: {"engine": o.engine["id"], "wagon": o.wagon["id"], "wagons": 1}}; self.assertEqual(len(strategy.train_options(w_, state)), 1)
        w_.wishes[q["id"]]["engine"] = -1; self.assertEqual(strategy.train_options(w_, state), [])

    def test_a_line_without_trains_gets_new_ones(self):
        g = self.two_mines(); state = strategy.load(); q = state["lines"][0]; g.money = 200_000; g.veh.clear()
        o, = strategy.train_options(world.World(g), state); self.assertIn("has no trains left", o.text); self.assertLess(o.payback, 1.5)
        strategy.add_trains(g, o, state); self.assertGreaterEqual(len(g.veh), 1); self.assertEqual(q["double"], strategy.load()["lines"][0]["double"])

    def test_a_line_without_an_engine_for_sale_does_not_stop_the_others(self):
        g = self.two_mines(); g.money = 300_000; state = strategy.load(); q = state["lines"][0]; q["added"] = -9999; q["adds"] = []; real = g.stations; g.stations = lambda: [s | {"cargo": [[1, 900, 50, 0]]} for s in real()]
        w_ = world.World(g); self.assertTrue(strategy.train_options(w_, state)); w_.locomotives = lambda railtype: []; self.assertEqual(strategy.train_options(w_, state), [])

    def test_a_mistake_in_buying_trains_does_not_stop_the_rest_of_the_look(self):
        import options; g = self.two_mines(); g.money = 2_000_000; O = options.Option; add, offered = strategy.train_options, options.offered; asked = []
        def broken(*a): raise ValueError("max() iterable argument is empty")
        strategy.train_options = broken; options.offered = lambda *a: asked.append(1) or []
        try: strategy.grow(g, strategy.load(), {})
        finally: strategy.train_options, options.offered = add, offered
        self.assertTrue(asked)

    def test_a_line_that_waits_for_other_rails_is_not_without_income(self):
        g = self.two_mines(); q = strategy.load()["lines"][0]; q["paid"] = strategy.day_of(g.status()) - 900; q["earned"] = {str(v["id"]): [v["profit"], v["profit_last"]] for v in strategy.trains_of(world.World(g), q)}
        self.assertGreater(strategy.unpaid(world.World(g), dict(q)), 800); f = config.DATA / "renewal.json"
        for stage, days in ((None, False), ("convert", False), ("engines", True)):
            f.write_text(json.dumps({"jobs": [{"kind": "rail", "lines": [q["id"]], "price": 0, "spent": 0, "stage": stage}]})); self.assertEqual(strategy.unpaid(world.World(g), dict(q)) > 0, days)
        f.unlink()

    def test_a_mistake_that_comes_back_is_told_again(self):
        import options; said, log = [], options.w.log; options.w.log = lambda *a: said.append(a[0]); self.addCleanup(setattr, options.w, "log", log)
        def wrong(): raise ValueError("again")
        for _ in range(100): options.ask(None, wrong)
        self.assertEqual(len(said), 3); self.assertIn("100 times", said[-1])

    def test_monorail_and_maglev_only_with_idle_money(self):
        import options; g = self.two_mines(); O = options.Option; rail = O("better rails", "x", 9_000, 90_000, data={"kind": "rail", "railtype": 3, "lines": [1], "todo": {}}); old = options.ask, strategy.swims
        options.ask = lambda name, *a, **k: [rail] if name == "renewal" else k.get("default")
        try:
            for rich in (False, True): strategy.swims = lambda w: rich; self.assertEqual([o.text for o in options.offered(g, world.World(g), strategy.load(), {})], ["x"] * rich)
        finally: options.ask, strategy.swims = old

    def test_a_single_line_gets_its_second_lane_when_cargo_waits(self):
        g = self.single_line(); g.money = 300_000; real = g.stations; g.stations = lambda: [s | {"cargo": [[1, 900, 50, 0]]} for s in real()]
        had = len(g.veh); strategy.grow(g, strategy.load(), {}); state = strategy.load(); q = state["lines"][0]
        self.assertEqual((q["state"], q["double"], "doubling" in q), ("running", True, False)); self.assertEqual(len(g.veh), had); self.assertEqual(q["trains"], had)
        # The old train set out without signals and holds no path: nothing may start before it has passed one.
        strategy.settle(g, state); self.assertEqual(len(g.veh), had); self.assertEqual(strategy.train_options(world.World(g), state), [])
        self.away(g, 1); strategy.settle(g, state); q = strategy.load()["lines"][0]; self.assertGreater(len(g.veh), had); self.assertEqual(len(g.veh), q["trains"]); self.assertNotIn("settle", q)
        self.assertEqual(json.loads((config.DATA / "mainline_1.json").read_text())["built"], ["out", "back"]); g.stations = real
        plan = json.loads((config.DATA / "line_1.json").read_text()); b = strategy.crew(g, 0, 0); b.use(plan)
        self.assertEqual([s for s in plan["steps"] if s["name"] == "track" and not b.exists(s)], [])

    def test_a_line_that_moves_gets_no_trains_or_second_lane(self):
        import move
        g = self.single_line(); g.money = 300_000; real = g.stations; g.stations = lambda: [s | {"cargo": [[1, 900, 50, 0]]} for s in real()]; state = strategy.load()
        self.assertTrue(strategy.train_options(world.World(g), state)); old = move.busy; move.busy = lambda: {state["lines"][0]["id"]}; self.addCleanup(setattr, move, "busy", old); self.assertEqual(strategy.train_options(world.World(g), state), [])

    def test_nothing_that_ratings_offer_is_done_to_a_line_that_moves(self):
        import move, options
        g = self.single_line(); g.money = 300_000; state = strategy.load(); n = state["lines"][0]["id"]; tried = []
        def swap(at, name, new): self.addCleanup(setattr, at, name, getattr(at, name)); setattr(at, name, new)
        swap(options, "offered", lambda *a: [options.Option("trains", "2 more", 10_000, 9_000, 1, "ratings", {"line": n})]); swap(strategy, "attempt", lambda c, o, *a: tried.append(o.data["line"]) or True)
        for busy, want in ({n}, []), (set(), [n]): tried.clear(); swap(move, "busy", lambda busy=busy: busy); strategy.grow(g, state, {}); self.assertEqual([x for x in tried if x == n][:1], want)

    def test_no_room_for_the_second_lane_keeps_the_single_line(self):
        g = self.single_line(); g.money = 300_000; real = g.stations; g.stations = lambda: [s | {"cargo": [[1, 900, 50, 0]]} for s in real()]
        x, y = json.loads((config.DATA / "mainline_1.json").read_text())["lanes"]["back"][20][:2]; g.row(x, y)[0] = 0x30  # a house
        near, strategy.planner.second_lane = strategy.planner.second_lane, lambda *a, **k: None; self.addCleanup(setattr, strategy.planner, "second_lane", near)
        old = g.cmd; g.cmd = lambda n, a, test=True: {"ok": False, "cost": 0, "error": "house in the way"} if [x, y] in (list(a.get("tile", ())), list(a.get("end", ()))) else old(n, a, test)
        strategy.grow(g, strategy.load(), {}); q = strategy.load()["lines"][0]
        self.assertEqual((q["state"], q["double"], q["trains"], q["no_double"]), ("running", False, 1, strategy.day_of(world.World(g).status))); self.assertTrue(strategy.no_lane(world.World(g), q))

    def test_the_second_lane_goes_around_a_house(self):
        g = self.single_line(); g.money = 300_000; real = g.stations; g.stations = lambda: [s | {"cargo": [[1, 900, 50, 0]]} for s in real()]
        x, y = json.loads((config.DATA / "mainline_1.json").read_text())["lanes"]["back"][20][:2]; g.row(x, y)[0] = 0x30
        old = g.cmd; g.cmd = lambda n, a, test=True: {"ok": False, "cost": 0, "error": "house in the way"} if [x, y] in (list(a.get("tile", ())), list(a.get("end", ()))) else old(n, a, test)
        strategy.grow(g, strategy.load(), {}); q = strategy.load()["lines"][0]; self.assertEqual((q["state"], q["double"], "no_double" in q), ("running", True, False))
        main, plan = (json.loads((config.DATA / f"{k}_1.json").read_text()) for k in ("mainline", "line")); self.assertNotIn([x, y], [p[:2] for p in main["lanes"]["back"]]); self.assertEqual(main["lanes"]["back"], plan["mainline"]["lanes"]["back"])
        b = strategy.crew(g, 0, 0); b.use(plan); self.assertEqual([s for s in plan["steps"] if s["name"] == "track" and not b.exists(s)], [])

    def test_saves_a_little_for_a_much_better_line(self):
        g = self.two_mines(); g.works += [industry(4, "Good mine", (20, 120), [(1, 200, 0)]), industry(5, "Bad mine", (100, 140), [(1, 30, 0)])]; g.works[1]["produces"] = []; g.works[0]["produces"] = [[1, 160, 160]]
        g.years = [{"train_income": 200_000}, {"train_income": 300_000}]; g.money = 30_000; memory = {}
        strategy.expand(g, True, strategy.load(), self.said.append, 1, memory); self.assertIn("Saving about", self.said[-2]); self.assertIn("Good mine", self.said[-2])
        self.assertEqual(len(strategy.load()["lines"]), 1); self.assertGreater(memory["short"], 0)
        g.money = 300_000; strategy.expand(g, True, strategy.load(), self.said.append, 1, memory); self.assertEqual(strategy.load()["lines"][-1]["a"], "Good mine")

    def test_the_bank_leaves_working_money(self):
        at = lambda n: types.SimpleNamespace(spendable=n, most_loan=300_000)
        self.assertEqual([strategy.unneeded(at(n)) for n in (100_000, 150_000, 200_000)], [-50_000, 0, 50_000])

    def test_saving_ends_when_something_as_good_can_be_built_now(self):
        self.apart(); g = self.two_mines(); g.works += [industry(4, "Good mine", (20, 120), [(1, 200, 0)])]; g.works[1]["produces"] = []; g.works[0]["produces"] = [[1, 160, 160]]
        g.years = [{"train_income": 200_000}, {"train_income": 300_000}]; g.money = 400_000; w_ = world.World(g); day = strategy.day_of(w_.status)
        goal = {"key": (0, 99, 1), "price": 900_000, "need": 900_000, "payback": .1, "day": day}; real = strategy.survey; self.addCleanup(setattr, strategy, "survey", real)
        def with_goal(*a):
            found = real(*a); goal["key"] = found[0].src["id"], found[0].dst["id"], found[0].cargo
            return found
        strategy.survey = with_goal
        for payback, builds in ((9, True), (-9, False)):
            memory = {"goal": goal | {"payback": payback}}; memory["goal"]["key"] = (4, 2, 1); picks, why = strategy.choose(g, world.World(g), self.said.append, 1, memory)
            self.assertEqual(bool(picks), builds or "is there" in why, why)

    def test_a_source_is_not_used_up_by_a_tiny_line(self):
        works = [industry(0, "Mine", (10, 10), [(1, 160, 0)]), industry(1, "Near", (32, 20), takes=[1]), industry(2, "Far", (140, 130), takes=[1])]
        w_ = world.World(Island(industries=works, money=400_000)); near, far = (w_.places()[i] for i in (1, 2)); mine = w_.places()[0]
        self.assertTrue(strategy.wasted(w_, 1, mine, near, 160)); self.assertFalse(strategy.wasted(w_, 1, mine, far, 160))
        self.assertEqual({r[3]["name"] for r in strategy.rough(w_, 600, 0, [4])}, {"Far"})
        alone = world.World(Island(industries=works[:2], money=400_000)); self.assertEqual({r[3]["name"] for r in strategy.rough(alone, 600, 0, [4])}, {"Near"})  # a short line is better than none

    def test_leaving_the_shared_destination_is_only_for_something_clearly_better(self):
        old = strategy.load; self.addCleanup(setattr, strategy, "load", old); strategy.load = lambda: {"lines": [], "goals": {"1": [5]}}
        mine = industry(0, "Mine", (0, 0), [(1, 100, 0)]); net = {5: 31_000, 6: 79_000, 7: 12_000}
        rows = [((1, 1, mine, industry(i, str(i), (50, 50), takes=[1]), 100, types.SimpleNamespace(net=n)), 0) for i, n in net.items()]
        self.assertEqual([r[0][3]["id"] for r in strategy.one_goal(None, rows, self.said.append)], [6])

    def test_lowered_corners_are_no_tiles_of_a_line(self):
        steps = [{'name': 'lower', 'args': {'tile': [5, 5], 'end': [5, 7]}}, {'name': 'tunnel', 'args': {'tile': [5, 5], 'end': [9, 5]}}]
        self.assertEqual(strategy.ground(steps), {(5, 5), (9, 5)})

    def test_a_plan_that_keeps_failing_makes_room_for_the_next(self):
        place = lambda n: {'id': n, 'name': str(n)}; d = types.SimpleNamespace(src=place(3), dst=place(4), cargo=1, plan={'railtype': 0}); key = 3, 4, 1
        self.addCleanup(strategy.PLANS.clear); strategy.PLANS.clear(); memory = {'goal': {'key': key}}
        self.assertEqual([strategy.refused(memory, d, day) for day in (1, 100, 101)], [False] * 3); self.assertIn('goal', memory)  # the first is long ago
        self.assertTrue(strategy.refused(memory, d, 102)); self.assertNotIn('goal', memory); self.assertIsInstance(strategy.PLANS[0, 1, 3, 4][1], str)

    def test_a_saving_goal_stays_what_it_was(self):
        self.apart()
        g = self.two_mines(); g.works += [industry(4, "Good mine", (20, 120), [(1, 200, 0)])]; g.works[1]["produces"] = []; g.works[0]["produces"] = [[1, 160, 160]]
        g.years = [{"train_income": 200_000}, {"train_income": 300_000}]; g.money = 30_000; memory = {}
        look = lambda: strategy.choose(g, world.World(g), self.said.append, 1, memory)
        picks, why = look(); self.assertEqual(picks, []); goal = dict(memory["goal"]); self.assertIn("Saving about", why)
        strategy.looked_after(memory); g.month = 2; g.money += 3_000; look(); self.assertEqual(memory["goal"], goal)  # more money does not make the goal dearer
        g.money = round(goal["need"]) + 8_100 + 3_000; picks, why = look(); self.assertEqual([d.src["name"] for d in picks], ["Good mine"]); self.assertIn("is there", why)
        g.money = 30_000; day = strategy.day_of; strategy.day_of = lambda s: day(s) + 200
        try: self.assertNotIn("Saving", look()[1]); self.assertNotIn("goal", memory); self.assertNotIn("Saving", look()[1])  # the wait is over and does not start again
        finally: strategy.day_of = day

    def towns(self, g, *spots):
        g.places = [{"id": n, "name": f"Town {n}", "population": 4000, "tile": list(xy), "supply": [[0, 900, 0]]} for n, xy in enumerate(spots)]
        for x, y in spots:
            for i in range(-6, 7, 2):
                for j in range(-6, 1): g.row(x + i, y + j)[0] = 0x30

    def test_products_go_on_to_a_town_that_takes_them(self):
        g = Island(industries=[industry(0, "Forest", (20, 20), [(7, 160, 100)]), industry(1, "Sawmill", (130, 30), [(5, 120, 0)], [7]) | {"turns": [[7, 5, 256]]}])
        self.towns(g, (60, 120)); g.wants = [5]
        self.assertEqual([q for q in world.World(g).routes() if q[0] == 5], [])  # one good month is not enough
        for _ in range(12): world.remember(world.World(g))
        w_ = world.World(g)
        self.assertIn((5, 1, "t0", 120), [(q[0], q[1]["id"], q[2]["id"], q[3]) for q in w_.routes()])
        self.assertGreater(strategy.beyond(w_, 7, g.works[0], g.works[1], 160), 5000)  # wood is worth more because goods follow
        self.start(g); q = strategy.load()["lines"]; self.assertIn(("Sawmill", "t0"), [(x["a"], x["dst"]) for x in q]); self.assertEqual(strategy.load()["goals"]["5"], ["t0"])
        g.wants = []; w2 = world.World(g); self.assertEqual([q for q in w2.routes() if q[0] == 5], [])

    def test_a_line_between_towns_does_not_wait_until_ratings_says_so(self):
        g = Island(industries=[industry(0, "Dead mine", (80, 80))]); self.towns(g, (30, 40), (125, 110)); self.start(g); q = strategy.load()["lines"][0]
        self.assertEqual((q["src"], q["dst"], q["cargo"], q["state"]), ("t0", "t1", 0, "running")); self.assertNotIn("goals", strategy.load())
        self.assertFalse(any(a.get("full_load") for n, a in g.posts if n == "order_station"))

    def test_a_shared_destination_that_cannot_be_reached_does_not_stop_the_others(self):
        mine, near, far = {'id': 1, 'name': 'Mine'}, {'id': 2, 'name': 'Near'}, {'id': 3, 'name': 'Far'}; offer = lambda net: argparse.Namespace(net=net)
        rows = [((1, 0, mine, far, 100, offer(1000)), 0), ((1, 0, mine, near, 100, offer(900)), 0)]; strategy.save({'lines': [], 'goals': {'0': [3]}}); self.addCleanup(strategy.PLANS.clear)
        self.assertEqual([r[0][3]['id'] for r in strategy.one_goal(None, rows, lambda t: None)], [3])
        strategy.PLANS[0, 0, 1, 3] = (0, 'no flat free land'); self.assertEqual([r[0][3]['id'] for r in strategy.one_goal(None, rows, lambda t: None)], [3, 2])

    def test_a_rich_company_goes_on_to_the_next_destination_when_the_best_ones_are_impossible(self):
        p = unittest.mock.patch.object(strategy, 'fresh', lambda state: False); p.start(); self.addCleanup(p.stop)  # it has a line that runs
        import gather; self.addCleanup(setattr, gather, 'EARLY', gather.EARLY); gather.EARLY = False  # with it, sources look at the shared place first, one at a time
        g = Island(); g.money = 5_000_000; w_ = world.World(g); mine = {'id': 1, 'name': 'Mine'}; ends = [{'id': n, 'name': f'Place {n}'} for n in range(2, 7)]; offer = lambda net: argparse.Namespace(net=net)
        rows = [(1000 - 200 * n, 0, mine, j, 100, offer(1000 - 200 * n)) for n, j in enumerate(ends)]; asked = []; old = strategy.rough, strategy.priced, strategy.PLACES; self.addCleanup(strategy.PLANS.clear); strategy.PLANS.clear()
        def priced(c, world, grid, t, cargo, i, j, *_): asked.append(j['id']); strategy.PLANS[t, cargo, i['id'], j['id']] = 0, 'no flat free land'; return 'no flat free land'
        def looks(goals, n):
            strategy.save({'lines': [], 'goals': goals}); strategy.PLANS.clear(); out = []
            for _ in range(n): asked.clear(); strategy.survey(g, w_, 9, self.said.append); out.append(max(asked))
            return out
        strategy.rough, strategy.priced, strategy.PLACES = lambda *a: rows, priced, 2
        try: self.assertEqual(looks({}, 3), [3, 5, 6]); self.assertEqual(looks({'0': [5]}, 2), [2, 5])  # only the best place earns more than twice as much as the shared one; after it comes the shared one
        finally: strategy.rough, strategy.priced, strategy.PLACES = old

    def test_a_full_destination_gets_a_second_one(self):
        import gather
        g = self.two_mines(); state = strategy.load(); w_ = world.World(g); memory = {}
        line = state["lines"][0]; at_ = {q["id"]: q["tile"] for q in w_.stations}; mine, plant = (at_[i] for i in line["stations"]); start = w_.status
        def queue(tile):
            for v in w_.trains: v.update(speed=0, tile=[tile[0] + 9, tile[1] + 9], stopped=False)
        def later(month, year=1950): w_.status = start | {"month": month, "year": year}; return strategy.spread_out(g, w_, state, memory)
        queue(mine); self.assertFalse(later(1)); self.assertFalse(later(4))  # waiting to load says nothing about the destination
        queue(plant); self.assertFalse(later(5)); self.assertFalse(later(6)); self.assertTrue(later(9)); self.assertIn(str(line["dst"]), state["full"])
        queue(mine); later(10, 1951); self.assertNotIn(str(line["dst"]), state["full"])  # after a year it gets another chance
        queue(plant); later(11, 1951); later(12, 1951); self.assertTrue(later(3, 1952))
        o = lambda net: type("O", (), {"net": net}); at = lambda i, n: {"id": i, "name": n}
        rows = [((0, 1, at(5, "Mine"), at(2, "Plant"), 9, o(100)), 0), ((0, 1, at(5, "Mine"), at(3, "Other"), 9, o(60)), 0)]
        ends = lambda: [r[0][3]["name"] for r in strategy.one_goal(types.SimpleNamespace(limits={"station_spread": 12}), rows, self.said.append)]; real = gather.pairs; self.addCleanup(setattr, gather, "pairs", real)
        gather.pairs = lambda s, cargo, dst: int(dst == 2); self.assertEqual(ends(), ["Plant"])  # first a second pair of tracks to the same place
        gather.pairs = lambda s, cargo, dst: 2 * (dst == 2); self.assertEqual(ends(), ["Other"])

    def test_an_unfinished_line_does_not_block_the_others(self):
        g = self.two_mines(); g.works[1]["produces"] = [[1, 160, 0]]; g.works[0]["produces"] = [[1, 160, 100]]; g.money = 400_000; state = strategy.load()
        state["lines"].append({"id": 9, "state": "building", "src": 7, "dst": 2, "cargo": 1, "a": "X", "b": "Y", "double": True}); strategy.save(state)
        def broken(c, line, state): raise Halt("failed", "in the way")
        real, strategy.finish = strategy.finish, broken
        try: strategy.grow(g, strategy.load(), {}); q = strategy.load()["lines"]
        finally: strategy.finish = real
        self.assertEqual([(x["a"], x["state"]) for x in q], [("Mine A", "running"), ("X", "building"), ("Mine B", "running")]); self.assertEqual(q[1]["tries"], 1)

    def test_extra_trains_and_second_lane_when_a_station_has_grown(self):
        for make in (self.two_mines, self.single_line):
            for f in Path(BOX.name).iterdir(): f.unlink()
            g = make(); g.money = 300_000; g.st[0]["tile"] = [g.st[0]["tile"][0] - 2, g.st[0]["tile"][1]]; g.st[0]["w"] += 2  # another piece was joined to it
            real = g.stations; g.stations = lambda: [s | {"cargo": [[1, 900, 50, 0]]} for s in real()]; had, built = len(g.veh), sum(n == "station" for n, _ in g.posts)
            strategy.grow(g, strategy.load(), {}); self.away(g, 1); strategy.settle(g, strategy.load()); q = strategy.load()["lines"][0]
            self.assertGreater(len(g.veh), had); self.assertEqual((q["state"], q["double"], sum(n == "station" for n, _ in g.posts)), ("running", True, built))

    def test_a_map_with_many_towns(self):
        g = Island(); g.wants = [5]; g.places = [{"id": n, "name": f"Town {n}", "population": 500, "tile": [5 + n % 30 * 5, 5 + n // 30 * 5], "supply": []} for n in range(600)]
        w_ = world.World(g); self.assertEqual((len(w_.town_takes), w_.town_takes[599]), (600, {5}))

    def test_no_station_right_next_to_another_one(self):
        kind = np.zeros((9, 9), np.int64); kind[4, 4:6] = 5
        self.assertEqual({tuple(t) for t in strategy.stations_ring(kind).tolist()}, {(y, x) for y in (3, 4, 5) for x in (3, 4, 5, 6)} - {(4, 4), (4, 5)})

    def test_a_closed_mine_is_reported_once_and_gets_no_trains(self):
        g = self.two_mines(); g.works = g.works[1:]; strategy.watch(g, strategy.load(), None)
        q = strategy.load(); self.assertIn("has closed", q["lines"][0]["trouble"]); self.assertEqual(strategy.train_options(world.World(g), q), [])


class Lanes(unittest.TestCase):
    def grid(self, size=200, bumps=0, seed=1):
        rng = np.random.default_rng(seed); g = {k: np.zeros((size, size), np.int64) for k in planner.NAMES}; g["height"][:] = 1
        for _ in range(bumps):
            x, y, r = rng.integers(20, size - 20, 2).tolist() + [int(rng.integers(3, 12))]
            yy, xx = np.mgrid[:size, :size]; g["height"] = np.maximum(g["height"], 1 + np.maximum(0, r - np.maximum(abs(xx - x), abs(yy - y))) // 2)
        return planner._derive(g)

    def route(self, g, a=(40, 40), b=(150, 120), **kw):
        near = lambda xy: [s for s in planner.find_sites(g, planner.masks(g)[1], np.where(np.hypot(*(np.mgrid[:200, :200] - np.array(xy)[::-1, None, None])) < 6, 3, 0), xy, 4, b if xy == a else a, 20)]
        return json.loads(json.dumps(planner.plan_route(g, a, b, 0, 4, sites=[near(a), near(b)], **kw), default=lambda o: o.item()))

    def test_lanes_are_adjacent_and_never_head_on(self):
        for seed in range(4):
            g = self.grid(bumps=12, seed=seed)
            try: p = self.route(g)
            except planner.PlanError: continue
            bad, apart = lane_problems(p)
            self.assertEqual((bad, check_planner.check(g, p)), ([], [])); self.assertEqual(apart, p["stats"]["not_adjacent"])
            self.assertLessEqual(apart, len(p["mainline"]["lanes"]["back"]) // 4)

    def test_flat_land_gives_no_gap_and_places_for_branches(self):
        p = self.route(self.grid()); self.assertEqual(p["stats"]["not_adjacent"], 0); self.assertTrue(p["mainline"]["slots"])

    def test_bridges_lie_side_by_side(self):
        g = self.grid(); g["type"][:, 90:93] = 0x20; g["z"][:] = 0  # a road right across the map, at the height of the sea: no tunnel can go below it
        p = self.route(g); self.assertEqual((p["stats"]["not_adjacent"], check_planner.check(g, p)), (0, []))
        self.assertEqual((p["stats"]["out"]["bridges"], p["stats"]["back"]["bridges"]), (1, 1))

    def test_tunnels_lie_side_by_side(self):
        g = self.grid(); g["type"][:, 90:93] = 0x20; g["z"][:] = 3
        p = self.route(g); self.assertEqual((p["stats"]["not_adjacent"], check_planner.check(g, p)), (0, [])); self.assertEqual(sum(s["name"] == "tunnel" for s in p["steps"]), 2)

    def test_split_round_an_obstacle_is_reported(self):
        g = self.grid(); g["z"][:] = 0; g["type"][:, 90] = 0x50; g["type"][60, 90] = g["type"][75, 90] = 0  # a wall with two holes of one tile
        p = self.route(g); self.assertGreater(p["stats"]["not_adjacent"], 0); self.assertEqual(check_planner.check(g, p), [])

    def test_the_checker_sees_a_lane_on_the_wrong_side(self):
        p = self.route(self.grid()); q = json.loads(json.dumps(p)); out = q["mainline"]["lanes"]["out"]
        q["mainline"]["lanes"]["back"] = out; self.assertTrue(lane_problems(q)[0])

    def test_single_track_keeps_the_second_lane_free(self):
        p = self.route(self.grid()); part = strategy.single(p); laid = {t for s in part for t in lines.builder.step_tiles(s)}
        self.assertFalse(any(s["name"] == "signal" for s in part))
        alone = {tuple(q[:2]) for q in p["mainline"]["lanes"]["back"]} - {tuple(q[:2]) for q in p["mainline"]["lanes"]["out"]}
        self.assertFalse(laid & alone)

    def test_bridge_types_follow_what_exists(self):
        rows = [[0, 32, 0, 64, 80], [2, 64, 0, 5, 144], [9, 256, 0, 2, 240]]
        self.assertEqual([planner.bridge_type(3, rows, s) for s in (50, 100, 300)], [0, 2, 2])
        self.assertRaises(planner.PlanError, planner.bridge_type, 70, rows, 50)


class InHand(unittest.TestCase):
    def test_several_things_a_round_long_before_the_company_is_rich(self):
        from types import SimpleNamespace as NS
        for cash, steady, several, rich in ((20_000, True, False, False), (120_000, True, True, False), (120_000, False, False, False), (400_000, True, True, True)):
            w = NS(spendable=cash, most_loan=300_000, steady=steady); self.assertEqual((strategy.in_hand(w), strategy.flush(w)), (several, rich), cash)


class Crowded(unittest.TestCase):
    """A second line for a source whose heap stays."""
    def ask(self, waiting=5000, rating=42, swims=True, lines=1, made=1800, **kw):
        line = {"id": 1, "src": 7, "cargo": 5, "state": "running", "stations": [80, 81], "started": [2100, 1], "added": 0} | kw; old = strategy.swims, strategy.trains_of
        import types; SimpleNamespace = types.SimpleNamespace; w = SimpleNamespace(status={"year": 2170, "month": 1, "day": 1}, stations=[{"id": 80 + 10 * n, "cargo": [[5, waiting, rating, 0]]} for n in range(4)],
                            places=lambda: {7: {"produces": [(5, 9000, 100)], "turns": True}}, usual=lambda i, cargo: made)
        strategy.swims, strategy.trains_of = lambda w: swims, lambda w, q: [1]
        try: return strategy.crowded(w, [line | {"id": n, "stations": [80 + 10 * n, 81]} for n in range(lines)])
        finally: strategy.swims, strategy.trains_of = old

    def test_the_log_tells_each_reason_once(self):
        import types
        from unittest import mock
        w = types.SimpleNamespace(places=lambda: {7: {"name": "Works"}}, cargos={5: {"name": "Goods"}}); told, said = [], []; strategy._heaps.clear()
        with mock.patch.object(strategy.w, "log", lambda *a: told.append(" ".join(map(str, a)))):
            for n in (1, 2):
                say = strategy.tell_crowded(w, {(7, 5)}, [], said.append); say(f"  Goods: Works ({n} a month) - Town: no land"); say("  Coal: Mine (3 a month) - Plant: no land")
        self.assertEqual(len(said), 4); self.assertEqual(told, ["New line for Works: 0 routes to look at", "New line for Works: Goods: Works (1 a month) - Town: no land"])

    def test_only_where_a_heap_stays_with_idle_money(self):
        self.assertEqual(self.ask(), {(7, 5)}); self.assertEqual(self.ask(lines=2), {(7, 5)}); self.assertEqual(self.ask(lines=3), set())
        for no in ({"waiting": 1700}, {"waiting": 1400, "made": 300}, {"rating": 75}, {"swims": False}, {"trouble": "x"}, {"state": "building"}, {"started": [2169, 1]}, {"added": strategy.day_of({"year": 2169, "month": 1, "day": 1})}):
            self.assertEqual(self.ask(**no), set(), no)


class Refused(unittest.TestCase):
    """A plan that the game refuses must say so, also when no land is left around the refused tiles."""
    def reason(self, answers):
        from types import SimpleNamespace as NS; from unittest import mock
        rows = iter(answers); w = NS(status={'year': 2100, 'month': 1, 'day': 1}, limits={'train_length': 3}, spendable=0, most_loan=1)
        plan = lambda: NS(offer=None, needs='', plan={'failures': [{'name': 'track', 'tile': [5, 6], 'error': 'owned by a town'}]})
        with mock.patch.dict(strategy.PLANS, clear=True), mock.patch.object(strategy, 'later', lambda key: False), mock.patch.object(strategy.dataclasses, 'replace', lambda g, **k: g), \
             mock.patch.object(strategy, 'detail', lambda *a: plan() if (x := next(rows)) is None else x):
            return strategy.priced(None, w, None, 3, 1, {'id': 1}, {'id': 2}, 900, None)

    def test_the_first_refusal_is_the_reason(self):
        self.assertEqual(self.reason([None, 'no flat free land for a 3-tile station at Mine']), 'the game refuses track at (5, 6): owned by a town')
        self.assertEqual(self.reason(['no flat free land for a 3-tile station at Mine']), 'no flat free land for a 3-tile station at Mine')


class Room(unittest.TestCase):
    """A shared end station is put where it can grow."""
    def test_open_land_has_room_and_a_wall_takes_it(self):
        import numpy as np
        free = np.ones((80, 80), bool); grid = {"z": np.zeros((80, 80), np.int64)}; site = strategy.planner.Site(40, 40, 2, 7, 0, None)
        self.assertEqual(strategy.room_for(grid, free, site, 7), strategy.WIDE)
        for v in (-1, 2): x, y = site.at(3, v); free[y, x] = False  # something stands on both sides of the platforms
        self.assertEqual(strategy.room_for(grid, free, site, 7), 0)


class Places(unittest.TestCase):
    def test_the_last_places_for_trains_stay_free_for_replacing(self):
        import world
        w_ = world.World.__new__(world.World)
        for most, have, left in ((500, 400, 100 - world.SPARE), (500, 498, 0), (500, 500, 0), (10, 8, 2)):
            w_.limits = {"trains": most}; w_.trains = [0] * have; self.assertEqual(w_.slots, left)


if __name__ == "__main__":
    unittest.main()
