"""Hooks a new line onto an existing double track: a new station gets a short branch that joins and leaves the main line.

  hook.py options LINE                the freight sources that could use this main line, best first, with price, trains and profit; reads only
  hook.py plan SOURCE LINE            plan the best option of one source (part of its name) as a file for merge.py
  hook.py towns LINE                  towns near a main line
  hook.py town PLACE LINE STATION [--trains N]   plan a passenger branch from a town to one end of the main line
  then:  merge.py reserve | switch | watch | back | drop ID [--build]

LINE: line id from `merge.py find`, or part of its name.
reserve builds station and branch, with the way off the main line still closed. switch opens it and buys the trains. back sends the new trains
to a depot and closes the branch, so the main line is as before; switch starts them again. Trains are never sold.
A branch bridges over the other lane, roads and rail: nothing crosses on the level. The station lies on the branch, never on the main line. The
last signal stands right before the merge. The way in holds the trains that wait for their turn to load, and a line never gets more trains than
fit there, so a branch train never waits on the main line.

For strategy.py:  hook_options(c, world, mainline, sources) -> [Option];  hook(c, option, state) builds one;  resume(c, line, state) finishes it.
"""
import json
import math
import sys

import numpy as np

import config
import economy
import link
import merge
import planner
import tracks
from bridge_client import BridgeError
from builder import Halt, command
from merge import DAY, State, Worker, assemble_base, pick_bridges, plain, tiles_of
from world import World

REACH = 25           # station within this many tiles of a town centre
LONGEST = 7          # junctions, waiting places and signals are laid out for trains of this many tiles, whatever runs there now
SHARED = 1.25        # another destination must earn this much more than the shared end station
PLATFORMS = 2
FAR = 160            # tiles from the main line; the price of the branch counts anyway, this only saves planning time


def values(c, grid, place):
    """(centre, people per tile that no station of ours serves yet, name) of a town."""
    W = np.zeros(grid['type'].shape, np.int64)
    T = {t['name'].lower(): t for t in c.call('towns')['towns']}; m = [T[place.lower()]] if place.lower() in T else [t for n, t in T.items() if place.lower() in n]
    if len(m) != 1: sys.exit(f"'{place}' fits {len(m)} towns.")
    x, y = m[0]['tile']; r = REACH + 10
    for h in c.call('houses', x=max(0, x - r), y=max(0, y - r), w=2 * r, h=2 * r)['houses']: W[h[1], h[0]] = h[2]
    for s in c.stations(): u, v = s['tile']; W[max(0, v - 4):v + s['h'] + 4, max(0, u - 4):u + s['w'] + 4] = 0  # served already
    return (x, y), W, m[0]['name']


def branch(net, site, M, to_b, over=.8, join_before=None, leave_after=None):
    """The two links of one site: out onto the lane towards the destination, in from the other lane. None when there is no way."""
    X, Y = (f'{M.id} out', f'{M.id} back') if to_b else (f'{M.id} back', f'{M.id} out'); n, d = site.length, site.d
    x, y = net.lines[X], net.lines[Y]; at = np.array([site.at(n + 7, 1)])
    def close(T): D = tracks._dist(at, T['xy'])[0]; return D < D.min() + 70
    ok, no = close(x), close(y)
    join = {k: v for k, v in net.join(X, None, join_before, cost=over * (x['pos'][-1] - x['pos'])).items() if ok[v[1][1]]}
    low = min((v[0] for v in join.values()), default=0); join = {k: (v[0] - low, v[1]) for k, v in join.items()}
    front = [(u, v) for u, v in (site.at(n + 7, 0), site.at(n + 8, 0)) if net.free[v, u]]  # the way out must not shut the way in, right in front of it
    for u, v in front: net.free[v, u] = False
    one = net.link(f'{site.town} out', [(*site.at(n + 7, 1), d, 1, 0, None)], join)
    for u, v in front: net.free[v, u] = True
    if not one: return None
    leave = [w for w in net.leave(Y, leave_after, cost=over * y['pos']) if no[w[5][1]]]
    two = net.link(f'{site.town} in', leave, {(*site.at(n + 6, 0), (d + 2) % 4, r): (0, None) for r in (0, 1, 2)}, beside=f'{site.town} out')
    if not two or two['pos'][-1] < net.L + 2: return None
    return one, two


