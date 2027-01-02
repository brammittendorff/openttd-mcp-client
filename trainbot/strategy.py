"""Plays a company from the state the world is in: assess, choose the line that pays best for the money there is, borrow, build, watch.

  bot.py play                  assessment and choice in plain words; changes nothing
  bot.py play --build          a new company first takes the maximum loan and builds one double main line, chosen for all the sources that can
                               later deliver to the same destination along it. Every bit of spare cash then goes to what pays back fastest:
                               more trains, whatever hook.py and stations.py offer for the main line, or a separate line.
                               The loan is repaid when nothing worth building is left
  bot.py play --build --once   the same, but stop when the trains run

data/play.json keeps what was decided, so an interrupted build is finished instead of started again. data/STOP halts everything.
"""
import collections, concurrent.futures, copy, dataclasses, json, math, re, time, traceback
import numpy as np
import accept, builder, config, economy, lines, link, options, planner, stations, workless
import lines_base as w
import bridge_client
from bridge_client import BridgeError, Slow
from builder import Halt, off
from world import GONE, World, is_town, remember, runs, stranded

GOOD = .15        # a main line should earn at least this part of its price every year by itself
STATE = config.DATA / 'play.json'


# -- choosing ---------------------------------------------------------------
def industry_sites(c, grid, free, kind, there, toward, length, cargo, load, tries=60, keep=6, far=False, slopes=False):
    """Station sites that reach an industry, on the side of the other end. load: must it produce the cargo here, or accept it?
    far: when there is no room, also sites that reach it only with a joined tile, which put_feet() then has to choose.
    slopes: when there is no good room, also sites that foundations make level, with little room in front."""
    x, y, iw, ih = *there['tile'], there['w'], there['h']; W = np.zeros(kind.shape, np.int64); town = is_town(there)
    if town: iw = ih = 13; x, y = max(0, x - 6), max(0, y - 6)
    W[y:y + ih, x:x + iw] = kind[y:y + ih, x:x + iw] == (planner.HOUSE if town else 8)
    middle = (x + iw // 2, y + ih // 2); cover = W.copy()
    beside = set(map(tuple, stations_ring(kind).tolist()))  # the game would join it to the station next to it
    rect = lambda s: [*np.min([s.at(u, v) for u in range(length) for v in (0, 1)], axis=0).tolist(), *((length, 2) if s.d % 2 == 0 else (2, length))]
    def look(weight, reach, radius, steep, fit=lambda s: True):
        old = planner.WEIGHT, planner.CATCHMENT; planner.WEIGHT, planner.CATCHMENT = weight, reach
        try: return planner.find_sites(grid, free, kind, middle, length, toward, radius, tries, slopes=steep, fit=lambda s: not any(s.at(u, v)[::-1] in beside for u in range(length) for v in (0, 1)) and fit(s))
        finally: planner.WEIGHT, planner.CATCHMENT = old
    good = []
    for steep in (False, True) if slopes else (False,):
        found = look(cover, 4, max(iw, ih) + length + 10, steep); areas = c.call('catchment', list=[rect(s) for s in found])['areas'] if found else []
        good = [s for s, a in zip(found, areas) if (there['id'] in a['industries'] if load else a['accepts'].get(str(cargo), 0) >= 8)]
        if town and not load: good = [s for s, a in zip(found, areas) if a['accepts'].get(str(cargo), 0) >= SURE] or good
        if good: break
    large = load and not town and sum(p[1] for p in there.get('produces', ())) > stations.BIG  # it gets a way in and out of its own, so it needs the room
    grows = {} if load and not large or town else {id(s): room_for(grid, free, s, length) for s in good}; beside_ = good
    if far and (not good or not load and grows and max(grows.values()) < WIDE) and (at := feet(c, kind, free, there, cargo, load, max(iw, ih))):  # no room beside it: a station farther away with one tile there
        W[:] = 0
        for a, b in at: W[b, a] = 1
        wide = spread(c)
        for steep in (False, True) if slopes else (False,):
            good = look(W, wide - 2, max(iw, ih) + wide + length, steep, lambda s: any(within(rect(s), t, wide) for t in at))  # sideways it may be farther away than lengthways
            if good: break
        if beside_: good = beside_ + [s for s in good if all((s.x, s.y, s.d) != (q.x, q.y, q.d) for q in beside_)]
        if not load and not town: grows |= {id(s): room_for(grid, free, s, length) for s in good if id(s) not in grows}
    price = planner.ground(grid)
    for s in good:  # planner tries the highest first: short way out, in the right direction, and not on dear farm land
        px, py = s.at(length + 7, 0); s.houses = 10_000 - abs(px - toward[0]) - abs(py - toward[1]) - sum(int(price[y, x]) for x, y in s.footprint()) // 20 + ROOMY * min(WIDE, grows.get(id(s), 0))
    return sorted(good, key=lambda s: -s.houses)[:keep]


WIDE, ROOMY = 6, 15  # platforms that a shared end station should be able to get, and the detour in tiles that room for one more of them is worth


def room_for(grid, free, site, length):
    """How many platforms with a separate way in and out fit around this site later, 0 when not even two. A person leaves room to grow as well."""
    import stations
    z = int(grid['z'][site.y, site.x]); h, w_ = free.shape
    class At:  # the same place in the tiles of stations.py
        @staticmethod
        def at(u, v): return site.at(u + length, v)
    own = {site.at(u, v) for u in range(length + 7) for v in (0, 1)} | {site.at(length + 4, 2)}
    def fits(lo, hi):
        for x, y in stations.footprint('through', At, length, range(lo, hi + 1), hi) - own:
            if not (1 < x < w_ - 3 and 1 < y < h - 3) or not free[y, x] or abs(int(grid['z'][y, x]) - z) > 1: return False
        return True
    return next((n for n in range(WIDE, 1, -1) if any(fits(hi + 1 - n, hi) for hi in range(1, n))), 0)


SURE = 12     # eighths of acceptance in a town: 8 is enough today, but one house that goes would end it
FOOT = 1_000  # what the tile beside the industry costs with the land it needs


def spread(c):
    if not hasattr(c, 'spread'): c.spread = c.status()['limits']['station_spread']  # asked for every site, and each question waits for the next moment of the game
    return c.spread


def within(r, t, most):
    """Whether a station of this rectangle may have a piece at t."""
    x, y, a, b = r; return max(x + a, t[0] + 1) - min(x, t[0]) <= most and max(y + b, t[1] + 1) - min(y, t[1]) <= most


def feet(c, kind, free, there, cargo, load, size):
    """Free single tiles from which a station reaches an industry or the middle of a town, away from other stations, and with no track at its open ends: trains would call there."""
    x, y = (q - 6 * is_town(there) for q in there['tile']); h, w_ = kind.shape; rail, others = np.isin(kind, (1, 9)), kind == 5
    near = [(a, b) for b in range(max(1, y - 6), min(h - 1, y + size + 6)) for a in range(max(1, x - 6), min(w_ - 1, x + size + 6)) if free[b, a] and not others[b - 1:b + 2, a - 1:a + 2].any() and not rail[b, a - 1:a + 2].any()]; out = []
    for k in range(0, len(near), 256):
        areas = c.call('catchment', list=[[a, b, 1, 1] for a, b in near[k:k + 256]])['areas']
        out += [(t, q['accepts'].get(str(cargo), 0)) for t, q in zip(near[k:k + 256], areas) if (there['id'] in q['industries'] if load else q['accepts'].get(str(cargo), 0) >= 8)]
    return ([t for t, n in out if n >= SURE] if is_town(there) and not load else []) or [t for t, _ in out]


def put_feet(c, plan, kind, free, cargo, i, j):
    """Choose the joined tile of every station that does not reach its industry by itself. A text when there is none beside the track."""
    used = footprint(plan)
    for q, s, load in zip((i, j), plan['stations'], (True, False)):
        if s.get('part') is not None: continue  # the station it belongs to reaches the industry
        r = [*s['tile'], *((s['platforms'], s['length']) if s['axis'] else (s['length'], s['platforms']))]; a = c.call('catchment', list=[r])['areas'][0]
        if q['id'] in a['industries'] if load else a['accepts'].get(str(cargo), 0) >= 8: continue
        at = [t for t in feet(c, kind, free, q, cargo, load, 13 if is_town(q) else max(q['w'], q['h'])) if t not in used and within(r, t, spread(c))]
        for t in sorted(at, key=lambda t: abs(t[0] - r[0]) + abs(t[1] - r[1]))[:20]:
            test = c.cmd('station', {'tile': list(t), 'railtype': plan['railtype'], 'axis': 0, 'platforms': 1, 'length': 1}, test=True)
            if test.get('ok') or 'authority' in str(test.get('error')): s['foot'] = list(t); break  # an angry council gets trees when it is built
        else: return f"no free tile beside {q['name']} for a station farther away"
    return ''


ANGRY, FORGETS = {}, 180  # town -> day: its council still refused after all the trees there was room for; days until trees are tried again


def welcome(c, world, plan):
    """May every station of this plan be built, joined tiles too? An angry council gets trees first. False when that is not enough: the line waits.

    Most of the anger comes from trees that our own tracks cleared on its land: -35 each, a new one gives +7 and a month +5.
    """
    for s in plan['stations']:
        for a in ({'tile': s['tile'], 'axis': s['axis'], 'platforms': s['platforms'], 'length': s['length']}, {'tile': s.get('foot'), 'axis': 0, 'platforms': 1, 'length': 1}):
            if not a['tile']: continue
            refused = lambda: 'authority' in str(c.cmd('station', a | {'tile': list(a['tile']), 'railtype': plan['railtype']}, test=True).get('error'))
            for last in (False, False, False, True):
                if not refused(): break
                world = World(c); town = min(world.towns, key=lambda t: apart(t, {'tile': a['tile']})); at, day = tuple(town['tile']), day_of(world.status)
                if day - ANGRY.get(at, -10 ** 6) < FORGETS: return False
                if last or not accept.plant(c, world, town, crew):
                    ANGRY[at] = day; w.log(f"The council of {town['name']} refuses a station ({town['rating']}) and there is no room for more trees. Lines there wait until it thinks better of us."); return False
    return True


def lay_feet(b, plan, line):
    """Join the tiles beside the industries, before any track is paid for."""
    for n, (sid, s) in enumerate(zip(line['stations'], plan['stations'])):
        if not s.get('foot') or b._tile(s['foot'])[0] >> 4 == builder.TILE_STATION: continue
        for last in (False, False, False, True):  # an angry council hides whether the land is good
            step = {'name': 'station', 'args': {'tile': s['foot'], 'railtype': plan['railtype'], 'axis': 0, 'platforms': 1, 'length': 1, 'join': sid}}
            try: b._buy(step, lambda: b._tile(s['foot'])[0] >> 4 == builder.TILE_STATION); b.log_built.append(step); break
            except Halt as h:
                if last or h.status != 'failed': raise
                world = World(b.c)
                if 'authority' in str(h.reason):
                    town = min(world.towns, key=lambda t: apart(t, {'tile': s['foot']})); trees = accept.plant(b.c, world, town, crew)
                    w.log(f"{line['a']} - {line['b']}: the council of {town['name']} refuses a station tile ({town['rating']}), so {trees} trees were planted there")
                    if not trees: raise
                else:  # the land has changed since it was planned
                    kind, free, _ = planner.masks(planner.grid_from_bridge(b.c._exchange, tuple(world.status['map']))); here = world.places(); s.pop('foot')
                    if put_feet(b.c, plan, kind, free, line['cargo'], here[line['src']], here[line['dst']]) or not s.get('foot'): raise
                    (config.DATA / f"line_{line['id']}.json").write_text(json.dumps(plan), encoding='utf-8')


def foot(s): return 'join' in s['args'] and s['args']['platforms'] * s['args']['length'] == 1


def scrap(b, plan):
    """Clear what was built for a line that failed. First the joined tiles: with those a station is not recognised."""
    for s in b.log_built:
        if not foot(s) or b._tile(s['args']['tile'])[0] >> 4 != builder.TILE_STATION: continue
        b.c.cmd('clear', {'tile': list(s['args']['tile'])}, test=False); b._wait(lambda: b._tile(s['args']['tile'])[0] >> 4 != builder.TILE_STATION)
    b.log_built[:] = [s for s in b.log_built if not foot(s)]; lines.scrap(b)


def stations_ring(kind):
    """(y, x) of every tile next to a station, corners included."""
    s = kind == 5; ring = np.zeros_like(s)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1): ring |= np.roll(s, (dy, dx), (0, 1))
    return np.argwhere(ring & ~s)


def single(plan):
    """The steps for one lane, used in both directions by one train: no second lane, no signals, no depot at the far end."""
    a, b = (w.site_of(s) for s in plan['stations']); n = a.length
    skip = {a.at(u, 0) for u in range(n + 3, n + 7)} | {b.at(u, 1) for u in range(n + 3, n + 7)} | {b.at(n + 4, 2)}
    return [s for s in plan['steps'] if s['line'] != 'back' and (s['name'] != 'signal' or s['line'] == 'loop') and not (tuple(s['args']['tile']) in skip and s['line'].startswith('station'))]


def reach(kind, town, station):
    """The part of a town's houses that lies within reach of a station."""
    site = w.site_of(station); p = [site.at(u, v) for u in range(site.length) for v in (0, 1)]; (x0, y0), (x1, y1) = np.min(p, axis=0) - 4, np.max(p, axis=0) + 5
    (x, y), r = town['tile'], 8 + int(math.sqrt(town['population']) / 6)
    houses = kind == planner.HOUSE; whole = houses[max(0, y - r):y + r + 1, max(0, x - r):x + r + 1].sum()
    return min(1, houses[max(0, y0):y1, max(0, x0):x1].sum() / max(whole, 1))


