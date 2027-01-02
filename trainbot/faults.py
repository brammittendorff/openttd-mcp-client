"""What is still wrong in our company, looked up by the bot itself once a game month, so that nobody has to point at it.

step(c, state)  makes the list (data/faults.json, also shown on the live map), and repairs what nothing else does:
  - a line that cannot get the best rails because there is no depot near its destination gets one. Single-track lines never had it;
  - a single track on which trains wait for each other gets its second track, one line a month;
  - a line that earned nothing for two whole years, or whose source has closed, is ended: its trains are sold and its source is free for a new line;
  - where a product gets no line because no land is flat, land beside the industry is levelled, one place a month;
  - the most trains a branch may have was worked out when it was built, with the trains of that time: it grows while nobody waits;
  - when a main line is full and a heap stays, the old line that moved to it runs again beside it, to its own destination;
  - bends that slow trains down and mines where no train waits to load are listed; ratings.py buys the trains;
  - stations where trains wait because they leave the way they came in are listed; stations.py gives them a separate way in and out;
  - trains that lost the depot visit in their orders get it back, because new rails need it.
Every new fault and every one that is over is logged once.
"""
import json
import re
import time

import numpy as np

import accept
import config
import gather
import lines_base as w
import planner
import renewal
import routes
import stations
import strategy
from builder import Halt
from planner import DX, DY, TRACK
from world import World, is_town, runs, stranded

STATE = config.DATA / 'faults.json'
NEAR = 12        # tiles from the destination, as renewal.turns() asks
AGAIN = 720      # days before something that failed is tried again
LOW = 70         # per cent: a station below it is a fault
QUEUE = 5        # days a train waits on average before the entry of a station: from there on it is a fault
SLOW = 10        # seconds the server gets to carry out one command


def load(): return {'looked': None, 'list': {}, 'tried': {}, 'ending': {}} | (json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {})
def save(m): tmp = STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(m, default=w.plain), encoding='utf-8'); tmp.replace(STATE)


def spots(grid, net, station, shut=()):
    """Places for a depot beside plain straight track near a station: (depot tile, its direction, track tile, the two curves), the nearest first."""
    kind, m5, out = grid['type'] >> 4, grid['m5'], []; (x0, y0), h, width = station['tile'], *kind.shape
    straight = lambda t, axis: net.tiles.get(t, ('',))[0] == 'track' and int(m5[t[1], t[0]]) == 1 << axis  # one piece, no signal
    for (x, y), (what, _) in net.tiles.items():
        far = max(x0 - x, 0, x - x0 - station['w'] + 1) + max(y0 - y, 0, y - y0 - station['h'] + 1)
        if what != 'track' or not 3 <= far <= NEAR - 1: continue
        axis = next((a for a in (0, 1) if straight((x, y), a)), None)
        if axis is None: continue
        d = 2 if axis == 0 else 1  # along x or along y
        if not all(straight((x + s * int(DX[d]), y + s * int(DY[d])), axis) for s in (-1, 1)): continue
        for side in ((d + 1) % 4, (d + 3) % 4):
            t = x + int(DX[side]), y + int(DY[side]); back = (side + 2) % 4
            if not (1 < t[0] < width - 3 and 1 < t[1] < h - 3) or t in shut or t in net.tiles or kind[t[1], t[0]] not in (planner.CLEAR, planner.TREES): continue
            out.append((far, t, back, (x, y), [int(TRACK[back, d]), int(TRACK[back, (d + 2) % 4])]))
    return [q[1:] for q in sorted(out)]


def _lay(c, b, name, args):
    """Build one thing and wait until the game would not build it again."""
    r = b._post({'name': name, 'args': args})
    if not r.get('ok'): return str(r.get('error'))
    end = time.monotonic() + SLOW
    while (q := c.cmd(name, args, test=True)).get('ok') and q.get('cost', 0) > 0:  # the same depot once more is allowed, and free
        if time.monotonic() > end: raise Halt('slow', f'the server is slow to build a {name}')
        b._sleep(.05)


