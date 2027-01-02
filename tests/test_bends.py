"""Tests for bends.py: short corners of a line that runs are laid again, half a train long. No game needed."""
import json
import unittest
from unittest import mock

import test_stations as base  # sets the settings for a throwaway data folder
import bends
import config
import planner
import tracks
from types import SimpleNamespace

T = lambda x, y, d, e: {"kind": "track", "tile": (x, y), "track": int(planner.TRACK[d, e]), "d": d, "e": e, "span": 0}
OUT = [T(x, 80, 2, 2) for x in range(30, 80)] + [T(80, 80, 2, 1)] + [T(80, y, 1, 1) for y in range(81, 131)]
BACK = [T(79, y, 3, 3) for y in range(130, 81, -1)] + [T(79, 81, 3, 0)] + [T(x, 81, 0, 0) for x in range(78, 29, -1)]


class Bends(unittest.TestCase):
    def setUp(self):
        for f in config.DATA.glob("*.json"): f.unlink()
        self.game = base.Yard(at=(140, 20)); self.trains = []
        for p in OUT + BACK: self.game.apply("track", {"track": p["track"]}, p["tile"])
        self.game.vehicles = lambda: self.trains
        self.world = SimpleNamespace(spendable=10 ** 6, reserve=0)
        lanes = {"out": list(map(bends.row, OUT)), "back": list(map(bends.row, BACK))}; slot = {"out": [75, 82], "back": [10, 17], "dir": 1}
        steps = [planner._track(p["tile"], p["track"], 0, n) for n, l in (("out", OUT), ("back", BACK)) for p in l]
        (config.DATA / "line_1.json").write_text(json.dumps({"railtype": 0, "steps": steps, "mainline": {"lanes": lanes, "slots": [slot]}})); (config.DATA / "mainline_1.json").write_text(json.dumps({"lanes": lanes, "slots": [slot]}))

    def lane(self, name): return [{"kind": "track", "tile": (x, y), "track": int(planner.TRACK[d, e]), "d": d, "e": e, "span": 0} for x, y, d, e, _ in json.loads((config.DATA / "mainline_1.json").read_text())["lanes"][name]]

    def relay(self, name):
        P, mate = self.lane(name), self.lane("back" if name == "out" else "out"); grid = planner.grid_from_bridge(self.game._exchange, (160, 160)); kind, free, over = planner.masks(grid)
        (first, last), = bends.spots(P, 14, 200); got = bends.stretch(grid, kind, free, over, P, mate, first, last, 14, 200)
        if not got: return None
        i, j, new = got; m = bends.load(); m["open"] = bends.job_of(grid, {"id": 1}, name, P, i, j, new, 0, 7, None); bends.save(m); return m["open"]

    def go(self):
        with mock.patch.object(bends, "crew", lambda c, *a: base.crew(c)): return bends.go_on(self.game, self.world)

    def through(self, P):
        """Every piece of the lane lies on the map, and each one leads to the next."""
        for p in P: self.assertTrue(self.game.row(*p["tile"])[6] >> p["track"] & 1, p)
        for p, n in zip(P, P[1:]): self.assertEqual((planner.step(p["tile"], p["e"]), p["e"]), (tuple(n["tile"]), n["d"]))

    def test_both_lanes_get_corners_of_half_a_train(self):
        self.assertIsNone(self.relay("out"))  # the corner of the inner lane lies in its way, and a bridge over it is no answer
        for name in ("back", "out"):
            self.assertIsNotNone(self.relay(name), name); self.assertTrue(self.go()); P = self.lane(name); self.through(P)
            runs = [p["d"] != p["e"] for p in P]; self.assertGreaterEqual(sum(runs), 7); self.assertEqual(bends.spots(P, 14, 190), [])
        want = {(p["tile"], p["track"]) for n in ("out", "back") for p in self.lane(n)}; box = [(x, y) for x in range(40, 100) for y in range(60, 120)]
        self.assertEqual({(t, k) for t in box if self.game.row(*t)[0] >> 4 == 1 for k in range(6) if self.game.row(*t)[6] >> k & 1}, {q for q in want if q[0] in set(box)})  # nothing of the old corners is left
        plan = json.loads((config.DATA / "line_1.json").read_text()); self.assertEqual({(tuple(s["args"]["tile"]), s["args"]["track"]) for s in plan["steps"] if s["name"] == "track"}, want)

    def test_the_old_way_stays_while_a_train_is_on_it(self):
        job = self.relay("back"); inside = job["old"][5][:2]; self.trains = [{"id": 1, "tile": inside}]
        with mock.patch.object(bends, "LAST", .2): self.assertFalse(self.go())
        self.assertTrue(bends.load()["cut"] if "cut" in bends.load() else bends.load()["open"]["cut"])
        for x, y, d, e, _ in job["old"][1:]: self.assertTrue(self.game.row(x, y)[6] >> int(planner.TRACK[d, e]) & 1)
        self.trains = []; self.assertTrue(self.go()); self.through(self.lane("back"))

    def test_a_branch_or_a_signal_is_never_torn_away(self):
        self.game.apply("track", {"track": int(planner.TRACK[1, 0])}, (79, 83)); self.assertIsNone(self.relay("back"))


