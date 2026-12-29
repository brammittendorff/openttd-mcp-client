"""Tests for renewal.py: new trains for old, better trains, other rails. No real game is contacted."""
import json
import unittest

import test_strategy as base  # sets the settings for a throwaway data folder
from test_strategy import Island, engine, industry, wagon

import config
import economy
import renewal
import strategy
import world
from builder import Halt

MONO = 2
real_crew = renewal._crew


def quick(c, budget):  # the fake game answers at once
    b = real_crew(c, budget); b.appear_timeout, b.retries, b.retry_wait, b.poll = .5, 2, 0, 0; return b


renewal._crew = quick


class Yard(Island):
    """The island with trains that have an age and vehicles, depots that replace, and rails that can be converted. A train called to a depot is there at once."""

    def __init__(self, money=1_000_000, **kw):
        super().__init__(money=money, **kw)
        self.types, self.groups, self.rules, self.months, self.modern, self.gone, self.sold, self.date = {}, {500}, {}, 6, False, set(), [], 1; self.fast = {}

    def catalogue(self):
        rows = [engine(1, "Slow", 64, 300, 8000, 800), engine(2, "Quick", 112, 1000, 15000, 2000), wagon(5, "Hopper", 1), wagon(6, "Log car", 7)]
        if self.modern:
            rows += [engine(3, "Fast", 200, 2500, 20000, 2100), engine(11, "Mono", 350, 9000, 30000, 2500, railtypes=1 << MONO), wagon(15, "Mono hopper", 1) | {"railtypes": 1 << MONO, "capacity": 45},
                     engine(12, "Wire", 300, 6000, 24000, 2200, railtypes=2)]
        return [e | {"for_sale": e["id"] not in self.gone} for e in rows]

    def engines(self): return [e for e in self.catalogue() if e["for_sale"]]

    def status(self): return super().status() | {"tick": 1000, "date": self.date, "month": 1 + self.date % 12, "railtypes": 7 if self.modern else 1, "money": self.money, "renew": {"engine_renew": True, "engine_renew_months": self.months, "engine_renew_money": 0}}

    def new(self, **kw):
        super().new(**kw); v = self.veh[self.next]; free = not v["primary"]; q = getattr(self, "src", None)
        v.update(stops=list(q["stops"]) if q else [], units=[list(u) for u in q["units"]] if q else [[v["engine"], 1, 0 if not free else 30]], group=65534, age=0, max_age=7000, loading=False,
                 last_station=None, load=0, room=100, value=1000, profit=0, profit_last=0, in_depot=True, to_depot=False, running=800, speed=0, order=0)
        self.src = None

    def vehicles(self): return [dict(v, units=[list(u) for u in v["units"]], stops=list(v["stops"])) for v in super().vehicles()]

    def cmd(self, name, a, test=True):
        v = self.veh.get(a.get("vehicle")); no = lambda why: {"ok": False, "error": why}
        if name == "to_depot" and v["stopped"]: return no("stands still")
        if name == "autoreplace":
            if not v["stopped"] or not v["in_depot"]: return no("not in a depot")
            if not self.plan(v): return no("nothing to do")
        if name == "group" and "group" in a and a["group"] not in self.groups | {65534}: return no("no such group")
        if name == "replace_engine" and "new" not in a and (a["group"], a["old"]) not in self.rules: return no("no rule")
        if name == "share_orders" and a["from"] not in self.veh: return no("no such train")
        if name == "convert":
            hit = [t for t in self.area(a) if self.types.get(t, 0) != a["railtype"] and self.rail(t)]
            if a["railtype"] != 1 and any(u["tile"] == list(t) for t in hit for u in self.veh.values()): return no("train in the way")
            if not hit: return no("no rails")
            self.prices["convert"] = 500 * sum(max(1, bin(self.row(*t)[6] & 63).count("1")) if self.row(*t)[0] == 16 and self.row(*t)[6] < 128 else 1 for t in hit)
        self.prices |= {"group": 0, "replace_engine": 0, "renew": 0, "to_depot": 0, "share_orders": 0, "sell": -500, "attach": 0}
        costs = {e["id"]: e["cost"] for e in self.catalogue()}
        if name == "buy": self.prices["buy"] = costs[a["engine"]]
        if name == "clone": self.prices["clone"] = sum(costs[u[0]] for u in v["units"])
        if name == "autoreplace": self.prices[name] = sum(costs[self.plan(v)[u[0]]] for u in v["units"] if u[0] in self.plan(v))
        return super().cmd(name, a, test)

    def area(self, a): (x, y), (u, w) = a["tile"], a["end"]; return [(i, j) for i in range(min(x, u), max(x, u) + 1) for j in range(min(y, w), max(y, w) + 1)]
    def rail(self, t): return self.row(*t)[0] >> 4 in (1, 5, 9)

    def plan(self, v):
        out = {}
        for e, *_ in v["units"]:
            to = self.rules.get((v["group"], e))
            if to and (to != e or v["age"] - v["max_age"] >= self.months * 30): out[e] = to
        return out

    def apply(self, name, a, t):
        v = self.veh.get(a.get("vehicle"))
        if name == "station":
            super().apply(name, a, t)
            for x, y in self.area({"tile": t, "end": (t[0] + (a["length"] if a["axis"] == 0 else 2) - 1, t[1] + (2 if a["axis"] == 0 else a["length"]) - 1)}):
                self.row(x, y)[:] = [0x50, 1, 0, 16 | self.company, 0, 0, a["axis"], 0, 1]
        elif name == "order_station": super().apply(name, a, t); v["stops"].append(a["station"])
        elif name == "clone": self.src = self.veh[a["vehicle"]]; super().apply(name, a, t)
        elif name == "buy" and a["engine"] in (3, 11, 12): self.new(tile=list(t), engine=a["engine"], parts=1)
        elif name == "buy" and a["engine"] in (5, 6, 15): self.new(tile=list(t), engine=a["engine"], primary=False, stopped=False)
        elif name == "attach": self.veh[a["to"]]["units"] += v["units"]; self.veh[a["to"]]["parts"] += 1; del self.veh[a["vehicle"]]
        elif name == "to_depot": v.update(tile=list(self.home(v)), stopped=True, in_depot=True, loading=False)
        elif name == "start_stop": super().apply(name, a, t); v["in_depot"] = v["stopped"]; v.update(self.away(v) if not v["stopped"] else {})
        elif name == "group": self.groups.add(a.get("group", 501)); v["group"] = a.get("group", 501)
        elif name == "replace_engine": self.rules.pop((a["group"], a["old"]), None); self.rules |= {(a["group"], a["old"]): a["new"]} if "new" in a else {}
        elif name == "renew": self.months = a["value"]
        elif name == "sell": self.sold.append(v); del self.veh[v["id"]]
        elif name == "share_orders": v["stops"], v["orders"] = list(self.veh[a["from"]]["stops"]), self.veh[a["from"]]["orders"]
        elif name == "autoreplace":
            swap = self.plan(v); del self.veh[v["id"]]
            for u in v["units"]: u[0] = swap.get(u[0], u[0])
            new = v["units"][0][0] != v["engine"] or v["engine"] in swap; self.next += new
            if new: v.update(id=self.next, age=0, engine=v["units"][0][0])
            self.veh[v["id"]] = v
        elif name == "convert":
            for q in self.area(a):
                if self.rail(q): self.types[q] = a["railtype"]
        else: super().apply(name, a, t)

    def home(self, v): return strategy_line()["depot"]
    def away(self, v): return {"tile": [3, 3], "loading": True, "last_station": v["stops"][0] if v["stops"] else None, "load": 100}

    def call(self, op, **a):
        if op == "engines": return {"engines": self.catalogue() if a.get("all") else self.engines()}
        if op == "railtypes": self._tick(); return {"types": [[True, self.types.get(tuple(t), 0)] if self.rail(tuple(t)) else None for t in a["list"]]}
        return super().call(op, **a)


