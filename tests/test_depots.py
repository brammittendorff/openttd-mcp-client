"""Tests for depots.py: a depot on a side track beside each main track, where no train ever blocks the line. No game needed."""
import json
import unittest
from types import SimpleNamespace
from unittest import mock

import test_stations as base  # sets the settings for a throwaway data folder
import builder
import config
import depots
import planner
import stations
import strategy

OUT = [[x, 80, 2, 2, 0] for x in range(12, 148)]
BACK = [[x, 81, 0, 0, 0] for x in range(147, 11, -1)]


class Depots(unittest.TestCase):
    def setUp(self):
        for f in config.DATA.glob("*.json"): f.unlink()
        self.game = base.Yard(at=(140, 20))
        for x, y, d, e, _ in OUT + BACK: self.game.apply("track", {"track": int(planner.TRACK[d, e])}, (x, y))
        plan = {"railtype": 0, "steps": [], "stations": [], "mainline": {"train_length": 7, "lanes": {"out": OUT, "back": BACK}, "slots": [], "built": ["out", "back"]}}
        (config.DATA / "line_1.json").write_text(json.dumps(plan)); self.state = {"lines": [{"id": 1, "state": "running", "double": True, "a": "Mine", "b": "Plant", "stations": [6, 7]}]}
        self.world = SimpleNamespace(spendable=10 ** 8, reserve=0, renewing=set(), status=self.game.status(), trains=[])

    def go(self):
        with mock.patch.object(strategy, "crew", lambda c, *a: base.crew(c)), mock.patch.object(strategy, "day_of", lambda s: 1000), mock.patch.object(strategy, "trains_of", lambda *a: []): return depots.step(self.game, self.world, self.state)

    def reach(self, t, d):
        land = stations.Land(self.game, SimpleNamespace(x=80, y=80, length=0), 75); return stations.reached(land, t, d)

    def test_one_beside_each_track_opposite_each_other(self):
        self.assertEqual(self.go(), 1); (a, b), = depots.load()["done"]["1"]; self.assertEqual((a[1], b[1]), (78, 83)); self.assertLessEqual(abs(a[0] - b[0]), 2)
        for t, side, y, d in ((a, 1, 79, 2), (b, 3, 82, 0)):
            r = self.game.row(*t); self.assertEqual((r[0] >> 4, r[6] >> 6, r[6] & 3), (planner.RAIL, 3, side))
            row = [x for x in range(12, 148) if self.game.row(x, y)[0] >> 4 == planner.RAIL]; self.assertEqual(len(row), 19)  # a whole train before the depot and one behind it
            signals = [x for x in row if self.game.row(x, y)[6] >> 6 == 1]; self.assertEqual(len(signals), 2)
            for x in signals: self.assertEqual(self.game.row(x, y)[4] >> 4 & builder.SIGNAL_MASK[0], builder.SIGNAL_BIT[0, d])
        for x in range(12, 148): self.assertTrue(self.game.row(x, 80)[6] & 1 and self.game.row(x, 81)[6] & 1)  # the main tracks go straight on

    def test_a_train_gets_in_and_out_and_never_onto_the_wrong_track(self):
        self.go(); (a, b), = depots.load()["done"]["1"]
        for t, start, d, end, out in ((a, (12, 80), 2, (147, 80), (a[0], 79, 1)), (b, (147, 81), 0, (12, 81), (b[0], 82, 3))):
            way = self.reach(start, d); self.assertIn(((t[0], out[1]), d, (out[2] + 2) % 4), way)          # from the line into the depot
            self.assertIn((end, d, d), way); self.assertIn((end, d, d), self.reach(out[:2], out[2]))      # and from the depot back onto the line
            self.assertFalse([q for q in way if q[0][1] == (81 if start[1] == 80 else 80)])

    def test_in_the_middle_and_longer_for_longer_trains(self):
        f = config.DATA / "line_1.json"; plan = json.loads(f.read_text()); plan["stations"] = [{"length": 12}, {"length": 15}]; f.write_text(json.dumps(plan)); self.assertEqual(self.go(), 1)
        (a, b), = depots.load()["done"]["1"]; self.assertLessEqual(abs(a[0] - 80), 2); self.assertEqual(sum(self.game.row(x, 79)[0] >> 4 == planner.RAIL for x in range(12, 148)), 29)

    def test_a_few_places_a_month_and_never_the_same_one_twice(self):
        with mock.patch.object(depots, "EVERY", 45): self.assertEqual(self.go(), 3); self.assertEqual(len({tuple(p[0]) for p in depots.load()["done"]["1"]}), 3); self.assertEqual(self.go(), 0)

    def test_around_a_hillside_and_bends_where_nothing_straight_fits(self):
        for x in range(12, 148): self.game.row(x, 79)[8] = self.game.row(x, 79)[8]  # the same land, but every straight place is refused
        with mock.patch.object(depots, "place", lambda *a: None): self.assertEqual(self.go(), 1)
        (a, b), = depots.load()["done"]["1"]
        for t, start, d, end in ((a, (12, 80), 2, (147, 80)), (b, (147, 81), 0, (12, 81))):
            r = self.game.row(*t); self.assertEqual((r[0] >> 4, r[6] >> 6), (planner.RAIL, 3)); way = self.reach(start, d); self.assertIn((end, d, d), way)
            face = r[6] & 3; out = depots.go(t, face); self.assertIn((out, d, (face + 2) % 4), way); self.assertIn((end, d, d), self.reach(out, face))  # into the depot, and back onto the line
        for x in range(12, 148): self.assertTrue(self.game.row(x, 80)[6] & 1 and self.game.row(x, 81)[6] & 1)

    def test_not_without_money_and_not_on_taken_land(self):
        self.world.spendable = 1000; self.assertEqual(self.go(), 0); self.assertFalse(depots.load()["done"])


if __name__ == "__main__":
    unittest.main()
