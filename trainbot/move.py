"""Moves a line that has its own track onto a main line, for the growth loop: the source gets a branch to the main line and its cargo goes to the shared end station.

  move.py options            what could move and what it would bring; reads only
  move.py status
  move.py back [--build]     undo the last move: the old trains drive again, the new ones wait in a depot

One move at a time, in steps that survive a stop; data/moves.json is the memory:
  building   the branch is built like any hook-up (hook.py) while the old line runs on. It starts at the old station where that is possible,
             otherwise a second station is built at the source
  parking    only with the old station: the old trains go to their depot first, because both would use the same track next to it
  changing   only with a second station: the branch has delivered once; the old trains go to their depot, each when it is empty
  trial      the new trains must run a year without trouble and earn more than the old line did; if not, everything goes back
  done       the old track stays where it is, as the way back. Its trains get other work or are sold, see workless.py.

A move is only offered when it earns clearly more: sharing track alone brought nothing in our tests. The gain comes from a longer ride to the shared
end station, and from cargo that the old line leaves behind.

For options.py:  options(c, state, years), do(c, option, state);  for the growth loop at every look:  step(c, state).
"""
import json
import sys

import config
import hook
import link
import merge
import planner
import tracks
import lines_base as w
from builder import Halt, off
from world import World, runs

MORE = .5          # a move must earn at least this much more than the old line earns now. And it needs more trains than before: in the tests a longer
                   # ride with nearly the same trains earned nothing extra (6 instead of 5 trains, 37% longer: 5% less income)
TRIAL = 365        # days the new line must run well
PATIENCE = 500     # days for a first delivery, and for the old trains to get to their depot
SETTLED = 120      # the same for a move that gather.py asked for: there all lines are judged together, so only trouble counts
ASK, AGAIN = 2, 360  # lines planned in one look; days before a refused one is looked at again
_watch = {}        # one Watch per move; a restarted bot begins a new one


MOVES = True  # False: a line that runs stays where it is. Only new sources join a main line; a move that is under way is still finished or undone
LOADED = 40  # days
JAMMED = 120  # days a train may stand before its move goes back: jams.py clears queues at a station all lines use, and going back costs a year
HANDOVER = 120  # days after the first delivery in which the old trains leave one by one. Then all go: while they take the cargo the last new ones never get a load
def call_in(b, vs, most):
    """Send up to `most` of these trains to a depot. How many really go: the game refuses a train that is not near one. Empty ones go first,
    then those that have just begun to load, because the depot lies beside the way out of the station."""
    ready = [v for v in vs if not v['stopped'] and not v['to_depot']]; went = 0
    for v in [v for v in ready if not v['load'] and not v['loading']] + sorted((v for v in ready if v['loading'] and v['load'] < .5 * v.get('room', 0)), key=lambda v: v['load']):
        if went < most and b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}}).get('ok'): went += 1
    return went


OVER = 'done', 'undone', 'closed'  # closed: the source is gone, see gather.closures
def path(): return config.DATA / 'moves.json'
def load(): return json.loads(path().read_text(encoding='utf-8')) if path().exists() else {'moves': [], 'asked': {}}
def save(m):
    tmp = path().with_suffix('.tmp'); tmp.write_text(json.dumps(m, indent=1), encoding='utf-8'); tmp.replace(path())
def busy():
    """Lines that are being moved: nobody else changes their trains or tracks."""
    return {i for q in load()['moves'] if q['phase'] not in OVER for i in (q['old'], q['new'])}
def waits(n):
    """This branch starts at the station of the old line, so it stays closed until the old trains are away."""
    q = open_move(load()); return bool(q) and q['new'] == n and q['phase'] == 'building' and q.get('park', True)
def open_move(m, whole=False):
    """The move that must go on before another one may start. Several may be on trial at the same time when gather.py asked for them."""
    return next((q for q in m['moves'] if q['phase'] not in OVER and not ((whole or q.get('whole')) and q['phase'] == 'trial')), None)
def line(state, n): return next((q for q in state['lines'] if q['id'] == n), None)
def trains(world, q): return [v for v in world.trains if q.get('stations') and runs(v, q)]


def earns(world, q):
    """Profit a year of a line now: last year's when its trains ran all of it, else what was expected."""
    vs = trains(world, q); full = [v for v in vs if v['age'] > 500]
    return sum(v['profit_last'] for v in full) * len(vs) / len(full) if full else q['expected']


def young(world, q):
    """Has a train of this line not run all of last year? Then nobody knows what the line earns, and earns() is far too low for one that has just grown:
    55,657 a year was assumed for a mine that had made 107,043, and it was moved to a place where it earned less."""
    return any(v['age'] < 365 + 31 * (world.status['month'] - 1) + world.status['day'] for v in trains(world, q))