def depot(c, world, grid, net, a, shut):
    """A depot near the destination of this line, joined to its track both ways. Its tile, or why not."""
    at = next((s for s in world.stations if s['id'] == a.q['stations'][1]), None)
    if not at: return 'its station is gone'
    why, b = 'no free land beside straight track there', renewal._crew(c, max(0, world.spendable), world.reserve); busy = {tuple(v['tile']) for v in world.trains}
    for t, back, rail, curves in spots(grid, net, at, shut):
        if rail in busy: why = 'a train is in the way'; continue
        todo = [('depot', {'tile': list(t), 'railtype': a.railtype, 'dir': back})] + [('track', {'tile': list(rail), 'railtype': a.railtype, 'track': k}) for k in curves]
        if bad := next((r for r in c.test_many([{'name': n, 'args': g} for n, g in todo]) if not r.get('ok')), None): why = str(bad.get('error')); continue
        for name, args in todo:  # the curves first would leave loose track when the depot fails; a depot without them does no harm
            if bad := _lay(c, b, name, args): return f'{name}: {bad}'
        return t
    return why


def visit(c, a):
    """Give the trains of a line the depot visit back: every list of orders once."""
    b, at, n = renewal._crew(c, 0, 0), renewal.park(a.plan['stations'][0]), 0
    for i in [v['id'] for v in a.trains]:
        v = b._vehicle(i)
        if not v or v.get('orders') != 2: continue
        if not b._post({'name': 'order_service', 'args': {'vehicle': i, 'position': renewal.DEPOT_ORDER, 'tile': list(at)}}).get('ok'): break
        if not b._wait(lambda: b._vehicle(i).get('orders') == 3): break
        n += 1
    return n


def old_rails(c, world, state, memory, grid):
    """{line: why it is not on the best rails yet}, and the repairs that take the reason away."""
    types = [t for t in range(64) if world.status['railtypes'] >> t & 1]; best = renewal.best_rail(world, types); out, seen, today = {}, set(), strategy.day_of(world.status)
    if best in (renewal.RAIL, renewal.ELECTRIC): return out
    lines, busy = renewal.look(c, world, state), {i for j in renewal.load()['jobs'] if j['kind'] == 'rail' for i in j['lines']}; shut = strategy.reserved(world)
    def rested(key):
        if today - memory['tried'].get(key, -10 ** 9) < AGAIN: return False
        memory['tried'][key] = today; return True
    for a in lines:
        i = a.q['id']
        if a.railtype == best or i in seen: continue
        if i in busy: out[i] = 'its rails are being replaced now'; continue
        net = renewal.network(c, grid, tuple(a.plan['stations'][0]['tile'])); mine = [b for b in lines if set(b.q['stations']) & set(net.stations)]; seen |= {b.q['id'] for b in mine}
        why = renewal.hindrance(world, net, mine, best, state) or 'nothing in the way, it waits for its turn'
        if why.startswith('not every train passes a depot'):
            for b in mine:
                if any(v.get('orders') == 2 for v in b.trains) and not strategy.cut_off(b.plan) and rested(f"visit {b.q['id']}") and (n := visit(c, b)): w.log(f"fault: {b.q['a']} - {b.q['b']}: {n} lists of orders have their depot visit back"); why = 'its trains visit their depot again, so that new rails can follow'
        elif why.startswith('not every line has a depot'):
            for b in mine:
                if renewal.turns([b.q], {b.q['id']: tuple(renewal.park(b.plan['stations'][0]))}, net.depots, world.stations) or not rested(f"depot {b.q['id']}"): continue
                t = depot(c, world, grid, net, b, shut); good = not isinstance(t, str)
                if t == 'a train is in the way': memory['tried'].pop(f"depot {b.q['id']}")
                w.log(f"fault: {b.q['a']} - {b.q['b']}: " + (f'a depot near its destination at {t}, so that new rails can follow' if good else f'no depot near its destination: {t}'))
                why = 'it has a new depot, so that new rails can follow' if good else f'there is no depot near its destination: {t}'
        for b in mine: out[b.q['id']] = why
    return out


