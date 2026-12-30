"""Why the rating of a cargo source is what it is, and the remedy that pays best where it is low. The formula is that of the game (16.0, UpdateStationRating).

  look(c, state)            call it on every round of the loop: remembers how each source did over the last half year
  explain(source)           points per part, the largest lack in words, and what every remedy would add
  options(c, state, years)  for options.py: a statue, or trains so that one is always loading, where the rating stays under GOAL and it pays
  do(c, option, state)      builds one

The rating is a number up to 255. Every 2.5 days it moves at most 2 points towards the sum of these parts:
  speed    of the last train that loaded: 1 for every 4 km/h above 85, at most 42
  pickup   time since a train could last load: 130 up to 7 days, 95 up to 15, 50 up to 30, 25 up to 52, then 0
  waiting  cargo that waits, divided by the number of next stops and one: without cargo distribution that is half of the heap.
           40 for a heap up to 200, 30 up to 600, 10 up to 1200, 0 up to 2000, -35 up to 3000, -90 above
  statue   26 when the town the station is named after has a statue of the company, for every station of that town
  age      of the last train that loaded: 33 in the year it was built, 20 and 10 in the next two years
So a source where a train of 112 km/h always loads stops at 69%. Only a statue, a faster engine or a new one brings it further.

The rating is the part of the production we get. Above 60% carried an industry grows more often than it shrinks, above 80% much more often.
Platforms are not offered here: every station has two, and stations.py enlarges one when trains wait for it.
"""
import json
from dataclasses import dataclass, field

import config, economy
import lines_base as w
from builder import Halt

GOAL = 75                  # percent: a source below this is looked into
STATUE, STEP = 26, 2.5     # points; days between two ratings
KEEP = 180                 # days that count in the averages
KNOWN = 60                 # days of looking before trains are bought on what was seen
SURE = .8                  # part of the extra cargo that is counted
NOTES = config.DATA / 'ratings.json'