def movable(world, state, m):
    """Lines worth planning, most left-behind cargo first: [(line, earns now)]."""
    import strategy
    main = {state.get('main'), *state.get('mains', [])}; day = strategy.day_of(world.status); here = {i['id']: i for i in world.industries}; out = []
    gone = {q['old'] for q in m['moves']}
    for q in state['lines']:
        if q['state'] != 'running' or q.get('trouble') or q.get('settle') or q['id'] in getattr(world, 'renewing', ()): continue
        if q.get('hook') or q.get('mates') or q['id'] in main | gone or q['src'] not in here or not trains(world, q) or young(world, q): continue
        if day - m['asked'].get(str(q['id']), -AGAIN) < AGAIN: continue
        made, carried = next(((n, k) for g, n, k in here[q['src']]['produces'] if g == q['cargo']), (0, 0))
        if made: out.append((made - carried, q, earns(world, q)))
    return [(q, now) for _, q, now in sorted(out, key=lambda r: -r[0])]


def station(c, world, q):
    """The old station of a line with its track, for a branch that starts there. None when it is not a usual one or its track cannot be read."""
    f = config.DATA / f"line_{q['id']}.json"
    if not f.exists(): return None
    info = json.loads(f.read_text(encoding='utf-8'))['stations'][0]; s = next((s for s in world.stations if s['id'] == q['stations'][0]), None)
    if s is None or 'depot' not in info: return None
    grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); O = tracks.line_between(tracks.Railway(grid, world.status['company'], world.stations), *q['stations'])
    return hook.Own(info | {'tile': s['tile'], 'length': merge.platforms(grid, s)[1]}, O, q['stations'][0]) if O else None


CLOSE = 3  # main lines that are weighed for one line, the nearest first: each takes seconds, and in a large network there are dozens


def nearest(mains, source):
    """The main lines that pass closest to this source, and none that is too far away for a branch."""
    far = {}; x, y = source['tile'][0] + source['w'] // 2, source['tile'][1] + source['h'] // 2
    for n in mains:
        f = config.DATA / f'line_{n}.json'; lanes = (json.loads(f.read_text(encoding='utf-8')).get('mainline') or {}).get('lanes') if f.exists() else None
        far[n] = min((abs(p[0] - x) + abs(p[1] - y) for lane in lanes.values() for p in lane), default=hook.FAR + 1) if lanes else 0  # no plan to measure: it is looked at
    return sorted((n for n in mains if far[n] <= hook.FAR), key=lambda n: far[n])[:CLOSE]


def options(c, state, years=4, say=lambda text: None):
    """[options.Option] of moves that pay back in time. Plans at most ASK lines a look."""
    import options as plugs, strategy
    m = load()
    if not MOVES or open_move(m) or any(q['state'] == 'building' for q in state['lines']): return []
    world = World(c); out = []; mains = [n for n in dict.fromkeys([state.get('main'), *state.get('mains', [])]) if n is not None and line(state, n) and line(state, n)['state'] == 'running']
    if world.slots < 1: return []  # a move always needs more trains than the line has now
    todo = movable(world, state, m)[:ASK]; here = world.places()
    for q, now in todo:
        best = None; own = station(c, world, q)
        for n in nearest(mains, here[q['src']]) if q['src'] in here else mains:
            main = json.loads((config.DATA / f'mainline_{n}.json').read_text(encoding='utf-8'))
            if set(main['built']) != {'out', 'back'}: say(f"{q['a']}: line {n} is no choice, it has one lane only"); continue
            for o in [o for at in ([own, None] if own else [None]) for o in hook.hook_options(c, world, main, [q['src']], say, 1, {q['src']: at})]:
                if o.cargo == q['cargo'] and (best is None or o.profit > best.profit): best = o
        gain = best.profit - now if best else 0
        if best:
            # The old line earns nothing between parking its trains and the first income of the new ones, when both use one station.
            days = best.offer.first * (1 + now / gain) if best.plan.get('own') and gain > 0 else best.offer.first; f = config.DATA / f"line_{q['id']}.json"
            far = json.loads(f.read_text(encoding='utf-8')).get('stats', {}).get('distance') if f.exists() else None; n, new = len(trains(world, q)), best.offer.trains
            say(f"{q['a']}: {new} trains instead of {n}" + (f", paid for {best.plan['distance']} tiles instead of {far}" if far and 'distance' in best.plan else ''))
            o = plugs.Option('move', '', best.capital, gain, days, 'move', {'old': q['id'], 'now': now, 'option': best})
        if best and gain >= MORE * max(now, 1) and new > n and o.payback <= years:
            o.text = (f"move {q['a']} - {q['b']}, which earns {now:,.0f} a year, onto the main line, with {new} trains instead of {n}: {best.reason}"); out.append(o)
        else:
            m['asked'][str(q['id'])] = strategy.day_of(world.status)
            say(f"{q['a']} - {q['b']} stays: it earns {now:,.0f} a year, " + (f'on the main line {best.profit:,.0f} for {best.capital:,.0f}' if best else 'and there is no good branch to the main line'))
    if todo: save(m)
    return out


