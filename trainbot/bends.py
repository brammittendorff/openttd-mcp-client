"""Long corners for track that lies there already. Used by faults.py.

A train that has both halves of a corner close together may drive 88 km/h at most (tracks.curve_speed), and every train of the line passes there. So a
corner is a diagonal of half the longest train. The planner does that for new lines; here the same is done for old ones:

  1. take a stretch of one lane around the short corners, from plain straight track to plain straight track, and plan it again with planner.find_line;
  2. lay the new stretch beside the old one while the trains drive on, its connection at the start last of all;
  3. take away the first tile of the old stretch at a moment when no train claims it, wait until the last train is out, and remove the rest.

data/bends.json holds the work that is open, so it can be interrupted anywhere. The plan files get the new lane, else the bot would repair the old one.
"""
import json, time

import numpy as np

import builder, config, planner, stations, tracks
import lines_base as w
from builder import Halt

STATE = config.DATA / 'bends.json'
CLEAR = 10       # pieces of track beside a station that are part of its points
NEAR = 16        # short corners closer together than this many pieces are laid again in one go
WIDER = (4, 8, 14, 22)   # pieces before and after the corners from which the new stretch may begin
AGAIN = 2 * 365  # days before a corner without a better way is tried again
LAST = 45        # seconds of waiting for a quiet moment at one look


def load(): return {'open': None, 'tried': {}} | (json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {})
def save(m): tmp = STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(m, default=w.plain), encoding='utf-8'); tmp.replace(STATE)
def row(p): return [int(p['tile'][0]), int(p['tile'][1]), int(p['d']), int(p['e']), int(p['span']) if p['kind'] != 'track' else 0]
def bits(grid, x, y): m = int(grid['m5'][y, x]); return {i for i in range(6) if m >> i & 1} if int(grid['type'][y, x]) >> 4 == planner.RAIL and m >> 6 < 2 else set()


def plain(grid, p):
    """Straight, flat track without a signal or a junction: here the new stretch may leave or join."""
    x, y = p['tile']; return p['kind'] == 'track' and p['d'] == p['e'] and int(grid['m5'][y, x]) >> 6 == 0 and bits(grid, x, y) == {int(p['track'])} and int(grid['slope'][y, x]) == 0


def alone(grid, p):
    """Nothing else uses this piece of track: no junction and no depot hangs on it. The other lane may have the other half of a diagonal."""
    if p['kind'] != 'track': return True
    x, y = p['tile']; t = int(p['track']); pair = {2: 3, 3: 2, 4: 5, 5: 4}.get(t); return bool(b := bits(grid, x, y)) and b - {t, pair} == set()


def spots(P, wagons, speed):
    """Ranges of pieces [first, last] with corners that slow the trains down."""
    at = {}
    for i, p in enumerate(P): at.setdefault(tuple(p['tile']), i)
    out = []
    for t, _ in tracks.tight(P, wagons, speed):
        i = at[tuple(t)]; j = min(len(P) - 1, i + 2 * wagons)
        turns = [k for k in range(i, j) if P[k]['d'] != P[k]['e']] or [i]
        if out and turns[0] - out[-1][1] < NEAR: out[-1][1] = max(out[-1][1], turns[-1])
        else: out.append([turns[0], turns[-1]])
    return out