class Own:
    """The station of a line that exists already. Its branches leave and join the old track close to it, so nothing is built at the source.
    far: how many tiles from the station they may do so; a line that already runs towards the main line uses its own track much longer."""
    far = 70

    def __init__(self, info, line, first): self.town, self.info, self.line, self.first, self.length = info['town'], info, line, first, info['length']

    def branch(self, net, M, to_b, join_before=None, leave_after=None):
        O = self.line; ways = ('out', 'back') if self.first == O.a else ('back', 'out'); X, Y = (f'{M.id} out', f'{M.id} back') if to_b else (f'{M.id} back', f'{M.id} out'); x, y = net.lines[X], net.lines[Y]
        away, home = (net.lines[f'{O.id} {v}'] for v in ways)
        off = [w for w in net.leave(f'{O.id} {ways[0]}', cost=1.5 * away['pos']) if away['pos'][w[5][1]] <= self.far]
        one = off and net.link(f'{self.town} out', off, net.join(X, None, join_before, cost=.8 * (x['pos'][-1] - x['pos'])))
        if not one: return None
        left = home['pos'][-1] - home['pos']; on = {k: v for k, v in net.join(f'{O.id} {ways[1]}', cost=1.5 * left).items() if left[v[1][1]] <= self.far}
        two = on and net.link(f'{self.town} in', net.leave(Y, leave_after, cost=.8 * y['pos']), on, beside=f'{self.town} out')
        return (one, two) if two and two['pos'][-1] >= net.L + 2 else None


def waiting(net, site):
    """Trains that can wait on the way in without touching the main line: one before the station, one more for every signal."""
    return 1 + len(net.signals(f'{site.town} in', net.L + 1))


def best_branch(net, sites, M, to_b, **limits):
    """The site with the shortest branch, preferring room for waiting trains; its links stay laid. (site, links) or None."""
    best = None; tries = 0; xy = np.concatenate([net.lines[f'{M.id} {v}']['xy'] for v in ('out', 'back')]); n = lambda s: 1.2 * int(np.abs(xy - s.at(s.length + 7, 0)).sum(1).min()) - getattr(s, 'bonus', 0)
    if sites and isinstance(sites[0], Own): n = lambda s: 0
    for site in sorted(sites, key=n):
        if best and (n(site) >= best[0] or tries == 4): break  # even the straight way would be longer
        k = net.snapshot()
        for x, y in () if isinstance(site, Own) else site.footprint(): net.free[y, x] = net.over[y, x] = False
        got = site.branch(net, M, to_b, **limits) if isinstance(site, Own) else branch(net, site, M, to_b, **limits)
        if got:
            tries += 1; cost = sum(float(g['pos'][-1]) for g in got) + 15 * max(0, 3 - waiting(net, site)) - getattr(site, 'bonus', 0)
            if best is None or cost < best[0]: best = cost, net.snapshot(), site, got
        net.restore(k)
    if not best: return None
    net.restore(best[1]); return best[2:]


def refused(c, steps):
    """Pieces the game would not build: [(step, why)]. A train that happens to stand there does not count."""
    bad, seen, T = [], set(), [x for x in steps if x['name'] != 'signal']
    for i in range(0, len(T), 200):
        for x, r in zip(T[i:i + 200], c.test_many([command(x) for x in T[i:i + 200]])):
            e = r.get('error', '').lower()
            if not r.get('ok') and 'already' not in e and 'train in the way' not in e and not tiles_of([x]) & seen: bad.append((x, r['error']))
            seen |= tiles_of([x])
    return bad


def plan_line(c, grid, status, M, rt, find, to_b, find_end=None, span=None, short=3, own=None):
    """Plan branches until the game accepts them. find(blocked, length) -> sites of the new station; find_end the same for a new destination.
    Returns the plan, or a text that says why not."""
    blocked = merge.reserved_tiles(); why = ''
    size = min(LONGEST, status.get('limits', {}).get('train_length', LONGEST)); short = min(size, short)
    for _ in range(6):
        got = end = None; seen = [0, 0, 0]  # sites for the new station, those with a branch, sites at the other end
        for keep, n in dict.fromkeys(((1, size), (0, size), (1, short), (0, short))):
            net = tracks.Net(grid, status['company'], blocked, keep, size, span); net.limit = 2_000_000; merge.add(net, M); own and merge.add(net, own.line); at = [own] if own else find(blocked, n); got = best_branch(net, at, M, to_b); seen[0] = max(seen[0], len(at)); seen[1] += bool(got)
            if got and find_end:
                out, back = got[1]; far = find_end(blocked, n); seen[2] = max(seen[2], len(far)); end = best_branch(net, far, M, not to_b, join_before=back['start'][1] - 20, leave_after=out['end'][1] + 20)
                if not end: got = None
            if got: break
        if not got: return why or ('no free flat land for a station at the source' if not seen[0] else f'{seen[0]} places for a station, but from none a way to the main line and back' if not seen[1]
                                   else 'no free flat land for a station at the destination' if not seen[2] else 'no way from the main line to the destination and back')
        S = assemble(net, [got, end] if end else [got], M, to_b, rt); pick_bridges(c, S['steps']); bad = refused(c, S['steps'])
        if not bad: break
        for x, e in bad: blocked |= tiles_of([x]) if x['name'] == 'station' else {tuple(x['args']['tile'])}; why = f"the game refuses a piece at {tuple(x['args']['tile'])}: {e}"
        if any('authority' in e.lower() for _, e in bad): return why
    else: return why
    cost = merge.price(c, S['steps'] + S['gates'])
    if cost is None: return 'the game refuses a piece'
    S['cost'] = round(cost * 1.06 + 150 * sum(q['name'] == 'signal' for q in S['steps'])); S['company'] = status['company']; S['server'] = status.get('server_address'); return State(S)