class Ring(unittest.TestCase):
    """The way around a station that was built with corners of one tile."""
    def built(self, exit, lo, hi, rows, length=7):
        for f in config.DATA.glob("*.json"): f.unlink()
        st = bends.stations; game = base.Yard(exit); stages = [rows] if rows == list(range(lo, hi + 1)) else [rows, list(range(lo, hi + 1))]
        job = st.plan_stage(game, game.plan, 1, base.shape(lo, hi, length, stages), 0); st.build_stage(base.crew(game), game.plan, job); game.trains = []; game.vehicles = lambda: game.trains
        return game, job["after"]

    def test_the_old_way_goes_and_every_train_still_gets_out(self):
        st = bends.stations
        for exit in range(4):
            for lo, hi, rows in ((0, 1, [0, 1]), (-1, 2, [-1, 0, 1, 2]), (0, 3, [0, 1]), (-2, 1, [0, 1])):
                with self.subTest(exit=exit, rows=(lo, hi, rows)):
                    game, info = self.built(exit, lo, hi, rows); self.assertEqual(st.cut_off(game, info), []); job = bends.ring(game, info, 7, 0, "station_b"); m = bends.load(); m["open"] = job; bends.save(m)
                    place = st.Place(job["after"]); real = game.apply; seen = []
                    def look():
                        for v in rows: self.assertTrue(base.can_leave(game, place, v), v); seen.append(v)
                    game.apply = lambda *a: (real(*a), look() if a[0] != "remove_track" or len(seen) > 0 else None)
                    with mock.patch.object(bends, "crew", lambda c, *a: base.crew(c)): self.assertTrue(bends.go_on(game, SimpleNamespace(spendable=10 ** 6, reserve=0)))
                    self.assertEqual(st.cut_off(game, job["after"]), []); self.assertEqual(job["after"]["wide"][0], st.WIDE); self.assertEqual(base.rows_reached(game, place, rows), set(rows))
                    want = {(place.at(*q[0]), place.track(q[1], q[2])) for p in st.pieces_wide(info["length"], rows, job["after"]["high"], *job["after"]["wide"]).values() for q in p} | {(place.at(*q[0]), place.track(q[1], q[2])) for q in st.THROAT if (q[0], q[1], q[2]) not in st.OLD_WAY}
                    have = {((x, y), k) for x in range(40, 130) for y in range(40, 130) if game.row(x, y)[0] >> 4 == 1 and game.row(x, y)[6] >> 6 < 2 for k in range(6) if game.row(x, y)[6] >> k & 1}
                    self.assertFalse({q for q in have - want if q[0] in set(map(tuple, job["inside"]))}); self.assertFalse(want - have)


if __name__ == "__main__":
    unittest.main()
