"""Keeps the trains of our lines modern: new for old before they wear out, better engines and wagons, better rails.

A plug-in of the growth loop, see options.py:

  options(c, state, years) better trains and better rails: [Option] with price, extra profit a year and what it is
  do(c, option, state)     start one. Raises Halt when nothing was started; from then on step() goes on with it
  step(c, state)           call it every round: sets up the renewal by the game, goes on with open work, starts forgotten trains. True when it changed something
  committed()              money that open work still needs: do not spend it on something else

Only trains of the lines in data/play.json are touched. The game itself replaces trains: its automatic renewal buys the same engine again near the
maximum age, and a rule for the group of one line swaps an engine or wagon type for a better one. Both happen in one game command during the
service visit that every train makes anyway, right after loading; orders and cargo stay, the train never stands still, and the game leaves the
cash reserve alone. The bot only chooses, sets the rule and takes it away when all trains are done.

The game cannot make trains longer. For that the bot stops a train in its depot (at most a third of a line at once, when it passes there anyway),
buys the wagons and starts it. Every train it stops is written down first in data/renewal.json; one that still stands there after a few days
without work is started again and reported.

Other rails. Electric rail carries the old trains too: all track first, then the engines one by one. Monorail and maglev do not: every train goes
to the depot of its first station, everything else is converted, each train gets its successor in a free depot with the same orders, the old one
is sold when the new one runs, and the last depot follows. Lines that share a main line are converted together, one after the other. Before the first conversion the whole price must be there, otherwise all trains just
drive on. data/renewal.json remembers the work; what is still to do is read from the game, so it can be interrupted anywhere.

The caller holds data/link.lock, like for every use of the link.
"""
import json, time
from dataclasses import dataclass

import builder, config, economy, jams, merge, planner, routes, stations, workless
import lines_base as w
from bridge_client import Slow, seen
from builder import DIRS, Halt, off
from options import Option
from world import World, runs, usual

STATE = config.DATA / 'renewal.json'
PAYBACK = 4       # years
EARLY = 6         # months before the maximum age: from here on the game renews a train
PATIENCE = 5      # days a stopped train may stand in a depot without work
DAY = 74          # ticks
WORN = 40         # percent reliability below which a train that is half through its life is worn out
SLOW = 20         # seconds to wait for a batch of commands
CROWD = .5        # what one more train on the track costs the others, as a part of its running costs
FILL = 25         # days in which a longer train must fill
MORE = 1.7        # so many times as long at once, or one wagon more
GOOD = 75         # percent: with a lower rating at a station of the line no train is one too many
LATELY = 365      # days after an extra train in which none is sold
SPARE = 1.25      # fewer trains must be able to carry this much more than there is
FEWER = .5        # smallest part of the trains of a line that longer ones may replace all of them with, at once
DEPOT_ORDER = 1   # every line: load, pass the depot, unload
RAIL, ELECTRIC = 0, 1
GONE = 'moved', 'given up', 'parked'  # lines without trains: their old track simply comes along with the rails it lies on
EDGES = {0: (0, 2), 1: (1, 3), 2: (0, 3), 3: (1, 2), 4: (2, 3), 5: (0, 1)}
SAID = set()        # reasons that are in the log already


# -- memory -----------------------------------------------------------------
def load(): return {'jobs': [], 'groups': {}, 'rules': {}, 'sent': {}, 'refused': {}, 'looked': None, 'real': {}} | (json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {})
def save(memory):
    tmp = STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(memory, indent=1, default=w.plain), encoding='utf-8')
    for i in range(20):  # on Windows a file that is just being read cannot be replaced
        try: tmp.replace(STATE); return
        except PermissionError:
            if i == 19: raise
            time.sleep(.05)
def committed(memory=None): return sum(max(0, j['price'] - j['spent']) for j in (memory or load())['jobs'])
def _save_play(state):
    f = config.DATA / 'play.json'; tmp = f.with_suffix('.tmp'); tmp.write_text(json.dumps(state, indent=1, default=w.plain), encoding='utf-8'); tmp.replace(f)
def park(station): return station.get('service') or station.get('depot')  # a rebuilt loading station has a second depot before its entry, for new trains only
def _plan(line): return json.loads((config.DATA / f"line_{line['id']}.json").read_text(encoding='utf-8'))


# -- what a line earns --------------------------------------------------------
def _shortest(q, plan):
    """The platform length at the shortest end of a line."""
    import strategy
    return strategy.fits(q, plan, strategy.load())
def pulls(e, railtype): return not e['wagon'] and e['power'] and e['speed'] and not e['capacity'] and usable(e, railtype)  # railcars for passengers cost extra to refit
def life(e): return max(5, e['life'] / 365)
def counts(k): return range(min(k, max(2, int(k * FEWER + .999))), k + 1)
def worn(v):
    """Beyond its maximum age, or so unreliable that it keeps breaking down. A young train with a low figure is only due for service."""
    return v['age'] >= v['max_age'] or v.get('reliability', 100) < WORN and v['age'] > v['max_age'] / 2
def usable(e, railtype): return bool(e['railtypes'] & (1 << railtype | (1 if railtype == ELECTRIC else 0)))  # the old trains also run under the wire


def rides(world, cargo, e, wagon, n, distance):
    """(days for a round, days loaded) of a train with n wagons; None when it cannot get up the hills."""
    heads = 2 if e['dual'] else 1; load = wagon['capacity']; weigh = e['weight'] * heads
    full = wagon['weight'] + load * cargo['weight'] / 16 * (world.limits.get('freight_weight', 1) if cargo['freight'] else 1)
    e = dict(e, speed=min(e['speed'], wagon['speed'] or e['speed'])); slope = world.limits['slope']; tonnes = weigh + n * full
    up, flat = economy.speed_on(e, tonnes, min(tonnes, weigh + full), slope), economy.speed_on(e, tonnes, 0, slope)
    if up < min(20, e['speed'] / 3): return None
    tiles = distance * 1.1; there = tiles / (economy.TILES_A_DAY * (.85 * flat + .15 * up) * .9); back = tiles / (economy.TILES_A_DAY * e['speed'] * .9)
    if world.limits['breakdowns']: slow = 1 + (100 - e['reliability']) / 400; there *= slow; back *= slow
    return there + back + 8, there


def takes(world, cargo, e, wagon, n, k, distance):
    """Units a year that k such trains can carry."""
    r = rides(world, cargo, e, wagon, n, distance); return k * n * wagon['capacity'] * 365 / r[0] if r else 0


def yearly(world, cargo, e, wagon, n, k, distance, made, pace=1):
    """(income, running costs) a year of k equal trains on a line, with the same assumptions as economy.offers. pace: how many of the calculated trips they really make."""
    costs = k * (e['running'] + n * wagon['running']); r = rides(world, cargo, e, wagon, n, distance)
    if not r: return 0, costs
    trip, there = r; e = dict(e, speed=min(e['speed'], wagon['speed'] or e['speed'])); away = max(0, trip / k - 4)
    rating = min(.95, max(.25, .75 - .0045 * away) + min(43, max(0, e['speed'] - 85) / 4) / 255)
    carried = min(k * n * wagon['capacity'] * 365 / trip * pace, made * 12 * rating)
    return economy.income(cargo, carried, distance, there + 4), costs