def assemble(net, ends, M, to_b, rt):
    """The plan as plain data. ends: [(site, links)] of the new station and, when it is new too, the destination."""
    gap = net.L + 1; first, second, track, late, sig, infos, gates, zones = [], [], [], [], [], [], [], []
    X, Y = (net.lines[f'{M.id} {v}'] for v in (('out', 'back') if to_b else ('back', 'out')))
    for (site, (out, back)), there, lane in zip(ends, ('source', 'end'), (Y, X)):
        own = isinstance(site, Own); st, throat, depot, sg, info = ([], [], [], [], site.info) if own else planner._station_steps(site, rt, f'station_{there}'); infos.append(info)
        t1, s1, off, end = net.steps(f'{site.town} out', rt, gap); t2, s2, opening, on = net.steps(f'{site.town} in', rt, gap)
        first += st; second += throat; track += [off] * own + t1 + t2 + [on] * own + [end]; late += depot; sig += sg + s1 + s2; i = back['start'][1]; P = lane['pieces']
        gates.append(opening | {'on': P[i]['track'], 'way': there, 'kind': 'on'}); zones.append({'way': there, 'tiles': [list(p['tile']) for p in P[max(0, i - 12):i + 4]]})
    a, (out, back) = ends[0]; j, i = out['end'][1], back['start'][1]; k, m = len(X['pos']) - 1, 0; tail = nose = 0
    if len(ends) > 1: eo, ei = ends[1][1]; k, m = ei['start'][1], eo['end'][1]; tail, nose = float(ei['pos'][-1]), float(eo['pos'][-1])
    trip = float(out['pos'][-1] + X['pos'][k] - X['pos'][j]) + tail, float(back['pos'][-1] + Y['pos'][i] - Y['pos'][m]) + nose; known, name = [], f'hook_{a.x}_{a.y}' if not isinstance(a, Own) else f"move_{a.info['tile'][0]}_{a.info['tile'][1]}"
    if isinstance(a, Own):  # the stretch of old track between the station and the switches
        away, home = net.lines[out['start'][0]], net.lines[back['end'][0]]; u, v = out['start'][1], back['end'][1]
        trip = trip[0] + float(away['pos'][u]), trip[1] + float(home['pos'][-1] - home['pos'][v]); known = merge.as_steps([away['pieces'][u], home['pieces'][v]], 'old')
        known += merge.as_steps(away['pieces'][:u] + home['pieces'][v:], 'old')
    S = assemble_base(name, M, rt) | {'own': isinstance(a, Own),
        'kind': 'hook', 'guest': a.town, 'names': [a.town, M.name], 'sites': infos, 'dest': None if len(ends) > 1 else M.b if to_b else M.a, 'to_b': to_b,
        'want': 1, 'cargo': None, 'trains': [], 'steps': first + second + track + late + sig, 'gates': gates, 'zones': zones,
        # the last tiles at the ends are left out: end stations may be rebuilt larger
        'host': merge.as_steps(X['pieces'][max(j, X['lo'] + 15):min(k, X['hi'] - 15)], 'main') + merge.as_steps(Y['pieces'][max(m, Y['lo'] + 15):min(i, Y['hi'] - 15)], 'main')}
    S['lanes'] = [[list(p['tile']) for p in w] for w in M.ways.values()]
    S['known'] = merge.as_steps([lane['pieces'][g[0]['end'][1]] for (_, g), lane in zip(ends, (X, Y))], 'main') + known  # the track that is already there where a branch joins
    S['summary'] = {'links': [round(float(g['pos'][-1])) for _, l in ends for g in l], 'round_trip': round(sum(trip)), 'there': round(trip[0]), 'length': a.length,
                    'room': PLATFORMS + waiting(net, a)}
    S['longest'] = max(*trip, *(tracks.total(w) for w in M.ways.values()))
    S['route'] = sorted(tiles_of(S['steps'] + S['known'] + [q for v, w in M.ways.items() for q in merge.as_steps(w, v)])); S['hubs'] = [] if S['dest'] is None else [S['dest']]
    return json.loads(json.dumps(S, default=plain))


# -- options for the bot ---------------------------------------------------
class Option:
    """One source hooked onto the main line. Has the fields of strategy.Choice (cargo, src, dst, plan, offers, offer, rate), so both can compete."""

    def __init__(self, cargo, src, dst, plan, offers, shared):
        self.cargo, self.src, self.dst, self.plan, self.shared = cargo, src, dst, plan, shared
        self.offers, self.offer, self.reason, self.other = economy.ladder(offers), economy.best(offers), '', None

    price = property(lambda s: s.plan['cost'])            # track and station
    capital = property(lambda s: s.offer.capital)         # with trains
    profit = property(lambda s: s.offer.net)              # expected, a year
    trains = property(lambda s: s.offer.trains)
    room = property(lambda s: s.plan['room'])             # most trains this line may ever get
    rate = property(lambda s: s.offer.net / s.offer.capital)

    def beats(self, choice, good_enough=.85):
        """Better than a separate line? A little less is accepted: it saves track and land and keeps the network together."""
        return self.offer.score >= good_enough * choice.offer.score


