"""Moving a line onto a main line: the steps, with a pretend world. Nothing here touches a game."""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

TMP = tempfile.TemporaryDirectory(); ENV = Path(TMP.name) / 'env'; ENV.write_text(f'OTTD_SERVER=127.0.0.1:1\nOTTD_COMPANY=1\nBOT_DATA={TMP.name}\n'); os.environ['BOT_ENV'] = str(ENV)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'trainbot'))
import config, hook, merge, move, strategy  # noqa: E402
from builder import Halt  # noqa: E402

config.DATA = Path(TMP.name); strategy.STATE = config.DATA / 'play.json'
OLD, NEW, HOST = [10, 11], [12, 2], [1, 2]


class Game:
    """Old line 2 with one train, main line 1, and the hooked line 3 as soon as it is built."""
    def __init__(self):
        self.day, self.posts, self.closed, self.far = 0, [], 0, set()  # far: trains that are not near a depot
        self.trains = [self.train(1, OLD, profit_last=20_000), self.train(9, HOST)]
        self.state = {'main': 1, 'lines': [{'id': 1, 'state': 'running', 'double': True, 'src': 5, 'dst': 6, 'cargo': 1, 'stations': HOST, 'a': 'M', 'b': 'P', 'expected': 1},
                                           {'id': 2, 'state': 'running', 'double': False, 'src': 7, 'dst': 8, 'cargo': 1, 'stations': OLD, 'a': 'Old mine', 'b': 'Q', 'expected': 30_000}]}

    def train(self, i, stops, **kw):
        return {'id': i, 'stops': stops, 'tile': [i, 0], 'load': 50, 'loading': False, 'stopped': False, 'in_depot': False, 'to_depot': False, 'crashed': False, 'lost': False, 'last_station': stops[0],
                'profit': 0, 'profit_last': 0, 'age': 900, 'engine': 1, 'primary': True, 'shared': i} | kw

    def status(self): return {'year': 1950 + self.day // 360, 'month': self.day // 30 % 12, 'day': self.day % 30, 'tick': self.day * 74}
    def world(self, c=None):
        return types.SimpleNamespace(slots=getattr(self, 'slots', 9), places=dict, trains=[dict(v) for v in self.trains], status=self.status(), engines=[{'id': 1, 'speed': 100}], industries=[{'id': 7, 'produces': [[1, 100, 60]]}],
                                     stations=[{'id': i, 'tile': [0, 0], 'w': 1, 'h': 1} for i in (1, 2, 10, 11, 12)])
    def _post(self, cmd):
        v = next(v for v in self.trains if v['id'] == cmd['args']['vehicle'])
        if v['id'] in self.far: return {'ok': False, 'error': 'unable to find route to local depot'}
        self.posts.append(cmd['name']); v['to_depot'] = not v['to_depot']; return {'ok': True}
    def _start(self, i): self.posts.append('start'); next(v for v in self.trains if v['id'] == i).update(stopped=False, in_depot=False, to_depot=False)

    def build(self, c, option, state, wait=False):
        state['lines'].append({'id': 3, 'state': 'waiting' if wait else 'running', 'hook': 'h', 'stations': NEW, 'a': 'Old mine', 'b': 'P', 'src': 7, 'cargo': 1, 'expected': 90_000})
        if not wait: self.trains += [self.train(20, NEW), self.train(21, NEW)]
        merge.State({'id': 'h', 'state': 'reserved' if wait else 'on_trunk', 'stations': NEW, 'host_stations': HOST, 'route': [], 'lanes': [], 'longest': 100}).save()

    def pass_days(self, n, earn=0, stand=(), each=3):
        """Old trains that are sent to the depot arrive after a few looks; the others keep moving."""
        for _ in range(0, n, each):
            self.day += each
            for v in self.trains:
                if v['id'] not in stand and not v['stopped']: v['tile'] = [v['tile'][0], 1 - v['tile'][1]]
                if v['stops'] == NEW: v['profit'] += earn * each / 365 / 2; v['last_station'] = 2 if self.day // 60 % 2 else 12
                if v['to_depot'] and not v['stopped']: v.update(stopped=True, in_depot=True)
            move.step(self, self.state)


class Moving(unittest.TestCase):
    def setUp(self):
        for f in config.DATA.glob('*.json'): f.unlink()
        self.broken = None; move._watch.clear(); g = self.g = Game(); self.option = types.SimpleNamespace(cargo=1, profit=90_000, capital=60_000, reason='near', plan={}, offer=types.SimpleNamespace(first=60, trains=2))
        (config.DATA / 'mainline_1.json').write_text(json.dumps({'built': ['out', 'back']}))
        (config.DATA / 'line_1.json').write_text(json.dumps({'stations': [{}, {}]}))
        class Closing:
            def __init__(self, c, S, *a, **k): self.S = S
            def back(self): g.closed += 1; self.S.save(state='back')
        for m, n, v in ((move, 'World', g.world), (hook, 'hook_options', lambda *a: [self.option]), (hook, 'hook', g.build), (hook, 'Hook', Closing), (hook, 'resume', self.resume), (strategy, 'crew', lambda *a: g), (move.w, 'log', lambda *a: None)):
            old = getattr(m, n); setattr(m, n, v); self.addCleanup(setattr, m, n, old)

    def resume(self, c, line, state):
        if self.broken: raise Halt(self.broken, 'no')
        self.assertTrue(self.g.trains[0]['stopped']); line['state'] = 'running'; self.g.trains += [self.g.train(20, NEW), self.g.train(21, NEW)]; merge.State.load('h').save(state='on_trunk')

    def test_with_the_old_station_its_trains_are_parked_before_the_branch_opens(self):
        self.option.plan['own'] = True; self.begin(); self.g.pass_days(30); self.assertEqual((self.phase(), len(self.g.trains)), ('parking', 2)); self.g.trains[0]['load'] = 0
        self.g.pass_days(9); self.assertEqual((self.phase(), len(self.g.trains)), ('trial', 4)); self.g.pass_days(400, 80_000); self.assertEqual((self.phase(), self.old()), ('done', 'moved'))

    def test_a_branch_that_will_not_open_brings_the_old_trains_back(self):
        self.option.plan['own'] = True; self.begin(); self.broken = 'budget'; self.g.trains[0]['load'] = 0; self.g.pass_days(3)
        with self.assertRaises(Halt): self.g.pass_days(6)
        self.assertEqual(self.phase(), 'parking'); self.broken = 'failed'; self.g.pass_days(3); self.assertEqual((self.phase(), self.old(), self.g.trains[0]['stopped']), ('undone', 'running', False))

    def test_a_line_with_new_trains_is_not_judged_yet(self):
        self.assertEqual(len(move.options(self.g, self.g.state)), 1); self.setUp(); self.g.trains.append(dict(self.g.trains[0], id=5, age=200, profit_last=0)); self.assertEqual(move.options(self.g, self.g.state), [])

    def test_a_second_move_at_the_same_look_does_not_stop_the_other_work(self):
        from builder import off
        o = move.options(self.g, self.g.state)[0]; self.begin(); n = len(move.load()['moves'])
        with self.assertRaises(Halt) as h: move.do(self.g, o, self.g.state)
        self.assertFalse(off(h.exception, self.g)); self.assertEqual(len(move.load()['moves']), n)

    def test_a_move_under_way_is_finished_although_no_new_one_may_begin(self):
        self.addCleanup(setattr, move, 'MOVES', move.MOVES); self.begin(); move.MOVES = False; self.assertEqual(move.options(self.g, self.g.state), []); self.g.trains[0]['load'] = 0
        self.g.pass_days(120); self.assertEqual(self.phase(), "trial"); self.g.pass_days(400, 80_000); self.assertEqual((self.phase(), self.old()), ('done', 'moved'))
        self.setUp(); self.assertEqual(move.options(self.g, self.g.state), [])  # not a single one from the start

    def test_a_move_needs_more_trains_and_the_payback_counts_the_idle_time(self):
        o = move.options(self.g, self.g.state)[0]; self.assertAlmostEqual(o.payback, 60 / 70 + 60 / 365, places=3); self.assertIn('2 trains instead of 1', o.text)
        self.option.plan['own'] = True; self.assertAlmostEqual(move.options(self.g, self.g.state)[0].payback, 60 / 70 + 60 / 365 * (1 + 20 / 70), places=3)
        self.assertEqual(move.options(self.g, self.g.state, 1), []); self.g.day = 400; self.option.offer.trains = 1; self.assertEqual(move.options(self.g, self.g.state), [])

    def begin(self): o = move.options(self.g, self.g.state)[0]; self.assertEqual((o.gain, o.price), (70_000, 60_000)); move.do(self.g, o, self.g.state)
    def phase(self): return move.load()['moves'][-1]['phase']
    def old(self): return self.g.state['lines'][1]['state']

    def test_only_clearly_better_moves_are_offered_and_a_no_is_remembered(self):
        self.option.profit = 29_000; self.assertEqual(move.options(self.g, self.g.state), []); self.option.profit = 90_000
        self.assertEqual(move.options(self.g, self.g.state), []); self.g.day = 400; self.assertEqual(len(move.options(self.g, self.g.state)), 1); self.assertEqual(self.g.posts, [])

    def test_also_to_a_station_with_a_separate_way_in_and_out(self):
        (config.DATA / 'line_1.json').write_text(json.dumps({'stations': [{}, {'kind': 'through'}]})); self.assertEqual(len(move.options(self.g, self.g.state)), 1)

    def test_a_branch_at_the_old_station_waits_and_nobody_else_touches_these_lines(self):
        self.assertEqual(move.busy(), set()); m = {'moves': [{'old': 2, 'new': 3, 'phase': 'building'}], 'asked': {}}; move.save(m); self.assertTrue(move.waits(3)); self.assertFalse(move.waits(2)); self.assertEqual(move.busy(), {2, 3})
        m['moves'][0]['phase'] = 'done'; move.save(m); self.assertFalse(move.waits(3)); self.assertEqual(move.busy(), set())

    def test_in_a_whole_move_an_old_train_goes_for_every_new_one_that_has_its_load(self):
        self.begin(); m = move.load(); m['moves'][-1]['whole'] = True; move.save(m); new = move.line(self.g.state, 3); new['stations'] = [OLD[0], NEW[1]]
        guests = [v for v in self.g.trains if v['stops'] == NEW]
        for v in guests: v.update(stops=new['stations'], load=0, last_station=65535)
        old = self.g.trains[0]; old['load'] = 0; self.g.trains += [dict(old, id=100 + i) for i in range(3)]; self.g.pass_days(30); self.assertEqual(self.g.posts.count('to_depot'), 0)
        guests[0].update(load=50, last_station=OLD[0]); self.g.pass_days(30); self.assertEqual((self.g.posts.count('to_depot'), self.old()), (2, 'running'))
        guests[0].update(load=0, last_station=NEW[1]); self.g.pass_days(30); self.assertEqual((self.g.posts.count('to_depot'), self.old()), (2, 'running'))  # the second new one has not had its load yet
        guests[1].update(load=50, last_station=OLD[0]); self.g.pass_days(30); self.assertEqual((self.g.posts.count('to_depot'), self.phase()), (4, 'trial')); self.g.pass_days(150); self.assertEqual((self.phase(), self.old()), ('done', 'moved'))

    def test_old_trains_far_from_a_depot_do_not_keep_the_cargo_for_ever(self):
        self.begin(); m = move.load(); m['moves'][-1]['whole'] = True; move.save(m); new = move.line(self.g.state, 3); new['stations'] = [OLD[0], NEW[1]]
        guests = [v for v in self.g.trains if v['stops'] == NEW]
        for v in guests: v.update(stops=new['stations'], load=0, last_station=65535)
        old = self.g.trains[0]; old['load'] = 0; self.g.trains.append(dict(old, id=100, loading=True, load=10, room=300)); self.g.far = {1}  # the empty one is refused, the one that has just begun to load goes
        guests[0].update(load=0, last_station=NEW[1]); self.g.pass_days(30); self.assertTrue(self.g.trains[-1]['stopped']); self.assertFalse(old['stopped']); self.assertEqual(self.old(), 'running')
        self.g.pass_days(move.HANDOVER); self.assertEqual(self.old(), 'moving'); self.g.far = set(); self.g.pass_days(30); self.assertEqual(self.phase(), 'trial')  # the second new one never had a load

    def test_a_train_that_is_never_seen_empty_goes_with_its_load(self):
        self.begin(); self.g.pass_days(120); self.assertEqual((self.phase(), self.g.posts), ('trial', ['to_depot']))

    def test_a_good_move(self):
        self.begin(); self.assertEqual(move.options(self.g, self.g.state), []); self.assertEqual(self.old(), 'running'); self.g.pass_days(9); self.assertEqual(self.g.posts, [])
        self.g.pass_days(60); self.assertEqual(self.g.posts, []); self.assertEqual(self.old(), 'moving')  # its train is loaded, so it goes on
        self.g.trains[0]['load'] = 0; self.g.pass_days(12); self.assertEqual((self.phase(), self.g.posts), ('trial', ['to_depot']))
        self.g.pass_days(400, 80_000); self.assertEqual((self.phase(), self.old(), self.g.closed), ('done', 'moved', 0)); self.assertAlmostEqual(move.load()['moves'][0]['made'], 80_000, delta=3_000)
        n = len(self.g.posts); self.g.pass_days(60); self.assertEqual(len(self.g.posts), n)

    def trial(self): self.begin(); self.g.trains[0]['load'] = 0; self.g.pass_days(120, 80_000); self.assertEqual(self.phase(), 'trial')
    def is_back(self): self.assertEqual((self.phase(), self.old(), self.g.closed, self.g.trains[0]['stopped'], self.g.state['lines'][2]['state']), ('undone', 'running', 1, False, 'parked'))

    def test_back_when_it_earns_less(self): self.trial(); self.g.pass_days(400, 10_000); self.is_back(); self.assertIn('earned', move.load()['moves'][0]['why'])
    def test_back_when_a_train_stands(self): self.trial(); self.g.pass_days(60, 80_000, stand=(20,)); self.assertEqual(self.phase(), 'trial'); self.g.pass_days(move.JAMMED, 80_000, stand=(20,)); self.is_back(); self.assertIn('stands still', move.load()['moves'][0]['why'])
    def test_a_standing_train_of_the_main_line_is_no_reason(self): self.trial(); self.g.pass_days(180, 80_000, stand=(9,)); self.assertEqual(self.phase(), 'trial')

    def test_a_restart_during_the_trial_keeps_what_was_earned(self):
        self.trial(); self.g.pass_days(200, 80_000); move._watch.clear(); self.g.pass_days(200, 80_000); self.assertAlmostEqual(move.load()['moves'][0]['made'], 80_000, delta=4_000)

    def test_an_interrupted_way_back_is_finished(self):
        self.trial(); real = hook.Hook
        class Broken(real):
            def back(self): raise Halt('stopped', 'STOP')
        hook.Hook = Broken
        with self.assertRaises(Halt): self.g.pass_days(150, stand=(20,))
        self.assertEqual((self.phase(), self.old()), ('undoing', 'running')); self.assertEqual(move.busy(), {2, 3}); hook.Hook = real; self.g.pass_days(3); self.is_back()

    def test_without_room_for_more_trains_no_move_is_planned(self):
        self.g.slots = 0; asked = []; old = move.movable; move.movable = lambda *a: asked.append(a) or []; self.addCleanup(setattr, move, 'movable', old)
        self.assertEqual(move.options(self.g, self.g.state), []); self.assertEqual(asked, [])

    def test_only_the_nearest_main_lines_are_weighed(self):
        for n, x in ((11, 90), (12, 20), (13, 60), (14, 40), (15, 900)): (config.DATA / f'line_{n}.json').write_text(json.dumps({'mainline': {'lanes': {'out': [[x, 10, 0, 0, 0]], 'back': [[x + 50, 10, 0, 0, 0]]}}}))
        self.assertEqual(move.nearest([11, 12, 13, 14, 15], {'tile': [8, 8], 'w': 4, 'h': 4}), [12, 14, 13])
        self.assertEqual(move.nearest([15], {'tile': [8, 8], 'w': 4, 'h': 4}), [])

    def test_a_branch_that_cannot_be_built_changes_nothing(self):
        self.begin(); self.g.state['lines'][2]['state'] = 'given up'; self.g.pass_days(3); self.assertEqual((self.phase(), self.old(), self.g.posts), ('undone', 'running', []))


if __name__ == '__main__': unittest.main()