def speeds(world, cargo, e, g, n):
    """Loaded, on the flat and with half of the train on a slope: (km/h, km/h). 0 when the engine cannot get it up at all."""
    own = e['weight'] * (2 if e['dual'] else 1); full = g['weight'] + g['capacity'] * cargo['weight'] / 16 * (world.limits.get('freight_weight', 1) if cargo['freight'] else 1); tonnes = own + n * full
    return economy.speed_on(e, tonnes, 0, world.limits['slope']), economy.speed_on(e, tonnes, own + (n + 1) // 2 * full, world.limits['slope'])


def fills(trains, n0, n, load, a_day, heap, before, after, meets=0):
    """Is a longer train sure enough to do good? In 1951 one steam train with 12 instead of 4 oil wagons brought a rating of 68 down to 35%, where paper
    promised 89 (of 46 such cases 36 became worse, from 64 to 49% on average): it takes months to fill, crawls up the hills and is away all that time. So
    only for a line with more trains, a step at a time, only what fills soon at the rating of today (a_day; None: it does not wait for a full load) or
    from a heap that lies there, and only when the engine is as fast with it. before, after: speeds(). ratings.py asks this too, and knows meets: units that gather until the next train comes. When
    that is more than the longer train takes, it finds its load there and waits for nothing, so then a line with one train may have it as well."""
    there = meets and (load <= .8 * meets or load <= heap)
    return (trains > 1 or there) and (n <= MORE * n0 or n <= n0 + 1) and (a_day is None or load <= FILL * a_day or heap >= 2 * load or there) and after[0] >= .97 * before[0] and after[1] >= .9 * before[1] > 0


def loads(q, stations):
    """[cargo, waiting, rating, ...] at each station where the line loads: between towns that is at both ends."""
    return [g for i in q['stations'][:1 + isinstance(q['src'], str)] for s in stations if s['id'] == i for g in s.get('cargo', ()) if g[0] == q['cargo']]


def tight(q, rows, trains, status):
    """Why none of its trains is one too many, whatever paper says, or None. rows: loads()."""
    if not rows: return 'nothing known about its cargo'
    if (low := min(g[2] for g in rows)) < GOOD: return f'a rating of {low}%'
    if (heap := max(g[1] for g in rows)) >= max((v['room'] for v in trains), default=1): return f'{heap} waiting'
    if status['year'] * 365 + status['month'] * 30 + status['day'] - max([q.get('added', -10 ** 9), *q.get('adds', [])]) < LATELY: return 'a train bought in the last year'
    return None


class Line:
    """A running line with its trains and what it takes to judge them."""
    def __init__(self, world, q, specs, railtype):
        self.q, self.world, self.specs, self.railtype, self.plan = q, world, specs, railtype, _plan(q)
        rest = jams.parked(); self.trains = [v for v in world.trains if runs(v, q) and not v['crashed'] and v['id'] not in rest]  # one without work needs no better engine
        self.cargo = world.cargos[q['cargo']]; self.distance = self.plan['stats']['distance']; self.room = _shortest(q, self.plan) * 16
        rows = loads(q, world.stations); self.tight = tight(q, rows, self.trains, world.status); self.queued = workless.queued(q, world.trains, world.stations)
        lies, self.rating = max((g[1] for g in rows), default=0), min((g[2] or 50 for g in rows), default=50); self.heap = lies; full = max((v['room'] for v in self.trains), default=0)
        self.most = q.get('most', 99)  # ratings.py found that longer trains did harm here
        self.paces, self.short = {}, lies if lies >= 3 * full > 0 else None
        src = next((i for i in world.industries if i['id'] == q['src']), None)
        self.made = next((p[1] for p in src['produces'] if p[0] == q['cargo']), 0) if src else 0
        if isinstance(q['src'], str):  # between towns: both ends load, so every trip is paid twice. Without this the cheapest and fewest trains always won
            self.made = self.plan.get('supply') or 0; self.cargo = self.cargo | {'payment': 2 * self.cargo['payment']}
        if src and src.get('turns'): self.made = usual(src, q['cargo'])  # a factory works in batches: one good month says nothing

    def make(self, v):
        """(engine, wagon, number of wagons) of a train."""
        units = [self.specs[u[0]] for u in v['units']]; cars = [u for u in units if u['wagon']]
        return units[0], cars[0] if cars else None, len(cars)

    @property
    def usual(self):
        kinds = [(e['id'], g['id'] if g else None, n) for e, g, n in map(self.make, self.trains)]; e, g, n = max(set(kinds), key=kinds.count)
        return self.specs[e], self.specs.get(g), n

    def due(self): return [v for v in self.trains if v['age'] >= v['max_age'] - 30 * EARLY - 60]

    def real(self, known=None):
        """What the trains really earned last year against the calculation, so that a wrong guess does not decide. New trains say nothing yet:
        then the last known value counts."""
        s = self.world.status; year = (s['month'] - 1) * 30.4 + s['day']; old = [v for v in self.trains if v['age'] > year + 400]
        e, g, n = self.usual; made, costs = yearly(self.world, self.cargo, e, g, n, len(self.trains), self.distance, self.made)
        if len(old) * 2 < len(self.trains) or made <= 0: return known or .8
        return min(1.2, max(.2, (sum(v['profit_last'] for v in old) / len(old) * len(self.trains) + costs) / made))

    def net(self, e, g, n, real, k=None):
        k = k or len(self.trains); args = self.world, self.cargo, e, g, n, k, self.distance, self.made
        if (p := self.pace(real)) < 1: a, b = yearly(*args, p); return a - b
        a, b = yearly(*args); return a * real - b

    def pace(self, real):
        """1, or less when cargo piles up although the trains should be able to carry it: then they make fewer trips than calculated, and what is short is room."""
        if self.short is None or real >= 1: return 1
        if real not in self.paces:
            args = self.world, self.cargo, *self.usual, len(self.trains), self.distance, self.made; goal = yearly(*args)[0] * real; lo, hi = 0, 1
            for _ in range(20): p = (lo + hi) / 2; lo, hi = (p, hi) if yearly(*args, p)[0] < goal else (lo, p)
            self.paces[real] = max(.2, hi)
        return self.paces[real]

    def change(self, v, e, g, n, rebuild):
        """What it costs to make this train out of that one."""
        _, g1, n1 = self.make(v); swap = 0 if v['engine'] == e['id'] and not rebuild else e['cost']
        return swap + (max(0, n - n1) if g1 is g and not rebuild else max(n, 0 if rebuild else n1)) * g['cost']

    def cars(self, railtype):
        """The best wagon for sale: as World.wagon, but plain rail wagons also run under the wire."""
        c = self.q['cargo']; rows = [e for e in self.world.engines if e['wagon'] and e['capacity'] and usable(e, railtype) and (e['cargo'] == c or e['refit'] >> c & 1)]
        return max(rows, key=lambda e: (e['cargo'] == c, e['capacity'] / e['length'], -e['weight']), default=None)

    @property
    def days(self): return self.distance * 2 / (economy.TILES_A_DAY * self.usual[0]['speed'])  # a round trip: until every train had its turn

    def fresh(self, railtype, real, years=PAYBACK, rebuild=False):
        """The best other train for this line: (extra profit, price, engine, wagon, wagons, trains), or None. rebuild: nothing of the old train can stay."""
        e0, g0, n0 = self.usual
        if g0 is None or not self.trains or not self.made: return None  # without cargo every plan is only cheaper than the last
        now, k0, best = self.net(e0, g0, n0, real), len(self.trains), None; ks = [k0] if rebuild else counts(k0)
        keep = [g0] if usable(g0, railtype) and g0['for_sale'] else []; new = self.cars(railtype)
        for g in keep + ([new] if new and new is not g0 else []):
            for e in self.world.engines:
                if not pulls(e, railtype): continue
                if railtype != self.railtype and usable(e, self.railtype): continue  # that one does not need other rails
                own = e['length'] * (2 if e['dual'] else 1)
                for n in range(n0, min(self.most, int((self.room - own) // g['length'])) + 1):
                    for k in ks:
                        if e['id'] == e0['id'] and g is g0 and n == n0 or not self.grows(e, g, n, k) or not self.enough(e, g, n, k): continue
                        price = self.price(e, g, n, k, rebuild)
                        # What counts is the wear of new against old, and an engine that is due would have to be bought anyway.
                        wear = 0 if e['id'] == e0['id'] else k * e['cost'] / life(e) - (k0 * e0['cost'] / life(e0) if e0['for_sale'] else 0)
                        swaps = sum(v['engine'] != e['id'] or rebuild for v in self.trains) * k / k0
                        gain = self.net(e, g, n, real, k) - now - wear - (price - swaps * e['cost']) / 15
                        value = gain - (price - (len(self.due()) * k / k0 * min(e0['cost'], e['cost']) if e['id'] != e0['id'] and e0['for_sale'] else 0)) / years
                        if value > 0 and (best is None or value > best[0]): best = value, gain, self.price(e, g, n, k0, rebuild), e, g, n, k  # they are all renewed before some are sold
        return best and best[1:]

    def top(self, railtype, real, fewer=True):
        """(what it leaves a year with its price spread over its life, engine, wagon, wagons, trains) of the best trains these platforms can take.
        fewer: longer trains may do the same work with less engines, but never less than half as many at once."""
        e0, g0, n0 = self.usual; k0, best = len(self.trains), None; ks = counts(k0) if fewer else [k0]
        for g in [g for g in {x['id']: x for x in (g0, self.cars(railtype)) if x}.values() if usable(g, railtype) and g['for_sale']]:
            for e in self.world.engines:
                own = e['length'] * (2 if e['dual'] else 1)
                if not pulls(e, railtype): continue
                fit = int((self.room - own) // g['length'])  # another engine may be longer: then a wagon less, for a train that sticks out loads at half the speed
                for n in range(max(1, min(n0, fit)), max(1, fit if fit < n0 else min(self.most, fit), min(n0, fit)) + 1):
                    for k in ks:
                        if not self.grows(e, g, n, k) or not self.enough(e, g, n, k): continue
                        value = self.net(e, g, n, real, k) - k * (e['cost'] / life(e) + n * g['cost'] / 15 + CROWD * e['running'])
                        if best is None or value > best[0]: best = value, e, g, n, k
        return best

    def sticks_out(self):
        """(engine, wagon, wagons that fit) for the trains that are longer than the shortest platform, or None. Half a tile too much doubles the time at the platform, and every train behind waits for it."""
        out = {}
        for v in self.trains:
            e, g, n = self.make(v)
            if g and e['length'] * (2 if e['dual'] else 1) + n * g['length'] > self.room: out.setdefault((e['id'], g['id']), []).append(v)
        if not out: return None
        e, g = map(self.specs.get, max(out, key=lambda k: len(out[k]))); n = int((self.room - e['length'] * (2 if e['dual'] else 1)) // g['length'])
        return (e, g, n, len(out[e['id'], g['id']])) if n > 0 else None

    def grows(self, e, g, n, k):
        """May k trains get this many wagons? See fills()."""
        e0, g0, n0 = self.usual
        if n <= n0: return True
        if k >= len(self.trains) and self.queued: return False  # they wait for cargo already, so more room brings nothing
        waits = not isinstance(self.q['src'], str) or self.q['stations'][0] in self.q.get('waits', [])
        return fills(k, n0, n, n * g['capacity'], self.made * self.rating / 100 / 30.4 if waits else None, self.heap, speeds(self.world, self.cargo, e0, g0, n0), speeds(self.world, self.cargo, e, g, n))

    def enough(self, e, g, n, k):
        """Can k such trains do with fewer what all of them do now, with room to spare? Without it no train waits at the source, its rating falls and with it the cargo."""
        if k >= len(self.trains): return True
        if self.tight or not self.made or economy.cover(takes(self.world, self.cargo, e, g, n, k, self.distance), self.made, 1) < 1: return False
        can = lambda *t: yearly(self.world, self.cargo, *t, self.distance, 10 ** 9)[0]; now = can(*self.usual, len(self.trains))
        return can(e, g, n, k) >= min(now, SPARE * yearly(self.world, self.cargo, e, g, n, k, self.distance, self.made)[0]) if self.short is None else can(e, g, n, k) >= now

    def successor(self, railtype, real):
        """What to put in the place of worn out trains, as fresh()."""
        if not (best := self.top(railtype, real)): return None
        _, e, g, n, k = best; return self.net(e, g, n, real, k) - self.net(*self.usual, real), self.price(e, g, n, len(self.trains)), e, g, n, k

    def along(self, railtype, real):
        """As fresh(), for a line that comes along with the others on its track, also at a loss."""
        if not self.trains or not self.made or not (best := self.top(railtype, real, fewer=False)): return None
        _, e, g, n, k = best; price = self.price(e, g, n, k, True); e0 = self.usual[0]
        wear = k * e['cost'] / life(e) - (k * e0['cost'] / life(e0) if e0['for_sale'] else 0)
        return self.net(e, g, n, real, k) - self.net(*self.usual, real) - wear - (price - k * e['cost']) / 15, price, e, g, n, k

    def price(self, e, g, n, k, rebuild=False):
        """What k such trains cost when the oldest are sold first. Not every train of a line is the same."""
        return sum(self.change(v, e, g, n, rebuild) for v in sorted(self.trains, key=lambda v: v['age'])[:k])


WHOLE = {}  # first station: (tick, all track that hangs together with it has the wire)


def _whole(c, world, starts, types):
    """A line has the wire only when all its track has it. A line that was moved to a main line without it keeps a station with the wire,
    and then the electric trains that were bought for it could not get anywhere."""
    tick, grid, out = world.status['tick'], None, []
    for start, t in zip(starts, types):
        if t and t[0] and t[1] == ELECTRIC:
            k = tuple(start); was = WHOLE.get(k)
            if not was or not 0 <= tick - was[0] < 30 * DAY:
                if grid is None: grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map']))
                was = WHOLE[k] = tick, set(network(c, grid, start).types.values()) <= {ELECTRIC}
            if not was[1]: t = [t[0], RAIL]
        out.append(t)
    return out


def _wire(c, world, state, memory):
    """Electric trains on a line of which only a part has the wire: the rest gets it now, because they stand still until then. True when something was laid."""
    specs = {e['id']: e for e in world.engines}; busy = {i for j in memory['jobs'] for i in j['lines']}; grid, seen_, done = None, set(), False
    needs = lambda e: e and e['railtypes'] & 1 << ELECTRIC and not e['railtypes'] & 1 << RAIL
    for q in state['lines']:
        if q['state'] != 'running' or not q.get('stations') or q['id'] in busy or not (config.DATA / f"line_{q['id']}.json").exists(): continue
        if not any(runs(v, q) and needs(specs.get(v['engine'])) for v in world.trains): continue
        start = tuple(_plan(q)['stations'][0]['tile'])
        if start in seen_: continue
        if grid is None: grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map']))
        net = network(c, grid, start); seen_ |= set(net.tiles)
        if set(net.types.values()) != {RAIL, ELECTRIC}: continue
        if why := hindrance(world, net, [], ELECTRIC, state): w.log(f"renewal: {q['a']} - {q['b']} has electric trains and track without the wire, but {why}"); continue
        each = piece_price(c, net, ELECTRIC, {tuple(v['tile']) for v in world.trains}); price = (each or 0) * net.pieces(ELECTRIC) * 1.05
        if each is None or price > world.status['money'] - world.reserve: w.log(f"renewal: {q['a']} - {q['b']} has electric trains and track without the wire; that costs about {price:,.0f}, more than there is to spend"); continue
        b = _crew(c, price * 1.5, world.reserve); b.job, b.memory = {'spent': 0}, memory
        _convert(c, b, net, list(net.tiles), ELECTRIC); WHOLE.clear(); done = True
        w.log(f"renewal: {q['a']} - {q['b']} had electric trains and track without the wire: the rest of the track has it now, for {b.spent:,.0f}")
    return done


def look(c, world, state):
    """All running lines with trains that can be judged."""
    qs = [q for q in state['lines'] if q['state'] == 'running' and q.get('stations') and (config.DATA / f"line_{q['id']}.json").exists()]
    if not qs: return []
    if any('units' not in v for v in world.trains): raise Halt('refused', 'the bot client is too old to see what a train is made of: build it again')
    specs = {e['id']: e for e in c.call('engines', all=True)['engines']}
    types = c.call('railtypes', list=[q_plan['stations'][0]['tile'] for q_plan in map(_plan, qs)])['types']
    types = _whole(c, world, [_plan(q)['stations'][0]['tile'] for q in qs], types)
    found = [Line(world, q, specs, t[1]) for q, t in zip(qs, types) if t and t[0] and q['cargo'] in world.cargos]
    if any(isinstance(a.q['src'], str) for a in found):  # what the towns really gave says more than the guess from the year the line was built
        import ratings
        near = {}
        for s in ratings.sources(c, world, state):
            if s.made: near.setdefault(s.line['id'], []).append(s.made)
        for a in found:
            if isinstance(a.q['src'], str) and a.q['id'] in near: a.made = sum(near[a.q['id']]) / len(near[a.q['id']])
    long = {}  # the platforms at both ends count: a hooked line ends at the station of another line
    for q in qs:
        for i, p in zip(q['stations'], _plan(q)['stations'][:1 if q.get('hook') else 2]): long[i] = min(long.get(i, 99), p['length'])
    for a in found: a.room = 16 * min(long.get(i, 99) for i in [a.q['stations'][0], *a.q['stations']])
    return [a for a in found if a.trains and a.usual[1]]


# -- choosing -----------------------------------------------------------------
def options(c, state, years=PAYBACK):
    """Better trains and other rails that pay back within so many years. Also what is too expensive now, so that the caller can save for it.
    A company with idle cash and nothing else to build can ask again with more years: trains last fifteen to twenty."""
    world, memory = World(c), load(); busy = {i for j in memory['jobs'] for i in j['lines']}; out, wanted = [], []
    import strategy
    swims = strategy.swims(world); lines = look(c, world, state); types = [t for t in range(64) if world.status['railtypes'] >> t & 1]
    for a in lines:
        i = str(a.q['id']); real = memory['real'][i] = a.real(memory['real'].get(i))
        if a.q['id'] in busy or a.q.get('trouble'): continue
        if long := a.sticks_out():
            e, g, n, k = long; other = sorted({v['engine'] for v in a.trains} - {e['id']})
            out.append(Option('better trains', f"{a.q['a']} - {a.q['b']}: {k} x {e['name']} stick out of the platform and load slowly, so they get {n} {g['name']}", 1, 1, 0,
                              data={'kind': 'trains', 'lines': [a.q['id']], 'todo': {i: {'engine': e['id'], 'wagon': g['id'], 'wagons': n, 'keep': other, 'most': True}}}, must=True)); continue
        best, e0, n0 = a.fresh(a.railtype, real, years), a.usual[0], a.usual[2]; old = sum(map(worn, a.trains))
        if old and swims and (new := best or a.successor(a.railtype, real)) and any(worn(v) and v['engine'] != new[2]['id'] for v in a.trains):  # one that keeps its type is renewed by the game itself
            gain, price, e, g, n, k = new; keep = []
            if not best:  # nothing earns more, so the good trains among them stay as they are
                bad = {v['engine'] for v in a.trains if worn(v)}; keep = sorted({v['engine'] for v in a.trains if a.specs[v['engine']]['for_sale']} - bad); k = len(a.trains) if keep else k
                price = sum(a.change(v, e, g, n, False) for v in a.trains if v['engine'] not in keep)
            out.append(Option('better trains', f"{a.q['a']} - {a.q['b']}: {old} of {len(a.trains)} trains are worn out. {k if not keep else 'New'} x {e['name']} with {n} {g['name']} instead of {e0['name']} with {n0}", price, gain, a.days,
                              data={'kind': 'trains', 'lines': [a.q['id']], 'todo': {i: {'engine': e['id'], 'wagon': g['id'], 'wagons': n, 'keep': keep, 'trains': k}}}, must=True))
        elif best:
            gain, price, e, g, n, k = best
            out.append(Option('better trains', f"{a.q['a']} - {a.q['b']}: {k} x {e['name']} with {n} {g['name']} instead of {len(a.trains)} x {e0['name']} with {n0}", price, gain, a.days,
                              data={'kind': 'trains', 'lines': [a.q['id']], 'todo': {i: {'engine': e['id'], 'wagon': g['id'], 'wagons': n, 'trains': k}}}))
        wanted += [(a, t, real) for t in types if t not in (a.railtype, RAIL) and (t == ELECTRIC or t == best_rail(world, types)) and (t == ELECTRIC) <= (a.railtype == RAIL) and (t != ELECTRIC or config.ELECTRIC)]
    save(memory); wired = rails(c, world, lines, wanted, busy, memory['real'], years, state, memory['refused'], {o.data['lines'][0]: o for o in out})
    under = {i for o in wired if o.data['railtype'] == ELECTRIC for i in o.data['lines']}  # these get their new trains together with the wire
    return [o for o in out if o.data['lines'][0] not in under] + wired


def best_rail(world, types):
    """The rails with the fastest engine on sale. All trains stand still for monorail and maglev, so a line goes there once, and never back."""
    return max((t for t in types if world.locomotives(t)), key=lambda t: max(e['speed'] for e in world.locomotives(t)), default=RAIL)


def heir(a, real):
    """The engine to follow one that is no longer sold: money must be spent anyway, so whatever leaves most a year after its price, spread over its life."""
    _, g0, n0 = a.usual; k = len(a.trains)
    fits = [e for e in a.world.engines if pulls(e, a.railtype) and e['length'] * (2 if e['dual'] else 1) + n0 * g0['length'] <= a.room]
    return max(fits, key=lambda e: a.net(e, g0, n0, real) - k * e['cost'] / life(e), default=None)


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
    def crosses(x, y): return kind[y, x] == builder.TILE_ROAD and m5[y, x] >> 6 == 1  # a town may lay a road over our track; it stays our track
    def ours(x, y): return (kind[y, x] in (builder.TILE_RAIL, builder.TILE_STATION, builder.TILE_BRIDGE) or crosses(x, y)) and grid['m1'][y, x] & 31 == me
    def far(x, y, d):  # the other end of a bridge or tunnel, and the tiles in between
        bridge = m5[y, x] & 128; i, j, n = x + DIRS[d][0], y + DIRS[d][1], 0
        while at(i, j):
            if kind[j, i] == builder.TILE_BRIDGE and m5[j, i] & 128 == bridge and m5[j, i] & 3 == (d + 2) % 4 and (bridge or z[j, i] == z[y, x]): return (i, j), n
            i += DIRS[d][0]; j += DIRS[d][1]; n += 1
    def shape(x, y):
        """(kind, pieces, edges, other end)"""
        k, m = kind[y, x], int(m5[y, x])
        if k == builder.TILE_ROAD: return 'crossing', 1, EDGES[1 - (m & 1)], None  # the rails run across the road
        if k == builder.TILE_STATION: return 'station', 1, EDGES[m & 1], None
        if k == builder.TILE_BRIDGE:
            if m >> 2 & 3: return None
            end = far(x, y, m & 3); return end and ('bridge', (end[1] + 2) / 2, ((m & 3) + 2 & 3,), end[0])
        if m >> 6 == 3: return 'depot', 1, (m & 3,), None
        bits = [t for t in range(6) if m >> t & 1]; return 'track', len(bits), {e for t in bits for e in EDGES[t]}, None
    seen, todo = {}, [tuple(start)]
    while todo:
        t = todo.pop()
        if t in seen or not at(*t) or not ours(*t) or not (q := shape(*t)): continue
        seen[t] = q[:2]
        if q[3]: todo.append(q[3])
        for d in q[2]:
            n = t[0] + DIRS[d][0], t[1] + DIRS[d][1]
            if not at(*n): continue
            if ours(*n) and (s := shape(*n)) and (d + 2) % 4 in s[2]: todo.append(n)
    tiles = sorted(seen); types = {}
    for i in range(0, len(tiles), 4000):
        for t, r in zip(tiles[i:i + 4000], c.call('railtypes', list=[list(t) for t in tiles[i:i + 4000]])['types']):
            if r and r[0]: types[t] = r[1]
    seen = {t: q for t, q in seen.items() if t in types}  # a station tile without rail, or not ours
    inside = lambda s: any((x, y) in seen for a, b, w_, h_ in ((*s['tile'], s['w'], s['h']), *s.get('parts', [])) for x in range(a, a + w_) for y in range(b, b + h_))
    return Net(seen, types, [s['id'] for s in c.stations() if inside(s)], any(q[0] == 'crossing' for q in seen.values()))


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


CHEAP = .01  # of the idle money: for so little a line gets the best rails also when it hardly earns more by it, for old types disappear from the shop one by one


def rails(c, world, lines, wanted, busy, known, years, state, refused, plain=()):
    """Whole networks that would earn more on other rails. plain: {line: what better trains on the old rails would do}. The wire must beat that,
    with every price spread over fifteen years, else a network would be converted for what the next diesel does as well.
    With far more money than can be used, monorail and maglev need no quick payback: a network goes there when all its lines together still gain by it
    after wear and a fifteenth of the price a year. Faster trains also keep the ratings up."""
    import strategy
    good = {}; rich = strategy.swims(world) or strategy.flush(world); long = lambda t: 10 ** 9 if rich and t != ELECTRIC else years
    for a, t, real in wanted:  # cheap test first: would better trains alone pay, without the track?
        best = a.fresh(t, real, long(t), rebuild=t != ELECTRIC)
        if not best and rich and t != ELECTRIC: best = a.along(t, real)  # nobody keeps old rails when the new ones cost next to nothing
        if best: good.setdefault(a.q['id'], {})[t] = a, best, real
    if not good: return []
    grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); out, done = [], set()
    for a in lines:
        if a.q['id'] not in good or a.q['id'] in done: continue
        net = network(c, grid, a.plan['stations'][0]['tile']); mine = [b for b in lines if set(b.q['stations']) & set(net.stations)]; done |= {b.q['id'] for b in mine}
        if {b.q['id'] for b in mine} & busy or any(world.status['tick'] - refused.get(str(b.q['id']), -10 ** 9) < 2 * 365 * DAY for b in mine): continue  # called off not long ago
        for t in {t for b in mine for t in good.get(b.q['id'], ())}:
            if why := hindrance(world, net, mine, t, state):
                text = f"renewal: {a.q['a']} - {a.q['b']} cannot go to rail type {t}: {why}"
                if text not in SAID: SAID.add(text); w.log(text)
                continue
            each = piece_price(c, net, t, {tuple(v['tile']) for v in world.trains})
            if each is None: continue
            track = each * net.pieces(t) * 1.05; gain, price, todo, idle, names = 0, track, {}, 0, []
            for b in mine:
                real = b.real(known.get(str(b.q['id']))); best = b.fresh(t, real, long(t), rebuild=t != ELECTRIC)
                if not best and t != ELECTRIC and rich: best = b.along(t, real)
                if not best and t != ELECTRIC: break  # this line would have to come along at a loss
                if not best and t == ELECTRIC and b.q['id'] in plain: best = b.successor(t, real)  # worn out anyway
                if best: gain += best[0]; price += best[1]; todo[str(b.q['id'])] = {'engine': best[2]['id'], 'wagon': best[3]['id'], 'wagons': best[4], 'trains': best[5]}; names.append(best[2]['name'])
                if t != ELECTRIC: idle += max(0, b.net(*b.usual, real)) * (3 * b.days + 30) / 365  # measured: until the last train is in
            else:
                rest = [plain[b.q['id']] for b in mine if b.q['id'] in plain] if t == ELECTRIC else []
                if (gain > (track + idle) / 15 or price + idle < world.spendable * CHEAP) if rich and t != ELECTRIC else gain > (price + idle) / years and gain - price / 15 > sum(o.gain - o.price / 15 for o in rest):
                    out.append(Option('better rails', f"{a.q['a']} - {a.q['b']}: rail type {t} instead of {a.railtype} for {len(mine)} lines with {', '.join(sorted(set(names)))}; track {track:,.0f}, "
                                      f"about {idle:,.0f} missed while the trains stand still", price, gain, idle / max(gain, 1) * 365 if gain > 0 else 365, data={'kind': 'rail', 'railtype': t, 'lines': [b.q['id'] for b in mine], 'todo': todo}, must=any(o.must for o in rest) or rich and t != ELECTRIC and gain <= 0))
    return out


def hindrance(world, net, mine, target, state):
    """Why these rails cannot be converted, or None. mine: the lines on them that would be converted together."""
    known = [b.q['stations'] for b in mine]; ids = {b.q['id'] for b in mine}
    ended = {q.get('hook') for q in state['lines'] if q['state'] in GONE}; merges = [S for S in _merges() if S.get('id') not in ended]  # nobody goes on with the branch of a line that is given up
    if any('job' in n for i, n in stations.notes().items() if int(i) in net.stations): return 'a station on them is being rebuilt'
    if target == ELECTRIC:  # every train runs on under the wire, so only work that is going on right now stands in the way
        if any(S['state'] in ('linking', 'switching', 'returning', 'building') and _touches(S, net) for S in merges): return 'a branch on them is being built'
        return next((f"{q['a']} - {q['b']} is on them too and is being built" for q in state['lines'] if q['state'] == 'building' and any(tuple(p['tile']) in net.tiles for p in _tracks(q))), None)
    if any(v['stops'] not in known for v in world.trains if set(v['stops']) & set(net.stations) or tuple(v['tile']) in net.tiles): return 'other trains use them too'
    for q in state['lines']:  # one that is not finished, has trouble or has no trains yet would be left behind on the old rails
        if q['id'] not in ids and q['state'] not in GONE and (set(q.get('stations') or ()) & set(net.stations) or any(tuple(p['tile']) in net.tiles for p in _tracks(q))): return f"{q['a']} - {q['b']} is on them too and is not running"
    if any(b.q.get('trouble') for b in mine): return 'one of the lines on them has trouble'
    if any(S['state'] not in ('planned', 'dropped', 'on_trunk', 'back') and _touches(S, net) for S in merges): return 'a branch on them is not finished'
    if any(v.get('orders', 3) != 3 for b in mine for v in b.trains): return 'not every train passes a depot by its orders'
    parks = {b.q['id']: tuple(park(b.plan['stations'][0])) for b in mine}
    if not set(parks.values()) <= set(net.depots): return 'a depot is missing'
    if not turns([b.q for b in mine], parks, net.depots, world.stations): return 'not every line has a depot at its destination for the new trains'


def _tracks(q):
    f = config.DATA / f"line_{q['id']}.json"; return json.loads(f.read_text(encoding='utf-8'))['stations'] if f.exists() else []
def _merges(): return merge.State.all() if merge.FOLDER.exists() else []
def _touches(S, net): return any(tuple(t) in net.tiles for t in S.get('route', ()))


def turns(qs, parks, depots, stations):
    """[(line, the depot where its new trains start)] in the order to do them, or None when that is impossible. New trains start beside the
    destination, from where every train finds its way. When that depot holds the old trains of another line, the other line goes first."""
    at = {s['id']: s for s in stations}; start = {}
    for q in qs:
        s = at.get(q['stations'][1]); (x, y), far = s['tile'] if s else (0, 0), {}
        if not s: return None
        for d in depots: far[d] = max(x - d[0], 0, d[0] - x - s['w'] + 1) + max(y - d[1], 0, d[1] - y - s['h'] + 1)
        start[q['id']] = sorted((d for d in far if far[d] <= 12), key=far.get)  # all that will do: the nearest may hold trains that wait for this line
        if not start[q['id']]: return None
    left, out = list(qs), []
    while left:
        held = {parks[o['id']] for o in left}; q, d = next(((q, d) for q in left for d in start[q['id']] if d not in held), (None, None))
        if not q: return None
        out.append((q, d)); left.remove(q)
    return out


# -- doing --------------------------------------------------------------------
def do(c, option, state):
    """Write the work down and begin. Halt when it cannot begin; then nothing was changed."""
    memory, world = load(), World(c); d = option.data; _crew(c, 0, world.reserve)._guard()
    if set(d['lines']) & {i for j in memory['jobs'] for i in j['lines']}: raise Halt('refused', 'this line is being renewed already')
    if world.money - world.reserve - committed(memory) < option.price: raise Halt('budget', 'not enough money for all of it, so nothing is done')
    job = d | {'price': round(option.price), 'spent': 0, 'from': world.status['tick'], 'count': {}, 'text': option.text}
    memory['jobs'].append(job); save(memory)
    w.log('renewal:', option.text, f'- price about {option.price:,.0f}' + (f', extra profit about {option.gain:,.0f} a year' if option.gain else ''))
    _work(c, job, memory, state, world.reserve)


def new_rails(): return any(j['kind'] == 'rail' for j in load()['jobs'])


def step(c, state):
    """Go on with open work. Once a game month also see to engines that are no longer sold. True when something was changed."""
    if config.STOP.exists() or (s := c.status()).get('paused'): return False
    memory = load(); now = [s['year'], s['month']]; clean = lambda m: json.dumps({k: v for k, v in m.items() if k not in ('looked', 'real')}); before = clean(memory)
    for job in list(memory['jobs']): _work(c, job, memory, state, World(c).reserve)
    done = _forgotten(c, memory) | _scrap(c, state)
    if memory['looked'] != now:
        world = World(c); done |= _set_up(c, s, world) | _wire(c, world, state, memory); _heirs(c, world, state, memory); memory['looked'] = now; save(memory)
    return done or clean(load()) != before


MOST_MONEY = 2_000_000   # the highest amount the game accepts for engine_renew_money


def _set_up(c, s, world):
    """The automatic renewal of the game, with our reserve as the money it must leave. True when something had to be set."""
    r, b, done = s['renew'], _crew(c, 0, 0), False
    for what, value in (('engine_renew_money', min(int(world.reserve), MOST_MONEY)), ('engine_renew_months', -EARLY), ('engine_renew', 1)):
        if abs(int(r[what]) - value) <= (.3 * value if what == 'engine_renew_money' else 0): continue  # the reserve grows with the company
        _post(b, 'renew', what=what, value=value); done = True; w.log('renewal: the game setting', what, 'is now', f'{value:,}')
    return done


def _heirs(c, world, state, memory):
    """A type that is no longer sold cannot be renewed: then a rule names the engine that follows it when a train gets old."""
    busy = {i for j in memory['jobs'] for i in j['lines']}; b = _crew(c, 0, 0)
    for a in look(c, world, state):
        i = str(a.q['id']); old = {v['engine'] for v in a.trains if not a.specs[v['engine']]['for_sale']}
        if a.q['id'] in busy: continue
        rules = {}
        if old and (e := heir(a, memory['real'].get(i, .8))):
            rules = {str(o): e['id'] for o in old}
            if a.q['train']['engine'] in old: _note(c, a.q, (e['id'], a.q['train']['wagon'], a.q['train']['wagons']), state)  # further trains are bought from this
        if rules != {o: r[0] for o, r in memory['rules'].get(i, {}).items()}:
            _rules(c, b, a.q, {o: [n, True] for o, n in rules.items()}, memory)
            for o, n in rules.items(): w.log(f"renewal: {a.q['a']} - {a.q['b']}: {a.specs[int(o)]['name']} is no longer sold, {a.specs[n]['name']} follows it at its maximum age")


def _rules(c, b, q, rules, memory):
    """Exactly these rules {old: [new, only when old]} for the trains of one line, which get a group of their own."""
    i = str(q['id']); have = memory['rules'].get(i, {}); mine = _fleet(c, q)
    if rules:
        strangers = [v for v in mine if v['group'] != memory['groups'].get(i)]
        if strangers and i in memory['groups'] and not c.cmd('group', {'vehicle': strangers[0]['id'], 'group': memory['groups'][i]}).get('ok'): del memory['groups'][i]
        for v in strangers:
            if i in memory['groups']: _post(b, 'group', vehicle=v['id'], group=memory['groups'][i]); continue
            _post(b, 'group', vehicle=v['id']); u = b._wait(lambda: (u := b._vehicle(v['id'])) and u['group'] != v['group'] and u)
            if not u: raise Halt('uncertain', 'the train did not get into a new group')
            memory['groups'][i] = u['group']; have = {}; save(memory)
    if rules == have: return
    for o in set(have) - set(rules): b._post({'name': 'replace_engine', 'args': {'group': memory['groups'][i], 'old': int(o)}})
    for o, (n, late) in rules.items():
        if have.get(o) != [n, late]: _post(b, 'replace_engine', group=memory['groups'][i], old=int(o), new=n, when_old=late)
    memory['rules'][i] = rules; save(memory)


def _fleet(c, q): return [v for v in c.vehicles() if v['primary'] and runs(v, q) and not v['crashed']]


def _forgotten(c, memory):
    """The safety net: a train that we stopped and nobody works on any more drives again. True when there was one."""
    held = {i for j in memory['jobs'] if j['kind'] == 'front' or j['kind'] == 'rail' and j.get('stage') != 'engines' for i in j['lines']}; done = False
    if not memory['sent']: return False
    tick, vs = c.status()['tick'], [v for v in c.vehicles() if v['primary']]; _follow(vs, memory)
    for i, r in list(memory['sent'].items()):
        v = next((v for v in vs if str(v['id']) == i), None)
        if r['line'] in held: continue
        if not v: del memory['sent'][i]; continue
        if v['stopped'] and v['in_depot']:
            if tick - r.setdefault('arrived', tick) <= PATIENCE * DAY: continue
            _go(_crew(c, 0, 0), v['id'], memory); done = True; w.log('renewal WARNING: train', i, 'stood in a depot for more than', PATIENCE, 'days and is started again')
        elif v['to_depot'] or tick - r['since'] <= PATIENCE * DAY: continue  # still on its way: it cannot be called back, only awaited
        memory['sent'].pop(i, None)
    save(memory); return done


def _scrap(c, state):
    """Sell worn out trains that rest in a depot because their line has too little cargo or has moved: they never drive again. True when there was one."""
    m = jams.load(); rest = {**m.get('parked', {}), **m.get('held', {})}; b, done = None, []
    gone = [q['stations'] for q in state['lines'] if q['state'] == 'moved' and q.get('stations')]; mine = [q['stations'] for q in state['lines'] if q.get('stations')]
    for v in c.vehicles():
        if not (v['primary'] and v['stopped'] and v['in_depot'] and v['stops'] in mine and worn(v)) or str(v['id']) not in rest and v['stops'] not in gone: continue
        b = b or _crew(c, 0, 0); _post(b, 'sell', vehicle=v['id'])
        if not b._wait(lambda: b._vehicle(v['id']) is None): raise Halt('uncertain', 'an old train was sold but is still there')
        done.append(v['id'])
    if done:
        m = jams.load()
        for k in ('parked', 'held'):
            if k in m: m[k] = {i: p for i, p in m[k].items() if int(i) not in done}
        jams.save(m); w.log('renewal:', len(done), 'worn out trains that rested in a depot without work are sold:', ', '.join(map(str, done)))
    return bool(done)


def _follow(vs, memory):
    """The game gives a train a new number when it renews the engine. A train stopped in a depot that was not there when we sent another one is that one."""
    ids, rest = {str(v['id']) for v in vs}, jams.parked()
    for i in [i for i in memory['sent'] if i not in ids]:
        r = memory['sent'][i]; n = next((v for v in vs if v['stopped'] and v['in_depot'] and v['stops'] == r['stops'] and str(v['id']) not in memory['sent'] and v['id'] not in r['ids'] and v['id'] not in rest), None)
        if n: del memory['sent'][i]; memory['sent'][str(n['id'])] = r


def _crew(c, budget, reserve): return Purse(c, int(budget), company=config.COMPANY, server=config.SERVER, live=True, dry_run=False, reserve=reserve,
                                                      log_file=config.DATA / f'build_log_{config.PORT}.jsonl', stop_file=config.STOP)


class Purse(builder.Builder):
    """Our builder; what it spends is written down with the job at once, so an interruption loses nothing."""
    paid, job, memory = 0, None, None
    @property
    def spent(self): return self.paid
    @spent.setter
    def spent(self, value):
        if self.job is not None: self.job['spent'] += value - self.paid; save(self.memory)
        self.paid = value


def _work(c, job, memory, state, reserve):
    """As much of a job as can be done now. A job never leaves a train waiting for money in a depot."""
    left = job['price'] * 1.25 + 5_000 - job['spent']
    if left < 0 and job['kind'] == 'trains': job['from'] = -10 ** 9; left = 0  # it became dearer than planned: what is replaced stays, and the rules for the game are taken back
    if job['kind'] == 'rail' and job.get('stage'): left = max(left, c.status()['money'] - reserve)  # once begun it must end, whatever prices have become: the trains wait in the depots
    b = _crew(c, left, reserve); b.job, b.memory = job, memory
    import front
    try: status = {'trains': _trains, 'rail': _rail, 'front': front.work}[job['kind']](c, b, job, memory, state)
    except Halt as h:
        status = h.status
        if job.get('last') != h.reason: job['last'] = h.reason; w.log('renewal halted:', status, h.reason)
        if off(h, c): save(memory); raise
        if status == 'failed' and job['kind'] == 'trains': job['tries'] = job.get('tries', 0) + 1
    if status in ('done', 'given up'):
        memory['jobs'].remove(job); w.log('renewal', status + ':', job['text'], '- spent', f"{job['spent']:,}, old engines brought in about {job.get('sold', 0):,}")
    save(memory)


def _wish(t): return t['engine'], t['wagon'], t['wagons']


def _kinds(c): return {e['id']: e for e in c.call('engines', all=True)['engines']}
def _cars(v, kinds): return [u[0] for u in v['units'] if kinds[u[0]]['wagon']]
def _right(v, wish, kinds): return v['engine'] == wish[0] and set(_cars(v, kinds)) <= {wish[1]}  # the right types
def _is(v, wish, kinds, most=False): return _right(v, wish, kinds) and (len(_cars(v, kinds)) == wish[2] if most else len(_cars(v, kinds)) >= wish[2])


def _passes_depot(v, plan, town=False):
    """Is this the moment to send the train in? The depots lie beside the way out of a station: a train that is just leaving loses nothing,
    any other one would have to make a whole round. Between towns a train stops so short that it is seldom seen leaving, so there loading is enough, whatever it has."""
    for i, s in enumerate(plan['stations']):
        if not park(s) or v['stops'][i] != v['last_station'] or i and s['tile'] == plan['stations'][0]['tile']: continue
        if v['loading']: return i == 0 and (town or v['load'] >= .5 * v['room'] > 0)
        (dx, dy), (x, y), (u, t) = DIRS[s['exit']], v['tile'], park(s); ahead = (u - x) * dx + (t - y) * dy; side = abs((u - x) * dy) + abs((t - y) * dx)
        if 1 <= ahead <= s['length'] + 5 and side <= 3: return True
    return False


def _send(b, v, line, memory, tick):
    """Order a train to stop in the nearest depot. Written down first, so it is never forgotten there."""
    memory['sent'][str(v['id'])] = {'line': line, 'since': tick, 'stops': v['stops'], 'ids': [u['id'] for u in b.c.vehicles()]}; save(memory)
    if b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}}).get('ok'): return True
    del memory['sent'][str(v['id'])]; save(memory); return False


def _go(b, vid, memory):
    """Start a train that we stopped. One that was called in while loading still has that station as its order: it would wait beside the station for
    a free platform behind all other trains, for years on a busy line. So it goes on to the other end with what it has."""
    v = b._vehicle(vid)
    if v and not v['in_depot']: b._start(vid)
    elif v and not routes.wake(b.c, b, v, DEPOT_ORDER + 1 if v['order'] == 0 and v['load'] > 0 else None):
        jams.strand(v, memory['sent'].get(str(vid), {}).get('line'), b.c.status()['tick']); w.log('renewal WARNING: train', vid, 'cannot reach any station of its line from the depot at', tuple(v['tile']), 'and stays there')
    memory['sent'].pop(str(vid), None); save(memory)


def _post(b, name, **args):
    r = b._post({'name': name, 'args': args})
    if not r.get('ok'): raise Halt('failed', f"{name}: {r.get('error')}")
    return r


def _hang(c, b, vid, wagon, cargo):
    """Buy one wagon and hang it behind the train."""
    v = b._vehicle(vid); depot, parts = v['tile'], v['parts']
    def loose(): return next((q['id'] for q in c.vehicles() if not q['primary'] and q['tile'] == depot and q['engine'] == wagon), None)
    e = next(e for e in c.engines() if e['id'] == wagon)
    wid = loose()
    if wid is None: wid = b._buy({'name': 'buy', 'args': {'tile': depot, 'engine': wagon} | ({'cargo': cargo} if e['cargo'] != cargo else {})}, loose)
    b._buy({'name': 'attach', 'args': {'vehicle': wid, 'to': vid}}, lambda: (u := b._vehicle(vid)) and u['parts'] > parts)


def _trains(c, b, job, memory, state):
    """Better trains on one line, or on every line under a new wire: first the game swaps the types, then we add the wagons that are missing."""
    kinds, tick, open_, left = _kinds(c), c.status()['tick'], False, []; over = tick - job['from'] > 3 * 365 * DAY or job.get('tries', 0) > 3
    if job['kind'] == 'trains' and any(str(q['id']) in job['todo'] and q.get('trouble') and q.get('refused') for q in state['lines']): over = True  # nobody takes their cargo, so they never come empty past the depot
    for q in state['lines']:
        i = str(q['id'])
        if i not in job['todo']: continue
        wish = _wish(job['todo'][i]); rest = jams.parked(); mine = [v for v in _fleet(c, q) if v['id'] not in rest and v['engine'] not in job['todo'][i].get('keep', ())]; job['count'].setdefault(i, len(mine)); wrong = [v for v in mine if not _right(v, wish, kinds)]
        price = lambda v: (v['engine'] != wish[0]) * kinds[wish[0]]['cost'] + sum(u != wish[1] for u in _cars(v, kinds)) * kinds[wish[1]]['cost']
        was = job.setdefault('old', {}).get(i, {}); now = {str(v['id']): [price(v), v['value'] if v['engine'] != wish[0] else 0] for v in wrong}
        for k in was.keys() - now.keys(): job['spent'] += was[k][0]; job['sold'] = job.get('sold', 0) + was[k][1]; w.log(f"renewal: {q['a']} - {q['b']}: train {k} is replaced, {len(wrong)} to go")
        job['old'][i] = now; save(memory)
        if not wrong and _wish(q['train']) != wish: _note(c, q, wish, state)  # also when some stay shorter: the next train is of the new kind
        if over: _rules(c, b, q, {}, memory); left.extend(wrong); continue
        if wrong:
            short = {o: j for v in wrong for o, j in [(v['engine'], wish[0]), *((u, wish[1]) for u in _cars(v, kinds))] if o != j}
            _rules(c, b, q, {str(o): [j, False] for o, j in short.items()}, memory); open_ = True; continue
        _rules(c, b, q, {}, memory)
        if job['kind'] == 'trains' or job['railtype'] == ELECTRIC:
            if _surplus(c, b, q, mine, [v for v in mine if _is(v, wish, kinds)], job, memory, tick): open_ = True; continue
        if not all(_is(v, wish, kinds, job['todo'][i].get('most')) for v in mine): open_ = True; _lengthen(c, b, q, wish, kinds, mine, job, memory, tick)
    if over: return 'given up' if left else 'done'
    return 'busy' if open_ else 'done'


def _surplus(c, b, q, mine, ready, job, memory, tick):
    """Longer trains need fewer engines. Only when enough of them are ready the others are sold, short ones first, when they are empty: sold any sooner, the line
    carried less for years. True while there are any left; after a year it is left at that.
    Trains bought since the work began stay on top of the goal: the growth loop had a reason for those."""
    i = str(q['id']); t = job['todo'][i]; gone = job.setdefault('gone', {}); sent = memory['sent']
    more = max(0, len(mine) - job['count'].get(i, len(mine)) + gone.get(i, 0)) if 'trains' in t else 0; goal = t.get('trains', len(mine)) + more; over = len(mine) - goal
    if over <= 0 or len(ready) < goal: return False
    if why := tight(q, loads(q, c.stations()), mine, c.status()):  # looked at again now: the plan may be years old
        kind = why.strip('0123456789% ')
        if t.get('kept') != kind: t['kept'] = kind; w.log(f"renewal: {q['a']} - {q['b']}: {over} trains too many on paper, but there is {why}, so none is sold")
        _follow(mine, memory); held = [v for v in ready if str(v['id']) in sent]
        for v in held:
            if v['stopped'] and v['in_depot']: _go(b, v['id'], memory)
        return bool(held) and len(ready) == len(mine)  # one may still be on its way to the depot
    since = t.setdefault('ready', tick)
    if tick - since > 365 * DAY:
        t['trains'] = len(mine) - more; save(memory); w.log(f"renewal: {q['a']} - {q['b']}: {over} trains too many could not be sold within a year, so they stay"); return False
    _follow(mine, memory)
    done = {v['id'] for v in ready}
    for v in sorted([v for v in mine if v['stopped'] and v['in_depot'] and str(v['id']) in sent], key=lambda v: v['id'] in done):
        if over <= 0 or v['id'] in done and len(mine) - len(done) >= over: _go(b, v['id'], memory); continue
        _post(b, 'sell', vehicle=v['id']); sent.pop(str(v['id']), None); over -= 1; gone[i] = gone.get(i, 0) + 1; job['sold'] = job.get('sold', 0) + v['value']; save(memory)
        if not b._wait(lambda: b._vehicle(v['id']) is None): raise Halt('uncertain', 'a train was sold but is still there')
        w.log(f"renewal: {q['a']} - {q['b']}: train {v['id']} is sold, {goal} longer ones do the work of {job['count'][i] + more}")
    if over <= 0: return False
    free = min(over, max(1, len(mine) // 3)) - sum(r['line'] == q['id'] for r in sent.values()); plan = _plan(q)
    for v in sorted(mine, key=lambda v: (v['id'] in done, not _passes_depot(v, plan), -v['age'])):  # it does not come back, so the way to the depot may be a long one
        if free <= 0: break
        if str(v['id']) not in sent and not v['stopped'] and (not v['load'] or tick - since > 60 * DAY) and not v['loading'] and routes.fit(c, v): free -= _send(b, v, q['id'], memory, tick)
    return True


def _lengthen(c, b, q, wish, kinds, mine, job, memory, tick):
    """Hang the missing wagons behind trains that stand in a depot, and call the next ones in."""
    rest = jams.parked(); _follow(mine, memory); sent = memory['sent']; plan = _plan(q); most = job['todo'][str(q['id'])].get('most')
    for v in mine:
        if str(v['id']) not in sent or not (v['stopped'] and v['in_depot']): continue
        try:
            if most and len(_cars(v, kinds)) > wish[2]: _post(b, 'shorten', vehicle=v['id'], keep=wish[2]); b._wait(lambda: len(_cars(b._vehicle(v['id']), kinds)) == wish[2])
            while len(_cars(b._vehicle(v['id']), kinds)) < wish[2]: _hang(c, b, v['id'], wish[1], b._vehicle(v['id'])['units'][-1][1])
        except Halt as h:
            if h.status not in ('budget', 'failed'): raise
            job['tries'] = job.get('tries', 0) + 1; w.log('renewal: train', v['id'], 'stays as long as it is:', h.reason)
        else: w.log(f"renewal: {q['a']} - {q['b']}: train {v['id']} has {wish[2]} wagons now")
        _go(b, v['id'], memory)
    if job.get('tries', 0) > 3: return
    free = max(1, len(mine) // 3) - sum(r['line'] == q['id'] for r in sent.values()); ids = {v['id'] for v in mine}
    for v in _fleet(c, q):
        if free <= 0: break
        if str(v['id']) in sent or v['stopped'] or v['id'] in rest or v['id'] not in ids or _is(v, wish, kinds, most): continue
        if _passes_depot(v, plan, isinstance(q['src'], str)) and routes.fit(c, v): free -= _send(b, v, q['id'], memory, tick)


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
    tiles = [t for t in tiles]; no = ''
    for attempt in range(8):
        now = [r[1] if r else target for i in range(0, len(tiles), 4000) for r in c.call('railtypes', list=[list(t) for t in tiles[i:i + 4000]])['types']]
        left = [t for t, r in zip(tiles, now) if r != target]
        if not left: return
        if attempt: b._sleep(1)
        rows = strips(left)
        for i in range(0, len(rows), 12):
            cmds = [{'name': 'convert', 'args': {'tile': list(s), 'end': list(e), 'railtype': target}} for s, e in rows[i:i + 12]]
            tests = c.test_many(cmds); good = [(x, r['cost']) for x, r in zip(cmds, tests) if r.get('ok')]; no = next((str(r.get('error')) for r in tests if not r.get('ok')), no)
            if not good: continue
            cost = sum(max(0, q) for _, q in good); s = b._guard(); b._afford(cost, s['money']); b._log(event='post_many', cmds=[x for x, _ in good], cost=cost, company=s['company'], server=s.get('server_address'))
            b.spent += cost; b.posted += len(good)
            try: c.call('post_many', cmds=[x for x, _ in good])
            except Slow as e: b.spent -= cost; b.posted -= len(good); raise Halt('slow', str(e)) from e
            except builder.BridgeError as e: raise Halt('uncertain', f'no reply after a batch: {e}') from e
            # A server throws a player out who has more than 16 commands waiting. They are carried out in order, so the last one tells that all are through.
            a = good[-1][0]['args']; last = [[x, y] for x in range(a['tile'][0], a['end'][0] + 1) for y in range(a['tile'][1], a['end'][1] + 1)]; end = time.monotonic() + SLOW
            while any(q and q[1] != target for q in c.call('railtypes', list=last)['types']):
                if time.monotonic() > end: raise Halt('slow', 'the server is slow to convert the rails; the next look goes on with it')
                b._sleep(.05)
            seen(c)
        end = time.monotonic() + 5
        while time.monotonic() < end and any(r and r[1] != target for r in c.call('railtypes', list=[list(t) for t in left[-4000:]])['types']): b._sleep(.05)
    raise Halt('uncertain', f'{len(left)} tiles could not be converted, the first at {left[0]}: {no}', tile=left[0])


def _rail(c, b, job, memory, state):
    t = job['railtype']; todo = job['todo']; qs = [q for q in state['lines'] if q['id'] in job['lines']]; plans = {q['id']: _plan(q) for q in qs}
    if job.get('stage') == 'engines': return _trains(c, b, job, memory, state)
    grid = planner.grid_from_bridge(c._exchange, tuple(c.status()['map'])) if t == ELECTRIC or job.get('stage') or _all_in(c, qs, plans) else None
    if t == ELECTRIC:
        net = network(c, grid, plans[qs[0]['id']]['stations'][0]['tile']); _convert(c, b, net, net.tiles, t); _relabel([q for q in state['lines'] if q in qs or any(tuple(p['tile']) in net.tiles for p in _tracks(q))], t, net)
        job.update(stage='engines', **{'from': c.status()['tick']}); save(memory); return _trains(c, b, job, memory, state)
    parks = {q['id']: list(park(plans[q['id']]['stations'][0])) for q in qs}
    rows = lambda: {q['id']: [v for v in c.vehicles() if v['primary'] and runs(v, q) and not v['crashed']] for q in qs}
    if not job.get('stage'):  # gathering: nothing is paid yet, and everything can still be called off
        trains = rows(); tick = c.status()['tick']; job['count'] = {str(i): len(v) for i, v in trains.items()}
        for q in qs:  # the depot visit in their orders becomes a stop: so every train comes to the right depot by itself, also when nobody looks
            if q['id'] in job.setdefault('halt', []) or not trains[q['id']]: continue
            for v in trains[q['id']]: _post(b, 'order_depot', vehicle=v['id'], position=DEPOT_ORDER, stop=True)  # each, because not all trains of a line share their orders
            job['halt'].append(q['id']); save(memory)
        def release(why):  # those on their way still have to be awaited: that is what the safety net does
            w.log('renewal: called off,', why); memory['refused'][str(job['lines'][0])] = tick
            _pass_by(b, qs, rows())
            for i, vs in rows().items():
                for v in vs:
                    if v['in_depot'] and v['stopped']: _go(b, v['id'], memory)
                    elif v['to_depot']: memory['sent'][str(v['id'])] = {'line': i, 'since': tick, 'stops': v['stops'], 'ids': [u['id'] for u in c.vehicles()]}
            return 'given up'
        if grid is None:
            kinds = _kinds(c); trip = max(2.4 * plans[q['id']]['stats']['distance'] / (economy.TILES_A_DAY * kinds[v['engine']]['speed']) for q in qs for v in trains[q['id']])
            if tick - job['from'] > DAY * (3 * trip + 90): return release('not all trains came to the depot, so they all drive on')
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
        world = World(c)  # lines may have been added since
        if why := hindrance(world, net, [a for a in look(c, world, state) if a.q['id'] in job['lines']], t, state): return release(why)
        job['stage'] = 'convert'; job['price'] = round(each * net.pieces(t) * 1.05 + fleet); b.budget = int(job['price'] * 1.25 + 5_000); save(memory)
    net = network(c, grid, plans[qs[0]['id']]['stations'][0]['tile'])
    def full(): return {tuple(parks[i]) for i, vs in rows().items() if any(v['tile'] == parks[i] and v['stopped'] for v in vs)}  # depots that still hold old trains
    order = turns(qs, {i: tuple(p) for i, p in parks.items()}, net.depots, c.stations())
    if not order: raise Halt('uncertain', 'a depot is gone since the conversion began')
    if job.get('halt'): _pass_by(b, qs, rows()); job['halt'] = []; save(memory)  # the new trains get the same orders
    for q, depot in order:
        if len(rows()[q['id']]) and tuple(parks[q['id']]) in full():
            _convert(c, b, net, set(net.tiles) - full(), t); _successors(c, b, q, todo[str(q['id'])], parks[q['id']], list(depot), job, memory)
    _convert(c, b, net, net.tiles, t); _relabel([q for q in state['lines'] if q in qs or any(tuple(p['tile']) in net.tiles for p in _tracks(q))], t, net)
    for q in qs: _note(c, q, _wish(todo[str(q['id'])]), state)
    lost = {i: n - len(rows()[int(i)]) for i, n in job['count'].items() if len(rows()[int(i)]) < n}
    if lost: raise Halt('uncertain', f'there are fewer trains than before: {lost}')
    return 'done'


def _pass_by(b, qs, trains):
    """The depot visit in the orders is for service only again."""
    for q in qs:
        for v in trains[q['id']]: _post(b, 'order_depot', vehicle=v['id'], position=DEPOT_ORDER, stop=False)


def _all_in(c, qs, plans):
    vs = c.vehicles(); return all(v['stopped'] and v['in_depot'] and v['tile'] == list(park(plans[q['id']]['stations'][0]))
                                  for q in qs for v in vs if v['primary'] and runs(v, q) and not v['crashed'])


def _successors(c, b, q, m, park, depot, job, memory):
    """For every old train a new one with the same orders; only then is the old one sold."""
    goal = job['count'][str(q['id'])]
    def fleet(): return [v for v in c.vehicles() if v['primary'] and runs(v, q) and not v['crashed']]
    kinds = _kinds(c); new = lambda: [v for v in fleet() if _is(v, _wish(m), kinds)]
    while True:
        old = [v for v in fleet() if v['tile'] == park and v['stopped'] and not _is(v, _wish(m), kinds)]; done = new()
        for v in done: b._start(v['id'])
        full = World(c); full = len(full.trains) >= full.limits['trains']  # the server allows no train more: then an old one goes first, but never the last with these orders
        for v in old[:max(0, len(old) + len(done) - goal, int(full and len(old) + len(done) > 1))]:
            _post(b, 'sell', vehicle=v['id']); memory['sent'].pop(str(v['id']), None); job['sold'] = job.get('sold', 0) + v['value']
            if not b._wait(lambda: b._vehicle(v['id']) is None): raise Halt('uncertain', 'an old train was sold but is still there')
            old = [u for u in old if u['id'] != v['id']]
        if len(done) >= goal: return
        if done: b._buy({'name': 'clone', 'args': {'tile': depot, 'vehicle': done[0]['id'], 'share': True}}, b._arrival(depot, like=done[0]['id'])); continue
        # An unfinished one from before an interruption is used again.
        vid = next((v['id'] for v in c.vehicles() if v['primary'] and v['tile'] == depot and v['stopped'] and v['engine'] == m['engine'] and not v['stops']), None)
        if vid is None: vid = b._buy({'name': 'buy', 'args': {'tile': depot, 'engine': m['engine']}}, b._arrival(depot, m['engine']))
        while sum(u[0] == m['wagon'] for u in b._vehicle(vid)['units']) < m['wagons']: _hang(c, b, vid, m['wagon'], q['cargo'])
        if not old: raise Halt('uncertain', 'no old train is left to take the orders from')
        _post(b, 'share_orders', vehicle=vid, **{'from': old[0]['id']})
        if not b._wait(lambda: b._vehicle(vid)['stops'] == q['stations']): raise Halt('uncertain', 'the new train did not get its orders')


def _relabel(qs, railtype, net):
    """The plan files say which rails a line has; the second lane, branches and further trains are bought from them."""
    def turn(d):
        if isinstance(d, dict): return {k: railtype if k == 'railtype' else turn(v) for k, v in d.items()}
        return [turn(v) for v in d] if isinstance(d, list) else d
    for f in [config.DATA / f"{name}_{q['id']}.json" for q in qs for name in ('line', 'mainline')]:
        if not f.exists(): continue
        d = turn(json.loads(f.read_text(encoding='utf-8'))); tmp = f.with_suffix('.tmp'); tmp.write_text(json.dumps(d), encoding='utf-8'); tmp.replace(f)
    for S in _merges():
        if _touches(S, net): merge.State(turn(S)).save()
