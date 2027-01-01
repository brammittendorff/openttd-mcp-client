"""Passing places: a short second track beside a single line, so that two or three trains fit where a whole second lane has no room.

Path signals at both ends of the place let every train wait there until the track ahead is free up to the next safe spot: a platform of the station,
or the end of the next passing place. Each direction has its own side, so nobody meets anybody. A deadlock needs a train on every platform and on both
sides of every place at once, which is 2 x places + 4 trains; we never put more than 2 x places + 1 on a line."""
import json
import time

import config
import planner
from tracks import heading, turn8

RAIL = 1
PLACES = 4                        # on one line at most, laid at once or later
AWAY = .15                        # so far from its best spot at most, as a part of the line
PATIENCE = 45                     # seconds to wait until the train is out of the way
REST = 730                        # days before a line where a place failed is tried again
TRIED = 60                        # pairs of points that are looked at
SLOWER = 1.15                     # a round takes longer when trains wait for each other
CROSS = 1.1                       # time in the longest part of single track, against driving through it only (measured: 55 days for 51)


def most(places): return 2 * places + 1


def size(p): return 16 * (p[4] + 2) if p[4] else 16 if p[2] == p[3] else 8  # units, 16 to a tile


def parts(lane, loops):
    """The parts of the line where only one train fits, as [(units, first piece, last piece)] from the source on."""
    edge = [0, *(e for p in sorted(map(tuple, loops)) for e in p), len(lane)]; return [(sum(map(size, lane[i:j])), i, j) for i, j in zip(edge[::2], edge[1::2])]


def widest(lane, loops):
    """The longest of them, as a part of the line."""
    return max(p[0] for p in parts(lane, loops)) / max(1, sum(map(size, lane)))


def longer(trains, part):
    """How much longer a round takes than for a train alone. Every train needs the longest single part twice a round, and only one can be there: when that
    is full, one train more only makes all others wait."""
    return 1 if trains < 2 else max(SLOWER, trains * part * CROSS)


def plain(grid, p):
    """Is this piece of the first lane flat and still just this one track of ours, without a signal? Only there points or a signal can come."""
    x, y = p[:2]; return not p[4] and grid['type'][y, x] >> 4 == RAIL and grid['m5'][y, x] == 1 << int(planner.TRACK[p[2], p[3]])


def smooth(turns):
    """Can a train drive these pieces, [(in, out)], one after the other? It never turns 90 degrees at once."""
    h = [heading(*t) for t in turns]; return all(turn8(a, b) <= 1 for a, b in zip(h, h[1:]))


def groups(todo):
    """The steps per place: each ends with its two signals."""
    out, part = [], []
    for s in todo:
        part.append(s)
        if sum(x['name'] == 'signal' for x in part) == 2: out.append(part); part = []
    return out


def through(c, q, plan, signals):
    """Can trains drive from the source to the other end and back once these signals make the old side one-way? Read from the map, before they stand."""
    import routes
    from world import World
    lane, status = plan['mainline']['lanes']['out'], c.status(); land = routes.Land(planner.grid_from_bridge(c._exchange, tuple(status['map'])), status['company'], World(c).stations); real = land.moves
    shut = {(tuple(s['args']['tile']), s['args']['track'], s['facing']) for s in signals}
    land.moves = lambda x, y, d, last: (p for p in real(x, y, d, last) if p['kind'] != 'track' or ((x, y), int(planner.TRACK[p['d'], p['e']]), (p['d'] + 2) % 4) not in shut)  # nobody enters where the signal lets trains out
    (x, y, d, *_), (u, v, _, e, k) = lane[0], lane[-1]; back = (e + 2) % 4
    if k: u, v = planner.step((u, v), e, k + 1)
    return q['stations'][1] in land.reach([(x, y, d, 2 * d)])[0] and q['stations'][0] in land.reach([(int(u), int(v), back, 2 * back)])[0]


