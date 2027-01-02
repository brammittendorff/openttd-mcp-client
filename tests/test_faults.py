"""Tests for faults.py: the bot finds what is wrong by itself. No real game is contacted."""
import json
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

    def test_a_moved_line_does_not_keep_its_source_when_the_successor_is_empty(self):
        old = self.LINE | {'id': 2, 'state': 'moved'}; self.assertEqual(worlds.stranded([old, self.LINE | {'empty': True}]), {(9, 7)})
        self.assertEqual(worlds.stranded([old, self.LINE]), set())

    def test_a_source_without_flat_land_for_its_branch_is_found(self):
        mine, mill = {'id': 9, 'name': 'Small Mine'}, {'id': 4, 'name': 'Mill'}; state = {'lines': [{'id': 7, 'dst': 4}]}
        refused = {'9,8,7': {'why': 'Small Mine - Mill: no free flat land for a station at the source'}, '9,8,6': {'why': 'x: no free flat land for a station at the source'}, '9,1,7': {'why': 'too far'}}
        with mock.patch.object(faults.gather, 'load', return_value={'refused': refused}): self.assertEqual(list(faults.branches(state, {9: mine, 4: mill})), [(mine, 8, mill)])


class Lay(unittest.TestCase):
    def test_a_depot_that_lies_there_is_ready(self):
        """The game allows the same depot once more, for nothing."""
        built = []; c = NS(cmd=lambda name, args, test=True: {'ok': True, 'cost': 0 if built else 600}); b = NS(_post=lambda q: built.append(q) or {'ok': True}, _sleep=lambda s: self.fail('it waits for what is there'))
        self.assertIsNone(faults._lay(c, b, 'depot', {'tile': [1, 1]})); self.assertEqual(len(built), 1)


class Land(unittest.TestCase):
    """A little map with real corner heights. Levelling sets corners, as the game does."""
    def setUp(self):
        self.h = np.full((70, 70), 5); self.h[:, 34:] = 6; self.kind = np.zeros((70, 70), np.int64); self.kind[30:33, 30:33] = 8
    def grid(self): g = {'type': self.kind << 4, 'height': self.h.copy(), 'm2': np.zeros((70, 70), np.int64), 'm5': np.zeros((70, 70), np.int64)}; return planner._derive(g)
    PLACE = {'id': 4, 'name': 'Mine', 'tile': [30, 30], 'w': 3, 'h': 3}

    def game(self):
        def tiles(x, y, w, h): g = self.grid(); return [[int(g['type'][j, i]), int(self.h[j, i]), 0, 0, 0, 0, 0, int(g['slope'][j, i]), int(g['z'][j, i])] for j in range(y, y + h) for i in range(x, x + w)]
        def post(cmd):
            (a, b), (i, j) = cmd['args']['tile'], cmd['args']['end']; self.h[min(b, j):max(b, j) + 1, min(a, i):max(a, i) + 1] = self.h[b, a]; return {'ok': True}
        return NS(tiles=tiles, test_many=lambda cmds: [{'ok': True, 'cost': 10} for _ in cmds]), NS(_post=post, _wait=lambda f: f(), spent=10)

    def test_uneven_land_becomes_a_site(self):
        c, b = self.game(); found = faults.uneven(self.grid(), self.PLACE, (60, 30), 7); self.assertTrue(found)
        s = found[0]; self.assertFalse(faults._flat(c, s.footprint())); self.assertTrue(faults.level(c, b, s)); self.assertTrue(faults._flat(c, s.footprint()))

    def test_not_where_it_is_steep_or_taken(self):
        self.kind[:] = np.where(self.kind == 8, 8, planner.HOUSE); self.assertEqual(faults.uneven(self.grid(), self.PLACE, (60, 30), 7), [])
        self.kind[:] = np.where(self.kind == 8, 8, 0); self.h = np.add.outer(np.arange(70), np.arange(70)); self.assertEqual(faults.uneven(self.grid(), self.PLACE, (60, 30), 7), [])

    def test_a_town_gets_its_platforms_outside_with_a_stop_inside(self):
        self.kind[24:39, 24:39] = np.where(self.kind[24:39, 24:39] == 8, 3, 3); self.kind[30, 31] = 0; town = {'id': 't4', 'name': 'Town', 'tile': [31, 31], 'w': 1, 'h': 1}
        self.assertEqual(faults.uneven(self.grid(), town, (60, 30), 7), []); found = faults.uneven(self.grid(), town, (60, 30), 7, [(31, 30)], 12); self.assertTrue(found)
        for s in found:
            at = [s.at(u, v) for u in range(7) for v in (0, 1)] + [(31, 30)]; xs, ys = zip(*at)
            self.assertLessEqual(max(max(xs) - min(xs), max(ys) - min(ys)) + 1, 12); self.assertFalse(any(self.kind[y, x] for x, y in s.footprint()))

    def test_the_largest_place_first_and_once(self):
        places = {4: self.PLACE, 5: self.PLACE | {'id': 5, 'name': 'Big Mine'}, 9: self.PLACE | {'id': 9, 'name': 'Plant'}}; plans = {(3, 1, 4, 9): (0, 'no flat free land for a 7-tile station at Mine'), (3, 1, 5, 9): (0, 'no flat free land for a 7-tile station at Big Mine'), (3, 1, 5, 4): (0, 'no route')}
        w = NS(status={'year': 2100, 'month': 1, 'day': 1}, places=lambda: places, routes=lambda: [(1, places[4], places[9], 300), (1, places[5], places[9], 900)], spendable=10 ** 9, reserve=0); m = {'tried': {}}; told = []
        with mock.patch.object(strategy, 'PLANS', plans), mock.patch.object(strategy, 'day_of', lambda s: 100), mock.patch.object(strategy, 'full_length', lambda w: 7), mock.patch.object(faults, 'save', lambda m: None), mock.patch.object(renewal, '_crew', lambda *a: NS(spent=10)), \
             mock.patch.object(faults, 'level', lambda *a: True), mock.patch.object(faults.w, 'log', told.append):
            self.assertTrue(faults.flatten(None, w, m, self.grid())); self.assertIn('Big Mine', told[0]); self.assertEqual(list(plans), [(3, 1, 4, 9)]); self.assertTrue(faults.flatten(None, w, m, self.grid())); self.assertFalse(faults.flatten(None, w, m, self.grid()))


