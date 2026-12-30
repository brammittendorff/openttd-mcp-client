"""Bringing the lines of one cargo together: the choice and the steps, with a pretend world. Nothing here touches a game."""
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


class Gather(unittest.TestCase):
    """Three mines with a line each. Line 1 is the best main line; what a branch brings is set by each test in self.at[(main, line)] = (profit, capital)."""

    def setUp(self):
        for f in config.DATA.glob('*.json'): f.unlink()
        self.day, self.log, self.moved, self.sold, self.wide = 0, [], [], [], 0; self.earn = {1: 100_000, 2: 30_000, 3: 5_000}
        self.state = {'lines': [line(1, 11, 21, 1), line(2, 12, 22, 1), line(3, 13, 22, 1, double=False)]}
        self.at = {(1, 2): (60_000, 100_000), (1, 3): (6_000, 50_000), (2, 1): (50_000, 50_000), (2, 3): (6_000, 40_000)}
        self.vs = [{'id': n, 'stops': [2 * n, 2 * n + 1], 'stopped': False, 'in_depot': False} for n in (1, 2, 3)]; self.world = N(cargos={1: {'name': 'Coal'}}, spendable=10 ** 7, trains=self.vs, status={}, industries=[], stations=[])
        def compare(c, w, s, lines, say):
            rows = [(self.earn[q['id']] + sum(self.at.get((q['id'], o['id']), (0, 0))[0] for o in lines if o is not q), q, {o['id']: (self.earn[o['id']], 0, 0) for o in lines if o is not q}) for q in lines if q['double']]
            return (sorted(rows, key=lambda r: -r[0]), 1) if rows else []
        def plan_one(c, w, s, main, q, say):
            r = self.at.get((main['id'], q['id'])); r or say(f"{q['a']}: no flat land")
            return r and N(profit=r[0], capital=r[1], cargo=1, reason='near', plan={}, offer=N(first=60, trains=2))
        for m, n, v in ((gather, 'compare', compare), (gather, 'plan_one', plan_one), (gather, 'World', lambda c: self.world), (move, 'earns', lambda w, q: self.earn[q['id']]), (strategy, 'flush', lambda w: w.spendable > 10 ** 6),
                        (strategy, 'renews', lambda s: True), (strategy, 'crew', lambda *a: None), (renewal, '_post', lambda b, name, vehicle: (self.sold.append((name, vehicle)), self.vs.remove(next(v for v in self.vs if v['id'] == vehicle)))),
                        (gather, 'widen', lambda *a: setattr(self, 'wide', self.wide + 1)), (move, 'do', self.do), (gather.w, 'log', self.log.append)):
            old = getattr(m, n); setattr(m, n, v); self.addCleanup(setattr, m, n, old)
        for q in self.state['lines']: (config.DATA / f"line_{q['id']}.json").write_text(json.dumps({'stats': {'distance': 100}, 'stations': [{}, {}]}))

    def do(self, c, option, state):
        self.moved.append(option.data['old']); self.assertTrue(option.data['whole']); m = move.load(); m['moves'].append({'old': option.data['old'], 'new': 9, 'phase': 'building', 'whole': True}); move.save(m)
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

    def test_a_source_that_only_loses_stays_apart_with_its_figures(self):
        self.at[1, 3] = (-2_000, 50_000); self.step(); r = gather.load()['groups'][0]; self.assertEqual(r['todo'], [2]); self.assertIn('lose 2,000', r['apart']['3']); self.assertTrue(self.said('Mine 3 stays apart'))

    def test_a_small_loss_is_carried_by_the_whole_but_not_a_worse_whole(self):
        self.at[1, 3] = (1_000, 50_000); self.step(); self.assertEqual(gather.load()['groups'][0]['todo'], [2, 3])  # 110,000 less over 15 years against 350,000 more
        self.setUp(); self.at[1, 2] = (31_000, 100_000); self.at[1, 3] = (1_000, 50_000); self.at[2, 1] = (50_000, 0); self.at.pop((2, 3)); self.step(); self.assertEqual(gather.load()['groups'], [])
        self.assertTrue(self.said('worse than now'))

    def test_what_is_left_comes_together_among_itself(self):
        self.at = {(2, 3): (12_000, 40_000)}; self.step(); g = gather.load()['groups']; self.assertEqual([(r['main'], r['todo']) for r in g], [(2, [3])]); self.assertTrue(self.said('no way to Plant 21: no flat land'))

    def test_waits_for_money_and_skips_lines_in_trouble(self):
        self.world.spendable = 1; self.step(3); self.assertEqual(gather.load()['groups'], []); self.world.spendable = 10 ** 7; self.at[1, 3] = (10_000, 50_000)
        self.state['lines'][1]['trouble'] = 'Mine 2 has closed'; self.step(); self.assertTrue(self.said('Mine 2 has closed')); self.assertEqual(gather.load()['groups'][0]['todo'], [3])

    def test_old_trains_are_sold_only_after_the_move_is_done_and_only_from_a_depot(self):
        self.step(3); self.state['lines'][1]['state'] = 'moved'; self.phase('trial'); self.vs[1].update(stopped=True, in_depot=True); gather.retire(self, self.state); self.assertEqual(self.sold, [])
        self.phase('done'); self.vs[1]['in_depot'] = False; gather.retire(self, self.state); self.assertEqual(self.sold, []); self.vs[1]['in_depot'] = True; gather.retire(self, self.state); self.assertEqual(self.sold, [('sell', 2)])
        gather.retire(self, self.state); self.assertEqual(len(self.sold), 1); self.assertEqual({v['id'] for v in self.vs}, {1, 3})

    def test_a_long_train_station_with_its_own_way_out_takes_more(self):
        a, b = merge.Load(0, {5: (0, 2)}), merge.Load(0, {5: (0, 2)}, {5}); self.assertGreater(b.most(5, 7, 112), 1.5 * a.most(5, 7, 112)); self.assertAlmostEqual(b.most(5, 7, 112) * 30.4 / merge.USE, 5.0, places=1)


    def test_a_queue_at_an_almost_empty_station_does_not_make_it_full(self):
        plan = {'stations': [{}, {'kind': 'through', 'platforms': 2, 'exit': 0, 'axis': 0, 'length': 7, 'tile': [50, 50]}], 'stats': {'distance': 200}}; w = N(trains=[{'id': i, 'stops': [2, 3], 'length': 48, 'engine': 1, 'stopped': False, 'tile': [1, 1], 'last_station': 2} for i in range(4)], engines=[{'id': 1, 'speed': 112}])
        meter = lambda n: {'since': 0, 'seen': 74 * 304, 'arrived': n, 'waited': 74 * 12 * n}; old = stations.waits_for_platform; stations.waits_for_platform = lambda *a: True; self.addCleanup(setattr, stations, 'waits_for_platform', old)
        self.assertLess(stations.fullness(w, 3, {}, 1, plan, meter(14))['full'], .25); self.assertGreaterEqual(stations.fullness(w, 3, {}, 1, plan, meter(45))['full'], stations.WARN)


if __name__ == '__main__': unittest.main()
