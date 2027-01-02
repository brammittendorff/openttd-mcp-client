"""Tests for renewal.py: new trains for old, better trains, other rails. No real game is contacted."""
import json
import unittest
from unittest import mock

import test_strategy as base  # sets the settings for a throwaway data folder
from test_strategy import Island, engine, industry, wagon

import builder
import config
import economy
import options
import renewal
import routes
import strategy
import world
from builder import Halt

MONO = 2
real_crew = renewal._crew


def quick(c, budget, reserve):  # the fake game answers at once
    b = real_crew(c, budget, reserve); b.appear_timeout, b.retries, b.retry_wait, b.poll = .5, 2, 0, 0; return b


renewal._crew = quick


class Land:
    """A map on which every depot leads to every station, or to the given ones only."""
    ends = property(lambda s: s.only if s.only is not None else set(range(99)))
    def __init__(self, only=None): self.only = only
    def from_depot(self, tile): return self.ends
    def nearest_depot(self, tiles): return tuple(tiles[0])


class Yard(Island):
    """The island with trains that have an age and vehicles, a game that renews trains at their service visit, and rails that can be converted. A train called to a depot is there at once."""

    def __init__(self, money=1_000_000, **kw):
        super().__init__(money=money, **kw)
        self.types, self.groups, self.rules, self.months, self.modern, self.gone, self.sold, self.date = {}, {500}, {}, 6, False, set(), [], 1; self.fast = {}; self.auto, self.limit, self.swaps = 0, 0, 0; self.halt = False

    goods = [0, 85]  # waiting, and the rating
    def stations(self): return [s | {"cargo": [[1, *self.goods, 0]]} for s in super().stations()]

    def catalogue(self):
        rows = [engine(1, "Slow", 64, 300, 8000, 800), engine(2, "Quick", 112, 1000, 15000, 2000), wagon(5, "Hopper", 1), wagon(6, "Log car", 7)]
        if self.modern:
            rows += [engine(3, "Fast", 200, 2500, 20000, 2100), engine(11, "Mono", 350, 9000, 30000, 2500, railtypes=1 << MONO), wagon(15, "Mono hopper", 1) | {"railtypes": 1 << MONO, "capacity": 45},
                     engine(12, "Wire", 300, 6000, 24000, 2200, railtypes=2)]
        return [e | {"for_sale": e["id"] not in self.gone} for e in rows]

    def engines(self): return [e for e in self.catalogue() if e["for_sale"]]

    def status(self): return super().status() | {"tick": 1000 + 300 * self.date, "date": self.date, "month": 1 + self.date % 12, "railtypes": 7 if self.modern else 1, "money": self.money, "renew": {"engine_renew": self.auto, "engine_renew_months": self.months, "engine_renew_money": self.limit}}

    def new(self, **kw):
        super().new(**kw); v = self.veh[self.next]; free = not v["primary"]; q = getattr(self, "src", None)
        v.update(stops=list(q["stops"]) if q else [], units=[list(u) for u in q["units"]] if q else [[v["engine"], 1, 0 if not free else 30]], group=65534, age=0, max_age=7000, loading=False,
                 last_station=None, load=0, room=100, value=1000, profit=0, profit_last=0, in_depot=True, to_depot=False, running=800, speed=0, order=0)
        self.src = None

    def vehicles(self): return [dict(v, units=[list(u) for u in v["units"]], stops=list(v["stops"])) for v in super().vehicles()]

    def cmd(self, name, a, test=True):
        self._tick(); v = self.veh.get(a.get("vehicle")); no = lambda why: {"ok": False, "error": why}
        if name == "to_depot" and v["stopped"]: return no("stands still")
        if name == "group" and "group" in a and a["group"] not in self.groups | {65534}: return no("no such group")
        if name == "replace_engine" and "new" not in a and (a["group"], a["old"]) not in self.rules: return no("no rule")
        if name == "share_orders" and a["from"] not in self.veh: return no("no such train")
        if name == "convert":
            hit = [t for t in self.area(a) if self.types.get(t, 0) != a["railtype"] and self.rail(t)]
            if a["railtype"] != 1 and any(u["tile"] == list(t) for t in hit for u in self.veh.values()): return no("train in the way")
            if not hit: return no("no rails")
            self.prices["convert"] = 500 * sum(max(1, bin(self.row(*t)[6] & 63).count("1")) if self.row(*t)[0] == 16 and self.row(*t)[6] < 128 else 1 for t in hit)
        self.prices |= {"group": 0, "order_depot": 0, "skip_order": 0, "skip_to": 0, "replace_engine": 0, "renew": 0, "to_depot": 0, "share_orders": 0, "sell": -500, "attach": 0, "shorten": -500}
        costs = {e["id"]: e["cost"] for e in self.catalogue()}
        if name == "buy": self.prices["buy"] = costs[a["engine"]]
        if name == "clone": self.prices["clone"] = sum(costs[u[0]] for u in v["units"])
        return super().cmd(name, a, test)

    def area(self, a): (x, y), (u, w) = a["tile"], a["end"]; return [(i, j) for i in range(min(x, u), max(x, u) + 1) for j in range(min(y, w), max(y, w) + 1)]
    def rail(self, t): return self.row(*t)[0] >> 4 in (1, 5, 9)

    def plan(self, v):
        out, sold = {}, {e["id"] for e in self.engines()}; old = v["age"] - v["max_age"] >= self.months * 30
        for e, *_ in v["units"]:
            to, late = self.rules.get((v["group"], e), (None, False))
            if to in sold and (old or not late): out[e] = to
            elif self.auto and old and e == v["engine"] and e in sold: out[e] = e
        return out

    def service(self):
        """A day passes: every train that drives comes by its depot, and the game does what it does there."""
        self.date += 1; self._tick()
        for v in [v for v in self.veh.values() if v["primary"] and not v["stopped"]]:
            if self.halt: v.update(tile=list(self.home(v)), stopped=True, in_depot=True, loading=False)
            self.replace(v)

    def replace(self, v):
        costs = {e["id"]: e["cost"] for e in self.catalogue()}; swap = self.plan(v); price = sum(costs[swap[u[0]]] for u in v["units"] if u[0] in swap)
        if not swap or self.money - self.limit < price: return
        self.money -= price; new = v["engine"] in swap; self.swaps += 1
        for u in v["units"]: u[0] = swap.get(u[0], u[0])
        if new: del self.veh[v["id"]]; self.next += 1; v.update(id=self.next, age=0, engine=v["units"][0][0]); self.veh[v["id"]] = v

    def apply(self, name, a, t):
        v = self.veh.get(a.get("vehicle"))
        if name == "station":
            super().apply(name, a, t)
            for x, y in self.area({"tile": t, "end": (t[0] + (a["length"] if a["axis"] == 0 else 2) - 1, t[1] + (2 if a["axis"] == 0 else a["length"]) - 1)}):
                self.row(x, y)[:] = [0x50, 1, a.get("join", 0), self.company, 0, 0, a["axis"], 0, 1]
        elif name == "order_station": super().apply(name, a, t); v["stops"].append(a["station"])
        elif name == "clone": self.src = self.veh[a["vehicle"]]; super().apply(name, a, t)
        elif name == "buy" and a["engine"] in (3, 11, 12): self.new(tile=list(t), engine=a["engine"], parts=1)
        elif name == "buy" and a["engine"] in (5, 6, 15): self.new(tile=list(t), engine=a["engine"], primary=False, stopped=False)
        elif name == "shorten": units = v["units"]; cars = [u for u in units if u[0] in (5, 6, 15)]; v["units"] = [u for u in units if u not in cars] + cars[:a["keep"]]
        elif name == "attach": self.veh[a["to"]]["units"] += v["units"]; self.veh[a["to"]]["parts"] += 1; del self.veh[a["vehicle"]]
        elif name == "to_depot": v.update(tile=list(self.home(v)), stopped=True, in_depot=True, loading=False); self.replace(v)
        elif name == "start_stop": super().apply(name, a, t); v["in_depot"] = v["stopped"]; v.update(self.away(v) if not v["stopped"] else {})
        elif name == "group": self.groups.add(a.get("group", 501)); v["group"] = a.get("group", 501)
        elif name == "replace_engine": self.rules.pop((a["group"], a["old"]), None); self.rules |= {(a["group"], a["old"]): (a["new"], a.get("when_old", False))} if "new" in a else {}
        elif name == "renew": setattr(self, {"engine_renew": "auto", "engine_renew_months": "months", "engine_renew_money": "limit"}[a["what"]], a["value"])
        elif name in ("skip_order", "skip_to"): v["order"] = a["position"]
        elif name == "order_depot": self.halt = a["stop"]
        elif name == "sell": self.sold.append(v); del self.veh[v["id"]]
        elif name == "share_orders": v["stops"], v["orders"] = list(self.veh[a["from"]]["stops"]), self.veh[a["from"]]["orders"]
        elif name == "convert":
            for q in self.area(a):
                if self.rail(q): self.types[q] = a["railtype"]
        else: super().apply(name, a, t)

    def home(self, v): return strategy_line()["depot"]
    def away(self, v):  # just leaving the first station
        s = strategy_line(); (dx, dy), (x, y) = renewal.DIRS[s["exit"]], s["depot"]; return {"tile": [x - 2 * dx, y - 2 * dy], "loading": False, "last_station": v["stops"][0] if v["stops"] else None, "load": 100}

    def call(self, op, **a):
        if op == "traffic": return {"traffic": [{"id": i, "tiles": [self.veh[i]["tile"]]} for i in a["list"]]}
        if op == "engines": return {"engines": self.catalogue() if a.get("all") else self.engines()}
        if op == "railtypes": self._tick(); return {"types": [[True, self.types.get(tuple(t), 0)] if self.rail(tuple(t)) else None for t in a["list"]]}
        return super().call(op, **a)


