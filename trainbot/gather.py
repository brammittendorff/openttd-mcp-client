"""Brings the separate lines of one cargo together: many sources, one main line, one shared destination.

  gather.py plan [CARGO]    compares every destination for every cargo and says which sources would go where; reads only
  gather.py status

move.py judges one line at a time against every other use of the money. Here all lines of a cargo are judged together: with money to spare the
sources go to one place when the whole earns at least as much as now over YEARS years, the price included. A source that would only lose money there
stays apart, and the log says why with the figures. When not all fit, the lines that are left are tried among themselves.

Order of work: the shared station gets its platforms first, then the sources move one after the other with move.py. The old line of a source runs on
until the new one has delivered; its trains are sold only when the bot may renew trains (OTTD_RENEW). data/gather.json is the memory, so an interrupted
run goes on. For the growth loop: step(c, state) at every look.
"""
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

YEARS = 15         # the whole must earn at least as much as now over this many years, with what the change costs
PLATFORMS = 4      # of the shared station. More do not raise the flow (docs/stations.md), but trains of several sources unload side by side
AGAIN = 360        # days before the lines of a cargo are compared again
TRIED = 2          # destinations that are really planned; the others only get an estimate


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
def spot(world, sid): return next((s['tile'] for s in world.stations if s['id'] == sid), None)


def model(world, railtype, q, far, price=0, length=7, room=12):
    """Profit a year that economy.py expects for the source of q over this distance."""
    if far < 2 * length: return 0
    return max((o.net for o in economy.offers(world, railtype, q['cargo'], makes(world, q), far, 1.15 * far, lambda double: price, length, room)), default=0)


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
    m = json.loads((config.DATA / f"mainline_{main['id']}.json").read_text(encoding='utf-8')); own = move.station(c, world, q); best = None; fast = strategy.fast_only(world, strategy.pace(world, state, main)[0])
    for at in ([own, None] if own else [None]):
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
            if q is main: continue
            last[0] = ''; o = plan_one(c, world, state, main, q, told); now = then[q['id']][0]
            if o is None: apart[q['id']] = f"no way to {main['b']}: {last[0].split(': ', 1)[-1]}"
            elif real * o.profit <= 0: apart[q['id']] = f"it would lose {-real * o.profit:,.0f} a year at {main['b']}; now it earns {now:,.0f}"
            else: found.append((q, o, now, real * o.profit))
        take, total = [], 0
        for q, o, now, new in sorted(found, key=lambda r: r[1].capital - YEARS * (r[3] - r[2])):
            gain = YEARS * (new - now) - o.capital
            if total + gain < 0: apart[q['id']] = f"it earns {now:,.0f} a year now and {new:,.0f} at {main['b']}, for {o.capital:,.0f}: that would make the whole worse than now"
            else: take.append((q, o, now, new)); total += gain
        for n, why in apart.items(): say(f"{move.line(state, n)['a']} stays apart from {main['b']}: {why}")
        if take and (best is None or total + .1 * abs(total) * (len(take) - len(best['take'])) > best['total']): best = {'main': main, 'take': take, 'apart': apart, 'total': total}
    return best


def plan(c, world, state, cargo, say):
    """Groups for all lines of a cargo; the lines that found no place are tried once more among themselves."""
    lines, out = [], []
    for q in state['lines']:
        if q['cargo'] != cargo or isinstance(q['src'], str) or q.get('hook') or q['state'] in ('given up', 'moved', 'moving', 'parked'): continue
        if why := fit(world, q): say(f"{q['a']} - {q['b']} is left out now: {why}")
        else: lines.append(q)
    while len(lines) > 1 and (g := group(c, world, state, lines, say)):
        out.append(g); gone = {g['main']['id'], *(q['id'] for q, *_ in g['take'])}; lines = [q for q in lines if q['id'] not in gone]
        say(f"{g['main']['b']} gets the {world.cargos[cargo]['name'].lower()} of {', '.join([g['main']['a'], *(q['a'] for q, *_ in g['take'])])}: about {g['total']:,.0f} better than now over {YEARS} years, "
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
    done = {q['old'] for q in move.load()['moves'] if q.get('whole') and q['phase'] == 'done'}; world = None
    for q in state['lines']:
        if q['id'] not in done or q['state'] != 'moved' or q.get('retired'): continue
        world = world or World(c); vs = move.trains(world, q); b = strategy.crew(c, 0, 0)
        for v in vs:
            if v['stopped'] and v['in_depot']: renewal._post(b, 'sell', vehicle=v['id'])
        if all(v['stopped'] and v['in_depot'] for v in vs): q['retired'] = True; strategy.save(state); w.log(f"{q['a']} - {q['b']}: its {len(vs)} old trains are sold; the main line does their work.")


def step(c, state):
    """One piece of work: sell what is replaced, move the next source, or compare the lines of one cargo."""
    import strategy
    retire(c, state)
    if move.open_move(move.load()) or any(q['state'] == 'building' for q in state['lines']): return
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
            if why := fit(world, q):
                if q['state'] not in ('running', 'building'): r['todo'].remove(n); r['apart'][str(n)] = why; save(g); w.log(f"{q['a']} stays apart: {why}")
                continue
            last = ['']; now = move.earns(world, q); o = plan_one(c, world, state, main, q, lambda t: last.__setitem__(0, t)); r['todo'].remove(n)
            if o is None: r['apart'][str(n)] = last[0]; save(g); w.log(f"{q['a']} stays apart: {last[0]}"); return
            if o.capital * 1.1 + 1_000 > world.spendable: r['todo'].append(n); save(g); return
            r['taken'].append(n); save(g); far = json.loads((config.DATA / f"line_{n}.json").read_text(encoding='utf-8'))['stats']['distance']
            w.log(f"{q['a']} goes to {main['b']} over the line of {main['a']}, {len(r['taken'])} of {len(r['taken']) + len(r['todo'])}: {o.reason}. Until now {far} tiles to {q['b']}, {now:,.0f} a year.")
            try: move.do(c, Option('move', '', o.capital, o.profit - now, 0, 'move', {'old': n, 'now': now, 'option': o, 'whole': True}), state)
            except Halt as h:
                if h.status in ('stopped', 'refused'): raise
                w.log(f"{q['a']}: {h.reason}. The growth loop tries again.")
            return
    for k in sorted({q['cargo'] for q in state['lines'] if q['state'] == 'running' and not q.get('hook')}):
        if day - g['asked'].get(str(k), -AGAIN) < AGAIN: continue
        g['asked'][str(k)] = day; save(g)
        if sum(q['cargo'] == k and q['state'] == 'running' and not q.get('hook') and not isinstance(q['src'], str) for q in state['lines']) < 2: continue
        for r in plan(c, world, state, k, w.log):
            main = r['main']; g['groups'].append({'cargo': k, 'main': main['id'], 'todo': [q['id'] for q, *_ in r['take']], 'taken': [], 'apart': {str(n): t for n, t in r['apart'].items()}, 'total': round(r['total']), 'day': day})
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