def station_at(c, tile, stations=None):
    """The station that covers a tile now; it may have grown since the plan."""
    t = c.call('tiles_at', list=[list(tile)])['tiles'][0]
    return next((s for s in stations or c.stations() if s['id'] == t[2]), None) if t[0] >> 4 == tracks.STATION else None


def main_line(c, world, mainline, grid):
    """The Line of a data/mainline file as it lies on the map now. Raises Halt when it cannot carry others."""
    paper = mainline.get('paper')
    if not paper and set(mainline['built']) != {'out', 'back'}: raise Halt('refused', 'the main line has one lane only')
    st = [station_at(c, s['tile'], world.stations) for s in mainline['stations'][:2]]
    if None in st: raise Halt('refused', 'an end station of the main line is gone')
    ids = [s['id'] for s in st]
    if paper: return on_paper(grid, world, mainline, st)
    M = tracks.line_between(tracks.Railway(grid, world.status['company'], world.stations), *ids, tracks.trains_of(*ids, world.trains))
    if not M or M.single: raise Halt('refused', 'the main line is not a whole double track on the map')
    return M


def on_paper(grid, world, mainline, ends):
    """A single line as if its second lane lay there already, drawn on this copy of the map. mainline['paper']: the tiles that get a signal.
    So a branch can be planned before the lane is paid for."""
    ways = {}; signals = {tuple(t) for t in mainline['paper']}
    for v, lane in mainline['lanes'].items():
        ways[v] = P = []
        for x, y, d, e, n in lane:
            q = {'kind': 'track', 'tile': (x, y), 'track': int(tracks.TRACK[d, e]), 'd': d, 'e': e}
            if n: q = {'kind': 'bridge', 'tile': (x, y), 'end': (int(x + tracks.DX[d] * (n + 1)), int(y + tracks.DY[d] * (n + 1))), 'span': n, 'd': d, 'e': d}
            P.append(q)
            for u, w in (q['tile'], q.get('end', q['tile'])):
                if grid['type'][w, u] >> 4 in (tracks.RAIL, tracks.BRIDGE): continue  # it lies there really
                grid['type'][w, u] = (tracks.BRIDGE if n else tracks.RAIL) << 4; grid['m1'][w, u] = world.status['company']; grid['m5'][w, u] = 0x80 if n else 1 << q['track'] | (64 if (u, w) in signals else 0)
    return tracks.Line(ends[0]['id'], ends[1]['id'], (ends[0]['name'], ends[1]['name']), ways['out'], ways['back'], tracks.trains_of(ends[0]['id'], ends[1]['id'], world.trains))


