"""Brings the separate lines of one cargo together: many sources, one main line, one shared destination.

  gather.py plan [CARGO]    compares every destination for every cargo and says which sources would go where; reads only
  gather.py status

move.py judges one line at a time against every other use of the money. Here all lines of a cargo are judged together: with money to spare as many
sources as possible go to one place, but only those that earn as much there as now, the price spread over YEARS years, less at most LOSS. A source that
would lose more stays apart, and the log says why with the figures. The lines that are left are tried among themselves.

Order of work: the shared station gets its platforms first, then the sources move one after the other with move.py. The old line of a source runs on
until the new one has delivered; its trains are sold only when the bot may renew trains (OTTD_RENEW). data/gather.json is the memory, so an interrupted
run goes on. For the growth loop: step(c, state) at every look, after closures(c, state).

A source can close at any time. A branch that is not in use yet is then taken away again; one in use gives its trains to the other sources of the same
main line and is closed when the last train has left it. Before a move, a small source counts only for the years it probably still has.
"""
import copy
import functools
import json
import math
import sys

import numpy as np

import config
import economy
import hook
import link
import merge
import move
import routes
import stations
import lines_base as w
from builder import Halt, off
from options import Option
from world import GONE, World

YEARS = 15         # over which the price of a change is spread
LOSS = .05         # of what a source earns now, that it may lose for sharing. One that loses more stays apart
PLATFORMS = 4      # of the shared station. More do not raise the flow (docs/stations.md), but trains of several sources unload side by side
AGAIN = 360        # days before the lines of a cargo are compared again
SOON = 60          # days, when a line could not be judged because something is being done to it
TRIED = 3          # destinations that are really planned; the others only get an estimate


def path(): return config.DATA / 'gather.json'
def load(): return json.loads(path().read_text(encoding='utf-8')) if path().exists() else {'groups': [], 'asked': {}}
def save(g):
    tmp = path().with_suffix('.tmp'); tmp.write_text(json.dumps(g, indent=1, default=w.plain), encoding='utf-8'); tmp.replace(path())


def fit(world, q):
    """'' when this line may be touched now, else why not."""
    if q['state'] != 'running': return q['state']
    if q.get('trouble'): return q['trouble']
    if q['id'] in getattr(world, 'renewing', ()): return 'its trains are being replaced'
    if q.get('settle'): return 'it is being settled'
    return '' if move.trains(world, q) else 'no trains'


def makes(world, q): return next((n for i in world.industries if i['id'] == q['src'] for g, n, _ in i['produces'] if g == q['cargo']), 0)
def there(world, q): i = next((i for i in world.industries if i['id'] == q['src']), None); return bool(i) and i['name'] == q['a']
def spot(world, sid): return next((s['tile'] for s in world.stations if s['id'] == sid), None)


@functools.lru_cache(maxsize=None)
def lasts(amount, rating):
    """Years out of YEARS that a source of this size probably exists. The rule of the game with a smooth economy, the default: every month one chance in 22
    that the output changes by 4 to 23%, at least one step; up in 1 of 3 cases when up to 60% was taken away, in 2 of 3 up to 80%, above that in 5 of 6.
    On the lowest step it closes. The client does not tell which economy a server has; with the old kind a source closes in another way."""
    start = max(1, min(255, round(amount / (30.4 * 74 / 256)))); up = 1 / 3 if rating <= 60 else 2 / 3 if rating <= 80 else 5 / 6; at = np.arange(1, 256); move_ = np.zeros((256, 256)); move_[0, 0] = 1
    for r in at:
        step = np.maximum((np.arange(10, 60) * r) >> 8, 1); move_[r, r] += 21 / 22
        for way, p in ((1, up), (-1, 1 - up)): np.add.at(move_[r], np.clip(r + way * step, 1, 255), p / 22 / 50)
        move_[r, 0] += move_[r, 1]; move_[r, 1] = 0  # the lowest step is the end
    p, lived = np.zeros(256), 0; p[start if start > 1 else 0] = 1
    for _ in range(12 * YEARS): p = p @ move_; lived += p[1:].sum() / 12
    return float(lived)


def life(world, q):
    i = next((i for i in world.industries if i['id'] == q['src']), None); usual = getattr(world, 'usual', None)
    rated = next((g[2] for s in world.stations if s['id'] == q['stations'][0] for g in s['cargo'] if g[0] == q['cargo']), 0)
    return lasts(round(max(makes(world, q), usual(i, q['cargo']) or 0 if usual and i else 0)), round(rated))


def model(world, railtype, q, far, price=0, length=7, room=12):
    """Profit a year that economy.py expects for the source of q over this distance."""
    if far < 2 * length: return 0
    return max((o.net for o in economy.offers(world, railtype, q['cargo'], makes(world, q), far, 1.15 * far, lambda double: price, length, room)), default=0)


def alone(state, q):
    """No other line of this cargo unloads at the same station, so this one may still move."""
    return not any(o is not q and o['cargo'] == q['cargo'] and o['state'] == 'running' and o.get('stations') and o['stations'][-1] == q['stations'][-1] for o in state['lines'])


def pays(now, new, capital, years): return years > 0 and new - capital / years >= (1 - LOSS) * now


