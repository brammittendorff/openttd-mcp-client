import json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'trainbot'))
import checkup


def train(i, reliability, breakdowns=3, stops=(1, 2), **k):
    return {'id': i, 'primary': True, 'stops': list(stops), 'reliability': reliability, 'breakdowns': breakdowns, 'tile': [1, 1], 'order': 0, 'orders': 3} | dict.fromkeys(('stopped', 'crashed', 'in_depot', 'to_depot', 'loading', 'lost'), False) | k


class Game:
    def __init__(self, trains, knows=True): self.trains, self.knows, self.day, self.breakdowns = trains, knows, 1, 1
    def status(self): return {'year': 1956, 'month': 1 + self.day // 28, 'day': 1 + self.day % 28, 'limits': {'breakdowns': self.breakdowns}, 'paused': False}
    def vehicles(self): return self.trains
    def cmd(self, name, args, test=True): return {'ok': self.knows}


class CheckUp(unittest.TestCase):
    def setUp(self):
        import routes, strategy
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup); self.sent = []; crew = mock.Mock(); crew._post = lambda cmd: self.sent.append(cmd['args']['vehicle']) or {'ok': True}
        for p in (mock.patch.object(checkup, 'STATE', Path(d.name) / 'checkup.json'), mock.patch.object(strategy, 'crew', lambda *a: crew), mock.patch.object(routes, 'fit', lambda c, v: v['id'] != 99), mock.patch.object(checkup.config, 'STOP', Path(d.name) / 'STOP')): p.start(); self.addCleanup(p.stop)
        self.state = {'own': True, 'lines': [{'id': 1, 'state': 'running', 'stations': [1, 2], 'double': False}]}

    def test_the_worst_train_of_a_line_goes_first_and_not_all_at_once(self):
        g = Game([train(i, 30 - i) for i in range(1, 8)]); self.assertTrue(checkup.step(g, self.state)); self.assertEqual(self.sent, [7])
        self.assertFalse(checkup.step(g, self.state)); g.day += checkup.EVERY; checkup.step(g, self.state); self.assertEqual(self.sent, [7, 6])  # not the same one again so soon
        g.trains[4]['to_depot'] = True; g.day += checkup.EVERY; self.assertFalse(checkup.step(g, self.state)); self.assertEqual(self.sent, [7, 6])  # one is still on its way

    def test_who_does_not_go(self):
        for v in (train(1, 80), train(1, 10, 0), train(1, 10, stopped=True), train(1, 10, loading=True), train(1, 10, lost=True), train(1, 10, to_depot=True), train(1, 10, stops=(1, 7)), train(99, 10)):
            checkup.STATE.unlink(missing_ok=True); self.assertFalse(checkup.step(Game([v]), self.state)); self.assertEqual(self.sent, [])
        checkup.STATE.unlink(missing_ok=True); self.assertFalse(checkup.step(Game([train(1, 10)], knows=False), self.state))  # an older client
        g = Game([train(1, 10)]); g.breakdowns = 0; self.assertFalse(checkup.step(g, self.state))


class SecondCheckUp(unittest.TestCase):
    def test_a_line_that_wears_out_passes_a_depot_after_unloading(self):
        import jams, routes, strategy
        V = [train(i, r) for i, r in enumerate((0, 10, 20, 90, 90, 90))]; posts = []; crew = mock.Mock()
        def post(cmd):
            posts.append(cmd['args'])
            for v in V: v['orders'] = 4  # they share their orders
            return {'ok': True}
        crew._post = post; crew._vehicle = lambda i: V[i]; crew._wait = lambda f: f(); q = {'id': 1, 'state': 'running', 'double': True, 'src': 5, 'stations': [1, 2], 'a': 'A', 'b': 'B'}
        land = mock.Mock(at={(5, 5): 2, (9, 9): 1}); land.reach = lambda starts: ({}, {(6, 5): 4, (7, 5): 8, (90, 5): 99}); land.from_depot = lambda t: {1} if t != (6, 5) else set()
        with mock.patch.object(jams, 'renewing', lambda: set()), mock.patch.object(routes, 'look', lambda c: land), mock.patch.object(strategy, 'crew', lambda *a: crew):
            self.assertIs(checkup.second(None, {'lines': [q]}, V), q); self.assertEqual(posts, [{'vehicle': 0, 'position': 3, 'tile': [7, 5]}])  # from the first depot there is no way to the source
            self.assertIsNone(checkup.second(None, {'lines': [q]}, V)); self.assertEqual(len(posts), 1)  # once
            for v, r in zip(V, (0, 90, 90, 90, 90, 90)): v.update(orders=3, reliability=r)
            self.assertIsNone(checkup.second(None, {'lines': [q]}, V))  # one worn train is no reason

    def test_positions_with_two_check_ups(self):
        import routes
        for orders, unload in ((2, 1), (3, 2), (4, 2)): self.assertEqual(routes.unload({'orders': orders}), unload)
        self.assertEqual([routes.after({'orders': 4, 'order': n}) for n in range(4)], [0, 2, 2, 0]); v = {'orders': 4, 'order': 3, 'stops': [7, 8]}
        self.assertEqual(routes.goals(v), {0: 7, 2: 8}); self.assertEqual(routes.onward(v, {7, 8}), 0); self.assertEqual(routes.onward(v, {8}), 2)


if __name__ == '__main__': unittest.main()
