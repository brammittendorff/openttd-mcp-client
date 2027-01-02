"""Found industries where that pays: what the window "Fund new industry" does, weighed like every other investment.

Two cases, both with the price of the industry and of the track to it against what the trains would earn:
  a source  a mine, farm or forest beside one of our main lines, when the server lets companies place those ("raw")
  a goal    a plant or works for cargo that nobody collects because every place that takes it lies too near or too far
An industry only makes money with a line to it. That line is planned by the bot as for any other industry, so this module places the industry and nothing else.
A client or a server that does not offer this gives an empty list, and then nothing happens.

  options(c, state, years)  for options.py: the best place for an industry, when it pays
  do(c, option, state)      looks for free land there with dry runs, and founds it
"""
import math

import lines_base as w
import strategy
from bridge_client import BridgeError
from builder import Halt
from world import GONE, World, is_town, stranded

LOOPS = 8.7        # times a month that an industry makes cargo
AGAIN = 360        # days between two of them: first the line to the last one must run
REFUSED = 720      # days before a place without free land is tried again
NEAR, FAR = 12, 60 # tiles: a new source lies so close to the main line, and so far from its destination at least
LEAST = 60         # units a month, from here on a source counts
RING = 14          # tiles around the wanted place that are tried


def types(c, world):
    """[{type, name, cost, raw, accepts, produces: [[cargo, rate]]}] that a company can place itself. Prices change, so they are read each time."""
    try: return c.call('industry_types')['types']
    except BridgeError: return []  # an older client


def track(state, far, price): return price * (far * 2.6 + 90)


def sources(c, world, state, kinds, price):
    """(gain, price, type, tile, text) of a new source beside each main line, as far from its destination as the line goes."""
    import config, json
    for q in state['lines']:
        f = config.DATA / f"mainline_{q['id']}.json"
        if q['state'] != 'running' or not q['double'] or q.get('trouble') or not f.exists() or q['id'] not in {state.get('main'), *state.get('mains', [])}: continue
        goal = world.places().get(q['dst'])
        if not goal: continue
        lane = json.loads(f.read_text(encoding='utf-8'))['lanes']['out']; at = lane[len(lane) // 8][:2]; far = strategy.apart({'tile': at}, goal)
        if far < FAR or not strategy.sensible(world, far): continue
        for t in kinds:
            if not t['raw']: continue
            gain = sum(strategy.quick(world, g, rate * LOOPS, far) for g, rate in t['produces'] if g in goal['accepts'] and g == q['cargo'] and rate * LOOPS >= LEAST)
            if gain > 0: yield gain, t['cost'] + track(state, NEAR * 2, price), t, at, f"{t['name']} beside the main line to {goal['name']}"


def goals(c, world, state, kinds, price):
    """The same of a new destination for sources that have none at a sensible distance."""
    taken = {(q['src'], q['cargo']) for q in state['lines'] if q['state'] not in GONE} - stranded(state['lines']); places = world.places()
    size = world.status['map']; waiting = {}
    for i in world.industries:
        for g, made, carried in i['produces']:
            if i['platform'] or made - carried < LEAST or (i['id'], g) in taken or world.cargos[g]['town'] or i['other_stations']: continue
            if any(g in p['accepts'] and p is not i and strategy.sensible(world, strategy.apart(i, p)) for p in places.values()): continue
            waiting.setdefault(g, []).append((i, made - carried))
    for t in kinds:
        if t['raw']: continue
        for g in t['accepts']:
            best = None
            for i, _ in waiting.get(g, ()):
                for dx, dy in ((100, 0), (-100, 0), (0, 100), (0, -100)):
                    at = [i['tile'][0] + dx, i['tile'][1] + dy]
                    if not all(RING < v < s - RING for v, s in zip(at, size)): continue
                    near = [(far, k, a) for k, a in waiting[g] if strategy.sensible(world, far := strategy.apart(k, {'tile': at}))]
                    gain = sum(strategy.quick(world, g, a, far) for far, _, a in near); pays = t['cost'] + sum(track(state, far, price) for far, _, _ in near)
                    if gain > 0 and (not best or gain / pays > best[0] / best[1]): best = gain, pays, t, at, f"{t['name']} for {len(near)} source{'s' * (len(near) > 1)} of {world.cargos[g]['name']} without a destination"
            if best: yield best


def options(c, state, years=4):
    from options import Option
    world = World(c); today = strategy.day_of(world.status); known = state.get('funded', {})
    if not any(q['state'] == 'running' for q in state['lines']) or today - known.get('day', -math.inf) < AGAIN: return []
    kinds = [t for t in types(c, world) if t['cost'] * 1.03 <= world.spendable]
    if not kinds: return []
    price, shut = state.get('track_price', 300), {tuple(k): day for k, day in known.get('refused', [])}
    found = [r for r in (*sources(c, world, state, kinds, price), *goals(c, world, state, kinds, price)) if today - shut.get((r[2]['type'], *r[3]), -math.inf) >= REFUSED]
    found = [r for r in found if r[1] / r[0] + .5 <= years]
    if not found: return []
    gain, cost, t, at, text = max(found, key=lambda r: r[0] / r[1])
    return [Option('fund', f"found a {text}, for {t['cost']:,}", cost, gain, 180, 'fund', {'type': t['type'], 'name': t['name'], 'cost': t['cost'], 'at': list(at)})]


def do(c, o, state):
    """Found it on the free land nearest to the wanted place."""
    d, world = o.data, World(c); x, y = d['at']; today = strategy.day_of(world.status); book = state.setdefault('funded', {})
    size = world.status['map']; spots = [(x + a, y + b) for a in range(-RING, RING + 1, 2) for b in range(-RING, RING + 1, 2)]
    spots = sorted((s for s in spots if all(1 < v < e - 6 for v, e in zip(s, size))), key=lambda s: abs(s[0] - x) + abs(s[1] - y))
    asked = [{'name': 'fund_industry', 'args': {'type': d['type'], 'tile': list(s)}} for s in spots]
    spot = next(((s, r) for s, r in zip(spots, c.test_many(asked)) if r.get('ok')), None)
    if not spot:
        book['refused'] = [r for r in book.get('refused', []) if today - r[1] < REFUSED] + [[[d['type'], x, y], today]]; strategy.save(state)
        raise Halt('failed', f"no free land for a {d['name']} near {(x, y)}")
    tile, test = spot; price = test.get('cost', d['cost'])
    if price > world.spendable: raise Halt('failed', f"a {d['name']} costs {price:,} and that is too much now")
    had = {i['id'] for i in world.industries}; new = lambda: [i for i in c.call('industries')['industries'] if i['id'] not in had and i['type'] == d['type'] and max(abs(i['tile'][0] - tile[0]), abs(i['tile'][1] - tile[1])) < 6]
    book['day'] = today; strategy.save(state)  # before paying: a lost connection must not lead to a second one
    strategy.crew(c, price * 1.1, world.reserve)._buy({'name': 'fund_industry', 'args': {'type': d['type'], 'tile': list(tile)}}, lambda: bool(new()))
    made = new()[0]; book.setdefault('done', []).append({'id': made['id'], 'name': made['name'], 'type': d['type'], 'price': price, 'day': today}); strategy.save(state)
    w.log(f"{made['name']} is founded at {tile} for {price:,}: {o.text}")
