"""Tests for faults.py: the bot finds what is wrong by itself. No real game is contacted."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import test_strategy as base  # sets the settings for a throwaway data folder

import numpy as np

import builder
import faults
import planner
import renewal
import strategy
import world as worlds

STATION = {'id': 2, 'tile': [30, 20], 'w': 7, 'h': 2, 'cargo': [[7, 2000, 30]]}


def land(row=20, signal=()):
    """A straight single track along x, that ends at the station."""
    g = {k: np.zeros((60, 60), np.int64) for k in ('type', 'm1', 'm5')}; tiles = {}
    for x in range(5, 30): g['type'][row, x] = planner.RAIL << 4; g['m5'][row, x] = 1 | (64 if x in signal else 0); tiles[x, row] = 'track', 1
    return g, NS(tiles=tiles, depots=[])


class Spots(unittest.TestCase):
    def test_beside_plain_straight_track_near_the_station(self):
        g, net = land(); rows = faults.spots(g, net, STATION); self.assertTrue(rows)
        for t, back, rail, curves in rows:
            self.assertEqual((t[0] + int(planner.DX[back]), t[1] + int(planner.DY[back])), rail)     # the depot opens towards the track
            self.assertLessEqual(30 - t[0] + abs(t[1] - 20), 12 + 1); self.assertEqual(len(set(curves)), 2); self.assertTrue(all(2 <= k <= 5 for k in curves))

    def test_not_beside_signals_or_on_taken_land(self):
        g, net = land(signal=range(5, 30)); self.assertEqual(faults.spots(g, net, STATION), [])
        g, net = land(); g['type'][19], g['type'][21] = planner.HOUSE << 4, planner.WATER << 4; self.assertEqual(faults.spots(g, net, STATION), [])
        g, net = land(); every = {q[0] for q in faults.spots(g, net, STATION)}; self.assertEqual(faults.spots(g, net, STATION, shut=every), [])

    def test_turns_accepts_the_new_depot(self):
        g, net = land(); t = faults.spots(g, net, STATION)[0][0]; q = {'id': 1, 'stations': [1, 2]}
        self.assertIsNone(renewal.turns([q], {1: (5, 5)}, [(5, 5)], [STATION])); self.assertEqual(renewal.turns([q], {1: (5, 5)}, [(5, 5), t], [STATION]), [(q, t)])


class Find(unittest.TestCase):
    def look(self, lines, trains=(), made=100):
        w = NS(trains=list(trains), stations=[STATION], industries=[{'id': 9, 'name': 'Sawmill', 'platform': False, 'produces': [(7, made, 0)]}], cargos={7: {'name': 'Goods', 'town': False}})
        return faults.find(w, {'lines': lines}, {})

    LINE = {'id': 1, 'a': 'Sawmill', 'b': 'Town', 'state': 'running', 'stations': [2, 3], 'src': 9, 'cargo': 7}
    def test_goods_that_nobody_collects(self):
        self.assertIn('left 9 7', self.look([])); self.assertIn('left 9 7', self.look([self.LINE]))          # a line without trains collects nothing
        self.assertNotIn('left 9 7', self.look([self.LINE], [{'stops': [2, 3]}])); self.assertEqual(self.look([], made=0), {})

    def test_bad_rating_and_trains_of_a_dead_line(self):
        got = self.look([self.LINE | {'trouble': 'Town does not accept Goods any more'}], [{'stops': [2, 3]}]); self.assertEqual(set(got), {'trouble 1', 'rating 1'})

    def test_an_empty_line_keeps_no_other_away(self):
        q = self.LINE; self.assertEqual(worlds.stranded([q]), set()); self.assertEqual(worlds.stranded([q | {'empty': True}]), {(9, 7)})
        self.assertEqual(worlds.stranded([q | {'empty': True}, q | {'id': 2}]), set())


class Lay(unittest.TestCase):
    def test_a_depot_that_lies_there_is_ready(self):
        """The game allows the same depot once more, for nothing."""
        built = []; c = NS(cmd=lambda name, args, test=True: {'ok': True, 'cost': 0 if built else 600}); b = NS(_post=lambda q: built.append(q) or {'ok': True}, _sleep=lambda s: self.fail('it waits for what is there'))
        self.assertIsNone(faults._lay(c, b, 'depot', {'tile': [1, 1]})); self.assertEqual(len(built), 1)


class Month(unittest.TestCase):
    def test_once_a_month_and_each_fault_is_told_once(self):
        faults.STATE.unlink(missing_ok=True); s = {'year': 2100, 'month': 1, 'map': [60, 60]}; told = []; now = {'a': 'one', 'b': 'two'}
        with mock.patch.object(faults, 'World', lambda c: None), mock.patch.object(strategy, 'renews', lambda s: False), mock.patch.object(faults, 'find', lambda *a: dict(now)), mock.patch.object(faults.w, 'log', lambda *a: told.append(' '.join(map(str, a)))):
            c = NS(status=lambda: s); self.assertTrue(faults.step(c, {})); self.assertFalse(faults.step(c, {})); self.assertEqual(sorted(told), ['fault: one', 'fault: two'])
            s['month'] = 2; now.pop('a'); faults.step(c, {}); self.assertEqual(told[2:], ['fault solved: one']); self.assertEqual(faults.load()['list']['b']['since'], [2100, 1])
        faults.STATE.unlink()


if __name__ == '__main__': unittest.main()
