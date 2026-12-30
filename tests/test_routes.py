"""Tests for routes.py: a small map with a main line, a branch that joins it, and depots."""
import sys, unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'trainbot'))
import routes  # noqa: E402

X, RIGHT = 0, 5  # track along x; the corner piece of the north-east and south-east edges


def land():
    """Row 5: station 1 (x 2-3) - main track - station 2 (x 20-21). A branch leaves the main track at (10, 5) with a corner piece, so it is joined for
    trains towards station 1 only. It comes from a stub in the south, with a depot at (10, 8)."""
    g = {k: np.zeros((12, 24), np.int64) for k in ('type', 'm1', 'm2', 'm3', 'm5', 'z')}
    def put(x, y, kind, m5, m2=0): g['type'][y, x], g['m5'][y, x], g['m2'][y, x] = kind << 4, m5, m2
    for x in range(4, 20): put(x, 5, 1, 1 << X)
    for x, s in ((2, 1), (3, 1), (20, 2), (21, 2)): put(x, 5, 5, 0, s)
    g['m5'][5, 10] |= 1 << RIGHT
    for y in (6, 7): put(10, y, 1, 1 << 1)
    put(10, 8, 1, 3 << 6 | 3)      # a depot that opens to the north-west, towards (10, 7)
    return routes.Land(g, 0, [{'id': 1, 'tile': [2, 5], 'w': 2, 'h': 1}, {'id': 2, 'tile': [20, 5], 'w': 2, 'h': 1}])


class Routes(unittest.TestCase):
    def test_a_depot_on_a_branch_reaches_one_end_only(self): self.assertEqual(land().from_depot((10, 8)), {1})
    def test_no_depot_no_way(self): self.assertEqual(land().from_depot((12, 5)), set())
    def test_a_lost_train_turns_where_the_track_ends(self): self.assertEqual(land().around((10, 7)), {1, 2})

    def test_nearest_depot_depends_on_the_way_it_drives(self):
        # The branch can only be entered by a train that comes from station 1.
        self.assertEqual(land().nearest_depot([(6, 5), (5, 5)]), (10, 8)); self.assertIsNone(land().nearest_depot([(14, 5), (15, 5)]))

    def test_the_other_end_when_the_wanted_one_is_out_of_reach(self):
        v = {'order': 2, 'orders': 3, 'stops': [1, 2]}
        self.assertEqual([routes.onward(v, e) for e in ({1, 2}, {1}, {2}, set())], [2, 0, 2, None]); self.assertEqual(routes.onward(v, {1, 2}, 0), 0); self.assertEqual(routes.onward(v | {'order': 1}, {2}), 2)


if __name__ == '__main__': unittest.main()
