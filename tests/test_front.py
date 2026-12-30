"""Tests for moving the points of a station outwards: the shape in every direction, an interruption after every command, a refusal. No real game is contacted."""
import json
import sys
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]
from test_stations import BOX, Yard  # noqa: E402  sets the test environment too

import config
import front
import stations as st
from builder import SIGNAL_BIT, SIGNAL_MASK, Halt


class Long(Yard):
    """A station with two lanes in front of it, and signals that go when their track goes."""

    def __init__(self, exit, tree=None):
        super().__init__(exit)
        for u in range(7, 14):
            for v in (0, 1): self.apply("track", {"track": self.place.track(0, 0)}, self.place.at(u, v))
        for s in self.place.steps([((7, 1), st.F, st.F, 1), ((7, 0), st.B, st.B, 1)], 0, "")[2:]:
            r = self.row(*s["args"]["tile"]); r[6] |= 0x40; r[4] = SIGNAL_BIT[s["args"]["track"], s["facing"]] << 4
        if tree is not None: self.row(*self.place.at(tree + 4, 2))[0] = 0x80
        self.deny = False

    def cmd(self, name, a, test=True):
        if name == "station" and "join" in a and self.deny: return {"ok": False, "error": "land in the way"}
        if name == "signal" and self.row(*a["tile"])[6] & 63 not in (1, 2): return {"ok": False, "error": "no suitable railroad track"}
        return super().cmd(name, a, test)

    def apply(self, name, a, t):
        super().apply(name, a, t)
        r = self.row(*t)
        if name == "remove_track":
            if r[6] >> 6 == 1: r[6] &= 0x3F; r[4] = 0
            if not r[6]: r[0] = 0
        if name == "signal" and "facing" not in a:  # the builder turns the signal with its number of cycles
            d = self.place.d; r[4] = SIGNAL_BIT[a["track"], d if t in {self.place.at(u, 1) for u in range(20)} else (d + 2) % 4] << 4

    def track(self): return {uv: (r[0] >> 4, r[6], r[4] >> 4) for uv in [(u, v) for u in range(-4, 13) for v in (0, 1)] for r in [self.row(*self.place.at(*uv))]}


class Crew:
    """What renewal.py hands over."""
    budget, spent, reserve, log_file = 10 ** 6, 0, 0, Path(BOX.name) / "log"


class Front(unittest.TestCase):
    def setUp(self): config.STOP.unlink(missing_ok=True)

    def test_every_direction_and_length(self):
        for exit in range(4):
            for k in range(1, 5):
                g = Long(exit); job = front.plan(g, g.info, 7, 0, k, 12); self.assertTrue(front.build(g, Crew(), job)); self.assertEqual(front.whole(g, job), [], (exit, k))
                self.assertEqual({g.row(*g.place.at(u, v))[0] >> 4 for u in range(-3, k) for v in (0, 1)}, {5}); self.assertEqual(job["after"]["length"], 3 + k)
                self.assertFalse([u for u in range(k, k + 5) for v in (0, 1) if g.row(*g.place.at(u, v))[6] >> 6 == 1], "a signal between the points")
                n = len(g.posts); self.assertTrue(front.build(g, Crew(), job)); self.assertEqual(len(g.posts), n, "nothing is left to do")

    def test_the_old_depot_serves_when_the_points_move_little(self):
        g = Long(1, tree=2); job = front.plan(g, g.info, 7, 0, 2, 12); self.assertEqual(job["after"]["depot"], g.info["depot"]); self.assertTrue(front.build(g, Crew(), job))
        g = Long(1, tree=4); self.assertRaises(st.NoRoom, front.plan, g, g.info, 7, 0, 4, 12)

    def test_an_interruption_after_any_command(self):
        whole = Long(2); front.build(whole, Crew(), front.plan(whole, whole.info, 7, 0, 4, 12)); goal, n = whole.track(), len(whole.posts); self.assertGreater(n, 20)
        for stop in range(1, n - 1):  # both signals go in one batch
            g = Long(2); job = json.loads(json.dumps(front.plan(g, g.info, 7, 0, 4, 12))); posts = []
            def halt():
                posts.append(1)
                if len(posts) == stop: config.STOP.touch()
            g.on_post = halt
            with self.assertRaises(Halt, msg=(stop, n)): front.build(g, Crew(), job)
            config.STOP.unlink(); g.on_post = lambda: None; self.assertTrue(front.build(g, Crew(), job)); self.assertEqual(g.track(), goal, stop)

    def test_a_refused_station_brings_the_old_points_back(self):
        g = Long(3); before = g.track(); g.deny = True; self.assertFalse(front.build(g, Crew(), front.plan(g, g.info, 7, 0, 4, 12))); self.assertEqual(g.track(), before)

    def test_a_train_or_another_line_near_the_points(self):
        g = Long(0); job = front.plan(g, g.info, 7, 0, 3, 12); g.veh = {1: {"id": 1, "tile": list(g.place.at(5, 0)), "primary": True}}; g.vehicles = lambda: list(g.veh.values())
        with self.assertRaises(Halt) as h: front.build(g, Crew(), job)
        self.assertEqual((h.exception.status, g.posts), ("waiting", [])); g.apply("track", {"track": g.place.track(0, 1)}, g.place.at(7, 0)); self.assertRaises(st.NoRoom, front.plan, g, g.info, 7, 0, 3, 12)

    def test_the_lanes_lose_what_the_points_take(self):
        g = Long(0); job = front.plan(g, g.info, 7, 0, 3, 12); lane = [[u, 0, 0, 0, 0] for u in range(20)]
        d = {"stations": [g.info, g.info | {"tile": [1, 1]}], "mainline": {"lanes": {"out": lane, "back": lane[::-1]}, "slots": [{"out": [10, 14], "back": [2, 6]}]}}
        f = config.DATA / "line_77.json"; f.write_text(json.dumps(d)); front.trim(job); d = json.loads(f.read_text())["mainline"]; f.unlink()
        self.assertEqual((d["lanes"]["out"][0][0], d["lanes"]["back"][-1][0], d["slots"]), (3, 3, [{"out": [7, 11], "back": [2, 6]}]))


if __name__ == "__main__": unittest.main()