def spot(grid, main, n, share, blocked, away=AWAY):
    """A place for trains of n tiles near this part of the line: (first piece, last piece, second track, piece with the signal), or None. The second track may
    bend and bridge as it likes, it only has to leave the first one and come back to it."""
    lane = main['lanes']['out']; kind, free, over = planner.masks(grid, blocked); allow = planner.allowed(grid, free); room = 16 * (n + 1)
    half = {planner.UPPER: planner.LOWER, planner.LOWER: planner.UPPER, planner.LEFT: planner.RIGHT, planner.RIGHT: planner.LEFT}; flat = lambda p: grid['slope'][p[1], p[0]] == 0
    for p in lane:
        t = int(planner.TRACK[p[2], p[3]])
        for x, y in [planner.step(p[:2], p[2], k) for k in range(p[4] + 2)] if p[4] else [p[:2]]:
            allow[y, x] = 1 << half[t] if not p[4] and t in half and flat(p) and (x, y) not in blocked else 0
            if p[4]: over[y, x] = False
    ends = [i for i, p in enumerate(lane) if plain(grid, p) and flat(p) and tuple(p[:2]) not in blocked]; long = [0]
    for p in lane: long.append(long[-1] + size(p))
    middle = share * long[-1]; pairs = []
    for i in ends:
        if i < n + 9: continue
        for j in ends:
            inside = long[j] - long[i + 1]
            if inside > room * 2.5 or j > len(lane) - n - 9: break
            if j > i and inside >= room + 16 and abs((long[i] + long[j]) / 2 - middle) < away * long[-1] + 8 * n: pairs.append((abs((long[i] + long[j]) / 2 - middle) / 40 + inside / 16, i, j))
    for _, i, j in sorted(pairs)[:TRIED]:
        s = next((k for k in range(j - 1, i, -1) if plain(grid, lane[k])), None)  # the signal where a train waits before the points
        if s is None or long[s + 1] - long[i + 1] < room: continue
        (x, y, d, e, _), (u, v, d1, e1, _) = lane[i], lane[j]
        for a in range(4):
            if a in (e, (d + 2) % 4): continue
            for b in range(4):
                if b in (d1, (e1 + 2) % 4): continue
                got = planner.find_line(grid, kind, allow, over, planner.step((x, y), a), a, (u, v), b, margin=12, retries=2)
                if not got or sum(p['kind'] != 'track' for p in got) > 2: continue
                if not smooth([lane[i - 1][2:4], (d, a), *((p['d'], p['e']) for p in got), (b, e1), lane[j + 1][2:4]]): continue
                units = [16 * (p['span'] + 2) if p['kind'] != 'track' else 16 if p['d'] == p['e'] else 8 for p in got]; k = next((k for k, p in enumerate(got) if p['kind'] == 'track' and k), None)
                if k is not None and room <= sum(units[k:]) and sum(units) <= 2 * (long[j] - long[i]) + 96: return i, j, [(d, a), got, (b, e1), k], s


def steps(lane, place, rt, bridges, speed):
    """The work for one place: first all track, then the signal on the new side, and last the one on the old side, from which moment both sides are
    one-way. Until then a single train drives on as if nothing had changed, so work that stops halfway does no harm."""
    i, j, (first, new, last, k), s = place; turn = lambda d: (d + 2) % 4; q, old = new[k], lane[s]; points = lambda p, t: planner._track(p[:2], planner.TRACK[t], rt, 'loop')
    return (planner._line_steps(new, rt, 'loop', bridges, speed) + [points(lane[i], first), points(lane[j], last)]  # the points last, they lie where the train drives
            + [planner._signal(q['tile'], turn(q['e']), turn(q['d']), 'loop'), planner._signal(old[:2], old[2], old[3], 'loop')])


def find(grid, plan, places, blocked=(), bridges=None, speed=0, least=0, had=()):
    """([(first piece, last piece)], steps) for so many places on this single line, on top of those it had, or None."""
    main = plan['mainline']; n = max([least, main['train_length'], *(s['length'] for s in plan['stations'][:2])]); out = []
    lane = main['lanes']['out']; whole = sum(map(size, lane))
    for k in range(places):
        if had:  # one more in the middle of the longest single part
            units, i, j = max(parts(lane, [*had, *(g[:2] for g in out)])); share, away = (sum(map(size, lane[:i])) + units / 2) / whole, .3 * units / whole
        else: share, away = (k + 1) / (places + 1), min(AWAY, .4 / (places + 1))
        if not (got := spot(grid, main, n, share, blocked, away)): return None
        out.append(got)
    all_ = sorted([*map(tuple, had), *(g[:2] for g in out)])
    if any(a[1] + n >= b[0] for a, b in zip(all_, all_[1:])): return None
    return [g[:2] for g in out], [json.loads(json.dumps(s, default=int)) for g in out for s in steps(main['lanes']['out'], g, plan['railtype'], bridges, speed)]


KNOWN = {}  # {line: (day, what was found)}, for the search takes a second or two