class Room(unittest.TestCase):
    """The most trains of a branch grows only where the count shows that trains hardly wait."""
    def test_it_grows_in_steps_and_not_with_a_queue_or_a_jam(self):
        import jams, stations
        day, free = [1000], [True]; q = {'id': 5, 'a': 'Mine', 'b': 'Plant', 'state': 'running', 'stations': [1, 2], 'room': 8}; fleet = [{'id': i} for i in range(8)]; m = {'tried': {}}
        meter = lambda waited, days=200: {'meter': {'since': 0, 'seen': days * stations.DAY, 'arrived': 10, 'waited': waited * 10 * stations.DAY}}; notes = {'1': meter(0), '2': meter(5)}
        with mock.patch.object(stations, 'notes', lambda: notes), mock.patch.object(jams, 'load', lambda: {}), mock.patch.object(jams, 'advice', lambda *a: {'add_trains': free[0]}), mock.patch.object(strategy, 'trains_of', lambda w, q: fleet), \
             mock.patch.object(strategy, 'day_of', lambda s: day[0]), mock.patch.object(strategy, 'save', lambda s: None), mock.patch.object(faults, 'save', lambda m: None):
            cargo = [(1, 100, 50)]; q['cargo'] = 1; w_ = NS(status={}, stations=[{'id': 1, 'cargo': cargo}]); go = lambda: (faults.room({'lines': [q]}, w_, m), q['room'])[1]
            self.assertEqual(go(), 8); notes['2'] = meter(1, 90); self.assertEqual(go(), 8)  # a queue, then too short a count
            notes['2'] = meter(1); free[0] = False; self.assertEqual(go(), 8); free[0] = True; self.assertEqual(go(), 10); self.assertEqual(go(), 10)
            fleet += [{'id': 8}, {'id': 9}]; self.assertEqual(go(), 10); day[0] += faults.ROOM; self.assertEqual(go(), 12)
            day[0] += faults.ROOM; fleet += [{'id': 10}, {'id': 11}]; notes['2'] = meter(4); self.assertEqual(go(), 12)  # a queue and no heap
            cargo[0] = (1, 9000, 80); self.assertEqual(go(), 12); cargo[0] = (1, 9000, 43); self.assertEqual(go(), 16)
            self.assertEqual([strategy.allowed(9, 7, q), strategy.allowed(9, 7, {}), strategy.allowed(0, 7, {}), strategy.allowed(30, 20, q)], [16, 7, 1, 20])  # a new calculation does not take it away
            self.assertEqual(len(fleet), 12); fleet += [{'id': i} for i in range(12, 16)]; cargo[0] = (1, 100, 50); day[0] += faults.ROOM; notes['1'] = meter(9); notes['2'] = meter(1); self.assertEqual(go(), 16)  # trains wait at the source
            import ratings
            with mock.patch.object(ratings, 'notes', lambda: {'seen': {'1': {'days': 90, 'loading': .2, 'rating': 50}}}): self.assertEqual(go(), 21)  # mostly none stands there: it is no queue

    def test_a_larger_station_makes_room_at_once(self):
        import jams, stations
        size = [2]; q = {'id': 5, 'a': 'Mine', 'b': 'Plant', 'state': 'running', 'stations': [1, 2], 'room': 6, 'cargo': 1}; fleet = [{'id': i} for i in range(6)]; m = {'tried': {}}; w_ = NS(status={}, stations=[])
        with mock.patch.object(stations, 'notes', lambda: {}), mock.patch.object(stations, 'places', lambda s: {2: (None, 1, {'stations': [{}, {'platforms': size[0]}]})}), mock.patch.object(jams, 'load', lambda: {}), mock.patch.object(jams, 'advice', lambda *a: {'add_trains': True}), \
             mock.patch.object(strategy, 'trains_of', lambda w, q: fleet), mock.patch.object(strategy, 'day_of', lambda s: 1000), mock.patch.object(strategy, 'save', lambda s: None), mock.patch.object(faults, 'save', lambda m: kept.append(json.dumps(m))):
            go = lambda: (faults.room({'lines': [q]}, w_, json.loads(kept[-1])), q['room'])[1]; kept = [json.dumps(m)]  # every look reads its memory from the file again
            self.assertEqual(go(), 6); size[0] = 6; self.assertEqual(go(), 8); fleet += [{'id': 6}, {'id': 7}]; self.assertEqual(go(), 8)  # once for each time it grows