def compare(c, world, state, lines, say):
    """Every double line as the main line for all the others: [(total a year, line, {id: (now, then, price)})], the best first. Estimates."""
    import planner, strategy
    rows = []; now = {q['id']: move.earns(world, q) for q in lines}; mid = lambda q: spot(world, q['stations'][0]); apart = lambda a, b: abs(a[0] - b[0]) + abs(a[1] - b[1])
    mains = {q['id']: json.loads(f.read_text(encoding='utf-8')) for q in lines if q['double'] and not q.get('hook') and (f := config.DATA / f"mainline_{q['id']}.json").exists()}
    mains = {n: m for n, m in mains.items() if set(m['built']) == {'out', 'back'}}
    if not mains: return []
    rt = next(iter(mains.values()))['railtype']; grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); tile = strategy.track_price(c, grid, planner.masks(grid)[1], rt)
    said = sum(model(world, rt, q, apart(mid(q), spot(world, q['stations'][1]))) for q in lines); real = min(1, max(.3, sum(now.values()) / said)) if said else 1  # what lines really earn here, against the estimate
    for q in lines:
        if q['id'] not in mains: continue
        end, lane, then = spot(world, q['stations'][1]), np.array([p[:2] for p in mains[q['id']]['lanes']['out']]), {}
        for o in lines:
            if o is q: continue
            off = int(np.abs(lane - np.array(mid(o))).sum(1).min()); price = tile * (2.9 * off + 60) * 1.5; then[o['id']] = now[o['id']], real * model(world, rt, o, apart(mid(o), end)), price
        total = now[q['id']] + sum(max(a, b - p / YEARS) for a, b, p in then.values()); rows.append((total, q, then))
        say(f"All to {q['b']} over the line of {q['a']}: about {now[q['id']] + sum(b for _, b, _ in then.values()):,.0f} a year instead of {sum(now.values()):,.0f}, track about {sum(p for *_, p in then.values()):,.0f}. "
            + '; '.join(f"{o['a']} {then[o['id']][0]:,.0f} now, {then[o['id']][1]:,.0f} there" for o in lines if o is not q))
    return sorted(rows, key=lambda r: -r[0]), real


def plan_one(c, world, state, main, q, say):
    """The best real branch for this source onto the main line, delivering at the shared station, or None."""
    import strategy
    m = json.loads((config.DATA / f"mainline_{main['id']}.json").read_text(encoding='utf-8')); own = move.station(c, world, q); best = None; choices = [None]
    if own: near = copy.copy(own); own.far = 10 ** 6; choices = [own, near, None]
    fast = strategy.fast_only(world, strategy.pace(world, state, main)[0])
    for at in choices:
        try: found = hook.hook_options(c, fast, m, [q['src']], say, 1, {q['src']: at}, goal=main['stations'][1])
        except Halt as h: say(f"{q['a']}: {h.reason}"); break
        for o in found:
            if o.cargo == q['cargo'] and (best is None or o.profit - o.capital / YEARS > best.profit - best.capital / YEARS): best = o
    return best


def group(c, world, state, lines, say):
    """The best way to bring these lines together, really planned: {'main', 'take': [(line, option, now, then)], 'apart': {id: why}} or None."""
    rows = compare(c, world, state, lines, say)
    if not rows: return None
    rows, real = rows; best = None
    for _, main, then in rows[:TRIED]:
        found, apart = [], {}; last = ['']
        def told(text): last[0] = text; say('  ' + text)
        for q in lines:
            if q is main or not alone(state, q): continue
            last[0] = ''; o = plan_one(c, world, state, main, q, told); now = then[q['id']][0]
            if o is None: apart[q['id']] = f"no way to {main['b']}: {last[0].split(': ', 1)[-1]}"
            else:
                new, years = real * o.profit, life(world, q); text = f"it earns {now:,.0f} a year now and {new:,.0f} at {main['b']}, for {o.capital:,.0f} spread over the {years:.0f} of {YEARS} years it probably exists"
                if pays(now, new, o.capital, years): found.append((q, o, now, new)); say(f"  {q['a']} can go to {main['b']}: {text}")
                else: apart[q['id']] = text + f", so {new - o.capital / years if years else 0:,.0f} a year"
        take, total = found, sum(YEARS * (new - now) - o.capital for _, o, now, new in found); many = len(take) + sum(q['id'] != main['id'] and q['stations'][-1] == main['stations'][-1] for q in lines)
        for n, why in apart.items(): say(f"{move.line(state, n)['a']} stays apart from {main['b']}: {why}")
        if take and (best is None or (many, total) > (best['many'], best['total'])): best = {'main': main, 'take': take, 'apart': apart, 'total': total, 'many': many, 'real': real}
    return best


def plan(c, world, state, cargo, say):
    """Groups for all lines of a cargo; the lines that found no place are tried once more among themselves."""
    lines, out = [], []
    for q in state['lines']:
        if q['cargo'] != cargo or q.get('mate') or isinstance(q['src'], str) or q['state'] in ('given up', 'moved', 'moving', 'parked', 'closing', 'ending') or q.get('again') or q.get('hook') and not alone(state, q): continue  # again: faults.py opened it because the main line is full
        if any(o is not q and o['src'] == q['src'] and o['cargo'] == cargo and o['state'] == 'running' and o['id'] < q['id'] for o in state['lines']): say(f"{q['a']} - {q['b']} is left out: this source has another line"); continue
        if why := fit(world, q): say(f"{q['a']} - {q['b']} is left out now: {why}")
        else: lines.append(q)
    while len(lines) > 1 and (g := group(c, world, state, lines, say)):
        out.append(g); gone = {g['main']['id'], *(q['id'] for q, *_ in g['take'])}; lines = [q for q in lines if q['id'] not in gone]
        say(f"{g['main']['b']} gets the {world.cargos[cargo]['name'].lower()} of {', '.join([g['main']['a'], *(q['a'] for q, *_ in g['take'])])}: about {g['total']:+,.0f} against now over {YEARS} years, "
            f"for {sum(o.capital for _, o, *_ in g['take']):,.0f} with trains")
    return out