def stretch(grid, kind, free, over, P, mate, first, last, wagons, speed):
    """(index of the first and last old piece, new pieces) for the corners between these pieces, or None. mate: the lane beside it."""
    was = tracks.tight(P, wagons, speed); slowest = lambda q: min((v for _, v in q), default=999); far = None
    for k in WIDER:
        i = next((n for n in range(first - k, max(CLEAR, first - k - 12), -1) if n > CLEAR and plain(grid, P[n])), None)
        j = next((n for n in range(last + k, min(len(P) - CLEAR, last + k + 12)) if plain(grid, P[n])), None)
        if i is None or j is None or not all(alone(grid, p) for p in P[i:j + 1]): continue
        if far is None:
            far = np.full(free.shape, planner.APART, np.int64)
            for x, y in planner.beside(mate):
                if 0 <= y < far.shape[0] and 0 <= x < far.shape[1]: far[y, x] = 0
        allow = planner.allowed(grid, free); half = {2: 3, 3: 2, 4: 5, 5: 4}
        for p in mate:  # the free half of a diagonal of the other lane
            x, y = p['tile']
            if p['kind'] == 'track' and p['track'] in half and bits(grid, x, y) == {int(p['track'])} and planner.DOUBLE_OK[grid['slope'][y, x]]: allow[y, x] = 1 << half[p['track']]
        a, b = P[i], P[j]
        for q in (a, b): x, y = q['tile']; allow[y, x] = int(planner.SLOPE_OK[int(grid['slope'][y, x])]) & ~(1 << int(q['track']))  # leave and join in a bend, so that both ways exist side by side
        goal = tuple(int(v) for v in planner.step(tuple(map(int, b['tile'])), int(b['e'])))
        for share in (10, 3, 0):
            new = planner.find_line(grid, kind, allow, over, tuple(map(int, a['tile'])), int(a['d']), goal, int(b['e']), margin=25, retries=3, extra=far * share // 10)
            if not new or any(p.get('dig') for p in new) or sum(p['kind'] != 'track' for p in new) > sum(p['kind'] != 'track' for p in P[i:j + 1]): continue  # no bridge over the other lane only for a corner
            if tracks.total(new) > tracks.total(P[i:j + 1]) + 1: continue  # a longer corner cuts the old one off; it never swings out
            then = tracks.tight([*P[:i], *new, *P[j + 1:]], wagons, speed)
            if len(then) < len(was) and slowest(then) >= slowest(was): return i, j, new
    return None


def signals(new, train):
    """One-way signals on the new stretch, as on a new line."""
    return planner._line_signals(new, 'bends', train)


def job_of(grid, q, name, P, i, j, new, railtype, train, bridges):
    old = P[i:j + 1]; rail = lambda ps: [s for s in planner._line_steps(ps, railtype, name, bridges, 999)]
    fresh, gone = rail(new), rail(old); joints = [fresh[0], fresh[-1]]
    return json.loads(json.dumps({'line': q['id'], 'lane': name, 'railtype': railtype, 'lay': fresh[1:-1], 'signals': [s | {'line': name} for s in signals(new, train)], 'joints': joints[::-1],
                                  'gone': gone, 'old': [row(p) for p in old], 'new': [row(p) for p in new], 'cut': False}, default=w.plain))


def remove(s, far=False):
    a = s['args']; return {'name': 'remove_track', 'args': {'tile': a['tile'], 'track': a['track']}, 'line': s['line']} if s['name'] == 'track' else {'name': 'clear', 'args': {'tile': a['tile']}, 'line': s['line']}


def covered(rows):
    """Every tile of these lane rows, also under a bridge or in a tunnel."""
    return {(x + int(planner.DX[d]) * k, y + int(planner.DY[d]) * k) for x, y, d, _, n in rows for k in range(n + 2 if n else 1)}


def work(c, b, memory):
    """Go on with the open job: lay, switch, remove. True when it is done."""
    job = memory['open']; b.railtype = job['railtype']; was = [s for s in job['gone'] if s['name'] == 'track']
    b.use({'steps': [*job['lay'], *job['joints'], *was, *job.get('known', [])]})
    if not job['cut']:
        r = b.build({'steps': [*job['lay'], *job['signals'], *job['joints']]})
        if r['status'] != 'done': raise Halt(r['status'], f"a longer corner: {r.get('reason')}", tile=r.get('avoid'))
        end, first = time.monotonic() + LAST, was[0]
        while b.reserved(first) and not b.exists(remove(first)):
            if time.monotonic() > end: return False
            b._sleep(.1)
        b._build_step(0, remove(first)); job['cut'] = True; save(memory)
    end = time.monotonic() + LAST; inside = covered(job['old'][1:-1]) - covered(job['new'])
    while any(tuple(v['tile']) in inside for v in c.vehicles()) or any(b.reserved(s) for s in was[1:] if not b.exists(remove(s))):
        if time.monotonic() > end: return False  # the last train is still on its way out; the next look goes on
        b._sleep(.5)
    for s in job['gone'][1:]:
        if not b.exists(remove(s)): b._build_step(0, remove(s))
    return True


def swap(rows, old, new):
    """The lane with the new stretch in place of the old one, and where that was; or None."""
    for i in range(len(rows) - len(old) + 1):
        if rows[i] == old[0] and rows[i:i + len(old)] == old: return rows[:i] + new + rows[i + len(old):], i
    return None


def record(job):
    """The new stretch in the files of every line that has the old one."""
    dead = {(tuple(s['args']['tile']), s['args'].get('track')) for s in job['gone']}; fresh = [*job['lay'], *job['joints']]; more = len(job['new']) - len(job['old'])
    for f in [*config.DATA.glob('line_*.json'), *config.DATA.glob('mainline_*.json'), *(config.DATA / 'merge').glob('*.json')]:
        d = json.loads(f.read_text(encoding='utf-8')); main = d.get('mainline') or d; hit = False
        if isinstance(main.get('lanes'), dict):
            for name, rows in main['lanes'].items():
                if not (got := swap(rows, job['old'], job['new'])): continue
                main['lanes'][name], i = got; last = i + len(job['old']) - 1; hit = True
                main['slots'] = [s | {name: [n + more if n > last else n for n in s[name]]} for s in main.get('slots', []) if s[name][1] < i or s[name][0] > last]
        elif isinstance(d.get('lanes'), list):  # a branch knows the tiles of the lanes that it joins
            a, z = [r[:2] for r in job['old']], [r[:2] for r in job['new']]
            for n, rows in enumerate(d['lanes']):
                if got := swap([list(t) for t in rows], a, z): d['lanes'][n] = got[0]; hit = True
        if d.get('steps') and any(s['name'] in ('track', 'bridge', 'tunnel') and (tuple(s['args']['tile']), s['args'].get('track')) in dead for s in d['steps']):
            d['steps'] = [s for s in d['steps'] if s['name'] not in ('track', 'bridge', 'tunnel', 'signal') or (tuple(s['args']['tile']), s['args'].get('track')) not in dead] + fresh + job['signals']; hit = True
        if hit: tmp = f.with_suffix('.tmp'); tmp.write_text(json.dumps(d), encoding='utf-8'); tmp.replace(f)


def crew(c, budget, reserve):
    return stations.Crew(c, int(budget), company=config.COMPANY, server=config.SERVER, live=True, dry_run=False, reserve=int(reserve), log_file=config.DATA / f'build_log_{config.PORT}.jsonl', stop_file=config.STOP)


def go_on(c, world):
    """Finish what is open. True when nothing is open any more."""
    memory = load(); job = memory['open']
    if not job: return True
    b = crew(c, max(0, world.spendable), world.reserve)
    if not work(c, b, memory): return False
    record(job); memory['open'] = None; x, y = job['new'][0][:2]
    for k in [k for k in memory['tried'] if ',' in k and sum(abs(int(a) - b) for a, b in zip(k.split(','), (x, y))) < 60]: del memory['tried'][k]  # the corner of the other lane beside it has room now
    save(memory); w.log(f"fault repaired: a corner at {tuple(job['new'][0][:2])} is {sum(r[2] != r[3] for r in job['new'])} half tiles of diagonal now instead of {sum(r[2] != r[3] for r in job['old'])}, for {b.spent:,.0f}")
    return True


def step(c, world, state, grid=None, seconds=60):
    """Lay short corners again, the lines with the most trains first. Returns how many were done."""
    import strategy
    began, done = time.monotonic(), 0
    if not go_on(c, world): return 0
    memory = load(); day = strategy.day_of(world.status); speed = {e['id']: e['speed'] for e in world.engines if e.get('speed')}
    if all(day - memory['tried'].get(f"line {q['id']}", -10 ** 9) < 30 for q in state['lines'] if q['state'] == 'running'): return 0
    grid = grid or planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); R = tracks.Railway(grid, world.status['company'], world.stations)
    import merge, options
    shut = strategy.reserved() | merge.reserved_tiles(); busy = {*options.ask('move', 'busy', default=()), *world.renewing}; bridges = world.bridges
    for q in sorted(state['lines'], key=lambda q: -len(strategy.trains_of(world, q)) if q.get('stations') else 0):
        key = f"line {q['id']}"
        if q['state'] != 'running' or not q.get('double') or len(q.get('stations') or ()) != 2 or q.get('trouble') or q['id'] in busy or day - memory['tried'].get(key, -10 ** 9) < 30: continue
        if not (fast := speed.get(q['train']['engine'])): continue
        memory['tried'][key] = day; n = q['train']['wagons'] + 1; a, z = q['stations']; out, back = R.routes(a).get(z) or [], R.routes(z).get(a) or []
        plan = json.loads((config.DATA / f"line_{q['id']}.json").read_text(encoding='utf-8')); rt = plan['railtype']
        for name, P, mate in (('out', out, back), ('back', back, out)):
            for first, last in spots(P, n, fast):
                if first <= CLEAR or last >= len(P) - CLEAR: continue
                spot = f"{P[first]['tile'][0]},{P[first]['tile'][1]}"
                if day - memory['tried'].get(spot, -10 ** 9) < AGAIN: continue
                if time.monotonic() - began > seconds: memory['tried'].pop(key); save(memory); return done
                memory['tried'][spot] = day; kind, free, over = planner.masks(grid, shut); got = stretch(grid, kind, free, over, P, mate, first, last, n, fast)
                if not got: save(memory); continue
                i, j, new = got; job = job_of(grid, q, name, P, i, j, new, rt, 7, bridges); b = crew(c, 0, world.reserve); cost = b.estimate([*job['lay'], *job['joints']])
                if cost['failures'] and not all('track' in f.get('error', '') for f in cost['failures']): save(memory); continue
                if cost['cost'] * 1.3 > .25 * world.spendable: memory['tried'].pop(spot); save(memory); continue  # when there is more money
                memory['open'] = job; save(memory); memory['tried'].pop(key)
                if not go_on(c, world): return done
                return done + 1  # the map has changed: look again at the next round
    save(memory); return done