def hook_options(c, world, mainline, sources=None, say=lambda text: None, most=4, whole=None, goal=None):
    """What can be hooked onto this main line now, best first: a list of Option, at most one per source.

    sources: industry rows or ids; None = every source without a station of ours. As much as possible goes to the shared end station; another
    destination is chosen only when it is worth SHARED times as much, and `reason` then gives both figures. Reads only.
    goal: id of an end station; only that destination is planned, also when it earns little. For gather.py, which judges all lines together.
    whole: {source id: Own or None} for sources whose present transport by us will stop, so that everything they make counts; with Own their station is kept. A quick estimate for every source comes first; only the best `most` of them are really planned and priced.
    """
    import strategy
    grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); M = main_line(c, world, mainline, grid); rt = mainline['railtype']
    want = None if sources is None else {s if isinstance(s, int) else s['id'] for s in sources}; takes = {s['id']: {q[0] for q in s['cargo'] if q[3]} for s in world.stations}
    here = {i['id']: i for i in world.industries}; made = {}; names = {s['id']: s['name'] for s in world.stations}
    for cargo, i, j, amount in world.routes():
        if i['id'] in want if want is not None else not i['own_stations']: made.setdefault((cargo, i['id']), (amount, []))[1].append(j)
    for i in world.industries:
        for cargo, n, _ in i['produces']:
            if i['id'] in (whole or {}) and n: made[cargo, i['id']] = n, [j for j in world.industries if j is not i and cargo in j['accepts'] and not j['platform']]
    ends = {s: serves(c, s, world.stations) for s in (M.a, M.b)}; out = []; speed = slowest(world, M)
    busy = merge.load_of(world.engines, M, tracks.read_lines(grid, world.status['company'], world.stations, world.trains)[1], grid, world.stations, strategy.swims(world))
    span = min(20, max((b[3] for b in world.bridges), default=1))
    mid = lambda q: (q['tile'][0] + q['w'] // 2, q['tile'][1] + q['h'] // 2); xy = np.array([p['tile'] for w in M.ways.values() for p in w])
    near = lambda q: tuple(map(int, xy[np.abs(xy - mid(q)).sum(1).argmin()])); off = lambda q: int(np.abs(xy - mid(q)).sum(1).min())

    def sites(q, cargo, load):
        def f(blocked, n):
            kind, free, _ = planner.masks(grid, blocked); got = strategy.industry_sites(c, grid, free, kind, q, near(q), n, cargo, load, tries=120, keep=12, far=load, slopes=True)
            for s in got: s.town = q['name']
            return got
        return f

    space = {e: merge.platforms(grid, next(s for s in world.stations if s['id'] == e))[1] for e in (M.a, M.b)}; tile = strategy.track_price(c, grid, planner.masks(grid)[1], rt)
    spot = {e: next(s['tile'] for s in world.stations if s['id'] == e) for e in (M.a, M.b)}; todo = []

    def guess(cargo, i, amount, to, n, shared, room=9):
        """Worth a year of the best train on estimated costs, or 0."""
        far = abs(mid(i)[0] - to[0]) + abs(mid(i)[1] - to[1]); price = 1.5 * tile * (2.4 * off(i) + 40) * (1 if shared else 2)
        return max((o.worth for o in economy.offers(world, rt, cargo, amount, far, 1.1 * far, lambda double: price if double else 10 ** 9, n, room) if o.score > -math.inf and o.net > 0), default=0)

    for (cargo, k), (amount, users) in made.items():
        i = here[k]; amount *= .5 if i['other_stations'] else 1
        if off(i) > FAR: say(f"{i['name']}: {off(i)} tiles from the main line, too far"); continue
        jobs = [(guess(cargo, i, amount, spot[e], space[e], True), True, to_b, next((j for j in users if j['id'] in ends[e]), {'id': None, 'name': names[e]}), None, space[e])
                for e, to_b in ((M.a, False), (M.b, True)) if cargo in takes[e]]
        if goal is not None: jobs = [(max(1, j[0]), *j[1:]) for j in jobs if (M.b if j[2] else M.a) == goal]; users = []
        known = {j[3]['id'] for j in jobs}; ours = max((j[0] for j in jobs), default=0); long = max(space.values())
        for j in users:
            if j['id'] in known or off(j) > 40 or (d := ahead(M, near(i), near(j))) is None: continue
            if (g := guess(cargo, i, amount, mid(j), long, False)) > SHARED * ours: jobs.append((g, False, d, j, sites(j, cargo, False), long))
        jobs = sorted(((q for q in jobs if q[0] > 0)), key=lambda q: -q[0])
        if jobs: todo.append((jobs[0][0], cargo, i, amount, [q for q in jobs if q[1]] + [q for q in jobs if not q[1]][:1]))
        else: say(f"{i['name']}: no destination on this line pays for {world.cargos[cargo]['name'].lower()}")
    for n, (_, cargo, i, amount, jobs) in enumerate(sorted(todo, key=lambda q: -q[0])):
        if n >= most: say(f"{i['name']}: {world.cargos[cargo]['name'].lower()} promises less than the others, not planned now"); continue
        found = []
        for _, shared, to_b, j, end, L in jobs:
            own = (whole or {}).get(i['id']); L = min(L, own.length) if own else L
            name = f"{i['name']} - {j['name']}"; S = plan_line(c, grid, world.status, M, rt, sites(i, cargo, True), to_b, end, span, L, own)
            if isinstance(S, str): say(f'{name}: {S}'); continue
            if not own:  # a station farther away reaches the source with one joined tile
                kind, free, _ = planner.masks(grid, tiles_of(S['steps']))
                if bad := strategy.put_feet(c, {'railtype': rt, 'steps': S['steps'], 'mainline': {'lanes': {}}, 'stations': S['sites'][:1]}, kind, free, cargo, i, j): say(f'{name}: {bad}'); continue
                S['cost'] += strategy.FOOT * ('foot' in S['sites'][0])
            r = S['summary']; far = distance(S, world.stations); S['fits'] = L = min(r['length'], L); S['room'] = room = min(r['room'], busy.room(r, speed, L, (M.b if to_b else M.a) if shared else None, max(3, merge.train_length(M)) if M.trains else None))
            if room < 1: say(f'{name}: {busy.full}'); continue
            o = Option(cargo, i, j, S, [o for o in economy.offers(world, rt, cargo, amount, far, r['round_trip'] / 2, lambda double: S['cost'] if double else 10 ** 9, L, room)
                                        if o.double and o.engine['speed'] >= speed], shared)
            if not o.offer or o.profit <= 0 and goal is None: say(f"{name}: would not earn back its price of about {S['cost']:,}, or there is not enough money"); continue
            S.update(cargo=cargo, amount=round(amount), distance=far); found.append(o)
        if not found: continue
        best = max(found, key=lambda o: o.offer.worth); ours = max((o for o in found if o.shared), key=lambda o: o.offer.worth, default=None)
        o = ours if ours and best.offer.worth < SHARED * ours.offer.worth else best; o.other = max((q for q in found if q is not o), key=lambda q: q.offer.worth, default=None)
        o.reason = words(o, off(i)); say(f"{i['name']} - {o.dst['name']}: {o.reason}"); out.append(o)
    return sorted(out, key=lambda o: -o.offer.score)


def words(o, off):
    r = o.plan['summary']; t = (f"{off} tiles from the main line; branch of {sum(r['links'])} tiles for about {o.price:,}, together with {o.offer.words().split(', double')[0]} about {o.capital:,.0f}; "
                               f"paid for {o.plan['distance']} tiles, expected to earn {o.profit:,.0f} a year ({o.rate:.0%})")
    if o.other: t += f"; to {o.other.dst['name']} instead {o.other.profit:,.0f} a year"
    return t + ('' if o.shared else ', clearly less' if o.other else '; the shared end station is no choice for this')


def serves(c, sid, stations):
    s = next(s for s in stations if s['id'] == sid); return {i for a in c.call('catchment', list=[[*s['tile'], s['w'], s['h']], *([*t, 1, 1] for t in s.get('feet', []))])['areas'] for i in a['industries']}


def ahead(M, a, b):
    """Is place b further along the out lane than a (True), further along the back lane (False), or too near to it (None)?"""
    i, j = (min(range(len(M.ways['out'])), key=lambda k: abs(M.ways['out'][k]['tile'][0] - q[0]) + abs(M.ways['out'][k]['tile'][1] - q[1])) for q in (a, b))
    return j > i if abs(i - j) > 40 else None


def slowest(world, M):
    """Nothing slower than the trains that are there: it would hold them up."""
    kinds = {e['id']: e['speed'] for e in world.engines}; return min((kinds.get(v['engine'], 0) for v in M.trains), default=0)


def distance(S, stations):
    """What the game pays for: from station to station."""
    x, y = S['sites'][0]['tile']; u, v = S['sites'][1]['tile'] if S['dest'] is None else next(s['tile'] for s in stations if s['id'] == S['dest'])
    return abs(x - u) + abs(y - v)


def order(S, offer):
    S.update(want=offer.trains, train={'engine': offer.engine['id'], 'wagon': offer.wagon['id'], 'wagons': offer.wagons}, train_cost=offer.train_cost); return S


def hook(c, option, state=None, wait=False):
    """Build an option: station, branch, then the trains. state: the bot's play.json, which gets a line for it. After a stop, resume() goes on.
    wait: only lay the branch; the main line stays closed and the line is 'waiting' until resume() is called."""
    import strategy
    o, S, world = option.offer, order(option.plan, option.offer), World(c); n = max([q['id'] for q in state['lines']] if state else [0], default=0) + 1
    line = {'id': n, 'state': 'building', 'hook': S['id'], 'main': S['host_id'], 'cargo': option.cargo, 'src': option.src['id'], 'dst': option.dst['id'], 'a': option.src['name'],
            'b': option.dst['name'], 'double': True, 'trains': o.trains, 'room': option.room, 'train': S['train'], 'train_cost': o.train_cost, 'capital': round(o.capital),
            'expected': round(o.net), 'before': [v['id'] for v in world.trains], 'started': [world.status['year'], world.status['month']]}
    S.save()
    if bad := Hook(c, S, False).b.estimate(S['steps'])['failures']: raise Halt('failed', f"the land for the branch has changed: {bad[0]['error']}", tile=bad[0]['tile'])  # something else was built since it was planned
    if state is not None:
        plan = {'railtype': S['railtype'], 'steps': S['steps'], 'stations': (S['sites'] * 2)[:2], 'stats': {'distance': S['distance']}}
        (config.DATA / f'line_{n}.json').write_text(json.dumps(plan), encoding='utf-8'); state['lines'].append(line); strategy.save(state)
    return resume(c, line, state, wait)


def resume(c, line, state=None, wait=False):
    """Finish a hook-up that is not running yet. Returns the line."""
    import strategy
    S, world = State.load(line['hook']), World(c); track = 0 if S['state'] in ('reserved', 'switching', 'on_trunk') else S['cost']
    need = track + S['want'] * S['train_cost']; W = Hook(c, S, True, budget=int(need * 1.25 + 5_000), reserve=int(world.reserve))
    if (short := need + world.reserve - world.money) > 0:
        if short > world.borrowable: raise Halt('budget', f'{short:,.0f} more is needed than there is')
        strategy.bank(W.b, short)
    if S['state'] in ('planned', 'reserving', 'dropped'): W.reserve()
    if wait:
        line.update(state='waiting', stations=S['stations'], spent=S['spent']); state is not None and strategy.save(state); return line
    W.switch(); line.update(state='running', stations=S['stations'], spent=S['spent'])
    if state is not None: strategy.save(state)
    return line


class Hook(Worker):
    """The steps of a merge for a new line: opening buys the trains, going back parks them in a depot."""

    def maker(self):
        from strategy import Crew

        class Buyer(Crew):  # the bot's builder; without a chosen train it picks one itself
            def choose(self, *a): return Crew.choose(self, *a) if self.pick else super(Crew, self).choose(*a)
            def wagon_list(self, *a): return Crew.wagon_list(self, *a) if self.pick else super(Crew, self).wagon_list(*a)
        Buyer.pick = self.S.get('train'); return Buyer

    def reserve(self):
        r = super().reserve()
        if not self.dry:
            ids = [station_at(self.c, s['tile'])['id'] for s in self.S['sites']]; self.S['dest'] = self.S['dest'] if len(ids) == 1 else ids[1]
            self.S['stations'] = [ids[0], self.S['dest']]; self._save()
            if self.S['sites'][0].get('foot'):
                import strategy
                at = self.S.get('guest'); src = next((i['id'] for i in World(self.c).industries if i['name'] == at), None); pick, self.b.pick = getattr(self.b, 'pick', None), None
                strategy.lay_feet(self.b, {'railtype': self.S['railtype'], 'steps': self.S['steps'], 'mainline': {'lanes': {}}, 'stations': self.S['sites'][:1]}, {'id': 0, 'stations': ids[:1], 'a': at, 'b': self.S['names'][-1], 'cargo': self.S['cargo'], 'src': src, 'dst': src}); self.b.pick = pick; self._save()
        return r

    def guests(self, vehicles, known=None):
        S = self.S; by = {v['id']: v for v in tracks.trains_of(*S['stations'], vehicles, S['hubs'], known)} if len(S['stations']) == 2 else {}
        for v in vehicles:  # trains that have not called anywhere yet; only needed while the client does not tell orders
            if v['id'] in S['trains'] and v['primary'] and 'stops' not in v and v['last_station'] in (65535, *S['stations']): by[v['id']] = v
        S['trains'] = sorted(by); return list(by.values())

    def stops(self):
        """Every line loads by its own orders at its own station, so trains of different sources never wait for each other's cargo."""
        S = self.S; a, z = S['stations']; go = lambda s, **k: {'name': 'order_station', 'args': {'station': s} | k}
        if S['cargo'] is None: return [go(a), go(z)]
        return [go(a, full_load=True), {'name': 'order_service', 'args': {'tile': S['sites'][0]['depot']}}, go(z)]

    def _change_over(self):
        S = self.S; self._lay(S['gates'][::-1]); have = self.guests(self.c.vehicles())  # the way to a new destination opens first
        for v in have:
            if v['stopped'] and v['in_depot']: self.b._start(v['id']); self.b._sleep(.5)
        end = next(s for s in self.c.stations() if s['id'] == S['dest'])
        size = S.get('fits') or min([S['sites'][0]['length'], *(merge.train_length(tracks.Line(0, 0, ('', ''), [], [], [v])) for v in tracks.trains_of(*S['host_stations'], self.c.vehicles(), S['hubs']))])
        while len(have) < S['want']:  # trains that fit the platforms at both ends
            plan = {'railtype': S['railtype'], 'stations': [S['sites'][0] | {'length': size} | self._shop(end), S['sites'][0] | {'tile': end['tile'], 'town': end['name'], 'length': size}]}
            r = self.b.trains(plan, 1, template=have[0]['id'] if have else None, stops=self.stops())
            S['trains'] += r['trains']; self._save()
            if r['status'] != 'done': raise Halt(r['status'], r.get('reason'), tile=r.get('avoid'))
            have = self.guests(self.c.vehicles())

    def _shop(self, end):
        """Where to buy. At a station with a separate way in and out the depot lies on the way out: a new train would first drive empty to the destination
        and back before it loads. The depot at the destination lies on the way to the source."""
        f = config.DATA / f"line_{self.S.get('host_id')}.json"
        if self.S['sites'][0].get('kind') != 'through' or not f.exists(): return {}
        there = next((s for s in json.loads(f.read_text(encoding='utf-8'))['stations'] if list(s['tile']) == list(end['tile'])), None)
        return {'depot': there['depot']} if there and there.get('kind') == 'through' and there.get('depot') else {}

    def _return(self, days=400):
        t0 = self.c.status()['tick']; told = {}
        while out := [v for v in self.guests(self.c.vehicles()) if not (v['stopped'] and v['in_depot'])]:
            t = self.c.status()['tick']
            for v in out:
                if not v['to_depot'] and t - told.get(v['id'], -DAY) >= DAY: self.b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}}); told[v['id']] = t
            if t - t0 > days * DAY: raise Halt('failed', f'{len(out)} trains did not reach a depot; the branch stays open', tile=out[0]['tile'])
            self.b._sleep(.5)
        for g in self.S['gates']: self._clear(self._zone(g['way'])); self._remove_own(g)

    def drop(self):
        if self.guests(self.c.vehicles()): raise Halt('refused', 'this line has trains in a depot; they are never sold by the bot, so the branch stays. Sell them yourself first')
        r = super().drop(); foot = self.S['sites'][0].get('foot')
        if foot and not self.dry and self.b._tile(foot)[0] >> 4 == 5 and any(s['id'] == self.S['stations'][0] for s in self.c.stations()): self.b._post({'name': 'clear', 'args': {'tile': list(foot)}})  # its joined tile
        return r