def sources(state, main):
    """How many sources bring their cargo to the end station of this main line."""
    return len({(q['src'], q['cargo']) for q in state['lines'] if q['state'] == 'running' and q.get('stations') and q['stations'][-1] == main['stations'][1]})


def grow(c, state):
    """One platform more at the shared end station for every source that joins: two sources get three, three get four. True when something was built."""
    import strategy
    for m in shared(state):
        n = sources(state, m); f = config.DATA / f"line_{m['id']}.json"
        if n < 2 or m['id'] in new_rails() or m['id'] in move.busy() or not f.exists(): continue
        if any(q['job'].get('line') == m['id'] for q in stations.notes().values() if 'job' in q): continue  # strategy.grow finishes that stage first
        info = json.loads(f.read_text(encoding='utf-8'))['stations'][1]; world = World(c); have, want = info['platforms'], min(world.limits['station_spread'], stations.BLOCK, n + 1); day = strategy.day_of(world.status)
        if have >= want or day - m.get('grew', -AGAIN) < (30 if m.get('wanted') != want else REFUSED): continue
        m.update(grew=day, wanted=want); strategy.save(state); said = []; widen(c, state, m, said.append, want, (1 if n >= 3 else GROW) * world.spendable)  # with three sources or more it cannot wait for a better moment
        now = json.loads(f.read_text(encoding='utf-8'))['stations'][1]['platforms']
        if now > have: w.log(f"{m['b']}: {n} sources, so the station has {now} platforms instead of {have}"); return True
        if said: w.log(f"{m['b']}: {n} sources, {have} platforms. {said[-1]}")
    return False


def pairs(state, cargo, dst):
    """Main lines of two tracks that end at this place. When the first one is full a second one comes beside it: four tracks that share the load."""
    return sum(m['cargo'] == cargo and m['dst'] == dst for m in shared(state))


def calm(c, info):
    """Trees for the town whose council refuses a larger station. Returns how many were planted."""
    import accept, strategy
    world = World(c); town = min(world.towns, key=lambda t: strategy.apart(t, {'tile': info['tile']})); n = accept.plant(c, world, town, strategy.crew)
    if n: w.log(f"{info['town']}: the council of {town['name']} refuses a larger station ({town['rating']}), so {n} trees were planted there")
    return n


def widen(c, state, main, say, platforms=PLATFORMS, most=math.inf):
    """Give the shared station its platforms before the new traffic comes."""
    import stations
    p = json.loads((config.DATA / f"line_{main['id']}.json").read_text(encoding='utf-8')); info = p['stations'][1]
    try: shape = stations.design(c, p, 1); todo = [i for i in range(info['stage'] + 1 if info.get('kind') else 0, len(shape['stages'])) if len(shape['stages'][i]) <= max(PLATFORMS, platforms)]; todo = [i for i in todo if len(shape['stages'][i]) <= platforms] or todo[:1]
    except stations.NoRoom as e: say(f"{info['town']} cannot grow: {e}"); return
    if not todo: say(f"{info['town']} keeps {info['platforms']} platforms of {info['length']} tiles"); return
    for last in (False, False, False, True):  # an angry council gets trees, as for a new line
        try: job = stations.plan_stage(c, p, 1, shape, todo[-1]); break
        except stations.NoRoom as e:
            if last or 'authority' not in str(e).lower() or not calm(c, info): say(f"{info['town']} cannot grow: {e}"); return
    if job['price'] > most: say(f"{info['town']} gets a separate way in and out later: {job['price']:,.0f} is too much now"); return
    stations.do(c, Option('station', '', job['price'], 0, 0, 'stations', {'job': job, 'line': main['id']}), state)


def retire(c, state):
    """Sell the trains of lines whose work the main line does now. Only when the bot may sell trains at all."""
    import renewal, strategy
    if not strategy.renews(state): return
    done = {q['old'] for q in move.load()['moves'] if q.get('whole') and q['phase'] in ('done', 'closed')}; world = None
    for q in state['lines']:
        if q['id'] not in done or q['state'] != 'moved' or q.get('retired'): continue
        world = world or World(c); vs = move.trains(world, q); b = strategy.crew(c, 0, 0)
        for v in vs:
            if v['stopped'] and v['in_depot']: renewal._post(b, 'sell', vehicle=v['id'])
            elif not v['to_depot']: b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}})
        if all(v['stopped'] and v['in_depot'] for v in vs): q['retired'] = True; strategy.save(state); w.log(f"{q['a']} - {q['b']}: its {len(vs)} old trains are sold; the main line does their work.")


def receiver(world, state, q, taken):
    """The line on the same main line that needs a train most, or None. The main line itself gets no train more by this."""
    best = None
    for o in state['lines']:
        if o is q or o['state'] != 'running' or o['cargo'] != q['cargo'] or o.get('trouble') or not there(world, o) or q.get('main') not in (o['id'], o.get('main')): continue
        vs = [v for v in move.trains(world, o) if v['id'] not in taken]
        if not vs: continue
        far = json.loads((config.DATA / f"line_{o['id']}.json").read_text(encoding='utf-8'))['stats']['distance']; trip = 2.4 * far / (economy.TILES_A_DAY * 95) + 10; load = max(v.get('room', 0) for v in vs)
        lacks = makes(world, o) * 12 * .75 - (len(vs) + sum(n == o['id'] for n in taken.values())) * load * 365 / trip
        if lacks > load * 365 / trip / 2 and (best is None or lacks > best[0]): best = lacks, o, vs[0]
    return best and best[1:]


