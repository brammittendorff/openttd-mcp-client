"""Tunnels under flat land: both lanes go under what stands in the way, in every direction."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "trainbot"))
import numpy as np

import merge
import planner
import tracks

W = 90


def land(level=3, along=0, what=0x80, wide=4):
    """A flat map with a strip of houses, rail or water right across."""
    g = {k: np.zeros((W, W), np.int64) for k in ("type", "m1", "m2", "m3", "m5", "z", "slope")}; g["z"][:] = level
    strip = np.s_[:, 44:44 + wide] if along == 0 else np.s_[44:44 + wide, :]; g["type"][strip] = what
    return g


SITES = {2: ((15, 40, 2), (72, 41, 0)), 0: ((72, 40, 0), (15, 39, 2)), 1: ((40, 15, 1), (39, 72, 3)), 3: ((40, 72, 3), (41, 15, 1))}


def route(g, d): return planner.plan_route(g, (0, 0), (0, 0), platform_len=4, sites=[[planner.Site(*s, 4, 1, None)] for s in SITES[d]])


class Tunnels(unittest.TestCase):
    def test_both_lanes_go_under_it_in_every_direction(self):
        for d in range(4):
            p = route(land(along=d % 2), d); by = lambda n: [s for s in p["steps"] if s["name"] == n]
            self.assertEqual((len(by("lower")), len(by("tunnel")), len(by("bridge"))), (2, 2, 0), d)
            (a, b), (e, f) = [(s["args"]["tile"], s["args"]["end"]) for s in by("tunnel")]
            self.assertEqual(abs(a[0] - f[0]) + abs(a[1] - f[1]), 1); self.assertEqual(abs(b[0] - e[0]) + abs(b[1] - e[1]), 1)  # side by side
            mouths = {tuple(t) for s in by("tunnel") for t in (s["args"]["tile"], s["args"]["end"])}
            g = planner.sunk(land(along=d % 2), [{"dig": [[s["args"]["tile"], s["args"]["end"], s["to"]] for s in by("lower")]}])
            self.assertEqual({(int(g["z"][y, x]), int(g["slope"][y, x])) for x, y in mouths}, {(2, s) for s in ((12, 3) if d % 2 == 0 else (6, 9))})
            names = [s["name"] for s in p["steps"]]; self.assertLess(max(i for i, n in enumerate(names) if n == "lower"), names.index("tunnel"))

    def test_a_diagonal_railway_is_passed_below_too(self):
        for d in range(4):
            g = land(what=0)
            for k in range(W):
                for o in (0, 1, 2):
                    if 0 <= k + o < W: g["type"][k, k + o] = 0x10
            self.assertEqual([s["name"] for s in route(g, d)["steps"] if s["name"] in ("lower", "tunnel", "bridge")], ["lower", "lower", "tunnel", "tunnel"], d)

    def test_a_lake_just_above_the_sea_is_passed_below_unless_the_sea_is_near(self):
        g = land(level=1, what=0x60); self.assertIn("lower", {s["name"] for s in route(g, 2)["steps"]})
        g["type"][:, 40], g["z"][:, 40] = 0x60, 0; self.assertNotIn("lower", {s["name"] for s in route(g, 2)["steps"]})

    def test_no_tunnel_where_the_land_is_too_low_or_without_an_obstacle(self):
        names = {s["name"] for s in route(land(level=0, what=0x10), 2)["steps"]}; self.assertNotIn("lower", names); self.assertIn("bridge", names)  # the sea is at 0
        self.assertFalse({"lower", "tunnel", "bridge"} & {s["name"] for s in route(land(what=0), 2)["steps"]})

    def test_a_lake_lower_than_the_tunnel_is_not_crossed_below(self):
        g = land(what=0x60); g["z"][:, 44:48] = 1
        self.assertNotIn("lower", {s["name"] for s in route(g, 2)["steps"]})


class Crossing(unittest.TestCase):
    def dug(self, level, up=0):
        """A strip of houses with a tunnel of ours that runs below it lengthwise, its mouths at this height."""
        g = land(level=3, what=0x30); g["z"][:, 44:48] = 3 + up
        for y, d in ((0, 1), (W - 1, 3)): g["type"][y, 45], g["m5"][y, 45], g["z"][y, 45], g["slope"][y, 45] = 0x90, d, level, int(planner.SIDES[d])
        return g

    def test_two_tunnels_at_one_height_never_cross(self):
        g = self.dug(2); self.assertEqual(int(planner.below(g)[40, 45]), 1 << 2); self.assertEqual(int(planner.below(g)[40, 50]), 0)
        with self.assertRaises(planner.PlanError): route(g, 2)  # over houses there is no bridge either
        net = tracks.Net(g, 0); self.assertIsNone(net.link("x", [(20, 40, 2, 1, 0, None)], {(70, 40, 2, 1): (0, None)}))

    def test_a_deeper_one_is_no_obstacle(self):
        g = self.dug(1); self.assertIn("tunnel", {s["name"] for s in route(g, 2)["steps"]}); self.assertIsNotNone(tracks.Net(g, 0).link("x", [(20, 40, 2, 1, 0, None)], {(70, 40, 2, 1): (0, None)}))

    def test_a_link_remembers_the_tunnel_it_planned(self):
        g = land(what=0x30); net = tracks.Net(g, 0); k = net.snapshot(); self.assertIsNotNone(net.link("x", [(20, 40, 2, 1, 0, None)], {(70, 40, 2, 1): (0, None)})); self.assertTrue(net.under.any())
        net.restore(k); self.assertFalse(net.under.any())


class Branches(unittest.TestCase):
    def test_a_branch_goes_under_what_stands_in_its_way(self):
        for d in range(4):
            g = land(along=d % 2); net = tracks.Net(g, 0); (x, y) = {0: (70, 40), 2: (20, 40), 1: (40, 20), 3: (40, 70)}[d]; z = planner.step((x, y), d, 50)
            L = net.link("x", [(x, y, d, 1, 0, None)], {(*z, d, 1): (0, None)}); self.assertIsNotNone(L, d)
            self.assertEqual([p["kind"] for p in L["pieces"] if p["kind"] != "track"], ["tunnel"], d); steps = net.steps("x", 0, 8)[0]
            self.assertEqual([s["name"] for s in steps if s["name"] != "track"], ["lower", "lower", "tunnel"])
            now = planner.sunk(g, L["pieces"]); t = next(p for p in L["pieces"] if p["kind"] == "tunnel")
            for q, e in ((t["tile"], d), (t["end"], (d + 2) % 4)): self.assertEqual((int(now["z"][q[1], q[0]]), int(now["slope"][q[1], q[0]])), (2, int(planner.SIDES[e])))
            for p in L["pieces"]:  # all other track lies as well on the land as it will be
                if p["kind"] == "track": self.assertTrue(planner.SLOPE_OK[int(now["slope"][p["tile"][1], p["tile"][0]])] >> p["track"] & 1)
            self.assertFalse(any(net.free[y, x] for s in steps if s["name"] == "lower" for x, y in merge.tiles_of([s])))

    def test_a_tunnel_has_a_price_before_its_mouths_are_dug(self):
        class Game:
            def test_many(self, cmds): return [{"ok": True, "cost": 800} if q["name"] != "tunnel" else {"ok": False, "error": "Site unsuitable"} for q in cmds]
        t = {"name": "tunnel", "args": {"tile": [20, 20], "end": [25, 20]}}; dig = {"name": "lower", "args": {"tile": [20, 20], "end": [20, 21]}, "to": 2}
        self.assertEqual(merge.price(Game(), [dig, t]), 800 + 3200); self.assertIsNone(merge.price(Game(), [t]))


if __name__ == "__main__": unittest.main()
