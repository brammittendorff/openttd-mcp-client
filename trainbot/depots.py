"""Depots on a side track of their own, along both tracks of a line.

Beside each main track lies a side track with a depot halfway: one for the trains that go and one for those that come back. A train leaves the main
track before it slows down for the depot, so the trains behind it drive on, and it comes back where there is room:

             depot
        /------^---->--\\          > = signal: before the depot, and before the main track
    ---+----------------+---      the main track goes straight on
    ---+----------------+---
        \\--<----v------/
             depot

A whole train fits before the depot and after it. So whoever waits there stands beside the main track and never on its switches. The signals of the
main track itself come from signals.py: one before every switch, none closely behind it. When the main track is busy trains may also pass over the side track.
"""
import json
import time
from types import SimpleNamespace

import numpy as np

import builder, config, planner, stations
import lines_base as w
from builder import Halt

FILE = config.DATA / 'depots.json'
EVERY = 150    # tiles of line for each pair of depots; the first pair always comes around the middle
AWAY = 30      # tiles between a station and the nearest switch: the queue before a station must not reach it
AGAIN = 360    # days before a place without room is looked at again
LOOK = 6       # seconds to look for a side track with bends, for each place
LAND = 60      # steps of height that may be moved for one side track
MONTH, SECONDS = 3, 20  # places that get depots in one month, and how long the bot may look for them: meanwhile nothing else is built
SHARE = .1     # part of the free money that one pair may cost: in the first years trains come first, but a pair costs only a quarter of a train
DX, DY, TRACK = planner.DX, planner.DY, planner.TRACK


def load(): return json.loads(FILE.read_text(encoding='utf-8')) if FILE.exists() else {'open': None, 'done': {}, 'tried': {}}


def save(m): FILE.write_text(json.dumps(m, default=w.plain), encoding='utf-8')


def go(t, d, n=1): return int(t[0] + DX[d] * n), int(t[1] + DY[d] * n)


def siding(lane, i, size, side, railtype, line):
    """The pieces of the side track that leaves lane[i], for trains of `size` tiles: {tiles, lay, signals, joints, main}. side: the direction away from the other lane."""
    d, n = int(lane[i][2]), 2 * size + 4; m, back = n // 2, (side + 2) % 4; at = lambda k: go(lane[i][:2], d, k); by = lambda k: go(at(k), side)
    track = lambda t, a, b: {'name': 'track', 'args': {'tile': list(t), 'railtype': railtype, 'track': int(TRACK[a, b])}, 'line': line}
    signal = lambda t: {'name': 'signal', 'args': {'tile': list(t), 'track': int(TRACK[d, d])}, 'facing': d, 'line': line}
    lay = [track(by(0), side, d), *(track(by(k), d, d) for k in range(1, n)), track(by(n), d, back), track(by(m), d, side), track(by(m), back, d)]
    return {'tiles': [by(k) for k in range(n + 1)] + [go(by(m), side)], 'lay': [*lay, {'name': 'depot', 'args': {'tile': list(go(by(m), side)), 'railtype': railtype, 'dir': back}, 'line': line}],
            'signals': [signal(by(m - 1)), signal(by(n - 1))], 'joints': [track(at(n), back, d), track(at(0), d, side)],  # the way in opens last
            'main': [track(at(0), d, d), track(at(n), d, d)], 'middle': at(m), 'depot': go(by(m), side)}