def towns(c, line):
    _, _, L, _ = merge.world(c); M = merge.pick(L, line); xy = np.array([p['tile'] for w in M.ways.values() for p in w]); rows = []; near = [s['tile'] for s in c.stations()]
    for t in c.call('towns')['towns']:
        d = int(np.abs(xy - t['tile']).sum(1).min())
        if d <= 70 and not any(abs(t['tile'][0] - x) + abs(t['tile'][1] - y) < 15 for x, y in near): rows.append((t['population'], t['name'], d))
    return M, sorted(rows, reverse=True)


def town(c, place, line, end, trains=3):
    """Plan a passenger branch from a town to one end of the main line."""
    s, grid, L, _ = merge.world(c); M = merge.pick(L, line)
    if M.single: sys.exit('This line has only one track. A branch needs a double track.')
    want = [i for i, n in ((M.a, M.names[0]), (M.b, M.names[1])) if end.lower() in n.lower() or end == str(i)]
    if len(want) != 1: sys.exit(f"'{end}' must be one end of {M.name}.")
    rt = merge.same_rail(c, M)
    if rt is None: sys.exit('The main line has no single rail type.')
    centre, W, name = values(c, grid, place); xy = np.array([p['tile'] for w in M.ways.values() for p in w]); toward = tuple(map(int, xy[np.abs(xy - centre).sum(1).argmin()]))
    def sites(blocked, n):
        kind, free, _ = planner.masks(grid, blocked); planner.WEIGHT = W
        try: got = planner.find_sites(grid, free, kind, centre, n, toward, REACH, 10)
        finally: planner.WEIGHT = None
        for q in got: q.town = name; q.bonus = 100 * q.houses / max(1, got[0].houses)
        return got
    S = plan_line(c, grid, s, M, rt, sites, want[0] == M.b, short=merge.train_length(M) if M.trains else 3)
    if isinstance(S, str): sys.exit(f'{name}: {S}')
    kinds = c.engines(); speed = {q['id']: q['speed'] for q in kinds}; busy = merge.load_of(kinds, M, L, grid, c.stations())
    S['room'] = min(S['summary']['room'], busy.room(S['summary'], min((speed.get(v['engine']) or 100 for v in M.trains), default=100), merge.train_length(M) if M.trains else 3, want[0]))
    if S['room'] < 1: sys.exit(busy.full)
    if trains > S['room']: print(f"Only {S['room']} trains: more could block the main line.")
    S['want'] = min(trains, S['room']); return S.save()