def do(c, option, state):
    """Start a move. The branch and its trains come first; the old line runs on until step() stops it."""
    import strategy
    m = load(); q = line(state, option.data['old']); n = max(x['id'] for x in state['lines']) + 1
    if open_move(m, option.data.get('whole')): raise Halt('failed', 'another move is not finished yet')  # not 'refused': that would end the whole look, and other work can go on
    # On a double track old and new trains can use the old station side by side. On a single one there are no signals, so the old trains leave first.
    own = bool(option.data['option'].plan.get('own')) and not q['double']
    m['moves'].append({'old': q['id'], 'new': n, 'phase': 'building', 'now': round(option.data['now']), 'day': strategy.day_of(c.status())} | {'park': own} | ({'whole': True} if option.data.get('whole') else {})); save(m)
    hook.hook(c, option.data['option'], state, own)
    w.log(f"{q['a']}: the branch to the main line is ready. " + ('Now the old trains go to their depot.' if own else 'The old line runs on until the first delivery.'))


def step(c, state):
    """Bring every open move one step further. Quick; call it at every look."""
    for q in [q for q in load()['moves'] if q['phase'] not in OVER]:
        m = load(); _step(c, state, m, next(x for x in m['moves'] if x['new'] == q['new'] and x['old'] == q['old'] and x['phase'] not in OVER))


def _step(c, state, m, q):
    import strategy
    old, new = line(state, q['old']), line(state, q['new']); world = World(c); day = strategy.day_of(world.status)
    def phase(name, text): q.update(phase=name, day=day); save(m); w.log(f"{old['a']}: {text}")
    if q['phase'] == 'building':
        if new and new['state'] == 'waiting': old['state'] = 'moving'; strategy.save(state); phase('parking', 'the old trains go to their depot')
        elif new and new['state'] == 'running': phase('changing', 'waiting for the first delivery over the main line')
        elif not new or new['state'] == 'given up': phase('undone', 'the branch could not be built; the old line simply runs on')
        return
    mine = trains(world, new)
    if q['phase'] == 'undoing': return undo(c, state, m, q)
    if q['phase'] == 'changing' and old['state'] == 'running':
        first = any(v['last_station'] == new['stations'][1] for v in mine)
        if q.get('whole'):
            # One old train goes for every new one that has its load, so the source is served all the time. One look in two days misses no load: a trip takes weeks.
            loaded = q['loaded'] = sorted({*q.get('loaded', []), *(v['id'] for v in mine if v['last_station'] == new['stations'][1] or v['last_station'] == new['stations'][0] and v['load'] and not v['loading'])})
            vs = trains(world, old); gone = sum(v['to_depot'] or v['stopped'] for v in vs); due = -(-len(vs) * len(loaded) // max(1, len(mine), new.get('trains') or 0)) - gone
            if due > 0 and (went := call_in(strategy.crew(c, 0, 0), vs, due)): w.log(f"{old['a']}: {len(loaded)} of {len(mine)} new trains have had their load, so {went} old ones go to their depot")
            if first and 'first' not in q: q['first'] = day
            first = first and (len(loaded) >= len(mine) or day - q['first'] > HANDOVER); save(m)
        if first: old['state'] = 'moving'; strategy.save(state); q['day'] = day; save(m)  # nobody buys trains for it any more
        elif day - q['day'] > PATIENCE and 'first' not in q: undo(c, state, m, q, 'nothing arrived over the main line')
        return
    if q['phase'] in ('changing', 'parking'):
        b = strategy.crew(c, 0, 0); left = [v for v in trains(world, old) if not (v['stopped'] and v['in_depot'])]
        for v in left:
            # Empty if possible. A look comes only now and then and easily misses that moment, so after a while a load is given up.
            if not v['to_depot'] and (not v['load'] or v['loading'] and v['load'] < .5 * v.get('room', 0) or day - q['day'] > LOADED): b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}})
        if left:
            if day - q['day'] > PATIENCE: undo(c, state, m, q, 'the old trains did not reach their depot')
            return
        if q['phase'] == 'parking' and new['state'] != 'running':
            try: hook.resume(c, new, state)
            except Halt as h:
                if off(h, c) or h.status != 'failed' and day - q['day'] <= PATIENCE: raise  # no money now, or told to stop: go on at a later look
                undo(c, state, m, q, h.reason); return
        _watch.pop(q['new'], None); phase('trial', 'the old trains wait in their depot, the new ones run over the main line'); return
    S = merge.State.load(new['hook']); W = _watch.get(q['new'])
    if W is None:
        kinds = {e['id']: e['speed'] for e in world.engines}; near = {tuple(t) for t in S['route']}; spots = {s['id']: s for s in world.stations}
        for s in {*S['stations'], *S['host_stations']} & set(spots): x, y = spots[s]['tile']; near |= {(i, j) for i in range(x - 25, x + spots[s]['w'] + 25) for j in range(y - 25, y + spots[s]['h'] + 25)}
        W = _watch[q['new']] = merge.Watch(near, S['longest'], kinds, spots, {tuple(t) for lane in S.get('lanes', []) for t in lane}); W.STAND = JAMMED; q['earned'] = q.get('earned', 0) + q.pop('seen', 0); q['begun'] = q.get('begun', day)
    W.see(world.status['tick'], {'guest': mine, 'host': [v for v in world.trains if v['stops'] == S['host_stations']]}); q['seen'] = round(W.money.get('guest', 0)); save(m)
    if bad := [x for x in W.wrong if x.startswith('guest')]: return undo(c, state, m, q, bad[0])
    if day - q['begun'] < (SETTLED if q.get('whole') else TRIAL): return
    made = (q.get('earned', 0) + q['seen']) * 365 / (day - q['begun'])
    if q.get('whole'): old['state'] = 'moved'; strategy.save(state); q['made'] = round(made); phase('done', f"moved. Its {len(mine)} trains run well over the main line."); return
    if made <= q['now']: return undo(c, state, m, q, f"over the main line it earned {made:,.0f} in a year, the old line {q['now']:,}")
    old['state'] = 'moved'; strategy.save(state); q['made'] = round(made); phase('done', f"moved. It earned {made:,.0f} in the first year, the old line {q['now']:,}. The old track stays as the way back.")