def strategy_line(): return json.loads((config.DATA / "line_1.json").read_text())["stations"][0]


class Renewal(unittest.TestCase):
    def setUp(self):
        base.FirstLine.setUp(self)
        self.g = g = Yard(industries=[industry(0, "Mine", (20, 20), [(1, 400, 0)]), industry(1, "Plant", (120, 100), takes=[1])])
        base.FirstLine.start(self, g); g.money = 3_000_000; g.posts.clear()
        for v in g.veh.values(): v.update(profit_last=30_000, age=2000)
        self.line = strategy.load()["lines"][0]; self.n = len(g.veh); self.assertGreater(self.n, 1); self.assertTrue(self.line["double"])

    def play(self, rounds=40, other=0.):
        for i in range(rounds):
            self.g.date += 1; renewal.step(self.g, strategy.load(), other)
            self.healthy()
        self.assertEqual(renewal.load()["jobs"], [])

    def healthy(self):
        running = [v for v in self.g.veh.values() if v["primary"] and v["stops"] == self.line["stations"]]
        self.assertGreaterEqual(len(running), self.n); return running

    def options(self, money=3_000_000, **kw): return renewal.options(self.g, world.World(self.g), money, **kw)
    def names(self): return [n for n, _ in self.g.posts]

    def test_nothing_to_do_costs_nothing(self):
        for v in self.g.veh.values(): v["profit_last"] = 10
        self.assertFalse([o for o in self.options() if o.must]); self.play(3, other=99); self.assertEqual(self.names(), [])

    def test_old_trains_are_replaced_one_by_one_with_the_same_orders(self):
        for v in self.g.veh.values(): v["age"] = 6800
        old = set(self.g.veh); o = self.options(other=99)[0]; self.assertTrue(o.must); self.play(other=99)
        self.assertFalse(old & set(self.g.veh)); self.assertEqual(len(self.healthy()), self.n); self.assertNotIn("sell", self.names())
        self.assertFalse(any(v["stopped"] or v["group"] != 65534 for v in self.g.veh.values())); self.assertEqual(self.g.rules, {})
        self.assertEqual(self.names().count("autoreplace"), self.n)

    def test_only_as_many_old_trains_as_there_is_money_for(self):
        for v in self.g.veh.values(): v["age"] = 6800
        price = next(e["cost"] for e in self.g.engines() if e["id"] == self.line["train"]["engine"])
        o = self.options(money=price * 1.5, other=99)[0]; self.assertEqual(o.price, price); renewal.do(self.g, o)
        for _ in range(9): renewal.step(self.g, strategy.load(), 99) if renewal.load()["jobs"] else None
        self.assertEqual(self.names().count("autoreplace"), 1)

    def test_an_engine_that_is_no_longer_sold_gets_an_heir(self):
        self.g.modern = True; self.g.gone = {self.line["train"]["engine"]}; self.g.types = {}
        for v in self.g.veh.values(): v["age"] = 6800
        self.assertIn("Fast", next(o for o in self.options(other=99) if o.must).reason)
        self.play(other=99); self.assertEqual({v["engine"] for v in self.g.veh.values()}, {3}); self.assertEqual(strategy.load()["lines"][0]["train"]["engine"], 3)

    def test_a_better_engine_only_when_it_beats_the_next_best_use(self):
        self.g.modern = True; good = [o for o in self.options() if o.kind == "trains"]; self.assertTrue(good and good[0].gain > good[0].price / 4)
        self.assertFalse(self.options(other=good[0].rate * 20)); self.assertFalse(self.options(money=1000))

    def test_the_line_remembers_its_new_train(self):
        self.g.modern = True; o = next(o for o in self.options() if o.kind == "trains"); renewal.do(self.g, o)
        for _ in range(30): renewal.step(self.g, strategy.load(), 99)
        t = strategy.load()["lines"][0]["train"]; self.assertEqual(t["engine"], o.todo["engine"])
        for v in self.healthy(): self.assertEqual((v["engine"], sum(u[0] == t["wagon"] for u in v["units"])), (t["engine"], t["wagons"]))

    def test_never_more_than_a_third_in_the_depot(self):
        self.g.modern = True; most = []; self.g.on_post = lambda: most.append(sum(v["stopped"] for v in self.g.veh.values()))
        self.play(); self.assertLessEqual(max(most), max(1, self.n // 3) + 1)

    def test_without_money_the_train_drives_on(self):
        for v in self.g.veh.values(): v["age"] = 6800
        renewal.do(self.g, self.options(other=99)[0]); self.g.money = 100
        for _ in range(9): renewal.step(self.g, strategy.load(), 99)
        self.assertNotIn("autoreplace", self.names()); self.assertFalse(any(v["stopped"] for v in self.g.veh.values()))

    def test_stop_file_and_wrong_company(self):
        for v in self.g.veh.values(): v["age"] = 6800
        config.STOP.touch(); self.assertFalse(renewal.step(self.g, strategy.load())); self.assertEqual(self.g.posts, []); config.STOP.unlink()
        self.g.company = 5; self.assertEqual(renewal.do(self.g, self.options(other=99)[0])["status"], "refused"); self.assertEqual((self.g.posts, renewal.load()["jobs"]), ([], []))

    def broken(self, at, rounds=60):
        """The bot dies after its at-th command and starts again."""
        class Dead(Exception): pass
        def die():
            if len(self.g.posts) == at: self.g.on_post = None; raise Dead
        self.g.on_post = die
        for _ in range(rounds):
            self.g.date += 1
            try: renewal.step(self.g, strategy.load())
            except Dead: self.g.queue.clear()
            self.healthy()
        self.assertEqual(renewal.load()["jobs"], []); self.assertFalse(any(v["stopped"] for v in self.healthy()))

    def test_goes_on_after_an_interruption_anywhere(self):
        for at in range(1, 26, 2):
            with self.subTest(at=at):
                self.setUp(); self.g.modern = True; self.g.gone = {11, 12, 15}; self.broken(at)
                self.assertEqual({v["engine"] for v in self.g.veh.values()}, {3}); self.assertEqual(len(self.g.veh), self.n)

    # -- other rails
    def rails(self, kind):
        self.g.modern = True; self.g.gone = {3, 11, 15} if kind == 1 else {3, 12}
        return next((o for o in self.options() if o.kind == "rail"), None)

    def test_electric_rail_first_then_the_engines(self):
        o = self.rails(1); self.assertIsNotNone(o); self.play()
        self.assertEqual({v["engine"] for v in self.healthy()}, {12}); self.assertEqual(set(self.g.types.values()), {1}); self.assertEqual(len(self.g.veh), self.n)
        first = self.names().index("autoreplace"); self.assertGreater(first, max(i for i, n in enumerate(self.names()) if n == "convert"))

    def test_monorail_gives_every_train_a_successor_before_it_is_sold(self):
        o = self.rails(MONO); self.assertIsNotNone(o); self.play()
        self.assertEqual({v["engine"] for v in self.healthy()}, {11}); self.assertEqual((len(self.g.veh), len(self.g.sold)), (self.n, self.n))
        rails = [t for t, r in self.g.grid.items() if r[0] >> 4 in (1, 5, 9)]; self.assertEqual({self.g.types.get(t, 0) for t in rails}, {MONO})
        self.assertEqual(json.loads((config.DATA / "line_1.json").read_text())["railtype"], MONO)

    def test_the_price_of_the_rails_is_known_beforehand(self):
        o = self.rails(MONO); before = self.g.money; self.play()
        self.assertLessEqual(before - self.g.money, o.price); self.assertGreater(before - self.g.money, .8 * o.price - 500 * self.n)

    def test_too_little_money_for_all_of_it_changes_nothing(self):
        o = self.rails(MONO); self.assertFalse([q for q in self.options(money=o.price - 1) if q.kind == "rail"])
        renewal.do(self.g, o); self.g.money = int(o.price * .7)
        for _ in range(20): renewal.step(self.g, strategy.load(), 99)
        self.assertNotIn("convert", self.names()); self.assertFalse(any(v["stopped"] for v in self.g.veh.values())); self.assertEqual(renewal.load()["jobs"], [])

    def test_monorail_goes_on_after_an_interruption_anywhere(self):
        for at in range(1, 60, 4):
            with self.subTest(at=at):
                self.setUp(); self.rails(MONO); self.broken(at)
                self.assertEqual({v["engine"] for v in self.healthy()}, {11}); self.assertEqual(len(self.g.veh), self.n)

    def test_rails_that_others_use_stay(self):
        self.g.modern = True; self.g.gone = {3, 12}; v = dict(next(iter(self.g.veh.values()))); self.g.veh[900] = v | {"id": 900, "stops": [self.line["stations"][0], 99]}
        self.assertFalse([o for o in self.options() if o.kind == "rail"])

    def test_strips_only_hold_listed_tiles(self):
        import random
        for seed in range(20):
            r = random.Random(seed); tiles = {(r.randrange(9), r.randrange(9)) for _ in range(35)}; got = []
            for (x, y), (u, v) in renewal.strips(tiles): got += [(i, j) for i in range(x, u + 1) for j in range(y, v + 1)]
            self.assertEqual(sorted(got), sorted(tiles))


if __name__ == "__main__":
    unittest.main()
