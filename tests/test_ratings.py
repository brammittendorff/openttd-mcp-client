"""Tests for the rating of cargo sources: the formula of the game, what every remedy would add, statues and extra trains. No real game is contacted."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent / "trainbot")]
BOX = tempfile.TemporaryDirectory()
os.environ.update(BOT_ENV=str(Path(BOX.name) / "none"), BOT_DATA=BOX.name, OTTD_SERVER="127.0.0.1:3999", OTTD_COMPANY="3", BOT_RAILTYPE="", BOT_LINE_BUDGET="", BOT_RESERVE="")

import config
import jams
import options
import economy
import ratings as r
import world
from builder import Halt
from test_strategy import COAL, Island, industry

LINE = {"id": 1, "state": "running", "src": 0, "dst": 1, "a": "Mine", "b": "Plant", "cargo": 1, "stations": [7, 8], "double": True, "trains": 3, "capital": 90_000, "train_cost": 20_000, "train": {"engine": 2, "wagon": 5, "wagons": 4}}


class Valley(Island):
    """Two towns, a mine that belongs to the first one, and a line with trains that load now and then."""

    def __init__(self, trains=3, heap=60, rating=60, made=160, money=60_000_000, **kw):
        super().__init__(money=money, industries=[industry(0, "Mine", (20, 20), [(1, made, made * rating // 100)]), industry(1, "Plant", (120, 100), takes=[1])], **kw)
        self.places = [{"id": 3, "name": "Down", "population": 900, "tile": [60, 60], "statue": False, "rating": -300}, {"id": 4, "name": "Downham", "population": 900, "tile": [22, 30], "statue": False, "rating": 0}]
        self.loan = 0
        self.goods, self.today, self.loads, self.statue_error, self.asked = {7: [1, heap, rating, False]}, [1950, 1, 1], False, "", []
        self.st = [{"id": 7, "name": "Downham Mines", "tile": [24, 20], "w": 3, "h": 2}, {"id": 8, "name": "Down Woods", "tile": [116, 100], "w": 3, "h": 2}]
        self.fleet = [{"id": 50 + i, "primary": True, "tile": [60 + i, 60], "stops": [7, 8], "engine": 2, "room": 120, "load": 0, "loading": False, "last_station": 8, "stopped": False, "crashed": False, "speed": 90,
                       "running": 2000, "profit": 9000, "profit_last": 9000, "age": 4000, "order": 0, "orders": 3, "length": 40, "max_age": 5490, "reliability": 80, "units": [[2, 1, 0]] + [[5, 1, 30]] * 4} for i in range(trains)]

    def status(self): return super().status() | dict(zip(("year", "month", "day"), self.today)) | {"climate": 0}
    def engines(self): return [e | {"for_sale": True} for e in super().engines()]
    def stations(self): return [s | {"cargo": [self.goods[s["id"]]] if s["id"] in self.goods else []} for s in self.st]
    def vehicles(self): return [v | ({"loading": True, "last_station": 7} if self.loads and i == 0 else {}) for i, v in enumerate(self.fleet)]

    def call(self, op, **a):
        if op == "engines": return {"engines": [e | {"for_sale": True} for e in self.engines()]}
        if op == "railtypes": return {"types": [[True, 0] for _ in a["list"]]}
        return super().call(op, **a)

    def cmd(self, name, a, test=True):
        if name != "statue": return super().cmd(name, a, test)
        self.asked.append((a["town"], test)); town = next(t for t in self.places if t["id"] == a["town"])
        if self.statue_error or town["statue"]: return {"ok": False, "error": self.statue_error or "unknown"}
        if not test: town["statue"] = True; self.money -= 100_000
        return {"ok": True, "cost": 100_000, "posted": not test}


class Base(unittest.TestCase):
    def setUp(self):
        for f in config.DATA.glob("*.json"): f.unlink()
        self.said = []; self.log, r.w.log = r.w.log, lambda *a: self.said.append(" ".join(map(str, a)))
        self.addCleanup(setattr, r.w, "log", self.log); self.addCleanup(setattr, r, "STATUE_YEARS", r.STATUE_YEARS); r.STATUE_YEARS = 1000  # the mine of these tests is a small one

    def line(self, double=True, distance=140, **kw):
        s = lambda x, y: {"town": "x", "tile": [x, y], "axis": 0, "platforms": 2, "length": 3, "exit": 0, "houses": 1, "depot": [x + 5, y]}
        (config.DATA / "line_1.json").write_text(json.dumps({"railtype": 0, "steps": [], "stations": [s(24, 20), s(116, 100)], "stats": {"distance": distance}, "mainline": {"lanes": {"out": [], "back": []}, "train_length": 3}}))
        return {"lines": [json.loads(json.dumps(LINE | {"double": double} | kw))]}

    def watched(self, g, state, days=120):
        """Look for so many days."""
        for n in range(days):
            y, m = divmod(n // 30, 12); g.today = [1950 + y, m + 1, n % 30 + 1]; r.look(g, state)

    def only(self, g, state): found = r.sources(g, world.World(g), state); self.assertEqual(len(found), 1); return found[0]


class Formula(unittest.TestCase):
    def test_the_points_of_the_game(self):
        self.assertEqual([r.speed_points(v) for v in (0, 64, 85, 88, 89, 112, 160, 255, 400)], [0, 0, 0, 0, 1, 6, 18, 42, 42])
        self.assertEqual([r.pickup_points(d) for d in (0, 7.5, 8, 15, 16, 30, 31, 52.5, 53, 600)], [130, 130, 95, 95, 50, 50, 25, 25, 0, 0])
        # The game divides the heap by the number of next stops and one: half of the heap counts.
        self.assertEqual([r.waiting_points(n) for n in (0, 201, 202, 601, 602, 1201, 1202, 2001, 2002, 3001, 3002)], [40, 40, 30, 30, 10, 10, 0, 0, -35, -35, -90])
        self.assertEqual([r.age_points(y) for y in (0, .9, 1, 2.5, 3, 20)], [33, 33, 20, 10, 0, 0])

    def test_an_industry_grows_above_sixty_percent(self):
        self.assertLess(r.growth(60), 0); self.assertGreater(r.growth(61), 0); self.assertAlmostEqual(r.growth(81), 2 * r.growth(80))


class Explain(unittest.TestCase):
    def source(self, **kw):
        return r.Source(LINE, 7, 0, "Mine", 1, 4, **({"made": 200, "grows": True, "trains": 4, "load": 120, "trip": 90, "distance": 100, "speed": 6, "best_speed": 160, "rating": 69, "loading": .9, "seen": 100, "cargo_row": COAL} | kw))

    def test_a_perfect_line_needs_a_statue(self):
        s = self.source(); e = r.explain(s); self.assertEqual(sum(e["parts"].values()), 176); self.assertEqual(e["lack"], "no statue"); self.assertGreaterEqual(e["remedies"]["statue"]["percent"], 79)
        self.assertGreater(e["remedies"]["statue"]["money"], 0); self.assertEqual(e["remedies"]["faster trains"]["points"], 12); self.assertNotIn("no heap", e["remedies"])

    def test_the_parts_add_up_to_the_rating(self):
        for kw in ({"rating": 45}, {"rating": 48, "waiting": 0, "heap": 1400}, {"rating": 78, "statue": True}): s = self.source(**kw); self.assertAlmostEqual(sum(s.parts.values()), s.rating * 2.55)

    def test_cargo_counts_only_when_the_trains_can_take_it(self):
        full = self.source(rating=45, waiting=0, heap=1400, loading=.1, trains=1, load=60); self.assertFalse(full.ample); self.assertEqual(full.money(80), (0, 0))
        self.assertGreater(full.money(80, more=3)[1], 0); self.assertGreater(self.source(rating=55).money(65)[0], .1 * 200 * 12)  # crossing 60% makes the mine grow as well
        self.assertAlmostEqual(self.source(rating=55, grows=False).money(65)[0], .1 * 200 * 12)

    def test_where_the_production_can_grow_one_train_always_waits(self):
        s = self.source(rating=70, loading=.3, speed=0, age=33); self.assertGreater(s.parts["pickup"], 100); self.assertFalse(r.content(s))
        self.assertTrue(r.content(self.source(rating=70, loading=.9, speed=0, age=33))); self.assertTrue(r.content(self.source(rating=70, loading=.3, speed=0, age=33, grows=False)))
        grows, still = (self.source(rating=58, loading=.3, trains=3, grows=g) for g in (True, False))  # the same train is worth more where the mine grows by it
        self.assertGreater(r.better([grows], 4, 120, 90)[0], 1.1 * r.better([still], 4, 120, 90)[0])

    def test_a_bunch_is_not_a_lack_of_trains(self):
        self.assertEqual(r.explain(self.source(rating=30, trains=12, loading=.2))["lack"], "its trains run in a bunch"); self.assertEqual(r.explain(self.source(rating=30, trains=2, loading=.2))["lack"], "a train seldom loads")


class Seen(Base):
    def test_averages_and_a_pause_after_a_change(self):
        g, state = Valley(rating=60), self.line(); self.watched(g, state, 100); m = r.notes()["seen"]["7"]; self.assertAlmostEqual(m["rating"], 60.5); self.assertGreaterEqual(m["days"], 95); self.assertEqual(m["loading"], 0)
        g.goods[7][2] = 80; g.today = [1950, 4, 21]; r.look(g, state); self.assertTrue(61 < r.notes()["seen"]["7"]["rating"] < 70)
        n = r.notes(); n["seen"]["7"].update({"from": 1950 * 365 + 300, "rating": 70}); r.keep(n); g.today = [1950, 5, 1]; r.look(g, state); self.assertEqual(r.notes()["seen"]["7"]["rating"], 70)
        g.goods[7][2] = 0; g.today = [1950, 12, 1]; r.look(g, state)  # without a rating there is nothing to learn
        self.assertEqual(r.notes()["seen"]["7"]["rating"], 70)

    def test_the_town_is_the_one_in_the_name(self):
        w_ = world.World(Valley()); self.assertEqual(r.town_of(w_, "Downham Mines", [60, 60])["id"], 4); self.assertEqual(r.town_of(w_, "Down Woods", [22, 30])["id"], 3); self.assertEqual(r.town_of(w_, "My own name", [58, 60])["id"], 3)

    def test_a_cause_is_told_once_a_year_or_when_it_is_another(self):
        g, state = Valley(rating=60), self.line(); self.watched(g, state); s = self.only(g, state)
        tell = lambda day, lack, rating=60: (setattr(s, "rating", rating), r.tell([(s, r.explain(s) | {"lack": lack})], day))
        tell(1000, "no statue"); self.assertEqual(len(self.said), 1); self.assertIn("rating Mine, Coal: 60%", self.said[0]); tell(1200, "no statue"); self.assertEqual(len(self.said), 1)
        tell(1210, "1,400 waits"); tell(1300, "1,250 waits"); self.assertEqual(len(self.said), 2); tell(1700, "1,300 waits"); self.assertEqual(len(self.said), 3); tell(1710, "", 78); self.assertIn("that is good", self.said[-1]); tell(1720, "", 78); self.assertEqual(len(self.said), 4)


class Remedies(Base):
    def test_a_statue_for_the_town_of_the_station_only(self):
        g, state = Valley(rating=68), self.line(); g.loads = True; self.watched(g, state)
        (o,) = r.options(g, state, 12); self.assertEqual((o.kind, o.data["town"], o.price), ("statue", 4, 100_000)); self.assertGreater(o.gain, 0); self.assertTrue(all(test for _, test in g.asked))
        o.maker = "ratings"; options.do(g, o, state); self.assertTrue(g.places[1]["statue"]); self.assertFalse(g.places[0]["statue"]); self.assertEqual(sum(not t for _, t in g.asked), 1)
        self.assertEqual(r.do(g, o, state), 0); self.assertEqual(sum(not t for _, t in g.asked), 1)  # never twice
        self.assertGreater(r.notes()["seen"]["7"]["from"], 0); self.assertEqual(r.statues(g, world.World(g), state, r.sources(g, world.World(g), state), {}), [])

    def test_no_statue_that_does_not_pay_or_is_refused(self):
        g, state = Valley(rating=68, made=6), self.line(); g.loads = True; self.watched(g, state); self.assertEqual(r.options(g, state, 12), [])
        g = Valley(rating=81); g.loads = True; self.watched(g, state); self.assertEqual(r.options(g, state, 12), [])  # good enough
        g = Valley(rating=68); g.loads = True; g.statue_error = "no suitable place"; self.watched(g, state); self.assertEqual(r.options(g, state, 12), [])
        g.statue_error = ""; found = r.options(g, state, 12); g.statue_error = "no suitable place"
        with self.assertRaises(Halt): r.do(g, found[0], state)

    def test_a_statue_only_with_money_to_spare_and_when_it_pays_back_soon(self):
        g, state = Valley(rating=68), self.line(); g.loads = True; self.watched(g, state); w_ = world.World(g); see = lambda w_, why: r.statues(g, w_, state, r.sources(g, w_, state), why)
        self.assertEqual(len(see(w_, {})), 1); g.money = int(world.World(g).most_loan); self.assertEqual(see(world.World(g), {}), [])  # new lines come first
        g.money = 60_000_000; g.loan = 10_000; self.assertEqual(len(see(world.World(g), {})), 1); g.loan = 0
        old, r.STATUE_YEARS = r.STATUE_YEARS, .1; why = {}
        try: self.assertEqual(see(world.World(g), why), []); self.assertIn("a statue costs 100,000 for", why[7][0])
        finally: r.STATUE_YEARS = old

    def trains(self, g, state): w_ = world.World(g); return r.more_trains(g, w_, state, r.sources(g, w_, state), {})

    def test_trains_where_a_heap_lies(self):
        g, state = Valley(trains=3, heap=1400, rating=41, made=300), self.line(); self.watched(g, state)
        (o,) = self.trains(g, state); self.assertEqual((o.kind, o.data["line"]), ("trains", 1)); self.assertEqual(o.data["offer"].capital, o.price); self.assertTrue(1 <= o.data["offer"].trains <= 3); self.assertGreater(o.gain, 0)

    def test_no_trains_before_it_is_known_or_where_they_do_not_help(self):
        g, state = Valley(trains=3, heap=1400, rating=41, made=300), self.line(); self.watched(g, state, 40); self.assertEqual(self.trains(g, state), [])
        self.watched(g, state); g.today = [1950, 4, 28]; state["lines"][0]["added"] = 1950 * 365 + 4 * 30; self.assertEqual(self.trains(g, state), [])  # the last one must show first what it does
        state["lines"][0].pop("added"); self.assertEqual(len(self.trains(g, state)), 1); state["lines"][0]["room"] = 3; self.assertEqual(self.trains(g, state), [])  # the main line is full
        state["lines"][0].pop("room"); old, jams.advice = jams.advice, lambda *a, **k: {"add_trains": False}
        try: self.assertEqual(self.trains(g, state), [])
        finally: jams.advice = old
        g = Valley(trains=12, heap=100, rating=35, made=100); self.watched(g, state); self.assertEqual(self.trains(g, state), [])  # a bunch

    def test_trains_that_are_being_replaced_only_wait_when_there_is_room_enough(self):
        g, state = Valley(trains=2, heap=1400, rating=41, made=300), self.line(); self.small(g, 1); self.watched(g, state); w_ = world.World(g); found = r.sources(g, w_, state); see = lambda why: r.more_trains(g, w_, state, found, why)
        self.assertLess(economy.cover(found[0].capacity(), found[0].made), r.SHORT); o = see({})[0].data["offer"]; w_.renewing = w_.midway = {1}; why = {}
        self.assertEqual(see(why), []); self.assertIn("its trains are being replaced first", why[7])  # other rails: nobody knows yet which train it becomes
        w_.wishes = {1: {"engine": o.engine["id"], "wagon": o.wagon["id"], "wagons": 1}}; self.assertEqual(len(see({})), 1); short, r.SHORT = r.SHORT, 0
        try: self.assertEqual(see({}), []); w_.midway = set(); self.assertEqual(len(see({})), 1)  # it takes more than a year: no reason to wait any longer
        finally: r.SHORT = short

    def small(self, g, wagons):
        for v in g.fleet: v.update(room=30 * wagons, units=[[2, 1, 0]] + [[5, 1, 30]] * wagons)

    def longer(self, g, state): w_ = world.World(g); return r.longer(g, w_, state, r.sources(g, w_, state), {})

    def test_longer_trains_where_small_ones_leave_cargo_behind(self):
        g, state = Valley(trains=12, heap=1400, rating=41, made=300), self.line(); self.small(g, 1); self.watched(g, state); (o,) = self.longer(g, state)
        job = o.data["todo"]["1"]; self.assertEqual((job["engine"], job["wagon"], o.data["lines"]), (2, 5, [1])); self.assertTrue(1 < job["wagons"] <= 5)  # what fits three tiles
        self.assertEqual(o.price, 12 * 1000 * (job["wagons"] - 1)); self.assertGreater(o.gain, 0)
        import renewal
        done = []; old, renewal.do = renewal.do, lambda c, option, st: done.append(option.data["lines"])
        try: r.do(g, o, state)
        finally: renewal.do = old
        self.assertEqual(done, [[1]])

    def test_no_longer_trains_where_they_are_long_or_wait_for_cargo(self):
        g, state = Valley(trains=12, heap=1400, rating=41, made=300), self.line(); self.small(g, 5); self.watched(g, state); self.assertEqual(self.longer(g, state), [])
        g = Valley(trains=3, heap=20, rating=69, made=30); g.loads = True; self.watched(g, state); self.assertEqual(self.longer(g, state), [])

    def test_the_old_length_again_where_longer_trains_did_harm(self):
        g, state = Valley(trains=3, heap=20, rating=35, made=100), self.line(); self.small(g, 4); self.watched(g, state); n = r.notes(); day = r.day_of(world.World(g).status)
        n["tried"] = [{"station": 7, "cargo": self.only(g, state).cargo, "line": 1, "kind": "better trains", "day": day - r.CHECK, "before": 68, "expected": 89, "was": [5, 2]}]; r.keep(n)
        w_ = world.World(g); found = r.sources(g, w_, state); r.judge(found, day); self.assertEqual(r.notes()["back"], {"1": [5, 2, 68]})
        (o,) = r.back(g, w_, state, found); self.assertEqual((o.kind, o.data["todo"]["1"]["wagons"], o.data["todo"]["1"]["most"]), ("shorter trains", 2, True))
        import renewal; old, renewal.do = renewal.do, lambda *a: 0
        try: r.do(g, o, state)
        finally: renewal.do = old
        self.assertEqual((state["lines"][0]["most"], r.notes()["back"]), (2, {}))

    def test_a_heap_shows_what_the_trains_really_do(self):
        g, state = Valley(trains=12, heap=1400, rating=41, made=300), self.line(); self.watched(g, state); s = self.only(g, state); self.assertLess(s.real, 1); self.assertAlmostEqual(s.capacity(), max(.3 * s.paper, 300 * 12 * s.rating / 100), delta=1)
        g = Valley(trains=12, heap=40, rating=69, made=300); self.watched(g, state); self.assertEqual(self.only(g, state).real, 1)

    def test_between_towns_it_is_the_time_between_two_trains(self):
        self.assertGreater(r.pickup_mean(10), r.pickup_mean(40)); self.assertEqual(r.pickup_mean(5), 130)
        s = Explain.source(self, trains=2, rating=30, made=60); s.line = LINE | {"src": "t3"}; now, two, five = (r.model(s, n, 40, 90)[0] for n in (2, 3, 6)); self.assertLess(now, two); self.assertLess(two, five)
        self.assertEqual(len(r.better([s, s], 5, 40, 90)[1]), 2); self.assertGreater(r.better([s, s], 5, 40, 90)[0], 1.9 * r.better([s], 5, 40, 90)[0])  # people travel both ways

    def test_how_long_nobody_loads_follows_from_the_room_there_is(self):
        s = Explain.source(self, trains=1, made=60, rating=50, speed=6); one, long, two = r.model(s, 1, 60, 60)[0], r.model(s, 1, 150, 60)[0], r.model(s, 2, 150, 60)[0]
        self.assertLess(one, long); self.assertLess(long, two); self.assertAlmostEqual(two, 176 / 2.55, delta=1)

    def test_what_a_station_in_a_town_reaches(self):
        w_ = world.World(Valley()); town = {"produces": [[0, 400, 90]]}; self.assertAlmostEqual(r.reach(w_, town, 0, [{"rating": 45}]), 200); self.assertAlmostEqual(r.reach(w_, town, 0, [{"rating": 45}, {"rating": 45}]), 100)
        self.assertEqual(r.reach(w_, {"produces": [[0, 100, 90]]}, 0, [{"rating": 45}]), 100); w_.companies.append({"ours": False, "vehicles": 3}); self.assertEqual(r.reach(w_, town, 0, [{"rating": 45}]), 0)

    def test_a_second_train_brings_the_second_lane_with_it(self):
        g, state = Valley(trains=1, heap=60, rating=35, made=100), self.line(double=False, track_cost=30_000); self.watched(g, state); (o,) = self.trains(g, state)
        self.assertEqual(o.price, 30_000 + o.data["offer"].trains * o.data["offer"].train_cost); self.assertIn("second lane", o.text)
        import strategy as s_; state["lines"][0]["no_double"] = s_.day_of(world.World(g).status) - 100; self.assertEqual(self.trains(g, state), [])
        state["lines"][0]["no_double"] = True; self.assertEqual(len(self.trains(g, state)), 1)  # an older note: something else may be possible by now
        old, s_.add_trains = s_.add_trains, lambda *a: 0
        try: r.do(g, o, state)
        finally: s_.add_trains = old
        self.assertFalse(r.notes().get("tried"))  # no lane, no train: there is nothing to judge

    def test_far_too_few_trains_need_no_half_year_of_waiting(self):
        s = Explain.source(self, trains=1, made=300, rating=30); today = 1000; n = {"today": today, "tried": [{"station": s.station, "kind": "trains", "day": today - int(s.trip) - 5}], "failed": {f"{s.station} trains": 900}}
        self.assertLess(s.capacity(), .4 * 300 * 12); self.assertTrue(r.open_to(n, s, "trains")); n["tried"][0]["day"] = today - 5; self.assertFalse(r.open_to(n, s, "trains"))
        s.made = 20; n["tried"][0]["day"] = today - 100; self.assertFalse(r.open_to(n, s, "trains"))

    def test_one_train_gets_longer_only_when_its_load_lies_ready(self):
        import renewal as m; ok = lambda **k: m.fills(1, 3, 5, 100, 2, 60, (60, 40), (60, 40), **k); self.assertFalse(ok()); self.assertFalse(ok(meets=110)); self.assertTrue(ok(meets=150))


class Waiting(Base):
    def ends(self, state, made, trains=4, load=50, trip=80):
        out = [Explain.source(self, trains=trains, rating=50, made=n, heap=15, loading=.2, speed=14, load=load, trip=trip) for n in made]
        for s, i in zip(out, (7, 8)): s.station, s.line = i, state["lines"][0]
        return out

    def client(self, g):
        told, real = {}, g.cmd
        def cmd(name, a, test=True):
            if name != "order_load": return real(name, a, test)
            if told.get(a["station"], False) == a["full"]: return {"ok": False, "error": "unknown"}  # shared by all trains
            if not test: told[a["station"]] = a["full"]; g.today[2] += 1
            return {"ok": True, "cost": 0, "posted": not test}
        g.cmd = cmd; return told

    def test_a_small_town_does_not_keep_trains_from_a_large_one(self):
        both = self.ends(self.line(src="t3"), (94, 17), 3, 40, 102); free, small = r.shuttle(both, 3, 40, 102, set()), r.shuttle(both, 3, 40, 102, {8})
        self.assertLess(small[0][0], free[0][0] - 10); self.assertGreater(small[1][0], free[1][0] + 15); self.assertLess(sum(u for _, u in small), sum(u for _, u in free))
        g, state = Valley(), self.line(src="t3", dst="t4"); self.client(g); why = {}; self.assertEqual(r.waiting(g, world.World(g), state, self.ends(state, (94, 17), 3, 40, 102), why), []); self.assertIn("would cost the other end more", why[7][0])

    def test_trains_wait_where_the_line_gains_and_stop_when_it_does_not(self):
        import strategy
        g, state = Valley(), self.line(src="t3", dst="t4"); told = self.client(g); w_ = world.World(g); q = state["lines"][0]; far = lambda both: [setattr(s, "distance", 140) for s in both] and both
        o, = r.waiting(g, w_, state, far(self.ends(state, (120, 80), 4, 80, 80)), {}); self.assertGreater(o.gain, 1000); self.assertEqual(r.wait(g, o, state, w_), 0); self.assertEqual((q["waits"], sorted(i for i, f in told.items() if f)), (o.data["waits"], o.data["waits"])); self.assertTrue(q["waits"])
        plan = {"stations": [{"depot": [1, 1]}] * 2, "mainline": {}}; old, strategy.cut_off = strategy.cut_off, lambda p: False
        try: q["waits"] = [8]; self.assertEqual([p["args"].get("full_load") for p in strategy.orders(q, plan)], [None, None, True]); self.assertEqual([p["args"].get("full_load") for p in strategy.orders(q | {"src": 0}, plan)], [True, None, None])
        finally: strategy.cut_off = old
        told[8] = True; o, = r.waiting(g, w_, state, far(self.ends(state, (250, 17), 3, 40, 102)), {}); self.assertNotIn(8, o.data["waits"]); r.wait(g, o, state, w_); self.assertFalse(told[8])

    def test_an_older_client_cannot(self):
        g, state = Valley(), self.line(src="t3", dst="t4"); both = self.ends(state, (120, 80), 4, 80, 80); [setattr(s, "distance", 140) for s in both]; real = g.cmd
        g.cmd = lambda name, a, test=True: {"ok": False, "error": "unknown command"} if name == "order_load" else real(name, a, test); self.assertEqual(r.waiting(g, world.World(g), state, both, {}), [])


class House(Base):
    def test_no_statue_that_takes_a_house_a_station_needs(self):
        class Game:
            ground, slope, takes = 3, 0, 9
            def tiles(self, x, y, w, h): return [[(self.ground if k == 7 else 3) << 4, 0, 0, 0, 0, 0, 0, self.slope, 0] for k in range(w * h)]
            def call(self, op, **a): return {"areas": [{"accepts": {"5": self.takes}} for _ in a["list"]]}
        w_ = type("W", (), {"status": {"map": [256, 256]}, "stations": [{"id": 9, "name": "Shops", "tile": [55, 50], "w": 2, "h": 5, "cargo": [[5, 0, 0, True]]}]}); town = {"tile": [50, 50]}; g = Game()
        self.assertEqual(r.costs_house(g, w_, town, {(9, 5)}), "Shops"); g.takes = 16; self.assertIsNone(r.costs_house(g, w_, town, {(9, 5)})); g.takes, g.ground = 9, 0; self.assertIsNone(r.costs_house(g, w_, town, {(9, 5)}))
        g.slope = 23; self.assertEqual(r.costs_house(g, w_, town, {(9, 5)}), "Shops"); w_.stations[0]["cargo"][0][3] = False; self.assertIsNone(r.costs_house(g, w_, town, {(9, 5)}))


class Watching(Base):
    def at(self, g, state, day, rating, heap=None):
        g.today = [1950 + day // 360, day % 360 // 30 + 1, day % 30 + 1]; g.goods[7][2] = rating; g.goods[7][1] = g.goods[7][1] if heap is None else heap; return r.look(g, state)

    def test_a_fast_fall_sounds_the_alarm_long_before_the_average_does(self):
        g, state = Valley(rating=90), self.line(); (config.DATA / "jams.json").write_text(json.dumps({"tick": 1000, "trains": {}, "jams": []}))
        for d in range(200): self.assertFalse(self.at(g, state, d, 90))
        rang = next(d for d in range(200, 260) if self.at(g, state, d, max(40, round(90 - (d - 200) * .31))))  # as fast as the game lets a rating fall
        self.assertLessEqual(rang - 200, 35); self.assertIn("rating alarm Mine - Plant", self.said[-1]); self.assertGreater(r.notes()["seen"]["7"]["rating"], r.GOAL); m = jams.load(); self.assertEqual((m["tick"], m["urgent"]), (1000 - 2 * jams.DAY, {"1": 1000}))
        n = len(self.said); [self.at(g, state, d, 60) for d in range(rang + 1, rang + 100)]; self.assertEqual(len(self.said), n)  # once is enough
        [self.at(g, state, d, 85) for d in range(rang + 100, rang + 200)]; self.assertTrue(any(self.at(g, state, d, 70) for d in range(rang + 200, rang + 203)))  # it had recovered: this is news

    def test_a_low_rating_with_cargo_and_nobody_loading(self):
        g, state = Valley(rating=45, heap=300), self.line(); self.assertFalse(any(self.at(g, state, d, 45) for d in range(10))); self.assertTrue(any(self.at(g, state, d, 45) for d in range(10, 13)))
        for f in config.DATA.glob("ratings.json"): f.unlink()
        self.assertFalse(any(self.at(g, state, d, 45, 20) for d in range(40))); g.loads = True; self.assertFalse(any(self.at(g, state, d, 45, 300) for d in range(40, 80)))
        old, jams.renewing = jams.renewing, lambda: {1}; g.loads = False
        try: self.assertFalse(any(self.at(g, state, d, 45, 300) for d in range(80, 110))); self.assertIn("being replaced", self.said[-1])
        finally: jams.renewing = old

    def test_a_remedy_is_judged_after_half_a_year(self):
        g, state = Valley(rating=68), self.line(); g.loads = True; self.watched(g, state); (o,) = r.options(g, state, 12); r.do(g, o, state); (t,) = r.notes()["tried"]; self.assertEqual((t["kind"], t["station"]), ("statue", 7))
        s = self.only(g, state); s.rating, s.seen = 78, 100; r.judge([s], t["day"] + 100); self.assertEqual(len(r.notes()["tried"]), 1); r.judge([s], t["day"] + 180, {1}); self.assertEqual(len(r.notes()["tried"]), 1)
        r.judge([s], t["day"] + 181); self.assertIn("after statue it is 78%, expected 79%", self.said[-1]); self.assertEqual((r.notes()["tried"], r.notes()["failed"]), ([], {}))

    def test_what_did_not_help_makes_room_for_something_else(self):
        g, state = Valley(trains=3, heap=1400, rating=41, made=300), self.line(); self.watched(g, state); s = self.only(g, state)
        r.keep(r.notes() | {"tried": [{"station": 7, "cargo": 1, "line": 1, "kind": "better trains", "day": 0, "before": 40, "expected": 70}]}); self.assertFalse(r.open_to(r.notes(), s, "trains"))
        r.judge([s], 200); self.assertIn("something else comes next", self.said[-1]); n = r.notes(); self.assertFalse(r.open_to(n, s, "better trains")); self.assertTrue(r.open_to(n, s, "trains"))
        r.judge([s], 200 + r.REST); self.assertTrue(r.open_to(r.notes(), s, "better trains"))

    def test_the_longest_single_part_sets_how_many_trains_help(self):
        import passing
        lane = [[x, 0, 0, 0, 0] for x in range(169)]; two = [[50, 57], [95, 105]]; self.assertAlmostEqual(passing.widest(lane, two), 64 / 169)
        self.assertEqual(passing.longer(1, 1), 1); self.assertEqual(passing.longer(2, .38), passing.SLOWER); self.assertTrue(1.6 < passing.longer(4, 64 / 169) < 1.75)  # measured: 219 to 227 days instead of 135
        self.assertAlmostEqual(4 / passing.longer(4, .4), 5 / passing.longer(5, .4))  # it is full: a fifth train carries nothing more

    def test_new_trains_are_judged_from_the_day_they_came(self):
        g, state = Valley(rating=41, heap=1400, trains=3), self.line(); self.watched(g, state); s = self.only(g, state); s.rating, s.seen = 45, 100; s.line = s.line | {"settle": {"more": 3}}
        r.keep(r.notes() | {"tried": [{"station": 7, "cargo": s.cargo, "line": 1, "kind": "trains", "day": 0, "before": 40, "expected": 80}]}); r.judge([s], 400); self.assertEqual((len(r.notes()["tried"]), r.notes()["failed"]), (1, {}))
        s.line = {k: v for k, v in s.line.items() if k != "settle"} | {"added": 410}; r.judge([s], 400 + r.CHECK); self.assertEqual(len(r.notes()["tried"]), 1)
        r.judge([s], 411 + r.CHECK); self.assertEqual((r.notes()["tried"], list(r.notes()["failed"])), ([], ["7 trains"]))

    def test_why_nothing_is_done_and_the_line_of_the_year(self):
        g, state = Valley(rating=68, made=6), self.line(); g.loads = True; self.watched(g, state); self.assertEqual(r.options(g, state, 12), [])
        self.assertIn("It stays below 75%: a statue costs 100,000 for", self.said[-2]); self.assertIn("ratings 1950: 1 sources, 68% on average; 0 at 80% or more, 0 from 75 to 80%, 1 below. Worst: Mine (Coal) 68%, no statue.", self.said[-1])
        n = len(self.said); r.options(g, state, 12); self.assertEqual(len(self.said), n)

    def test_between_goal_and_aim_only_what_pays_twice_as_fast(self):
        g, state = Valley(rating=76, made=300), self.line(); g.loads = True; self.watched(g, state); (o,) = r.options(g, state, 1000); years = o.payback
        self.assertEqual(r.options(g, state, 1.5 * years), []); self.assertEqual(len(r.options(g, state, 2.1 * years)), 1)


if __name__ == "__main__":
    unittest.main()
