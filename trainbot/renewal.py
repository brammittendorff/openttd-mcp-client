"""Keeps the trains of our lines modern: new for old before they wear out, better engines and wagons, better rails.

A plug-in of the growth loop, see options.py:

  options(c, state, years) better trains and better rails: [Option] with price, extra profit a year and what it is
  do(c, option, state)     start one. Raises Halt when nothing was started; from then on step() goes on with it
  step(c, state)           call it every round: goes on with open work, and once a game month looks for trains near their maximum age and
                           replaces them. True when something changed
  committed()              money that open work still needs: do not spend it on something else

Only trains of the lines in data/play.json are touched. A train is replaced inside a depot by one game command that swaps old for new with its
orders and cargo, so no train is ever sold without its replacement. The bot sends one train at a time (at most a third of a line), at the moment
it passes its depot anyway, pays only from what it checked itself, and starts the train again when something is not possible.

Other rails. Electric rail carries the old trains too: all track first, then the engines one by one. Monorail and maglev do not: every train goes
to the depot of its first station, everything else is converted, each train gets its successor in a free depot with the same orders, the old one
is sold when the new one runs, and the last depot follows. Before the first conversion the whole price must be there, otherwise all trains just
drive on. data/renewal.json remembers the work; what is still to do is read from the game, so it can be interrupted anywhere.

The caller holds data/link.lock, like for every use of the link.
"""
import json, math, time
from dataclasses import dataclass

import builder, config, economy, planner
import lines_base as w
from builder import DIRS, Halt
from options import Option
from world import World

STATE = config.DATA / 'renewal.json'
PAYBACK = 4       # years
DUE = 300         # days before the maximum age: from here on a train is replaced. The game allows it from 12 months before.
DAY = 74          # ticks
DEFAULT_GROUP = 0xFFFE
RAIL, ELECTRIC = 0, 1
EDGES = {0: (0, 2), 1: (1, 3), 2: (0, 3), 3: (1, 2), 4: (2, 3), 5: (0, 1)}


# -- memory -----------------------------------------------------------------
def load(): return {'jobs': [], 'group': None, 'looked': None, 'real': {}} | (json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {})
def save(memory):
    tmp = STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(memory, indent=1, default=w.plain), encoding='utf-8'); tmp.replace(STATE)
def committed(memory=None): return sum(max(0, j['price'] - j['spent']) for j in (memory or load())['jobs'])
def _save_play(state):
    f = config.DATA / 'play.json'; tmp = f.with_suffix('.tmp'); tmp.write_text(json.dumps(state, indent=1, default=w.plain), encoding='utf-8'); tmp.replace(f)
def _plan(line): return json.loads((config.DATA / f"line_{line['id']}.json").read_text(encoding='utf-8'))


# -- what a line earns --------------------------------------------------------
def usable(e, railtype): return bool(e['railtypes'] & (1 << railtype | (1 if railtype == ELECTRIC else 0)))  # the old trains also run under the wire


def yearly(world, cargo, e, wagon, n, k, distance, made):
    """(income, running costs) a year of k equal trains on a line, with the same assumptions as economy.offers."""
    heads = 2 if e['dual'] else 1; load = wagon['capacity']; weigh = e['weight'] * heads
    full = wagon['weight'] + load * cargo['weight'] / 16 * (world.limits.get('freight_weight', 1) if cargo['freight'] else 1)
    e = dict(e, speed=min(e['speed'], wagon['speed'] or e['speed'])); slope = world.limits['slope']; tonnes = weigh + n * full
    up, flat = economy.speed_on(e, tonnes, min(tonnes, weigh + full), slope), economy.speed_on(e, tonnes, 0, slope)
    if up < min(20, e['speed'] / 3): return 0, k * (e['running'] + n * wagon['running'])
    tiles = distance * 1.1; there = tiles / (economy.TILES_A_DAY * (.85 * flat + .15 * up) * .9); back = tiles / (economy.TILES_A_DAY * e['speed'] * .9)
    if world.limits['breakdowns']: slow = 1 + (100 - e['reliability']) / 400; there *= slow; back *= slow
    trip = there + back + 8; away = max(0, trip / k - 4)
    rating = min(.95, max(.25, .75 - .0045 * away) + min(43, max(0, e['speed'] - 85) / 4) / 255)
    carried = min(k * n * load * 365 / trip, made * 12 * rating)
    return economy.income(cargo, carried, distance, there + 4), k * (e['running'] + n * wagon['running'])