def closures(c, state):
    """Branches of the main lines whose source has closed. Nothing half built stays, and the trains work for another source."""
    import strategy
    lines = [q for q in state['lines'] if q.get('hook') and q['state'] in ('building', 'waiting', 'running', 'closing')]
    if not lines or config.STOP.exists(): return
    world = World(c); day = strategy.day_of(world.status); b = None
    for q in lines:
        if q['state'] != 'closing' and there(world, q): continue
        S = merge.State.load(q['hook']); H = hook.Hook(c, S, True, budget=5_000, reserve=0); m = move.load(); mv = next((x for x in m['moves'] if x['new'] == q['id'] and x['phase'] not in move.OVER), None); b = b or strategy.crew(c, 0, 0)
        def ended():  # the old line has nothing left to carry either
            if not mv: return
            old = move.line(state, mv['old']); mv.update(phase='closed', day=day); move.save(m); old['state'] = 'moved'; move._watch.pop(q['id'], None)
        if S['state'] in ('planned', 'reserving', 'reserved', 'dropping', 'dropped'):
            H.drop(); q.update(state='given up', reason=f"{q['a']} has closed"); ended(); strategy.save(state); w.log(f"{q['a']} has closed before its branch was in use. The branch is taken away again."); continue
        if q['state'] != 'closing': q['state'] = 'closing'; ended(); strategy.save(state); w.log(f"{q['a']} has closed. Its trains go to the other sources on the same main line.")
        given = {}
        for v in move.trains(world, q):
            to = None if v['stopped'] and not v['in_depot'] else receiver(world, state, q, given)
            if to:  # by way of the plant: that leads every train off the branch, and one that waits for a load leaves at once
                b._post({'name': 'skip_order', 'args': {'vehicle': v['id'], 'position': routes.unload(v)}}); b._post({'name': 'share_orders', 'args': {'vehicle': v['id'], 'from': to[1]['id']}}); given[v['id']] = to[0]['id']
                if v['stopped'] and v['in_depot']: b._start(v['id'])
                w.log(f"Train {v['id']} of {q['a']} works for {to[0]['a']} now.")
            elif not (v['stopped'] and v['in_depot']) and not v['to_depot']: b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}})
        if given: q['left'] = day; strategy.save(state); continue
        rest = move.trains(world, q); track = {tuple(s['args']['tile']) for s in S['steps']}
        if any(not (v['stopped'] and v['in_depot']) for v in rest) or any(tuple(v['tile']) in track and not (v['stopped'] and v['in_depot']) for v in world.trains): q['left'] = day; strategy.save(state); continue
        if rest and strategy.renews(state):
            for v in rest: b._post({'name': 'sell', 'args': {'vehicle': v['id']}})
            w.log(f"{q['a']}: no other source needs its last {len(rest)} trains; they are sold."); continue
        if day - q.setdefault('left', day) < 10: strategy.save(state); continue  # the wagons follow the engine
        if S['state'] in ('switching', 'on_trunk', 'returning'): H.back()
        q.update(state='given up', reason=f"{q['a']} has closed"); strategy.save(state); w.log(f"{q['a']}: the branch is closed" + (f"; {len(rest)} trains wait in a depot." if rest else '.'))


# -- from the start: the same cargo joins before anything gets a line of its own ----
JOINERS = 4        # sources that are really planned at one look
BETTER = .7        # a source waits when another one, the time to save for it included, pays back in this share of its time
SAVING = 60        # days: how long the bot saves at most for a source that can join, and only when nothing on offer pays back faster
SHORT = 30         # tiles between the stations: a shorter line has no room for the switches of a branch
HOLD = 2           # years: a source whose branch pays back within this gets no line of its own to another place meanwhile
GROW = .35         # of the money that may go to more platforms at once
COAL = .5          # coal comes first when it is worth this share of the best first line, and other mines can join it
PAIRS = 2          # main lines of two tracks to one destination, before the next sources go to another one. More where the server lets a station spread more than twelve tiles
MATES = 5          # sources on one pair of tracks. With seven on one pair the trains queued on the track, however many platforms there were, and the company earned a third less than with five and a second pair
SHARE = True       # False: every source keeps a line of its own, to measure what sharing costs or brings
EARLY = True       # True: sources join from the first loan on. That costs growth in the first years; else they wait until the loan is repaid or cash lies idle
REFUSED = 90       # days before a source that cannot join is asked again; twice as long after every time there was no way, because the land hardly changes


