import json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'trainbot'))
import checkup


def train(i, reliability, breakdowns=3, stops=(1, 2), **k):
    return {'id': i, 'primary': True, 'stops': list(stops), 'reliability': reliability, 'breakdowns': breakdowns, 'tile': [1, 1], 'order': 0} | dict.fromkeys(('stopped', 'crashed', 'in_depot', 'to_depot', 'loading', 'lost'), False) | k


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
        self.state = {'own': True, 'lines': [{'state': 'running', 'stations': [1, 2]}]}

    def test_the_worst_train_of_a_line_goes_first_and_not_all_at_once(self):
        g = Game([train(i, 30 - i) for i in range(1, 8)]); self.assertTrue(checkup.step(g, self.state)); self.assertEqual(self.sent, [7])
        self.assertFalse(checkup.step(g, self.state)); g.day += checkup.EVERY; checkup.step(g, self.state); self.assertEqual(self.sent, [7, 6])  # not the same one again so soon
        g.trains[4]['to_depot'] = True; g.day += checkup.EVERY; self.assertFalse(checkup.step(g, self.state)); self.assertEqual(self.sent, [7, 6])  # one is still on its way

    def test_who_does_not_go(self):
        for v in (train(1, 80), train(1, 10, 0), train(1, 10, stopped=True), train(1, 10, loading=True), train(1, 10, lost=True), train(1, 10, to_depot=True), train(1, 10, stops=(1, 7)), train(99, 10)):
            checkup.STATE.unlink(missing_ok=True); self.assertFalse(checkup.step(Game([v]), self.state)); self.assertEqual(self.sent, [])
        checkup.STATE.unlink(missing_ok=True); self.assertFalse(checkup.step(Game([train(1, 10)], knows=False), self.state))  # an older client
        g = Game([train(1, 10)]); g.breakdowns = 0; self.assertFalse(checkup.step(g, self.state))


if __name__ == '__main__': unittest.main()