class Line:
    """A running line with its trains and what it takes to judge them."""
    def __init__(self, world, q, specs, railtype):
        self.q, self.world, self.specs, self.railtype, self.plan = q, world, specs, railtype, _plan(q)
        self.trains = [v for v in world.trains if v['stops'] == q['stations'] and not v['crashed']]
        self.cargo = world.cargos[q['cargo']]; self.distance = self.plan['stats']['distance']; self.room = self.plan['stations'][0]['length'] * 16
        src = next((i for i in world.industries if i['id'] == q['src']), None)
        self.made = next((p[1] for p in src['produces'] if p[0] == q['cargo']), 0) if src else 0

    def make(self, v):
        """(engine, wagon, number of wagons) of a train."""
        units = [self.specs[u[0]] for u in v['units']]; cars = [u for u in units if u['wagon']]
        return units[0], cars[0] if cars else None, len(cars)

    @property
    def usual(self):
        kinds = [(e['id'], g['id'] if g else None, n) for e, g, n in map(self.make, self.trains)]; e, g, n = max(set(kinds), key=kinds.count)
        return self.specs[e], self.specs.get(g), n

    def due(self): return [v for v in self.trains if v['age'] >= v['max_age'] - DUE]

    def real(self, known=None):
        """What the trains really earned last year against the calculation, so that a wrong guess does not decide. New trains say nothing yet:
        then the last known value counts."""
        s = self.world.status; year = (s['month'] - 1) * 30.4 + s['day']; old = [v for v in self.trains if v['age'] > year + 400]
        e, g, n = self.usual; made, costs = yearly(self.world, self.cargo, e, g, n, len(self.trains), self.distance, self.made)
        if len(old) * 2 < len(self.trains) or made <= 0: return known or .8
        return min(1.2, max(.2, (sum(v['profit_last'] for v in old) / len(old) * len(self.trains) + costs) / made))

    def net(self, e, g, n, real):
        a, b = yearly(self.world, self.cargo, e, g, n, len(self.trains), self.distance, self.made); return a * real - b

    def cars(self, railtype):
        """The best wagon for sale: as World.wagon, but plain rail wagons also run under the wire."""
        c = self.q['cargo']; rows = [e for e in self.world.engines if e['wagon'] and e['capacity'] and usable(e, railtype) and (e['cargo'] == c or e['refit'] >> c & 1)]
        return max(rows, key=lambda e: (e['cargo'] == c, e['capacity'] / e['length'], -e['weight']), default=None)

    @property
    def days(self): return self.distance * 2 / (economy.TILES_A_DAY * self.usual[0]['speed'])  # a round trip: until every train had its turn

    def fresh(self, railtype, real, years=PAYBACK, rebuild=False):
        """The best other train for this line: (extra profit, price, engine, wagon, wagons), or None. rebuild: nothing of the old train can stay."""
        e0, g0, n0 = self.usual
        if g0 is None or not self.trains: return None
        now, k, best = self.net(e0, g0, n0, real), len(self.trains), None
        keep = [g0] if usable(g0, railtype) and g0['for_sale'] else []; new = self.cars(railtype)
        for g in keep + ([new] if new and new is not g0 else []):
            for e in self.world.engines:
                if e['wagon'] or not e['power'] or not e['speed'] or not usable(e, railtype): continue
                if railtype != self.railtype and usable(e, self.railtype): continue  # that one does not need other rails
                own = e['length'] * (2 if e['dual'] else 1)
                for n in range(n0, int((self.room - own) // g['length']) + 1):
                    if e['id'] == e0['id'] and g is g0 and n == n0: continue
                    same = [e['id'] == e0['id'] and not rebuild, g is g0 and not rebuild]
                    price = k * ((0 if same[0] else e['cost']) + (n - n0 if same[1] else n) * g['cost'])
                    gain = self.net(e, g, n, real) - now - price / max(5, e['life'] / 365); value = gain - price / years
                    if value > 0 and (best is None or value > best[0]): best = value, gain, price, e, g, n
        return best and best[1:]


def look(c, world, state):
    """All running lines with trains that can be judged."""
    qs = [q for q in state['lines'] if q['state'] == 'running' and q.get('stations') and (config.DATA / f"line_{q['id']}.json").exists()]
    if not qs: return []
    if any('units' not in v for v in world.trains): raise Halt('refused', 'the bot client is too old to see what a train is made of: build it again')
    specs = {e['id']: e for e in c.call('engines', all=True)['engines']}
    types = c.call('railtypes', list=[q_plan['stations'][0]['tile'] for q_plan in map(_plan, qs)])['types']
    found = [Line(world, q, specs, t[1]) for q, t in zip(qs, types) if t and t[0] and q['cargo'] in world.cargos]
    return [a for a in found if a.trains and a.usual[1]]


# -- choosing -----------------------------------------------------------------
def options(c, state, years=PAYBACK):
    """Better trains and other rails that pay back within so many years. Also what is too expensive now, so that the caller can save for it.
    A company with idle cash and nothing else to build can ask again with more years: trains last fifteen to twenty."""
    world, memory = World(c), load(); busy = {i for j in memory['jobs'] for i in j['lines']}; out, wanted = [], []
    lines = look(c, world, state); types = [t for t in range(64) if world.status['railtypes'] >> t & 1]
    for a in lines:
        i = str(a.q['id']); real = memory['real'][i] = a.real(memory['real'].get(i))
        if a.q['id'] in busy or a.q.get('trouble'): continue
        if best := a.fresh(a.railtype, real, years):
            (gain, price, e, g, n), (e0, _, n0) = best, a.usual
            out.append(Option('better trains', f"{a.q['a']} - {a.q['b']}: {len(a.trains)} x {e['name']} with {n} {g['name']} instead of {e0['name']} with {n0}", price, gain, a.days,
                              data={'kind': 'trains', 'lines': [a.q['id']], 'todo': {i: {'engine': e['id'], 'wagon': g['id'], 'wagons': n}}}))
        wanted += [(a, t, real) for t in types if t not in (a.railtype, RAIL) and (t == ELECTRIC) <= (a.railtype == RAIL)]
    save(memory); return out + rails(c, world, lines, wanted, busy, memory['real'], years)


def worn(c, world, state, memory):
    """Trains near their maximum age, as one job for each line. From that age on they break down more every year."""
    out, busy = [], {i for j in memory['jobs'] for i in j['lines']}; money = world.money - world.reserve - committed(memory)
    for a in look(c, world, state):
        if a.q['id'] in busy or a.q.get('trouble') or not (due := a.due()): continue
        e0, g0, n0 = a.usual; e = e0 if e0['for_sale'] else heir(a, memory['real'].get(str(a.q['id']), .8)); n = min(len(due), int(money // e['cost'])) if e else 0
        if n < 1: continue
        money -= n * e['cost']
        out.append(Option('new trains', f"{a.q['a']} - {a.q['b']}: {n} x {e['name']} new, the old ones reach their maximum age", n * e['cost'], 0,
                          data={'kind': 'trains', 'lines': [a.q['id']], 'number': n, 'todo': {str(a.q['id']): {'engine': e['id'], 'wagon': g0['id'], 'wagons': n0}}}))
    return out


def heir(a, real):
    """An engine for a train whose own type is no longer sold: the cheapest that does the work at least as well, else the best there is."""
    e0, g0, n0 = a.usual; now = a.net(e0, g0, n0, real)
    fits = [e for e in a.world.engines if not e['wagon'] and e['power'] and e['speed'] and usable(e, a.railtype)
            and e['length'] * (2 if e['dual'] else 1) + n0 * g0['length'] <= a.room]
    good = [e for e in fits if a.net(e, g0, n0, real) >= now]
    return min(good, key=lambda e: e['cost']) if good else max(fits, key=lambda e: a.net(e, g0, n0, real), default=None)


# -- track --------------------------------------------------------------------
@dataclass
class Net:
    """All track that hangs together: {tile: (kind, pieces)}, and what is on it."""
    tiles: dict; types: dict; stations: list; crossing: bool
    @property
    def depots(self): return [t for t, (kind, _) in self.tiles.items() if kind == 'depot']
    def pieces(self, target): return sum(n for t, (_, n) in self.tiles.items() if self.types[t] != target)


def network(c, grid, start):
    """Follow our own rails from a tile. grid: planner.grid_from_bridge."""
    h, width = grid['type'].shape; kind, m5, z = grid['type'] >> 4, grid['m5'], grid['z']; me = c.status()['company']
    def at(x, y): return 0 <= x < width and 0 <= y < h
    def ours(x, y): return kind[y, x] in (builder.TILE_RAIL, builder.TILE_STATION, builder.TILE_BRIDGE) and grid['m1'][y, x] & 31 == me
    def far(x, y, d):  # the other end of a bridge or tunnel, and the tiles in between
        bridge = m5[y, x] & 128; i, j, n = x + DIRS[d][0], y + DIRS[d][1], 0
        while at(i, j):
            if kind[j, i] == builder.TILE_BRIDGE and m5[j, i] & 128 == bridge and m5[j, i] & 3 == (d + 2) % 4 and (bridge or z[j, i] == z[y, x]): return (i, j), n
            i += DIRS[d][0]; j += DIRS[d][1]; n += 1
    def shape(x, y):
        """(kind, pieces, edges, other end)"""
        k, m = kind[y, x], int(m5[y, x])
        if k == builder.TILE_STATION: return 'station', 1, EDGES[m & 1], None
        if k == builder.TILE_BRIDGE:
            if m >> 2 & 3: return None
            end = far(x, y, m & 3); return end and ('bridge', (end[1] + 2) / 2, ((m & 3) + 2 & 3,), end[0])
        if m >> 6 == 3: return 'depot', 1, (m & 3,), None
        bits = [t for t in range(6) if m >> t & 1]; return 'track', len(bits), {e for t in bits for e in EDGES[t]}, None
    seen, todo, crossing = {}, [tuple(start)], False
    while todo:
        t = todo.pop()
        if t in seen or not at(*t) or not ours(*t) or not (q := shape(*t)): continue
        seen[t] = q[:2]
        if q[3]: todo.append(q[3])
        for d in q[2]:
            n = t[0] + DIRS[d][0], t[1] + DIRS[d][1]
            if not at(*n): continue
            if kind[n[1], n[0]] == builder.TILE_ROAD and m5[n[1], n[0]] >> 6 == 1: crossing = True
            if ours(*n) and (s := shape(*n)) and (d + 2) % 4 in s[2]: todo.append(n)
    tiles = sorted(seen); types = {}
    for i in range(0, len(tiles), 4000):
        for t, r in zip(tiles[i:i + 4000], c.call('railtypes', list=[list(t) for t in tiles[i:i + 4000]])['types']):
            if r and r[0]: types[t] = r[1]
    seen = {t: q for t, q in seen.items() if t in types}  # a station tile without rail, or not ours
    inside = lambda s: any((x, y) in seen for x in range(s['tile'][0], s['tile'][0] + s['w']) for y in range(s['tile'][1], s['tile'][1] + s['h']))
    return Net(seen, types, [s['id'] for s in c.stations() if inside(s)], crossing)


def piece_price(c, net, target, busy=()):
    """What one piece of track costs to convert here, from the game itself."""
    cost = {}
    for old in {net.types[t] for t in net.tiles} - {target}:
        for t, (kind, n) in net.tiles.items():
            if kind != 'track' or net.types[t] != old or t in busy: continue
            r = c.cmd('convert', {'tile': list(t), 'end': list(t), 'railtype': target})
            if r.get('ok') and r['cost'] > 0: cost[old] = max(cost.get(old, 0), r['cost'] / n); break
        else: return None
    return max(cost.values(), default=0)


def rails(c, world, lines, wanted, busy, known, years):
    """Whole networks that would earn more on other rails."""
    good = {}
    for a, t, real in wanted:  # cheap test first: would better trains alone pay, without the track?
        best = a.fresh(t, real, years, rebuild=t != ELECTRIC)
        if best: good.setdefault(a.q['id'], {})[t] = a, best, real
    if not good: return []
    grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); out, done = [], set()
    for a in lines:
        if a.q['id'] not in good or a.q['id'] in done: continue
        net = network(c, grid, a.plan['stations'][0]['tile']); mine = [b for b in lines if set(b.q['stations']) & set(net.stations)]; done |= {b.q['id'] for b in mine}
        if {b.q['id'] for b in mine} & busy: continue
        for t in {t for b in mine for t in good.get(b.q['id'], ())}:
            if why := hindrance(world, net, mine, t): w.log(f"{a.q['a']} - {a.q['b']} stays on its rails: {why}"); continue
            each = piece_price(c, net, t, {tuple(v['tile']) for v in world.trains})
            if each is None: continue
            track = each * net.pieces(t) * 1.05; gain, price, todo, idle, names = 0, track, {}, 0, []
            for b in mine:
                real = b.real(known.get(str(b.q['id']))); best = b.fresh(t, real, years, rebuild=t != ELECTRIC)
                if not best and t != ELECTRIC: break  # this line would have to come along at a loss
                if best: gain += best[0]; price += best[1]; todo[str(b.q['id'])] = {'engine': best[2]['id'], 'wagon': best[3]['id'], 'wagons': best[4]}; names.append(best[2]['name'])
                if t != ELECTRIC: idle += max(0, b.net(*b.usual, real)) * b.days / 365
            else:
                if gain > (price + idle) / years:
                    out.append(Option('better rails', f"{a.q['a']} - {a.q['b']}: rail type {t} instead of {a.railtype} for {len(mine)} lines with {', '.join(sorted(set(names)))}; track {track:,.0f}, "
                                      f"about {idle:,.0f} missed while the trains stand still", price, gain, idle / gain * 365, data={'kind': 'rail', 'railtype': t, 'lines': [b.q['id'] for b in mine], 'todo': todo}))
    return out


def hindrance(world, net, mine, target):
    """Why these rails cannot be converted, or None."""
    known = [b.q['stations'] for b in mine]
    if any(v['stops'] not in known for v in world.trains if set(v['stops']) & set(net.stations) or tuple(v['tile']) in net.tiles): return 'other trains use them too'
    if target == ELECTRIC: return None
    if net.crossing: return 'there is a level crossing'
    parks = {tuple(b.plan['stations'][0]['depot']) for b in mine}
    if not parks <= set(net.depots): return 'a depot is missing'
    if not set(net.depots) - parks: return 'there is no second depot for the new trains'


# -- doing --------------------------------------------------------------------
def do(c, option, state):
    """Write the work down and begin. Halt when it cannot begin; then nothing was changed."""
    memory, world = load(), World(c); d = option.data; _crew(c, 0, world.reserve)._guard()
    if set(d['lines']) & {i for j in memory['jobs'] for i in j['lines']}: raise Halt('refused', 'this line is being renewed already')
    if world.money - world.reserve - committed(memory) < option.price: raise Halt('budget', 'not enough money for all of it, so nothing is done')
    job = d | {'price': round(option.price), 'spent': 0, 'from': world.status['tick'], 'busy': {}, 'count': {}, 'text': option.text}
    memory['jobs'].append(job); save(memory)
    w.log('renewal:', option.text, f'- price about {option.price:,.0f}' + (f', extra profit about {option.gain:,.0f} a year' if option.gain else ''))
    _work(c, job, memory, state, world.reserve)


def step(c, state):
    """Go on with open work; once a game month also look for worn-out trains. True when something was changed."""
    if config.STOP.exists() or (s := c.status()).get('paused'): return False
    memory = load(); now = [s['year'], s['month']]; clean = lambda m: json.dumps({k: v for k, v in m.items() if k not in ('looked', 'real')}); before = clean(memory)
    if memory['jobs']:
        reserve = World(c).reserve
        for job in list(memory['jobs']): _work(c, job, memory, state, reserve)
    if memory['looked'] != now:
        memory['looked'] = now; save(memory)
        for o in worn(c, World(c), state, memory): do(c, o, state)
    return clean(load()) != before


def _crew(c, budget, reserve): return builder.Builder(c, int(budget), company=config.COMPANY, server=config.SERVER, live=True, dry_run=False, reserve=reserve,
                                                      log_file=config.DATA / f'build_log_{config.PORT}.jsonl', stop_file=config.STOP)


def _work(c, job, memory, state, reserve):
    """As much of a job as can be done now. A job never leaves a train waiting for money in a depot."""
    b = _crew(c, job['price'] * 1.25 + 5_000 - job['spent'], reserve)
    try: status = {'trains': _trains, 'rail': _rail}[job['kind']](c, b, job, memory, state)
    except Halt as h:
        status = h.status
        if job.get('last') != h.reason: job['last'] = h.reason; w.log('renewal halted:', status, h.reason)
        if status == 'failed' and job['kind'] == 'trains': job['tries'] = job.get('tries', 0) + 1; job['ending'] = job['tries'] > 3
    job['spent'] += b.spent
    if status in ('done', 'given up'):
        memory['jobs'].remove(job); w.log('renewal', status + ':', job['text'], '- spent', f"{job['spent']:,}")
    save(memory)


def _wish(t): return t['engine'], t['wagon'], t['wagons']


def _is(v, wish, wagons):
    """Does this train consist of the wanted engine and wagons?"""
    cars = [u[0] for u in v['units'] if u[0] in wagons]; return v['engine'] == wish[0] and set(cars) <= {wish[1]} and len(cars) >= wish[2]


def _passes_depot(v, plan):
    """Is this the moment to send the train in? The depots lie beside the way out of a station: a train that is just leaving loses nothing,
    any other one would have to make a whole round."""
    for i, s in enumerate(plan['stations']):
        if not s.get('depot') or v['stops'][i] != v['last_station'] or i and s['tile'] == plan['stations'][0]['tile']: continue
        if v['loading']: return i == 0 and v['load'] >= .97 * v['room'] > 0
        (dx, dy), (x, y), (u, t) = DIRS[s['exit']], v['tile'], s['depot']; ahead = (u - x) * dx + (t - y) * dy; side = abs((u - x) * dy) + abs((t - y) * dx)
        if 1 <= ahead <= s['length'] + 5 and side <= 3: return True
    return False


def _send(b, v):
    """Order a train to stop in the nearest depot. Asking twice does no harm: the game refuses the second time."""
    r = b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}}); return bool(r.get('ok'))