def first(c, world, found, say=print):
    """The first line, chosen together with the sources of the same cargo that can join it: (choice, why) or None. Joiners are estimates."""
    import planner, strategy
    if not SHARE or not EARLY: return None
    grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); free = planner.masks(grid)[1]; tile, rows = {}, []; apart = strategy.apart
    for d in found:
        good = [o for o in d.offers if o.double and o.need <= world.spendable and o.net * strategy.patience(world) > o.capital]; rt = d.plan['railtype']
        if not good or strategy.is_town(d.src): continue
        if rt not in tile: tile[rt] = strategy.track_price(c, grid, free, rt)
        lane = np.array([p[:2] for p in d.plan['mainline']['lanes']['out']]); groups, names = [], []
        for g, i, j, amount in world.routes():
            if g != d.cargo or j['id'] != d.dst['id'] or i['id'] == d.src['id'] or (far := apart(i, j)) < 20: continue
            off = int(np.abs(lane - np.array(i['tile'])).sum(1).min())
            if off > hook.FAR: continue
            offers = [o for o in economy.offers(world, rt, g, amount, far, 1.15 * far, lambda double: tile[rt] * (2.9 * off + 60), d.plan['mainline']['train_length']) if o.double and o.net * strategy.patience(world) > o.capital]
            if offers: groups.append(offers); names.append(i['name'])
        for o in sorted(good, key=lambda o: -o.worth)[:8]:
            with_ = economy.combine(groups, world.spendable - o.need, 3) if groups else []; rows.append((o.worth + sum(x.worth for _, x in with_), d, o, [(names[k], x) for k, x in with_]))
    if not rows: return None
    top = max(r[0] for r in rows); coal = [r for r in rows if r[3] and world.cargos[r[1].cargo]['name'] == 'Coal' and r[0] >= COAL * top]
    if coal: rows, top = coal, max(r[0] for r in coal)  # mines that share one power station from the first line on
    joined = [r for r in rows if r[3] and r[0] >= .7 * top]; best = max(joined or rows, key=lambda r: r[0])
    for r in sorted({id(r[1]): r for r in sorted(rows, key=lambda r: r[0])}.values(), key=lambda r: -r[0])[:5]: say(f"  {r[1].src['name']} - {r[1].dst['name']} as the main line, worth {r[0]:,.0f} a year with " + (', '.join(n for n, _ in r[3]) or 'nothing else for this money'))
    d = best[1]; d.offer = best[2]
    return d, f"{d.src['name']} - {d.dst['name']} is the first line" + (f", because {', '.join(n for n, _ in best[3])} can join it for the same loan." if best[3] else ', and no other source can join it for this money.')


