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
import sys

import numpy as np

import config
import economy
import hook
import link
import merge
import move
import lines_base as w
from builder import Halt
from options import Option
from world import World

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
        if q['cargo'] != cargo or isinstance(q['src'], str) or q['state'] in ('given up', 'moved', 'moving', 'parked', 'closing') or q.get('hook') and not alone(state, q): continue
        if any(o is not q and o['src'] == q['src'] and o['cargo'] == cargo and o['state'] == 'running' and o['id'] < q['id'] for o in state['lines']): say(f"{q['a']} - {q['b']} is left out: this source has another line"); continue
        if why := fit(world, q): say(f"{q['a']} - {q['b']} is left out now: {why}")
        else: lines.append(q)
    while len(lines) > 1 and (g := group(c, world, state, lines, say)):
        out.append(g); gone = {g['main']['id'], *(q['id'] for q, *_ in g['take'])}; lines = [q for q in lines if q['id'] not in gone]
        say(f"{g['main']['b']} gets the {world.cargos[cargo]['name'].lower()} of {', '.join([g['main']['a'], *(q['a'] for q, *_ in g['take'])])}: about {g['total']:+,.0f} against now over {YEARS} years, "
            f"for {sum(o.capital for _, o, *_ in g['take']):,.0f} with trains")
    return out


def widen(c, state, main, say):
    """Give the shared station its platforms before the new traffic comes."""
    import stations
    p = json.loads((config.DATA / f"line_{main['id']}.json").read_text(encoding='utf-8')); info = p['stations'][1]
    try: shape = stations.design(c, p, 1); todo = [i for i in range(info['stage'] + 1 if info.get('kind') else 0, len(shape['stages'])) if len(shape['stages'][i]) <= PLATFORMS]
    except stations.NoRoom as e: say(f"{info['town']} cannot grow: {e}"); return
    if not todo: say(f"{info['town']} keeps {info['platforms']} platforms of {info['length']} tiles"); return
    try: job = stations.plan_stage(c, p, 1, shape, todo[-1])
    except stations.NoRoom as e: say(f"{info['town']} cannot grow: {e}"); return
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
                b._post({'name': 'skip_order', 'args': {'vehicle': v['id'], 'position': v['orders'] - 1}}); b._post({'name': 'share_orders', 'args': {'vehicle': v['id'], 'from': to[1]['id']}}); given[v['id']] = to[0]['id']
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


def step(c, state):
    """One piece of work: sell what is replaced, move the next source, or compare the lines of one cargo."""
    import strategy
    retire(c, state)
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
            if q['id'] in move.busy(): continue  # on trial: it may still go back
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
                if h.status in ('stopped', 'refused'): raise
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