def strategy_line(): return json.loads((config.DATA / "line_1.json").read_text())["stations"][0]


class Renewal(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, strategy, 'ROOMY', strategy.ROOMY); strategy.ROOMY = 0  # these tests count wagons on one certain line, wherever a station could grow best
        self.addCleanup(setattr, strategy, 'roomy', strategy.roomy); strategy.roomy = lambda w_, d: d.offer  # and start with the same short trains
        base.FirstLine.setUp(self); self.land = Land(); self.addCleanup(setattr, routes, 'look', routes.look); routes.look = lambda c: self.land
        self.g = g = Yard(industries=[industry(0, "Mine", (20, 20), [(1, 400, 0)]), industry(1, "Plant", (120, 100), takes=[1])])
        base.FirstLine.start(self, g); g.money = 3_000_000; g.posts.clear()
        for v in g.veh.values(): v.update(profit_last=30_000, age=2000)
        old = renewal.FEWER; renewal.FEWER = 1; self.addCleanup(setattr, renewal, 'FEWER', old)
        self.line = strategy.load()["lines"][0]; self.n = len(g.veh); self.assertGreater(self.n, 1); self.assertTrue(self.line["double"])

    def play(self, option=None, rounds=40):
        if option: renewal.do(self.g, option, strategy.load())
        for i in range(rounds):
            self.g.service(); renewal.step(self.g, strategy.load()); self.healthy()
        self.assertEqual(renewal.load()["jobs"], [])

    def healthy(self):
        running = [v for v in self.g.veh.values() if v["primary"] and v["stops"] == self.line["stations"]]
        self.assertGreaterEqual(len(running), self.n); return running

    def options(self, kind="better trains"):
        gone = self.g.gone; self.g.gone = gone | ({12} if kind == "better trains" else set())  # with that one for sale the wire is the better choice
        try: return [o for o in renewal.options(self.g, strategy.load()) if o.kind == kind]
        finally: self.g.gone = gone
    def old(self):
        for v in self.g.veh.values(): v["age"] = 6900
    def names(self): return [n for n, _ in self.g.posts]

    def test_the_game_is_set_up_to_renew_the_same_type(self):
        self.play(rounds=3); self.assertEqual((self.g.auto, self.g.months), (1, -renewal.EARLY)); self.assertEqual(self.g.limit, int(world.World(self.g).reserve)); self.assertEqual(self.names(), ["renew"] * 3)
        self.old(); before = set(self.g.veh); self.play(); self.assertFalse(before & set(self.g.veh)); self.assertEqual(len(self.healthy()), self.n)
        self.assertEqual(self.names(), ["renew"] * 3); self.assertFalse(any(v["stopped"] for v in self.g.veh.values()))

    def test_an_engine_that_is_no_longer_sold_gets_an_heir(self):
        self.g.modern = True; self.g.gone = {self.line["train"]["engine"]}; self.play(rounds=12); self.assertEqual(self.g.swaps, 0)  # not before its time
        self.assertEqual(strategy.load()["lines"][0]["train"]["engine"], 3); self.old(); self.play()
        self.assertEqual({v["engine"] for v in self.healthy()}, {3}); self.play(rounds=12); self.assertEqual(self.g.rules, {})

    def test_worn_out_trains_go_first_whatever_the_new_ones_earn_when_money_lies_idle(self):
        self.g.modern = True; self.g.gone = {self.line["train"]["engine"]}
        for v in self.g.veh.values(): v.update(profit_last=-500, age=4000, reliability=0)
        self.assertFalse([o for o in self.options() if o.must]); self.g.money = 30_000_000; o = self.options()[0]; self.assertEqual((o.must, o.payback), (True, 0)); self.play(o)
        self.assertNotIn(self.line["train"]["engine"], {v["engine"] for v in self.healthy()}); self.assertFalse([o for o in self.options() if o.must])

    def test_good_trains_stay_when_a_worn_out_one_beside_them_is_replaced(self):
        self.g.modern = True; self.g.money = 30_000_000; vs = list(self.g.veh.values()); bad = vs[0]["engine"]; self.g.gone = {bad}
        for v in vs: v.update(profit_last=-500)
        for v in vs[1:]: v["engine"] = 3; v["units"][0][0] = 3
        vs[0].update(age=7100); o = self.options()[0]; self.assertTrue(o.must)
        if o.data["todo"]["1"]["keep"]: self.play(o); self.assertEqual({v["engine"] for v in vs[1:]}, {3}); self.assertNotIn(bad, {v["engine"] for v in self.healthy()})

    def test_the_wire_takes_the_place_of_better_trains_for_the_same_line(self):
        self.g.modern = True; self.g.money = 30_000_000; kinds = [(o.kind, o.data.get("railtype")) for o in renewal.options(self.g, strategy.load())]
        self.assertIn(("better rails", renewal.ELECTRIC), kinds); self.assertNotIn(("better trains", None), kinds)

    def test_cargo_that_piles_up_asks_for_room(self):
        w = world.World(self.g); q = strategy.load()["lines"][0]; specs = {e["id"]: e for e in w.engines}; s = next(s for s in w.stations if s["id"] == q["stations"][0])
        s["cargo"] = [[1, 0, 70, 0]]; a = renewal.Line(w, q, specs, 0); s["cargo"] = [[1, 2000, 40, 0]]; b = renewal.Line(w, q, specs, 0); e, g, n = a.usual
        self.assertEqual(a.pace(.5), 1); self.assertLess(b.pace(.5), 1); self.assertAlmostEqual(a.net(e, g, n, .5), b.net(e, g, n, .5), delta=abs(a.net(e, g, n, .5)) * .05 + 50)
        self.assertGreater(b.net(e, g, 2 * n, .5) - b.net(e, g, n, .5), a.net(e, g, 2 * n, .5) - a.net(e, g, n, .5))

    def test_a_line_between_towns_is_judged_by_its_people_and_keeps_the_trains_it_needs(self):
        g = self.g; state = strategy.load(); q = state["lines"][0]; mine = renewal.look(g, world.World(g), state)[0]; q["src"] = "t1"
        f = config.DATA / "line_1.json"; plan = json.loads(f.read_text(encoding="utf-8")); f.write_text(json.dumps(plan | {"supply": 5000}), encoding="utf-8")
        a = renewal.look(g, world.World(g), state)[0]; self.assertEqual(a.made, 5000); self.assertEqual(a.cargo["payment"], 2 * mine.cargo["payment"])  # both ends load
        k = len(a.trains); self.assertGreater(a.net(*a.usual, 1), a.net(*a.usual, 1, k - 1)); self.assertFalse(a.enough(*a.usual, k - 1)); self.assertTrue(a.enough(*a.usual, k))  # with nobody to carry, the fewest trains always won
        self.assertLess(economy.cover(renewal.takes(a.world, a.cargo, *a.usual, k, a.distance), a.made), 1); self.assertEqual(economy.cover(900, 100), 1)

    def test_longer_trains_do_the_work_with_fewer(self):
        renewal.FEWER = .5; self.g.modern = True; o = self.options()[0]; k = o.data["todo"]["1"]["trains"]; self.assertLess(k, self.n); had, self.n = self.n, k
        for v in self.g.veh.values(): v["load"] = 0
        self.play(o); self.assertEqual((len(self.healthy()), len(self.g.sold)), (k, had - k))

    def test_longer_platforms_and_the_wire_can_be_switched_off(self):
        self.g.modern = True; self.g.gone = {3, 11, 15}; self.assertTrue(self.options("better rails")); old = config.ELECTRIC, config.LONGER; self.addCleanup(lambda: (setattr(config, "ELECTRIC", old[0]), setattr(config, "LONGER", old[1])))
        config.ELECTRIC = config.LONGER = False; self.assertFalse([o for o in self.options("better rails") if o.data["railtype"] == 1])
        asked, ask = [], options.ask; options.ask = lambda name, *a, **k: asked.append(name) or k.get("default"); self.addCleanup(setattr, options, "ask", ask)
        options.offered(self.g, world.World(self.g), strategy.load(), {}); self.assertNotIn("longer", asked); self.assertIn("ratings", asked)

    def test_track_under_a_level_crossing_gets_the_wire_as_well(self):
        """A town laid a road over the track of a running line. That tile kept its old rails, and none of the new electric trains could pass it."""
        g = self.g; g.modern = True; grid = lambda: renewal.planner.grid_from_bridge(g._exchange, tuple(g.status()["map"])); start = strategy_line()["tile"]
        free = renewal.network(g, grid(), start); self.assertFalse(free.crossing)
        t, axis = next((t, int(g.row(*t)[6]) >> 1 & 1) for t, q in sorted(free.tiles.items()) if q[0] == "track" and int(g.row(*t)[6]) in (1, 2)); row, rail = g.row, g.rail
        g.row = lambda x, y: [32, *row(x, y)[1:6], 64 | 1 - axis, *row(x, y)[7:]] if (x, y) == t else row(x, y); g.rail = lambda q: tuple(q) == t or rail(q)
        net = renewal.network(g, grid(), start); self.assertTrue(net.crossing); self.assertEqual(net.tiles[t][0], "crossing"); self.assertEqual(set(net.tiles), set(free.tiles))
        b = renewal._crew(g, 10 ** 7, 0); b.job, b.memory = {"spent": 0}, {"jobs": [], "sent": {}}; renewal._convert(g, b, net, net.tiles, 1); self.assertEqual(g.types.get(t), 1)

    def half(self):
        """The first station of the line has the wire, the main line it was moved to has not."""
        g = self.g; g.modern = True; renewal.WHOLE.clear(); net = renewal.network(g, renewal.planner.grid_from_bridge(g._exchange, tuple(g.status()["map"])), strategy_line()["tile"])
        g.types.update({t: 1 for t, q in net.tiles.items() if q[0] == "station"}); self.assertEqual(g.types.get(tuple(strategy_line()["tile"])), 1); return net

    def test_a_line_with_the_wire_on_a_part_of_its_track_is_not_electric(self):
        """A factory line with the wire was moved to a main line without it: seven electric trains were bought and none came through."""
        net = self.half(); g = self.g; self.assertEqual([a.railtype for a in renewal.look(g, world.World(g), strategy.load())], [0])
        g.types.update({t: 1 for t in net.tiles}); renewal.WHOLE.clear(); self.assertEqual([a.railtype for a in renewal.look(g, world.World(g), strategy.load())], [1])

    def test_electric_trains_get_the_wire_on_the_rest_of_their_track(self):
        net = self.half(); g = self.g; renewal.step(g, strategy.load()); self.assertNotIn("convert", self.names())   # diesel trains need no wire
        for v in g.veh.values():
            if v["primary"]: v["engine"] = 12; v["units"][0][0] = 12
        g.date += 31; renewal.step(g, strategy.load()); self.assertIn("convert", self.names()); self.assertEqual({g.types.get(t) for t in net.tiles}, {1})
        done = self.names().count("convert"); g.date += 31; renewal.step(g, strategy.load()); self.assertEqual(self.names().count("convert"), done)

    def test_no_command_is_sent_while_others_wait(self):
        g = self.g; g.modern = True; net = renewal.network(g, renewal.planner.grid_from_bridge(g._exchange, tuple(g.status()["map"])), strategy_line()["tile"]); b = renewal._crew(g, 10 ** 7, 0); b.job, b.memory = {"spent": 0}, {"jobs": [], "sent": {}}
        call, open_, most = g.call, [], []
        def slow(op, **a):
            if op == "post_many": open_.extend(a["cmds"]); most.append(len(open_)); return {"results": []}
            if op == "railtypes" and open_: x = open_.pop(0); g.apply(x["name"], x["args"], tuple(x["args"]["tile"]))
            return call(op, **a)
        g.call = slow; renewal._convert(g, b, net, net.tiles, 1); self.assertGreater(len(most), 1); self.assertLessEqual(max(most), 12); self.assertEqual({g.types.get(t) for t in net.tiles}, {1})
        g.call = lambda op, **a: {"results": []} if op == "post_many" else call(op, **a); old = renewal.SLOW; renewal.SLOW = .1; self.addCleanup(setattr, renewal, "SLOW", old)
        with self.assertRaises(Halt) as h: renewal._convert(g, b, net, net.tiles, 2)
        self.assertEqual(h.exception.status, "slow")

    def test_no_longer_train_where_it_is_alone_fills_slowly_or_crawls(self):
        ok = lambda trains=3, n=5, load=120, a_day=7, heap=0, after=(60, 40): renewal.fills(trains, 3, n, load, a_day, heap, (60, 40), after)
        self.assertTrue(ok()); self.assertTrue(ok(load=400, heap=800)); self.assertTrue(ok(load=400, a_day=None))
        for bad in ({"trains": 1}, {"n": 6}, {"load": 400}, {"after": (60, 20)}, {"after": (50, 40)}): self.assertFalse(ok(**bad), bad)
        g = self.g; state = strategy.load(); q = state["lines"][0]; a = renewal.look(g, world.World(g), state)[0]; e, w_, n = a.usual; a.heap = 0
        self.assertEqual((q["stations"][0] in q.get("waits", []) or not isinstance(q["src"], str)), True)
        a.made, a.rating = 4000, 80; self.assertTrue(a.grows(e, w_, n + 1, 2)); self.assertFalse(a.grows(e, w_, n + 1, 1))
        a.made = 5; self.assertFalse(a.grows(e, w_, n + 1, 2)); self.assertTrue(a.grows(e, w_, n, 1))
        for best in (a.fresh(0, 1), a.top(0, 1)): self.assertTrue(best is None or n in best)  # both keep the length

    def test_trains_too_many_are_sold_only_after_enough_are_longer(self):
        renewal.FEWER = .5; self.g.modern = True; o = self.options()[0]; k = o.data["todo"]["1"]["trains"]; wish = renewal._wish(o.data["todo"]["1"]); self.assertLess(k, self.n); had, self.n = self.n, k; real = self.g.apply
        for v in self.g.veh.values(): v["load"] = 0
        def watch(name, a, t):
            if name == "sell": self.assertGreaterEqual(sum(len(v["units"]) - 1 >= wish[2] and v["engine"] == wish[0] for v in self.healthy()), k)
            real(name, a, t)
        self.g.apply = watch; self.play(o); self.assertEqual(len(self.g.sold), had - k)

    def test_trains_bought_meanwhile_are_not_sold_as_too_many(self):
        renewal.FEWER = .5; self.g.modern = True; o = self.options()[0]; k = o.data["todo"]["1"]["trains"]; had = self.n; self.assertLess(k, had); old = renewal._surplus; self.addCleanup(setattr, renewal, "_surplus", old)
        for v in self.g.veh.values(): v["load"] = 0
        def bought(c, b, q, mine, ready, job, memory, tick): job["count"]["1"] = had - 1; return old(c, b, q, mine, ready, job, memory, tick)  # one of them came after the work began
        renewal._surplus = bought; self.n = k + 1; self.play(o); self.assertEqual((len(self.healthy()), len(self.g.sold)), (k + 1, had - k - 1))

    def test_no_train_is_too_many_while_the_line_needs_them(self):
        renewal.FEWER = .5; g = self.g; g.modern = True; state = strategy.load(); q = state["lines"][0]; today = strategy.day_of(g.status())
        look = lambda: renewal.look(g, world.World(g), state)[0]; few = lambda: any(renewal.Line.enough(a, *best[2:5], k) for a in [look()] for k in renewal.counts(self.n - 1))
        best = look().fresh(0, 1); self.assertTrue(few())
        for goods, added in (([0, 74], 0), ([500, 90], 0), ([0, 90], today - 300)):
            g.goods, q["added"] = goods, added; self.assertFalse(few(), (goods, added)); self.assertEqual((look().fresh(0, 1) or [0] * 6)[5] in (0, self.n), True)
        g.goods, q["added"] = [0, 90], today - 400; self.assertTrue(few())
        g.works[0]["produces"][0][1] = 0; self.assertIsNone(look().fresh(0, 1)); self.assertFalse(few())  # nothing made, nothing sold

    def test_no_extra_trains_while_a_job_wants_fewer(self):
        g = self.g; g.goods = [3000, 40]; g.money = 3_000_000; state = strategy.load(); q = state["lines"][0]; q["added"] = 0; q["adds"] = []; w_ = world.World(g); w_.trains = w_.trains[:2]
        cover = strategy.economy.cover; self.addCleanup(setattr, strategy.economy, "cover", cover); room = lambda much: setattr(strategy.economy, "cover", lambda *a: much); room(.7)
        buys = lambda: [o for o in strategy.train_options(w_, state) if o.data["line"] == q["id"]]; self.assertTrue(buys())
        w_.wishes = {q["id"]: {"engine": q["train"]["engine"], "wagon": q["train"]["wagon"], "wagons": 1, "trains": 1}}; w_.midway = {q["id"]}; self.assertTrue(buys())  # so much waits that none is sold either
        rows = next(s for s in w_.stations if s["id"] == q["stations"][0])["cargo"]; rows[0][1] = 0; rows[0][2] = 10; self.assertFalse(buys())
        cap = max(v['room'] for v in w_.trains); rows[0][1:3] = [cap, 42]; self.assertTrue(buys()); rows[0][2] = 80; self.assertFalse(buys()); rows[0][1:3] = [0, 10]  # a low rating and a full load: one more at once
        room(.5); self.assertTrue(buys())  # far too little room cannot wait
        room(.7); w_.wishes = {}; self.assertFalse(buys()); w_.midway = set(); self.assertTrue(buys())

    def test_a_sale_is_called_off_when_the_rating_falls_meanwhile(self):
        renewal.FEWER = .5; self.g.modern = True; o = self.options()[0]; self.assertLess(o.data["todo"]["1"]["trains"], self.n); wish = renewal._wish(o.data["todo"]["1"])
        for v in self.g.veh.values(): v["load"] = 0
        self.g.goods = [0, 60]; self.play(o); self.assertEqual((self.g.sold, len(self.healthy())), ([], self.n)); self.assertEqual({len(v["units"]) - 1 for v in self.healthy()}, {wish[2]})

    def test_trains_too_many_that_cannot_be_sold_stay(self):
        renewal.FEWER = .5; self.g.modern = True; o = self.options()[0]; wish = renewal._wish(o.data["todo"]["1"]); old = renewal._surplus; self.addCleanup(setattr, renewal, "_surplus", old)
        def late(c, b, q, mine, ready, job, memory, tick): job["todo"]["1"].setdefault("ready", tick - 400 * 74); return old(c, b, q, mine, ready, job, memory, tick)
        renewal._surplus = late; self.play(o); self.assertEqual({len(v["units"]) - 1 for v in self.healthy()}, {wish[2]}); self.assertEqual((len(self.healthy()), self.g.sold), (self.n, []))

    def test_platforms_grow_at_both_ends_and_longer_trains_follow(self):
        import longer
        g = self.g; g.money = 30_000_000; g.gone = set(); lines = strategy.load(); before = [s["length"] for s in renewal._plan(self.line)["stations"]]
        real = strategy.full_length; strategy.full_length = lambda w, made=0: before[0] + 2; self.addCleanup(setattr, strategy, "full_length", real)
        for s in g.stations():
            for x in range(s["tile"][0], s["tile"][0] + s["w"]):
                for y in range(s["tile"][1], s["tile"][1] + s["h"]): g.row(x, y)[2] = s["id"]
        o = longer.options(g, lines); self.assertTrue(o, longer.SAID); o = o[0]; self.assertEqual({j["length"] for j in o.data["jobs"]}, {before[0] + 2})
        longer.LATER.clear(); self.addCleanup(longer.LATER.clear); build = longer.stations.Crew.build; longer.stations.Crew.build = lambda *a: {"status": "failed", "reason": "flat land required"}
        try: self.assertRaises(Halt, longer.do, g, o, lines)
        finally: longer.stations.Crew.build = build
        self.assertFalse(longer.options(g, lines)); longer.LATER.clear()  # the same plan is not tried again at once
        longer.do(g, o, lines); self.assertEqual([s["length"] for s in renewal._plan(self.line)["stations"]], [before[0] + 2] * 2); self.assertFalse(longer.options(g, lines))

    def test_a_young_train_that_is_due_for_service_is_not_worn_out(self):
        self.assertFalse(renewal.worn({"age": 900, "max_age": 7000, "reliability": 5})); self.assertTrue(renewal.worn({"age": 7100, "max_age": 7000, "reliability": 80}))

    def test_worn_out_trains_without_work_are_sold(self):
        (a, x), (b, y) = list(self.g.veh.items())[:2]
        for v in (x, y): v.update(stopped=True, in_depot=True)
        x.update(age=7100); import jams; jams.save({"parked": {str(a): {"line": 1}, str(b): {"line": 1}}})
        renewal.step(self.g, strategy.load()); self.assertNotIn(a, self.g.veh); self.assertIn(b, self.g.veh); self.assertEqual(jams.parked(), {b})
        y.update(age=7100); jams.save({}); renewal.step(self.g, strategy.load()); self.assertIn(b, self.g.veh)  # nobody knows why this one stands there

    def test_a_forgotten_train_is_started_again(self):
        v = next(iter(self.g.veh.values())); b = renewal._crew(self.g, 0, 0); renewal._send(b, dict(v), 1, renewal.load(), 1000); self.g.status(); self.assertTrue(v["stopped"])
        self.play(rounds=6); self.assertFalse(v["stopped"]); self.assertEqual(renewal.load()["sent"], {})

    def test_a_train_that_got_a_new_number_in_the_depot_is_not_forgotten(self):
        self.play(rounds=1); self.old(); v = next(iter(self.g.veh.values())); i = v["id"]
        renewal._send(renewal._crew(self.g, 0, 0), dict(v), 1, renewal.load(), 1000); self.g.status(); self.assertNotEqual(v["id"], i); self.assertTrue(v["stopped"])
        self.play(rounds=6); self.assertFalse(v["stopped"])

    def test_a_train_is_not_started_in_a_depot_without_a_way_on(self):
        import jams
        v = next(iter(self.g.veh.values())); b = renewal._crew(self.g, 0, 0); renewal._send(b, dict(v), 1, renewal.load(), 1000); self.g.status(); self.land.only = set()
        self.play(rounds=6); self.assertTrue(v["stopped"]); self.assertEqual(renewal.load()["sent"], {}); self.assertIn(v["id"], jams.parked())

    def test_a_train_that_someone_else_stopped_stays(self):
        v = next(iter(self.g.veh.values())); v.update(stopped=True, in_depot=True); self.play(rounds=9); self.assertTrue(v["stopped"])

    def test_lines_on_a_main_line_take_turns(self):
        at = [{"id": i, "tile": t, "w": 7, "h": 2} for i, t in enumerate([(0, 0), (100, 0), (50, 30), (60, 60)])]; parks = {1: (8, 0), 2: (57, 32), 3: (67, 60)}; depots = [*parks.values(), (99, 3)]
        order = lambda *lines: renewal.turns([{"id": i, "stations": s} for i, s in lines], parks, depots, at)
        self.assertEqual([(q["id"], d) for q, d in order((2, [2, 0]), (1, [0, 1]))], [(1, (99, 3)), (2, (8, 0))])  # line 2 ends where line 1 keeps its old trains
        self.assertIsNone(order((1, [0, 2]), (2, [2, 0])))  # each waits for the other
        self.assertEqual(len(order((1, [0, 1]), (2, [2, 1]), (3, [3, 1]))), 3)
        parks, depots = {1: (8, 0), 2: (108, 0)}, [(108, 0), (8, 0), (98, 3)]  # beside station 1 two depots are as near, and the first one holds the trains of line 2
        self.assertEqual([(q["id"], d) for q, d in order((1, [0, 1]), (2, [1, 0]))], [(1, (98, 3)), (2, (8, 0))])

    def test_an_unfinished_line_on_the_same_rails_stops_the_conversion(self):
        self.g.modern = True; self.g.gone = {3, 12}; self.assertTrue(self.options("better rails")); st = strategy.load(); q = st["lines"][0]
        st["lines"].append(q | {"id": 2, "state": "building"}); self.assertFalse([o for o in renewal.options(self.g, st) if o.kind == "better rails"])

    def test_old_lines_without_trains_and_level_crossings_do_not_stop_the_conversion(self):
        g = self.g; o = self.rails(MONO); st = strategy.load(); q = st["lines"][0]
        for n, state in enumerate(renewal.GONE): st["lines"].append(q | {"id": 20 + n, "state": state})
        self.assertTrue([o for o in renewal.options(g, st) if o.kind == "better rails"])
        t, axis = next((t, int(g.row(*t)[6]) >> 1 & 1) for t, q in sorted(renewal.network(g, renewal.planner.grid_from_bridge(g._exchange, tuple(g.status()["map"])), strategy_line()["tile"]).tiles.items()) if q[0] == "track" and int(g.row(*t)[6]) in (1, 2)); row, rail = g.row, g.rail
        g.row = lambda x, y: [32, *row(x, y)[1:6], 64 | 1 - axis, *row(x, y)[7:]] if (x, y) == t else row(x, y); g.rail = lambda q: tuple(q) == t or rail(q)
        self.assertTrue([o for o in renewal.options(g, strategy.load()) if o.kind == "better rails" and o.data["railtype"] == MONO]); self.play(o); self.assertEqual(g.types.get(t), MONO)

    def test_only_the_fastest_rails_on_sale_count_and_a_line_never_goes_back(self):
        w_ = lambda **fast: type("W", (), {"locomotives": lambda self, t: [{"speed": fast[f"t{t}"]}] if f"t{t}" in fast else []})()
        self.assertEqual(renewal.best_rail(w_(t0=160, t1=176, t2=304), [0, 1, 2]), 2); self.assertEqual(renewal.best_rail(w_(t1=176, t2=336, t3=480), [0, 1, 2, 3]), 3)
        self.assertEqual(renewal.best_rail(w_(), [0, 1]), renewal.RAIL)

    def test_with_idle_money_rails_need_no_quick_payback_but_still_a_gain(self):
        g = self.g; g.modern = True; g.gone = {3, 12}; g.money = 30_000_000; old = strategy.swims; self.addCleanup(setattr, strategy, "swims", old)
        rails = lambda: [o for o in renewal.options(g, strategy.load(), .01) if o.kind == "better rails"]
        strategy.swims = lambda w: False; self.enterContext(mock.patch.object(strategy, 'flush', lambda w: False)); self.assertFalse(rails())
        strategy.swims = lambda w: True; o, = rails(); self.assertEqual(o.data["railtype"], MONO); self.assertGreater(o.gain, 0); o.maker = "renewal"; self.assertEqual(strategy.limit_for(world.World(g), o), float("inf"))
        net = renewal.Line.net; self.addCleanup(setattr, renewal.Line, "net", net); renewal.Line.net = lambda self, *a: 0; self.assertFalse(rails())  # nothing gained: the old rails stay
        g.money = 30_000_000_000; o, = rails(); self.assertLessEqual(o.gain, 0); self.assertTrue(o.must); self.assertEqual(o.payback, 0)  # unless it costs next to nothing: no line stays behind on old rails

    def test_a_better_train_must_pay_back(self):
        self.g.modern = True; o = self.options()[0]; self.assertGreater(o.gain, o.price / 4); self.assertLess(o.payback, 5)
        for v in self.g.veh.values(): v["profit_last"] = -500  # what the trains really earn counts, not the calculation
        poor = self.options(); self.assertTrue(not poor or poor[0].gain < o.gain / 2)

    def test_the_line_remembers_its_new_train(self):
        self.g.modern = True; o = self.options()[0]; self.play(o); t = strategy.load()["lines"][0]["train"]; self.assertEqual(t, {k: v for k, v in o.data["todo"]["1"].items() if k in t})
        for v in self.healthy(): self.assertEqual((v["engine"], sum(u[0] == t["wagon"] for u in v["units"])), (t["engine"], t["wagons"]))

    def test_never_more_than_a_third_in_the_depot(self):
        self.g.modern = True; most = []; self.g.on_post = lambda: most.append(sum(v["stopped"] for v in self.g.veh.values()))
        self.play(self.options()[0]); self.assertLessEqual(max(most), max(1, self.n // 3))

    def test_nothing_is_started_that_cannot_be_paid(self):
        self.g.modern = True; o = self.options()[0]; self.g.money = int(o.price)
        self.assertRaises(Halt, renewal.do, self.g, o, strategy.load()); self.assertEqual((self.g.posts, renewal.load()["jobs"]), ([], []))

    def test_when_the_money_goes_elsewhere_the_trains_drive_on_as_they_are(self):
        self.g.modern = True; self.play(rounds=1); renewal.do(self.g, self.options()[0], strategy.load()); self.g.money = 100
        for i in range(60): self.g.date += 80; self.g.service(); renewal.step(self.g, strategy.load())
        self.assertEqual((self.g.swaps, self.g.rules, renewal.load()["jobs"]), (0, {}, [])); self.assertFalse(any(v["stopped"] for v in self.healthy()))

    def test_trains_that_became_too_long_lose_their_last_wagons(self):
        v = self.healthy()[0]; engine, cars = v["engine"], [u[0] for u in v["units"][1:]]; self.assertGreater(len(cars), 1); job = lambda most: {"kind": "trains", "lines": [1], "todo": {"1": {"engine": engine, "wagon": cars[0], "wagons": len(cars) - 1} | most}}
        for most, left in (({}, len(cars)), ({"most": True}, len(cars) - 1)):
            self.play(options.Option("shorter trains", "test", 0, 500, data=job(most))); self.assertEqual({len(v["units"]) - 1 for v in self.healthy()}, {left})

    def test_a_line_whose_cargo_nobody_takes_is_not_renewed_any_further(self):
        self.g.modern = True; self.play(rounds=1); renewal.do(self.g, self.options()[0], strategy.load()); self.assertTrue(renewal.load()["jobs"]); state = strategy.load()
        for q in state["lines"]: q.update(trouble="does not accept", refused=True)
        renewal.step(self.g, state); self.assertEqual((renewal.load()["jobs"], self.g.rules), ([], {}))

    def test_what_was_spent_is_known(self):
        self.g.modern = True; self.play(rounds=1); o = self.options()[0]; money = self.g.money; renewal.do(self.g, o, strategy.load()); spent = 0
        while renewal.load()["jobs"]: spent = renewal.load()["jobs"][0]["spent"]; self.g.service(); renewal.step(self.g, strategy.load())
        self.assertLessEqual(money - self.g.money, o.price); self.assertGreaterEqual(spent, .8 * (money - self.g.money))

    def test_stop_file_and_wrong_company(self):
        config.STOP.touch(); self.assertFalse(renewal.step(self.g, strategy.load())); self.assertEqual(self.g.posts, []); config.STOP.unlink(); self.g.modern = True; o = self.options()[0]
        self.g.company = 5; self.assertRaises(Halt, renewal.do, self.g, o, strategy.load()); self.assertEqual((self.g.posts, renewal.load()["jobs"]), ([], []))

    def broken(self, at, option, rounds=60):
        """The bot dies after its at-th command and starts again."""
        class Dead(Exception): pass
        def die():
            if len(self.g.posts) == at: self.g.on_post = None; raise Dead
        self.g.on_post = die; first = True
        for _ in range(rounds):
            self.g.service()
            try: renewal.do(self.g, option, strategy.load()) if first else renewal.step(self.g, strategy.load())
            except Dead: pass
            first = False; self.healthy()
        self.assertEqual(renewal.load()["jobs"], []); self.assertFalse(self.g.halt or any(v["stopped"] for v in self.healthy()))
        self.assertEqual({v["engine"] for v in self.healthy()}, {option.data["todo"]["1"]["engine"]}); self.assertEqual(len(self.g.veh), self.n)

    def test_goes_on_after_an_interruption_anywhere(self):
        for at in range(1, 34):
            with self.subTest(at=at): self.setUp(); self.g.modern = True; self.broken(at, self.options()[0])

    # -- other rails
    def rails(self, kind):
        self.g.modern = True; self.g.gone = {3, 11, 15} if kind == 1 else {3, 12}; o = self.options("better rails"); self.assertEqual(len(o), 1); return o[0]

    def test_electric_rail_first_then_the_engines(self):
        self.play(self.rails(1))
        self.assertEqual({v["engine"] for v in self.healthy()}, {12}); self.assertEqual(set(self.g.types.values()), {1}); self.assertEqual(len(self.g.veh), self.n)
        first = self.names().index("replace_engine"); self.assertGreater(first, max(i for i, n in enumerate(self.names()) if n == "convert"))

    def test_monorail_gives_every_train_a_successor_before_it_is_sold(self):
        o = self.rails(MONO); before = self.g.money; self.play(o)
        self.assertEqual({v["engine"] for v in self.healthy()}, {11}); self.assertEqual((len(self.g.veh), len(self.g.sold)), (self.n, self.n))
        rails = [t for t, r in self.g.grid.items() if r[0] >> 4 in (1, 5, 9)]; self.assertEqual({self.g.types.get(t, 0) for t in rails}, {MONO})
        self.assertEqual(json.loads((config.DATA / "line_1.json").read_text())["railtype"], MONO)
        self.assertLessEqual(before - self.g.money, o.price); self.assertGreater(before - self.g.money, .8 * o.price)  # the price was known beforehand

    def test_monorail_also_comes_when_the_server_allows_no_train_more(self):
        o, g = self.rails(MONO), self.g; cmd, status = g.cmd, g.status; cars = {e["id"] for e in g.call("engines", all=True)["engines"] if e["wagon"]}; refused, most = [], self.n
        def limited(name, a=None, test=True, **k):
            if (name == "clone" or name == "buy" and a["engine"] not in cars) and len(g.veh) >= most: refused.append(name); return {"ok": False, "error": "too many vehicles in game"}
            return cmd(name, a, test, **k)
        g.cmd = limited; g.status = lambda: (s := status()) | {"limits": s["limits"] | {"trains": most}}
        self.n -= 1  # one place is empty for a moment
        self.play(o); self.n += 1; self.assertEqual(refused, []); self.assertEqual({v["engine"] for v in self.healthy()}, {11}); self.assertEqual(len(g.veh), self.n)

    def test_a_successor_or_its_wagon_may_have_number_0(self):
        def posts(first, at):  # at: the bot dies at this command
            self.setUp(); o = self.rails(MONO); self.g.next = first if first is not None else self.g.next
            self.broken(at, o) if at else self.play(o); return [n for n, _ in self.g.posts]
        buys = [i for i, n in enumerate(posts(None, 0)) if n == "buy"][:2]
        for at in (0, buys[0] + 2, buys[1] + 2):
            for first in (-1, -2):  # the engine or its first wagon
                with self.subTest(first=first, at=at): self.assertEqual(posts(first, at), posts(None, at))

    def test_a_successor_may_get_a_number_that_was_freed_a_moment_ago(self):
        def is_train(name, a): return name == "clone" or name == "buy" and a["engine"] in (3, 11, 12)
        unseen, buy = [], builder.Builder._buy
        def watched(b, cmd, found):
            try: return buy(b, cmd, found)
            except Halt as h: unseen.append(h.reason); raise
        builder.Builder._buy = watched; self.addCleanup(setattr, builder.Builder, "_buy", buy)
        for at in (1, 2):  # the first successor, a copy of it
            self.setUp(); unseen.clear(); o = self.rails(MONO); g, real, seen = self.g, self.g.apply, []
            other = 900
            def apply(name, a, t):
                if name == "convert" and other not in g.veh: last = g.next; g.next = other - 1; g.new(tile=[1, 1], engine=2, stopped=False, in_depot=False); g.next = last; g.veh[other]["stops"] = [98, 99]
                seen.append(name) if is_train(name, a) else None
                if is_train(name, a) and len(seen) == at: del g.veh[other]; last = g.next; g.next = other - 1; real(name, a, t); g.next = last; g.veh[other]["last_station"] = 65535
                else: real(name, a, t)
            with self.subTest(at=at): g.apply = apply; self.play(o); self.assertEqual((unseen, g.veh[other]["engine"]), ([], 11)); self.assertEqual({v["engine"] for v in self.healthy()}, {11}); self.assertEqual((len(g.veh), len(g.sold), len(seen), other in g.veh), (self.n, self.n, self.n, True))

    def test_too_little_money_for_all_of_it_changes_nothing(self):
        o = self.rails(MONO); renewal.do(self.g, o, strategy.load()); self.g.money = int(o.price * .7); self.play()
        self.assertNotIn("convert", self.names()); self.assertFalse(self.g.halt); self.assertFalse(any(v["stopped"] for v in self.g.veh.values()))

    def test_monorail_goes_on_after_an_interruption_anywhere(self):
        for at in range(1, 80, 2):
            with self.subTest(at=at): self.setUp(); self.broken(at, self.rails(MONO))

    def test_rails_that_others_use_stay(self):
        self.g.modern = True; self.g.gone = {3, 12}; v = dict(next(iter(self.g.veh.values()))); self.g.veh[900] = v | {"id": 900, "stops": [self.line["stations"][0], 99]}
        self.assertFalse(self.options("better rails"))

    def test_strips_only_hold_listed_tiles(self):
        import random
        for seed in range(20):
            r = random.Random(seed); tiles = {(r.randrange(9), r.randrange(9)) for _ in range(35)}; got = []
            for (x, y), (u, v) in renewal.strips(tiles): got += [(i, j) for i in range(x, u + 1) for j in range(y, v + 1)]
            self.assertEqual(sorted(got), sorted(tiles))


class Waiting(unittest.TestCase):
    """Trains that wait in a depot while the rails outside are changed stay there, and the branch of a line that is given up holds nothing up."""
    def test_nobody_starts_them(self):
        import tempfile, upkeep
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, mock.patch.object(upkeep.config, 'DATA', Path(d)):
            self.assertEqual(upkeep.aside(), [])
            (Path(d) / 'play.json').write_text(json.dumps({'lines': [{'id': i, 'state': 'running', 'stations': [i, 9]} for i in (1, 2, 3)]}))
            (Path(d) / 'renewal.json').write_text(json.dumps({'jobs': [{'kind': 'rail', 'stage': 'convert', 'lines': [1]}, {'kind': 'rail', 'stage': 'engines', 'lines': [2]}, {'kind': 'trains', 'lines': [3]}]}))
            self.assertEqual(upkeep.aside(), [[1, 9]])

    def test_a_branch_of_a_line_given_up_is_no_hindrance(self):
        from types import SimpleNamespace as NS
        world, net, mine = NS(trains=[], stations={}), NS(stations=[5], tiles={(1, 1): 0}, depots=[]), [NS(q={'id': 1, 'stations': [5, 6]}, trains=[], plan={})]
        S = [{'id': 'hook_1_1', 'state': 'switching', 'route': [[1, 1]]}]
        with mock.patch.object(renewal, '_merges', lambda: S), mock.patch.object(renewal, '_tracks', lambda q: []), mock.patch.object(renewal.stations, 'notes', lambda: {}):
            at = lambda state: renewal.hindrance(world, net, mine, renewal.ELECTRIC, {'lines': [{'id': 2, 'hook': 'hook_1_1', 'state': state}]})
            self.assertEqual(at('running'), 'a branch on them is being built'); self.assertIsNone(at('given up'))


class Length(unittest.TestCase):
    """No train may stick out of the shortest platform: it would load at half the speed."""
    KINDS = {1: {"id": 1, "length": 8, "dual": False, "wagon": False}, 2: {"id": 2, "length": 8, "dual": True, "wagon": False}, 5: {"id": 5, "length": 8, "wagon": True}}
    def line(self, *trains, room=64):
        a = object.__new__(renewal.Line); a.specs, a.room = self.KINDS, room; a.trains = [{"engine": e, "units": [[e, 0, 0]] + [[5, 1, 32]] * n} for e, n in trains]; return a

    def test_only_trains_that_do_not_fit_are_shortened(self):
        self.assertIsNone(self.line((1, 7), (2, 6)).sticks_out())
        e, g, n, k = self.line((2, 7), (2, 7), (1, 7)).sticks_out(); self.assertEqual((e["id"], g["id"], n, k), (2, 5, 6, 2))
        self.assertIsNone(self.line((2, 3), room=16).sticks_out())  # no wagon would be left

    def test_a_longer_engine_gets_a_wagon_less(self):
        a = self.line((1, 7), (1, 7)); a.most, a.q, a.world = 99, {"cargo": 1}, None; g = self.KINDS[5] | {"cost": 1, "for_sale": True}; seen = []
        from unittest import mock
        import types
        for e in (self.KINDS[1], self.KINDS[2]):
            seen.clear(); a.world = types.SimpleNamespace(engines=[e | {"cost": 1, "running": 1}])
            with mock.patch.object(renewal.Line, "usual", (self.KINDS[1], g, 7)), mock.patch.object(renewal.Line, "cars", lambda s, t: g), mock.patch.object(renewal, "usable", lambda *x: True), mock.patch.object(renewal, "pulls", lambda *x: True), \
                 mock.patch.object(renewal, "life", lambda e: 15), mock.patch.object(renewal.Line, "enough", lambda *x: True), mock.patch.object(renewal.Line, "grows", lambda s, e, g, n, k: seen.append(n) or True), mock.patch.object(renewal.Line, "net", lambda s, e, g, n, *x: n):
                best = a.top(0, 1, fewer=False)
            self.assertEqual((best[3], max(seen)), (6, 6) if e["dual"] else (7, 7))


if __name__ == "__main__":
    unittest.main()