def offer(c, world, q):
    """{places: (cost, where, steps)} that can be laid on this line now, on top of what it has. Reads and tests only."""
    import strategy
    f = config.DATA / f"line_{q['id']}.json"; plan = json.loads(f.read_text(encoding='utf-8'))
    had = q.get('loops') or []
    if q['double'] or 'mainline' not in plan: return {}
    today = strategy.day_of(world.status)
    if today - q.get('no_loops', -REST) < REST: return {}
    if q['id'] in KNOWN and 0 <= today - KNOWN[q['id']][0] < 60: return KNOWN[q['id']][1]
    speed = max((e['speed'] for e in world.engines if e['id'] == q['train']['engine']), default=0); grid, out = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])), {}
    for places in range(1, min(PLACES - len(had), 2 if had else PLACES) + 1):
        blocked, least = set(), strategy.full_length(world)  # as long as the platforms may ever become, else as long as they are
        for attempt in range(8):
            if not (got := find(grid, plan, places, blocked, world.bridges, speed, least, had)):
                if not least: break
                least = 0; continue
            where, todo = got; b = strategy.crew(c, 0, world.reserve); b.use(plan | {'steps': plan['steps'] + todo}); e = b.estimate(todo)
            if not e['failures']: out[places] = e['cost'] + 150 * e['unpriced'], where, todo; break
            blocked |= {tuple(x['tile']) for x in e['failures']}
    KNOWN[q['id']] = today, out; return out


def piece(lane, tile): return min(range(len(lane)), key=lambda i: abs(lane[i][0] - tile[0]) + abs(lane[i][1] - tile[1]))


def lay(c, q, state, where, todo, more):
    """Lay the places and note how many trains follow once the old one has driven through one of them. False when it could not be done; then the line is as it was."""
    import lines, strategy
    from builder import Halt
    from world import World
    world = World(c); f = config.DATA / f"line_{q['id']}.json"; plan = json.loads(f.read_text(encoding='utf-8')); lane = plan['mainline']['lanes']['out']; margin = plan['stations'][0]['length'] + 3
    b = strategy.crew(c, 0, world.reserve); b.use(plan | {'steps': plan['steps'] + todo}); e = b.estimate(todo); b.budget = int(e['cost'] * 1.3 + 300 * e['unpriced'] + 2_000)
    here = lambda: {str(v['id']): piece(lane, v['tile']) for v in strategy.trains_of(World(c), q)}
    clear = lambda: all(not i - margin <= at <= j + margin for at in here().values() for i, j in where)
    KNOWN.pop(q['id'], None); end = time.monotonic() + PATIENCE
    while not clear() and time.monotonic() < end: b._sleep(.5)
    if not clear(): raise Halt('refused', 'a train is where the passing place comes, so it is tried again later')
    work = lambda steps: b.build({'steps': steps, 'stations': plan['stations'], 'railtype': plan['railtype']}); parts_ = groups(todo)
    q['at_work'] = 'passing place'; strategy.save(state); r = work([s for g in parts_ for s in g[:-1]])  # the old side stays open both ways until all the rest stands and is right
    if r['status'] == 'done' and not through(c, q, plan, [g[-1] for g in parts_]): r = {'status': 'failed', 'reason': 'there is no way through it in both directions'}
    if r['status'] != 'done':
        if r['status'] == 'failed': q['no_loops'] = strategy.day_of(world.status)
        lines.scrap(b); q.pop('at_work', None); strategy.save(state); strategy.w.log(f"{q['a']} - {q['b']}: no passing place: {r.get('reason')}")
        if r['status'] != 'failed': raise Halt(r['status'], r.get('reason'))
        return False
    done = []
    for g, at in zip(parts_, where):
        r = work(g[-1:])
        if r['status'] == 'done' or b.exists(g[-1]): done.append((g, at)); continue
        b.undo_batch([s for s in g if s['name'] in ('track', 'bridge', 'tunnel')]); strategy.w.log(f"{q['a']} - {q['b']}: a passing place is taken away again: {r.get('reason')}")
    q.pop('at_work', None); more = more if len(done) == len(parts_) else min(more, max(0, most(len(q.get('loops', [])) + len(done)) - len(here())))
    if len(done) < len(parts_): q['no_loops'] = strategy.day_of(world.status)
    if not done: strategy.save(state); return False
    todo, where = [s for g, _ in done for s in g], [at for _, at in done]
    plan['steps'] += todo; f.write_text(json.dumps(plan), encoding='utf-8')
    q.update(loops=sorted([*q.get('loops', []), *(list(p) for p in where)]), spent=q.get('spent', 0) + b.spent); q.pop('no_double', None)
    if more: q['settle'] = {'more': more, 'since': strategy.day_of(world.status), 'at': here(), 'loops': True}
    strategy.save(state)
    strategy.w.log(f"{q['a']} - {q['b']}: {len(where)} passing place{'s' if len(where) > 1 else ''} laid for {b.spent:,}" + (f'; {more} more trains follow as soon as the old ones have driven through' if more else '')); return True


def safe(q, plan, at, tile):
    """Has a train that was at piece `at` when the signals came driven through a passing place? Only then its path is reserved, and others can see it."""
    lane = plan['mainline']['lanes']['out']; margin = plan['stations'][0]['length'] + 3; now = piece(lane, tile)
    return any(at < i and now > j + margin or at > j and now < i - margin for i, j in q['loops'])