def most_pairs(world):
    """Pairs of tracks that may lead to one place, each to platforms of its own: about one for every twelve tiles that a station may spread."""
    return max(PAIRS, world.limits.get('station_spread', 12) // 12)


def loaded(world, state, m):
    """Whether this main line has sources enough, and the next one should get another pair of tracks to the same place, or go to another place. A station that can
    never get a third platform takes three sources, one that can get three takes six: six mines on two platforms had 47 trains queuing, and the company earned a sixth less."""
    n, wide = sources(state, m), stations.widest(m['stations'][1])
    if wide and n >= 3 * max(1, wide - 1): return True
    return n >= MATES and pairs(state, m['cargo'], m['dst']) < most_pairs(world)


def shared(state):
    """The main lines that take more sources of their own cargo."""
    return [q for q in state['lines'] if q['state'] == 'running' and q['double'] and not q.get('hook') and not q.get('mate') and not q.get('trouble') and q['dst'] is not None and not isinstance(q['src'], str) and (q['id'] == state.get('main') or q['id'] in state.get('mains', []))]


def singles(state):
    """Freight lines with one lane, whose second lane can still be laid so that others can join."""
    return [q for q in state['lines'] if q['state'] == 'running' and not q['double'] and not q.get('hook') and not q.get('loops') and not q.get('no_double') and not q.get('trouble') and q['dst'] is not None and not isinstance(q['src'], str)
            and not any(m['cargo'] == q['cargo'] and m['dst'] == q['dst'] for m in shared(state))]


def enough(offers, limit):
    """The offer to begin with: the fastest payback, and more or longer trains only while what they cost more pays back sooner than anything else."""
    best = min(offers, key=lambda o: o.payback)
    for o in sorted(offers, key=lambda o: o.capital):
        if o.capital > best.capital and o.net > best.net and (o.capital - best.capital) / (o.net - best.net) <= limit: best = o
    return best


def needs(o, i, m): return {'need': round(o.need), 'payback': round(o.payback, 2), 'a': i['name'], 'main': m['id'], 'cost': round(o.capital), 'net': round(o.net)}


def second_lane(c, world, state, refused, day, taken, limit=math.inf):
    """Lay the second lane of a single line when another source of its cargo would then pay for lane and branch. True when it was laid."""
    import planner, strategy
    found = []
    for m in singles(state):
        f = config.DATA / f"mainline_{m['id']}.json"
        if not f.exists() or m['id'] in world.renewing or m['id'] in move.busy(): continue
        main = json.loads(f.read_text(encoding='utf-8')); lane = np.array([p[:2] for p in main['lanes']['out']]); tile = state.get('track_price', 300)
        if min(len(p) for p in main['lanes'].values()) < SHORT: continue  # no room for a switch between the stations
        for g, i, j, amount in world.routes():
            key = f"{i['id']},{g},{m['id']}"
            if g != m['cargo'] or j['id'] != m['dst'] or (i['id'], g) in taken or key in refused or (far := strategy.apart(i, j)) < 20: continue
            off = int(np.abs(lane - np.array(i['tile'])).sum(1).min()); price = strategy.track_cost(m) + tile * (2.9 * off + 60)
            pays = lambda w_: [o for o in economy.offers(w_, main['railtype'], g, amount, far, 1.15 * far, lambda double: price, main['train_length']) if o.double and o.net * strategy.patience(world) > o.capital]
            if off <= hook.FAR and (now := [o for o in pays(world) if o.need <= world.spendable]):
                if (quick := min(now, key=lambda o: o.payback)).payback > limit: refused[key] = {'day': day, 'how': 'later', 'why': 'something else pays back faster'} | needs(quick, i, m); continue
                o = max([o for o in now if o.payback <= limit], key=lambda o: o.worth)
                found.append((o.worth, m, i, key, main)); continue
            rich = copy.copy(world); rich.ahead = max(getattr(world, 'ahead', 0), .5 * world.most_loan); later = pays(rich) if off <= hook.FAR else []; how = 'no way' if off > hook.FAR else 'money' if later else 'poor'
            refused[key] = {'day': day, 'how': how, 'why': f"a second lane for {m['a']} - {m['b']} and a branch cost about {price:,.0f}"} | (needs(min(later, key=lambda o: o.need), i, m) if later else {}); w.log(f"{i['name']} does not join {m['a']} - {m['b']} now ({how}): {refused[key]['why']}")
    for _, m, i, key, main in sorted(found, key=lambda q: -q[0])[:TRIED]:  # the branch is planned first, on a second lane that is only drawn
        steps = json.loads((config.DATA / f"line_{m['id']}.json").read_text(encoding='utf-8'))['steps']; said = []; lane = .7 * strategy.track_cost(m)
        rich = copy.copy(world); rich.ahead = max(getattr(world, 'ahead', 0), .5 * world.most_loan)
        try: o = next(iter(hook.hook_options(c, strategy.fast_only(rich, strategy.pace(world, state, m)[0]), main | {'paper': [q['args']['tile'] for q in steps if q['name'] == 'signal']}, [i['id']], said.append, 1, goal=m['stations'][1])), None)
        except Halt as h: o = None; said.append(h.reason)
        pays = [x for x in (getattr(o, 'offers', None) or [o.offer]) if x.net * strategy.patience(world) > x.capital + lane] if o else []; time = lambda x: (x.capital + lane) / x.net
        if any(x.need + lane <= world.spendable and time(x) <= limit for x in pays): break
        if pays: x = min(pays, key=lambda x: x.need); refused[key] = {'day': day, 'how': 'later' if x.need + lane <= world.spendable else 'money', 'why': 'lane and branch planned'} | needs(x, i, m) | {'need': round(x.need + lane), 'cost': round(x.capital + lane), 'payback': round(time(x), 2)}
        else: refused[key] = {'day': day, 'how': 'poor' if o else 'no way', 'why': said[-1] if said else 'no reason given'}
        w.log(f"{i['name']} does not join {m['a']} - {m['b']} now ({refused[key]['how']}), with a second lane for about {lane:,.0f}: {said[-1] if said else ''}")
    else: return False
    w.log(f"{m['a']} - {m['b']} gets its second lane for about {lane:,.0f}, so that {i['name']} can join it.")
    m.update(state='building', doubling=True, double=True, trains=len(move.trains(world, m))); strategy.save(state); strategy.build(c, m, state)
    if m['double'] and m['id'] not in state.setdefault('mains', []): state['mains'].append(m['id']); strategy.save(state)
    return m['double']


def new_rails():
    """Lines that get other rails now. New trains alone are no reason to wait: a branch does not touch them."""
    f = config.DATA / 'renewal.json'; jobs = json.loads(f.read_text(encoding='utf-8')).get('jobs', []) if f.exists() else []
    return {i for j in jobs if j.get('kind') == 'rail' for i in j['lines']}


def held(state, src, cargo, dst, world=None):
    """Whether this source must not get a line of its own to this place: it can join a main line, or nobody has looked yet."""
    if not SHARE or not EARLY and not state.get('sharing'): return False
    refused = load().get('refused', {})
    def waits(r, here):  # to another place it may go by itself when joining would take long to pay back
        return r is None or r['how'] in ('money', 'later') and (here or r.get('payback', 0) <= HOLD) or r['how'] == 'poor' and here
    for m in shared(state):
        if m['cargo'] != cargo or world and loaded(world, state, m): continue
        r = refused.get(f"{src},{cargo},{m['id']}"); f = config.DATA / f"mainline_{m['id']}.json"
        if not f.exists() or set(json.loads(f.read_text(encoding='utf-8')).get('built', [])) != {'out', 'back'}: continue
        if waits(r, dst == m['dst']): return True
    for m in singles(state):
        r = refused.get(f"{src},{cargo},{m['id']}")
        if m['cargo'] == cargo and waits(r, dst == m['dst']): return True
    return False


def rest(g, k):
    """Days before this refused source is asked again. Planning takes seconds, and where there was no way for the third time there is hardly one now."""
    return 30 if g['refused'][k]['how'] in ('money', 'later') else REFUSED * 2 ** min(5, max(0, g.get('times', {}).get(k, 1) - 1))


def join(c, state, limit=math.inf):
    """Hook the best open source of the same cargo onto a main line. True when one was built. limit: years in which something else on offer pays back."""
    import strategy
    if not SHARE: return False
    g = load(); refused = g.setdefault('refused', {}); world = World(c); day = strategy.day_of(world.status); taken = {(q['src'], q['cargo']) for q in state['lines'] if q['state'] not in GONE} - strategy.stranded(state['lines']); best = None
    if not EARLY and not state.get('sharing'):
        if world.loan and not strategy.flush(world): return False
        state['sharing'] = True; strategy.save(state); w.log('The company has grown enough: from now on sources join the main lines of their cargo.')
    for k in [k for k, r in refused.items() if day - r['day'] >= rest(g, k) or r['how'] in ('money', 'later') and world.spendable >= r.get('need', 0) and r.get('payback', 0) <= limit]: del refused[k]  # its turn has come: ask again at once
    for r in refused.values():
        if limit and r.get('need', math.inf) <= world.spendable and r['payback'] > limit and not r.get('told'): r['told'] = True; w.log(f"{r['a']} joins its main line later: it pays back in {r['payback']:.1f} years, something else in {limit:.1f}")
    rich = copy.copy(world); rich.ahead = max(getattr(world, 'ahead', 0), .5 * world.most_loan)
    for m in shared(state):
        f = config.DATA / f"mainline_{m['id']}.json"
        if not f.exists() or m['id'] in new_rails() or loaded(world, state, m): continue
        main = json.loads(f.read_text(encoding='utf-8')); key = lambda i: f"{i},{m['cargo']},{m['id']}"
        if set(main['built']) != {'out', 'back'}: continue
        near = {i['id']: (i, a) for cargo, i, j, a in world.routes() if cargo == m['cargo'] and j['id'] == m['dst'] and (i['id'], cargo) not in taken and key(i['id']) not in refused}
        ways = np.array([p[:2] for l in main.get('lanes', {}).values() for p in l])
        for i in [i for i, (x, _) in near.items() if len(ways) and np.abs(ways - (np.array(x['tile']) + (x['w'] // 2, x['h'] // 2))).sum(1).min() > hook.FAR]:  # a large map has hundreds of them, and planning takes seconds
            refused[key(i)] = {'day': day, 'how': 'no way', 'why': 'too far from the main line'}; g.setdefault('times', {})[key(i)] = 6; del near[i]
        if not near: continue
        if not m.get('wide') and world.spendable > 5_000: m['wide'] = True; strategy.save(state); widen(c, state, m, w.log, 2, .15 * world.spendable); world = World(c)
        end = spot(world, m['stations'][1]); worth = lambda i: model(world, main['railtype'], {'src': i, 'cargo': m['cargo']}, abs(near[i][0]['tile'][0] - end[0]) + abs(near[i][0]['tile'][1] - end[1]))
        ids = sorted(near, key=worth, reverse=True)[:JOINERS]; said = {}
        def note(text):
            for i in ids:
                if text.startswith(near[i][0]['name']): said[i] = text
        for i in ids: refused[key(i)] = {'day': day, 'how': 'no way', 'why': 'its branch could not be planned'}  # stands when planning breaks off, so no source waits forever
        save(g)
        try: found = hook.hook_options(c, strategy.fast_only(rich, strategy.pace(world, state, m)[0]), main, ids, note, JOINERS, goal=m['stations'][1])
        except Halt as h:
            if h.status == 'slow':
                for i in ids: refused.pop(key(i), None)
                save(g); raise
            w.log(f"{m['a']} - {m['b']} takes no other lines now: {h.reason}"); continue
        found = {o.src['id']: o for o in found if o.cargo == m['cargo']}
        for i in ids:
            o, why = found.get(i), said.get(i, 'no reason given')
            pays = [x for x in getattr(o, 'offers', None) or [o.offer] if x.net * strategy.patience(world) > x.capital] if o else []; now = [x for x in pays if x.need <= world.spendable]
            if now and (quick := min(x.payback for x in now)) > limit:  # something else pays back faster: the mine waits, not the company
                refused[key(i)] = {'day': day, 'how': 'later', 'why': why} | needs(min(now, key=lambda x: x.payback), near[i][0], m); continue
            if now:
                o.offer = enough(now, limit)  # the rest of its trains follow
                refused.pop(key(i))
                if best is None or o.offer.worth > best[0].offer.worth: best = o, m
                continue
            how = 'money' if pays or not o and 'not enough money' in why else 'poor' if o else 'no way'; refused[key(i)] = {'day': day, 'how': how, 'why': why}
            if how == 'no way': g.setdefault('times', {})[key(i)] = g.get('times', {}).get(key(i), 0) + 1
            if pays: least = min(pays, key=lambda x: x.need); refused[key(i)] |= needs(least, near[i][0], m); why += f". {least.need:,.0f} is needed, there is {world.spendable:,.0f}"
            w.log(f"{near[i][0]['name']} does not join {m['a']} - {m['b']} now: {why}")
    if not best: laid = second_lane(c, world, state, refused, day, taken, limit); save(g); return laid
    save(g); o, m = best; wait = saving(state, world) if limit < math.inf else None  # with the first loan everything is built at once
    if wait and wait[2]['a'] != o.src['name'] and wait[0] < BETTER * o.offer.payback: w.log(f"{o.src['name']} could join now, but {wait[2]['a']} pays back much faster and the money for it is there in about {wait[1]:.0f} days."); return False
    w.log(f"{o.src['name']} joins the main line {m['a']} - {m['b']}: {o.reason}")
    try: hook.hook(c, o, state)
    except Halt as h:
        if off(h, c): raise
        if h.status == 'slow': raise  # the server had too much to do: no failure, asked again at the next look
        w.log(f"{o.src['name']}: {h.status}, {h.reason}")
        if any(q['src'] == o.src['id'] and q['cargo'] == o.cargo and q['state'] == 'building' for q in state['lines']): raise  # part of it stands: it is finished later
        g = load(); g.setdefault('refused', {})[f"{o.src['id']},{o.cargo},{m['id']}"] = {'day': day, 'how': 'no way', 'why': h.reason}; save(g); return False
    if sum(q['state'] == 'running' and q.get('stations', [0])[-1] == m['stations'][1] for q in state['lines']) >= 3 and not m.get('wider') and World(c).spendable > 20_000: m['wider'] = True; strategy.save(state); widen(c, state, m, w.log, PLATFORMS, .2 * World(c).spendable)
    return True


def saving(state, world):
    """The branch that pays back soonest, the time to save for it included: (years, days, what), or None when it would take too long."""
    import strategy
    daily = strategy.daily(world); open_ = {m['id'] for m in shared(state) + singles(state)}; taken = {(q['src'], q['cargo']) for q in state['lines'] if q['state'] not in GONE}
    rows = [(r['payback'] + days / 365, days, r) for k, r in load().get('refused', {}).items() if r['how'] in ('money', 'later') and r.get('need') and r['main'] in open_ and tuple(map(int, k.split(',')[:2])) not in taken
            and daily > 0 and (days := max(0, r['need'] - world.spendable) / daily) <= SAVING]
    return min(rows, key=lambda r: r[0], default=None)


def step(c, state):
    """One piece of work: sell what is replaced, move the next source, or compare the lines of one cargo."""
    import strategy
    retire(c, state)
    if SHARE and not c.status().get('paused') and not any(q['state'] == 'building' for q in state['lines']) and grow(c, state): return
    if not SHARE or not move.MOVES: return
    if move.open_move(move.load(), True) or any(q['state'] == 'building' for q in state['lines']): return
    s = c.status(); day = strategy.day_of(s); g = load()
    if s.get('paused') or not any(r['todo'] for r in g['groups']) and all(day - g['asked'].get(k, -AGAIN) < AGAIN for k in {str(q['cargo']) for q in state['lines']}): return
    world = World(c)
    if not strategy.flush(world): return
    for r in g['groups']:
        main = move.line(state, r['main'])
        if not r['todo']: continue
        if why := fit(world, main): w.log(f"{main['a']} - {main['b']} takes no other lines now: {why}") if why != r.get('told') else None; r['told'] = why; save(g); continue
        if not r.get('wide'): r['wide'] = True; save(g); widen(c, state, main, w.log); return
        for n in list(r['todo']):
            q = move.line(state, n)
            if q['id'] in move.busy() or move.young(world, q): continue  # on trial: it may still go back; or its real result is not known yet
            if why := fit(world, q) if there(world, q) else f"{q['a']} has closed":
                if q['state'] not in ('running', 'building') or not there(world, q): r['todo'].remove(n); r['apart'][str(n)] = why; save(g); w.log(f"{q['a']} stays apart: {why}")
                continue
            last = ['']; now = move.earns(world, q); o = plan_one(c, world, state, main, q, lambda t: last.__setitem__(0, t)); r['todo'].remove(n)
            if o is None: r['apart'][str(n)] = last[0]; save(g); w.log(f"{q['a']} stays apart: {last[0]}"); return
            if not pays(now, o.profit * r.get('real', 1), o.capital, years := life(world, q)): r['apart'][str(n)] = f"it earns {now:,.0f} a year now and {o.profit * r.get('real', 1):,.0f} at {main['b']}, for {o.capital:,.0f} spread over {years:.0f} years"; save(g); w.log(f"{q['a']} stays apart: {r['apart'][str(n)]}"); return
            if o.capital * 1.1 + 1_000 > world.spendable: r['todo'].append(n); save(g); return
            r['taken'].append(n); save(g); far = json.loads((config.DATA / f"line_{n}.json").read_text(encoding='utf-8'))['stats']['distance']
            w.log(f"{q['a']} goes to {main['b']} over the line of {main['a']}, {len(r['taken'])} of {len(r['taken']) + len(r['todo'])}: {o.reason}. Until now {far} tiles to {q['b']}, {now:,.0f} a year.")
            try: move.do(c, Option('move', '', o.capital, o.profit - now, 0, 'move', {'old': n, 'now': now, 'option': o, 'whole': True}), state)
            except Halt as h:
                if off(h, c): raise
                w.log(f"{q['a']}: {h.reason}. The growth loop tries again.")
            return
    for k in sorted({q['cargo'] for q in state['lines'] if q['state'] == 'running' and not isinstance(q['src'], str)}):
        if day - g['asked'].get(str(k), -AGAIN) < AGAIN: continue
        g['asked'][str(k)] = day; save(g)
        if sum(q['cargo'] == k and q['state'] == 'running' and not isinstance(q['src'], str) for q in state['lines']) < 2: continue
        if any(q['cargo'] == k and q['state'] == 'running' and fit(world, q) and there(world, q) for q in state['lines']): g['asked'][str(k)] = day - AGAIN + SOON
        for r in plan(c, world, state, k, w.log):
            main = r['main']; g['groups'].append({'cargo': k, 'main': main['id'], 'todo': [q['id'] for q, *_ in r['take']], 'taken': [], 'apart': {str(n): t for n, t in r['apart'].items()}, 'total': round(r['total']), 'real': r['real'], 'day': day})
            if main['dst'] is not None: state.setdefault('goals', {})[str(k)] = [main['dst'], *(i for i in state.get('goals', {}).get(str(k), []) if i != main['dst'])]
            for k_ in ('full', 'full_since'): state.get(k_, {}).pop(str(main['dst']), None)  # it was measured before it grew
            if main['id'] != state.get('main') and main['id'] not in state.setdefault('mains', []): state['mains'].append(main['id'])
        strategy.save(state); save(g); return


def main(a):
    import strategy
    if not a or a[0] not in ('plan', 'status'): sys.exit(__doc__)
    state = strategy.load()
    if a[0] == 'status':
        name = lambda n: f"{move.line(state, int(n))['a']} - {move.line(state, int(n))['b']}"
        for r in load()['groups']:
            print(f"main line {name(r['main'])}\n  moved or moving: {', '.join(map(name, r['taken'])) or '-'}\n  next: {', '.join(map(name, r['todo'])) or '-'}")
            for n, why in r['apart'].items(): print(f'  apart: {name(n)}: {why}')
        return
    with link.Lock(config.DATA / 'link.lock', wait=60):
        c, _ = merge.connect(False); world = World(c)
        for k in sorted({q['cargo'] for q in state['lines']}):
            if len(a) > 1 and a[1].lower() not in world.cargos[k]['name'].lower(): continue
            print(f"\n{world.cargos[k]['name']}"); plan(c, world, state, k, lambda t: print(' ', t))


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    try: main(sys.argv[1:])
    except link.Busy: sys.exit('Another bot command is using the link. Try again when it is finished.')
    except Halt as h: sys.exit(f'{h.status}: {h.reason}')