def undo(c, state, m, q, why=None):
    """The old trains drive again, the new ones go to a depot and the branch is closed."""
    import strategy
    old, new = line(state, q['old']), line(state, q['new'])
    if why: q['why'] = why; w.log(f"{old['a']}: back to the old line, because {why}")
    today = strategy.day_of(c.status()); q['phase'] = 'undoing'; q.setdefault('undone', today); save(m); b = strategy.crew(c, 0, 0); H = hook.Hook(c, merge.State.load(new['hook']), True, budget=5_000, reserve=0)
    def close():
        if H.S['state'] in ('switching', 'on_trunk', 'returning'): H.back()
    def restart():
        for v in trains(World(c), old):
            if v['stopped'] and v['in_depot']: b._start(v['id'])
            elif v['to_depot']: b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}})  # the same command again takes it back
        old['state'] = 'running'; new['state'] = 'parked'; strategy.save(state)
    def called():
        """Call the new trains in. True when all are there; until then the bot does other things, for a round takes months."""
        if H.S['state'] not in ('switching', 'on_trunk', 'returning') or today - q['undone'] > PATIENCE: return True
        out = [v for v in trains(World(c), new) if not (v['stopped'] and v['in_depot'])]
        for v in out:
            if not v['to_depot']: b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}})
        return not out
    if not H.S.get('own') and not q.get('restarted'): restart(); q['restarted'] = True; save(m)
    if not called(): return
    if H.S.get('own'):  # both use one station: the new trains leave it first. When one of them gets stuck the old ones must earn again all the same
        try: close()
        finally: restart()
    else: close()
    q['phase'] = 'undone'; _watch.pop(q['new'], None); save(m); w.log(f"{old['a']}: the old line runs again; {len(trains(World(c), new))} trains wait in a depot")


def main(a):
    import strategy
    if not a or a[0] not in ('options', 'status', 'back'): sys.exit(__doc__)
    state = strategy.load()
    if a[0] == 'status':
        for q in load()['moves']: print(f"{line(state, q['old'])['a']:<30} {q['phase']:<9} earned {q['now']:,} before" + (f", {q['made']:,} after" if 'made' in q else '') + (f"; {q['why']}" if 'why' in q else ''))
        return
    with link.Lock(config.DATA / 'link.lock', wait=60):
        c, _ = merge.connect(False)
        if a[0] == 'options':
            for o in options(c, state, 8, print): print(f'{o.text}\n  price {o.price:,.0f}, gain {o.gain:,.0f} a year, pays back in {o.payback:.1f} years')
            return
        m = load(); q = next((q for q in reversed(m['moves']) if q['phase'] not in ('undone', 'closed')), None)
        if not q: sys.exit('There is no move to undo.')
        if '--build' not in a: print(f"would bring back {line(state, q['old'])['a']} - {line(state, q['old'])['b']}; add --build to do it"); return
        undo(c, state, m, q, 'it was asked for')


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    try: main(sys.argv[1:])
    except link.Busy: sys.exit('Another bot command is using the link. Try again when it is finished.')
    except Halt as h: sys.exit(f'{h.status}: {h.reason}')
