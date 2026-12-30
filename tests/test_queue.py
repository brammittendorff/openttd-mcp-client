"""Tests for the command queue in bridge_client.py against a small game on loopback that counts what waits, as a real server does."""
import json, socket, sys, tempfile, threading, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'trainbot'))
import bridge_client as bc  # noqa: E402


class Server:
    """Carries out `rate` commands per question, in order. More than 16 waiting: the player is out."""

    def __init__(self, rate=1):
        self.rate, self.queue, self.done, self.money, self.tick, self.most, self.kicked, self.paused, self.networking, self.marks = rate, [], [], 100_000, 5, 0, False, False, True, 0
        self.lose = False
        self.door = socket.create_server(('127.0.0.1', 0)); self.port = self.door.getsockname()[1]; threading.Thread(target=self.serve, daemon=True).start()

    def post(self, c):
        if c['name'] == 'bad': return {'ok': False, 'error': 'no'}
        if len(self.queue) >= 16: self.kicked = True
        self.queue.append(c); self.most = max(self.most, len(self.queue)); self.marks += c['name'] == 'renew'; return {'ok': True, 'cost': 1, 'posted': True}

    def answer(self, r):
        self.tick += 1
        for c in [] if self.paused else self.queue[:self.rate]:
            if c['name'] == 'renew': self.money = min(c['args']['value'], 2_000_000)   # as the game does
            else: self.done.append(c['args']['n'])
        if not self.paused: del self.queue[:self.rate]
        if r.get('op') == 'status': return {'ok': True, 'in_game': True, 'networking': self.networking, 'tick': self.tick, 'paused': self.paused, 'renew': {'engine_renew_money': self.money}}
        if r.get('op') == 'gone': return {'ok': False, 'error': 'not in a game'}
        if r.get('op') == 'post_many': return {'ok': True, 'results': [self.post(c) for c in r['cmds']]}
        if r.get('op') == 'cmd': return {'ok': True, 'cost': 1} if r['test'] else self.post(r)
        return {'ok': True}

    def serve(self):
        while True:
            try: s, _ = self.door.accept()
            except OSError: return  # the test is over
            f = s.makefile('rw')
            for line in f:
                a = self.answer(json.loads(line))
                if self.lose and a.get('posted'): break
                f.write(json.dumps(a) + '\n'); f.flush()
            f.close(); s.close()