def main(a):
    trains = 3
    if '--trains' in a: i = a.index('--trains'); trains = int(a[i + 1]); del a[i:i + 2]
    need = {'options': 2, 'plan': 3, 'towns': 2, 'town': 4}
    if not a or len(a) < need.get(a[0], 99): sys.exit(__doc__)
    with link.Lock(config.DATA / 'link.lock', wait=30):
        c, _ = merge.connect(a[0] == 'town')
        if a[0] == 'towns':
            M, rows = towns(c, a[1]); print(f'{M.name}: towns within 70 tiles without a station of ours nearby')
            for p, name, d in rows[:15]: print(f'{p:>7} people  {name:<28} {d:>3} tiles from the track')
            return
        if a[0] == 'town': return show(town(c, *a[1:4], trains))
        world = World(c); _, _, L, _ = merge.world(c); M = merge.pick(L, a[1] if a[0] == 'options' else a[2]); side = lambda i: {'tile': next(s['tile'] for s in world.stations if s['id'] == i)}
        mainline = {'built': ['out', 'back'], 'railtype': merge.same_rail(c, M), 'stations': [side(M.a), side(M.b)]}
        src = [i for i in world.industries if a[1].lower() in i['name'].lower()] if a[0] == 'plan' else None; rows = hook_options(c, world, mainline, src, print)
        if a[0] == 'plan':
            if not rows: sys.exit('Nothing to plan.')
            return show(order(rows[0].plan, rows[0].offer).save())
        print(f"\n{'source':<28} {'to':<28} {'track':>9} {'trains':>6} {'profit/year':>11}")
        for o in rows: print(f"{o.src['name']:<28} {o.dst['name']:<28} {o.price:>9,} {o.trains:>6} {o.profit:>11,.0f}")
        print(f"{'together':<57} {sum(o.price for o in rows):>9,} {sum(o.trains for o in rows):>6} {sum(o.profit for o in rows):>11,.0f}\nESTIMATES, each for itself: together they may be more than the track carries.")


def show(S):
    r = S['summary']
    print(f"planned as {S['id']}: {S['names'][0]}  on  {S['names'][1]}\n branch {' + '.join(map(str, r['links']))} tiles, round trip {r['round_trip']} tiles, {S['want']} trains (at most {S['room']}), track about {S['cost']:,}\n"
          f" next: merge.py reserve {S['id']}")


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    try: main(sys.argv[1:])
    except link.Busy: sys.exit('Another bot command is using the link. Try again when it is finished.')
    except Halt as h: sys.exit(f'{h.status}: {h.reason}' + (f' at {tuple(h.tile)}' if h.tile else ''))
    except BridgeError as e: sys.exit(f'Link to the bot failed: {e}')
