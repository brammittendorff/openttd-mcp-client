"""Tunnels under flat land: both lanes go under what stands in the way, in every direction."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "trainbot"))
import numpy as np

import planner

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

    def test_no_tunnel_where_the_land_is_too_low_or_without_an_obstacle(self):
        names = {s["name"] for s in route(land(level=1, what=0x10), 2)["steps"]}; self.assertNotIn("lower", names); self.assertIn("bridge", names)  # the sea is at 0
        self.assertFalse({"lower", "tunnel", "bridge"} & {s["name"] for s in route(land(what=0), 2)["steps"]})

    def test_a_lake_lower_than_the_tunnel_is_not_crossed_below(self):
        g = land(what=0x60); g["z"][:, 44:48] = 1
        self.assertNotIn("lower", {s["name"] for s in route(g, 2)["steps"]})


if __name__ == "__main__": unittest.main()
