"""Tests for signals.py: close signals along a whole line, and never where a waiting train blocks a junction. No game needed."""
import json
import unittest
from types import SimpleNamespace
from unittest import mock

import test_stations as base  # sets the settings for a throwaway data folder
import config
import planner
import signals
import strategy

OUT = [[x, 80, 2, 2, 0] for x in range(20, 120)]
BACK = [[x, 81, 0, 0, 0] for x in range(119, 19, -1)]


class Signals(unittest.TestCase):
    def setUp(self):
        for f in config.DATA.glob("*.json"): f.unlink()
        self.game = base.Yard(at=(140, 20)); self.slot = {"out": [60, 67], "back": [32, 39], "dir": 1}
        for x, y, d, e, _ in OUT + BACK: self.game.apply("track", {"track": int(planner.TRACK[d, e])}, (x, y))
        self.game.apply("track", {"track": int(planner.TRACK[2, 1])}, (50, 80))  # a branch joins the lane out here
        plan = {"railtype": 0, "steps": [], "stations": [], "mainline": {"train_length": 7, "lanes": {"out": OUT, "back": BACK}, "slots": [self.slot], "built": ["out", "back"]}}
        (config.DATA / "line_1.json").write_text(json.dumps(plan)); self.state = {"lines": [{"id": 1, "state": "running", "double": True, "a": "Mine", "b": "Plant", "stations": [6, 7]}]}
        self.world = SimpleNamespace(spendable=10 ** 8, reserve=0, renewing=set(), status=self.game.status(), trains=[])

    def go(self):
        with mock.patch.object(strategy, "crew", lambda c, *a: base.crew(c)), mock.patch.object(strategy, "day_of", lambda s: 1000), mock.patch.object(strategy, "trains_of", lambda *a: []): return signals.step(self.game, self.world, self.state)

    def standing(self, y): return sorted(x for x in range(20, 120) if self.game.row(x, y)[0] >> 4 == 1 and self.game.row(x, y)[6] >> 6 == 1)

    def test_every_second_tile_but_not_behind_a_junction(self):
        self.assertGreater(self.go(), 50); out, back = self.standing(80), self.standing(81)
        self.assertFalse([x for x in out if 50 <= x < 58], out)        # a train that waits there would stand on the branch
        self.assertTrue([x for x in out if 46 <= x < 50], out)         # but it does wait before it
        self.assertFalse([x for x in out if 80 <= x <= 95], out)       # room for a branch that may come, and a train behind it
        self.assertEqual({b - a for a, b in zip(out, out[1:]) if b < 48}, {2}); self.assertTrue(back)
        self.assertEqual(self.go(), 0)

    def test_not_while_the_money_is_short(self):
        self.world.spendable = 1000; self.assertEqual(self.go(), 0); self.assertEqual(self.standing(80), [])

    def test_bridges_are_the_longest_gap(self):
        lane = [[1, 1, 2, 2, 0], [2, 1, 2, 2, 20], [24, 1, 2, 2, 18], [44, 1, 2, 2, 0]]
        self.assertEqual(signals.gap(lane, {(1, 1), (44, 1)}), (43, (44, 1)))


if __name__ == "__main__":
    unittest.main()