class End(unittest.TestCase):
    Q = {'id': 1, 'a': 'Farm', 'b': 'Factory', 'state': 'running', 'stations': [1, 2], 'per_train': [[2098, 5, -2000], [2099, 5, -2071]]}
    def test_only_what_earns_nothing_or_has_closed(self):
        w = NS(status={'year': 2100}); no = lambda **k: self.assertIsNone(faults.hopeless(self.Q | k, w))
        self.assertIn('two years', faults.hopeless(self.Q, w)); self.assertIn('closed', faults.hopeless(self.Q | {'per_train': [], 'trouble': 'Farm has closed'}, w))
        no(per_train=[[2099, 5, -2071]]); no(per_train=[[2098, 5, -2000], [2099, 5, 10]]); no(per_train=[[2090, 5, -1], [2091, 5, -1]]); no(hook='x'); no(trouble='Factory does not accept Grain any more', per_train=[])

    def test_trains_are_sold_in_the_depot_and_then_the_source_is_free(self):
        q = dict(self.Q); state = {'lines': [q]}; fleet = [{'id': i, 'primary': True, 'stops': [1, 2], 'crashed': False, 'stopped': i == 7, 'in_depot': i == 7, 'to_depot': False} for i in (7, 8)] + [{'id': 9, 'primary': True, 'stops': [1, 3], 'crashed': False, 'stopped': True, 'in_depot': True, 'to_depot': False}]
        sent = []; m = faults.load()
        def post(cmd):
            sent.append((cmd['name'], cmd['args']['vehicle']))
            if cmd['name'] == 'sell': fleet[:] = [v for v in fleet if v['id'] != cmd['args']['vehicle']]
            return {'ok': True}
        c = NS(vehicles=lambda: list(fleet)); w = NS(status={'year': 2100}, trains=fleet)
        with mock.patch.object(renewal, '_crew', lambda *a: NS(_post=post)), mock.patch.object(renewal, 'load', lambda: {'jobs': []}), mock.patch.object(strategy, 'save', lambda s: None):
            faults.end(c, state, m, w); self.assertEqual(sent, [('sell', 7), ('to_depot', 8)]); self.assertEqual(q['state'], 'ending')
            next(v for v in fleet if v['id'] == 8).update(stopped=True, in_depot=True); faults.end(c, state, m); faults.end(c, state, m)
        self.assertEqual(q['state'], 'given up'); self.assertEqual(m['ending'], {}); self.assertEqual([v['id'] for v in fleet], [9])  # the other line keeps its train
        faults.STATE.unlink(missing_ok=True)


