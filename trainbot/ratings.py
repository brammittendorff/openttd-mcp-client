"""Why the rating of a cargo source is what it is, and the remedy that pays best where it is low. The formula is that of the game (16.0, UpdateStationRating).

  look(c, state)            call it on every round of the loop: remembers how each source did over the last half year, and sounds the alarm
                            at once when a rating falls fast or a heap lies and nobody loads. True when something needs a look
  explain(source)           points per part, the largest lack in words, and what every remedy would add
  judge(...)                half a year after a remedy: did the rating rise as expected? If not, another remedy comes next
  options(c, state, years)  for options.py: a statue, longer trains, or more of them so that one is always loading, where the rating stays under GOAL and it pays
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
import dataclasses, json
from dataclasses import dataclass, field
from world import runs

import config, economy, workless
import lines_base as w
from builder import Halt

STATUE_YEARS = 6           # a statue must earn its price back in this time
GOAL, AIM = 75, 80         # percent: below GOAL something must happen; between the two, where production grows most, only what pays in half the time
ALWAYS = .8                # part of the time that a train loads at a source: from here on one is always there
SHORT = .6                 # part of the cargo that the trains must be able to take; below it there are clearly too few
FALL, WITHIN, POOR = 8, 45, 50   # percent down in so many days: a rating can lose 9.4 a month at most; below POOR with a train load waiting and none loading
QUIET, CHECK, REST = 180, 180, 730   # days: between two alarms of one source; until a remedy is judged; before one that failed is tried again
STATUE, STEP = 26, 2.5     # points; days between two ratings
KEEP = 180                 # days that count in the averages
KNOWN = 60                 # days of looking before trains are bought on what was seen
AHEAD = 3                  # years of growth that count for a mine, farm or forest: a better rating now gives more cargo for as long as the line lasts
SURE = .8                  # part of the extra cargo that is counted
NOTES = config.DATA / 'ratings.json'


# -- the formula --------------------------------------------------------------
def speed_points(speed): return max(0, (min(255, int(speed)) - 85) // 4)
def pickup_points(days): return next((p for d, p in ((3, 130), (6, 95), (12, 50), (21, 25)) if days / STEP <= d), 0)
def pickup_mean(gap):
    """The average between two trains that fill at once and leave: `gap` days with nobody there."""
    return sum(pickup_points(gap * (n + .5) / 20) for n in range(20)) / 20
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

    @property
    def paper(self):
        """Units a year its trains can take when nothing holds them up."""
        return self.trains * self.load / self.trip * 365

    @property
    def real(self):
        """What the trains really do of that. Where a heap lies for months they take no more than comes in, whatever was calculated."""
        if self.heap < max(200, 2 * self.load) or not self.paper: return 1
        return max(.3, min(1, self.made * 12 * self.rating / 100 / self.paper))

    def capacity(self, more=0, load=None, trip=None):
        """Units a year its trains can take, with so many more."""
        return self.real * (self.paper + more * (load or self.load) / (trip or self.trip) * 365)

    def carried(self, percent, more=0, load=None, trip=None):
        out = self.made * 12 * min(100, percent) / 100
        return out if self.ample else min(out, self.capacity(more, load, trip))

    def money(self, percent, more=0, load=None, trip=None):
        """Units and pounds a year that a rating of `percent` brings above now, valued with care: SURE of the cargo, and of the change in
        production what the game does on average in AHEAD years."""
        was = self.carried(self.rating); extra = max(0, self.carried(percent, more, load, trip) - was)
        if self.grows and extra: extra += (growth(percent) - growth(self.rating)) * AHEAD * was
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


def alarm(q, m, today, goods, mine, sid, renewing):
    """Has this source gone wrong just now? The averages would show it only months later."""
    live = goods[2]; past = m['past'] = [p for p in m.get('past', [])[-1:] if today - p[0] >= 0] if m.get('past') and today - m['past'][-1][0] > WITHIN else [p for p in m.get('past', []) if 0 <= today - p[0] <= WITHIN]; top = max([p[1] for p in past], default=live)
    if not past or today - past[-1][0] >= 5: past.append([today, live])
    load = sum(v['room'] for v in mine) / len(mine) if mine else 0; poor = live < POOR and mine and goods[1] >= load and not any(v['loading'] and v['last_station'] == sid for v in mine)
    since = m['poor'] = m.get('poor') or today if poor else 0; fell = top - live >= FALL and live < AIM and live <= m['rating'] - FALL / 2; stands = poor and today - since >= 10
    if m.get('alarm') and live >= max(m['alarm'][1] + FALL, POOR) and today - m['alarm'][0] >= 60: m.pop('alarm')  # it recovered, so the next fall is news
    if not (fell or stands) or m.get('alarm') and today - m['alarm'][0] < QUIET: return False
    m['alarm'] = [today, live]; m['days'] = min(m['days'], 20)  # what was before says little now
    w.log(f"rating alarm {q['a']} - {q['b']}: " + (f'{live}% now, {top}% {today - min(p[0] for p in past if p[1] == top)} days ago' if fell else f'{live}%') + f', {goods[1]:,} waiting, {len(mine)} trains.' + (' Its trains are being replaced.' if q['id'] in renewing else ' Its trains are looked at now.'))
    return q['id'] not in renewing


def look(c, state, trains=None, stations=None):
    """Average rating, heap and loading trains of every source. After a change in its trains a source forgets sooner what was before."""
    import jams
    called, renewing = [], jams.renewing()
    n, today = notes(), day_of(c.status()); trains = trains if trains is not None else [v for v in c.vehicles() if v['primary']]
    here = {s['id']: s for s in (stations if stations is not None else c.stations())}; seen = n.setdefault('seen', {})
    for q in state['lines']:
        if q['state'] != 'running' or not q.get('stations'): continue
        mine = [v for v in trains if runs(v, q) and not v['stopped']]
        for i in ends(q):
            sid = q['stations'][i]; goods = next((g for g in here.get(sid, {}).get('cargo', []) if g[0] == q['cargo'] and g[2]), None); k = spot(q, sid); m = seen.get(k)
            if goods is None: continue
            if m and m['cargo'] == q['cargo'] and alarm(q, m, today, goods, mine, sid, renewing): called.append(q['id'])
            if m and today < m.get('from', 0): continue
            now = {'rating': goods[2] + .5, 'waiting': waiting_points(goods[1]), 'heap': goods[1], 'loading': any(v['loading'] and v['last_station'] == sid for v in mine)}
            days = today - m['day'] if m else 0
            if m and 0 <= days < 120 and m['cargo'] == q['cargo']:
                if days == 0: continue
                if m['trains'] != len(mine): m['days'] = min(m['days'], 30)
                part = days / (min(m['days'], KEEP) + days); m.update({k: m[k] + part * (v - m[k]) for k, v in now.items()}, day=today, days=min(m['days'] + days, KEEP), trains=len(mine))
            else: seen[k] = {a: m[a] for a in ('past', 'alarm') if m and a in m and m['cargo'] == q['cargo']} | now | {'day': today, 'days': 0, 'trains': len(mine), 'cargo': q['cargo'], 'loading': float(now['loading'])}
    keep(n)
    for i in called: jams.hurry(i)
    return bool(called)


def spot(q, sid):
    """The key of a station in our notes. A second cargo from the same place has its own rating."""
    return f"{sid}/{q['cargo']}" if q.get('mate') else str(sid)


def town_of(world, name, tile):
    """The town a station belongs to: the one in its name, or for a station that got another name the nearest one, as when it was built."""
    named = max((t for t in world.towns if name.startswith(t['name'])), key=lambda t: len(t['name']), default=None)
    return named or min(world.towns, key=lambda t: abs(t['tile'][0] - tile[0]) + abs(t['tile'][1] - tile[1]), default=None)


def sources(c, world, state, seen=None):
    """Every cargo source of the running lines, as it did lately."""
    import passing, strategy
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
            sid = q['stations'][i]; at = places.get(q['src'] if i == 0 else q['dst']); m = seen.get(spot(q, sid))
            if not m or not at or sid not in here or m['cargo'] != q['cargo']: continue
            town = town_of(world, here[sid]['name'], here[sid]['tile'])
            if not town: continue
            made = plan.get('supply') if i or isinstance(q['src'], str) else world.usual(at, q['cargo']) if at.get('turns') else next((p[1] for p in at['produces'] if p[0] == q['cargo']), 0)
            if isinstance(at['id'], str): made = reach(world, at, q['cargo'], [seen.get(str(o['stations'][k])) for o in state['lines'] if o['state'] == 'running' and o.get('stations') and o['cargo'] == q['cargo'] for k in ends(o) if o['src' if k == 0 else 'dst'] == at['id']]) or made
            slow = passing.longer(len(mine), passing.widest(plan['mainline']['lanes']['out'], q['loops'])) if q.get('loops') else 1
            grows = not isinstance(at['id'], str) and not at.get('turns') and not at.get('processing') and not (world.status.get('climate') == 0 and world.cargos[q['cargo']]['label'] == 'OIL_')  # oil wells in a temperate land only shrink
            out.append(Source(q, sid, i, at['name'], q['cargo'], town['id'], (made or 0) / count[q['src'], q['cargo']] * (.5 if at.get('other_stations') else 1), grows, len(mine), sum(v['room'] for v in mine) / len(mine),
                              trip_days(far, pace) * slow, far, sum(speed_points(speeds.get(v['engine']) or 0) for v in mine) / len(mine), sum(age_points(v.get('age', 9999) / 365) for v in mine) / len(mine), best,
                              m['rating'], m['waiting'], m['heap'], m['loading'], bool(town.get('statue')), m['days'], world.cargos[q['cargo']]))
    return out


def reach(world, town, cargo, ours):
    """People or mail a month that one of our stations in this town reaches: what was carried last month, divided by the rating. The plan of
    the line has a guess from the year it was built. 0 where others carry too, for then it cannot be told apart."""
    ours = [m['rating'] for m in ours if m]; row = next((p for p in town['produces'] if p[0] == cargo), None)
    if not row or not ours or any(not q['ours'] and q['vehicles'] for q in world.companies): return 0
    return min(row[1], row[2] / max(.1, sum(ours) / len(ours) / 100)) / len(ours)


def trip_days(distance, speed): return 2.4 * distance / (economy.TILES_A_DAY * speed * .85) + 10  # as in strategy.train_options


def words(s, e):
    p = e['parts']; best = max(((k, r) for k, r in e['remedies'].items() if k != 'new trains'), key=lambda r: r[1]['money'], default=None)
    return (f"rating {s.name}, {s.cargo_row['name']}: {s.rating:.0f}%. Points: pickup {p['pickup']} of 130, waiting {p['waiting']} of 40, speed {p['speed']}, statue {p['statue']} of 26, new trains {p['age']} of 33. "
            f"Mostly {e['lack']}" + (f"; worth most: {best[0]}, {best[1]['cargo']:,} more a year for {best[1]['money']:,}." if best and best[1]['money'] else '.'))


def tell(found, today, why=None):
    """Say the cause for every source under GOAL, and what was considered in vain: once a year, or when it is another cause."""
    n = notes(); told = n.setdefault('told', {})
    for s, e in found:
        k, old = str(s.station), told.get(str(s.station))
        if s.rating >= GOAL:
            if old: del told[k]; w.log(f"rating {s.name}, {s.cargo_row['name']}: {s.rating:.0f}%, that is good.")
            continue
        cause = 'waits' if e['lack'].endswith('waits') else e['lack']
        if old and today - old['day'] < 365 and (old['cause'] == cause or today - old['day'] < 60): continue
        told[k] = {'day': today, 'cause': cause}; vain = (why or {}).get(s.station)
        w.log(words(s, e) + (f" It stays below {GOAL}%: {'; '.join(vain)}." if vain else ''))
    keep(n)


def yearly(found, year):
    """One line a year about all sources together."""
    n = notes(); rows = [s for s, _ in found]
    if not rows or n.get('year') == year: return
    n['year'] = year; keep(n); worst = sorted(found, key=lambda q: q[0].rating)[:3]; count = lambda lo, hi: sum(lo <= s.rating < hi for s in rows)
    w.log(f"ratings {year}: {len(rows)} sources, {sum(s.rating for s in rows) / len(rows):.0f}% on average; {count(AIM, 999)} at {AIM}% or more, {count(GOAL, AIM)} from {GOAL} to {AIM}%, {count(0, GOAL)} below. "
          "Worst: " + '; '.join(f"{s.name} ({s.cargo_row['name']}) {s.rating:.0f}%, {e['lack']}" for s, e in worst) + '.')


def judge(found, today, busy=()):
    """Half a year after a remedy: did the rating rise? A kind that brought less than half of what was expected is not tried again there for REST days."""
    n = notes(); by = {s.station: s for s in found}; left = []
    for t in n.get('tried', []):
        s = by.get(t['station'])
        if s and t['kind'] == 'trains': t['day'] = max(t['day'], s.line.get('added', 0) if not s.line.get('settle') else today)  # behind a second lane or a passing place they come later
        if today - t['day'] < CHECK or t['line'] in busy or s and s.seen < KNOWN: left.append(t); continue  # its trains are still being changed
        if not s or t['cargo'] != s.cargo: continue
        good = s.rating - t['before'] >= .5 * (t['expected'] - t['before'])
        w.log(f"rating {s.name}, {s.cargo_row['name']}: after {t['kind']} it is {s.rating:.0f}%, expected {t['expected']:.0f}%, before {t['before']:.0f}%." + ('' if good or s.rating >= AIM else ' That did not do enough, so something else comes next.'))
        if t.get('was') and s.rating < t['before'] - 2: n.setdefault('back', {})[str(t['line'])] = t['was'] + [t['before']]
        if not good and s.rating < AIM: n.setdefault('failed', {})[f"{t['station']} {t['kind']}"] = today
    n['today'] = today; n['tried'] = left; n['failed'] = {k: d for k, d in n.get('failed', {}).items() if today - d < REST}; keep(n)


def back(c, world, state, found):
    """The old number of wagons again, where longer trains made it worse."""
    import renewal
    from options import Option
    n, out = notes(), []; wanted = n.get('back', {})
    if not wanted: return out
    for a in renewal.look(c, world, state):
        if not (old := wanted.get(str(a.q['id']))) or a.q['id'] in world.renewing or a.q.get('trouble'): continue
        (e, g, now), (wagon, cars, before) = a.usual, old; s = next((s for s in found if s.line['id'] == a.q['id']), None)
        if not g or g['id'] != wagon or now <= cars or not s or s.rating >= before: del wanted[str(a.q['id'])]; continue  # it is another train by now, or it recovered
        if 'unknown' in str(c.cmd('shorten', {'vehicle': a.trains[0]['id'], 'keep': cars}, test=True).get('error')): continue  # an older client cannot do this
        gain = max(500, s.money(before)[1])
        out.append(Option('shorter trains', f"{s.name} fell from {before:.0f}% to {s.rating:.0f}% with longer trains, so they get {cars} {g['name']} again instead of {now}", sum(a.change(v, e, g, cars, False) for v in a.trains), gain, a.days, 'ratings',
                          {'kind': 'trains', 'lines': [a.q['id']], 'todo': {str(a.q['id']): {'engine': e['id'], 'wagon': wagon, 'wagons': cars, 'most': True}}, 'expect': [[s.station, s.rating, before]]}))
    keep(n | {'back': wanted}); return out


def open_to(n, s, kind):
    """May this kind of work on the trains be done for the source? Not while the last one must still show what it does, nor when it failed there.
    Where the trains can take less than SHORT of what the source should give, one step more cannot be too much: that waits for a round trip only."""
    if economy.cover(s.capacity(), s.made) < SHORT and (kind == 'trains' or f'{s.station} {kind}' not in n.get('failed', {})): return not any(t['station'] == s.station and n.get('today', 0) - t['day'] < s.trip for t in n.get('tried', []))
    return f'{s.station} {kind}' not in n.get('failed', {}) and not any(t['station'] == s.station and t['kind'] not in ('statue', 'waiting') for t in n.get('tried', []))


# -- remedies -----------------------------------------------------------------
def costs_house(c, world, town, brought):
    """The station that might stop accepting what we bring when this statue is built, or None. The game takes open land among the 25 tiles in
    the middle of the town, and without that it tears down the house nearest to it, which can be the one a station needs."""
    (x, y), size = town['tile'], world.status['map']; ox, oy = max(1, x - 2), max(1, y - 2)
    if any(q[0] >> 4 in (0, 4) and not (len(q) > 7 and q[7] & 16) for q in c.tiles(ox, oy, min(size[0] - 1 - ox, 5), min(size[1] - 1 - oy, 5))): return None  # 16: too steep
    near = [s for s in world.stations if abs(s['tile'][0] - x) + abs(s['tile'][1] - y) < 40 and any(g[3] and (s['id'], g[0]) in brought for g in s['cargo'])]
    for s, area in zip(near, c.call('catchment', list=[[*s['tile'], s['w'], s['h']] for s in near])['areas'] if near else ()):
        for cargo, _, _, taken in s['cargo']:
            if taken and (s['id'], cargo) in brought and area['accepts'].get(str(cargo), 0) < 16: return s['name']  # 8 is needed and one house gives up to 8
    return None


def statues(c, world, state, found, why):
    """One statue helps every station of its town, for good. The game asks for no good name with the town, only for the money and a tile near its middle."""
    import strategy
    from options import Option
    if not strategy.flush(world): return []  # while money is short new lines come first; after that it is a purchase like any other, and the one that helps a mine where a train always waits
    out, brought = [], {(i, q['cargo']) for q in state['lines'] for i in (q.get('stations') or [])[0 if isinstance(q['src'], str) else 1:]}
    for town in world.towns:
        mine = [s for s in found if s.town == town['id']]
        if town.get('statue', True) or not any(s.rating < AIM for s in mine): continue
        say = lambda text: [why.setdefault(s.station, []).append(text) for s in mine]
        rows = [(s, *s.money(min(100, s.rating + STATUE / 2.55))) for s in mine]; gain = sum(m for _, _, m in rows)
        if gain <= 0: say('a statue would bring no cargo that the trains can carry'); continue
        test = c.cmd('statue', {'town': town['id']}, test=True)
        if not test.get('ok'): say(f"a statue is refused, {test.get('error')}"); continue  # no money, no room in the middle, or a town that does not want us
        if name := costs_house(c, world, town, brought): say(f'a statue would take a house away, and then {name} may accept less'); continue
        say(f"a statue costs {test['cost']:,} for {gain:,.0f} a year")
        if test['cost'] > STATUE_YEARS * gain: continue
        out.append(Option('statue', f"a statue in {town['name']}: 10% more rating for {', '.join(s.name for s in mine)}, {sum(x for _, x, _ in rows):,.0f} more cargo a year", test['cost'], gain - test['cost'] * world.limits['interest'] / 100, 30,
                          'ratings', {'line': f"statue {town['id']}", 'town': town['id'], 'expect': [[s.station, s.rating, min(100, s.rating + STATUE / 2.55)] for s in mine]}))
    return out


def more_trains(c, world, state, found, why):
    """Trains for a source where none loads for long or a heap lies, up to what both its stations can handle.

    strategy.train_options does this by the cargo that is there now and stops at 12 trains. This one goes by how the source did for months."""
    import jams, passing, stations, strategy
    from options import Option
    out, today, all_ = [], strategy.day_of(world.status), stations.notes()
    for both in by_line(found, 'trains').values():
        s = both[0]; say = why.setdefault(s.station, []).append
        if s.bunched: say('it has trains enough, but they run in a bunch')
        q = s.line; f = config.DATA / f"line_{q['id']}.json"
        none = not q['double'] and strategy.no_lane(world, q)
        if content(s) or q.get('settle') or q.get('adding'): continue
        if q['id'] in world.renewing and (not world.wishes.get(q['id']) or q['id'] in world.midway and economy.cover(s.capacity(), s.made) >= SHORT): say('its trains are being replaced first'); continue  # far too little room cannot wait for that, nor for a job of more than a year
        if today - max([q.get('added', 0), *q.get('adds', [])]) < s.trip or not jams.advice(q['id'], line=q)['add_trains'] or strategy.stuck(world, q): continue  # the last ones must show first what they do
        plan = json.loads(f.read_text(encoding='utf-8')); ends_ = stations.places(state); places, had = {}, q.get('loops') or []; least, _ = strategy.pace(world, state, q)
        if text := strategy.no_way_out(q) or workless.queued(q, world.trains, world.stations): say(text); continue
        limit = min([world.slots, 3, q.get('room', 99) - s.trains])
        for sid in q['stations']:  # both ends, with the trains of all lines that go there
            if sid not in ends_: continue
            line, which, at = ends_[sid]; use = stations.fullness(world, sid, line, which, at, all_.get(str(sid), {}).get('meter')); limit = min(limit, int((stations.WARN - use['full']) * use['can'] * s.trip / 30.4))
        if not q['double'] and 'mainline' in plan:
            lane = plan['mainline']['lanes']['out']; places = {0: (0, None, None, passing.most(len(had)), passing.widest(lane, had))} if had else {}
            places |= {k: (*v, passing.most(len(had) + k), passing.widest(lane, [*had, *v[1]])) for k, v in passing.offer(c, world, q).items()}
        if none and not places: say('there is no room for a second lane nor for a passing place, so it keeps one train')
        ways = [(0, None, 99, 0)] if q['double'] else [(cost, k, all_in, part) for k, (cost, _, _, all_in, part) in places.items()] + ([] if none or had else [(strategy.track_cost(q), None, 99, 0)])
        alone = s.trip / passing.longer(s.trains, passing.widest(plan['mainline']['lanes']['out'], had)) if had else s.trip  # days for a round when no train had to wait
        best, tried = None, None
        for k in places if had else ():  # its trains wait for each other: one more place alone may help
            if not k: continue
            track, part = places[k][0], places[k][4]; money, rows = better(both, s.trains, s.load, alone * passing.longer(s.trains, part)); gain = money - .02 * track
            if gain > 0 and track <= world.spendable and (best is None or gain - world.scarce * track > best[0]): best = gain - world.scarce * track, gain, track, 0, None, rows, k
        if limit < 1: say('no more trains fit on its line and stations')
        for o in economy.offers(strategy.fast_only(world, least), plan['railtype'], q['cargo'], s.made, s.distance, s.distance * 1.15, lambda double: 0, strategy.fits(q, plan, state), 1, both=isinstance(q['src'], str), rated=.75) if limit > 0 else ():
            load = o.wagons * o.wagon['capacity']; trip = trip_days(s.distance, o.engine['speed'])
            if not o.double or 2 * load < s.load: continue  # a tiny train takes as much of the track as a full one
            wish = world.wishes.get(q['id'])
            if wish and (o.engine['id'], o.wagon['id']) != (wish['engine'], wish['wagon']): continue
            for track, loops, part, n in [(t, k, part, n) for t, k, all_in, part in ways for n in range(1, min(limit, all_in - s.trains) + 1)]:
                new = s.trains + n; mean = (s.trains * s.load + n * load) / new; money, rows = better(both, new, mean, new / (s.trains / alone + n / trip) * (passing.longer(new, part) if loops is not None else 1))
                gain = money - n * (o.engine['running'] + o.wagons * o.wagon['running'] + o.train_cost / max(5, o.engine['life'] / 365)); price = n * o.train_cost + track
                worth = gain - o.rate * price
                if tried is None or gain > tried[1]: tried = price, gain, n
                if gain > 0 and price <= world.spendable and (best is None or worth > best[0]): best = worth, gain, price, n, o, rows, loops
        if tried: say(f"{tried[2]} more trains cost {tried[0]:,.0f} for {tried[1]:,.0f} a year")
        if best:
            _, gain, price, n, o, rows, loops = best
            if o is None:
                out.append(Option('trains', f"{s.name} keeps a rating of {s.rating:.0f}%, its trains wait for each other: {loops} more passing place{'s' if loops > 1 else ''}, for about {rows[0][2]:.0f}%", price, gain, s.trip, 'ratings',
                                  {'line': q['id'], 'offer': None, 'expect': rows, 'places': places[loops][1:3]})); continue
            out.append(Option('trains', f"{s.name} keeps a rating of {s.rating:.0f}%, {explain(s)['lack']}: {n} more {o.engine['name']} with {o.wagons} {o.wagon['name']}, for about {rows[0][2]:.0f}%" + ('' if q['double'] or loops == 0 else f", and {loops} passing place{'s' if loops > 1 else ''}" if loops else ', and the second lane'), price, gain, s.trip, 'ratings',
                              {'line': q['id'], 'offer': dataclasses.replace(o, trains=n, capital=price, net=gain), 'expect': rows} | ({'places': places[loops][1:3]} if loops else {})))
    return out


def longer(c, world, state, found, why):
    """More wagons where the trains take too little. The platforms have room for them and a wagon costs a tenth of an engine, while one line has
    only so many trains. renewal.py judges this by what trains can do on paper, and never for lines between towns; here a heap that stays for months counts."""
    import renewal, strategy
    from options import Option
    out = []; poor = {i: v for i, v in by_line(found, 'better trains').items() if not content(v[0])}
    if not poor or not strategy.renews(state): return out
    for a in renewal.look(c, world, state):
        both, (e0, g, n0) = poor.get(a.q['id']), a.usual
        if not both or a.q['id'] in world.renewing or a.q.get('settle') or a.q.get('adding') or not g['for_sale']: continue
        s = both[0]
        if text := workless.queued(a.q, world.trains, world.stations): why.setdefault(s.station, []).append(text); continue
        least, best = min(a.specs[v['engine']]['speed'] for v in a.trains), None; was, pace = days(world, a, e0, g, n0), renewal.speeds(world, a.cargo, e0, g, n0)
        waits = not isinstance(s.line['src'], str) or s.station in s.line.get('waits', [])
        for e in [e0] if e0['for_sale'] else [e for e in world.engines if renewal.pulls(e, a.railtype) and e['speed'] >= e0['speed']]:
            wear = 0 if e is e0 else len(a.trains) * e['cost'] / renewal.life(e)
            for n in range(n0, int((a.room - e['length'] * (2 if e['dual'] else 1)) // g['length']) + 1):
                load = n * g['capacity']
                if load < 1.2 * s.load or n > a.q.get('most', 99) or not renewal.fills(s.trains, n0, n, load, s.made * s.rating / 100 / 30.4 if waits else None, s.heap, pace, renewal.speeds(world, a.cargo, e, g, n), s.made * s.rating / 100 / 30.4 * s.trip / s.trains if waits else 0): continue
                trip = s.trip * days(world, a, e, g, n) / was; money, rows = better(both, s.trains, load, trip)
                price = sum(a.change(v, e, g, n, False) for v in a.trains); gain = money - wear - len(a.trains) * n * g['cost'] / 15
                if gain > 0 and e['speed'] >= least and price and price <= world.spendable and (best is None or gain - .15 * price > best[0]): best = gain - .15 * price, gain, price, e, n, rows
        if not best: why.setdefault(s.station, []).append('longer trains would not pay, fill too slowly, or do not fit the platforms')
        if best:
            _, gain, price, e, n, rows = best; percent = rows[0][2]
            out.append(Option('better trains', f"{s.name} keeps a rating of {s.rating:.0f}%, {explain(s)['lack']}: {len(a.trains)} x {e['name']} with {n} {g['name']} instead of {n0}" + (f', for about {percent:.0f}%' if percent > s.rating + 1 else ''), price, gain, a.days, 'ratings',
                              {'kind': 'trains', 'lines': [a.q['id']], 'todo': {str(a.q['id']): {'engine': e['id'], 'wagon': g['id'], 'wagons': n}}, 'expect': rows, 'was': [g['id'], n0]}))
    return out


def days(world, a, e, g, n):
    """Days for a round with this train, the weight of its cargo on the slopes included."""
    own = e['weight'] * (2 if e['dual'] else 1); full = g['weight'] + g['capacity'] * a.cargo['weight'] / 16 * (world.limits.get('freight_weight', 1) if a.cargo['freight'] else 1); tonnes = own + n * full
    up, flat = economy.speed_on(e, tonnes, min(tonnes, own + full), world.limits['slope']), economy.speed_on(e, tonnes, 0, world.limits['slope'])
    return a.distance * 1.1 / (economy.TILES_A_DAY * .9) * (1 / max(1, .85 * flat + .15 * up) + 1 / e['speed']) + 8


def model(s, trains, load, trip):
    """The rating in percent that so many trains would give on paper, and units a year they can take.

    Trains that wait for a full load: the part of the time that nobody loads follows from how much of their capacity the source needs. With one
    train that needs half of it, half the time; with one train more than it takes, never. Between towns nobody waits, so the time between two trains counts."""
    town = isinstance(s.line['src'], str); room = s.real * trains * load * 365 / trip; fixed = s.speed + s.age + STATUE * s.statue; percent = 60
    for _ in range(30):
        used = s.made * 12 * percent / 100 / max(room, 1); there = 0 if town or used >= 1 else min(1, trains * (1 - used))
        points = fixed + there * 130 + (1 - there) * pickup_mean(trip / trains / s.real) + (40 if used < .9 else min(s.waiting, 10))
        percent += .5 * (min(100, points / 2.55) - percent)
    return percent, room


def most(s): return max(s.rating, (s.speed + 130 + 40 + 33 + STATUE * s.statue) / 2.55)  # what the game gives at best with such an engine


def better(all_, trains, load, trip):
    """What other trains bring at all loading ends of a line: (extra pounds a year, [[station, rating now, rating then]]). Only the difference
    between two calculations counts, on top of the rating it really has."""
    money, rows = 0, []
    for s in all_:
        percent, room = model(s, trains, load, trip); percent = min(most(s), s.rating + max(0, percent - model(s, s.trains, s.load, s.trip)[0])); was = s.carried(s.rating)
        extra = max(0, min(room, s.made * 12 * percent / 100) - was)
        if s.grows and extra: extra += (growth(percent) - growth(s.rating)) * AHEAD * was
        # What is loaded first waits in the train until it is full, and is paid less for that.
        aboard = lambda load, trip: trip / 2 + (0 if isinstance(s.line['src'], str) else max(0, load - s.heap) / max(.1, s.made * s.rating / 100 / 30.4) / 2); pay = lambda units, days: economy.income(s.cargo_row, units, s.distance, days)
        now, then = aboard(s.load, s.trip), aboard(load, trip); money += pay(SURE * extra, then) + pay(was, then) - pay(was, now); rows.append([s.station, s.rating, percent])
    return money, rows


def shuttle(both, trains, load, trip, waits):
    """[(rating on paper, units a year)] at both ends of a line between towns, when trains wait for a full load at the stations `waits`.

    All trains go at the pace of the end that fills them slowest, so waiting in a small town takes trains away from the large one. In a test it
    raised the small end from 53 to 85% and lowered the large one, with six times as many people, from 55 to 38%."""
    fleet = sum(s.real for s in both) / len(both) * trains * 365 / trip; percents = [60] * len(both)
    for _ in range(40):
        loads = [s.made * 12 * p / 100 / load for s, p in zip(both, percents)]  # that come together in a year
        trips = max(.5, min([fleet, *(n for s, n in zip(both, loads) if s.station in waits)])); spare = trains * (1 - trips / fleet) / max(1, len(waits))
        for k, s in enumerate(both):
            there = min(1, spare) if s.station in waits and loads[k] <= trips * 1.05 else 0
            points = s.speed + s.age + STATUE * s.statue + there * 130 + (1 - there) * pickup_mean(365 / trips) + (40 if loads[k] < trips * 1.1 else min(s.waiting, 10))
            percents[k] += .3 * (min(100, points / 2.55) - percents[k])
    if spare > 2: return [(0, 0)] * len(both)  # more than its platforms hold would stand in a queue
    return [(p, min(trips * load, s.made * 12 * p / 100)) for s, p in zip(both, percents)]


def waiting(c, world, state, found, why):
    """Between towns trains leave with whoever is there, so most of the time nobody loads and the rating stays low. Where the line as a whole
    gains by it they get the order to wait for a full load at one end or both; the order is taken back when that is better again."""
    from options import Option
    out, n, lines = [], notes(), {}; used = [i for q in state['lines'] if q['state'] == 'running' for i in q.get('stations') or []]
    for s in found: lines.setdefault(s.line['id'], []).append(s)
    for both in lines.values():
        q = both[0].line; now = set(q.get('waits', [])); ids = [s.station for s in both]
        if not isinstance(q['src'], str) or len(both) < 2 or not q['double'] or q['id'] in world.renewing and not now or q.get('settle') or q.get('adding'): continue
        if min(s.seen for s in both) < KNOWN or min(s.rating for s in both) >= AIM or min(s.made for s in both) <= 0 or any(used.count(i) > 1 for i in ids): continue
        if any(t['line'] == q['id'] and t['kind'] == 'waiting' for t in n.get('tried', [])): continue
        a, best = both[0], None; old = shuttle(both, a.trains, a.load, a.trip, now)
        for wish in [set()] if any(f'{i} waiting' in n.get('failed', {}) for i in ids) else [set(), {ids[0]}, {ids[1]}, set(ids)]:
            if wish == now: continue
            gain, rows = 0, []
            for s, (p0, u0), (p1, u1) in zip(both, old, shuttle(both, a.trains, a.load, a.trip, wish)):
                late = lambda w: 30.4 * a.load / max(1, s.made * s.rating / 100) / 2 if s.station in w else 0; pay = lambda units, w: economy.income(s.cargo_row, units, s.distance, a.trip / 2 + min(late(w), 60)); was = s.carried(s.rating)
                gain += pay(was + SURE * max(0, u1 - u0) - max(0, u0 - u1), wish) - pay(was, now); rows.append([s.station, s.rating, max(0, min(100, s.rating + p1 - p0))])
            if gain > max(1_000, best[0] if best else 0): best = gain, wish, rows
        if not best: why.setdefault(min(both, key=lambda s: s.rating).station, []).append('to let its trains wait for a full load would cost the other end more') if not now else None; continue
        gain, wish, rows = best; one = next((v for v in world.trains if runs(v, q)), None); new = next(iter(sorted(wish ^ now)))
        if not one or not c.cmd('order_load', {'vehicle': one['id'], 'station': new, 'full': new in wish}, test=True).get('ok'): continue  # an older client does not know this
        names = ' and '.join(s.name for s in both if s.station in wish)
        out.append(Option('waiting', f"{q['a']} - {q['b']}: its trains " + (f'wait for a full load at {names}' if names else 'no longer wait for a full load') + ', for about ' + ' and '.join(f'{p:.0f}% instead of {r:.0f}%' for _, r, p in rows), 0, gain, 30, 'ratings', {'line': q['id'], 'waits': sorted(wish), 'expect': rows}))
    return out


def by_line(found, kind):
    """{line id: its loading ends, the poorest first} for lines whose trains need something."""
    n, out = notes(), {}
    for s in sorted(found, key=lambda s: s.rating): out.setdefault(s.line['id'], []).append(s)
    return {i: v for i, v in out.items() if v[0].rating < AIM and min(s.seen for s in v) >= KNOWN and all(open_to(n, s, kind) for s in v)}


def content(s):
    """More or longer trains bring this source nothing. Where the production can grow one train should always stand there and load."""
    return s.bunched or s.parts['pickup'] > 100 and s.parts['waiting'] > 25 and (not s.grows or s.loading >= ALWAYS or s.parts['pickup'] > 120)


def options(c, state, years=4):
    from world import World
    import jams
    world = World(c); today, found, why = day_of(world.status), sources(c, world, state), {}; known = [s for s in found if s.seen >= KNOWN]; judge(found, today, jams.renewing())
    out = statues(c, world, state, found, why) + back(c, world, state, found) + waiting(c, world, state, found, why) + longer(c, world, state, found, why) + more_trains(c, world, state, found, why)
    # Under GOAL all that pays is good; from there to AIM only what pays back in half the time.
    out = [o for o in out if o.payback < years * (1 if min(b for _, b, _ in o.data['expect']) < GOAL else .5)]
    for o in out:
        for sid, *_ in o.data['expect']: why.pop(sid, None)  # something is done about it
    rows = [(s, explain(s)) for s in known]; tell(rows, today, why); yearly(rows, world.status['year']); return out


def do(c, option, state):
    """Carry it out, and write down what is expected of it."""
    import renewal, strategy
    from world import World
    world = World(c); today, found = day_of(world.status), {s.station: s for s in reversed(sources(c, world, state))}
    if option.kind == 'shorter trains':  # and it stays at that
        q = next(q for q in state['lines'] if q['id'] == option.data['lines'][0]); q['most'] = option.data['todo'][str(q['id'])]['wagons']; strategy.save(state)
    spent = passes(c, option, state) if option.data.get('places') else strategy.add_trains(c, option, state) if option.kind == 'trains' else renewal.do(c, option, state) if option.kind in ('better trains', 'shorter trains') else wait(c, option, state, world) if option.kind == 'waiting' else statue(c, option, world)
    if option.kind == 'trains' and not (q := next(q for q in state['lines'] if q['id'] == option.data['line']))['double'] and not q.get('loops'): return spent  # no room for the second lane, so nothing was done that could be judged
    n = notes()
    for sid, before, expected in option.data['expect']:
        if sid not in found: continue
        n.setdefault('tried', []).append({'station': sid, 'cargo': found[sid].cargo, 'line': found[sid].line['id'], 'kind': option.kind, 'day': today, 'before': before, 'expected': expected} | ({'was': option.data['was']} if option.data.get('was') else {}))
    if option.kind == 'shorter trains': n.get('back', {}).pop(str(option.data['lines'][0]), None)
    for sid, *_ in option.data['expect']:
        # The rating moves for a month, and what was seen before says nothing about after.
        if m := n.get('seen', {}).get(str(sid)): m.update({'days': 0, 'from': today + 45, 'day': today + 45} | ({'rating': expected} if option.kind == 'statue' else {}))
    keep(n); return spent


def passes(c, option, state):
    """Passing places first; strategy.settle() buys the trains once the old one has driven through."""
    import passing, strategy
    q = next(q for q in state['lines'] if q['id'] == option.data['line']); o = option.data['offer']; had = q.get('spent', 0); strategy.track_cost(q)
    if passing.lay(c, q, state, *option.data['places'], o.trains if o else 0):
        if o: q['train'] = {'engine': o.engine['id'], 'wagon': o.wagon['id'], 'wagons': o.wagons}; q['train_cost'] = o.train_cost
        q['added'] = strategy.day_of(c.status()); strategy.save(state)
    return q.get('spent', 0) - had


def wait(c, option, state, world):
    import strategy
    q = next(q for q in state['lines'] if q['id'] == option.data['line']); b = strategy.crew(c, 1_000, world.reserve)
    q['waits'] = option.data['waits']; strategy.save(state)  # first, so that a new train gets the same orders
    for v in world.trains:
        for i in q['stations'] if runs(v, q) else ():
            a = {'vehicle': v['id'], 'station': i, 'full': i in q['waits']}
            if not c.cmd('order_load', a, test=True).get('ok'): continue  # it has this order, or shares it with one that was told already
            r = b._post({'name': 'order_load', 'args': a})
            if not r.get('ok') or not b._wait(lambda: not c.cmd('order_load', a, test=True).get('ok')): raise Halt('uncertain', f"the orders of train {v['id']} did not change")
    return 0


def statue(c, option, world):
    import strategy
    town = option.data['town']; there = lambda: next((t.get('statue') for t in c.call('towns')['towns'] if t['id'] == town), False)
    if there(): return 0
    b = strategy.crew(c, option.price * 1.25 + 1_000, world.reserve); r = b._post({'name': 'statue', 'args': {'town': town}})
    if not r.get('ok'): raise Halt('failed', f"statue: {r.get('error')}")
    if not b._wait(there): raise Halt('uncertain', 'the statue was ordered but is not there yet')
    w.log(f'statue built, spent {b.spent:,}'); return b.spent
