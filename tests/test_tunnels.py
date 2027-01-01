"""Tunnels in both route planners: under whatever stands on a hill, only where the game allows one, and both lanes beside each other."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "trainbot"))
import planner
import tracks

SIDE = (12, 6, 3, 9)


def land(size=70, hill=(30, 34), top=planner.HOUSE, turned=False, far=None):
    """Flat land with a ridge from edge to edge; on top of it stands a row of something that cannot be crossed."""
    g = {k: np.zeros((size, size), np.int64) for k in planner.NAMES[:7]}; g["height"][:] = 1; a, b = hill
    g["height"][:, a:b] = 2; g["type"][:, a + 1] = top << 4
    if top == planner.WATER: g["m5"][:, a + 1] = 0x10  # not plain water, so no bridge either
    if far is not None: g["height"][:, b:] = far
    if turned: g = {k: v.T.copy() for k, v in g.items()}
    return planner._derive(g)


def checked(case, grid, p):
    """The rules of CmdBuildTunnel: an evenly rising tile, on to the first tile as low as that, which must fall evenly, and both must be free."""
    (x, y), (u, v), d = p["tile"], p["end"], p["d"]; dx, dy = int(planner.DX[d]), int(planner.DY[d]); _, free, _ = planner.masks(grid)
    case.assertEqual(grid["slope"][y, x], SIDE[d]); case.assertEqual(grid["slope"][v, u], SIDE[(d + 2) % 4]); case.assertTrue(free[y, x] and free[v, u]); n = 1
    while grid["z"][y + dy * n, x + dx * n] != grid["z"][y, x]: n += 1
    case.assertEqual((x + dx * n, y + dy * n), (u, v)); case.assertEqual(p["span"], n - 1)


class Tunnels(unittest.TestCase):
    def line(self, grid, start, sd, goal):
        return planner.find_line(grid, *planner.masks(grid), start, sd, goal, sd)

    def test_under_houses_rails_and_water_on_a_hill(self):
        for top in (planner.HOUSE, planner.STATION, planner.WATER):
            for turned in (False, True):
                grid = land(top=top, turned=turned); flip = (lambda t: t[::-1]) if turned else (lambda t: t)
                for a, b, d in (((10, 35), (55, 35), 2), ((55, 35), (10, 35), 0)):
                    d = {2: 1, 0: 3}[d] if turned else d; got = self.line(grid, flip(a), d, flip(b))
                    self.assertTrue(got, (top, turned, d)); dug = [p for p in got if p["kind"] == "tunnel"]; self.assertEqual(len(dug), 1); checked(self, grid, dug[0])
                    s = planner._line_steps(got, 0, "out"); t = next(q for q in s if q["name"] == "tunnel"); self.assertEqual(t["args"], {"tile": list(dug[0]["tile"]), "end": list(dug[0]["end"]), "railtype": 0})

    def test_none_where_the_land_does_not_come_down_again(self):
        self.assertIsNone(self.line(land(far=2), (10, 35), 2, (55, 35))); self.assertIsNone(self.line(land(hill=(25, 25 + planner.DEEP + 3)), (10, 35), 2, (60, 35)))

    def test_open_flat_land_gets_none(self):
        g = land(hill=(30, 30), top=planner.CLEAR); self.assertFalse([p for p in self.line(g, (10, 35), 2, (55, 35)) if p["kind"] != "track"])

    def test_the_planner_of_branches_digs_too(self):
        grid = land(); grid["m1"][:] = 99; net = tracks.Net(grid, 1)
        got = net.find([(10, 35, 2, 1, 0, "a")], {(55, 35, 2, 1): (0, "b")}, 30)
        self.assertTrue(got); dug = [p for p in got[0] if p["kind"] == "tunnel"]; self.assertEqual(len(dug), 1); checked(self, grid, dug[0])


if __name__ == "__main__":
    unittest.main()
