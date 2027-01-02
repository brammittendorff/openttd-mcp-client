"""Bringing the lines of one cargo together: the choice and the steps, with a pretend world. Nothing here touches a game."""
import math
import types
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as N

TMP = tempfile.TemporaryDirectory(); ENV = Path(TMP.name) / 'env'; ENV.write_text(f'OTTD_SERVER=127.0.0.1:1\nOTTD_COMPANY=1\nBOT_DATA={TMP.name}\n'); os.environ['BOT_ENV'] = str(ENV)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'trainbot'))
import config, gather, hook, merge, move, renewal, stations, strategy  # noqa: E402
from builder import Halt  # noqa: E402

config.DATA = Path(TMP.name); strategy.STATE = config.DATA / 'play.json'
line = lambda n, src, dst, earns, **k: {'id': n, 'state': 'running', 'double': True, 'src': src, 'dst': dst, 'cargo': 1, 'stations': [2 * n, 2 * n + 1], 'a': f'Mine {n}', 'b': f'Plant {dst}', 'expected': earns} | k


WIDEN = gather.widen


class Council(unittest.TestCase):
    def test_an_angry_council_gets_trees_before_a_station_stays_small(self):
        from unittest import mock
        import accept
        (config.DATA / 'line_1.json').write_text(json.dumps({'stations': [{}, {'town': 'Plant', 'tile': [50, 50], 'kind': 'through', 'stage': 0, 'platforms': 2, 'length': 7}]}))
        town = {'name': 'Ham', 'tile': [52, 52], 'rating': -200}; far = {'name': 'Far', 'tile': [5, 5], 'rating': -900}; refuses, planted, built, said = 2, [], [], []
        def plan(*a):
            if len(planted) < refuses: raise stations.NoRoom('local authority refuses to allow this')
            return {'price': 10}
        def plant(c, world, t, crew): planted.append(t['name']); return 5 if len(planted) < 4 else 0
        with mock.patch.object(stations, 'design', lambda *a: {'stages': [[0, 1], [0, 1, 2]]}), mock.patch.object(stations, 'plan_stage', plan), mock.patch.object(accept, 'plant', plant), \
                mock.patch.object(stations, 'do', lambda *a: built.append(1)), mock.patch.object(gather, 'World', lambda c: N(towns=[far, town])), mock.patch.object(gather.w, 'log', lambda *a: None):
            WIDEN(None, {}, {'id': 1}, said.append, 3); self.assertEqual((planted, built, said), (['Ham', 'Ham'], [1], []))
            planted.clear(); built.clear(); refuses = 99; WIDEN(None, {}, {'id': 1}, said.append, 3); self.assertEqual((len(planted), built), (3, [])); self.assertIn('authority', said[0])


