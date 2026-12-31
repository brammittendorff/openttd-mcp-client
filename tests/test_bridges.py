"""Tests for bridges.py: old, slow bridges make way for the fastest kind. No real game is contacted."""
import unittest
from types import SimpleNamespace
from unittest import mock

import test_strategy as base  # sets the settings for a throwaway data folder

import numpy as np

import bridges
import builder
import strategy

KINDS = [[4, 96, 3, 99, 185], [7, 240, 3, 9, 248], [12, 608, 2, 99, 510], [9, 256, 0, 2, 240], [13, 608, 2, 99, 600]]
ME = 3


def land(*spans, owner=ME, what=0x80):
    """Bridges along x: (x, y, tiles in between)."""
    g = {k: np.zeros((40, 40), np.int64) for k in ('type', 'm1', 'm5')}
    for x, y, n in spans:
        for i, d in ((x, 2), (x + n + 1, 0)): g['type'][y, i], g['m1'][y, i], g['m5'][y, i] = builder.TILE_BRIDGE << 4, owner, what | d
    return g


class Game:
    """Knows which kind lies where, like the game itself."""
    def __init__(self, grid, kind=4): self.grid, self.lies, self.month, self.refuse, self.built = grid, {}, 1, set(), []; self.kind = kind
    def status(self): return {'year': 2150, 'month': self.month, 'company': ME, 'map': [40, 40], 'paused': False}
    def _exchange(self, r): raise AssertionError
    def call(self, op, **kw): return {'types': [[1, 3] for _ in kw['list']]}
    def cmd(self, name, args, test=True):
        t = tuple(args['tile']); assert name == 'bridge' and args['railtype'] == 3
        if t in self.refuse: return {'ok': False, 'error': 'bridge is too low for the terrain'}
        if self.lies.get(t, self.kind) == args['bridge']: return {'ok': False, 'error': 'already built'}
        if not test: self.lies[t] = args['bridge']; self.built.append(t)
        return {'ok': True, 'cost': 1000}


class Crew:
    def __init__(self, c, budget, reserve): self.c, self.spent, self.budget = c, 0, budget
    def _post(self, cmd):
        r = self.c.cmd(cmd['name'], cmd['args'], test=True)
        if r['ok']: self.spent += r['cost']; self.c.cmd(cmd['name'], cmd['args'], test=False)
        return r
    def _sleep(self, s): pass


class Bridges(unittest.TestCase):
    def setUp(self):
        bridges.STATE.unlink(missing_ok=True); self.rich, self.day = True, 1000; import renewal
        for p in (mock.patch.object(bridges, 'World', lambda c: SimpleNamespace(bridges=KINDS, spendable=10 ** 9, reserve=0)), mock.patch.object(bridges.planner, 'grid_from_bridge', lambda e, size: self.game.grid),
                  mock.patch.object(strategy, 'swims', lambda w: self.rich), mock.patch.object(strategy, 'flush', lambda w: self.rich), mock.patch.object(strategy, 'day_of', lambda s: self.day),
                  mock.patch.object(renewal, '_crew', Crew)): p.start(); self.addCleanup(p.stop)

    def look(self, game): self.game = game; return bridges.step(game, {})

    def test_each_bridge_is_found_once_with_its_length(self):
        self.assertEqual(bridges.ours(land((5, 4, 6), (20, 8, 0)), ME), [((5, 4), (12, 4), 6), ((20, 8), (21, 8), 0)])
        self.assertEqual(bridges.ours(land((5, 4, 6), owner=1), ME), [])      # another company's
        self.assertEqual(bridges.ours(land((5, 4, 6), what=0), ME), [])       # a tunnel
        self.assertEqual(bridges.ours(land((5, 4, 6), what=0x84), ME), [])    # a road bridge

    def test_the_fastest_kind_that_fits_and_of_equal_ones_the_cheapest(self):
        self.assertEqual(bridges.best(6, KINDS)[0], 12); self.assertEqual(bridges.best(0, KINDS)[0], 9); self.assertIsNone(bridges.best(0, KINDS[:3]))

    def test_slow_bridges_are_replaced_once(self):
        g = Game(land((5, 4, 6), (20, 8, 0))); self.assertTrue(self.look(g)); self.assertEqual(g.lies, {(5, 4): 12, (20, 8): 9})
        g.month = 2; self.assertFalse(self.look(g)); self.assertEqual(len(g.built), 2)

    def test_nothing_without_idle_money(self):
        self.rich = False; g = Game(land((5, 4, 6))); self.assertFalse(self.look(g)); self.assertEqual(g.built, [])

    def test_what_lies_there_already_or_is_refused_costs_nothing(self):
        g = Game(land((5, 4, 6), (20, 8, 4)), kind=12); g.refuse = {(20, 8)}; self.assertFalse(self.look(g)); self.assertEqual(g.built, [])
        g.refuse, g.kind, g.month = set(), 4, 2; self.assertFalse(self.look(g))       # a refusal is not asked again every month
        self.day += bridges.AGAIN; g.month = 3; self.assertTrue(self.look(g)); self.assertEqual(g.built, [(20, 8)])

    def test_many_bridges_are_spread_over_rounds(self):
        with mock.patch.object(bridges, 'ATONCE', 2):
            g = Game(land((1, 1, 3), (1, 3, 3), (1, 5, 3))); self.look(g); self.assertEqual(len(g.built), 2); self.look(g); self.assertEqual(len(g.built), 3)


if __name__ == '__main__': unittest.main()
