"""A farm sends its second cargo along the track and from the station of the first."""
import json
import unittest

import test_strategy
from test_strategy import Island, industry

import config
import mates
import options
import ratings
import strategy
import world


class Farm(Island):
    """Trains that tell what their wagons carry: engine 5 is the wagon for cargo 1, 6 the one for cargo 7."""
    def __init__(self, **kw): super().__init__(**kw); self.carry = {}

    def vehicles(self): return [v | {"units": [[v["engine"], 0, 0], [5, self.carry[v["id"]], 20]]} if v["id"] in self.carry else v for v in super().vehicles()]

    def apply(self, name, a, t):
        if name == "attach": self.carry[a["to"]] = {5: 1, 6: 7}[self.veh[a["vehicle"]]["engine"]]
        if name == "clone" and a["vehicle"] in self.carry: self.carry[self.next + 1] = self.carry[a["vehicle"]]
        super().apply(name, a, t)


def farm(made=((1, 160, 0), (7, 150, 0)), takes=(1, 7), **kw):
    return Farm(industries=[industry(0, "Farm", (20, 20), list(made)), industry(1, "Factory", (120, 100), takes=list(takes))], **kw)


class Mates(unittest.TestCase):
    setUp, tearDown, start = (getattr(test_strategy.FirstLine, k) for k in ("setUp", "tearDown", "start"))

    def both(self):
        g = farm(money=400_000); self.assertTrue(self.start(g)); state = strategy.load()
        o = options.ask("mates", "options", g, state); self.assertEqual(len(o), 1, self.said[-5:]); steps = len(g.posts); mates.do(g, o[0], state); return g, strategy.load(), g.posts[steps:]

    def test_the_second_cargo_only_buys_trains(self):
        g, state, posts = self.both(); a, b = state["lines"]
        self.assertEqual(([b[k] for k in ("src", "dst", "stations", "state", "mate")], {a["cargo"], b["cargo"]}), ([0, 1, a["stations"], "running", a["id"]], {1, 7}))
        self.assertFalse({"track", "track_line", "station", "signal", "bridge", "tunnel", "depot", "lower"} & {n for n, _ in posts}); self.assertGreaterEqual(b["trains"], 1)

    def test_their_trains_are_told_apart(self):
        g, state, _ = self.both(); a, b = state["lines"]; w = world.World(g); mine, other = strategy.trains_of(w, a), strategy.trains_of(w, b)
        self.assertEqual((len(mine), len(other)), (a["trains"], b["trains"])); self.assertFalse({v["id"] for v in mine} & {v["id"] for v in other}); self.assertEqual(len(mine) + len(other), len(w.trains))
        self.assertNotEqual(ratings.spot(a, a["stations"][0]), ratings.spot(b, b["stations"][0]))

    def test_nobody_builds_a_second_track_for_it(self):
        g = farm(money=400_000); self.start(g); w = world.World(g); q = strategy.load()["lines"][0]; second = 8 - q["cargo"]; self.assertEqual([r for r in w.routes() if r[0] == second], [])
        state = strategy.load(); state["lines"][0]["trouble"] = "no income"; strategy.save(state); self.assertTrue([r for r in w.routes() if r[0] == second])

    def test_only_what_the_same_factory_takes(self):
        g = farm(takes=(1,), money=400_000); self.start(g); self.assertEqual(mates.options(g, strategy.load()), [])

    def test_it_happens_once_and_follows_the_first_line(self):
        g, state, _ = self.both(); self.assertEqual(mates.options(g, state), []); a, b = state["lines"]; f = config.DATA / f"line_{a['id']}.json"; plan = json.loads(f.read_text(encoding="utf-8"))
        plan["stations"][0]["length"] = 9; f.write_text(json.dumps(plan), encoding="utf-8"); a["room"] = a["trains"] + 2; mates.sync(world.World(g), state)
        q = json.loads((config.DATA / f"line_{b['id']}.json").read_text(encoding="utf-8")); self.assertEqual((q["stations"][0]["length"], q["steps"], b["room"]), (9, [], b["trains"] + 2))


if __name__ == "__main__": unittest.main()