def place(c, lane, other, size, goal, railtype, line, slots=(), shut=()):
    """The side track nearest to lane[goal] for which there is room, with its commands, or None."""
    n = 2 * size + 4; mate = {tuple(p[:2]) for p in other}; tried = 0
    shape = SimpleNamespace(x=lane[goal][0], y=lane[goal][1], length=0); land = stations.Land(c, shape, 60); inside = lambda t: abs(t[0] - shape.x) < 58 and abs(t[1] - shape.y) < 58
    for i in sorted(range(max(AWAY, goal - 50), min(len(lane) - AWAY - n, goal + 50)), key=lambda i: abs(i + n // 2 - goal)):
        run = lane[i:i + n + 1]; d = run[0][2]
        if any(p[2] != d or p[3] != d or p[4] for p in run) or any(a - size <= i + n and b + size >= i for a, b in slots) or not all(inside(p[:2]) for p in run): continue
        rows = [land[tuple(p[:2])] for p in run]; straight = 1 << int(TRACK[d, d])
        if any(r[0] >> 4 != planner.RAIL or r[6] >> 6 > 1 or r[6] & 63 != straight or r[7] or r[8] != rows[0][8] for r in rows) or rows[0][6] >> 6 or rows[-1][6] >> 6: continue  # the switches come on plain track
        for side in ((d + 1) % 4, (d + 3) % 4):
            if go(run[n // 2][:2], side) in mate: continue
            s = siding(lane, i, size, int(side), railtype, line)
            if any(not inside(t) or t in shut or not land.free(t) for t in s['tiles']): continue
            try: level, moved = stations.levelling(land, set(s['tiles']), rows[0][8])
            except stations.NoRoom: continue
            if moved > LAND: continue
            tried += 1
            if all(q.get('ok') for q in c.test_many([builder.command(q) for q in s['joints']])): return s | {'land': level}
            if tried >= 8: return None
    return None


def around(c, lane, other, size, goal, railtype, line, slots=(), shut=(), whole=None):
    """A side track that finds its own way past bends and slopes, where no straight one fits beside lane[goal]: the same as place() gives, or None."""
    whole = whole or stations.ground(c); (cx, cy), reach = (int(v) for v in lane[goal][:2]), 130  # only the land around it: the whole of a large map takes seconds for every try
    x0, y0 = max(0, cx - reach), max(0, cy - reach); cut = np.s_[y0:cy + reach, x0:cx + reach]; near = lambda q: abs(q[0] - cx) < reach - 30 and abs(q[1] - cy) < reach - 30
    grid = {k: v[cut] if isinstance(v, np.ndarray) and v.shape[:2] == whole['type'].shape else v for k, v in whole.items()}; real = lambda t: (t[0] + x0, t[1] + y0)
    lane = [[q[0] - x0, q[1] - y0, *q[2:]] if near(q) else None for q in lane]
    kind, free, over = planner.masks(grid, [(x - x0, y - y0) for x, y in shut if near((x, y))]); allow = planner.allowed(grid, free); at = lambda q: (int(q[0]), int(q[1])); end = time.monotonic() + LOOK
    m5, slope, z = grid['m5'], grid['slope'], grid['z']; straight = lambda q: q[2] == q[3] and not q[4]
    def plain(k):  # straight, flat track without a signal: here a switch may come
        if lane[k] is None: return False
        x, y = at(lane[k]); return straight(lane[k]) and int(grid['type'][y, x]) >> 4 == planner.RAIL and int(m5[y, x]) == 1 << int(TRACK[lane[k][2], lane[k][3]]) and int(slope[y, x]) == 0
    beside = lambda i, j: any(a - size <= j and b + size >= i for a, b in slots); none = np.zeros(free.shape, bool)
    for shift in sorted(range(-48, 49, 6), key=abs):
        for more in (3, 9):
            if time.monotonic() > end: return None
            i = next((k for k in range(goal + shift - size - more, goal + shift - size - more - 8, -1) if AWAY <= k < len(lane) - AWAY and plain(k)), None)
            j = next((k for k in range(goal + shift + size + more, goal + shift + size + more + 8) if AWAY <= k < len(lane) - AWAY and plain(k)), None)
            if i is None or j is None or beside(i, j): continue
            a, b = lane[i], lane[j]; can = allow.copy()
            for q in (a, b): x, y = at(q); can[y, x] = int(planner.SLOPE_OK[0]) & ~(1 << int(TRACK[q[2], q[3]]))
            way = planner.find_line(grid, kind, can, none, at(a), int(a[2]), go(b[:2], int(b[3])), int(b[3]), margin=12, retries=2)
            if not way or any(p['kind'] != 'track' for p in way) or len(way) > 2 * (j - i) + 8: continue
            mid, n = [k for k in range(size + 1, len(way) - size - 1)], len(way); even = lambda k: way[k]['d'] == way[k]['e']
            last = next((k for k in range(n - 2, 0, -1) if even(k)), 0)  # the signal before the main track
            for m in sorted(mid, key=lambda k: abs(k - n // 2)):
                x, y = at(way[m]['tile']); d = int(way[m]['d']); first = next((k for k in range(m - 1, 0, -1) if even(k)), 0)
                if not even(m) or slope[y, x] or first < size or last - m < size: continue
                for side in ((d + 1) % 4, (d + 3) % 4):
                    t = go((x, y), side); back = (side + 2) % 4
                    if not free[t[1], t[0]] or slope[t[1], t[0]] or z[t[1], t[0]] != z[y, x] or any(at(p['tile']) == t for p in way): continue
                    track = lambda q, v, w_: {'name': 'track', 'args': {'tile': list(real(q)), 'railtype': railtype, 'track': int(TRACK[v, w_])}, 'line': line}
                    signal = lambda k: {'name': 'signal', 'args': {'tile': list(real(at(way[k]['tile']))), 'track': int(way[k]['track'])}, 'facing': int(way[k]['d']), 'line': line}
                    steps = [track(at(p['tile']), int(p['d']), int(p['e'])) for p in way]; depot = {'name': 'depot', 'args': {'tile': list(real(t)), 'railtype': railtype, 'dir': int(back)}, 'line': line}
                    lay = [*steps[1:-1], track((x, y), d, side), track((x, y), back, d), depot]
                    if not all(q.get('ok') for q in c.test_many([builder.command(q) for q in (*steps, depot)])): continue
                    return {'tiles': [real(at(p['tile'])) for p in way[1:-1]] + [real(t)], 'lay': lay, 'signals': [signal(first), signal(last)], 'joints': [steps[-1], steps[0]],
                            'main': [track(at(a), int(a[2]), int(a[3])), track(at(b), int(b[2]), int(b[3]))], 'middle': real((x, y)), 'depot': real(t), 'land': []}
    return None


def finish(c, world):
    """Build what is open. True when nothing is open any more."""
    import strategy
    memory = load(); job = memory['open']
    if not job: return True
    b = strategy.crew(c, max(0, world.spendable), world.reserve); b.railtype = job['railtype']; b.use({'steps': [s for q in job['parts'] for s in (*q['main'], *q['lay'], *q['joints'])]})
    for q in job['parts']:
        for part in ('land', 'lay', 'signals', 'joints'):  # nothing is joined to the main track before all of it stands
            r = b.build({'steps': q[part]}) if q[part] else {'status': 'done'}
            if r['status'] != 'done':
                job['tries'] = job.get('tries', 0) + 1; w.log(f"depots of {job['name']}: {r['status']}, {r.get('reason')}")
                if job['tries'] >= 5: memory['open'] = None
                save(memory); return False
    memory['open'] = None; memory['done'].setdefault(str(job['line']), []).append([q['depot'] for q in job['parts']]); save(memory)
    w.log(f"{job['name']}: {len(job['parts'])} depots on side tracks at {', '.join(str(tuple(q['depot'])) for q in job['parts'])}, for {b.spent:,.0f}"); return True


def step(c, world, state):
    """Every month a few places with depots, the line with the most trains first. Returns how many places got them."""
    n, end = 0, time.monotonic() + SECONDS
    while n < MONTH and time.monotonic() < end and one(c, world, state): n += 1
    return n


def one(c, world, state):
    """Depots at the next place that needs them. 1 when they were built."""
    import merge, options, strategy
    if not finish(c, world): return 0
    memory, day = load(), strategy.day_of(world.status); busy = {*options.ask('move', 'busy', default=()), *world.renewing}; shut, maps = None, []  # one picture of the map for all places: on a large map it takes seconds
    for q in sorted(state['lines'], key=lambda q: -len(strategy.trains_of(world, q)) if q.get('stations') else 0):
        key, f = str(q['id']), config.DATA / f"line_{q['id']}.json"
        if q['state'] != 'running' or not q.get('double') or q.get('hook') or q.get('trouble') or q.get('settle') or q['id'] in busy or not f.exists(): continue
        plan = json.loads(f.read_text(encoding='utf-8')); main = config.DATA / f"mainline_{q['id']}.json"
        if 'mainline' not in plan: continue
        m = plan['mainline'] | (json.loads(main.read_text(encoding='utf-8')) if main.exists() else {}); out, back = m['lanes']['out'], m['lanes']['back']; size = max(plan['mainline']['train_length'], min((s.get('length', 0) for s in plan['stations']), default=0))  # longer trains, longer side tracks
        if set(m.get('built', ('out', 'back'))) != {'out', 'back'}: continue
        want = len(out) // EVERY | 1 if len(out) >= 2 * AWAY + 2 * size + 10 else 0  # an odd number, so that one is in the middle
        for k in sorted(range(want), key=lambda k: abs(k - want // 2)):
            spot = f'{key}:{k}:{size}:b'
            if day - memory['tried'].get(spot, -10 ** 9) < AGAIN or spot in memory.get('built', []): continue
            if shut is None: shut = set(map(tuple, strategy.reserved())) | set(map(tuple, merge.reserved_tiles()))
            memory['tried'][spot] = day; goal = (2 * k + 1) * len(out) // (2 * want); parts = []; slots = m.get('slots', [])
            fit = lambda *a: place(*a) or around(*a, maps[0] if maps else maps.append(stations.ground(c)) or maps[0]); one = fit(c, out, back, size, goal, plan['railtype'], 'out', [s['out'] for s in slots], shut)
            x, y = one['middle'] if one else out[goal][:2]; near = min(range(len(back)), key=lambda i: abs(back[i][0] - x) + abs(back[i][1] - y))  # opposite the first
            two = fit(c, back, out, size, near, plan['railtype'], 'back', [s['back'] for s in slots], shut | set(map(tuple, one['tiles'] if one else ()))); parts = [p for p in (one, two) if p]
            save(memory)
            if not parts: continue
            b = strategy.crew(c, 0, world.reserve); cost = 1.5 * b.estimate([s for p in parts for s in (*p['land'], *p['lay'])])['cost']
            if cost > SHARE * world.spendable: memory['tried'].pop(spot); save(memory); return 0  # when there is more money
            memory['open'] = {'line': q['id'], 'name': f"{q['a']} - {q['b']}", 'railtype': plan['railtype'], 'parts': parts}; memory.setdefault('built', []).append(spot); save(memory); return int(finish(c, world))
    return 0