def track_price(c, grid, free, railtype):
    """What one piece of plain track costs here, from the game itself."""
    flat = np.argwhere(free & (grid['slope'] == 0) & ((grid['type'] >> 4) == 0))
    for y, x in flat[:: max(1, len(flat) // 20)][:20]:
        r = c.cmd('track', {'tile': [int(x), int(y)], 'railtype': railtype, 'track': 0})
        if r.get('ok') and r['cost'] > 0: return r['cost']
    return 600


class Choice:
    """A priced plan with its best train."""
    def __init__(self, cargo, src, dst, plan, offers):
        self.cargo, self.src, self.dst, self.plan, self.offers, self.offer = cargo, src, dst, plan, economy.ladder(offers), economy.best(offers)
        self.row, self.needs = None, ''
        self.doubles = economy.ladder(o for o in offers if o.double); self.all = [o for o in offers if o.double]
    @property
    def rate(self): return self.offer.net / self.offer.capital


def apart(i, j): return abs(i['tile'][0] - j['tile'][0]) + abs(i['tile'][1] - j['tile'][1])


def quick(world, cargo, amount, far):
    """A guess of the yearly profit of carrying `amount` a month that far with good trains: half of what is paid for two thirds of it."""
    return .5 * economy.income(world.cargos[cargo], amount * 12 * .65, far, far / (economy.TILES_A_DAY * max((e['speed'] for e in world.engines if not e['wagon']), default=60) * .75))


def goals_of(world):
    """The shared destinations, read once for each picture of the world."""
    if '_goals' not in world.__dict__: world._goals = load().get('goals', {})
    return world._goals


def product(world, j, made):
    """What 100 a month of this product of a factory earns at the best place for it."""
    known = world.__dict__.setdefault('_product', {}); key = j['id'], made
    if key not in known:
        goal = goals_of(world).get(str(made))
        known[key] = max((quick(world, made, 100, far) for p in world.places().values() if made in p['accepts'] and p is not j and (not goal or p['id'] in goal) and sensible(world, far := apart(j, p))), default=0)
    return known[key]


def beyond(world, cargo, i, j, amount):
    """What a line makes possible after it: the products that the factory makes of its cargo, and while the cargo has no shared destination yet, the other sources.

    Counted for a part only, because it comes later and needs its own money.
    """
    if (key := (cargo, i['id'], j['id'])) in (known := world.__dict__.setdefault('_beyond', {})): return known[key]
    more, goals = 0, goals_of(world)
    for got, made, share in j.get('turns', ()):
        if got == cargo: more += .5 * product(world, j, made) * amount * share / 256 / 100
    if not goals.get(str(cargo)) and not is_town(i):
        total, each = arriving(world).get(j['id'], (0, {})); more += .15 * max(0, total - each.get((cargo, i['id']), 0))
    known[key] = more; return more


def arriving(world):
    """{place: (rough worth a year of all routes to it, {(cargo, source): of this one})}. Made once for each picture of the world: on a large map there are tens of thousands of routes,
    and going through all of them again for every route never came to an end."""
    if '_arriving' not in world.__dict__:
        out = {}
        for g, k, p, a in world.routes():
            if sensible(world, far := apart(k, p)): out.setdefault(p['id'], {})[g, k['id']] = quick(world, g, a, far)
        world._arriving = {p: (sum(each.values()), each) for p, each in out.items()}
    return world._arriving


LONG, FIRST = 500, 300  # tiles: the longest line that is looked at, and the longest while no line runs yet. Fast trains would pay for far more, but on a large map
                        # the search for its track then takes many minutes, and a company without income needs its first trains now


def sensible(world, far):
    """Whether a line of this length is worth calculating: longer than its two stations, not too long to plan, and no more than a year for the fastest train. The profit decides the rest."""
    known = world.__dict__
    if '_lengths' not in known:
        fast = max((e['speed'] for e in world.engines if not e['wagon']), default=60)
        known['_lengths'] = 2 * (full_length(world) + 5), min(FIRST if fresh(load()) else LONG, 365 * .75 * economy.TILES_A_DAY * fast)
    return known['_lengths'][0] <= far <= known['_lengths'][1]


WASTE = .25  # a source has one line for each cargo: one that earns less than this part of what a farther place would pay uses it up for too little


def wasted(world, cargo, i, j, amount):
    """Whether this place lies so near that the source is worth far more elsewhere. Money for the longer line comes later; until then other sources go first."""
    if is_town(i) or j['id'] in goals_of(world).get(str(cargo), []): return False
    best = world.__dict__.setdefault('_best', {}); key = cargo, i['id']
    if key not in best: best[key] = max((quick(world, cargo, 100, d) for p in world.places().values() if p is not i and cargo in p['accepts'] and sensible(world, d := apart(i, p))), default=0)
    return quick(world, cargo, 100, apart(i, j)) < WASTE * best[key]


MANY = 16         # places for one cargo of one source that are worked out in detail
ROUTES = 800      # routes that are worked out in detail; of more than that a guess chooses them


def shortlist(world, rows, price=300):
    """The routes worth working out. At most MANY destinations of every source, of all distances, and those that make most possible afterwards; and of more than ROUTES
    in all, those that a guess finds the best for their price and the best of all. Small maps have fewer, and there nothing is left out."""
    groups, out = {}, []
    for r in rows:
        if sensible(world, apart(r[1], r[2])): groups.setdefault((r[0], r[1]['id']), []).append(r)
    for g in groups.values():
        if len(g) > MANY:
            g.sort(key=lambda r: apart(r[1], r[2])); best = sorted(range(len(g)), key=lambda n: -beyond(world, *g[n]))[:MANY // 4]; n = MANY - len(best)
            g = [g[k] for k in sorted({*best, *(round(k * (len(g) - 1) / (n - 1)) for k in range(n))})]
        out += g
    if len(out) <= ROUTES: return out
    def guess(r): far = apart(r[1], r[2]); earns = quick(world, r[0], r[3] * (.5 if r[1]['other_stations'] else 1), far) + beyond(world, *r); return earns / (price * (far * 1.5 + 90)), earns
    worth = [guess(r) for r in out]; keep = {n for k in (0, 1) for n in sorted(range(len(out)), key=lambda n: -worth[n][k])[:ROUTES // 2]}
    return [r for n, r in enumerate(out) if n in keep]


def rough(world, price, railtype, platforms, served=()):
    """Every freight route with the best offer on estimated costs, best first."""
    out, near = [], []
    for cargo, i, j, amount in shortlist(world, [*world.routes(), *world.town_routes(served)], price):
        far = apart(i, j)
        if not sensible(world, far): continue
        if i['other_stations']: amount *= .5  # shared with somebody else's station
        tiles = far * 1.1; cost = lambda double: price * (tiles * (2.6 if double else 1.35) + 90)
        o = economy.best(o for n in platforms for o in economy.offers(world, railtype, cargo, amount, far, tiles, cost, n, both=is_town(i), bonus=beyond(world, cargo, i, j, amount)))
        if o and o.net > 0: (near if wasted(world, cargo, i, j, amount) else out).append((o.score + o.bonus / (o.capital + max(world.spendable, 1) / 4), cargo, i, j, amount, o))
    return sorted(out or near, key=lambda r: -r[0])


class Later(Exception):
    """The route is being planned in the background. Ask again at the next look."""


AHEAD = {}          # (rail type, cargo, source, destination, length, attempt) -> the future of its plan, until the route has its price
IDLE, LASTS = 15, 15  # this many times the largest loan is more than the company can use; years that an engine lasts
PLACES = 3          # destinations of one source that a rich company really plans
THREADS = 2         # so the computer stays usable
POOL = concurrent.futures.ThreadPoolExecutor(THREADS)
background = False  # True while a survey may leave the planning to the threads


def planned(key, plan):
    """Plan a route: now, or in the background. The search takes seconds or more, and a rich company has a hundred routes to look at."""
    if not background and not (key in AHEAD and AHEAD[key].done()): return plan()
    if key not in AHEAD: AHEAD[key] = POOL.submit(plan)
    if AHEAD[key].done(): return AHEAD[key].result()
    raise Later()


def later(route):
    """Whether there is no use in looking at this route now: it is being planned, or the threads have enough to do."""
    busy = [k for k, f in AHEAD.items() if not f.done()]
    return background and (any(k[:4] == route for k in busy) or len(busy) >= 2 * THREADS and not any(k[:4] == route for k in AHEAD))


def home(world, cargo, j):
    """Our station at this industry where the cargo goes already: one place, that gets more platforms and tracks, instead of a station for every mine."""
    if is_town(j): return None
    ids = [q['stations'][1] for q in load()['lines'] if q['state'] == 'running' and q['dst'] == j['id'] and q['cargo'] == cargo and q.get('stations')]
    return next((s for s in world.stations if s['id'] == max(set(ids), key=lambda i: (ids.count(i), -i))), None) if ids else None


def annex(c, grid, blocked, s, toward, n):
    """Sites for two more platforms with tracks of their own that the game counts as a part of station s."""
    kind, free, _ = planner.masks(grid, blocked); wide = spread(c); (x, y), W = s['tile'], np.zeros(kind.shape, np.int64); W[y:y + s['h'], x:x + s['w']] = 1
    ends = [(x, y), (x + s['w'] - 1, y + s['h'] - 1), *map(tuple, s.get('feet', [])), *options.ask('stations', 'to_come', s['id'], default=())]; beside = set(map(tuple, stations_ring(kind).tolist()))
    def fit(q):
        p = [q.at(u, v) for u in range(n) for v in (0, 1)]
        return not any(t[::-1] in beside for t in p) and all(max(t[k] for t in p + ends) - min(t[k] for t in p + ends) < wide for k in (0, 1))
    old = planner.WEIGHT, planner.CATCHMENT; planner.WEIGHT, planner.CATCHMENT = W, wide
    try: found = planner.find_sites(grid, free, kind, (x + s['w'] // 2, y + s['h'] // 2), n, toward, wide + n, 12, slopes=True, fit=fit)
    finally: planner.WEIGHT, planner.CATCHMENT = old
    for q in found: px, py = q.at(n + 7, 0); q.houses = 10_000 - abs(px - toward[0]) - abs(py - toward[1])
    return sorted(found, key=lambda q: -q.houses)[:6]


def own_land(sid):
    """What was kept for later stages of this station and is not needed for them any more. Platforms with tracks of their own may stand there: that is the larger station."""
    import stations
    return set() if stations.to_come(sid) else set(map(tuple, stations.notes().get(str(sid), {}).get('land', [])))


def in_the_way(plan, kept):
    """Tiles of this plan that are kept for something else."""
    sid = plan['stations'][1].get('part'); return footprint(plan) & (set(map(tuple, kept)) - (own_land(sid) if sid is not None else set()))


def detail(c, world, grid, railtype, cargo, i, j, amount, guess, blocked=(), attempt=0):
    """Plan and price one route for real: to the station we have at the destination, and only when that has no room left to one of its own."""
    at = home(world, cargo, j) if attempt % 10 == 0 else None
    import gather
    state = load() if at else None; new = at and any(m['stations'][1] == at['id'] and m['cargo'] == cargo and gather.loaded(world, state, m) for m in gather.shared(state) if m.get('stations'))
    if at and not new:  # a new pair of tracks for the next sources gets platforms that can grow by themselves, and a part of another station never can
        own = own_land(at['id'])  # once: it reads the plans of all lines
        d = _detail(c, world, grid, railtype, cargo, i, j, amount, guess, [t for t in blocked if tuple(t) not in own], attempt + 100, at)
        if not isinstance(d, str) and (d.offer or d.needs): return d
    d = _detail(c, world, grid, railtype, cargo, i, j, amount, guess, blocked, attempt)
    if at and not isinstance(d, str): d.plan['apart'] = at['id']  # asked already: that station has no room for it
    return d


def _detail(c, world, grid, railtype, cargo, i, j, amount, guess, blocked, attempt, at=None):
    """A text instead of a Choice says why it cannot be built. at: our station at the destination that these platforms become a part of."""
    kind, free, _ = planner.masks(grid, blocked); n = guess.length
    mid = lambda q: (q['tile'][0] + q['w'] // 2, q['tile'][1] + q['h'] // 2)
    both = is_town(i)
    if both: blocked = [*blocked, *((int(x), int(y)) for y, x in stations_ring(kind))]
    # The sites are chosen here and not in a thread: that uses settings of planner.py which others change.
    sites = [planner.find_sites(grid, free, kind, a, n, b, 15) or planner.find_sites(grid, free, kind, a, n, b, 15, slopes=True) for a, b in ((mid(i), mid(j)), (mid(j), mid(i)))] if both \
        else [industry_sites(c, grid, free, kind, i, mid(j), n, cargo, True, far=True, slopes=True), annex(c, grid, blocked, at, mid(i), n) if at else industry_sites(c, grid, free, kind, j, mid(i), n, cargo, False, far=True, slopes=True)]
    for q, found in zip((i, j), sites):
        if not found: return f"no flat free station site within 15 tiles of {q['name']}" if both else f"no flat free land for a {n}-tile station at {q['name']}"
    tries = 3 if background else 6  # a search that finds nothing is by far the longest
    grid['max_span'] = min(20, max((b[3] for b in world.bridges), default=1))
    try: plan = planned((railtype, cargo, i['id'], j['id'], n, attempt), lambda: planner.plan_route(
        grid, mid(i), mid(j), railtype, n, blocked, (i['name'], j['name']), sites=sites, bridges=world.bridges, speed=guess.engine['speed'], tries=tries))
    except planner.PlanError as e: return str(e)
    plan = json.loads(json.dumps(plan, default=w.plain))
    if at:
        plan['stations'][1]['part'] = at['id']
        for s in plan['steps']:
            if s['name'] == 'station' and s['line'] == 'station_b': s['args']['join'] = at['id']
    if not both and (why := put_feet(c, plan, kind, free, cargo, i, j)): return why
    crew = lines.Pipe(c, 0, company=config.COMPANY, server=config.SERVER, dry_run=True, stop_file=config.STOP)
    crew.use(plan); price = {}
    for double, steps in ((False, single(plan)), (True, plan['steps'])):
        e = crew.estimate(steps)
        if e['failures']: plan['failures'] = e['failures']
        price[double] = math.inf if e['failures'] else e['cost'] * 1.06 + 150 * e['unpriced'] + FOOT * sum('foot' in s for s in plan['stations'])
    if price[False] == math.inf: return Choice(cargo, i, j, plan, [])
    s = plan['stats']; tiles = sum(.5 if p[2] != p[3] else p[4] + 2 if p[4] else 1 for p in plan['mainline']['lanes']['out']) + 2 * n + 7
    # Each station reaches only a part of its town: count the houses.
    return value(world, cargo, i, j, amount, guess, (plan, price, tiles, 2 * min(reach(kind, q, s) for q, s in zip((i, j), plan['stations'])) if both else None))


def value(world, cargo, i, j, amount, guess, row):
    """What a planned route is worth today: production, money and engines change, the way does not."""
    plan, price, tiles, share = row; both = is_town(i); s, n = plan['stats'], plan['stations'][0]['length']
    if both: amount = plan['supply'] = amount * share
    found = Choice(cargo, i, j, plan, list(economy.offers(world, plan['railtype'], cargo, amount, s['distance'], tiles, price.__getitem__, n, both=both, bonus=beyond(world, cargo, i, j, amount))))
    found.row = row; found.needs = '' if found.offer else f"needs about {price[False] + guess.train_cost:,.0f}, more than there is"
    return found


def taken(c, plan):
    """What was built on the tiles of a plan since it was made, or ''. The price of the game does not tell: it lets us build over our own station and joins the two."""
    own = ground(plan['steps']) | {tuple(s['foot']) for s in plan['stations'] if s.get('foot')}; beside = set()
    for s in plan['stations']:
        (x, y), (w_, h) = s['tile'], (s['platforms'], s['length']) if s['axis'] else (s['length'], s['platforms'])
        for a in range(x - 1, x + w_ + 1):
            for b in range(y - 1, y + h + 1): (own if x <= a < x + w_ and y <= b < y + h else beside).add((a, b))
    todo = [list(t) for t in {*own, *beside}]
    for n in range(0, len(todo), 256):
        for t, q in zip(todo[n:n + 256], c.call('tiles_at', list=todo[n:n + 256])['tiles'], strict=True):
            kind = q[0] >> 4
            if kind == builder.TILE_STATION: return f"there is a station {'on' if tuple(t) in own else 'next to'} its tiles at {t}"
            if tuple(t) in own and kind in (builder.TILE_RAIL, builder.TILE_BRIDGE): return f'there is a track on its way at {t}'
    return ''


def supply(world, d): return next((a for g, i, j, a in [*world.routes(), *world.town_routes(())] if g == d.cargo and i['id'] == d.src['id'] and j['id'] == d.dst['id']), 0)


ALIKE = .9  # a company with money enough takes the longest train that earns at least this part of the best one


def roomy(world, d):
    """The offer to build. Many short trains keep a rating a little higher, and on paper that wins by a few percent. But the track and the platforms
    are shared with the next sources, and every train takes the same place on them, so of trains that earn about the same the longest is the best."""
    if not flush(world) or not d.offer.double or is_town(d.src): return d.offer
    good = [o for o in d.all if o.need <= world.spendable and o.net >= ALIKE * d.offer.net and o.payback < patience(world) and o.wagons >= d.offer.wagons]
    return max(good, key=lambda o: (o.wagons, o.net), default=d.offer)


def other_way(c, world, d):
    """The same line along another way, around what was built since: two lines chosen together often cross. None when there is none."""
    PLANS.pop((d.plan['railtype'], d.cargo, d.src['id'], d.dst['id']), None); grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map']))
    new = priced(c, world, grid, d.plan['railtype'], d.cargo, d.src, d.dst, supply(world, d), d.offer, reserved(world))
    if isinstance(new, str): return None
    new.offer = d.offer; return again(c, world, new, False)


def again(c, world, d, retry=True):
    """The same plan priced on the map as it is now, with a train that can be paid. None when it does not fit any more."""
    plan, _, tiles, share = d.row; key = plan['railtype'], d.cargo, d.src['id'], d.dst['id']
    crew = lines.Pipe(c, 0, company=config.COMPANY, server=config.SERVER, dry_run=True, stop_file=config.STOP); crew.use(plan); price = {}
    if why := 'the land is kept for something else' if in_the_way(plan, reserved(world)) else taken(c, plan):
        w.log(f"{d.src['name']} - {d.dst['name']} is planned again: {why}."); return other_way(c, world, d) if retry else None
    for double, steps in ((False, single(plan)), (True, plan['steps'])):
        e = crew.estimate(steps); price[double] = math.inf if e['failures'] else e['cost'] * 1.06 + 150 * e['unpriced'] + FOOT * sum('foot' in s for s in plan['stations'])
    if price[d.offer.double] == math.inf: return other_way(c, world, d) if retry else None
    new = value(world, d.cargo, d.src, d.dst, supply(world, d), d.offer, (plan, price, tiles, share)); PLANS[key] = day_of(world.status), new.row
    fits = [o for o in new.offers if o.need <= world.spendable and o.net * patience(world) > o.capital]
    fits = [o for o in fits if o.double == d.offer.double and o.trains <= d.offer.trains]  # not a bigger version: the rest of the money may be meant for another line
    if not fits: return None
    new.offer = max(fits, key=lambda o: o.worth); return new if welcome(c, world, plan) else None


def full_length(world, made=0):
    """Tiles of the longest trains and platforms. made: cargo a month of the source, a large one is worth longer ones."""
    return stations.tiles_for(made, world.limits["train_length"])


MEANWHILE = lambda: None  # what else needs doing while routes are planned: that takes up to a minute, and a game day only two seconds
PLANS = {}  # (rail type, cargo, source, destination) -> (day, the plan with its price, or why there is none): finding a route is nearly all the work of a look


def ground(steps):
    """The tiles that steps build on. Lowering land names corners and no tiles: the last one lies beside the track."""
    return {tuple(q['args'][k]) for q in steps if q['name'] != 'lower' for k in ('tile', 'end') if k in q['args']}


def footprint(plan):
    return ({tuple(planner.step(p[:2], p[2], k)) for lane in plan['mainline']['lanes'].values() for p in lane for k in (range(p[4] + 2) if p[4] else (0,))}
            | ground(plan['steps'])  # also the tracks between the platforms and the lanes
            | {tuple(s['foot']) for s in plan['stations'] if s.get('foot')}
            | {(s['tile'][0] + x, s['tile'][1] + y) for s in plan['stations'] for a, b in ((s['length'], s['platforms']),) for x in range(b if s['axis'] else a) for y in range(a if s['axis'] else b)})


def flush(world):
    """So much money that nothing good has to wait for something better."""
    return world.spendable > world.most_loan


def priced(c, world, grid, railtype, cargo, i, j, amount, guess, closed=()):
    """A priced plan for one route, around tiles that turn out to be blocked. Stations take full length trains, or shorter ones where the land leaves no choice."""
    key, first, today = (railtype, cargo, i['id'], j['id']), None, day_of(world.status); loose = reserved(world) if flush(world) else closed
    if key in PLANS:
        day, row = PLANS[key]
        if isinstance(row, str):
            if today - day < (720 if flush(world) else 180): return row  # land seldom becomes free again
        elif today - day < 400 and not in_the_way(row[0], loose) and (row[0]['stations'][1].get('part') is not None or 'apart' in row[0] or not home(world, cargo, j)): d = value(world, cargo, i, j, amount, guess, row); return d.needs or d
    if later(key): raise Later()
    sizes = [*dict.fromkeys(n for n in (full_length(world, 0 if is_town(i) else amount), full_length(world), 5, 4, 3) if n <= full_length(world, 0 if is_town(i) else amount))]
    # First around the land that is kept for second lanes, and only when that is impossible across it.
    for n, shut, turn in [(n, closed, 0) for n in sizes] + ([(n, loose, 10) for n in sizes] if set(map(tuple, closed)) - set(map(tuple, loose)) else []):
        blocked, refused = list(shut), ''
        for attempt in range(turn, turn + 5):
            d = detail(c, world, grid, railtype, cargo, i, j, amount, dataclasses.replace(guess, length=n), blocked, attempt)
            if isinstance(d, str) or d.offer or d.needs: break
            blocked += [tuple(f['tile']) for f in d.plan.get('failures', [])]; refused = refused or next((f"the game refuses {f['name']} at {tuple(f['tile'])}: {f['error']}" for f in d.plan.get('failures', [])), '')
        if not isinstance(d, str) and d.offer is None and not d.needs: d = d.plan['failures'][0]['error']
        if not isinstance(d, str): break
        d = refused or d  # around refused tiles there is often no land left, but that is not the reason
        if not first or 'no flat free' in first: first = d
    for k in [k for k in AHEAD if k[:4] == key]: AHEAD.pop(k).cancel()
    if isinstance(d, str): PLANS[key] = today, first; return first
    PLANS[key] = today, d.row; return d.needs or d


def better_alone(c, world, hooks, say=lambda text: None):
    """The sources among these hook-ups that would earn clearly more on a line of their own, with all the trains each needs.

    A hook-up is cheap for its first train, but it takes the source for good and shares the track. Only lines that can be paid soon count.
    """
    if not hooks: return set()
    rich = copy.copy(world); rich.ahead = max(world.ahead, 10 * world.most_loan); soon = world.spendable + max(0, daily(world)) * SAVE; out = set()
    grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); free = planner.masks(grid)[1]; prices = {}
    top = lambda rows: max((o.worth for o in rows if o.score > -math.inf and o.net > 0), default=0)
    for h in hooks:
        s = h.plan; r = s['summary']; rt = s.get('railtype', world.railtypes()[0]); amount = max((a for g, i, j, a in world.routes() if g == h.cargo and i['id'] == h.src['id']), default=0) * (.5 if h.src['other_stations'] else 1)
        joined = top(o for o in economy.offers(rich, rt, h.cargo, amount, s['distance'], r['round_trip'] / 2, lambda double: s['cost'] if double else 10 ** 9, s['fits'], s['room']) if o.double)
        alone = 0
        for t in world.railtypes():
            if t not in prices: prices[t] = track_price(c, grid, free, t)
            for g, i, j, a in world.routes():
                if g != h.cargo or i['id'] != h.src['id'] or not sensible(world, far := apart(i, j)): continue
                cost = lambda double: prices[t] * (1.1 * far * (2.6 if double else 1.35) + 90)
                alone = max(alone, top(o for o in economy.offers(rich, t, g, amount, far, 1.1 * far, cost, full_length(world)) if o.need <= soon and o.payback < patience(world)))
        if alone > options.SEPARATE * max(joined, 1): out.add(h.src['id']); say(f"{h.src['name']} is not hooked on: a line of its own would be worth about {alone:,.0f} a year, the hook-up {joined:,.0f}.")
    return out


def hopeless(row):
    """Whether this route was planned before and could not be built."""
    (_, cargo, i, j, *_), t = row; return isinstance(PLANS.get((t, cargo, i['id'], j['id']), (0, 0))[1], str)


HUB = .85         # a first destination must be worth this much of the best one, all sources of the cargo together


TOGETHER = .5     # a source goes to the shared place unless it would earn less than this part of what the best other place brings
SAME = 1.25       # a place where trains of ours already come with something else counts for this much more: one large station instead of many small ones


def one_goal(world, rows, say):
    """Each cargo goes to its shared destination, unless a source would earn clearly less there."""
    import gather
    state = load(); out = []; together = gather.SHARE and gather.EARLY
    full = {k for k in map(str, state.get('full', {})) if not any(str(r[0][3]['id']) == k and 0 < gather.pairs(state, r[0][1], r[0][3]['id']) < gather.most_pairs(world) for r in rows)}  # room for a second main line beside the first
    goals = {g: [i for i in ids if str(i) not in full] for g, ids in state.get('goals', {}).items()}
    rows = [r for r in rows if str(r[0][3]['id']) not in full or is_town(r[0][2])]; hub, seen = {}, {}
    for r in rows:
        if not is_town(r[0][2]) and not hopeless(r): k = r[0][1], r[0][3]['id'], r[0][2]['id']; seen[k] = max(seen.get(k, 0), r[0][5].net)
    ours = {q['dst'] for q in state.get('lines', []) if q.get('state') == 'running'}
    for (g, j, _), net in seen.items(): q = hub.setdefault(g, {}); q[j] = q.get(j, 0) + net * (SAME if j in ours else 1)
    for m, cargo in {(r[0][2]['id'], r[0][1]) for r in rows}:
        mine = [r for r in rows if (r[0][2]['id'], r[0][1]) == (m, cargo)]
        if is_town(mine[0][0][2]): out += mine; continue  # people travel anywhere
        shared = [r for r in mine if r[0][3]['id'] in goals.get(str(cargo), []) and not hopeless(r)]
        if not goals.get(str(cargo)):  # the first line of a cargo goes where most of its sources would earn well, so that they can join it
            here = {k: v for k, v in hub.get(cargo, {}).items()}; out += [r for r in mine if here.get(r[0][3]['id'], 0) >= (HUB if together else 0) * max(here.values(), default=0)]; continue
        if not shared: out += mine; continue  # it cannot be reached, so another destination is better than none
        best, here = max([r for r in mine if not hopeless(r)], key=lambda r: r[0][5].net), max((r[0][5].net for r in shared), default=0)
        if here >= TOGETHER * best[0][5].net: out += shared; continue
        say(f"  {best[0][2]['name']} does not go to the shared destination: there it would earn " + (f'about {here:,.0f} a year' if shared else 'nothing')
            + f", at {best[0][3]['name']} about {best[0][5].net:,.0f}."); out += [r for r in mine if r not in shared and here < TOGETHER * r[0][5].net]  # only what is clearly better, not just any other place
    return out


def fresh(state):
    """A company without a line that runs: it has no income, so its first line cannot wait."""
    return not any(q['state'] == 'running' for q in state['lines'])


def survey(c, world, count, say):
    """Really plan and price the best freight routes. A company with money enough for all of them plans in the background, and builds what is ready."""
    global background
    background = flush(world) and not fresh(load())  # without any line there is nothing else to do meanwhile
    try: return _survey(c, world, count, say)
    finally: background = False


LEFT = 200  # units a month that nobody collects: from here on the log tells why a rich company builds no line for them
HEAP, LINES = 1500, 3  # so much at a station gives the lowest rating for waiting cargo; and the most lines for one cargo of a source


def crowded(world, lines):
    """{(source, cargo)} that may get one more line with a station of its own: money lies idle, and for years a heap has lain at every station it has."""
    if not swims(world): return set()
    here, goods, today, mine = world.places(), {s['id']: s['cargo'] for s in world.stations}, day_of(world.status), collections.defaultdict(list)
    for q in lines:
        if q['state'] not in ('given up', 'moved', 'closing', 'ending') and not isinstance(q['src'], str): mine[q['src'], q['cargo']].append(q)
    def full(q):
        made = world.usual(here[q['src']], q['cargo']) if here[q['src']].get('turns') else next((p[1] for p in here[q['src']]['produces'] if p[0] == q['cargo']), 0); g = next((g for g in goods.get((q.get('stations') or [None])[0], []) if g[0] == q['cargo']), None)
        return (q['state'] == 'running' and not q.get('trouble') and not q.get('settle') and today - q.get('added', 0) > 2 * 365 and world.status['year'] - (q.get('started') or [0])[0] > 2
                and bool(made and g) and g[2] < 60 and g[1] > max(HEAP, made))  # a month of output, and it stays
    out = set()
    for k, qs in mine.items():
        qs = [q for q in qs if q['state'] != 'running' or trains_of(world, q)]  # an old line without trains takes nothing
        if k[0] in here and qs and len(qs) < LINES and all(map(full, qs)): out.add(k)
    return out


_heaps = {}  # source: what was logged already about a second line for it, without the amounts


def tell_crowded(world, more, rows, say):
    """A say() that also writes in the log what becomes of a second line for a source with a heap: a rich company says little about lines it does not build."""
    here = world.places(); names = {here[s]['name']: world.cargos[g]['name'] for s, g in more}
    def log(name, text):
        known = re.sub(r'\d+', '', text)
        if known not in _heaps.setdefault(name, set()): _heaps[name].add(known); w.log(f'New line for {name}: {text}')
    for (s, g) in more:
        n = sum(r[2]['id'] == s and r[1] == g for r, _ in rows); log(here[s]['name'], f'{n} routes to look at') if not n or here[s]['name'] not in _heaps else None
    def both(text):
        say(text)
        for name, cargo in names.items():
            if f'{cargo}: {name} (' in text or f'  {name} does not go' in text: log(name, text.strip())
    return both


def modern(world, rows):
    """For a company that can pay for it: of every route only the fastest rail type that earns about as much as the best one. By return on its price old track always wins,
    because one source gives the same cargo to both; but the line has to be converted later, for more money and while its trains stand still."""
    if not flush(world): return rows
    groups = collections.defaultdict(list)
    for q in rows: groups[q[0][1], q[0][2]['id'], q[0][3]['id']].append(q)
    out = []
    for g in groups.values():
        most = max(r[5].net for r, _ in g); good = [q for q in g if q[0][5].net >= ALIKE * most and q[0][5].need <= world.spendable / 2]
        out.append(max(good, key=lambda q: (q[0][5].engine['speed'], q[1])) if good else max(g, key=lambda q: q[0][0]))
    return out


def _survey(c, world, count, say):
    grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); _, free, _ = planner.masks(grid)
    state_now = load(); known = state_now['lines']; served = {(q['src'], q['cargo']) for q in known if q['state'] not in GONE and not q.get('empty') and not (q.get('trouble') and q.get('refused'))} - (more := crowded(world, known)); tried = {(q['src'], q['dst'], q['cargo']) for q in known}
    ends = [(q[k], q['cargo']) for q in known if q['state'] != 'given up' for k in ('src', 'dst')]
    rows = [(r, t) for t in world.railtypes() for r in rough(world, track_price(c, grid, free, t), t, [full_length(world)], ends)
            if (is_town(r[2]) or (r[2]['id'], r[1]) not in served and ((r[2]['id'], r[1]) in more or not options.ask('gather', 'held', state_now, r[2]['id'], r[1], r[3]['id'], world))) and (r[2]['id'], r[3]['id'], r[1]) not in tried]
    left = {(i['id'], g) for g, i, _, made in world.routes() if made >= LEFT} - served if flush(world) else set()  # nobody collects it: the log must say why
    say = tell_crowded(world, more | left, rows, say); rows, found, closed = one_goal(world, rows, say), [], reserved()
    began, limit, asked, first = time.time(), 6 if flush(world) else 20, 0, fresh(state_now)
    if first: rows = modern(world, rows)
    rows = sorted(rows, key=lambda q: (first and is_town(q[0][2]), -q[0][0])); world.unseen, waits, full = 0, set(), set()  # the first line carries freight: a large town seldom has room
    if background:  # the best few destinations of every source: planning them all would take hours. One that could not be built does not take the place of the next best
        many, few = collections.Counter(), []
        for q in rows:
            k = q[0][2]['id'], q[0][1]; many[k] += not (no := hopeless(q))
            if no or many[k] <= PLACES: few.append(q)
        rows = few
    for n, (r, t) in enumerate(rows):
        if time.time() - asked > 2: MEANWHILE(); asked = time.time()  # not once a line is chosen: then the money is meant for that
        took = time.time() - began
        if len(found) >= count or took > 3 * limit and (found or not first) or took > limit and any(d.offer.net * patience(world) > d.offer.capital for d in found):
            world.unseen += len(rows) - n if len(found) < count else 0; break  # act first: planned routes are kept, the next look goes on from here
        _, cargo, i, j, amount, guess = r
        if is_town(i) and full & {i['id'], j['id']}: continue  # a town without room for a station has none for the next route either
        try: d = priced(c, world, grid, t, cargo, i, j, amount, guess, closed)
        except Later: world.unseen += 1; waits.add((i['id'], cargo)); continue
        if (i['id'], cargo) in waits: world.unseen += 1; continue  # a better destination for the same cargo is still being planned
        name = f"  {world.cargos[cargo]['name']}: {i['name']} ({amount:.0f} a month) - {j['name']}"
        if isinstance(d, str):
            say(f"{name}: {d}"); full |= {q['id'] for q in (i, j) if is_town(i) and d == f"no flat free station site within 15 tiles of {q['name']}"}; continue
        say(f"{name}, {d.plan['stats']['distance']} tiles: costs about {d.offer.capital:,.0f}, earns about {d.offer.net:,.0f} a year ({d.rate:.0%}). {d.offer.words()}")
        found.append(d)
    return found


def reserved(world=None):
    """Tiles kept free for the second lane of our single-track lines and for larger stations. A company that can pay for every line
    keeps no lanes free: a new line that goes there now earns more than a lane that may never come."""
    lanes = world is None or not flush(world)
    out = set(map(tuple, options.ask('stations', 'kept_land', default=())))
    for q in load()['lines']:
        f = config.DATA / f"mainline_{q['id']}.json"
        if q['state'] != 'given up' and q.get('hook') and q['state'] != 'running':  # a hook-up that is not finished: its land is still needed, and giving it up clears that land
            h = config.DATA / 'merge' / f"{q['hook']}.json"; out |= {tuple(s['args']['tile']) for s in json.loads(h.read_text(encoding='utf-8')).get('steps', []) if 'tile' in s['args']} if h.exists() else set()
        if not lanes or q['state'] == 'given up' or not f.exists(): continue
        main = json.loads(f.read_text(encoding='utf-8'))
        if not q['double'] and (p := config.DATA / f"line_{q['id']}.json").exists():  # the second lane also needs the track in front of both stations
            out |= {tuple(s['args']['tile']) for s in json.loads(p.read_text(encoding='utf-8'))['steps'] if 'tile' in s['args']}
        for name, lane in main['lanes'].items():
            if name not in main['built']: out |= {planner.step(p[:2], p[2], k) for p in lane for k in (range(p[4] + 2) if p[4] else (0,))}
    return out


# -- the main line ----------------------------------------------------------
NEAR = 30         # tiles: a source this close to the main line can be hooked on


def joining(world, state, main):
    """Ids of the sources without a line that could join a main line for the money there is, the most promising first."""
    lane = np.array([p[:2] for p in main['lanes']['out']]); ends = [s['tile'] for s in main['stations'][:2]]; rt = main['railtype']; best = {}
    taken = {(q['src'], q['cargo']) for q in state['lines'] if q['state'] not in GONE} - stranded(state['lines']); price = state.get('track_price', 300)
    for g, i, j, amount in world.routes():
        if (i['id'], g) in taken or min(apart(j, {'tile': t}) for t in ends) > 25: continue
        away = int(np.abs(lane - np.array(i['tile'])).sum(1).min())
        if away > NEAR + 10 or apart(i, j) < 20: continue
        o = economy.best(o for o in economy.offers(world, rt, g, amount, apart(i, j), apart(i, j) * 1.15, lambda double: price * (away * 2.9 + 60), main['train_length']) if o.double)
        if o and o.net > 0: best[i['id']] = max(best.get(i['id'], 0), o.net)
    return sorted(best, key=lambda i: -best[i])


def set_goal(state, cargo, place):
    """Remember where a cargo goes from now on."""
    known = state.setdefault('goals', {}).setdefault(str(cargo), [])
    if place not in known: known.append(place)


SAVE = 60         # days: how long the bot saves at most for a better line. With 120 it kept 200,000 for months while mines that pay back almost as fast were waiting


def choose(c, world, say=print, most=3, memory=None, versus=math.inf):
    """The lines that together earn most for the money there is, and why. No line when saving a little for a better one pays more."""
    today = day_of(world.status); goal = (memory or {}).get('goal')
    if goal and today - goal['day'] >= SAVE: del memory['goal']; memory['waited'] = True; goal = None  # long enough: now the best that can be paid
    if memory is not None and not memory.get('waited'): world.ahead = max(0, daily(world)) * (SAVE - (today - goal['day'] if goal else 0))
    say('Lines:'); found = survey(c, world, 12 if 'main' in load() else 24, say)  # the first choice matters most
    if not found: return [], 'No line can be built with this money.'
    if 'main' not in load() and (whole := options.ask('gather', 'first', c, world, found, say)): return [whole[0]], whole[1]
    if 'main' not in load():
        # The first lines: long double ones that can be filled with trains and take other sources later, judged on what they earn themselves.
        good = [d for d in found if any(o.double and o.net > GOOD * o.capital for o in d.offers)]
        for d in good: d.offers = [o for o in d.offers if o.double]
        for d in found: d.offers = [dataclasses.replace(o, bonus=0) for o in d.offers]
        found = good or found
    # Later a single line is fine when that is what pays back fastest: the lane beside it stays free, and it is laid as soon as cargo waits.
    groups = {}
    for d in found: groups.setdefault((d.src['id'], d.cargo), []).append(d)
    rows = [[o for d in g for o in d.offers] for g in groups.values()]; owner = {id(o): d for g in groups.values() for d in g for o in d.offers}
    picks = []
    for _, o in economy.combine(rows, world.spendable, most): d = owner[id(o)]; d.offer = o; picks.append(d)
    picks.sort(key=lambda d: -d.rate); income = daily(world)
    if goal:  # once chosen it stays the goal at the price it had, or its price would grow along with the money
        d = next((d for d in found if (d.src['id'], d.dst['id'], d.cargo) == goal['key']), None)
        fits = [o for o in d.offers if o.need <= world.spendable and o.payback < patience(world)] if d else []
        if not d: memory.pop('goal')
        elif fits and (world.spendable >= goal['need'] or max(o.capital for o in fits) >= .97 * goal['price']):
            if min(o.payback for o in fits) < versus: d.offer = max(fits, key=lambda o: o.worth); return [d], f"The money saved for {d.src['name']} - {d.dst['name']} is there."
        elif picks and income > 0 and goal['payback'] + (goal['need'] - world.spendable) / income / 365 >= .9 * picks[0].offer.payback: memory.pop('goal')  # what can be built today is nearly as good by now
        elif goal['payback'] < versus and income > 0 and world.spendable < goal['need']:
            memory['short'] = max(1_000, goal['need'] - world.spendable)
            return [], f"Saving about {(goal['need'] - world.spendable) / income:.0f} more days for {d.src['name']} - {d.dst['name']}: {goal['price']:,.0f}, the goal since {today - goal['day']:.0f} days."
    if world.ahead and not (memory or {}).get('goal'):  # everything on one scale: years until the price is back, the time to save for it included
        wait = lambda o: (o.need - world.spendable) / income / 365
        # Never for a line that can be started now with fewer trains: the rest follows, and otherwise its price keeps growing along with the money.
        ready = {(d.src['id'], d.cargo) for d in found for o in d.offers if o.need <= world.spendable and o.payback < patience(world)}
        dear = [(o.payback + wait(o), wait(o) * 365, o, d) for d in found for o in d.offers if (d.src['id'], d.cargo) not in ready and o.payback < patience(world) and world.spendable < o.need <= world.spendable + world.ahead]
        if dear and min(dear, key=lambda q: q[0])[0] < min(.9 * picks[0].offer.payback if picks else math.inf, versus):
            pay, days, o, d = min(dear, key=lambda q: q[0]); memory['goal'] = {'key': (d.src['id'], d.dst['id'], d.cargo), 'price': o.capital, 'need': o.need, 'payback': o.payback, 'day': today}; memory['short'] = max(1_000, o.need - world.spendable)
            return [], (f"Saving about {days:.0f} days for {d.src['name']} - {d.dst['name']}: {o.capital:,.0f}, earns about {o.net:,.0f} a year and is back in {pay:.1f} years"
                        + (f"; {picks[0].src['name']} - {picks[0].dst['name']} for {picks[0].offer.capital:,.0f} would take {picks[0].offer.payback:.1f}." if picks else '.'))
    if picks and picks[0].offer.payback > versus: return [], 'No line pays back faster than what can be done on the lines there are.'
    if not picks: return [], 'No line would earn enough to be worth its price.'
    return picks, 'Best return for the money there is now' + (f': {len(picks)} lines together earn more than one.' if len(picks) > 1 else '.')


# -- acting -----------------------------------------------------------------
def load(): return json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {'lines': []}
def save(state):
    tmp = STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(state, indent=1, default=w.plain), encoding='utf-8'); tmp.replace(STATE)


class Crew(lines.Pipe):
    """The normal builder with all its guards, told which train to buy."""
    pick = None
    def choose(self, railtype, length, *_):
        p = self.pick; e = {q['id']: q for q in self.c.engines()}
        if p['engine'] not in e or p['wagon'] not in e: raise Halt('failed', 'the chosen engine or wagon is no longer for sale')
        return {'engine': e[p['engine']], 'pax': e[p['wagon']], 'mail': None, 'max_parts': p['wagons']}
    def wagon_list(self, pick, engine_parts): return [pick['pax']] * pick['max_parts']


def crew(c, budget, reserve):
    return Crew(c, int(budget), company=config.COMPANY, server=config.SERVER, live=True, dry_run=False, reserve=int(reserve),
                log_file=config.DATA / f'build_log_{config.PORT}.jsonl', stop_file=config.STOP)


def unneeded(world):
    """What the bank may have back when nothing is worth building now. Half of the largest loan stays at hand: the interest is small, and the next line comes within months."""
    return world.spendable - .5 * world.most_loan


def bank(b, amount):
    """Borrow (positive) or repay (negative) with the buttons of the finance window, and wait until it is booked."""
    s = b.c.status(); step = s['loan_interval']; want = math.ceil(amount / step) * step if amount > 0 else int(-amount // step * step)
    want = min(want, s['max_loan'] - s['loan'] if amount > 0 else s['loan'])
    if want <= 0: return 0
    r = b._post({'name': 'borrow' if amount > 0 else 'repay', 'args': {'amount': int(want)}})
    if not r.get('ok'): raise Halt('failed', r.get('error'))
    goal = s['loan'] + (want if amount > 0 else -want)
    if not b._wait(lambda: b.c.status()['loan'] == goal): raise Halt('uncertain', 'the bank did not answer')
    w.log('borrowed' if amount > 0 else 'repaid', f'{want:,}, loan now {goal:,}')
    return want


def open_line(world, choice, state):
    """Write the decision down before the first command, so that it can be finished after an interruption."""
    o, n = choice.offer, max((q['id'] for q in state['lines']), default=0) + 1
    main = choice.plan['mainline'] | {'id': n, 'built': [], 'stations': choice.plan['stations']}
    line = {'id': n, 'state': 'building', 'cargo': choice.cargo, 'src': choice.src['id'], 'dst': choice.dst['id'], 'a': choice.src['name'], 'b': choice.dst['name'],
            'double': o.double, 'trains': o.trains, 'train': {'engine': o.engine['id'], 'wagon': o.wagon['id'], 'wagons': o.wagons}, 'train_cost': o.train_cost,
            'capital': round(o.capital), 'expected': round(o.net), 'before': [v['id'] for v in world.trains], 'started': [world.status['year'], world.status['month']]}
    (config.DATA / f'line_{n}.json').write_text(json.dumps(choice.plan), encoding='utf-8')
    (config.DATA / f'mainline_{n}.json').write_text(json.dumps(main), encoding='utf-8')
    state['lines'].append(line); save(state); return line


def orders(line, plan):
    """Wait for a full load at the first station, pass the depot for service, unload at the other end. Between towns the trains wait only where ratings.py found that it pays."""
    a, z = line['stations']; full, end = ({'full_load': True} if i in ((line['stations'] if economy.TOWN_WAIT else line.get('waits', [])) if isinstance(line['src'], str) else [a]) else {} for i in (a, z))
    service = [] if cut_off(plan) else [{'name': 'order_service', 'args': {'tile': plan['stations'][0].get('service') or plan['stations'][0]['depot']}}]
    return [{'name': 'order_station', 'args': {'station': a} | full}, *service, {'name': 'order_station', 'args': {'station': z} | end}]


LANE_REST = 730   # days before a second lane that found no room is tried again
LANE_YEARS = 8    # a second lane along a long way round must earn its price and that of its trains back in so many years at most


def no_lane(world, q):
    """Did its second lane find no room lately? Older notes say only True: those may be tried at once."""
    return bool(q.get('no_double')) and day_of(world.status) - int(q['no_double']) < LANE_REST


def around(c, world, b, line, failures):
    """Another way for the second lane when something stands on the planned one. Returns (plan, estimate) or None; the first lane stays as it is."""
    plan = json.loads((config.DATA / f"line_{line['id']}.json").read_text(encoding='utf-8'))
    if 'mainline' not in plan: return None
    sites = [w.site_of(s) for s in plan['stations']]; grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); blocked = set()
    speed = max((e['speed'] for e in world.engines if e['id'] == line['train']['engine']), default=0); old = sum(p[4] + 1 for p in plan['mainline']['lanes']['out'])
    rich = swims(world)  # what the line once cost says nothing when money lies idle: then only the length of the way round counts
    for attempt in range(25 if rich else 8):
        blocked |= {tuple(f['tile']) for f in failures}; new = planner.second_lane(grid, plan, sites, blocked, world.bridges, speed)
        long = sum(p[4] + 1 for p in new['mainline']['lanes']['back']) if new else 0
        if not new or long > 1.7 * old + 20: return None
        stands(world, new, line); e = b.estimate([q for q in new['steps'] if q['name'] != 'station'])
        if not e['failures']: return (new, e) if rich and e['cost'] <= world.spendable / 100 or long <= 1.4 * old + 20 and e['cost'] <= 2 * track_cost(line) + 30_000 or e['cost'] <= line.get('lane_worth', 0) * 2 * old / (old + long) else None  # a longer way back makes a longer round
        if {tuple(f['tile']) for f in e['failures']} <= blocked: return None
        failures = e['failures']


def keep_single(line, reason, state, today=0):
    w.log(f"{line['a']} - {line['b']}: no room for the second lane ({reason}), it stays single track")
    line.pop('doubling', None); line.update(state='running', double=False, trains=1, no_double=today or True); save(state)


def stands(world, plan, line):
    """Do both stations of a line exist? Known by id: one that grew has another corner and size than planned, so the plan gets the corner of now."""
    where = {q['id']: q['tile'] for q in world.stations}; ids = line.get('stations') or []
    if len(ids) != 2 or not all(i in where for i in ids): return False
    plan['stations'] = [p if p.get('part') is not None else p | {'tile': where[i]} for p, i in zip(plan['stations'], ids)]; return True


def build(c, line, state):
    """Build or finish a line: money, track, trains. Everything that is already there is left alone."""
    plan = json.loads((config.DATA / f"line_{line['id']}.json").read_text(encoding='utf-8'))
    steps = plan['steps'] if line['double'] else single(plan); world = World(c)
    if stands(world, plan, line): steps = [q for q in steps if q['name'] != 'station']
    b = crew(c, 0, world.reserve); b.use(plan); b.pick = line['train']
    ours = trains_of(world, line) if 'stations' in line else []
    e = b.estimate(steps); todo = e['cost'] * 1.06 + 150 * e['unpriced']
    if e['failures'] and line.get('doubling'):
        if not (new := around(c, world, b, line, e['failures'])): keep_single(line, e['failures'][0]['error'], state, day_of(world.status)); return
        plan, e = new; steps = [q for q in plan['steps'] if q['name'] != 'station']; todo = e['cost'] * 1.06 + 150 * e['unpriced']; b.use(plan)
        f = config.DATA / f"mainline_{line['id']}.json"; f.write_text(json.dumps(json.loads(f.read_text(encoding='utf-8')) | plan['mainline']), encoding='utf-8')
        (config.DATA / f"line_{line['id']}.json").write_text(json.dumps(plan), encoding='utf-8'); w.log(f"{line['a']} - {line['b']}: the second lane goes around what stands in its way, for about {todo:,.0f}")
    if e['failures'] and not any(b.exists(q) for q in steps if q['name'] == 'station'): line['state'] = 'given up'; line['reason'] = e['failures'][0]['error']; save(state)
    if e['failures']: raise Halt('failed', e['failures'][0]['error'], tile=e['failures'][0]['tile'])
    trains = max(0, line['trains'] - sum(not v['stopped'] for v in ours)) * line['train_cost']
    b.budget = int((todo + trains) * 1.25 + 5_000)
    if (short := todo + trains + world.reserve - world.money) > 0:
        if short > world.borrowable: raise Halt('budget', f'{short:,.0f} more is needed than there is, and the bank lends only {world.borrowable:,}')
        bank(b, short)
    def named():
        if not line.get('stations'):
            ids = {tuple(s['tile']): s['id'] for s in c.stations()}; line['stations'] = [ids[tuple(s['tile'])] if s.get('part') is None else s['part'] for s in plan['stations']]; save(state)
    if any(s.get('foot') for s in plan['stations']):  # what can be refused comes first, before the track is paid for
        first = b.build(dict(plan, steps=[q for q in steps if q['name'] == 'station'])) if not line.get('stations') else {'status': 'done'}
        if first['status'] == 'done':
            try: named(); lay_feet(b, plan, line); steps = [q for q in steps if q['name'] != 'station']  # with a tile more they no longer look as planned
            except Halt as h:
                if h.status == 'failed' and not ours and not any(b.exists(q) for q in steps if q['name'] == 'track'): scrap(b, plan); line.pop('stations', None); line['state'] = 'given up'; line['reason'] = h.reason; save(state)
                raise
    r = b.build(dict(plan, steps=steps)); w.log('track', r['status'], 'built', r.get('built'), 'spent', r['spent'], r.get('reason', ''))
    if r['status'] != 'done':
        if r['status'] == 'failed' and line.get('doubling'): lines.scrap(b); keep_single(line, r.get('reason'), state, day_of(world.status)); return
        if r['status'] == 'failed': scrap(b, plan); line['state'] = 'given up'; line['reason'] = r.get('reason'); save(state)
        raise Halt(r['status'], r.get('reason'), tile=r.get('avoid'))
    f = config.DATA / f"mainline_{line['id']}.json"; main = json.loads(f.read_text(encoding='utf-8'))
    main['built'] = ['out', 'back'] if line['double'] else ['out']; f.write_text(json.dumps(main), encoding='utf-8')
    named(); stands(World(c), plan, line); save(state)
    if (sid := plan['stations'][1].get('part')) is not None and not line.get('doubling'): options.ask('stations', 'give', sid, footprint(plan)); w.log(f"{line['a']} has platforms and tracks of its own at the station of {line['b']}, which is larger now.")
    now, stops = World(c), orders(line, plan); ours = trains_of(now, line)
    cap = line['train']['wagons'] * next((e['capacity'] for e in now.engines if e['id'] == line['train']['wagon']), 0)
    for v in ours: b._start(v['id'])
    if line.get('doubling') and ours and line['trains'] > len(ours):  # see settle()
        line['settle'] = {'more': line['trains'] - len(ours), 'since': day_of(now.status), 'at': {str(v['id']): v['tile'] for v in ours}}; line['trains'] = len(ours)
        line.pop('doubling'); line.update(state='running', spent=line.get('spent', 0) + b.spent); save(state); w.log('New trains follow as soon as the old ones run by the new signals.'); return
    if 0 < (free := now.limits['trains'] - len(now.trains)) < line['trains'] - len(ours): line['trains'] = len(ours) + free; w.log(f"{line['a']} - {line['b']} starts with {line['trains']} trains: the server allows no more")
    if (missing := line['trains'] - len(ours)) > 0:
        # A template is copied and not counted as bought, so ask for exactly what is missing.
        t = b.trains(plan, missing, template=template(now, line, cap), stops=stops); w.log('trains', t['status'], t['trains'], t.get('reason', ''))
        if b.stuck: line['trains'] = len(trains_of(World(c), line)); w.log(f"{line['a']} - {line['b']} gets no more trains for now. The track stays, and the bot goes on with other work.")  # else it would halt here for ever
        elif t['status'] != 'done': raise Halt(t['status'], t.get('reason'))
    line.pop('doubling', None); line.update(state='running', spent=line.get('spent', 0) + b.spent); save(state)


def finish(c, line, state):
    """Go on with a line that is not running yet, by whoever started it."""
    if not line.get('hook'): return build(c, line, state)
    m = options.module('hook', 'resume')
    if not m: raise Halt('refused', 'hook.py is missing, so the open hook-up cannot be finished')
    import merge, move
    m.resume(c, line, state, move.waits(line['id']) and bool(merge.State.load(line['hook']).get('own')))


def unpaid(world, q):
    """Days since a train of this line was last paid, when that is longer than two round trips and filling a train twice; else 0. Whatever the cause: such a line gets nothing more."""
    today, mine = day_of(world.status), {str(v['id']): [v['profit'], v['profit_last']] for v in trains_of(world, q)}; old = q.get('earned') or {}
    paid = any(now > old[i][0] if last == old[i][1] else now > 0 or last > old[i][0] for i, (now, last) in mine.items() if i in old)  # on 1 January this year becomes last year
    if paid or not mine or not set(mine) & set(old) or q['id'] in world.converting: q['paid'] = today
    q['earned'] = mine; f = config.DATA / f"line_{q['id']}.json"
    far = json.loads(f.read_text(encoding='utf-8'))['stats']['distance'] if f.exists() else 100
    slow = min((e['speed'] for e in world.engines if e['id'] in {v['engine'] for v in trains_of(world, q)}), default=64); days = today - q['paid']
    made = max((p[1] for i in world.industries if i['id'] == q['src'] for p in i['produces'] if p[0] == q['cargo']), default=0)
    fill = 30 * max((v.get('room', 0) for v in trains_of(world, q)), default=0) / (.4 * made) if made and len(mine) < 3 else 0  # one train at a small source waits for months
    return days if days > max(120, 2 * (2.4 * far / (economy.TILES_A_DAY * slow * .85) + 30 + min(fill, 180))) else 0


def watch(c, state, last):
    """Report once a game month, and notice industries that closed or make nothing any more."""
    s = c.status(); now = (s['year'], s['month'])
    if now == last: return now
    world = World(c); remember(world); y, old = world.year(), world.year(1); goods = {q['id']: q['cargo'] for q in world.stations}
    here = world.places()
    for q in state['lines']:
        if q['state'] != 'running': continue
        if q['dst'] is None:  # a hook-up to a station that serves more than one place, or a town: by name, or as the other line that ends there with this cargo
            q['dst'] = next((k for k, p in here.items() if p['name'] == q['b']), None) or next((p['dst'] for p in state['lines'] if p['dst'] is not None and p['cargo'] == q['cargo'] and p.get('stations') and q.get('stations') and p['stations'][-1] == q['stations'][-1]), None)
            if q['dst'] in here: q['b'] = here[q['dst']]['name']
        i, j = here.get(q['src']), here.get(q['dst']); made = next((p[1] for p in i['produces'] if p[0] == q['cargo']), 0) if i else 0
        trouble = f"{q['a']} has closed" if not i or i['name'] != q['a'] else f"{q['b']} has closed" if q['dst'] is not None and (not j or j['name'] != q['b']) else f"{q['a']} makes nothing any more" if not made and not world.usual(i, q['cargo']) else ''
        if not trouble and accept.missing(world, q): trouble = f"{q['b']} does not accept {world.cargos[q['cargo']]['name']} any more"
        idle = unpaid(world, q)
        if trains_of(world, q) or not q.get('stations'): q.pop('bare', None); q.pop('empty', None)
        else: q['empty'] = day_of(s) - q.setdefault('bare', day_of(s)) > 365
        if not trouble and idle: trouble = q['trouble'] if 'no income' in q.get('trouble', '') else f"no income for {idle} days"
        if not accept.missing(world, q): q.pop('shut', None)
        elif 'shut' not in q: q['shut'] = s['tick'] - ((day_of(s) - q.get('paid', day_of(s))) * accept.DAY if 'does not accept' in q.get('trouble', '') else 0)  # an older version did not write it down
        if trouble != q.get('trouble', ''):
            q['trouble'] = trouble
            if not trouble: q.pop('refused', None)
            goal = state.get('goals', {}).get(str(q['cargo']), [])
            if trouble and q['dst'] in goal and (not j or j['name'] != q['b']): goal.remove(q['dst'])  # the next lines choose another one
            save(state)
            w.log(f"{q['a']} - {q['b']}: {trouble}. It gets no more trains; nothing is sold without asking you." if trouble else f"{q['a']} - {q['b']} works again.")
        if 'no income' in trouble and not config.STOP.exists() and accept.apart_from_source(c, world, q):
            options.ask(None, accept.widen, c, world, q, crew, day_of(s), True); save(state)
        if not trouble and s['month'] in (1, 4, 7, 10) and not config.STOP.exists(): options.ask(None, accept.strengthen, c, world, q, crew)
        if 'does not accept' in trouble and not config.STOP.exists():
            options.ask(None, accept.widen, c, world, q, crew, day_of(s))
            if q.get('refused') and q['dst'] in (goal := state.get('goals', {}).get(str(q['cargo']), [])): goal.remove(q['dst'])
            save(state)
    save(state)
    for q in state['lines']:
        if q['state'] == 'running' and s['month'] == 1 and (not q.get('per_train') or q['per_train'][-1][0] < s['year']):
            full = [v['profit_last'] for v in trains_of(world, q) if v.get('age', 999) > 400]
            if full: q['per_train'] = [*q.get('per_train', []), [s['year'], len(trains_of(world, q)), round(sum(full) / len(full))]][-3:]; save(state)
    row = {'year': s['year'], 'month': s['month'], 'cash': world.money, 'loan': world.loan, 'trains': len(world.trains), 'income': y['income'],
           'costs': y['costs'], 'built': y['built'], 'result_last_year': old['result'],
           'delivered': world.delivered,  # units of all cargo: this quarter, then the four before it
           'train_profit': sum(v['profit'] for v in world.trains), 'train_profit_last': sum(v['profit_last'] for v in world.trains)}
    with open(config.DATA / 'history.jsonl', 'a', encoding='utf-8') as f: f.write(json.dumps(row) + '\n')
    waiting = ', '.join(f"{g[1]} waiting at {q['a']} ({g[2]}% rating)" for q in state['lines'] if q.get('stations') for g in goods.get(q['stations'][0], []) if g[0] == q['cargo'])
    w.log(f"{s['month']}-{s['year']}: cash {world.money:,}, loan {world.loan:,}, {len(world.trains)} trains, income {y['income']:,}, costs {y['costs']:,}, "
          f"trains earned {row['train_profit']:,} this year, {row['train_profit_last']:,} last year; {waiting}")
    return now


# -- growing ----------------------------------------------------------------
def patience(world):
    """Years in which something must earn its price back: few while money is short, more when cash lies idle."""
    years = by_cash(world)
    if EMPTY is None or not flush(world): return years
    return min(LASTS, years + max(0, day_of(world.status) - EMPTY) / IDLE_YEAR)


def by_cash(world):
    have = world.spendable / world.most_loan
    return 4 if have < 3 else 8 if have < 6 else 12  # a train runs for 15 years, track lasts


EMPTY = None      # the day since which looks have found nothing to spend the money on
IDLE_YEAR = 30    # days of idle money for which something may take a year longer to earn its price back
World.limit = staticmethod(lambda world: patience(world) if world.spendable >= 3 * world.most_loan or EMPTY is not None and flush(world) else None)


def spent(world, price, payback):
    """Something good took a good part of the money, so there is no reason to settle for less any more."""
    global EMPTY
    if payback < by_cash(world) and price > .1 * world.spendable: EMPTY = None


def swims(world):
    """So much money that nothing can be built with it: then it is better spent on anything that earns a little than kept."""
    return world.spendable > IDLE * world.most_loan


def limit_for(world, o):
    """The years in which this option must earn its price back. What makes existing lines better may take as long as it lasts when money lies idle."""
    if o.maker == 'renewal' and o.data.get('kind') == 'rail' and o.data['railtype'] > 1 and (swims(world) or flush(world)): return math.inf  # renewal.rails() has counted wear and price already
    if o.kind == 'statue': import ratings; return max(ratings.STATUE_YEARS, patience(world))  # it stays for good, and a better rating makes the mine grow
    return LASTS if o.maker in ('renewal', 'stations', 'longer', 'ratings') and swims(world) else patience(world)


def day_of(s): return s['year'] * 365 + s['month'] * 30 + s['day']
def trains_of(world, line):
    if any('stops' not in v for v in world.trains): raise Halt('refused', 'the bot client is too old to tell which train runs where: build it again')
    return [v for v in world.trains if runs(v, line)]


def track_cost(q): return q.setdefault('track_cost', max(5_000, q['capital'] - q['trains'] * q['train_cost']))



def stuck(world, line, end=None):
    """Why a line must not get more trains now, or ''. Trains that stand in a station are loading and do not count. end: only look at trains waiting near this station."""
    inside = lambda t: any(s['tile'][0] <= t[0] < s['tile'][0] + s.get('w', 1) and s['tile'][1] <= t[1] < s['tile'][1] + s.get('h', 1) for s in world.stations)
    mine = trains_of(world, line); still = [v for v in mine if not v['stopped'] and v.get('speed') == 0 and not inside(v['tile'])]
    # A breakdown is over in a few days: only what stays on the same tile longer counts.
    now = day_of(world.status); old = line.get('still', {}); line['still'] = new = {str(v['id']): old[str(v['id'])] if old.get(str(v['id']), [0])[0] == list(v['tile']) else [list(v['tile']), now] for v in still}
    still = [v for v in still if now - new[str(v['id'])][1] >= 10]
    if end is not None:
        ends = {s['id']: s['tile'] for s in world.stations if s['id'] in line.get('stations', [])}
        away = lambda v, i: sum(abs(v['tile'][k] - ends[i][k]) for k in (0, 1))
        still = [v for v in still if end in ends and away(v, end) <= 45 and away(v, end) == min(away(v, i) for i in ends)]
        return f'{len(still)} of {len(mine)} trains wait before the entry' if len(still) >= 2 and len(still) * 4 >= len(mine) else ''
    if len(still) >= 2 and len(still) * 4 >= len(mine): return f'{len(still)} of {len(mine)} trains stand still on the line'
    old = line.get('per_train', [])
    if len(old) >= 2 and old[-1][1] > old[-2][1] and old[-1][2] < .7 * old[-2][2]: return 'its trains earn much less each since there are more of them'
    return ''


QUEUED = 5  # days that a train which is done may wait before it leaves


def no_way_out(line):
    """Why more trains would only wait longer, or '': trains that are done at one of its stations cannot leave. Without a number in it, so that it is told once."""
    return next(('trains that are done cannot leave the station, the track away from it is full' for s in line.get('stations') or () if options.ask('stations', 'held_up', s, default=0) >= QUEUED), '')


def pace(world, state, line):
    """(speed, slow ones): what a new train on the track of this line must at least do, and the trains there that hold up the others.

    Trains cannot pass each other, so one slow engine sets the speed for all lines that share the track.
    """
    speed = {e['id']: e['speed'] for e in world.engines}; ends = set(line.get('stations', []))
    mates = {v['id']: v for q in state['lines'] if q['state'] == 'running' and ends & set(q.get('stations', [])) for v in trains_of(world, q) if not v['stopped']}
    known = {i: speed.get(v['engine'], 0) for i, v in mates.items()}; top = max(known.values(), default=0); good = [s for s in known.values() if s >= .8 * top]
    return min(good, default=0), [i for i, s in known.items() if 0 < s < .8 * top]


def fast_only(world, least):
    """The same world, in which only engines of at least this speed can be bought."""
    out = copy.copy(world); out.locomotives = lambda railtype: [e for e in world.locomotives(railtype) if e['speed'] >= least]; return out


def renews(state):
    """May old trains be replaced? That sells them. Yes in every company with lines of the bot, unless the player says no (OTTD_RENEW=0)."""
    return config.RENEW == '1' if config.RENEW else bool(state.get('own') or state.get('lines'))


def same_pace(c, world, state):
    """Replace the few slow trains on a track by the kind the others are: they hold up everything behind them."""
    m, out = options.module('renewal', 'look', 'step', 'do'), []
    if not m or not renews(state): return out
    for a in m.look(c, world, state):
        _, slow = pace(world, state, a.q); old = [v for v in a.trains if v['id'] in slow]; fit = [v for v in a.trains if v['id'] not in slow]
        if not old or not fit or a.q['id'] in world.renewing or a.q.get('trouble'): continue
        kinds = [(e['id'], g['id'] if g else None, n) for e, g, n in map(a.make, fit)]; e, g, n = max(set(kinds), key=kinds.count)
        if g is None or not a.specs[e]['for_sale'] or not a.specs[g]['for_sale']: continue
        price = sum(a.change(v, a.specs[e], a.specs[g], n, False) for v in a.trains); lag = 1 - min(a.specs[v['engine']]['speed'] for v in old) / a.specs[e]['speed']
        # Half of the lost speed counts, for the trains are not always right behind it.
        gain = .5 * lag * sum(max(v['profit_last'], v['profit']) for v in fit)
        if gain > 0 and price: out.append(options.Option('better trains', f"{a.q['a']} - {a.q['b']}: {len(old)} slow trains replaced by {a.specs[e]['name']}, which stops holding up the other {len(fit)}", price, gain, a.days, 'renewal',
                                                          {'kind': 'trains', 'lines': [a.q['id']], 'todo': {str(a.q['id']): {'engine': e, 'wagon': g, 'wagons': n}}}))
    return out


def fits(q, plan, state):
    """The platform length for the trains of a line: its shortest end, for one station may have been enlarged. A train that sticks out
    over the points cannot leave again. A hook-up ends at the station of another line, so that line knows its length."""
    q = next((o for o in state['lines'] if o['id'] == q.get('mate')), q)  # the track is that of the first line
    out = [p['length'] for p in plan['stations'][:1 if q.get('hook') else 2]]
    for o in state['lines'] if q.get('hook') and q.get('stations') else ():
        f = config.DATA / f"line_{o['id']}.json"
        if o is q or not o.get('stations') or not set(o['stations']) & set(q['stations']) or not f.exists(): continue
        ends = json.loads(f.read_text(encoding='utf-8'))['stations'][:1 if o.get('hook') else 2]
        out += [p['length'] for i, p in zip(o['stations'], ends) if i in q['stations']]
    return min(out)


def train_options(world, state, closed=()):
    """More trains where cargo piles up or is lost although trains run. The price of a single line includes the second lane, which it needs first."""
    if any(q.get('mate') for q in state['lines']): options.ask('mates', 'sync', world, state)
    out, goods, here = [], {q['id']: q['cargo'] for q in world.stations}, world.places(); closed = {*closed, *options.ask('move', 'busy', default=())}  # a line that moves gets its trains from there
    for q in state['lines']:
        if q['state'] != 'running' or q.get('trouble') or q['src'] not in here or q['id'] in closed or q.get('settle'): continue
        mine = trains_of(world, q); wagon = next((e for e in world.engines if e['id'] == q['train']['wagon']), None)
        if not mine and q.get('stations'):  # crashed or gone, while the track is paid for: the cheapest line there is
            plan = json.loads((config.DATA / f"line_{q['id']}.json").read_text(encoding='utf-8')); far, made = plan['stats']['distance'], next((p[1] for p in here[q['src']]['produces'] if p[0] == q['cargo']), 0)
            good = [o for o in economy.offers(world, plan['railtype'], q['cargo'], plan.get('supply') or made, far, far * 1.15, lambda double: 0, fits(q, plan, state), 2, both=isinstance(q['src'], str))
                    if o.double == q['double'] and o.net * patience(world) > o.capital and o.need <= world.spendable]
            if good: o = max(good, key=lambda o: o.worth); out.append(options.Option('trains', f"{q['a']} - {q['b']} has no trains left: {o.trains} new {o.engine['name']} with {o.wagons} {o.wagon['name']}", o.capital, o.net, o.first, data={'line': q['id'], 'offer': o}))
            continue
        if not mine or not wagon or no_lane(world, q) or q.get('loops'): continue  # ratings.py knows how many fit passing places
        plan = json.loads((config.DATA / f"line_{q['id']}.json").read_text(encoding='utf-8')); far, n = plan['stats']['distance'], fits(q, plan, state)
        wish = world.wishes.get(q['id'])  # its trains are being replaced: new ones are of the new kind at once
        if not q['double'] and (wish or q['id'] in world.renewing): continue  # a train on its way to the depot would lose its way by the new one-way lanes
        cap = wagon['capacity'] * q['train']['wagons']; quick = max((e['speed'] for e in world.locomotives(plan['railtype'])), default=0)
        if not quick: continue  # nothing is sold for these rails any more: renewal.py must change the rails first
        trip = 2.4 * far / (economy.TILES_A_DAY * quick * .85) + 10
        today = day_of(world.status); q['adds'] = [d for d in q.get('adds', []) if today - d < trip]
        # A few at most in one round trip, and spread over it: trains that are added together stay together and queue at both ends.
        if today - q.get('added', 0) < trip / (len(mine) + 1) or len(q['adds']) >= max(3, len(mine) // 3) + 3 * bool(q.get('heap')): continue
        both = isinstance(q['src'], str)
        waiting = min(next((g[1] for g in goods.get(s, []) if g[0] == q['cargo']), 0) for s in (q['stations'] if both else q['stations'][:1]))
        made = plan.get('supply') or next((p[1] for p in here[q['src']]['produces'] if p[0] == q['cargo']), 0)
        if here[q['src']].get('turns'): made = world.usual(here[q['src']], q['cargo'])  # a factory works in batches: only its year counts
        pairs = min(p.get('platforms', 2) for p in plan['stations'][:2]) / 2  # a larger station handles more trains
        # A mine that seldom sees a train gives little of its output, and then little waits too: what counts is how much is lost.
        rated = next((g[2] for g in goods.get(q['stations'][0], []) if g[0] == q['cargo']), None)
        weak = rated is not None and rated < WEAK and waiting >= HEAP
        apart = (2 if swims(world) else 3) if q['double'] and weak else 5  # days between two trains. Where a heap stays they may follow closer: stuck() sees it when that is too close
        # On a long way many trains fit behind each other, so the length of the round trip decides and not a fixed number. What was calculated for a branch stays the most.
        room = min(int(min(trip / apart * pairs if q['double'] else min(12 * pairs, trip / apart * pairs), q.get('room', 999))) - len(mine), world.slots, 6 if weak else 3); lost = 0 if both or rated is None else made * 12 * max(0, .7 - rated / 100)
        if room < 1 or waiting < cap and lost < 2 * cap: continue
        if waiting < cap and q['adds']: continue  # the rating follows slowly: without cargo in sight the last train must have made its round first
        if workless.queued(q, world.trains, world.stations): continue  # the last one brought nothing more
        if why := stuck(world, q) or no_way_out(q):
            if q.get('stuck') != why: q['stuck'] = why; save(state); w.log(f"{q['a']} - {q['b']} gets no more trains: {why}.")
            continue
        carried = sum(v.get('room') or cap for v in mine) * 365 / trip
        # Between two trains there is always a heap. With a good rating and trains enough on paper it is gone when they have been there.
        if not both and rated is not None and rated >= workless.GOOD and waiting < 3 * cap and economy.cover(carried, made) >= 1: continue
        # While its trains are being changed one would buy what the other sells. Not where loads wait or there is far too little room: there none is sold either,
        # and a factory that waited half a year for the job to end lost the goods of four trains. Nor where the rating is low and a full load waits: with a low
        # rating a mine hands over so little that two loads never lie there, and three trains that were enough on paper let one fall from 85% to 42%.
        if (q['id'] in world.midway or wish and 0 < wish.get('trains', 0) < len(mine)) and waiting < (cap if rated is not None and not both and rated < WEAK else 2 * cap) and economy.cover(carried, made) >= .6: continue
        q.pop('stuck', None)
        spare = (max(0, made * 12 * .75 - carried) if both or rated is None else lost) + waiting / 2; track = 0 if q['double'] else track_cost(q)
        # Any engine and any number of wagons that fit the platforms: trains grow with the money.
        least, slow = pace(world, state, q)
        if slow and q.get('slow') != len(slow): q['slow'] = len(slow); save(state); w.log(f"{q['a']} - {q['b']}: {len(slow)} slow trains hold up the others on this track. Replacing them would help" + ('.' if renews(state) else '; nothing is sold without asking you.'))
        good = [o for o in economy.offers(fast_only(world, least), plan['railtype'], q['cargo'], spare / 12 / .75, far, far * 1.15, lambda double: track, n, 1 if q['double'] else room, both=both, rated=None if both else .75)
                if o.double and o.net * patience(world) > o.capital
                and 2 * o.wagons * o.wagon['capacity'] >= max(v.get('room') or cap for v in mine)]  # a tiny train takes as much of the track as a full one
        if wish: good = [o for o in good if (o.engine['id'], o.wagon['id']) == (wish['engine'], wish['wagon']) and o.wagons >= wish['wagons']]
        elif q['id'] in world.renewing: continue  # other rails: every train more would have to be replaced
        q['heap'] = bool(weak); weak = rated is not None and not both and rated < WEAK and waiting >= cap; near = [o for o in good if o.need <= world.spendable]
        if not near and not weak: continue
        o = max(near, key=lambda o: o.worth) if near else min(good, key=lambda o: o.need, default=None)  # a weak station is worth saving for; leaving it out would give the money to something else
        if not o: continue
        out.append(options.Option('trains', f"{waiting} waiting at {q['a']}" + (f', {lost:,.0f} a year lost' if lost else '') + f": {o.trains} more {o.engine['name']} with {o.wagons} {o.wagon['name']}" + ('' if q['double'] else ' and the second lane'),
                                  o.capital, o.net, o.first, data={'line': q['id'], 'offer': o} | ({'weak': rated} if weak else {})))
    return out


WEAK = 70         # percent: a station under this with a full load waiting comes before anything new, in every year of the game
WEAK_WAIT = 120   # days: how long the money is kept for one weak line at most


def weak_first(c, world, state, memory, more):
    """Repair what is weak before building anything new. (what was bought, True when the money is kept for a repair that costs more than there is)."""
    done, day = [], day_of(world.status); known = memory.setdefault('weak', {}); weak = sorted((o for o in more if 'weak' in o.data), key=lambda o: o.data['weak'])
    for k in [k for k in known if k not in {o.data['line'] for o in weak}]: del known[k]
    memory.pop('saving', None)
    for o in weak:
        if o.payback < patience(world) and o.price * 1.03 + 1_000 <= World(c).spendable and attempt(c, o, state, memory): done.append(o); known.pop(o.data['line'], None)
    if done: return done, False
    for o in weak:
        short = o.price * 1.03 + 1_000 - world.spendable; earns = daily(world); days = short / earns if earns > 0 else math.inf
        if short <= 0 or o.payback >= patience(world) or days > WEAK_WAIT or day - known.setdefault(o.data['line'], day) > WEAK_WAIT: continue
        memory['saving'] = day; memory['short'] = max(1_000, short); w.log(f"Saving about {days:.0f} days, nothing new before that: {o.text} (rating {o.data['weak']}%), about {o.price:,.0f}."); return done, True
    return done, False


def daily(world):
    """What the company has earned a day since the start of last year."""
    days = day_of(world.status) - world.status['year'] * 365 - 30
    return (world.year(0)['result'] + world.year(1)['result']) / (days + (365 if world.year(1)['income'] else 0) or 1)


def add_trains(c, option, state):
    """More trains on a running line, copied from one that is there when it is the same kind. A single line gets its second lane first."""
    o = option.data['offer']; line = next(q for q in state['lines'] if q['id'] == option.data['line']); track_cost(line)
    world = World(c); plan = json.loads((config.DATA / f"line_{line['id']}.json").read_text(encoding='utf-8')); cap = o.wagons * o.wagon['capacity']
    line['train'] = {'engine': o.engine['id'], 'wagon': o.wagon['id'], 'wagons': o.wagons}; line['train_cost'] = o.train_cost
    if not line['double'] and not line.get('loops') and trains_of(world, line):
        w.log('It gets its second lane first.'); line.pop('no_double', None); line.update(state='building', doubling=True, lane_worth=int(min(patience(world), LANE_YEARS) * (o.net) - o.trains * o.train_cost), double=True, trains=len(trains_of(world, line)) + o.trains, added=day_of(world.status)); save(state)
        build(c, line, state); return
    stands(world, plan, line)
    b = crew(c, o.trains * o.train_cost * 1.5 + 5_000, world.reserve); b.use(plan); b.pick = line['train']
    line['adding'] = True; save(state)
    t = b.trains(plan, o.trains, template=template(world, line, cap), stops=orders(line, plan))
    line['added'] = day_of(world.status); line.setdefault('adds', []).append(line['added']); line['trains'] = len(trains_of(World(c), line))
    if t['status'] == 'done': line['adding'] = False
    save(state); w.log('extra trains', t['status'], t['trains'], t.get('reason', ''))
    if t['status'] != 'done': raise Halt(t['status'], t.get('reason'))


CLEAR = 15        # tiles: farther than any station with its junctions and first signals


def settle(c, state):
    """Buy the trains for a new second lane once it is safe.

    A train that set out while there were no signals holds no reserved path, and the new signals do not give it one. Another train would be let into
    the same track and hit it. After a stretch of the open line it has passed a signal and is seen by the others.
    """
    for q in state['lines']:
        if not (s := q.get('settle')) or q['state'] != 'running': continue
        world = World(c); plan = json.loads((config.DATA / f"line_{q['id']}.json").read_text(encoding='utf-8')); now = day_of(world.status); all_ = {str(v['id']): v for v in trains_of(world, q)}
        far = lambda v, t: abs(v['tile'][0] - t[0]) + abs(v['tile'][1] - t[1]) >= CLEAR; ends = [(p['tile'][0] + dx, p['tile'][1] + dy) for p in plan['stations'][:2] for dx in (0, p['length'] if not p['axis'] else 2) for dy in (0, p['length'] if p['axis'] else 2)]
        for i, t in list(s['at'].items()):
            v = all_.get(i)
            if s.get('loops'):
                import passing
                if not v or v['crashed'] or v['stopped'] and v.get('in_depot') or passing.safe(q, plan, t, v['tile']): del s['at'][i]
                continue
            if not v or v['crashed'] or v['stopped'] and v.get('in_depot') or far(v, t) and all(far(v, e) for e in ends) and not v['stopped']: del s['at'][i]
        save(state)
        if s['at'] or not any(not v['stopped'] and not v['crashed'] for v in all_.values()): continue
        b = crew(c, s['more'] * q['train_cost'] * 1.5 + 5_000, world.reserve); b.use(plan); b.pick = q['train']
        cap = q['train']['wagons'] * next((e['capacity'] for e in world.engines if e['id'] == q['train']['wagon']), 0)
        if world.money - world.reserve < s['more'] * q['train_cost'] * 1.03: continue
        stands(world, plan, q); more = s['more']; q['adding'] = True; q['added'] = now; save(state)
        t = b.trains(plan, more, template=template(world, q, cap), stops=orders(q, plan)); q['trains'] = len(trains_of(World(c), q)); s['more'] -= len(t['trains'])
        if t['status'] == 'done' or s['more'] < 1 or now - s['since'] > 365: q.pop('settle')
        q['adding'] = t['status'] != 'done'; save(state)
        w.log(f"{q['a']} - {q['b']}: trains for the " + ('passing places' if s.get('loops') else 'second lane'), t['status'], t['trains'], t.get('reason', ''))


def template(world, line, cap): return next((v['id'] for v in trains_of(world, line) if v['engine'] == line['train']['engine'] and v.get('room', cap) == cap), None)


def give_up(c, line, reason):
    """Leave a line that cannot be finished. What a hook-up already laid is taken away again, so the main line is as before."""
    line.update(state='given up', reason=reason); w.log(f"{line['a']} - {line['b']} is given up: {reason}")
    if (m := options.module('hook', 'Hook', 'State')) and line.get('hook'):
        try: m.Hook(c, m.State.load(line['hook']), True, budget=20_000, reserve=0).drop()
        except Exception as e: w.log('its branch stays where it is:', e)


def rest_until(c, memory):
    """Look again when there is clearly more money than now, or after two months."""
    world = World(c); memory.update(looked=day_of(world.status), money=(world.money - world.loan) + memory.pop('short', max(5_000, .15 * world.spendable))); return world


def spread_out(c, world, state, memory):
    """When trains keep queuing for a shared destination and it cannot be enlarged any more, the next sources go to a second one."""
    now = day_of(world.status); full = state.setdefault('full', {})
    for goal, since in list(state.setdefault('full_since', {}).items()):  # it may have been enlarged, or the queue is gone: look again
        if now - since > 365: full.pop(goal, None); state['full_since'].pop(goal)
    for goal in full: state['full_since'].setdefault(goal, now)
    goals = {i for ids in state.get('goals', {}).values() for i in ids if str(i) not in full}; seen = memory.setdefault('queues', {})
    said = {r['station']: r['reason'] for r in options.ask('stations', 'status', c, state, 0, world, default=()) if r['advice'] == 'second destination'}
    for goal in goals:
        lines_ = [q for q in state['lines'] if q['state'] == 'running' and q['dst'] == goal]
        why = next((said[q['stations'][-1]] for q in lines_ if q.get('stations') and q['stations'][-1] in said), '') or next((x for q in lines_ if q.get('stations') and (x := stuck(world, q, q['stations'][-1]) or no_way_out({'stations': q['stations'][-1:]}))), '')
        if not why: seen.pop(goal, None); continue
        if now - seen.setdefault(goal, now) < 60: continue  # one bad moment is no reason
        full[str(goal)] = why; state['full_since'][str(goal)] = now; save(state)
        w.log(f"{lines_[0]['b']} is full ({why}), so new sources go to a second destination."); return True
    return False


def looked_after(memory):
    """Something was built, so look again at once; only what was refused stays known."""
    for k in ('looked', 'money', 'short'): memory.pop(k, None)


def astray(c, world, state, memory):
    """Trains that cannot find the depot in their orders never go on to the next station: that order goes, and the game services them at any depot on their way.

    Seen after a loading station got a separate way out that cut off the depot: its whole line drove around full for more than a year.
    stations.py mends such stations. Where that fails the depot goes out of the orders at once, and anywhere else when a train is lost for five days.
    """
    seen, now, did = memory.setdefault('lost', {}), day_of(world.status), False
    for q in state['lines']:
        if q['state'] != 'running': continue
        mine = trains_of(world, q); lost = [v for v in mine if v.get('lost') and not v['stopped']]; f = config.DATA / f"line_{q['id']}.json"
        if any(v.get('orders') == 3 for v in mine) and f.exists() and cut_off(json.loads(f.read_text(encoding='utf-8'))) and no_service(c, [v['id'] for v in mine]):
            did = True; w.log(f"{q['a']} - {q['b']}: the new way out does not pass the depot, so that stop is taken out of the orders.")
        for v in mine:
            if v not in lost: seen.pop(v['id'], None)
        for v in lost:
            if now - seen.setdefault(v['id'], now) < 5 or not v.get('to_depot'): continue
            if no_service(c, [v['id']]):  # trains that share orders with it are helped at the same time
                did = True; w.log(f"{q['a']} - {q['b']}: {len(lost)} of {len(mine)} trains could not find their depot. That stop is taken out of their orders, so they go on.")
        if f.exists() and not q.get('hook') and any(now - seen[v['id']] >= 5 for v in lost) and memory.setdefault('mended', {}).get(q['id'], -99) + 30 < now:
            memory['mended'][q['id']] = now
            if n := mend(c, world, q): did = True; w.log(f"{q['a']} - {q['b']}: {n} pieces of its track were gone and are laid again.")
        old = [v for v in lost if now - seen[v['id']] > 30]
        if len(old) * 2 >= len(mine) > 0 and not q.get('astray'): q['astray'] = True; save(state); w.log(f"WARNING {q['a']} - {q['b']}: {len(old)} of {len(mine)} trains are lost for a month and deliver nothing. Look at the track of this line.")
        elif q.get('astray') and not lost: q.pop('astray'); save(state); w.log(f"{q['a']} - {q['b']}: its trains find their way again.")
    return did


def mend(c, world, line):
    """Lay the pieces of a line that are gone and whose land is still open. Returns how many. Anything else on such a tile is left alone."""
    plan = json.loads((config.DATA / f"line_{line['id']}.json").read_text(encoding='utf-8')); b = crew(c, 10_000, world.reserve); b.use(plan)
    gone = [s for s in (plan['steps'] if line['double'] else single(plan)) if s['name'] == 'track' and not b.exists(s)]
    if not gone or len(gone) > 40 or any(c.tiles(*s['args']['tile'])[0][0] >> 4 not in (0, 4) for s in gone): return 0
    r = b.build({'steps': gone}); return len(gone) if r['status'] == 'done' else 0


def cut_off(plan):
    """Whether the loading station still has the first kind of separate way out, from which no train can turn into the depot."""
    return plan['stations'][0].get('kind') == 'through' and plan['stations'][0].get('ring') != 2


def no_service(c, ids):
    """Take the depot out of the orders of these trains: the second of three in every line of the bot. True when something changed."""
    did = False
    for i in ids:
        v = next((v for v in c.vehicles() if v['id'] == i), None)
        if not v or v.get('orders') != 3 or len(v.get('stops', [])) != 2: continue
        crew(c, 0, 0)._post({'name': 'order_delete_depot', 'args': {'vehicle': i, 'position': 1}}); did = True
    return did


def allowed(calculated, planned, q):
    """The most trains of a line: as calculated, but never below what faults.room() gave it after counting that its trains hardly wait."""
    return max(1, min(calculated, planned), q.get('grown', 0))


def rooms(c, world, state, memory):
    """The most trains for every line that shares a main line, worked out again when trains were added or a station has grown."""
    now = len(world.trains), sorted((s['id'], s.get('w'), s.get('h')) for s in world.stations)
    if memory.get('sizes') == now or not any(q.get('hook') and q['state'] == 'running' for q in state['lines']): return
    import hook, merge, tracks
    grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); speed = {e['id']: e['speed'] for e in world.engines}
    known = tracks.read_lines(grid, world.status['company'], world.stations, world.trains)[1]
    for host in state['lines']:
        f = config.DATA / f"mainline_{host['id']}.json"
        if host['state'] != 'running' or host.get('hook') or not host.get('stations') or not f.exists(): continue
        guests = [q for q in state['lines'] if q.get('hook') and q['state'] == 'running' and q['stations'][-1] in host['stations']]
        if not guests: continue
        M = hook.main_line(c, world, json.loads(f.read_text(encoding='utf-8')), grid); busy = merge.load_of(world.engines, M, known, grid, world.stations, swims(world))
        for q in [host, *guests]:
            mine = trains_of(world, q)
            if not mine: continue
            S = hook.State.load(q['hook'])['summary'] if q.get('hook') else {'round_trip': 2 * json.loads((config.DATA / f"line_{q['id']}.json").read_text(encoding='utf-8'))['stats']['distance']}
            more = busy.room(S, min(speed.get(v['engine']) or 100 for v in mine), merge.train_length(tracks.Line(0, 0, ('', ''), [], [], mine)), q['stations'][-1])
            q['room'] = allowed(len(mine) + more, S.get('room', 99), q)
            if more or q['room'] > len(mine): q.pop('limit', None)
            else: q['limit'] = busy.full
    memory['sizes'] = now; save(state)


def idle(world, quiet, found):
    """Say why money lies idle: the best that was turned down, and why."""
    w.log(f'{world.spendable:,.0f} lies idle. What does not earn its price back within {patience(world):.0f} years is not built.')
    for text in [q.strip() for q in quiet if q.startswith('  ') and 'costs about' in q][:3]: w.log('  Turned down:', text)
    for o in sorted(found, key=lambda o: o.payback)[:3]: w.log(f'  Turned down: {o.text}: about {o.price:,.0f}, pays back in {o.payback:.1f} years.')
    why = collections.Counter(q.rsplit(': ', 1)[-1] for q in quiet if q.startswith('  ') and 'costs about' not in q and ': ' in q)
    for text, n in why.most_common(3): w.log(f'  Not possible, {n} times: {text}')


def key_of(o):
    """What an option is about, whatever its numbers say today."""
    if 'option' in o.data: return o.kind, o.data['option'].src['id'], o.data['option'].cargo
    return o.kind, o.data.get('job', {}).get('station', o.data.get('line'))


def turned_down(world, memory, o): return day_of(world.status) - memory.get('failed', {}).get(key_of(o), -999) < 60


def attempt(c, o, state, memory):
    """Carry out an option. When it does not work it rests for two months and something else gets the money."""
    w.log(f'{o.text}: about {o.price:,.0f}, ' + (f'done in any case, earns about {o.gain:,.0f} a year.' if o.must else f'earns about {o.gain:,.0f} a year and pays back in {o.payback:.1f} years.'))
    try: before = World(c); options.do(c, o, state) if o.maker else add_trains(c, o, state); spent(before, o.price, o.payback); options.ask('stations', 'look', c, state); return True  # building takes weeks: trains arrive meanwhile
    except Halt as h:
        if off(h, c): raise
        why = f'{h.status}, {h.reason}'
    except BridgeError: raise
    except Exception as e:  # a mistake in one module must not stop the company
        where = traceback.extract_tb(e.__traceback__)[-1]; why = f'{type(e).__name__}: {e} ({where.name}, line {where.lineno})'
    if why:
        w.log(f'That did not work: {why}'); memory.setdefault('failed', {})[key_of(o)] = day_of(c.status())
        memory['hooks'] = {k: q for k, q in memory.get('hooks', {}).items() if q[1] is not o}; return False


def shut(c, state):
    """Lines that jams.py wants no more trains on."""
    return {i for j in options.ask('jams', 'step', c, state) or () for i in ((j.get('lines') or [j.get('line')]) if isinstance(j, dict) else [j])}


QUICK = 1.5  # years: hardly any new line pays back as fast as an extra train does where cargo is left behind


def more_trains(c, state, memory):
    """Extra trains need no route, so they never wait for the planning of new lines."""
    s = c.status(); today = day_of(s)
    if s.get('paused') or 0 <= today - memory.get('trains', -99) < 5: return
    memory['trains'] = today
    if any(q.get('settle') for q in state['lines']): options.ask(None, settle, c, state)
    world = World(c); most = patience(world) if flush(world) else QUICK
    for o in sorted(options.ask(None, train_options, world, state, shut(c, state), default=()), key=lambda o: o.payback):
        if 'weak' not in o.data and 0 <= today - memory.get('saving', -999) <= WEAK_WAIT: continue  # the money is for a station that does badly
        if o.payback > most or turned_down(world, memory, o) or o.price * 1.03 + 1_000 > World(c).spendable: continue
        if o.data['line'] in {q['id'] for q in state['lines'] if not q['double']}: continue  # its second lane comes first, and that is work for grow()
        attempt(c, o, state, memory)


AT_HAND = .35  # of the largest loan: with so much in hand one purchase a round leaves the rest lying for months, because a round takes weeks of the game


def in_hand(world):
    """Is there money for several things in one round? Much earlier than flush(), which also changes what is worth building."""
    return flush(world) or bool(world.steady and world.most_loan and world.spendable >= AT_HAND * world.most_loan)


def grow(c, state, memory):
    """Put spare cash to work: finish what is open, then extra trains where cargo waits, then the next line; repay only when nothing is worth building."""
    s = c.status()
    if s.get('paused'): return
    options.ask('stations', 'look', c, state); options.ask('stations', 'reserve', c, state)  # before anything is built: the land beside a new station is soon taken
    if options.ask('ratings', 'look', c, state): memory.pop('looked', None)  # a rating falls fast: do not wait for the next look
    if renews(state): options.ask('renewal', 'step', c, state)
    elif state['lines'] and not memory.get('kept'): memory['kept'] = True; w.log('Old trains are not replaced, because that sells them. Set OTTD_RENEW=1 in .env to allow it.')
    options.ask('bridges', 'step', c, state); options.ask('checkup', 'step', c, state); options.ask('faults', 'step', c, state)
    options.ask('gather', 'closures', c, state); options.ask('move', 'step', c, state); options.ask('gather', 'step', c, state); moved = options.ask('move', 'busy', default=set())
    for sid in options.ask('stations', 'unfinished', default=()):  # a stage that was interrupted, or a way out of the first kind, which cuts off the depot
        if day_of(s) - memory.setdefault('mended', {}).get(sid, -99) >= 30: memory['mended'][sid] = day_of(s); options.ask('stations', 'finish', c, sid)
    if any(q.get('settle') for q in state['lines']): options.ask(None, settle, c, state)
    if any(q['state'] == 'running' for q in state['lines']): options.ask(None, astray, c, World(c), state, memory)
    for q in state['lines']:
        if q['state'] == 'building' and day_of(s) >= q.get('again', 0):
            try: finish(c, q, state); return
            except Halt as h:  # try again later and use the money elsewhere in the meantime
                if off(h, c): raise
                if h.status == 'budget': q['again'] = day_of(s) + 10; save(state); continue  # only the money is not there yet
                n = q['tries'] = q.get('tries', 0) + 1; q['again'] = day_of(s) + 20 * n; w.log(f"{q['a']} - {q['b']} is not finished: {h.reason}. Try {n} of 4.")
                if n >= 4: give_up(c, q, h.reason)
                save(state)
        if q.get('adding'):  # interrupted while buying: start what still stands in the depot
            plan = json.loads((config.DATA / f"line_{q['id']}.json").read_text(encoding='utf-8')); b = crew(c, 0, 0)
            for v in trains_of(World(c), q):
                if v['stopped'] and list(v['tile']) in [list(plan['stations'][0][k]) for k in ('depot', 'service') if plan['stations'][0].get(k)]: b._start(v['id'])
            q['adding'] = False; save(state)
    global MEANWHILE
    def MEANWHILE():
        more_trains(c, state, memory)
        if renews(state) and options.ask('renewal', 'new_rails', default=False): options.ask('renewal', 'step', c, state)  # its trains stand still: go on at once
        if options.ask('ratings', 'look', c, state): memory.pop('looked', None)
    MEANWHILE(); s = c.status()
    if s['loan'] and s['money'] - s['loan'] > 2 * s['max_loan']: bank(crew(c, 0, 0), -s['loan']); s = c.status()  # the interest buys nothing any more
    money = s['money'] - s['loan']
    # Look again when there is clearly more money than at the last look that found nothing, or after two months.
    if 'looked' in memory and money < memory['money'] and day_of(s) - memory['looked'] < (30 if memory.get('goal') else 60): return
    world = World(c)
    if world.borrowable and not world.steady: bank(crew(c, 0, 0), world.borrowable); world = World(c)
    if 'goals' not in state and state['lines']:  # a company from before there were shared destinations: its best line of each cargo decides
        for q in sorted((q for q in state['lines'] if q['state'] == 'running'), key=lambda q: (-q['double'], -q['expected'])):
            if q['double'] and 'main' not in state: state['main'] = q['id']; w.log(f"Main line: {q['a']} - {q['b']}. Everything that can be hooked on goes there.")
            if not isinstance(q['src'], str) and str(q['cargo']) not in state.get('goals', {}): set_goal(state, q['cargo'], q['dst'])
        save(state)
    closed = shut(c, state)
    options.ask(None, rooms, c, world, state, memory)
    rich, most = in_hand(world), 3 if in_hand(world) else 1; more = [o for o in options.ask(None, train_options, world, state, closed, default=()) if not turned_down(world, memory, o)]
    fixed, keep = weak_first(c, world, state, memory, more)
    if fixed: looked_after(memory); return
    if keep: rest_until(c, memory); return
    if rich:  # nothing has to wait for anything else, so all that is good and at hand goes first
        done = [o for o in sorted(more, key=lambda o: o.payback) if o.payback < patience(world) and o.price * 1.03 + 1_000 <= World(c).spendable and attempt(c, o, state, memory)]
        world = World(c)
    found = more + [o for o in [*options.offered(c, world, state, memory, LASTS if swims(world) else patience(world)), *options.ask(None, same_pace, c, world, state, default=())] if not turned_down(world, memory, o) and not moved & {*o.data.get('lines', ()), o.data.get('line')}]
    if rich:  # one look takes a month of the game: all good trains at once, then one piece of building on the lines there are, then new lines
        found = [o for o in found if o not in more]; busy = {o.data['line'] for o in done}; one = 0
        for o in sorted(found, key=lambda o: o.payback):
            lines = {*o.data.get('lines', ()), *(o.data[k] for k in ('line', 'old') if k in o.data)}; trains = o.maker == 'ratings' or o.kind in ('better trains', 'better rails', 'longer platforms', 'mates')  # neither keeps anything else waiting
            if o.payback >= limit_for(world, o) or o.price * 1.03 + 1_000 > World(c).spendable or lines & busy or not trains and one: continue
            if attempt(c, o, state, memory): done.append(o); busy |= lines; one += not trains
        quiet = []; world = World(c)
        if not one: options.ask('stations', 'reserve', c, state); done += [1] * bool(spread_out(c, world, state, memory))
        if world.spendable >= 3 * w_cheapest(world) and expand(c, True, state, quiet.append, most, memory): w.log(quiet[-1]); done.append(1)
        if done or memory.pop('unseen', 0) and 'short' not in memory: looked_after(memory); return
        global EMPTY
        if EMPTY is None: EMPTY = day_of(world.status)
        world = rest_until(c, memory)
        if len(quiet) > 1: w.log('Nothing to build now:', quiet[-2].strip())
        if day_of(world.status) - memory.get('told', -999) > 180: memory['told'] = day_of(world.status); idle(world, quiet, found)
        if world.loan and world.steady and (back := unneeded(world)) > 0: bank(crew(c, 0, world.reserve), -back)
        return
    pick, later, wait = options.rank(found, world.spendable, daily(world))
    if later: w.log(f'Saving about {wait:.0f} days for: {later.text}, about {later.price:,.0f}, earns about {later.gain:,.0f} a year.')
    if pick and pick.payback < patience(world) and not later:
        quiet = []; limit = pick.payback / (options.SEPARATE if pick.kind == 'hook' else 1)
        # Something that takes long to pay back is compared with a new line first.
        if limit > 1 and world.spendable >= 3 * w_cheapest(world) and expand(c, True, state, quiet.append, 1, memory, limit):
            w.log(quiet[-2] if quiet[-1].startswith('Nothing') else quiet[-1])
            if 'short' in memory: rest_until(c, memory)
            else: looked_after(memory)
            return
        while pick and pick.payback < patience(world) and not attempt(c, pick, state, memory):  # it did not work: the next best at once
            found = [o for o in found if o is not pick]; world = World(c); pick = options.rank(found, world.spendable, 0)[0]
        looked_after(memory); return
    options.ask('stations', 'reserve', c, state)
    if spread_out(c, world, state, memory): return
    quiet = []
    if not later and world.spendable >= 3 * w_cheapest(world) and expand(c, True, state, quiet.append, most, memory): w.log(quiet[-1]); looked_after(memory); return
    if memory.pop('unseen', 0) and 'short' not in memory: looked_after(memory); return  # not all routes were looked at yet: go on at the next look
    world = rest_until(c, memory)
    if len(quiet) > 1: w.log('Nothing to build now:', quiet[-2].strip())
    # With this much cash any line could be built, so nothing is worth it: the bank gets its money back.
    if world.loan and world.steady and (back := unneeded(world)) > 0: bank(crew(c, 0, world.reserve), -back)


def w_cheapest(world): return min((e['cost'] for t in world.railtypes() for e in world.locomotives(t)), default=10 ** 12)


def start(c, act):
    """Assess, then finish an open line or choose and build one. False when there is nothing to watch."""
    state, world, say = load(), World(c), lambda t: print(t, flush=True)
    if act and world.status.get('paused'):
        say('The game is paused; the bot waits until it runs.')
        while c.status().get('paused'):
            if config.STOP.exists(): raise Halt('stopped', 'data/STOP exists')
            time.sleep(1)
    say('\n'.join(world.report()))
    todo = [q for q in state['lines'] if q['state'] == 'building']
    if todo and not (act and any(q['state'] == 'running' for q in state['lines'])):  # else the growth loop finishes it, and does other things when that fails
        say(f"Unfinished: {todo[0]['a']} - {todo[0]['b']}. " + ('It is finished first.' if act else 'bot.cmd play --build finishes it.'))
        if act: finish(c, todo[0], state)
        return act
    if any(q['state'] == 'running' for q in state['lines']): return act
    if act and not state['lines'] and not world.trains and 'own' not in state: state['own'] = True; save(state)  # started by the bot, so its trains are the bot's to renew
    if world.borrowable: say(f"This company has no steady income yet, so it {'takes' if act else 'would take'} the maximum loan first: {world.most_loan:,} in all.")
    if act and world.borrowable: bank(crew(c, 0, 0), world.borrowable)
    world = World(c)
    # The whole loan goes to the lines that together earn most in the first years. The best double line among them becomes the main line.
    return expand(c, act, state, say)


def expand(c, act, state, say, most=3, memory=None, versus=math.inf):
    """Choose and build up to `most` lines for the money there is. True when something was built.

    versus: years in which something else pays back; a line must do better. True as well when it is worth saving for one that does.
    """
    built, tries = 0, 0
    if act and 'track_price' not in load():
        grid = planner.grid_from_bridge(c._exchange, tuple(c.status()['map'])); state['track_price'] = round(track_price(c, grid, planner.masks(grid)[1], World(c).railtypes()[0])); save(state)
    while tries < 5 and built < most:
        if act: options.ask('gather', 'join', c, state, 0)  # only asks what a branch would cost and earn, builds nothing
        world = World(c); picks, why = choose(c, world, say, most - built, memory, versus)
        if memory is not None: memory['unseen'] = getattr(world, 'unseen', 0)
        picks = [d for d in picks if d.offer.net * patience(world) > d.offer.capital]
        if act:  # a source that can join a main line does so when nothing on offer pays back faster
            quickest = min([versus, *(d.offer.payback for d in picks), *([options.SEPARATE * memory['goal']['payback']] if not picks and (memory or {}).get('goal') else [])])
            if options.ask('gather', 'join', c, state, quickest): built += 1; say('A source has joined a main line.'); continue
        goal = options.ask('gather', 'saving', state, world) if act and versus == math.inf and memory is not None else None; day = day_of(world.status)
        if not goal or memory.get('joining', {}).get('a') != goal[2]['a']: (memory if memory is not None else {}).pop('joining', None)
        if goal and 0 < goal[1] and not picks and not why.startswith('Saving'): memory['short'] = max(1_000, goal[2]['need'] - world.spendable)  # nothing else to do: look again when it can join
        if goal and 0 < goal[1] and picks and goal[0] < quickest and day - memory.setdefault('joining', {'a': goal[2]['a'], 'day': day})['day'] <= 60:  # gather.SAVING
            _, days, r = goal; memory['short'] = max(1_000, r['need'] - world.spendable); say(f"Saving about {days:.0f} days so that {r['a']} can join the main line: {r['cost']:,}, earns about {r['net']:,} a year and is back in {r['payback']} years; {picks[0].src['name']} - {picks[0].dst['name']} for {picks[0].offer.capital:,.0f} would take {picks[0].offer.payback:.1f}."); say('Nothing is built.'); break
        say(why if picks or why.startswith(('No ', 'Saving')) else 'No line pays back soon enough.')
        if not picks:
            if not built: say('Nothing is built.')
            if versus < math.inf and why.startswith('Saving'): return True
            break
        for d in picks:
            o = d.offer = roomy(world, d); (say if most > 1 or not act else w.log)(f"Choice: {d.src['name']} - {d.dst['name']}, {o.words()}. Price about {o.capital:,.0f}, profit about {o.net:,.0f} a year.")
        if not act: say('Dry run: nothing was changed. Use bot.cmd play --build to do it.'); return False
        for d in picks:
            world = World(c)
            if not (new := again(c, world, d)): refused(memory, d, day_of(world.status)); continue  # the plan may be older than what we built since; the next one may still fit
            d = new; d.offer = roomy(world, d)
            line = open_line(world, d, state)
            if d.offer.double and 'main' in state: state.setdefault('mains', []).append(line['id'])  # others can join this one too
            elif d.offer.double:
                state['main'] = line['id']; w.log(f"Main line: {d.src['name']} - {d.dst['name']}. Others will be hooked on to it.")
            if not is_town(d.src) and not set(state.get('goals', {}).get(str(d.cargo), [])) - {i for i in state.get('goals', {}).get(str(d.cargo), []) if str(i) in state.get('full', {})}: set_goal(state, d.cargo, line['dst'])
            save(state)
            try:
                build(c, line, state); built += 1; spent(world, d.offer.capital, d.offer.payback)
                if memory is not None: memory.pop('waited', None); memory.pop('goal', None) if (memory.get('goal') or {}).get('key') == (d.src['id'], d.dst['id'], d.cargo) else None
            except Halt as h:
                w.log('halted:', h.status, h.reason)
                if line['state'] != 'given up': raise  # part of it stands: the next start finishes it
        tries += 1
    return built > 0


REFUSED = 3, 60  # so many times within so many days a plan may fail at the last moment


def refused(memory, d, today):
    """A plan that fails again and again at the last moment must not keep the money and everybody else waiting: the next best line gets its turn."""
    if memory is None: return False
    key = d.src['id'], d.dst['id'], d.cargo; days = memory.setdefault('refused', {}).setdefault(key, []); days[:] = [x for x in days if today - x <= REFUSED[1]] + [today]
    if len(days) < REFUSED[0]: return False
    PLANS[d.plan['railtype'], d.cargo, d.src['id'], d.dst['id']] = today, 'its plan did not fit at the last moment'; del memory['refused'][key]
    if (memory.get('goal') or {}).get('key') == key: del memory['goal']
    w.log(f"{d.src['name']} - {d.dst['name']} did not fit {REFUSED[0]} times. Something else comes first now."); return True


class Away(Exception):
    """The bot is not in the game any more, though it was."""


def play(connect, act, once=False, pause=2, rejoin=None):
    """connect() gives (client, status). The link is held only while there is work, so other commands can use it in between.

    rejoin(why) brings the bot back into the game after a lost connection (watch.Rejoin). It returns the reason when it must stay away.
    Everything that was begun is in data/, so the next look goes on with it. Returns the exit code."""
    if act and config.STOP.exists(): w.log('data/STOP exists: nothing is changed'); return 0
    was_in = False
    def held(fn):
        nonlocal was_in
        with link.Lock(config.DATA / 'link.lock', wait=60):
            try: c, _ = connect()
            except (SystemExit, BridgeError, ConnectionError) as e:  # the first time the user must read this; later it means that we fell out
                if not (act and rejoin and was_in): raise
                raise Away(str(e).splitlines()[0]) from e
            was_in = True
            with c:
                try:
                    if act: bridge_client.settle(c)  # what was sent at the last look comes first, else it would be sent again
                    return fn(c)
                except Slow as e: raise Halt('slow', str(e)) from e
                except (BridgeError, ConnectionError) as e:
                    if not (act and rejoin): raise
                    raise Away(str(e)) from e
                except Halt as h:
                    if act and rejoin and getattr(c, '_sock', True) is None: raise Away(h.reason) from h
                    raise
    def back(e):
        """True when the bot is in the game again."""
        w.log(f'Out of the game: {e}'); why = rejoin(str(e))
        if why: w.log(f'{why}. The bot stays away; what it has begun is kept.')
        elif not config.STOP.exists(): w.log('Back in the game; going on with what was begun.')
        return not why
    wait = pause
    while True:
        try:
            if not held(lambda c: start(c, act)) or once: return 0
            break
        except Away as e:
            if not back(e): return 2
        except Halt as h:
            w.log('halted:', h.status, h.reason, '' if h.status == 'slow' else '- run bot.cmd play --build again to go on')
            if h.status != 'slow':
                if h.status != 'refused' or not (rejoin and act): raise SystemExit(1)
                try: held(lambda c: 0); raise SystemExit(1)  # refused although we are in the right game
                except Away as e:
                    if not back(e): return 2
            until = time.time() + wait; wait = min(300, wait * 2)
            while time.time() < until and not config.STOP.exists(): time.sleep(min(1, pause))
        if config.STOP.exists(): break
    last, memory, rest = None, {}, pause
    while not config.STOP.exists():
        def look(c):
            nonlocal last
            began = time.time(); last = watch(c, load(), last); options.ask('jams', 'step', c, load()); grow(c, load(), memory); took = time.time() - began
            if took > 5: w.log(f'This round took {took:.0f} seconds.')
        try: held(look); rest = pause
        except link.Busy: pass  # another command is at work
        except Halt as h: w.log('halted:', h.status, h.reason); rest = min(300, rest * 2)  # do not hammer on a lasting problem
        except Away as e:
            if not back(e): return 2
            last = None; rest = pause
        except (BridgeError, ConnectionError): raise
        except Exception as e:  # a mistake in the bot: what runs goes on running, and the next look may do something else
            at = traceback.extract_tb(e.__traceback__)[-1]; w.log(f'halted: mistake {type(e).__name__}: {e} ({at.name}, line {at.lineno})'); rest = min(300, max(30, rest * 2))
        until = time.time() + rest
        while time.time() < until and not config.STOP.exists(): time.sleep(min(1, pause))
    POOL.shutdown(wait=False, cancel_futures=True); w.log('data/STOP exists: stopped'); return 0
