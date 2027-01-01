"""What is still wrong in our company, looked up by the bot itself once a game month, so that nobody has to point at it.

step(c, state)  makes the list (data/faults.json, also shown on the live map), and repairs what nothing else does:
  - a line that cannot get the best rails because there is no depot near its destination gets one. Single-track lines never had it;
  - a single track on which trains wait for each other gets its second track, one line a month;
  - a line that earned nothing for two whole years, or whose source has closed, is ended: its trains are sold and its source is free for a new line;
  - trains that lost the depot visit in their orders get it back, because new rails need it.
Every new fault and every one that is over is logged once.
"""
import json
import time

import config
import lines_base as w
import planner
import renewal
import strategy
from builder import Halt
from planner import DX, DY, TRACK
from world import World, is_town, stranded

STATE = config.DATA / 'faults.json'
NEAR = 12        # tiles from the destination, as renewal.turns() asks
AGAIN = 720      # days before something that failed is tried again
LOW = 70         # per cent: a station below it is a fault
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
        q = next((q for q in state['lines'] if str(q['id']) == i), None); mine = [v for v in c.vehicles() if q and v['primary'] and v['stops'] == q['stations'] and not v['crashed']]; b = renewal._crew(c, 0, 0)
        for v in mine:
            if v['stopped'] and v['in_depot']: did |= bool(b._post({'name': 'sell', 'args': {'vehicle': v['id']}}).get('ok'))
            elif not v['to_depot'] and not v['stopped']: b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}})
        if mine: continue
        if q: q.update(state='given up', reason=why); strategy.save(state); w.log(f"fault: {q['a']} - {q['b']} has ended, all its trains are sold")
        del memory['ending'][i]; save(memory); did = True
    return did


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
    found, before = find(world, state, rails or {}), memory['list']
    for k in found.keys() - before.keys(): w.log('fault:', found[k])
    for k in before.keys() - found.keys(): w.log('fault solved:', before[k]['text'])
    memory.update(looked=now, list={k: {'text': t, 'since': before.get(k, {}).get('since', now)} for k, t in found.items()}); save(memory)
    if strategy.renews(state): end(c, state, memory, world)
    if rails is not None: lane(c, world, state, memory)
    return True