def _post(b, name, **args):
    r = b._post({'name': name, 'args': args})
    if not r.get('ok'): raise Halt('failed', f"{name}: {r.get('error')}")
    return r


def _swap(c, b, vid, wish, memory, rec):
    """Turn a train that stands in a depot into the wanted one. Returns its id. Each stage looks at the game first, so it can be repeated."""
    kinds = {e['id']: e for e in c.call('engines', all=True)['engines']}; wagons = {i for i, e in kinds.items() if e['wagon']}
    v = b._vehicle(vid); depot = v['tile']
    old = {u[0] for u in v['units']}; rules = {i: wish[1] if i in wagons else wish[0] for i in old}
    worn = not rec.get('swapped') and v['age'] >= v['max_age'] - 360
    if any(i != j for i, j in rules.items()) or worn:
        if c.status()['renew']['engine_renew_months'] != -12:  # replacing by the same type is only allowed near the maximum age; this widens "near"
            _post(b, 'renew', what='engine_renew_months', value=-12); b._wait(lambda: c.status()['renew']['engine_renew_months'] == -12)
        if v['group'] != memory['group'] or memory['group'] is None:  # a group of its own keeps the rules away from all other trains
            rec['group'] = v['group']; r = b._post({'name': 'group', 'args': {'vehicle': vid, 'group': memory['group']}}) if memory['group'] is not None else {}
            if not r.get('ok'): memory['group'] = None; _post(b, 'group', vehicle=vid)
            u = b._wait(lambda: (u := b._vehicle(vid)) and u['group'] != rec['group'] and u)
            if not u: raise Halt('uncertain', 'the train did not get into its group')
            memory['group'] = u['group']; save(memory)
        for i, j in rules.items():
            rule = {'group': memory['group'], 'old': i} | ({'new': j} if i != j or i not in wagons else {})
            if 'new' in rule: _post(b, 'replace_engine', **rule)
            else: b._post({'name': 'replace_engine', 'args': rule})
        if not b._wait(lambda: c.cmd('autoreplace', {'vehicle': vid}).get('ok')): raise Halt('failed', f"the game does not replace this train: {c.cmd('autoreplace', {'vehicle': vid}).get('error')}")
        there = {q['id'] for q in c.vehicles()}; rec['there'] = sorted(q['id'] for q in c.vehicles() if q['tile'] == depot); save(memory)
        _post(b, 'autoreplace', vehicle=vid)
        def new():
            for q in c.vehicles():
                if q['primary'] and q['tile'] == depot and q['group'] == memory['group'] and (q['id'] == vid or q['id'] not in there):
                    kept = {u[0] for u in q['units']}
                    if kept == set(rules.values()) and q['age'] < 300 or not any(rules[i] != i for i in old if i not in wagons) and kept == set(rules.values()) and not worn: return q
        v = b._wait(new)
        if not v: raise Halt('uncertain', 'the replacement was ordered but is not to be seen')
        rec['swapped'] = True; vid = v['id']; save(memory)
        for i in rules: b._post({'name': 'replace_engine', 'args': {'group': memory['group'], 'old': i}})  # no rule stays behind
    while sum(u[0] in wagons for u in b._vehicle(vid)['units']) < wish[2]: _hang(c, b, vid, wish[1], b._vehicle(vid)['units'][-1][1])
    back = rec.get('group', DEFAULT_GROUP)
    if b._vehicle(vid)['group'] == memory['group'] is not None and back != memory['group']: b._post({'name': 'group', 'args': {'vehicle': vid, 'group': back}})
    return vid