def lane(c, world, state, memory):
    """A second track for one line whose trains wait for each other on a single one. What it costs does not matter here: the money lies idle."""
    busy, today = {i for j in renewal.load()['jobs'] for i in j['lines']}, strategy.day_of(world.status)
    for q in state['lines']:
        key = f"lane {q['id']}"
        if q['state'] != 'running' or q['double'] or q.get('loops') or q.get('trouble') or q.get('settle') or q['id'] in busy or not q.get('stations') or len(strategy.trains_of(world, q)) < 2: continue
        if today - memory['tried'].get(key, -10 ** 9) < AGAIN: continue
        memory['tried'][key] = today; save(memory); w.log(f"fault: {q['a']} - {q['b']}: its trains share a single track, so it gets a second one")
        q.pop('no_double', None); q.update(state='building', doubling=True, lane_worth=0, double=True, trains=len(strategy.trains_of(world, q)), added=today); strategy.save(state); strategy.build(c, q, state); return


RELIEF = 2       # steps between the lowest and the highest corner of land that is levelled
NO_LAND = re.compile(r'no flat free land for a \d+-tile station at (.+)')


def uneven(grid, place, toward, length, at=(), wide=0):
    """Sites for a station beside an industry that are free and would be flat enough after some levelling: the least work first.
    at, wide: for a town, the tiles for a stop in it, and how far from there the platforms may be."""
    kind, m2, h = grid['type'].astype(np.int64) >> 4, grid['m2'], grid['height'].astype(np.int64)
    free = ((kind == planner.CLEAR) | (kind == planner.TREES)) & ~((kind == planner.TREES) & (m2 >> 6 & 7 == 3)) & (grid['type'] & 0x0C == 0); free[:2], free[-3:], free[:, :2], free[:, -3:] = False, False, False, False
    (x, y), w_, h_ = place['tile'], place['w'], place['h']; W = np.zeros(kind.shape, np.int64); W[y:y + h_, x:x + w_] = kind[y:y + h_, x:x + w_] == 8
    for a, b in at: W[b, a] = 1
    beside = set(map(tuple, strategy.stations_ring(kind).tolist())); flat = {**grid, 'slope': np.zeros_like(grid['slope']), 'z': np.zeros_like(grid['z'])}; old = planner.WEIGHT, planner.CATCHMENT
    planner.WEIGHT, planner.CATCHMENT = W, wide - 2 if at else 4
    rect = lambda s: [*np.min([s.at(u, v) for u in range(length) for v in (0, 1)], axis=0).tolist(), *((length, 2) if s.d % 2 == 0 else (2, length))]
    fits = lambda s: not any(s.at(u, v)[::-1] in beside for u in range(length) for v in (0, 1)) and (not at or any(strategy.within(rect(s), t, wide) for t in at))
    try: found = planner.find_sites(flat, free, kind, (x + w_ // 2, y + h_ // 2), length, toward, max(w_, h_) + length + 10 + wide, 40, slopes=True, fit=fits)
    finally: planner.WEIGHT, planner.CATCHMENT = old
    out = []
    for s in found:
        high = [int(h[b + j, a + i]) for a, b in s.footprint() for i in (0, 1) for j in (0, 1)]
        if 0 < max(high) - min(high) <= RELIEF: mid = sorted(high)[len(high) // 2]; out.append((sum(abs(q - mid) for q in high), s.x, s.y, s))
    return [q[-1] for q in sorted(out, key=lambda q: q[:3])]


def _flat(c, tiles):
    xs, ys = zip(*tiles); x0, y0 = min(xs), min(ys); w_ = max(xs) - x0 + 1; rows = c.tiles(x0, y0, w_, max(ys) - y0 + 1)
    at = [rows[(y - y0) * w_ + x - x0] for x, y in tiles]; return all(r[7] == 0 for r in at) and len({r[8] for r in at}) == 1


def level(c, b, site):
    """Make the ground of this site flat. True when it is."""
    tiles = site.footprint(); main, depot = tiles[:-1], tiles[-1]; xs, ys = zip(*main); x0, x1, y0, y1 = min(xs), max(xs) + 1, min(ys), max(ys) + 1
    ends = [((x, y), (x0 + x1 - x, y0 + y1 - y)) for x in (x0, x1) for y in (y0, y1)]  # the height of the first corner is the height of all
    tests = c.test_many([{'name': 'level', 'args': {'tile': list(a), 'end': list(z)}} for a, z in ends])
    for cost, a, z in sorted((r['cost'], a, z) for r, (a, z) in zip(tests, ends) if r.get('ok')):
        if not b._post({'name': 'level', 'args': {'tile': list(a), 'end': list(z)}}).get('ok'): continue
        if not b._wait(lambda: _flat(c, main)): continue
        if not _flat(c, tiles):
            x, y = depot; corners = [(x + i, y + j) for i in (0, 1) for j in (0, 1)]; near = next(((p, (2 * x + 1 - p[0], 2 * y + 1 - p[1])) for p in corners if x0 <= p[0] <= x1 and y0 <= p[1] <= y1), None)
            if near: b._post({'name': 'level', 'args': {'tile': list(near[0]), 'end': list(near[1])}}); b._wait(lambda: _flat(c, tiles))
        return _flat(c, tiles)
    return False


NO_SPOT = 'no free flat land for a station at the source'


def branches(state, here):
    """(source, cargo, destination) of every source that could not join a main line for want of flat land, see gather.join."""
    lines = {str(q['id']): q for q in state['lines']}
    for key, r in gather.load().get('refused', {}).items():
        src, cargo, main = key.split(','); q = lines.get(main); i = next((i for i in here.values() if str(i['id']) == src), None)
        if NO_SPOT in r.get('why', '') and q and i and not is_town(i) and q['dst'] in here: yield i, int(cargo), here[q['dst']]


def flatten(c, world, memory, grid, state=None):
    """Level land for one station whose industry or town got no line for want of flat land: the largest production first."""
    today, here, wish = strategy.day_of(world.status), world.places(), {}; made = {(i['id'], g): n for g, i, _, n in world.routes()}
    for (rail, cargo, src, dst, *_), (_, row) in list(strategy.PLANS.items()):
        m = NO_LAND.match(row) if isinstance(row, str) else None; i, j = here.get(src), here.get(dst)
        if not m or not i or not j: continue
        at, other = (i, j) if i['name'] == m[1] else (j, i)
        if at['name'] != m[1] or is_town(at) and is_town(other): continue
        key = f"land {at['id']}"; worth = made.get((src, cargo), 0), sum(abs(i['tile'][k] - j['tile'][k]) for k in (0, 1))  # much cargo, then a long way: that pays most
        if worth[0] >= strategy.LEFT and today - memory['tried'].get(key, -10 ** 9) >= 5 * AGAIN and worth > wish.get(key, ((0, 0),))[0]: wish[key] = worth, at, other, cargo
    for src, cargo, dst in branches(state, here) if state else ():  # the same for a branch of a main line, however little the source makes: the rest of its way is there already
        key = f"land {src['id']}"; worth = made.get((src['id'], cargo), 0), 0
        if worth[0] and today - memory['tried'].get(key, -10 ** 9) >= 5 * AGAIN and worth > wish.get(key, ((0, 0),))[0]: wish[key] = worth, src, dst, cargo
    kind, free, _ = planner.masks(grid)
    for key, (_, at, other, cargo) in sorted(wish.items(), key=lambda q: q[1][0], reverse=True):
        memory['tried'][key] = today; save(memory); toward = tuple(other['tile'][k] + other[s] // 2 for k, s in enumerate('wh')); b = renewal._crew(c, max(0, world.spendable), world.reserve)
        full, stops, wide = strategy.full_length(world), (), 0
        if is_town(at):
            stops, wide = strategy.feet(c, kind, free, at, cargo, False, 13), strategy.spread(c)
            if not stops: w.log(f"fault: no free tile for a stop in {at['name']}"); continue
        for n in [k for k in dict.fromkeys((full, 5)) if k <= full]:
            for s in uneven(grid, at, toward, n, stops, wide)[:4]:
                if not level(c, b, s): continue
                for k in [k for k in strategy.PLANS if at['id'] in k[2:4]]: strategy.PLANS.pop(k, None)
                g = gather.load(); old = g.get('refused', {}); g['refused'] = {k: r for k, r in old.items() if not (k.split(',')[0] == str(at['id']) and NO_SPOT in r.get('why', ''))}
                if len(g['refused']) < len(old): gather.save(g)
                w.log(f"fault: no flat land at {at['name']}, so {n + 7} x 2 tiles at {s.at(0, 0)} are levelled for {b.spent:,}. Its lines are planned again"); return True
        w.log(f"fault: no land near {at['name']} can be levelled for a station: it is taken or too steep")
    return False


HEAP = 1500      # cargo waiting from which the rating can hardly rise: only more trains take it away
ROOM = 180       # days before the most trains of a line may grow again: the last ones must show first what they do


def room(state, world, memory):
    """More trains for branches that have all they may ever have, but where trains hardly wait at either end and nothing jams.

    With a heap at a source that is rated low they may wait longer: measured, most of that waiting is on the line, and the platforms are half empty.
    A source where mostly no train stands is no queue, so only the other end counts. And what was calculated for a small station says nothing once it has
    more platforms: then there is room at once. Returns the lines."""
    import jams, ratings
    seen, wide, ends = ratings.notes().get('seen', {}), memory.setdefault('wide', {}), stations.places(state); known = len(wide)
    today, notes, jammed, out = strategy.day_of(world.status), stations.notes(), jams.load(), []
    at = {s['id']: s for s in world.stations}
    def heaped(q): return any(g[0] == q['cargo'] and g[1] > HEAP and g[2] is not None and g[2] < LOW for g in at.get(q['stations'][0], {}).get('cargo', ()))
    def flows(sid, most):
        m = notes.get(str(sid), {}).get('meter'); return m and m['seen'] - m['since'] >= 120 * stations.DAY and m['arrived'] >= 3 and m['waited'] / stations.DAY / m['arrived'] < most
    for q in state['lines']:
        n = len(strategy.trains_of(world, q)); key = f"room {q['id']}"; grew = False
        if q['state'] == 'running' and q.get('stations') and (end := ends.get(q['stations'][1])):
            have = end[2]['stations'][end[1]].get('platforms', 2); grew = have > wide.setdefault(str(q['id']), have)
        if q['state'] != 'running' or not q.get('room') or n < q['room'] or q.get('adding') or q.get('settle') or q.get('trouble') or not grew and today - memory['tried'].get(key, -10 ** 9) < ROOM: continue
        s = seen.get(ratings.spot(q, q['stations'][0])); empty = bool(s) and s['days'] >= ratings.KNOWN and s['loading'] < .5 and s['rating'] < ratings.AIM
        most = QUEUE if heaped(q) or empty else stations.PATIENT / 2
        if not (grew or all(flows(sid, most) for sid in q['stations'][empty:])) or not jams.advice(q['id'], jammed, q)['add_trains']: continue
        memory['tried'][key] = today; q['room'] = q['grown'] = n + (max(2, n // 3) if heaped(q) or empty or grew else max(1, n // 4)); out.append(q)
        w.log(f"fault: {q['a']} - {q['b']} had room for {n} trains only, but {f'the station has {have} platforms now' if grew else f'they wait less than {most:g} days there'}: now {q['room']}")
        if grew: wide[str(q['id'])] = have
    if out: strategy.save(state)
    if out or len(wide) > known: save(memory)  # the next look reads it from the file, and must know how large the stations were
    return out


def hopeless(q, world):
    """Why a line with trains has to end, or None. A branch of a main line is ended by gather.py."""
    if q['state'] != 'running' or q.get('hook') or not q.get('stations') or q.get('settle') or q.get('adding'): return None
    if 'has closed' in q.get('trouble', ''): return q['trouble']
    years = [r for r in q.get('per_train', []) if r[0] > world.status['year'] - 4][-2:]
    if len(years) == 2 and all(r[1] and r[2] <= 0 for r in years): return 'its trains earned nothing for two years'


def end(c, state, memory, world=None):
    """Lines that have to end: call their trains in and sell each one that stands in a depot. world: also look for new ones. True when something was done."""
    did, sharing = False, lambda q: any(o is not q and o['state'] == 'running' and o.get('stations') == q['stations'] for o in state['lines'])
    if world:
        busy = {i for j in renewal.load()['jobs'] for i in j['lines']}
        for q in state['lines']:
            if q['id'] in busy or not (why := hopeless(q, world)) or sharing(q) or not strategy.trains_of(world, q): continue
            memory['ending'][str(q['id'])] = why; q['state'] = 'ending'; strategy.save(state); save(memory); did = True; w.log(f"fault: {q['a']} - {q['b']} ends: {why}. Its trains are sold, and {q['a']} is free for a new line")
    for i, why in list(memory['ending'].items()):
        q = next((q for q in state['lines'] if str(q['id']) == i), None); mine = [v for v in c.vehicles() if q and v['primary'] and runs(v, q) and not v['crashed']]; b = renewal._crew(c, 0, 0)
        for v in mine:
            if v['stopped'] and v['in_depot']: did |= bool(b._post({'name': 'sell', 'args': {'vehicle': v['id']}}).get('ok'))
            elif not v['to_depot'] and not v['stopped']: b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}})
        if mine: continue
        if q: q.update(state='given up', reason=why); strategy.save(state); w.log(f"fault: {q['a']} - {q['b']} has ended, all its trains are sold")
        del memory['ending'][i]; save(memory); did = True
    return did


def queues(c, state, world):
    """{key: text} of the stations where trains queue for long, with the reason why no more platforms follow."""
    out, notes = {}, stations.notes(); long = {}
    for sid, (_, which, _) in stations.places(state).items():
        if which == 0: continue  # at a source trains wait for a load
        m = notes.get(str(sid), {}).get('meter')
        if m and m['seen'] - m['since'] >= 60 * stations.DAY and m['arrived'] >= 3 and (days := m['waited'] / stations.DAY / m['arrived']) >= QUEUE: long[sid] = days
    if not long: return out
    import options
    rows = {r['station']: r for r in options.ask('stations', 'status', c, state, 0, world, default=())}
    for sid, days in long.items():
        if r := rows.get(sid): out[f'queue {sid}'] = f"{r['name']}: trains wait {days:.0f} days before the entry of station {sid}. Advice: {r['advice']}. {r['reason']}"
    return out


def exits(state):
    """{key: text} of the stations where trains that are done cannot leave, because the track away from it is full."""
    out = {}
    for sid, (_, which, plan) in stations.places(state).items():
        if (days := stations.held_up(sid)) >= QUEUE: out[f'way out {sid}'] = f"{plan['stations'][which]['town']}: trains that are done wait {days:.0f} days before they can leave station {sid}, because the track away from it is full. It gets no more trains, and new sources go over other tracks"
    return out


def reopen(c, state, world, memory):
    """A line that moved to a main line left its own track and end station behind. When the main line is full and a heap stays, the old line runs again
    beside it: the cargo of one source then goes to two destinations. strategy.train_options buys its trains, as for any line that has none. One a month."""
    day = strategy.day_of(world.status); more = strategy.crowded(world, state['lines']); here = {s['id']: s for s in world.stations}; land = None
    for q in state['lines']:
        if q['state'] != 'moved' or not q['double'] or (q['src'], q['cargo']) not in more or strategy.trains_of(world, q): continue
        now = next((o for o in state['lines'] if o['state'] == 'running' and o['src'] == q['src'] and o['cargo'] == q['cargo'] and o.get('stations')), None); ids = q.get('stations') or []
        if now is None or len(ids) != 2 or ids[0] != now['stations'][0] or ids[1] == now['stations'][1] or not all(i in here for i in ids): continue
        if day - memory['tried'].get(f"reopen {q['id']}", -5 * AGAIN) < AGAIN: continue
        memory['tried'][f"reopen {q['id']}"] = day; save(memory)
        files = [config.DATA / f"line_{o['id']}.json" for o in (q, now)]
        if not all(f.exists() for f in files) or len({json.loads(f.read_text(encoding='utf-8')).get('railtype') for f in files}) > 1: w.log(f"fault: {q['a']} - {q['b']} cannot run again: it has other rails than the main line"); continue
        if accept.missing(world, q): w.log(f"fault: {q['a']} - {q['b']} cannot run again: {q['b']} does not take its cargo any more"); continue
        land = land or routes.look(c)
        if not all(b in land.reach(land.heads([tuple(here[a]['tile'])]))[0] for a, b in (ids, ids[::-1])): w.log(f"fault: {q['a']} - {q['b']} cannot run again: its old track is broken"); continue
        for k in ('retired', 'trouble', 'stuck', 'adds', 'room'): q.pop(k, None)
        q.update(state='running', again=day, train=dict(now['train']), train_cost=now['train_cost'], adding=False); strategy.save(state)
        w.log(f"fault: the line {now['a']} - {now['b']} is full and a heap stays, so the old line to {q['b']} runs again beside it"); return q


def dead_ends(c, state, world):
    """{key: text} of the stations where trains leave the way they came and wait for it. stations.py gives them a separate way in and out as soon as there is room."""
    out, notes = {}, stations.notes()
    for sid, (q, which, plan) in stations.places(state).items():
        i = plan['stations'][which]; m = notes.get(str(sid), {}).get('meter') or {}
        if i.get('kind') == 'through' or m.get('arrived', 0) < 5 or (wait := m['waited'] / stations.DAY / m['arrived']) < QUEUE: continue
        try: shape = stations.design(c, plan, which); why = 'it gets a separate way in and out' if shape['kind'] == 'through' else 'there is no room yet for a separate way in and out'
        except stations.NoRoom as e: why = f'there is no room for a separate way in and out: {e}'
        out[f'dead end {sid}'] = f"{i['town']}: trains wait {wait:.0f} days, because they leave the way they came in; {why}"
    return out


def idle_mines(world, state):
    """{key: text} of the mines, farms and forests where too often no train stands and loads: a waiting train keeps the rating up, and then the production grows."""
    import ratings
    out, seen, real = {}, ratings.notes().get('seen', {}), {i['id'] for i in world.industries if not i.get('turns') and not i.get('processing')}
    for q in state['lines']:
        if q['state'] != 'running' or q['src'] not in real or not q.get('stations') or not strategy.trains_of(world, q): continue
        m = seen.get(ratings.spot(q, q['stations'][0]))
        if m and m['days'] >= ratings.KNOWN and m['loading'] < .5 and m['rating'] < ratings.AIM: out[f"no train waits {q['id']}"] = f"{q['a']}: a train stands there only {m['loading']:.0%} of the time, so the rating is {m['rating']:.0f}% and the production hardly grows"
    return out


def corners(c, world, state, grid):
    """{key: text} of the bends outside the stations that slow down the trains that drive there."""
    import bends, tracks
    out, R, fast = {}, tracks.Railway(grid, world.status['company'], world.stations), {e['id']: e['speed'] for e in world.engines if e.get('speed')}; ways = {}
    for q in state['lines']:
        mine = strategy.trains_of(world, q)
        if q['state'] != 'running' or not mine or len(q.get('stations') or []) != 2 or not (speed := fast.get(q['train']['engine'])): continue
        spots, n = {}, q['train']['wagons'] + 1
        for a, b in (q['stations'], q['stations'][::-1]):
            if a not in ways: ways[a] = R.routes(a)
            P = ways[a].get(b) or []; short = [(f, l) for f, l in bends.spots(P, n, speed) if f > bends.CLEAR and l < len(P) - bends.CLEAR]
            for f, l in short: spots[tuple(map(int, P[f]['tile']))] = min((v for _, v in tracks.tight(P[max(0, f - 1):l + 2], n, speed)), default=speed)
        if spots: t, v = min(spots.items(), key=lambda r: r[1]); out[f"bends {q['id']}"] = f"{q['a']} - {q['b']}: {len(spots)} tight bend{'s' * (len(spots) > 1)}, the worst at {t}: {v} km/h for trains of {speed} km/h"
    for sid, (q, which, plan) in stations.places(state).items():
        i = plan['stations'][which]
        if i.get('kind') == 'through' and not i.get('wide') and not i.get('loop'): out[f'bends station {sid}'] = f"{i['town']}: the corners around the station are one tile, so trains leave it at 88 km/h at most"
    return out


def behind(c, world, state):
    """{line: why it keeps its old rails}, while there are faster ones and nothing can be done about it yet."""
    best = renewal.best_rail(world, [t for t in range(64) if world.status['railtypes'] >> t & 1])
    if best in (renewal.RAIL, renewal.ELECTRIC): return {}
    why = 'the money is not there yet' if strategy.renews(state) else 'replacing trains is switched off (OTTD_RENEW=0)'
    return {a.q['id']: why for a in renewal.look(c, world, state) if a.railtype != best}


def find(world, state, rails):
    """{key: text} of everything that is wrong now."""
    out, lines = {}, {q['id']: q for q in state['lines']}; real = {i: len(strategy.trains_of(world, q)) for i, q in lines.items() if q['state'] == 'running' and q.get('stations')}
    for i, why in rails.items(): q = lines[i]; out[f'rails {i}'] = f"{q['a']} - {q['b']} still has old rails: {why}"
    for i, n in real.items():
        q = lines[i]
        if q.get('trouble') and n: out[f'trouble {i}'] = f"{q['a']} - {q['b']}: {q['trouble']}, but {n} trains still belong to it"
    carried = {(lines[i]['src'], lines[i]['cargo']) for i, n in real.items() if n} | {(q['src'], q['cargo']) for q in state['lines'] if q['state'] == 'building'}
    for i in world.industries:
        if i['platform']: continue
        for cargo, made, _ in i['produces']:
            made = world.usual(i, cargo) if i.get('turns') else made
            if made and (i['id'], cargo) not in carried and cargo in world.cargos and not world.cargos[cargo]['town']: out[f"left {i['id']} {cargo}"] = f"Nobody collects the {world.cargos[cargo]['name']} of {i['name']}, about {made:,.0f} a month"
    at = {s['id']: s for s in world.stations}
    for i, n in real.items():
        q = lines[i]; g = next((g for g in at.get(q['stations'][0], {}).get('cargo', ()) if g[0] == q['cargo']), None)
        if n and g and g[2] is not None and g[2] < LOW: out[f'rating {i}'] = f"{q['a']} - {q['b']}: rating {g[2]}% and {g[1]:,} waiting with {n} trains"
    return out


def step(c, state):
    if config.STOP.exists() or (s := c.status()).get('paused'): return False
    memory = load(); now = [s['year'], s['month']]
    if memory['ending']: end(c, state, memory)
    if memory['looked'] == now: return False
    world = World(c); rails = None
    if strategy.renews(state) and (strategy.swims(world) or strategy.flush(world)): rails = old_rails(c, world, state, memory, planner.grid_from_bridge(c._exchange, tuple(s['map'])))
    found, before = find(world, state, behind(c, world, state) if rails is None else rails) | queues(c, state, world) | exits(state) | dead_ends(c, state, world) | idle_mines(world, state), memory['list']
    if now[1] % 3 == 1: found |= corners(c, world, state, planner.grid_from_bridge(c._exchange, tuple(s['map'])))  # four times a year: it reads the whole map
    else: found |= {k: v['text'] for k, v in before.items() if k.startswith('bends ')}
    for k in found.keys() - before.keys(): w.log('fault:', found[k])
    for k in before.keys() - found.keys(): w.log('fault solved:', before[k]['text'])
    memory.update(looked=now, list={k: {'text': t, 'since': before.get(k, {}).get('since', now)} for k, t in found.items()}); save(memory)
    if strategy.renews(state): end(c, state, memory, world)
    room(state, world, memory); reopen(c, state, world, memory)
    import bends, depots, options, signals
    if (n := options.ask(None, bends.step, c, world, state, default=0)): memory = load(); w.log(f'faults: {n} short corners laid again')
    options.ask(None, depots.step, c, world, state)  # before the signals: a switch needs plain track
    options.ask(None, signals.step, c, world, state)
    if rails is not None: flatten(c, world, memory, planner.grid_from_bridge(c._exchange, tuple(s['map'])), state); lane(c, world, state, memory)
    return True