class Queue(unittest.TestCase):
    def start(self, **k):
        self.s = Server(**k); self.token = Path(tempfile.mkdtemp()) / 'token.txt'; self.token.write_text('x'); self.addCleanup(self.s.door.close); self.addCleanup(bc.forget, self.s.port); return self.link()

    def link(self): c = bc.BridgeClient(self.s.port, self.token); c.patience = .3; self.addCleanup(c.close); return c
    def cmds(self, a, b): return [{'name': 'x', 'args': {'n': i}} for i in range(a, b)]

    def test_never_too_many_wait_whoever_sends_them(self):
        c = self.start(rate=1); c.patience = 20
        for i in range(0, 60, 12): c.call('post_many', cmds=self.cmds(i, i + 12))
        for i in range(60, 100): c.cmd('x', {'n': i}, test=False)
        c.settle(); self.assertEqual(self.s.done, list(range(100))); self.assertLessEqual(self.s.most, bc.LIMIT + 1); self.assertFalse(self.s.kicked)

    def test_a_large_batch_is_cut(self):
        c = self.start(rate=1); c.patience = 20; self.assertEqual(len(c.call('post_many', cmds=self.cmds(0, 40))['results']), 40); c.settle(); self.assertEqual(self.s.done, list(range(40))); self.assertFalse(self.s.kicked)

    def test_a_dead_slow_server_gets_no_more_and_one_marker_only(self):
        c = self.start(rate=0); c.call('post_many', cmds=self.cmds(0, 12))
        for _ in range(5):
            with self.assertRaises(bc.Slow): c.cmd('x', {'n': 12}, test=False)
            c.close(); c = self.link()  # the next look has a new connection
        self.assertEqual((len(self.s.queue), self.s.marks), (13, 1)); self.s.rate = 1; c.patience = 20; c.cmd('x', {'n': 12}, test=False); c.settle(); self.assertEqual(self.s.done, list(range(13)))

    def test_seen_needs_no_marker(self):
        c = self.start(rate=99)
        for i in range(0, 48, 12): c.call('post_many', cmds=self.cmds(i, i + 12)); c.status(); bc.seen(c)
        self.assertEqual(self.s.marks, 0)

    def test_out_of_the_game_is_told_apart(self):
        with self.assertRaises(bc.Out): self.start().call('gone')

    def test_connect_leaves_no_link_behind(self):
        import bot, config; self.start().close(); old = config.SERVER, config.PORT, config.TOKEN_FILE; config.SERVER, config.PORT, config.TOKEN_FILE = '127.0.0.1:1', self.s.port, self.token
        def back(): config.SERVER, config.PORT, config.TOKEN_FILE = old
        self.addCleanup(back); links = []; real = bc.BridgeClient.close; bot.BridgeClient.close = lambda c: (links.append(c), real(c)); self.addCleanup(setattr, bc.BridgeClient, 'close', real)
        with self.assertRaises(SystemExit): bot.connect()
        self.assertEqual(len(links), 1); self.assertIsNone(links[0]._sock)

    def test_refused_commands_do_not_count(self):
        c = self.start(rate=0)
        for _ in range(30): c.cmd('bad', {}, test=False)
        c.call('post_many', cmds=[{'name': 'bad', 'args': {}}] * 12); self.assertEqual(c.queue.waiting, 0)

    def test_a_lost_reply_counts(self):
        c = self.start(rate=0); self.s.lose = True
        with self.assertRaises(bc.BridgeError): c.cmd('x', {'n': 1}, test=False)
        self.assertEqual(c.queue.waiting, 1)

    def test_a_marker_does_not_count_while_the_game_is_paused(self):
        c = self.start(rate=0); c.call('post_many', cmds=self.cmds(0, 12)); self.s.paused = True
        with self.assertRaisesRegex(bc.Slow, 'paused'): c.cmd('x', {'n': 12}, test=False)
        self.assertEqual(self.s.marks, 0)

    def test_without_a_server_nothing_waits(self):
        c = self.start(rate=0); self.s.networking = False
        for i in range(0, 36, 12): self.s.queue.clear(); c.call('post_many', cmds=self.cmds(i, i + 12))
        self.assertEqual(self.s.marks, 0)

    def test_an_older_game_forgets_the_marker(self):
        c = self.start(rate=0); c.call('post_many', cmds=self.cmds(0, 12))
        with self.assertRaises(bc.Slow): c.settle()
        self.s.tick = 0; self.s.queue.clear(); c.settle(); self.assertEqual(c.queue.waiting, 0)

    def test_the_setting_moves_by_one_pound_only(self):
        c = self.start(rate=1); c.patience = 20
        for _ in range(4): c.call('post_many', cmds=self.cmds(0, 12)); c.settle()
        self.assertEqual(self.s.money, 100_000); c.cmd('renew', {'what': 'engine_renew_money', 'value': 500_000}, test=False); c.settle(); self.assertEqual(self.s.money, 500_001)

    def test_the_setting_at_its_highest_amount(self):
        """A rich company: the game cuts the amount off at two million, so one pound more never came back and every wait ended in 'the server is slow'."""
        for first in (2_000_000, 5_000_000):
            c = self.start(rate=3); c.patience = 5
            c.cmd('renew', {'what': 'engine_renew_money', 'value': first}, test=False)
            for _ in range(5): c.call('post_many', cmds=self.cmds(0, 12)); c.settle(); self.assertEqual(c.queue.waiting, 0); self.assertLessEqual(abs(self.s.money - 2_000_000), 2)

    def test_track_is_laid_one_batch_at_a_time(self):
        """pipe.py: after six seconds without a sign of the first batch the second one was sent all the same."""
        import types, pipe
        from builder import Halt
        class Base:
            def _load(self, steps): pass
            def _guard(self): return {'money': 10 ** 6, 'company': 0}
            def _afford(self, *a): pass
            def _log(self, **k): pass
            def _forbidden(self, s): return False
            def _check_stop(self): pass
        laid = lambda s: s['args']['n'] in self.s.done
        class Pipe(pipe.PipeMixin, Base):
            _load = Base._load; exists = staticmethod(laid)
        c = self.start(rate=0); b = Pipe(); b.c, b.spent, b.posted, b.count, b.mine = c, 0, 0, {'built': 0, 'existing': 0}, []; c.test_many = lambda cmds: [{'ok': True, 'cost': 1}] * len(cmds)
        clock = [0]; old = pipe.time, pipe.run_command; self.addCleanup(lambda: (setattr(pipe, 'time', old[0]), setattr(pipe, 'run_command', old[1])))
        def tick(): clock[0] += 1; return clock[0]
        pipe.time = types.SimpleNamespace(monotonic=tick, sleep=lambda n: None); pipe.run_command = lambda g: {'name': 'x', 'args': g[0]['args']}
        steps = [{'name': 'track', 'args': {'n': i, 'tile': [i, 0], 'track': 0}} for i in range(30)]
        with self.assertRaises(Halt) as h: b._batch(0, [[s] for s in steps])
        self.assertEqual(h.exception.status, 'slow'); self.assertEqual([q['args']['n'] for q in self.s.queue if q['name'] == 'x'], list(range(12)))  # the first batch and nothing after it
        self.s.rate = 3; c.patience = 20; b._batch(0, [[s] for s in steps]); self.assertLessEqual(self.s.most, 13); self.assertEqual(self.s.done, list(range(30)))  # the next look goes on where it was


if __name__ == '__main__': unittest.main()