class Reopen(unittest.TestCase):
    def ask(self, full=True, there=True, rails=(3, 3), takes=True, **kw):
        old = {'id': 901, 'a': 'Works', 'b': 'East', 'src': 7, 'cargo': 5, 'state': 'moved', 'double': True, 'stations': [1, 2], 'retired': True} | kw
        new = {'id': 902, 'a': 'Works', 'b': 'West', 'src': 7, 'cargo': 5, 'state': 'running', 'double': True, 'stations': [1, 3], 'train': {'engine': 87}, 'train_cost': 9}; state = {'lines': [old, new]}
        files = [faults.config.DATA / f'line_{i}.json' for i in (901, 902)]
        for f, r in zip(files, rails): f.write_text(json.dumps({'railtype': r}), encoding='utf-8')
        w = NS(status={'year': 2100, 'month': 1, 'day': 1}, trains=[], stations=[{'id': 1, 'tile': [5, 5], 'cargo': []}, {'id': 2, 'tile': [9, 9], 'cargo': [[5, 0, 0, takes]]}, {'id': 3, 'tile': [20, 9], 'cargo': [[5, 0, 0, True]]}])
        land = NS(heads=lambda t: t, reach=lambda t, **k: ({1: 0, 2: 5} if there else {1: 0}, {})); m = {'tried': {}}
        try:
            with mock.patch.object(strategy, 'crowded', lambda *a: {(7, 5)} if full else set()), mock.patch.object(faults.routes, 'look', lambda c: land), mock.patch.object(strategy, 'save', lambda s: None), mock.patch.object(faults, 'save', lambda m: None), mock.patch.object(faults.w, 'log', lambda *a: None):
                out = faults.reopen(None, state, w, m); return out, old, m
        finally:
            for f in files: f.unlink()

    def test_the_old_line_runs_again_with_the_trains_of_now(self):
        out, old, _ = self.ask(); self.assertIs(out, old); self.assertEqual((old['state'], old['train'], old['train_cost']), ('running', {'engine': 87}, 9)); self.assertNotIn('retired', old); self.assertTrue(old['again'])

    def test_not_without_a_heap_a_way_the_same_rails_or_a_taker(self):
        for no in ({'full': False}, {'there': False}, {'rails': (1, 3)}, {'takes': False}, {'double': False}, {'state': 'given up'}, {'stations': [1, 3]}, {'stations': [4, 2]}): self.assertIsNone(self.ask(**no)[0], no)


class Month(unittest.TestCase):
    def test_once_a_month_and_each_fault_is_told_once(self):
        faults.STATE.unlink(missing_ok=True); s = {'year': 2100, 'month': 1, 'map': [60, 60]}; told = []; now = {'a': 'one', 'b': 'two'}
        with mock.patch.object(faults, 'World', lambda c: None), mock.patch.object(faults, 'behind', lambda *a: {}), mock.patch('signals.step', lambda *a: 0), mock.patch('depots.step', lambda *a: 0), mock.patch.object(strategy, 'renews', lambda s: False), mock.patch.object(faults, 'room', lambda *a: []), mock.patch.object(faults, 'idle_mines', lambda *a: {}), mock.patch.object(faults, 'corners', lambda *a: {}), mock.patch('bends.step', lambda *a: 0), mock.patch.object(planner, 'grid_from_bridge', lambda *a: None), mock.patch.object(faults, 'reopen', lambda *a: None), mock.patch.object(faults, 'find', lambda *a: dict(now)), mock.patch.object(faults.w, 'log', lambda *a: told.append(' '.join(map(str, a)))):
            c = NS(status=lambda: s, _exchange=None); self.assertTrue(faults.step(c, {'lines': []})); self.assertFalse(faults.step(c, {'lines': []})); self.assertEqual(sorted(told), ['fault: one', 'fault: two'])
            s['month'] = 2; now.pop('a'); faults.step(c, {'lines': []}); self.assertEqual(told[2:], ['fault solved: one']); self.assertEqual(faults.load()['list']['b']['since'], [2100, 1])
        faults.STATE.unlink()


