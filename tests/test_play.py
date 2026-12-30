"""Tests for coming back into the game: strategy.play() with watch.Rejoin. The game, the client and the clock are fake."""
import contextlib, os, tempfile, unittest
from pathlib import Path

os.environ |= {'OTTD_SERVER': '127.0.0.1:3999', 'OTTD_COMPANY': '3'}
import test_watch as base
import bridge_client, config, strategy, watch
from bridge_client import BridgeError, Slow
from builder import Halt

OUT = {'in_game': False, 'networking': False, 'company': 255}


class System(base.FakeSystem):
    keeper = False; reason = ''; since = 0
    def begin(self): pass
    @contextlib.contextmanager
    def alone(self): yield not self.keeper
    def keeping(self): return self.keeper
    def gave_up(self): return self.reason
    def give_up(self, why): self.wrote = why
    def inside(self): return self.state == self.playing()


class Rejoining(unittest.TestCase):
    def setUp(self):
        self.x, self.said = System(), []; self.r = watch.Rejoin(self.said.append, self.x); self.addCleanup(setattr, bridge_client, 'LIMIT', bridge_client.LIMIT); self.x.t = 1000

    def back(self, most=20_000):
        end = self.x.t + most
        def sleep(n):
            self.x.t += max(1, n); self.tick()
            if self.x.t > end: raise TimeoutError
        t = self.x.t; why = self.r('gone', sleep); return why, self.x.t - t
    def tick(self): pass

    def test_a_client_that_is_gone_starts_at_once(self):
        why, took = self.back(); self.assertIsNone(why); self.assertEqual(len(self.x.starts), 1); self.assertLess(took, 10)

    def test_a_server_that_is_away_gets_growing_pauses_and_no_client(self):
        self.x.doors = 'offline'
        with self.assertRaises(TimeoutError): self.back(3000)
        self.assertEqual(self.x.starts, []); self.assertTrue(any('trying again in 160 s' in s for s in self.said)); self.x.doors = 'open'; self.assertIsNone(self.back()[0]); self.assertEqual(len(self.x.starts), 1)

    def test_kicked_or_banned_is_the_end(self):
        self.x.pid, self.x.state, self.x.log = 1, OUT, 'Server error 12: kicked\nKick message: go away\n'; why, _ = self.back(); self.assertIn('go away', why); self.assertEqual((self.x.starts, self.x.stops), ([], 1)); self.assertEqual(self.x.wrote, why)
        self.x.log = ''; self.x.doors = 'banned'; self.x.pid = None; self.assertIn('banned', self.back()[0]); self.assertEqual(self.x.starts, [])

    def test_a_full_server_is_asked_every_ten_minutes_only(self):
        self.x.pid, self.x.state, self.x.log = 1, OUT, 'Server error 14: The server is full\n'
        def tick(): self.x.doors = 'open' if self.x.t > 3000 else 'full'
        self.tick = tick; why, took = self.back(); self.assertIsNone(why); self.assertGreater(took, 1900); self.assertEqual(len(self.x.starts), 1); self.assertTrue(any('full; trying again in 600 s' in s for s in self.said))

    def test_too_many_commands_once_more_and_not_a_third_time(self):
        self.x.pid, self.x.state, self.x.log = 1, OUT, 'Server error 15: too many commands\n'; why, took = self.back(); self.assertIsNone(why); self.assertGreaterEqual(took, 600); self.assertEqual(bridge_client.LIMIT, 6)
        self.x.state, self.x.log = OUT, 'Server error 15: too many commands\n'; self.assertIn('too many commands', self.back()[0]); self.assertEqual(len(self.x.starts), 1)

    def test_soon_out_again_means_longer_pauses(self):
        for _ in range(4): self.x.pid = None; self.back()
        self.assertGreaterEqual(self.x.starts[-1] - self.x.starts[-2], 40); self.x.t += 1000; self.x.pid = None; self.assertLess(self.back()[1], 10)

    def test_the_keeper_does_the_work_when_it_runs(self):
        self.x.keeper, self.x.state = True, None
        def tick():
            if self.x.t > 1100: self.x.state = self.x.playing()
        self.tick = tick; self.assertIsNone(self.back()[0]); self.assertEqual(self.x.starts, []); self.x.state, self.x.reason, self.tick = None, 'kicked', lambda: None; self.assertEqual(self.back()[0], 'kicked')

    def test_stop_ends_the_waiting(self): self.x.doors, self.x.stop_file = 'offline', True; self.assertIsNone(self.back()[0]); self.assertEqual(self.x.starts, [])

    def test_a_fresh_client_has_an_empty_queue(self): bridge_client._queues[config.PORT] = q = bridge_client.Queue(); q.waiting = 9; self.back(); self.assertNotIn(config.PORT, bridge_client._queues)

    def test_old_lines_in_the_log_do_not_count(self):
        d = Path(tempfile.mkdtemp()); old = watch.HERE; watch.HERE = d; self.addCleanup(setattr, watch, 'HERE', old); f = d / 'client.log'; f.write_text('Server error 12: long ago\n'); x = watch.System(); x.begin()
        self.assertEqual(x.log_text(), ''); f.write_text(f.read_text() + 'Server error 3: lost\n'); self.assertIsNone(watch.verdict(x.log_text())); f.write_text('Server error 12: x\n'); self.assertIn('kicked', watch.verdict(x.log_text()))


