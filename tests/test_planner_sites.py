"""Station sites on poor land: foundations, little room in front, and the test that a site must pass. No game needed: python tests/test_planner_sites.py"""
import sys, unittest
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'trainbot'))
import planner  # noqa: E402

TOWN = 30, 30


def land(height):
    """Empty land with these corner heights and one house in the middle."""
    g = {k: np.zeros(height.shape, np.int64) for k in planner.NAMES[:7]}; g['height'] = height; planner._derive(g)
    kind, free, _ = planner.masks(g); kind = kind.copy(); kind[TOWN[1], TOWN[0]] = planner.HOUSE; free[TOWN[1], TOWN[0]] = False
    return g, kind, free


def sites(g, kind, free, **k): return planner.find_sites(g, free, kind, TOWN, 4, (55, 30), 20, 50, **k)


class Sites(unittest.TestCase):
    def test_flat_land_gives_the_same_with_and_without_foundations(self):
        world = land(np.ones((60, 60), np.int64)); key = lambda s: (s.x, s.y, s.d)
        self.assertTrue(sites(*world)); self.assertEqual(list(map(key, sites(*world))), list(map(key, sites(*world, slopes=True))))

    def test_foundations_open_rough_land_and_everything_is_level_then(self):
        rough = np.ones((60, 60), np.int64); rng = np.random.default_rng(4); rough[rng.random(rough.shape) < .08] = 0
        g, kind, free = land(rough); found = sites(g, kind, free, slopes=True); self.assertGreater(len(found), len(sites(g, kind, free)))
        top = g['z'] + (g['slope'] > 0)
        for s in found:
            self.assertEqual({int(top[y, x]) for x, y in s.footprint()}, {int(top[s.at(0, 0)[::-1]])})
            for (u, v), good in planner.level_with(s.d, 4).items(): self.assertTrue(good[g['slope'][s.at(u, v)[::-1]]])
            for v in (0, 1): self.assertEqual(g['slope'][s.at(10, v)[::-1]], 0)  # the open line starts on the ground

    def test_a_ramp_along_the_track_is_not_level(self):
        for d in range(4):
            table = planner.level_with(d, 4); along, across = planner.EDGE[d], planner.EDGE[(d + 1) % 4]
            self.assertFalse(table[4, 0][along]); self.assertTrue(table[4, 0][across]); self.assertFalse(table[0, 0][along]); self.assertTrue(table[0, 0][across]); self.assertFalse(table[0, 0][16 | across])

    def test_a_site_that_does_not_fit_does_not_hide_its_neighbour(self):
        world = land(np.ones((60, 60), np.int64)); first = sites(*world)[0]
        found = sites(*world, fit=lambda s: (s.x, s.y, s.d) != (first.x, first.y, first.d))
        self.assertTrue(any(s.d == first.d and 0 < abs(s.x - first.x) + abs(s.y - first.y) <= 5 for s in found))


if __name__ == '__main__': unittest.main()