class Waiting(unittest.TestCase):
    LINE = {'id': 1, 'a': 'Mine', 'b': 'Plant', 'state': 'running', 'stations': [2, 3], 'src': 9, 'cargo': 1}
    def look(self, seen, **industry):
        import ratings
        w = NS(trains=[{'stops': [2, 3]}], industries=[{'id': 9, **industry}])
        with mock.patch.object(ratings, 'notes', lambda: {'seen': {'2': seen}}): return faults.idle_mines(w, {'lines': [self.LINE]})

    def test_a_mine_without_a_waiting_train_is_a_fault(self):
        m = {'days': 90, 'loading': .2, 'rating': 64}; self.assertIn('20%', self.look(m)['no train waits 1']); self.assertEqual(self.look(m | {'loading': .9}), {})
        self.assertEqual(self.look(m | {'days': 20}), {}); self.assertEqual(self.look(m | {'rating': 84}), {}); self.assertEqual(self.look(m, turns=True), {})


class Corners(unittest.TestCase):
    def test_the_speed_in_bends_is_that_of_the_game(self):
        import tracks
        v = tracks.curve_speed; self.assertIsNone(v([2] * 9)); self.assertIsNone(v([2, 2, 3, 3, 3, 3])); self.assertIsNone(v([2, 2, 3, 3, 2, 2]))  # one bend, or one to each side
        self.assertEqual(v([2, 2, 3, 4, 4]), 88); self.assertEqual(v([2, 2, 4, 4]), 61); self.assertEqual(v([2, 3, 3, 3, 3, 4]), 232 - 81); self.assertLess(v([2, 3, 3, 4]), v([2, 3, 3, 3, 4]))

    def test_a_tight_place_is_found_once_and_only_when_the_train_is_faster(self):
        import tracks
        t = lambda x, y, d, e: {'kind': 'track', 'tile': (x, y), 'd': d, 'e': e}
        P = [t(x, 5, 2, 2) for x in range(10)] + [t(10, 5, 2, 1)] + [t(10, y, 1, 1) for y in range(6, 16)]; self.assertEqual([v for _, v in tracks.tight(P, 7, 112)], [88]); self.assertEqual(tracks.tight(P, 7, 64), [])


class Queues(unittest.TestCase):
    def test_a_long_queue_is_a_fault_with_its_reason(self):
        from unittest import mock
        import options
        D = faults.stations.DAY; meter = lambda waited, days=120: {'meter': {'since': 0, 'seen': days * D, 'arrived': 10, 'waited': waited * D}}
        notes = {'5': meter(170), '6': meter(20), '7': meter(170, 30), '8': meter(170)}; rows = [{'station': k, 'name': 'Bay', 'advice': 'fine', 'reason': 'Bay uses 60% of what it can handle'} for k in (5, 6, 7)]
        with mock.patch.object(faults.stations, 'notes', lambda: notes), mock.patch.object(faults.stations, 'places', lambda s: {5: (0, 1, 0), 6: (0, 1, 0), 7: (0, 1, 0), 8: (0, 0, 0)}), mock.patch.object(options, 'ask', lambda *a, **k: rows) as _:
            out = faults.queues(None, {}, None); self.assertEqual(list(out), ['queue 5']); self.assertIn('17 days', out['queue 5']); self.assertIn('60%', out['queue 5'])
            notes.pop('5'); self.assertEqual(faults.queues(None, {}, None), {})

    def test_a_station_that_trains_cannot_leave_is_a_fault_and_gets_no_more_trains(self):
        from unittest import mock
        import strategy
        plan = {'stations': [{'town': 'Mine'}, {'town': 'Bay'}]}
        with mock.patch.object(faults.stations, 'places', lambda s: {5: (0, 1, plan), 6: (0, 0, plan)}), mock.patch.object(faults.stations, 'held_up', lambda sid: {5: 9}.get(sid, 1)):
            out = faults.exits({}); self.assertEqual(list(out), ['way out 5']); self.assertIn('Bay', out['way out 5']); self.assertIn('9 days', out['way out 5'])
            self.assertIn('cannot leave', strategy.no_way_out({'stations': [6, 5]})); self.assertEqual(strategy.no_way_out({'stations': [6, 7]}), ''); self.assertEqual(strategy.no_way_out({}), '')

    def test_clogged_stations_are_shown_before_what_nobody_collects(self):
        import live_view
        r = lambda y, t: {'text': t, 'since': [y, 1]}; rows = {'left 1 2': r(1950, 'a'), 'rating 3': r(1990, 'b'), 'queue 5': r(2001, 'c'), 'way out 6': r(2002, 'd'), 'queue 7': r(1999, 'e')}
        self.assertEqual([q['text'] for q in live_view.urgent(rows)], ['e', 'c', 'd', 'b', 'a'])


if __name__ == '__main__': unittest.main()