def _hang(c, b, vid, wagon, cargo):
    """Buy one wagon and hang it behind the train."""
    v = b._vehicle(vid); depot, parts = v['tile'], v['parts']
    def loose(): return next((q['id'] for q in c.vehicles() if not q['primary'] and q['tile'] == depot and q['engine'] == wagon), None)
    e = next(e for e in c.engines() if e['id'] == wagon)
    wid = loose() or b._buy({'name': 'buy', 'args': {'tile': depot, 'engine': wagon} | ({'cargo': cargo} if e['cargo'] != cargo else {})}, loose)
    b._buy({'name': 'attach', 'args': {'vehicle': wid, 'to': vid}}, lambda: (u := b._vehicle(vid)) and u['parts'] > parts)


def _trains(c, b, job, memory, state):
    """New trains for old, one after the other, on one line or on every line of a converted network."""
    todo, number = job['todo'], job.get('number', math.inf); every = 'number' not in job  # a number: only worn-out trains, and that many of them
    tick = c.status()['tick']; open_ = False
    wagons = {e['id'] for e in c.call('engines', all=True)['engines'] if e['wagon']}
    if job.get('ending'): return _let_go(c, b, job)
    for q in state['lines']:
        if str(q['id']) not in todo: continue
        t = todo[str(q['id'])]; wish = _wish(t); plan = _plan(q); mine = [v for v in c.vehicles() if v['primary'] and v['stops'] == q['stations'] and not v['crashed']]
        job['count'].setdefault(str(q['id']), len(mine)); need = lambda v: not _is(v, wish, wagons) if every else v['age'] >= v['max_age'] - DUE
        ids = {v['id'] for v in mine}
        for i in [i for i in job['busy'] if int(i) not in ids]:  # replaced just before we were interrupted
            r = job['busy'].pop(i)
            if r['line'] != q['id']: job['busy'][i] = r; continue
            if n := next((v for v in mine if v['stopped'] and v['tile'] == r.get('at') and v['id'] not in r.get('there', [v['id']])), None): job['busy'][str(n['id'])] = r | {'swapped': True}
        for v in mine:  # those that arrived, also ones that are finished but were not started yet
            r = job['busy'].get(str(v['id']))
            if not r: continue
            if not (v['in_depot'] and v['stopped']):
                if not v['to_depot'] and tick - r['since'] > 5 * DAY: del job['busy'][str(v['id'])]  # the order never arrived
                continue
            r['at'] = v['tile']; save(memory)
            try: vid = _swap(c, b, v['id'], wish, memory, r)
            except Halt as h:
                if h.status not in ('budget', 'failed'): raise
                # It cannot be done now: the train goes on as it is, and after a few of these the job is given up.
                b._start(v['id'] if b._vehicle(v['id']) else next(u['id'] for u in c.vehicles() if u['primary'] and u['tile'] == r['at'] and u['group'] == memory['group']))
                job['busy'].pop(str(v['id']), None); job['tries'] = job.get('tries', 0) + 1; job['ending'] = job['tries'] > 3
                w.log('renewal: train', v['id'], 'drives on as it is:', h.reason); continue
            b._start(vid); job['busy'].pop(str(v['id']), None); save(memory); job['made'] = job.get('made', 0) + 1; save(memory); w.log('renewal: train', v['id'], 'is replaced by', vid)
        mine = [v for v in c.vehicles() if v['primary'] and v['stops'] == q['stations'] and not v['crashed']]; left = [v for v in mine if need(v)]; job['busy'] = {k: r for k, r in job['busy'].items() if r['line'] != q['id'] or any(str(v['id']) == k for v in mine)}
        if not left or job.get('made', 0) >= number and not job['busy']:
            if every or t['engine'] != q['train']['engine'] and all(v['engine'] == t['engine'] for v in mine): _note(c, q, wish, state)
            continue
        open_ = True; free = max(1, len(mine) // 3) - sum(r['line'] == q['id'] for r in job['busy'].values())
        late = tick - job['from'] > DAY * (2 * 2.4 * plan['stats']['distance'] / (economy.TILES_A_DAY * 60) + 60)  # its moment never came by: then any time in the station will do
        free = min(free, number - job.get('made', 0) - len(job['busy']))
        for v in left:
            if free <= 0 or str(v['id']) in job['busy'] or v['stopped'] and not v['in_depot']: continue
            if v['stopped'] or _passes_depot(v, plan) or late and v['loading'] and v['last_station'] == q['stations'][0]:
                job['busy'][str(v['id'])] = {'line': q['id'], 'since': tick}; save(memory)  # written down first, so it is never forgotten in a depot
                if not v['stopped'] and not _send(b, v): del job['busy'][str(v['id'])]; continue
                free -= 1
    return 'busy' if open_ else 'done'


def _let_go(c, b, job):
    """The job is given up. A train that is on its way to the depot stops there, so wait for it and start it again."""
    for i in list(job['busy']):
        v = b._vehicle(int(i))
        if v and v['stopped'] and v['in_depot']: b._start(v['id'])
        elif v and v['to_depot']: continue
        del job['busy'][i]
    return 'busy' if job['busy'] else 'given up'


def _note(c, q, wish, state):
    """The growth loop buys further trains from this."""
    kinds = {e['id']: e for e in c.engines()}; q['train'] = {'engine': wish[0], 'wagon': wish[1], 'wagons': wish[2]}
    if wish[0] in kinds and wish[1] in kinds: q['train_cost'] = kinds[wish[0]]['cost'] + wish[2] * kinds[wish[1]]['cost']
    _save_play(state)


# -- other rails --------------------------------------------------------------
def strips(tiles):
    """Straight rows of neighbouring tiles, so that a drag never touches rails that are not in the list."""
    left, out = set(tiles), []
    for dx, dy, least in ((1, 0, 2), (0, 1, 1)):
        for t in sorted(left, key=lambda t: (t[0] * dy + t[1] * dx, t)):
            if t not in left or (t[0] - dx, t[1] - dy) in left: continue
            row = [t]
            while (n := (row[-1][0] + dx, row[-1][1] + dy)) in left and len(row) < 60: row.append(n)
            if len(row) >= least: out.append((row[0], row[-1])); left -= set(row)
    return out + [(t, t) for t in sorted(left)]


def _convert(c, b, net, tiles, target):
    """Convert these tiles; the map decides what is still to do."""
    tiles = [t for t in tiles]
    for attempt in range(8):
        now = [r[1] if r else target for i in range(0, len(tiles), 4000) for r in c.call('railtypes', list=[list(t) for t in tiles[i:i + 4000]])['types']]
        left = [t for t, r in zip(tiles, now) if r != target]
        if not left: return
        if attempt: b._sleep(1)
        rows = strips(left)
        for i in range(0, len(rows), 12):
            cmds = [{'name': 'convert', 'args': {'tile': list(s), 'end': list(e), 'railtype': target}} for s, e in rows[i:i + 12]]
            good = [(x, r['cost']) for x, r in zip(cmds, c.test_many(cmds)) if r.get('ok')]
            if not good: continue
            cost = sum(max(0, q) for _, q in good); s = b._guard(); b._afford(cost, s['money']); b._log(event='post_many', cmds=[x for x, _ in good], cost=cost, company=s['company'], server=s.get('server_address'))
            b.spent += cost; b.posted += len(good)
            try: c.call('post_many', cmds=[x for x, _ in good])
            except builder.BridgeError as e: raise Halt('uncertain', f'no reply after a batch: {e}') from e
        end = time.monotonic() + 5
        while time.monotonic() < end and any(r and r[1] != target for r in c.call('railtypes', list=[list(t) for t in left[-4000:]])['types']): b._sleep(.05)
    raise Halt('uncertain', f'{len(left)} tiles could not be converted, the first at {left[0]}', tile=left[0])


def _rail(c, b, job, memory, state):
    t = job['railtype']; todo = job['todo']; qs = [q for q in state['lines'] if q['id'] in job['lines']]; plans = {q['id']: _plan(q) for q in qs}
    if job.get('stage') == 'engines': return _trains(c, b, job, memory, state)
    grid = planner.grid_from_bridge(c._exchange, tuple(c.status()['map'])) if t == ELECTRIC or job.get('stage') or _all_in(c, qs, plans) else None
    if t == ELECTRIC:
        net = network(c, grid, plans[qs[0]['id']]['stations'][0]['tile']); _convert(c, b, net, net.tiles, t); _relabel(qs, t)
        job.update(stage='engines', **{'from': c.status()['tick']}); save(memory); return _trains(c, b, job, memory, state)
    parks = {q['id']: list(plans[q['id']]['stations'][0]['depot']) for q in qs}
    rows = lambda: {q['id']: [v for v in c.vehicles() if v['primary'] and v['stops'] == q['stations'] and not v['crashed']] for q in qs}
    if not job.get('stage'):  # gathering: nothing is paid yet, and everything can still be called off
        trains = rows(); tick = c.status()['tick']; job['count'] = {str(i): len(v) for i, v in trains.items()}
        for q in qs:
            for v in trains[q['id']]:
                if v['in_depot'] and v['stopped']:
                    if v['tile'] != parks[q['id']]: b._start(v['id'])  # the wrong depot: that one is needed for the new trains
                elif v['loading'] and v['last_station'] == q['stations'][0]: _send(b, v)
        def release(why):
            w.log('renewal: called off,', why); job.update(kind='trains', ending=True, busy={str(v['id']): {'line': i} for i, vs in rows().items() for v in vs}); save(memory)
            return _let_go(c, b, job)
        if grid is None:
            far = max(p['stats']['distance'] for p in plans.values()); slow = min(e['speed'] for e in c.engines() if e['power'])
            if tick - job['from'] > DAY * (4 * 2.4 * far / (economy.TILES_A_DAY * slow) + 300): return release('not all trains came to the depot, so they all drive on')
            return 'busy'
        net = network(c, grid, plans[qs[0]['id']]['stations'][0]['tile']); kinds = {e['id']: e for e in c.engines()}
        each = piece_price(c, net, t); fleet = 0
        for q in qs:
            m = todo[str(q['id'])]
            if m['engine'] not in kinds or m['wagon'] not in kinds: return release('the chosen train is no longer sold')
            fleet += job['count'][str(q['id'])] * (kinds[m['engine']]['cost'] + m['wagons'] * kinds[m['wagon']]['cost'])
        s = c.status()
        if each is None or s['money'] - b.reserve < each * net.pieces(t) * 1.05 + fleet: return release('there is no longer enough money for all of it, so nothing is converted')
        if {tuple(v['tile']) for v in c.vehicles()} & (set(net.tiles) - {tuple(p) for p in parks.values()}): return release('something else stands on the rails')
        job['stage'] = 'convert'; job['price'] = round(each * net.pieces(t) * 1.05 + fleet); b.budget = int(job['price'] * 1.25 + 5_000); save(memory)
    net = network(c, grid, plans[qs[0]['id']]['stations'][0]['tile']); occupied = {tuple(p) for p in parks.values()}
    if any(v for q in qs for v in rows()[q['id']] if v['tile'] == parks[q['id']] and v['stopped']):
        _convert(c, b, net, set(net.tiles) - occupied, t)
        for q in qs: _successors(c, b, q, todo[str(q['id'])], plans[q['id']], parks[q['id']], job, memory, [d for d in net.depots if d not in occupied])
    _convert(c, b, net, net.tiles, t); _relabel(qs, t)
    for q in qs: _note(c, q, _wish(todo[str(q['id'])]), state)
    lost = {i: n - len(rows()[int(i)]) for i, n in job['count'].items() if len(rows()[int(i)]) != n}
    if lost: raise Halt('uncertain', f'the number of trains differs per line: {lost}')
    return 'done'


def _all_in(c, qs, plans):
    vs = c.vehicles(); return all(v['stopped'] and v['in_depot'] and v['tile'] == list(plans[q['id']]['stations'][0]['depot'])
                                  for q in qs for v in vs if v['primary'] and v['stops'] == q['stations'] and not v['crashed'])


def _successors(c, b, q, m, plan, park, job, memory, depots):
    """For every old train a new one with the same orders; only then is the old one sold."""
    goal = job['count'][str(q['id'])]; z = plan['stations'][1]['tile']; depot = list(min(depots, key=lambda d: abs(d[0] - z[0]) + abs(d[1] - z[1])))
    def fleet(): return [v for v in c.vehicles() if v['primary'] and v['stops'] == q['stations'] and not v['crashed']]
    wagons = {e['id'] for e in c.engines() if e['wagon']}; new = lambda: [v for v in fleet() if _is(v, _wish(m), wagons)]
    while True:
        old = [v for v in fleet() if v['tile'] == park and v['stopped'] and not _is(v, _wish(m), wagons)]; done = new()
        for v in done: b._start(v['id'])
        for v in old[:max(0, len(old) + len(done) - goal)]:
            _post(b, 'sell', vehicle=v['id'])
            if not b._wait(lambda: b._vehicle(v['id']) is None): raise Halt('uncertain', 'an old train was sold but is still there')
        if len(done) >= goal: return
        before = {v['id'] for v in c.vehicles()}
        def bought(): return next((v['id'] for v in c.vehicles() if v['id'] not in before and v['primary'] and v['tile'] == depot), None)
        if done: b._buy({'name': 'clone', 'args': {'tile': depot, 'vehicle': done[0]['id'], 'share': True}}, bought); continue
        # An unfinished one from before an interruption is used again.
        vid = next((v['id'] for v in c.vehicles() if v['primary'] and v['tile'] == depot and v['stopped'] and v['engine'] == m['engine'] and not v['stops']), None) \
            or b._buy({'name': 'buy', 'args': {'tile': depot, 'engine': m['engine']}}, bought)
        while sum(u[0] == m['wagon'] for u in b._vehicle(vid)['units']) < m['wagons']: _hang(c, b, vid, m['wagon'], q['cargo'])
        if not old: raise Halt('uncertain', 'no old train is left to take the orders from')
        _post(b, 'share_orders', vehicle=vid, **{'from': old[0]['id']})
        if not b._wait(lambda: b._vehicle(vid)['stops'] == q['stations']): raise Halt('uncertain', 'the new train did not get its orders')


def _relabel(qs, railtype):
    """The plan files say which rails a line has; the second lane and further trains are bought from them."""
    for q in qs:
        for name in ('line', 'mainline'):
            f = config.DATA / f"{name}_{q['id']}.json"
            if not f.exists(): continue
            d = json.loads(f.read_text(encoding='utf-8')); d['railtype'] = railtype
            for s in d.get('steps', []):
                if 'railtype' in s['args']: s['args']['railtype'] = railtype
            if 'mainline' in d: d['mainline']['railtype'] = railtype
            tmp = f.with_suffix('.tmp'); tmp.write_text(json.dumps(d), encoding='utf-8'); tmp.replace(f)