class Gather(unittest.TestCase):
    """Three mines with a line each. Line 1 is the best main line; what a branch brings is set by each test in self.at[(main, line)] = (profit, capital)."""

    def setUp(self):
        for f in config.DATA.glob('*.json'): f.unlink()
        self.day, self.log, self.moved, self.sold, self.wide = 0, [], [], [], 0; self.posts = []; self.earn = {1: 100_000, 2: 30_000, 3: 5_000}
        self.state = {'lines': [line(1, 11, 21, 1), line(2, 12, 22, 1), line(3, 13, 22, 1, double=False)]}
        self.at = {(1, 2): (60_000, 100_000), (1, 3): (10_000, 50_000), (2, 1): (50_000, 50_000), (2, 3): (6_000, 40_000)}
        self.vs = [{'id': n, 'stops': [2 * n, 2 * n + 1], 'stopped': False, 'in_depot': False, 'to_depot': False, 'orders': 3, 'room': 100, 'age': 2000, 'tile': [n, 1]} for n in (1, 2, 3)]; self.world = N(cargos={1: {'name': 'Coal'}}, spendable=10 ** 7, trains=self.vs, status=self.status(), industries=[{'id': 10 + n, 'name': f'Mine {n}', 'produces': [[1, 300, 0]]} for n in (1, 2, 3)], stations=[])
        def compare(c, w, s, lines, say):
            rows = [(self.earn[q['id']] + sum(self.at.get((q['id'], o['id']), (0, 0))[0] for o in lines if o is not q), q, {o['id']: (self.earn[o['id']], 0, 0) for o in lines if o is not q}) for q in lines if q['double']]
            return (sorted(rows, key=lambda r: -r[0]), 1) if rows else []
        def plan_one(c, w, s, main, q, say):
            r = self.at.get((main['id'], q['id'])); r or say(f"{q['a']}: no flat land")
            return r and N(profit=r[0], capital=r[1], cargo=1, reason='near', plan={}, offer=N(first=60, trains=2))
        for m, n, v in ((gather, 'compare', compare), (gather, 'plan_one', plan_one), (gather, 'World', lambda c: self.world), (move, 'earns', lambda w, q: self.earn[q['id']]), (strategy, 'flush', lambda w: w.spendable > 10 ** 6),
                        (strategy, 'renews', lambda s: True), (strategy, 'crew', lambda *a: self), (renewal, '_post', lambda b, name, vehicle: (self.sold.append((name, vehicle)), self.vs.remove(next(v for v in self.vs if v['id'] == vehicle)))),
                        (gather, 'widen', lambda *a: setattr(self, 'wide', self.wide + 1)), (move, 'do', self.do), (gather.w, 'log', self.log.append)):
            old = getattr(m, n); setattr(m, n, v); self.addCleanup(setattr, m, n, old)
        for q in self.state['lines']: (config.DATA / f"line_{q['id']}.json").write_text(json.dumps({'stats': {'distance': 100}, 'stations': [{}, {}]}))

    def do(self, c, option, state):
        self.moved.append(option.data['old']); self.assertTrue(option.data['whole']); m = move.load(); m['moves'].append({'old': option.data['old'], 'new': 9, 'phase': 'building', 'whole': True}); move.save(m)
    def _post(self, r): self.posts.append((r['name'], r['args'])); v = next(v for v in self.vs if v['id'] == r['args']['vehicle']); v.update({'stops': next(x for x in self.vs if x['id'] == r['args']['from'])['stops']} if r['name'] == 'share_orders' else {'stopped': True, 'in_depot': True} if r['name'] == 'to_depot' else {})
    def _start(self, i): next(v for v in self.vs if v['id'] == i).update(stopped=False, in_depot=False)
    def close(self, n): self.world.industries = [i for i in self.world.industries if i['id'] != 10 + n]
    def look(self, days=0): self.day += days; self.world.status = self.status(); gather.closures(self, self.state)
    def branch(self, state, hook_state):
        """A branch from mine 2 on the main line of mine 1, with one train."""
        self.state['lines'].append(line(4, 12, 21, 1, hook='x', main=1, state=state) | {'a': 'Mine 2'}); self.vs.append(dict(self.vs[0], id=40, stops=[8, 9], tile=[70, 70])); test = self
        class Hook:
            def __init__(self, c, S, *a, **k): self.S = S
            def drop(self): test.posts.append('drop')
            def back(self): test.posts.append('back'); test.assertFalse([v for v in test.vs if v['stops'] == [8, 9] and not v['stopped']])
        for m, n, v in ((hook, 'Hook', Hook), (merge.State, 'load', staticmethod(lambda n: {'state': hook_state, 'steps': [{'args': {'tile': [70, 70]}}]}))):
            old = m.__dict__[n]; setattr(m, n, v); self.addCleanup(setattr, m, n, old)
    def phase(self, p): m = move.load(); m['moves'][-1]['phase'] = p; move.save(m)
    def status(self): return {'year': 1950 + self.day // 360, 'month': 1, 'day': self.day % 360, 'tick': self.day * 74}
    def step(self, n=1):
        for _ in range(n): gather.step(self, self.state)
    def said(self, text): return any(text in t for t in self.log)

    def test_all_go_to_one_place_one_after_the_other_and_the_station_grows_first(self):
        self.step(); self.assertEqual((gather.load()['groups'][0]['todo'], self.moved, self.state['goals'], self.state['mains']), ([2, 3], [], {'1': [21]}, [1]))
        self.step(); self.assertEqual((self.wide, self.moved), (1, [])); self.step(3); self.assertEqual(self.moved, [2])  # the next waits until the first one works
        self.phase('trial'); self.step(); self.assertEqual(self.moved, [2, 3]); self.assertEqual(gather.load()['groups'][0]['todo'], [])

    def test_an_interrupted_run_goes_on_where_it_was(self):
        self.step(3); self.assertEqual(self.moved, [2]); self.phase('trial'); move._watch.clear(); self.step(); self.assertEqual((self.moved, self.wide), ([2, 3], 1))

    def test_a_line_with_new_trains_waits_until_its_real_result_is_known(self):
        self.step(2); self.vs[1]['age'] = 300; self.step(3); self.assertEqual(self.moved, [3]); self.assertEqual(gather.load()['groups'][0]['todo'], [2])  # the other one goes first
        self.phase('trial'); self.vs[1]['age'] = 900; self.step(2); self.assertEqual(self.moved, [3, 2])

    def test_running_lines_can_be_left_where_they_are(self):
        self.addCleanup(setattr, move, 'MOVES', move.MOVES); move.MOVES = False; self.step(4); self.assertEqual((self.moved, gather.load()['groups']), ([], []))
        move.MOVES = True; self.step(3); self.assertEqual(self.moved, [2]); self.phase('trial'); move.MOVES = False; self.step(3); self.assertEqual(self.moved, [2])  # switched off half way: no further one begins

    def test_a_source_that_loses_stays_apart_with_its_figures(self):
        self.at[1, 3] = (6_000, 50_000); self.step(); r = gather.load()['groups'][0]; self.assertEqual(r['todo'], [2]); self.assertIn('5,000 a year now and 6,000', r['apart']['3']); self.assertTrue(self.said('Mine 3 stays apart'))  # 3,333 a year for the track

    def test_a_loss_of_up_to_five_percent_is_fine_whatever_the_others_gain(self):
        self.assertTrue(gather.pays(100, 95.1, 0, 15)); self.assertFalse(gather.pays(100, 94, 0, 15)); self.assertFalse(gather.pays(100, 100, 150, 15)); self.assertTrue(gather.pays(100, 105, 150, 15)); self.assertFalse(gather.pays(0, 100, 10, 0))

    def test_the_figures_are_looked_at_again_when_the_turn_comes(self):
        self.step(2); self.at[1, 2] = (20_000, 100_000); self.step(); self.assertEqual(self.moved, []); self.assertIn('2', gather.load()['groups'][0]['apart'])

    def test_a_branch_with_a_station_of_its_own_at_the_same_plant_comes_along_but_one_that_shares_already_stays(self):
        self.state['lines'][1].update(hook='y', dst=21); self.step(); self.assertEqual(gather.load()['groups'][0]['todo'], [2, 3])
        self.setUp(); self.state['lines'][1].update(hook='y', dst=21, stations=[4, 3]); self.step(); self.assertEqual(gather.load()['groups'][0]['todo'], [3])

    def test_what_is_left_comes_together_among_itself(self):
        self.at = {(2, 3): (12_000, 40_000)}; self.step(); g = gather.load()['groups']; self.assertEqual([(r['main'], r['todo']) for r in g], [(2, [3])]); self.assertTrue(self.said('no way to Plant 21: no flat land'))

    def test_waits_for_money_and_skips_lines_in_trouble(self):
        self.world.spendable = 1; self.step(3); self.assertEqual(gather.load()['groups'], []); self.world.spendable = 10 ** 7; self.at[1, 3] = (10_000, 50_000)
        self.state['lines'][1]['trouble'] = 'Mine 2 has closed'; self.step(); self.assertTrue(self.said('Mine 2 has closed')); self.assertEqual(gather.load()['groups'][0]['todo'], [3])

    def test_a_line_that_is_being_worked_on_is_asked_again_soon(self):
        self.world.renewing = {2}; self.step(); self.assertEqual([r['todo'] for r in gather.load()['groups']], [[3]]); gather.save({'groups': [], 'asked': gather.load()['asked']}); self.world.renewing = set()
        self.day = 30; self.step(); self.assertEqual(gather.load()['groups'], []); self.day = 61; self.step(); self.assertEqual(gather.load()['groups'][0]['todo'], [2, 3])

    def test_old_trains_are_sold_only_after_the_move_is_done_and_only_from_a_depot(self):
        self.step(3); self.state['lines'][1]['state'] = 'moved'; self.phase('trial'); self.vs[1].update(stopped=True, in_depot=True); gather.retire(self, self.state); self.assertEqual(self.sold, [])
        self.phase('done'); self.vs[1].update(in_depot=False, to_depot=True); gather.retire(self, self.state); self.assertEqual(self.sold, []); self.vs[1]['in_depot'] = True; gather.retire(self, self.state); self.assertEqual(self.sold, [('sell', 2)])
        gather.retire(self, self.state); self.assertEqual(len(self.sold), 1); self.assertEqual({v['id'] for v in self.vs}, {1, 3})

    def test_a_long_train_station_with_its_own_way_out_takes_more(self):
        a, b = merge.Load(0, {5: (0, 2)}), merge.Load(0, {5: (0, 2)}, {5}); self.assertGreater(b.most(5, 7, 112), 1.5 * a.most(5, 7, 112)); self.assertAlmostEqual(b.most(5, 7, 112) * 30.4 / merge.USE, 5.0, places=1)


    def test_a_source_that_closes_before_its_move_is_taken_off_the_list(self):
        self.step(2); self.close(2); self.step(); self.assertEqual((self.moved, gather.load()['groups'][0]['apart']['2']), ([3], 'Mine 2 has closed'))

    def test_a_branch_that_is_not_in_use_yet_is_taken_away(self):
        for hook_state in ('reserving', 'reserved'):
            self.setUp(); self.branch('building', hook_state); self.vs.pop(); move.save({'moves': [{'old': 2, 'new': 4, 'phase': 'building', 'whole': True}], 'asked': {}}); self.look(); self.assertEqual(self.posts, []); self.close(2); self.look()
            self.assertEqual((self.posts, self.state['lines'][3]['state'], self.state['lines'][1]['state'], move.busy()), (['drop'], 'given up', 'moved', set()))

    def test_the_trains_of_a_closed_source_work_for_another_one_and_then_the_branch_closes(self):
        self.branch('running', 'on_trunk'); self.look(); self.assertEqual(self.posts, []); self.close(2); self.look()
        self.assertEqual(self.posts, [('skip_order', {'vehicle': 40, 'position': 2}), ('share_orders', {'vehicle': 40, 'from': 1})]); self.assertEqual(self.vs[-1]['stops'], [2, 3])
        self.look(20); self.assertNotIn('back', self.posts)  # still on the branch
        self.vs[-1]['tile'] = [1, 1]; self.look(5); self.assertNotIn('back', self.posts); self.look(20); self.assertEqual(self.posts[-1], 'back'); self.assertEqual(self.state['lines'][3]['state'], 'given up'); n = len(self.posts); self.look(20); self.assertEqual(len(self.posts), n)

    def test_trains_that_nobody_needs_go_to_a_depot_and_only_then_the_branch_closes(self):
        self.branch('running', 'on_trunk'); self.close(2); self.world.industries[0]['produces'] = [[1, 5, 0]]; renews = strategy.renews; strategy.renews = lambda s: False; self.addCleanup(setattr, strategy, 'renews', renews)
        self.look(); self.assertEqual(self.posts, [('to_depot', {'vehicle': 40})]); self.look(); self.look(20); self.assertEqual(self.posts[-1], 'back'); self.assertTrue(self.said('1 trains wait in a depot'))

    def test_a_source_without_a_way_is_asked_less_and_less_often(self):
        g = {'refused': {'a': {'how': 'no way'}, 'b': {'how': 'money'}}, 'times': {}}; days = []
        for n in range(8): g['times']['a'] = n; days.append(gather.rest(g, 'a'))
        self.assertEqual(days[:5], [90, 90, 180, 360, 720]); self.assertEqual(max(days), 2880); self.assertEqual(gather.rest(g, 'b'), 30)

    def test_small_sources_count_for_fewer_years(self):
        self.assertLess(gather.lasts(24, 50), 10); self.assertGreater(gather.lasts(24, 85), 14); self.assertGreater(gather.lasts(336, 50), 14.9); self.assertEqual(gather.lasts(5, 85), 0)

    def test_mines_can_wait_until_the_company_has_grown(self):
        gather.EARLY = False; self.addCleanup(setattr, gather, 'EARLY', True); real = gather.shared; asked = []; gather.shared = lambda s: asked.append(1) or []; self.addCleanup(setattr, gather, 'shared', real); self.world.most_loan = 300_000
        self.world.loan = 300_000; self.world.spendable = 100_000; self.assertFalse(gather.join(self, self.state)); self.assertEqual(asked, []); self.assertFalse(gather.held(self.state, 12, 1, 21))  # nothing is held back meanwhile
        self.world.loan = 0; gather.join(self, self.state); self.assertTrue(asked); self.assertTrue(self.state['sharing'])

    def test_more_trains_only_while_they_pay_back_sooner_than_anything_else(self):
        O = lambda capital, net: types.SimpleNamespace(capital=capital, net=net, payback=capital / net); offers = [O(35_000, 47_000), O(52_000, 55_000), O(70_000, 56_000)]
        self.assertEqual([gather.enough(offers, x).capital for x in (1.2, 3, math.inf)], [35_000, 52_000, 70_000])

    def test_the_same_cargo_joins_and_only_what_cannot_join_may_stand_apart(self):
        main, open_ = self.state['lines'][0], [12, 13]; self.state['lines'] = [main]; self.state['main'] = 1; (config.DATA / 'mainline_1.json').write_text(json.dumps({'built': ['out', 'back'], 'railtype': 0}))
        self.world.renewing = (); self.world.industries += [{'id': 21, 'name': 'Plant 21', 'tile': [0, 0], 'produces': []}]; self.world.stations = [{'id': 3, 'tile': [0, 0], 'cargo': []}]; W = {i['id']: i for i in self.world.industries}
        for i in self.world.industries: i['tile'] = [0, 0]
        self.world.routes = lambda: [(1, W[i], W[21], 300) for i in (11, 12, 13)]; self.assertTrue(gather.held(self.state, 12, 1, 21)); self.assertTrue(gather.held(self.state, 12, 1, 22)); self.assertFalse(gather.held(self.state, 12, 2, 21))
        built, plans = [], {12: N(cargo=1, src=W[12], profit=50_000, capital=40_000, reason='near', offer=N(need=45_000, worth=40_000, net=50_000, capital=40_000, payback=.8))}; self.world.most_loan = 300_000; self.world.year = lambda n: {'result': 100_000, 'income': 1}
        def options_(c, w, m, ids, say, most, whole=None, goal=None): self.assertEqual(goal, 3); say('Mine 3 - Plant 21: no free flat land for a station at the source'); return [o for i, o in plans.items() if i in ids]
        for m, n, v in ((hook, 'hook_options', options_), (hook, 'hook', lambda c, o, s: built.append(o.src['id'])), (strategy, 'pace', lambda *a: (0, [])), (strategy, 'fast_only', lambda w, n: w), (gather, 'model', lambda *a: 1), (strategy, 'patience', lambda w: 4)):
            old = getattr(m, n); setattr(m, n, v); self.addCleanup(setattr, m, n, old)
        self.assertTrue(gather.join(self, self.state)); self.assertEqual((built, self.wide), ([12], 1)); self.assertFalse(gather.held(self.state, 13, 1, 21))  # nowhere for a station: it may have its own line
        plans[12].offer.need = 10 ** 9; self.state['lines'][0]['id'] = 1; self.assertFalse(gather.join(self, self.state)); self.assertTrue(gather.held(self.state, 12, 1, 21)); self.assertIn('money', gather.load()['refused']['12,1,1']['how'])  # it waits for the money
        self.assertTrue(gather.held(self.state, 12, 1, 99)); g = gather.load(); g['refused']['12,1,1']['payback'] = 4; gather.save(g); self.assertFalse(gather.held(self.state, 12, 1, 99)); self.assertTrue(gather.held(self.state, 12, 1, self.state['lines'][0]['dst'])); g['refused']['12,1,1']['payback'] = .8; gather.save(g)
        r = gather.load()['refused']['12,1,1']; self.assertEqual((r['need'], r['main']), (10 ** 9, 1)); self.assertIsNone(gather.saving(self.state, self.world)); g = gather.load(); g['refused']['12,1,1']['need'] = self.world.spendable + 10_000; gather.save(g)
        self.world.status = self.status() | {'year': 1951}; self.assertLess(gather.saving(self.state, self.world)[1], strategy.SAVE); self.world.status = self.status()
        self.day = 5; self.world.status = self.status(); self.assertFalse(gather.join(self, self.state)); self.world.spendable += 10_000; plans[12].offer.need = 1; self.assertTrue(gather.join(self, self.state))

    def test_a_queue_at_an_almost_empty_station_does_not_make_it_full(self):
        plan = {'stations': [{}, {'kind': 'through', 'platforms': 2, 'exit': 0, 'axis': 0, 'length': 7, 'tile': [50, 50]}], 'stats': {'distance': 200}}; w = N(trains=[{'id': i, 'stops': [2, 3], 'length': 48, 'engine': 1, 'stopped': False, 'tile': [1, 1], 'last_station': 2} for i in range(4)], engines=[{'id': 1, 'speed': 112}])
        meter = lambda n: {'since': 0, 'seen': 74 * 304, 'arrived': n, 'waited': 74 * 12 * n}; old = stations.waits_for_platform; stations.waits_for_platform = lambda *a: True; self.addCleanup(setattr, stations, 'waits_for_platform', old)
        self.assertLess(stations.fullness(w, 3, {}, 1, plan, meter(14))['full'], .25); self.assertGreaterEqual(stations.fullness(w, 3, {}, 1, plan, meter(45))['full'], stations.WARN)
        busy = lambda waited, days=128: {'since': 0, 'seen': days * stations.DAY, 'arrived': 60, 'waited': waited * 60 * stations.DAY}; full = lambda *a: stations.fullness(w, 3, {}, 1, plan, busy(*a))['full']  # far more than the table allows
        self.assertLess(full(.5), stations.WARN); self.assertGreaterEqual(full(3), stations.WARN); self.assertGreaterEqual(full(.5, 90), stations.WARN)  # hardly a wait: room for more; a queue or a short count: not


class Pairs(unittest.TestCase):
    """Five sources on one pair of tracks; the next ones get a pair of their own to the same place, as often as the server lets the station spread."""
    def test_a_full_main_line_sends_the_next_source_to_a_new_pair(self):
        import pathlib, tempfile, types, unittest.mock
        line = lambda i, src, end, **k: {'id': i, 'state': 'running', 'double': True, 'cargo': 1, 'src': src, 'dst': 5, 'a': 'Mine', 'b': 'Plant', 'stations': [src, end]} | k
        W = lambda wide: types.SimpleNamespace(limits={'station_spread': wide}); main = line(1, 10, 2); state = {'main': 1, 'mains': [], 'lines': [main, *(line(n, 10 + n, 2, hook='x') for n in range(2, 5))]}
        self.assertFalse(gather.loaded(W(12), state, main)); state['lines'].append(line(5, 15, 2, hook='x')); self.assertTrue(gather.loaded(W(12), state, main))
        with unittest.mock.patch.object(gather, 'load', lambda: {'refused': {}}), tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(gather.config, 'DATA', pathlib.Path(d)):
            (pathlib.Path(d) / 'mainline_1.json').write_text('{"built": ["out", "back"]}')
            self.assertTrue(gather.held(state, 99, 1, 5)); self.assertFalse(gather.held(state, 99, 1, 5, W(12)))  # it need not wait for a main line that is full
        state['lines'].append(second := line(6, 16, 3)); state['mains'].append(6); self.assertFalse(gather.loaded(W(12), state, main)); self.assertTrue(gather.loaded(W(64), state, main)); self.assertFalse(gather.loaded(W(64), state, second))
        self.assertEqual([gather.most_pairs(W(n)) for n in (4, 12, 24, 64)], [2, 2, 2, 5])
        for wide, full in ((2, True), (3, False), (8, False), (None, False)):  # five sources, and no third pair: then the station decides
            with unittest.mock.patch.object(gather.stations, 'widest', lambda sid: wide): self.assertEqual(gather.loaded(W(12), state, main), full)


class Grow(unittest.TestCase):
    """The shared station gets one platform more for every source that joins."""
    def test_one_platform_more_for_every_source(self):
        import json, tempfile, pathlib
        from unittest import mock
        import config, strategy
        main = {'id': 1, 'state': 'running', 'double': True, 'cargo': 1, 'src': 10, 'dst': 5, 'a': 'Mine', 'b': 'Plant', 'stations': [1, 2]}
        join = lambda n: main | {'id': n, 'src': 10 + n, 'hook': 'x', 'stations': [n + 10, 2]}
        state = {'main': 1, 'lines': [main]}; d = pathlib.Path(tempfile.mkdtemp()); f = d / 'line_1.json'; f.write_text(json.dumps({'stations': [{}, {'platforms': 2}]})); asked = []
        def widen(c, state, m, say, platforms, most): asked.append(platforms); f.write_text(json.dumps({'stations': [{}, {'platforms': platforms}]}))
        with mock.patch.object(config, 'DATA', d), mock.patch.object(gather, 'widen', widen), mock.patch.object(gather, 'World', lambda c: mock.Mock(spendable=1000, limits={'station_spread': 12}, status={'year': 1950, 'month': 1, 'day': 1})), \
             mock.patch.object(strategy, 'save', lambda s: None), mock.patch.object(move, 'busy', lambda: set()), mock.patch.object(gather, 'new_rails', lambda: set()):
            self.assertFalse(gather.grow(None, state)); state['lines'].append(join(2)); self.assertTrue(gather.grow(None, state)); self.assertEqual(asked, [3]); self.assertFalse(gather.grow(None, state))
            state['lines'].append(join(3)); main['grew'] = -9999; self.assertTrue(gather.grow(None, state)); self.assertEqual(asked, [3, 4]); self.assertEqual(gather.pairs(state, 1, 5), 1)
            state['lines'] += [join(n) for n in range(4, 20)]; main['grew'] = -9999; self.assertTrue(gather.grow(None, state)); self.assertEqual(asked[-1], 12)  # as wide as the server allows, and no wider


if __name__ == '__main__': unittest.main()