class Client:
    _sock = 1
    def __enter__(self): return self
    def __exit__(self, *_): pass


class Playing(unittest.TestCase):
    """play() itself: what a look throws, and what happens then."""

    def setUp(self):
        d = Path(tempfile.mkdtemp()); self.steps, self.seen, self.why, self.answer = [], [], [], None; self.c = Client(); self.door = None
        for o, k, v in ((config, 'DATA', d), (config, 'STOP', d / 'STOP'), (strategy, 'start', lambda c, act: self.do('start')), (strategy, 'watch', lambda c, s, last: last), (strategy, 'grow', lambda c, s, m: self.do('grow')),
                        (strategy, 'load', lambda: {'lines': []}), (strategy.w, 'log', lambda *a: None), (strategy, 'POOL', type('P', (), {'shutdown': lambda *a, **k: None}))):
            self.addCleanup(setattr, o, k, getattr(o, k)); setattr(o, k, v)

    def do(self, name):
        self.seen.append(name); e = self.steps.pop(0) if self.steps else None
        if e is None: config.STOP.write_text('')
        elif e is not True: raise e
        return True

    def connect(self):
        if self.door: e, self.door = self.door, None; raise e
        return self.c, {}

    def play(self, steps, **k):
        self.steps = steps
        def rejoin(why): self.why.append(why); return self.answer
        return strategy.play(self.connect, True, pause=.01, rejoin=rejoin, **k)

    def test_a_link_lost_while_building_the_first_line(self): self.assertEqual(self.play([BridgeError('gone'), True, True]), 0); self.assertEqual(self.why, ['gone']); self.assertEqual(self.seen, ['start', 'start', 'grow', 'grow'])
    def test_a_link_lost_later(self): self.assertEqual(self.play([True, ConnectionError('gone'), True]), 0); self.assertEqual(self.seen, ['start', 'grow', 'grow', 'grow'])
    def test_it_stays_away_when_told(self): self.answer = 'The server has banned the bot'; self.assertEqual(self.play([True, BridgeError('gone')]), 2); self.assertEqual(self.seen, ['start', 'grow'])

    def test_a_link_that_broke_inside_a_halt(self):
        def grow(c, s, m):
            if len(self.seen) == 1: self.c._sock = None; self.seen.append('halt'); raise Halt('uncertain', 'no reply')
            self.c._sock = 1; self.do('grow')
        strategy.grow = grow; self.assertEqual(self.play([True]), 0); self.assertEqual(self.why, ['no reply'])

    def test_out_of_the_game_while_the_client_still_runs(self):
        def grow(c, s, m):
            if len(self.seen) == 1: self.door = SystemExit('The bot is not in a game yet.'); self.seen.append('out'); raise Halt('refused', 'not in a game')
            self.do('grow')
        strategy.grow = grow; self.assertEqual(self.play([True]), 0); self.assertEqual(self.why, ['The bot is not in a game yet.'])

    def test_a_slow_server_is_no_reason_to_leave(self): self.assertEqual(self.play([Slow('slow'), True, Slow('slow'), True]), 0); self.assertEqual(self.why, []); self.assertEqual(self.seen, ['start', 'start', 'grow', 'grow', 'grow'])

    def test_the_first_time_the_user_must_see_what_is_wrong(self):
        self.door = SystemExit('not started yet')
        with self.assertRaises(SystemExit): self.play([])
        self.assertEqual(self.why, [])


if __name__ == '__main__': unittest.main()