# -- the formula --------------------------------------------------------------
def speed_points(speed): return max(0, (min(255, int(speed)) - 85) // 4)
def pickup_points(days): return next((p for d, p in ((3, 130), (6, 95), (12, 50), (21, 25)) if days / STEP <= d), 0)
def waiting_points(heap, stops=1): return next((p for n, p in ((100, 40), (300, 30), (600, 10), (1000, 0), (1500, -35)) if heap // (stops + 1) <= n), -90)
def age_points(years): return {0: 33, 1: 20, 2: 10}.get(max(0, int(years)), 0)


def growth(percent):
    """How much an industry grows in a year at this part carried: one change in 22 months, of 13% on average."""
    return .0245 * (-1 if percent <= 60 else 1 if percent <= 80 else 2)


@dataclass
class Source:
    """One cargo at one loading station of a line."""
    line: dict; station: int; which: int; name: str; cargo: int; town: int
    made: float = 0        # a month
    grows: bool = False    # an industry whose production follows the part carried
    trains: int = 0; load: float = 0; trip: float = 100; distance: int = 0
    speed: float = 0; age: float = 0; best_speed: int = 0   # points of its trains now, and km/h of the fastest engine for sale
    rating: float = 0; waiting: float = 40; heap: float = 0; loading: float = 0; statue: bool = False; seen: float = 0
    cargo_row: dict = field(default_factory=dict)

    @property
    def parts(self):
        """Points now. The pickup part is what the others leave of the rating: that holds on average, and nobody has to see every train load."""
        p = {'speed': self.speed, 'waiting': self.waiting, 'statue': STATUE * self.statue, 'age': self.age}
        return {'pickup': min(130, max(0, self.rating * 2.55 - sum(p.values()))), **p}

    @property
    def ample(self):
        """Do its trains carry all there is? Then one nearly always loads and little waits."""
        return self.trains > 0 and (self.loading > .6 or self.parts['pickup'] >= 90) and self.heap < max(200, 2 * self.load)

    @property
    def bunched(self):
        """Trains enough on paper, and still none loads for long: they drive behind each other. jams.py spreads them, more trains would not help."""
        return self.trains > 2 and self.capacity() >= 1.5 * self.made * 12

    def capacity(self, more=0, load=None, trip=None):
        """Units a year its trains can take."""
        return (self.trains * self.load / self.trip + more * (load or self.load) / (trip or self.trip)) * 365

    def carried(self, percent, more=0, load=None, trip=None):
        out = self.made * 12 * min(100, percent) / 100
        return out if self.ample else min(out, self.capacity(more, load, trip))

    def money(self, percent, more=0, load=None, trip=None):
        """Units and pounds a year that a rating of `percent` brings above now, valued with care: SURE of the cargo, and of the change in
        production half of what the game does on average over the next four years."""
        was = self.carried(self.rating); extra = max(0, self.carried(percent, more, load, trip) - was)
        if self.grows and extra: extra += (growth(percent) - growth(self.rating)) * 2 * .5 * was
        return extra, economy.income(self.cargo_row, SURE * extra, self.distance, self.trip / 2)


def explain(s, load=None, trip=None):
    """{'parts', 'lack', 'remedies': {name: {'points', 'percent', 'cargo', 'money'}}}. Money a year, without the price of the remedy."""
    p, out = s.parts, {}
    def remedy(name, points, more=0):
        if points < 1: return
        percent = min(100, s.rating + points / 2.55); cargo, money = s.money(percent, more, load, trip)
        out[name] = {'points': round(points), 'percent': round(percent), 'cargo': round(cargo), 'money': round(money)}
    remedy('statue', STATUE * (not s.statue)); remedy('always a train loading', 130 - p['pickup'], 1)
    remedy('no heap', 40 - p['waiting'], 1); remedy('faster trains', speed_points(s.best_speed) - s.speed)
    remedy('new trains', 33 - s.age)  # only for a year: over a whole life of 15 years it is 4 points
    lack = {'its trains run in a bunch' if s.bunched else 'a train seldom loads': 130 - p['pickup'], f'{s.heap:,.0f} waits': 40 - p['waiting'], 'no statue': STATUE - p['statue'], 'slow trains': speed_points(s.best_speed) - s.speed}
    return {'parts': {k: round(v) for k, v in p.items()}, 'lack': max(lack, key=lack.get), 'remedies': out}


# -- what was seen ------------------------------------------------------------
def notes(): return json.loads(NOTES.read_text(encoding='utf-8')) if NOTES.exists() else {}
def keep(n):
    tmp = NOTES.with_suffix('.tmp'); tmp.write_text(json.dumps(n, default=w.plain), encoding='utf-8'); tmp.replace(NOTES)


def day_of(s): return s['year'] * 365 + s['month'] * 30 + s['day']
def ends(q): return (0, 1) if isinstance(q['src'], str) else (0,)  # between towns both ends load


def look(c, state, trains=None, stations=None):
    """Average rating, heap and loading trains of every source. A day after something changed it starts to forget what was before."""
    n, today = notes(), day_of(c.status()); trains = trains if trains is not None else [v for v in c.vehicles() if v['primary']]
    here = {s['id']: s for s in (stations if stations is not None else c.stations())}; seen = n.setdefault('seen', {})
    for q in state['lines']:
        if q['state'] != 'running' or not q.get('stations'): continue
        mine = [v for v in trains if v['stops'] == q['stations'] and not v['stopped']]
        for i in ends(q):
            sid = q['stations'][i]; goods = next((g for g in here.get(sid, {}).get('cargo', []) if g[0] == q['cargo'] and g[2]), None); m = seen.get(str(sid))
            if goods is None or m and today < m.get('from', 0): continue
            now = {'rating': goods[2] + .5, 'waiting': waiting_points(goods[1]), 'heap': goods[1], 'loading': any(v['loading'] and v['last_station'] == sid for v in mine)}
            days = today - m['day'] if m else 0
            if m and 0 <= days < 120 and m['cargo'] == q['cargo']:
                if days == 0: continue
                if m['trains'] != len(mine): m['days'] = min(m['days'], 30)
                part = days / (min(m['days'], KEEP) + days); m.update({k: m[k] + part * (v - m[k]) for k, v in now.items()}, day=today, days=min(m['days'] + days, KEEP), trains=len(mine))
            else: seen[str(sid)] = now | {'day': today, 'days': 0, 'trains': len(mine), 'cargo': q['cargo'], 'loading': float(now['loading'])}
    keep(n); return n


def town_of(world, name, tile):
    """The town a station belongs to: the one in its name, or for a station that got another name the nearest one, as when it was built."""
    named = max((t for t in world.towns if name.startswith(t['name'])), key=lambda t: len(t['name']), default=None)
    return named or min(world.towns, key=lambda t: abs(t['tile'][0] - tile[0]) + abs(t['tile'][1] - tile[1]), default=None)


def sources(c, world, state, seen=None):
    """Every cargo source of the running lines, as it did lately."""
    import strategy
    seen = notes().get('seen', {}) if seen is None else seen; here = {s['id']: s for s in world.stations}; places = world.places(); out = []
    speeds = {e['id']: e['speed'] for e in c.call('engines', all=True)['engines']}; count = {}
    for q in state['lines']:
        if q['state'] == 'running': count[q['src'], q['cargo']] = count.get((q['src'], q['cargo']), 0) + 1
    for q in state['lines']:
        f = config.DATA / f"line_{q['id']}.json"
        if q['state'] != 'running' or q.get('trouble') or not q.get('stations') or q['src'] not in places or not f.exists(): continue
        plan = json.loads(f.read_text(encoding='utf-8')); mine = [v for v in strategy.trains_of(world, q) if not v['stopped'] and not v['crashed']]
        if not mine: continue
        far = plan['stats']['distance']; pace = min(speeds.get(v['engine']) or 64 for v in mine); best = max((e['speed'] for e in world.locomotives(plan['railtype'])), default=0)
        for i in ends(q):
            sid = q['stations'][i]; at = places.get(q['src'] if i == 0 else q['dst']); m = seen.get(str(sid))
            if not m or not at or sid not in here or m['cargo'] != q['cargo']: continue
            town = town_of(world, here[sid]['name'], here[sid]['tile'])
            if not town: continue
            made = plan.get('supply') if i or isinstance(q['src'], str) else world.usual(at, q['cargo']) if at.get('turns') else next((p[1] for p in at['produces'] if p[0] == q['cargo']), 0)
            grows = not isinstance(at['id'], str) and not at.get('turns') and not at.get('processing') and not (world.status.get('climate') == 0 and world.cargos[q['cargo']]['label'] == 'OIL_')  # oil wells in a temperate land only shrink
            out.append(Source(q, sid, i, at['name'], q['cargo'], town['id'], (made or 0) / count[q['src'], q['cargo']] * (.5 if at.get('other_stations') else 1), grows, len(mine), sum(v['room'] for v in mine) / len(mine),
                              trip_days(far, pace), far, sum(speed_points(speeds.get(v['engine']) or 0) for v in mine) / len(mine), sum(age_points(v.get('age', 9999) / 365) for v in mine) / len(mine), best,
                              m['rating'], m['waiting'], m['heap'], m['loading'], bool(town.get('statue')), m['days'], world.cargos[q['cargo']]))
    return out


def trip_days(distance, speed): return 2.4 * distance / (economy.TILES_A_DAY * speed * .85) + 10  # as in strategy.train_options


def words(s, e):
    p = e['parts']; best = max(((k, r) for k, r in e['remedies'].items() if k != 'new trains'), key=lambda r: r[1]['money'], default=None)
    return (f"rating {s.name}, {s.cargo_row['name']}: {s.rating:.0f}%. Points: pickup {p['pickup']} of 130, waiting {p['waiting']} of 40, speed {p['speed']}, statue {p['statue']} of 26, new trains {p['age']} of 33. "
            f"Mostly {e['lack']}" + (f"; worth most: {best[0]}, {best[1]['cargo']:,} more a year for {best[1]['money']:,}." if best and best[1]['money'] else '.'))


def tell(found, today):
    """Say the cause for every source under GOAL: once a year, or when it is another one."""
    n = notes(); told = n.setdefault('told', {})
    for s, e in found:
        k, old = str(s.station), told.get(str(s.station))
        if s.rating >= GOAL:
            if old: del told[k]; w.log(f"rating {s.name}, {s.cargo_row['name']}: {s.rating:.0f}%, that is good.")
            continue
        cause = 'waits' if e['lack'].endswith('waits') else e['lack']
        if old and today - old['day'] < 365 and (old['cause'] == cause or today - old['day'] < 60): continue
        told[k] = {'day': today, 'cause': cause}; w.log(words(s, e))
    keep(n)


# -- remedies -----------------------------------------------------------------
def costs_house(c, world, town):
    """The station that might stop accepting what we bring when this statue is built, or None. The game takes open land among the 25 tiles in
    the middle of the town, and without that it tears down the house nearest to it, which can be the one a station needs."""
    (x, y), size = town['tile'], world.status['map']; ox, oy = max(1, x - 2), max(1, y - 2)
    if any(q[0] >> 4 in (0, 4) and not (len(q) > 7 and q[7] & 16) for q in c.tiles(ox, oy, min(size[0] - 1 - ox, 5), min(size[1] - 1 - oy, 5))): return None  # 16: too steep
    near = [s for s in world.stations if abs(s['tile'][0] - x) + abs(s['tile'][1] - y) < 40 and any(g[3] for g in s['cargo'])]
    for s, area in zip(near, c.call('catchment', list=[[*s['tile'], s['w'], s['h']] for s in near])['areas'] if near else ()):
        for cargo, _, _, taken in s['cargo']:
            if taken and area['accepts'].get(str(cargo), 0) < 16: return s['name']  # 8 is needed and one house gives up to 8
    return None


def statues(c, world, found):
    """One statue helps every station of its town, for good. The game asks for no good name with the town, only for the money and a tile near its middle."""
    from options import Option
    out = []
    for town in world.towns:
        mine = [s for s in found if s.town == town['id']]
        if town.get('statue', True) or not any(s.rating < GOAL for s in mine): continue
        rows = [(s, *s.money(min(100, s.rating + STATUE / 2.55))) for s in mine]; gain = sum(m for _, _, m in rows)
        if gain <= 0: continue
        test = c.cmd('statue', {'town': town['id']}, test=True)
        if not test.get('ok'): continue  # no money, no room in the middle, or a town that does not want us
        if costs_house(c, world, town): continue  # a house would go that a station needs
        out.append(Option('statue', f"a statue in {town['name']}: 10% more rating for {', '.join(s.name for s in mine)}, {sum(x for _, x, _ in rows):,.0f} more cargo a year", test['cost'], gain - test['cost'] * world.limits['interest'] / 100, 30,
                          'ratings', {'line': f"statue {town['id']}", 'town': town['id']}))
    return out


def more_trains(world, state, found):
    """Trains for a source where none loads for long or a heap lies, up to what both its stations can handle.

    strategy.train_options does this by the cargo that is there now and stops at 12 trains. This one goes by how the source did for months."""
    import jams, stations, strategy
    from options import Option
    out, today, all_ = [], strategy.day_of(world.status), stations.notes()
    for s in found:
        if s.rating >= GOAL or s.seen < KNOWN: continue
        q, p = s.line, s.parts; f = config.DATA / f"line_{q['id']}.json"
        if isinstance(q['src'], str) or p['pickup'] > 100 and p['waiting'] > 25 or s.bunched or q.get('no_double') or q['id'] in world.renewing or q.get('settle') or q.get('adding'): continue
        if today - max([q.get('added', 0), *q.get('adds', [])]) < s.trip or not jams.advice(q['id'], line=q)['add_trains'] or strategy.stuck(world, q): continue  # the last ones must show first what they do
        plan = json.loads(f.read_text(encoding='utf-8')); ends_ = stations.places(state); track = 0 if q['double'] else strategy.track_cost(q); least, _ = strategy.pace(world, state, q)
        limit = min([world.slots, 3, q.get('room', 99) - s.trains])
        for sid in q['stations']:  # both ends, with the trains of all lines that go there
            if sid not in ends_: continue
            line, which, at = ends_[sid]; use = stations.fullness(world, sid, line, which, at, all_.get(str(sid), {}).get('meter')); limit = min(limit, int((stations.WARN - use['full']) * use['can'] * s.trip / 30.4))
        best = None
        for o in economy.offers(strategy.fast_only(world, least), plan['railtype'], q['cargo'], s.made, s.distance, s.distance * 1.15, lambda double: 0, strategy.fits(q, plan, state), 1, rated=.75) if limit > 0 else ():
            load = o.wagons * o.wagon['capacity']; trip = trip_days(s.distance, o.engine['speed'])
            if not o.double or 2 * load < s.load: continue  # a tiny train takes as much of the track as a full one
            wish = world.wishes.get(q['id'])
            if wish and (o.engine['id'], o.wagon['id']) != (wish['engine'], wish['wagon']): continue
            for n in range(1, limit + 1):
                percent, enough = after(s, n, load, trip); _, money = s.money(percent, n, load, trip)
                gain = money - n * (o.engine['running'] + o.wagons * o.wagon['running'] + o.train_cost / max(5, o.engine['life'] / 365)); price = n * o.train_cost + track
                worth = gain - o.rate * price
                if gain > 0 and price <= world.spendable and (best is None or worth > best[0]): best = worth, gain, price, n, o, percent
                if enough: break
        if best:
            import dataclasses
            _, gain, price, n, o, percent = best
            out.append(Option('trains', f"{s.name} keeps a rating of {s.rating:.0f}%, {explain(s)['lack']}: {n} more {o.engine['name']} with {o.wagons} {o.wagon['name']}, for about {percent:.0f}%" + ('' if q['double'] else ', and the second lane'), price, gain, s.trip, 'ratings',
                              {'line': q['id'], 'offer': dataclasses.replace(o, trains=n, capital=price, net=gain)}))
    return out


def after(s, more, load, trip):
    """(rating in percent with so many trains more, is that enough). Enough: one more than it takes to carry all there is at that rating, so one always loads (as in jams.supported)."""
    p = s.parts; fixed = p['speed'] + p['statue'] + p['age']; full = (fixed + 130 + 40) / 2.55
    if s.capacity(more, load, trip) - load * 365 / trip >= s.made * 12 * min(100, full) / 100: return min(100, full), True
    gap = 365 / max(s.capacity(more, load, trip) / s.load, .1)  # the heap stays, trains fill at once and leave
    return min(100, max(s.rating, (fixed + max(p['pickup'], pickup_points(gap / 2)) + p['waiting']) / 2.55)), False


def options(c, state, years=4):
    from world import World
    world = World(c); found = sources(c, world, state); tell([(s, explain(s)) for s in found if s.seen >= KNOWN], day_of(world.status))
    return [o for o in statues(c, world, found) + more_trains(world, state, found) if o.payback < years]


def do(c, option, state):
    import strategy
    if option.kind == 'trains': return strategy.add_trains(c, option, state)
    from world import World
    world = World(c); town = option.data['town']; there = lambda: next((t.get('statue') for t in c.call('towns')['towns'] if t['id'] == town), False)
    if there(): return 0
    b = strategy.crew(c, option.price * 1.25 + 1_000, world.reserve); r = b._post({'name': 'statue', 'args': {'town': town}})
    if not r.get('ok'): raise Halt('failed', f"statue: {r.get('error')}")
    if not b._wait(there): raise Halt('uncertain', 'the statue was ordered but is not there yet')
    n, today = notes(), day_of(world.status)
    for s in sources(c, world, state):  # the ratings climb for a month, and what was seen before says nothing about after
        if s.town == town and (m := n.get('seen', {}).get(str(s.station))): m.update({'rating': min(100, m['rating'] + STATUE / 2.55), 'days': 0, 'from': today + 45, 'day': today + 45})
    keep(n); w.log(f'statue built, spent {b.spent:,}'); return b.spent
