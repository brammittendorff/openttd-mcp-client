"""Tests for tracks.py and merge.py on a small invented map. No real game is contacted."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.TemporaryDirectory()
os.environ.update(BOT_DATA=TMP.name, OTTD_SERVER='127.0.0.1:3999', OTTD_COMPANY='3', BOT_LINE_BUDGET='5000000', BOT_RESERVE='1000')
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'trainbot'))
import numpy as np

import hook
import merge
import planner
import tracks
from builder import SIGNAL_BIT, SIGNAL_MASK, Halt
from planner import DX, DY, TRACK

ME, W, H = 2, 260, 160
KEYS = planner.NAMES


class Game:
    """Enough of the bridge: a flat map, instant commands, trains that only stand where a test puts them."""

    def __init__(self):
        self.m = np.zeros((H, W, 9), int); self.m[..., 0] = 0; self.m[..., 1] = self.m[..., 8] = 1; self.m[..., 3] = 16
        self.st, self.veh, self.posts, self.money, self.company, self.tick, self.after, self.full = [], [], [], 10_000_000, ME, 0, None, []

    # -- building the scene
    def rail(self, x, y, track): r = self.m[y, x]; r[6] = (r[6] if r[0] == 0x10 else 0) | 1 << track; r[0], r[3] = 0x10, ME

    def way(self, points):
        """Track over straight legs of tiles between corner points; every step is one edge."""
        d = None; path = []
        for (x, y), (u, v) in zip(points, points[1:]):
            e = next(i for i in range(4) if DX[i] == np.sign(u - x) and DY[i] == np.sign(v - y)); d = e if d is None else d
            for k in range(abs(u - x) + abs(v - y)):
                X, Y = x + DX[e] * k, y + DY[e] * k; self.rail(X, Y, TRACK[d, e]); path.append((int(X), int(Y), d, e)); d = e
        X, Y, d, e = path[12]; self.m[Y, X][[4, 6]] = [SIGNAL_BIT[TRACK[d, e], e] << 4, 0x40 | 1 << TRACK[d, e]]; return path  # one-way

    def station(self, sid, x, y, w=5, h=2):
        self.st.append({'id': sid, 'name': f'S{sid}', 'tile': [x, y], 'w': w, 'h': h})
        for i in range(x, x + w):
            for j in range(y, y + h): self.m[j, i] = [0x50, 1, sid, ME, 0, 0, 0 if w >= h else 1, 0, 1]

    def train(self, i, a, tile=(1, 1), **kw):
        self.veh.append({'id': i, 'primary': True, 'last_station': a, 'shared': kw.pop('shared', i), 'tile': list(tile), 'parts': 10, 'engine': 1, 'crashed': False, 'loading': False,
                         'stopped': False, 'in_depot': False, 'profit': 0, 'orders': 2, 'to_depot': False} | kw)

    def grid(self): return {k: self.m[..., i].copy() for i, k in enumerate(KEYS)}

    # -- the bridge
    def status(self): self.tick += 74; return {'ok': True, 'in_game': True, 'networking': True, 'company': self.company, 'money': self.money, 'server_address': '127.0.0.1:3999', 'tick': self.tick, 'map': [W, H]}
    def stations(self): return self.st
    def vehicles(self): return [dict(v) for v in self.veh]
    def engines(self): return [{'id': i, 'name': n, 'wagon': i > 1, 'railtypes': 15, 'cargo': cargo, 'speed': 200, 'capacity': 40, 'cost': 50} for i, n, cargo in ((1, 'E', 0), (2, 'Pax', 0), (3, 'Mail', 2), (4, 'Coal', 1))]
    def tiles(self, x, y, w=1, h=1): return [list(map(int, self.m[j, i])) for j in range(y, y + h) for i in range(x, x + w)]

    def _exchange(self, r): return {'ok': True, 'tiles': self.tiles(r['x'], r['y'], r['w'], r['h'])}

    def call(self, op, **k):
        if op == 'tiles_at': return {'tiles': [self.tiles(*t)[0] for t in k['list']]}
        if op == 'railtypes': return {'types': [[True, 3] if self.tiles(*t)[0][0] >> 4 in (1, 9) else None for t in k['list']]}
        if op == 'towns': return {'towns': [{'name': 'Newtown', 'tile': [120, 75], 'population': 5000}]}
        if op == 'houses': return {'houses': [[x, y, 90, 0, 0, True] for x, y in ((117, 74), (122, 76), (121, 73))]}
        if op == 'post_many': return {'results': [self.cmd(q['name'], q['args'], False) for q in k['cmds']]}
        if op == 'cargos': return {'cargos': [{'id': 0, 'label': 'PASS'}, {'id': 2, 'label': 'MAIL'}]}
        raise KeyError(op)

    def test_many(self, cmds): return [self.cmd(q['name'], q['args']) for q in cmds]

    def cmd(self, name, a, test=True):
        if name in ('buy', 'clone', 'attach', 'order_station', 'order_service', 'start_stop', 'to_depot'): return {'ok': True, 'cost': 50} if test else self.trains(name, a)
        x, y = a['tile']; r = self.m[y, x]; k = r[0] >> 4
        if name in ('station', 'depot') and k not in (0, 4): return {'ok': False, 'error': 'in the way'}
        if name in ('track', 'track_line'):
            T = [(x, y)] if name == 'track' else [(i, j) for i in range(min(x, a['end'][0]), max(x, a['end'][0]) + 1) for j in range(min(y, a['end'][1]), max(y, a['end'][1]) + 1)]
            if name == 'track_line' and a['track'] > 1: return {'ok': False, 'error': 'no diagonal runs in this test'}
            if any(self.m[j, i][0] >> 4 not in (0, 1, 4) or self.m[j, i][0] == 0x10 and self.m[j, i][3] != ME for i, j in T): return {'ok': False, 'error': 'in the way'}
            if all(self.m[j, i][0] == 0x10 and self.m[j, i][6] >> a['track'] & 1 for i, j in T): return {'ok': False, 'error': 'already built'}
        elif name == 'signal':
            if k != 1 or not r[6] >> a['track'] & 1: return {'ok': False, 'error': 'no track'}
        elif name == 'remove_track':
            if k != 1 or not r[6] >> a['track'] & 1: return {'ok': False, 'error': 'no track'}
            if any(v['tile'] == [x, y] for v in self.veh): return {'ok': False, 'error': 'train in the way'}
        if test: return {'ok': True, 'cost': 100}
        self.posts.append((name, x, y, a.get('track'))); self.money -= 100
        if name in ('track', 'track_line'):
            for i, j in T: self.rail(i, j, a['track'])
        elif name == 'remove_track':
            r[6] &= ~(1 << a['track'])
            if not r[6] & 63: r[:] = [0, 1, 0, 16, 0, 0, 0, 0, 1]
        elif name == 'signal':
            mask = SIGNAL_MASK[a['track']]; bits, low = r[4] >> 4 & mask, mask & -mask; high = mask & ~low
            bits = (low if bits == high else high) if bits else (low if a.get('cycles') else high); r[4], r[6] = ((r[4] >> 4 & ~mask) | bits) << 4, r[6] | 0x40
        elif name == 'lower':
            (u, v) = a['end']; self.m[y:v + 1, x:u + 1, 1] -= 1
            for j in range(y - 1, v + 1):
                for i in range(x - 1, u + 1):
                    q = [self.m[j, i + 1, 1], self.m[j + 1, i + 1, 1], self.m[j + 1, i, 1], self.m[j, i, 1]]; self.m[j, i, 8] = min(q); self.m[j, i, 7] = sum(1 << n for n, z in enumerate(q) if z > min(q))
        elif name == 'tunnel':
            (u, v) = a['end']; d = next(i for i in range(4) if DX[i] == np.sign(u - x) and DY[i] == np.sign(v - y)); assert r[7] == (12, 6, 3, 9)[d]
            for (i, j), e in (((x, y), d), ((u, v), (d + 2) % 4)): self.m[j, i][[0, 3, 6]] = [0x90, ME, e]
        elif name == 'bridge':
            (u, v) = a['end']; d = next(i for i in range(4) if DX[i] == np.sign(u - x) and DY[i] == np.sign(v - y))
            for (i, j), e in (((x, y), d), ((u, v), (d + 2) % 4)): self.m[j, i][[0, 3, 6]] = [0x90, ME, 0x80 | e]
        elif name == 'depot': r[[0, 3, 6]] = [0x10, ME, 0xC0 | a['dir']]
        elif name == 'station': self.station(50 + len(self.st), x, y, *((a['length'], a['platforms']) if a['axis'] == 0 else (a['platforms'], a['length'])))
        elif name == 'clear':
            tunnel = r[0] == 0x90 and not r[6] & 0x80; lie = lambda q: [0, q[1], 0, 16, 0, 0, 0, q[7], q[8]]; d = r[6] & 3; self.m[y, x] = lie(r)
            for n in range(1, 32) if tunnel else ():
                if self.m[y + DY[d] * n, x + DX[d] * n][0] == 0x90: q = self.m[y + DY[d] * n, x + DX[d] * n]; q[:] = lie(q); break
            for i in range(4):
                for n in range(2, 32):
                    u, v = x + DX[i] * n, y + DY[i] * n
                    if name == 'clear' and 0 <= u < W and 0 <= v < H and self.m[v, u][0] == 0x90 and self.m[v, u][6] == (0x80 | (i + 2) % 4): self.m[v, u] = [0, 1, 0, 16, 0, 0, 0, 0, 1]; break
        if self.after: self.after(self)
        return {'ok': True, 'cost': 100, 'posted': True}

    def trains(self, name, a):
        V = {v['id']: v for v in self.veh}; self.posts.append((name, a)); new = max(V, default=0) + 1; self.money -= 50
        if name == 'buy' and a['engine'] == 1: self.train(new, 65535, a['tile'], parts=2, stopped=True, in_depot=True, orders=0)
        elif name == 'buy':
            loose = next((v for v in self.veh if not v['primary'] and v['engine'] == a['engine']), None)
            if loose: loose['parts'] += 1
            else: self.train(new, 65535, a['tile'], primary=False, parts=1, engine=a['engine'])
        elif name == 'attach': V[a['to']]['parts'] += V[a['vehicle']]['parts']; self.veh.remove(V[a['vehicle']])
        elif name == 'order_service': V[a['vehicle']]['orders'] += 1
        elif name == 'order_station': V[a['vehicle']]['orders'] += 1; self.full.append((a['position'], a.get('full_load', False)))
        elif name == 'clone': self.veh.append(V[a['vehicle']] | {'id': new, 'tile': list(a['tile']), 'stopped': True, 'in_depot': True, 'last_station': 65535})
        elif name == 'start_stop': v = V[a['vehicle']]; v['stopped'] ^= True; v['in_depot'] = v['stopped']
        elif name == 'to_depot': V[a['vehicle']].update(stopped=True, in_depot=True)
        return {'ok': True, 'cost': 50, 'posted': True}


def scene():
    """A straight host line 1-2 and a guest line 3-4 between nearly the same places that goes a long way round to the south."""
    g = Game()
    g.station(1, 10, 40); g.way([(15, 40), (235, 40)]); g.station(2, 235, 40); g.way([(234, 41), (14, 41)])
    g.station(3, 10, 60); g.way([(15, 61), (30, 61), (30, 130), (220, 130), (220, 61), (235, 61)]); g.station(4, 235, 60)
    g.way([(234, 60), (218, 60), (218, 128), (32, 128), (32, 60), (14, 60)])
    for i, (a, s) in enumerate(((1, 1), (2, 1), (3, 3), (4, 3))): g.train(i + 1, a, shared=s)
    return g


class Lines(unittest.TestCase):
    def read(self, g): return tracks.read_lines(g.grid(), ME, g.stations(), g.vehicles())

    def test_reads_lines_from_the_map(self):
        g = scene(); _, L, odd = self.read(g); L = {l.id: l for l in L}
        self.assertEqual((set(L), odd), ({'1-2', '3-4'}, []))
        self.assertEqual([round(tracks.total(p)) for p in L['1-2'].ways.values()], [220, 220])
        self.assertGreater(L['3-4'].length, 640)

    def test_station_seen_only_once_is_completed_from_the_map(self):
        g = scene(); g.veh = [v for v in g.veh if v['last_station'] != 4]
        self.assertIn('3-4', [l.id for l in self.read(g)[1]])

    def test_broken_or_foreign_track_is_no_line(self):
        for r in ([0, 1, 0, 16, 0, 0, 0, 0, 1], [0x10, 1, 0, 0, 0, 0, 1, 0, 1]):
            g = scene(); g.m[40, 100] = r; _, L, odd = self.read(g)
            self.assertEqual(([l.id for l in L], len(odd)), (['3-4'], 1))

    def test_one_way_signal_is_obeyed(self):
        for facing, n in ((2, 2), (0, 1)):  # direction 2 is +x, the way of this track
            g = scene(); g.m[40, 100][[4, 6]] = [SIGNAL_BIT[0, facing] << 4, 0x41]; self.assertEqual(len(self.read(g)[1]), n)

    def test_bridge_tunnel_and_crossing(self):
        g = scene()
        for x, b in ((50, 0x80), (70, 0)):
            for i in range(x + 1, x + 4): g.m[40, i] = [0x60, 1, 0, 17, 0, 0, 0, 0, 1]
            g.m[40, x][[0, 6]], g.m[40, x + 4][[0, 6]] = [0x90, b | 2], [0x90, b | 0]
        g.m[40, 90][[0, 6]] = [0x20, 0x41]
        P = next(l for l in self.read(g)[1] if l.id == '1-2').ways['out']
        self.assertEqual([(p['kind'], p['span']) for p in P if p['kind'] != 'track'], [('bridge', 3), ('tunnel', 3)])
        self.assertEqual([p['tile'] for p in P if p.get('crossing')], [(90, 40)]); self.assertEqual(round(tracks.total(P)), 220)

    def test_trains_are_found_by_station_not_by_id(self):
        g = scene(); g.veh[2]['id'] = 77; self.assertEqual({v['id'] for v in tracks.trains_of(3, 4, g.vehicles())}, {77, 4})

    def test_train_at_a_shared_station_is_not_guessed(self):
        g = scene(); g.train(8, 1, shared=8); g.train(9, 1, shared=9); g.train(10, 3, shared=9)
        self.assertNotIn(8, {v['id'] for v in tracks.trains_of(1, 2, g.vehicles(), hubs=[1])})
        g.train(11, 2, shared=8); self.assertIn(8, {v['id'] for v in tracks.trains_of(1, 2, g.vehicles(), hubs=[1])})


class Merge(unittest.TestCase):
    PLAN = None

    def setUp(self):
        for f in merge.FOLDER.glob('*'): f.unlink()
        self.stop = Path(TMP.name) / 'STOP'; self.stop.unlink(missing_ok=True); self.g = scene()
        if not Merge.PLAN: Merge.PLAN = json.dumps(merge.plan(self.g, '3-4', '1-2'))
        self.S = merge.State(json.loads(Merge.PLAN)); self.S.save()

    def work(self, build=True):
        S = merge.State.load(self.S['id']); W = merge.worker(S)(self.g, S, build); W.b.retry_wait = W.b.poll = 0; W.b.appear_timeout = .05; W._clear = lambda *a, **k: None; W.b._sleep = lambda s: W.b._check_stop(); return W

    def state(self): return merge.State.load(self.S['id'])['state']
    def way(self): return tracks.read_lines(self.g.grid(), ME, self.g.stations(), self.g.vehicles())[1]
    def guest(self): return next(l for l in self.way() if l.id == '3-4')

    def test_plan(self):
        r = self.S['summary']; self.assertEqual(self.g.posts, []); self.assertLess(r['new'], r['own'] - 150); self.assertGreater(r['shared'], 100)
        self.assertEqual((len(self.S['gates']), len(self.S['cuts'])), (2 * len(r['directions']), len(r['directions'])))

    def test_links_never_cross_on_the_level_and_signals_leave_room(self):
        for q in self.S['steps']:
            t = tuple(q['args']['tile'])
            if q['name'] == 'signal':
                self.assertEqual(self.g.m[t[1], t[0]][0], 0, 'a signal belongs on new track only')
        for v in self.S['facts']:
            for k in ('on', 'off'):
                T = [q for q in self.S['steps'] if q['line'] == f'3-4 {v} {k}']; sig = [tuple(q['args']['tile']) for q in T if q['name'] == 'signal']
                first = next(q['args']['tile'] for q in T if q['name'] in ('track', 'bridge', 'tunnel')); self.assertTrue(sig); self.assertGreater(min(abs(s[0] - first[0]) + abs(s[1] - first[1]) for s in sig), 4)  # in tiles, for the way may begin with a bridge
        new = [tuple(q['args']['tile']) for q in self.S['steps'] if q['name'] != 'signal']; joins = [t for t in new if self.g.m[t[1], t[0]][0] == 0x10]
        self.assertEqual(len(joins), 2 * len(self.S['facts']))

    def test_dry_run_changes_nothing(self):
        self.work(False).reserve(); self.assertEqual((self.g.posts, self.state()), ([], 'planned'))

    def test_reserved_links_carry_nobody(self):
        old = self.guest().length; W = self.work(); W.reserve(); self.assertEqual(self.state(), 'reserved'); self.assertEqual(self.guest().length, old)
        n = len(self.g.posts); self.work().reserve(); self.assertEqual(len(self.g.posts), n)

    def test_switch_back_switch_drop(self):
        start = self.g.m.copy(); self.work().reserve(); reserved = self.g.m.copy(); self.work().switch(); self.assertEqual(self.state(), 'on_trunk')
        self.assertAlmostEqual(self.guest().length, self.S['summary']['new'], delta=4); self.assertIn('1-2', [l.id for l in self.way()])
        n = len(self.g.posts); self.work().switch(); self.assertEqual(len(self.g.posts), n)
        self.work().back(); self.assertEqual((self.state(), round(self.guest().length)), ('back', self.S['summary']['own'])); self.work().switch(); self.work().back()
        self.assertLessEqual((self.g.m != reserved).any(2).sum(), len(self.S['cuts']))  # only the way off the main line stays open
        self.work().drop(); self.assertEqual(self.state(), 'dropped'); self.assertTrue((self.g.m[..., [0, 6]] & [0xF0, 63] == start[..., [0, 6]] & [0xF0, 63]).all())

    def interrupted(self, step, limit=40):
        """Stop after every possible number of commands; running the step again must finish it."""
        done = 0
        for n in range(1, limit):
            self.setUp(); self.work().reserve()
            if step != 'switch': self.work().switch()
            seen = len(self.g.posts); self.g.after = lambda g: len(g.posts) == seen + n and self.stop.touch()
            try: getattr(self.work(), step)(); self.g.after = None; break
            except Halt as h: self.assertEqual(h.status, 'stopped')
            self.g.after = None; self.stop.unlink(); done += 1; yield n
        self.assertGreater(done, 1)

    def test_interrupted_switch_can_go_on_or_back(self):
        for _ in self.interrupted('switch'): self.work().switch(); self.assertEqual(self.state(), 'on_trunk'); self.assertAlmostEqual(self.guest().length, self.S['summary']['new'], delta=4)
        for _ in self.interrupted('switch'): self.work().back(); self.assertEqual((self.state(), round(self.guest().length)), ('back', self.S['summary']['own']))

    def test_interrupted_back_can_go_on(self):
        for _ in self.interrupted('back'): self.work().back(); self.assertEqual((self.state(), round(self.guest().length)), ('back', self.S['summary']['own']))

    def test_interrupted_reserve_can_be_dropped(self):
        start = self.g.m.copy(); self.g.after = lambda g: len(g.posts) == 9 and self.stop.touch()
        with self.assertRaises(Halt): self.work().reserve()
        self.g.after = None; self.stop.unlink(); self.work().drop(); self.assertTrue((self.g.m[..., 0] == start[..., 0]).all())

    def other_line(self, n=12):
        """Another line of ours is laid over the first pieces of one link: the same track on the same tiles."""
        T = [q for q in self.S['steps'] if q['name'] == 'track' and self.g.m[q['args']['tile'][1], q['args']['tile'][0]][0] == 0][:n]
        for q in T: self.g.rail(*q['args']['tile'], q['args']['track'])
        return T

    def test_giving_up_a_link_that_was_never_laid_leaves_the_line_that_took_its_land(self):
        self.g.money = 900  # nothing can be paid
        with self.assertRaises(Halt): self.work().reserve()
        self.assertEqual((merge.State.load(self.S['id'])['built'], self.g.posts), ([], [])); self.g.money = 10_000_000
        self.other_line(); there = self.g.m.copy(); self.work().drop(); self.assertEqual((self.g.posts, self.state()), ([], 'dropped')); self.assertTrue((self.g.m == there).all())

    def test_half_laid_only_the_laid_pieces_are_ours(self):
        self.g.after = lambda g: len(g.posts) == 9 and self.stop.touch()
        with self.assertRaises(Halt): self.work().reserve()
        self.g.after = None; self.stop.unlink(); n = len(merge.State.load(self.S['id'])['built']); self.assertTrue(0 < n < len(self.S['steps']) / 2)
        T = self.other_line(); self.work().drop(); self.assertTrue(all(self.g.m[q['args']['tile'][1], q['args']['tile'][0]][6] >> q['args']['track'] & 1 for q in T))

    def test_file_of_an_older_version_and_a_line_that_uses_the_pieces(self):
        """There every planned piece was noted as ours. What another line of ours needs stays; the rest of an old file is taken as ours."""
        T = self.other_line(); S = merge.State.load(self.S['id']); S.pop('checked'); S.pop('trying'); S.save(state='reserving', built=[merge.key(q) for q in S['steps']])
        f = Path(TMP.name) / 'line_8.json'; f.write_text(json.dumps({'steps': T})); there = self.g.m.copy()
        try: self.assertEqual(self.work(False).drop()['removes'], 0); self.work().drop(); self.assertTrue((self.g.m == there).all())
        finally: f.unlink()

    def test_a_tile_shared_with_other_track_is_left_alone_and_the_rest_goes(self):
        self.work().reserve(); q = [q for q in self.S['steps'] if q['name'] == 'track' and self.S['host'] and q['args']['track'] < 2][4]; x, y = q['args']['tile']; self.g.rail(x, y, 1 - q['args']['track'])
        r = self.work().drop(); self.assertEqual((r['left_alone'], self.state()), ([[x, y]], 'dropped')); self.assertEqual(self.g.m[y, x][6] & 3, 3)

    def test_a_piece_that_became_part_of_another_line_is_never_removed(self):
        self.work().reserve(); T = [q for q in self.S['steps'] if q['name'] == 'track'][2:9]; f = Path(TMP.name) / 'line_8.json'; f.write_text(json.dumps({'steps': T}))
        try: r = self.work().drop()
        finally: f.unlink()
        self.assertEqual(len(r['left_alone']), len(T)); self.assertTrue(all(self.g.m[q['args']['tile'][1], q['args']['tile'][0]][6] >> q['args']['track'] & 1 for q in T))

    def refuse(self, change, step='switch'):
        change(self.g); n = len(self.g.posts)
        with self.assertRaises(Halt) as e: getattr(self.work(), step)()
        self.assertEqual(len(self.g.posts), n); return e.exception.reason

    def test_switch_refuses_a_damaged_map(self):
        self.work().reserve(); keep = self.g.m.copy()
        q = self.S['old'][len(self.S['old']) // 2]['args']['tile']; s = next(q for q in self.S['steps'] if q['name'] == 'signal')['args']['tile']
        def road(g): g.m[q[1], q[0]][[0, 6]] = [0x20, 0x41]
        def signal(g): g.m[s[1], s[0]][4] = 0
        def link(g): t = self.S['steps'][3]['args']['tile']; g.m[t[1], t[0]] = [0x60, 1, 0, 17, 0, 0, 0, 0, 1]
        def cut(g): t = self.S['cuts'][0]['args']['tile']; g.m[t[1], t[0]][6] |= 63
        def owner(g): t = self.S['host'][5]['args']['tile']; g.m[t[1], t[0]][3] = 0
        for change, word in ((road, 'old track'), (signal, 'signal'), (link, 'link piece'), (cut, 'old piece'), (owner, 'main line')):
            self.g.m[:] = keep; self.assertIn(word, self.refuse(change))

    def test_only_own_unchanged_pieces_are_removed(self):
        self.work().reserve(); self.work().switch(); g = next(q for q in self.S['gates'] if q['kind'] == 'on'); x, y = g['args']['tile']
        S = merge.State.load(self.S['id']); S['built'] = [k for k in S['built'] if k != merge.key(g)]; S.save()
        with self.assertRaisesRegex(Halt, 'not built by us'): self.work().back()
        self.assertTrue(self.g.m[y, x][6] >> g['args']['track'] & 1)
        S['built'].append(merge.key(g)); S.save(); self.g.m[y, x][6] |= 63  # somebody joined another track here
        with self.assertRaisesRegex(Halt, 'left alone'): self.work().back()

    def test_guards_of_the_builder_hold(self):
        self.g.company = 0; self.assertIn('company', self.refuse(lambda g: None, 'reserve')); self.g.company = ME; self.stop.touch()
        self.assertIn('stop', self.refuse(lambda g: None, 'reserve')); self.stop.unlink(); self.g.money = 900
        with self.assertRaisesRegex(Halt, 'reserve'): self.work().reserve()

    def test_same_line_twice_and_order_of_steps(self):
        with self.assertRaisesRegex(Halt, "this step needs"): self.work().switch()
        self.work().reserve()
        with self.assertRaises(SystemExit): merge.plan(self.g, '3-4', '1-2')
        self.assertEqual(merge.in_use(), {'3-4', '1-2'})


class Hooks(unittest.TestCase):
    planned = None

    def setUp(self):
        for f in merge.FOLDER.glob('*'): f.unlink()
        (Path(TMP.name) / 'STOP').unlink(missing_ok=True); self.g = scene()
        if not Hooks.planned: Hooks.planned = json.dumps(hook.town(self.g, 'Newtown', '1-2', 'S2', trains=3) | {'cargo': 1})
        self.S = merge.State(json.loads(Hooks.planned)).save()

    def work(self, build=True): return Merge.work(self, build)
    def lines(self): return {l.id: l for l in tracks.read_lines(self.g.grid(), ME, self.g.stations(), self.g.vehicles())[1]}

    def test_plan_reads_only_and_keeps_waiting_trains_off_the_main_line(self):
        self.assertEqual(self.g.posts, []); self.assertEqual((len(self.S['gates']), self.S['cuts']), (1, [])); self.assertGreaterEqual(self.S['summary']['links'][1], 2 * 6)
        rail = {tuple(q['args']['tile']) for q in self.S['steps'] if q['name'] == 'track'}
        self.assertEqual(sum(self.g.m[y, x][0] == 0x10 for x, y in rail), 1)  # the one place where it merges

    def test_main_line_is_untouched_until_the_switch_and_after_back(self):
        old = self.lines()['1-2'].length; self.work().reserve(); self.assertEqual(self.lines()['1-2'].length, old); self.assertEqual(len(self.g.veh), 4)
        home = self.g.st[-1]['id']; R = tracks.Railway(self.g.grid(), ME, self.g.stations()); self.assertEqual((set(R.routes(home)), home in R.routes(2)), ({2}, False))
        self.work().switch(); R = tracks.Railway(self.g.grid(), ME, self.g.stations()); self.assertEqual((set(R.routes(home)), home in R.routes(2)), ({2}, True))
        new = [v for v in self.g.veh if v['id'] > 4]; self.assertEqual(([v['stopped'] for v in new], {(v['orders'], v['parts'], v['shared']) for v in new}), ([False] * 3, {(3, 10, 5)}))
        self.assertEqual(self.g.full, [(0, True), (2, False)])  # waits for a full load at the mine only
        self.work().switch(); self.assertEqual(len(self.g.veh), 7)
        for v in new: v['last_station'] = 2
        self.work().back(); self.assertEqual((all(v['stopped'] for v in new), [v['stopped'] for v in self.g.veh[:4]]), (True, [False] * 4)); self.assertEqual(self.lines()['1-2'].length, old)
        R = tracks.Railway(self.g.grid(), ME, self.g.stations()); self.assertNotIn(home, R.routes(2))
        with self.assertRaisesRegex(Halt, 'never sold'): self.work().drop()
        self.work().switch(); self.assertEqual((len(self.g.veh), any(v['stopped'] for v in new)), (7, False))

    def test_drop_before_trains(self):
        start = self.g.m.copy(); self.work().reserve(); self.work().drop(); self.assertTrue((self.g.m[..., 0] == start[..., 0]).all())

    def test_single_track_is_refused(self):
        g = Game(); g.station(1, 10, 40); g.station(2, 235, 40)
        for x in range(15, 235): g.rail(x, 40, 0)
        g.train(1, 1, shared=1); g.train(2, 2, shared=1)
        with self.assertRaisesRegex(SystemExit, 'only one track'): hook.town(g, 'Newtown', '1-2', 'S2')

    def test_missing_lane_is_kept_free(self):
        (Path(TMP.name) / 'mainline_1.json').write_text(json.dumps({'built': ['out'], 'lanes': {'out': [[5, 5, 2, 2, 0]], 'back': [[9, 6, 0, 0, 0], [8, 6, 0, 0, 3]]}}))
        try: self.assertEqual(merge.reserved_tiles(self.S['id']), {(9, 6), (8, 6), (7, 6), (6, 6), (5, 6), (4, 6)})
        finally: (Path(TMP.name) / 'mainline_1.json').unlink()


class Capacity(unittest.TestCase):
    def test_limits_follow_the_measurements(self):
        room = lambda n, length, used=0: merge.Load(0, {1: (used, n)}).room({'round_trip': 450}, 112, length, 1)
        self.assertTrue(17 <= room(2, 3) <= 19); self.assertTrue(8 <= room(2, 7) <= 9)  # measured: fine with 18 trains of 3 tiles; 12 of 7 tiles wait
        self.assertGreater(room(4, 7), room(2, 7)); B = merge.Load(0, {1: (.2, 2)}); self.assertEqual(B.room({'round_trip': 450}, 112, 3, 1), 0); self.assertIn('platforms', B.full)
        busy = merge.Load(.12, {1: (.12, 4)}, {1}); self.assertEqual(busy.room({'round_trip': 300}, 100, 7, 1), 0); self.assertGreater(busy.room({'round_trip': 300}, 100, 7, 1, 3), 0)  # short trains on a track for long ones
        self.assertEqual(busy.room({'round_trip': 300}, 64, 3, run=7), busy.room({'round_trip': 300}, 64, 3))
        seen = merge.Load(0, {1: (.2, 5)}, {1}, {1: .171}); self.assertGreater(seen.room({'round_trip': 450}, 112, 7, 1), 0)  # five mines, 5.2 trains counted a month and none waited: there is room
        self.assertEqual(merge.Load(0, {1: (.2, 5)}, {1}).room({'round_trip': 450}, 112, 7, 1), 0); self.assertEqual(merge.Load(0, {1: (.3, 5)}, {1}, {1: .171}).room({'round_trip': 450}, 112, 7, 1), 0)  # but not without end
        self.assertGreater(B.room({'round_trip': 450}, 112, 3), 0)  # another destination does not need that station


class Watching(unittest.TestCase):
    def run_days(self, n, change=lambda d, v: None, days=1):
        W = merge.Watch({(5, 5), (6, 5)}, 100, {1: 200}); v = {'id': 1, 'tile': [5, 5], 'last_station': 1, 'loading': False, 'stopped': False, 'in_depot': False, 'crashed': False, 'profit': 0, 'engine': 1}
        for d in range(n): v['tile'] = [5 + d % 2, 5]; v['last_station'] = 1 + d // 40 % 2; change(d, v); W.see(d * days * 74, {'guest': [dict(v)]})
        return W

    def test_good_train(self): W = self.run_days(400); self.assertEqual(W.wrong, []); self.assertAlmostEqual(W.facts()['calls_per_train_year']['guest'], 365 / 40, delta=1)
    def test_crash(self): self.assertIn('crashed', self.run_days(3, lambda d, v: v.update(crashed=True)).wrong[0])
    def test_stands(self): self.assertIn('stands still', self.run_days(40, lambda d, v: v.update(tile=[5, 5])).wrong[0]); self.assertEqual(self.run_days(25, lambda d, v: v.update(tile=[5, 5])).wrong, [])
    def test_loading_is_no_standstill(self): self.assertEqual(self.run_days(200, lambda d, v: v.update(tile=[5, 5], loading=True)).wrong, [])
    def test_astray(self): self.assertIn('lost', self.run_days(9, lambda d, v: v.update(tile=[90 + d, 5])).wrong[0])
    def test_no_call(self): self.assertIn('no station call', self.run_days(160, lambda d, v: v.update(last_station=1)).wrong[0])
    def test_empty_trains_may_queue_at_their_mine_but_not_on_the_main_line(self):
        for who, main, load, fine in (('guest', (), 0, True), ('guest', {(5, 5)}, 0, False), ('host', {(5, 5)}, 0, True), ('guest', (), 9, False)):
            W = merge.Watch({(5, 5)}, 100, {1: 200}, {1: {'tile': [9, 9], 'w': 3, 'h': 2}}, main)
            v = {'id': 1, 'tile': [5, 5], 'last_station': 2, 'loading': False, 'stopped': False, 'in_depot': False, 'crashed': False, 'profit': 0, 'engine': 1, 'stops': [1, 2], 'load': load}
            for d in range(200): W.see(d * 74, {who: [dict(v)]})
            self.assertEqual(not W.wrong, fine)

    def test_income_over_new_year(self): self.assertEqual(self.run_days(366, lambda d, v: v.update(profit=d * 100 if d < 200 else (d - 200) * 100)).money['guest'], 19900 + 16500)


class Ways(unittest.TestCase):
    """How two new tracks look: bends far enough apart, and both on one side of a town."""

    def test_a_right_angle_at_a_switch_has_its_price(self):
        self.assertEqual(tracks.crooked([4, 4, 4]), 0); self.assertEqual(tracks.crooked([4, 5, 5, 5]), 0)
        self.assertGreater(tracks.crooked([4, 5, 6, 6]), tracks.crooked([4, 5, 5, 5, 6])); self.assertEqual(tracks.crooked([4, *[5] * 9, 6]), 0)

    def test_both_tracks_pass_a_town_on_the_same_side(self):
        g = {k: np.zeros((90, 90), np.int64) for k in ('type', 'm1', 'm2', 'm3', 'm5', 'z', 'slope')}; g['z'][:] = 3; g['type'][36:44, 40:46] = 0x30  # houses right between both ends
        net = tracks.Net(g, 0, keep=0, max_span=3); one = net.link('a out', [(15, 41, 2, 1, 0, None)], {(75, 41, 2, 1): (0, None)})
        two = net.link('a in', [(75, 42, 0, 1, 0, None)], {(15, 42, 0, 1): (0, None)}, beside='a out'); self.assertTrue(one and two)
        side = [{bool(y > 40) for x, y in w['xy'].tolist() if 40 <= x < 46} for w in (one, two)]; self.assertEqual(side[0], side[1])
        self.assertTrue(all(p['kind'] == 'track' for w in (one, two) for p in w['pieces'])); self.assertTrue((net.trees == 0).all())


if __name__ == '__main__':
    unittest.main()
