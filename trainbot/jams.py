"""Finds traffic jams, clears them with the mildest step that works, and tells the growth loop what would prevent the next one.

  step(c, state)    call it regularly with the link open. state is data/play.json. Cheap while everything moves.
                    Returns the open jams and the lines that must rest: the growth loop adds no trains to any of their lines
                    each with line, lines (all that suffer: add no trains there), place (its name), tile, kind, trains and count
  advice(line_id)   {'add_trains': bool, 'why': text, 'fix': None or a key of FIXES, 'priority': 0..3,
                     'spare': trains that rest because the line has no cargo for them; they may move to another line}
  fixes()           lines that need a lasting fix, most urgent first

Waiting is normal: for cargo, for a platform, for a red signal, for a broken-down train ahead. It is a jam when a group of trains waits
for each other, when nobody holds the track and a train still cannot go on, or when a queue hardly moves for a long time.
Only trains on lines from play.json are touched; other trains of the company are reported. A train without work rests in a depot; workless.py puts it to
work again, there or on another line, or sells it. renewal.py sells a worn out train that lies in a depot, and a train that stayed lost may end there.
Time is counted in game days, so a paused game does not count. data/jams.json is the memory.
"""
import json, os
import builder, config, routes, workless
import lines_base as w
from bridge_client import BridgeError
from builder import Halt

DAY = 74                     # ticks
LOOK, STUCK = 2, 8           # days between looks; days of standing before a train counts as waiting
STALLED, QUEUE = 30, 40      # days without new cargo in a loading train; days somebody waits in a long queue
EFFECT, CALM = 12, 25        # days a step gets to work; days without the jam before it counts as cleared
TRIES, REST = 5, 120         # steps for one jam; days of rest after that
SOON = 180                   # days: what comes back this soon was not solved
AGAIN = 3 * 365              # a jam at the same place within this time is a pattern
SAMPLES, OFTEN = 10, 7       # looks remembered, and how many of them must show a bunch
HURRY = 3                    # as OFTEN, for a line whose rating falls fast
HELD_UP = 4                  # of those looks: at the others the trains behind a slow engine are loading
HOLD = False                 # hold trains of a bunch back to spread them? In a test game the company earned a quarter less with it
BUNCH, SPREAD = .5, .3       # largest part of the round without a train: above it they run in a bunch, below it they are spread again
ASTRAY, RETRY = 60, 30       # days lost before a train goes to a depot; days between two tries for one lost train
MISSING = 30                 # more missing pieces than this is no damage but a changed line: hands off
FIXES = {'platforms': 'more platforms', 'second lane': 'a second lane', 'waiting track': 'a longer waiting track before the junction',
         'signals': 'better signals', 'fewer trains': 'fewer trains', 'look': 'somebody has to look at it'}
CAUSES = {'broken': 'a train does not find its station', 'ring': 'trains wait for each other', 'head-on': 'trains meet head-on on single track', 'dead end': 'a train cannot turn',
          'signal': 'a train waits at a signal although the track ahead is free', 'stalled': 'a train waits for a full load and gets no cargo', 'queue': 'more trains than there is cargo for',
          'station': 'the station is full', 'stopped': 'a stopped train stands in the way', 'junction': 'the junction is too busy'}

ACCIDENTS = 'broken', 'stopped'  # say nothing about the number of trains or the layout


def path(): return config.DATA / 'jams.json'
def load():
    try: return json.loads(path().read_text(encoding='utf-8'))
    except (OSError, ValueError): return {}
def save(m):
    tmp = path().with_suffix('.tmp'); tmp.write_text(json.dumps(m), encoding='utf-8'); os.replace(tmp, path())
def hurry(line_id):
    """The rating of this line falls: look at the next step whatever the time, and believe a bunch sooner for two months."""
    m = load()
    if m.get('tick'): m.setdefault('urgent', {})[str(line_id)] = m['tick']; m['tick'] = max(0, m['tick'] - LOOK * DAY); save(m)


def parked(): m = load(); return {int(i) for k in ('parked', 'held') for i in m.get(k, {})}


def memory(s):
    key = f"{config.SERVER} {config.COMPANY} {s['map']}"; m = load()
    if m.get('game') != key: m = {'game': key, 'tick': 0, 'trains': {}, 'jams': [], 'parked': {}}
    if s['tick'] < m['tick']:  # the server went back to an older save
        m['trains'] = {}; m['tick'] = 0
        for j in m['jams']:
            for k in ('first', 'last', 'acted', 'rest'): j[k] = min(j.get(k, 0), s['tick'])
    return m


# -- finding ----------------------------------------------------------------
def remember(m, tick, trains):
    """Since when each train stands still, and since when a loading train got nothing."""
    old, now = m['trains'], {}
    for v in trains:
        p = old.get(str(v['id'])); still = not (v['speed'] or v['loading'] or v['stopped'])
        r = {'at': v['tile'], 'still': still, 'since': tick, 'load': v['load'], 'loading': v['loading'], 'fed': tick, 'lost': tick if v['lost'] else 0, 'drove': not (v['stopped'] or v['to_depot'])}
        if p:
            if still and p['still'] and p['at'] == v['tile']: r['since'] = p['since']
            if v['loading'] and p['loading'] and v['load'] == p['load']: r['fed'] = p['fed']
            if v['lost'] and p['lost']: r['lost'] = p['lost']
            if v['stopped']: r['drove'] = p.get('drove', False)  # it was on its way when somebody stopped it
        now[str(v['id'])] = r
    m['trains'] = now


def place(state, stations, ids, tile, station=None):
    """The name of the spot for people: a station, a junction or a stretch of line."""
    far = lambda s: abs(s['tile'][0] - tile[0]) + abs(s['tile'][1] - tile[1]); at = next((s for s in stations if s['id'] == station), None)
    if at: return at['name']
    near = min(stations, key=far, default=None); names = [f"{q['a']} - {q['b']}" for q in state['lines'] if q['id'] in ids]
    if len(names) > 1: return 'the junction of ' + ' and '.join(names)
    return (names[0] if names else 'a line that is not mine') + (f", near {near['name']}" if near and far(near) <= 20 else '')


def idle(m, V, state):
    """station id -> trains that stand still on their way to it, in a depot or on the line."""
    out = {}
    for i, v in V.items():
        if m['trains'][str(i)]['still'] and line_of(state, v): out.setdefault(str(v['stops'][0 if v['order'] == 0 else -1]), []).append(i)
    return out


def line_of(state, v): return next((q for q in state['lines'] if q.get('stations') and q['stations'] == v['stops']), None)


def diagnose(m, tick, V, rows, stations, state):
    """All jams of this moment: [{kind, line, trains, root, tile, days}], worst first. V: id -> vehicle, rows: id -> traffic row."""
    days = lambda i: (tick - m['trains'][str(i)]['since']) // DAY
    wait = {i for i, r in rows.items() if m['trains'][str(i)]['still'] and days(i) >= STUCK and not (r['broken'] or r['speed']) and r.get('ahead') and r['tiles'][0] == m['trains'][str(i)]['at']}
    by = {i: {u for u in rows[i]['ahead']['by'] if not (u in V and V[u]['stopped'] and V[u]['in_depot'])} for i in wait}  # who rests in a depot is in nobody's way
    out, used = [], set()
    def add(kind, trains, root=None, tile=None, station=None):
        """lines: every line that suffers. At a shared station that is each line that ends there, on the way the lines of the trains that wait."""
        ids = {q['id'] for q in (line_of(state, V[i]) for i in [*trains, root] if i in V) if q}
        if station is not None and kind != 'queue': ids |= {q['id'] for q in state['lines'] if station in q.get('stations', ())}
        tile = tile or V[max(trains, key=lambda i: (days(i), -i))]['tile']; mine = next((q for q in (line_of(state, V[i]) for i in sorted(trains)) if q), None)
        out.append({'kind': kind, 'line': mine['id'] if mine else min(ids, default=None), 'lines': sorted(ids), 'place': place(state, stations, sorted(ids), tile, station),
                    'trains': sorted(trains), 'root': root, 'tile': tile, 'days': max(map(days, trains))})
        used.update(trains)
    # Trains that only wait for each other: leave out everybody who also waits for a train that can still move.
    ring = {i for i in wait if by[i]}
    while loose := {i for i in ring if not by[i] <= ring}: ring -= loose
    left = set(ring)
    while left:
        group, todo = set(), {min(left)}
        while todo: i = todo.pop(); group.add(i); todo |= ({u for u in left if u in by[i] or i in by[u]} - group)
        left -= group; q = next((line_of(state, V[i]) for i in group if line_of(state, V[i])), None)
        add('head-on' if q and not q['double'] else 'ring', group)
    # In a moving queue the track is free for a moment before the next train goes, so this must last for days for the same train.
    alone = {str(i): m.get('alone', {}).get(str(i), tick) for i in wait - used if not rows[i]['ahead']['held']}; m['alone'] = alone
    for i in wait - used:
        a = rows[i]['ahead']
        if a['held'] or tick - alone[str(i)] < STUCK * DAY: continue
        if a['open']: add('signal', {i})
        else: add('dead end', {i})
    # Lost trains drive about without finding their station: something is missing in between.
    lost = {}
    for i, v in V.items():
        q = line_of(state, v); since = m['trains'][str(i)]['lost']
        if q and since and (tick - since) // DAY >= STUCK and i not in used: lost.setdefault(q['id'], set()).add(i)
    for group in lost.values(): add('broken', group)
    # Queues: everybody who waits, directly or not, for the same train that is not waiting itself.
    queues = {}
    for i in wait - used:
        seen, todo = set(), set(by[i])
        while todo:
            u = todo.pop(); seen.add(u); todo |= by.get(u, set()) - seen
        for u in seen - wait: queues.setdefault(u, set()).add(i)
    at = {}
    for root, group in queues.items():  # both platforms of one station are one place
        v = V.get(root); key = ('station', v['last_station']) if v and v['loading'] else ('train', root)
        g = at.setdefault(key, [set(), set()]); g[0].add(root); g[1] |= group
    for (what, n), (roots, group) in at.items():
        group = group - used; long = max(map(days, group), default=0)
        if not group: continue
        root = min(roots); v = V.get(root)
        if v is None or v['crashed']: continue  # somebody else's train, or a wreck that is cleared away by itself
        if what == 'station':
            tile = next((s['tile'] for s in stations if s['id'] == n), v['tile']); mine = [i for i, u in V.items() if u['loading'] and u['last_station'] == n]
            dry = [i for i in mine if (tick - m['trains'][str(i)]['fed']) // DAY >= STALLED]
            idle_ones = [i for i in mine if V[i]['stopped']]
            if idle_ones and long >= STUCK: add('stopped', group, min(idle_ones), tile, n)
            elif mine and len(dry) == len(mine): add('stalled', group, max(dry, key=lambda i: V[i]['load']), tile, n)
        elif v['stopped'] and long >= STUCK: add('stopped', group, root, v['tile'])
        else:  # who stands behind a train that loads at its own source only waits for cargo; that is looked at below
            busy = {u['last_station'] for u in V.values() if u['loading']}; group = {i for i in group if V[i]['load'] or V[i]['order'] or V[i]['stops'][0] not in busy}; long = max(map(days, group), default=0)
            if len(group) >= 3 and long >= 2 * QUEUE: add('junction', group, root)
    # A queue moves up now and then, so what counts is how long it exists.
    for n, since in m['queues'].items():
        mine = [i for i, u in V.items() if u['loading'] and u['last_station'] == int(n)]; group = {i for i in idle(m, V, state).get(n, ()) if i not in used}
        if len(group) < 3 or not mine or tick - since < QUEUE * DAY: continue
        if stopped := [i for i in mine if V[i]['stopped']]: add('stopped', group, min(stopped), next((s['tile'] for s in stations if s['id'] == int(n)), None), int(n)); continue
        q = line_of(state, V[min(group)]); kind = 'queue' if int(n) == q['stations'][0] else 'station'
        add(kind, group, min(mine, key=lambda i: V[i]['load']), next((s['tile'] for s in stations if s['id'] == int(n)), None), int(n)); out[-1]['days'] = (tick - since) // DAY
    rank = list(CAUSES); return sorted(out, key=lambda j: rank.index(j['kind']))


# -- clearing ---------------------------------------------------------------
def crew(c):
    """Commands without a price only."""
    return builder.Builder(c, 0, company=config.COMPANY, server=config.SERVER, live=True, reserve=0, dry_run=False, stop_file=config.STOP,
                           log_file=config.DATA / f'build_log_{config.PORT}.jsonl')


def next_stop(v):
    """Position of the other station in the orders strategy.py gives: load, service, unload."""
    return v['orders'] - 1 if v['order'] == 0 else 0


def options(j, V, rows, state):
    """Steps for a jam, mildest first: (key, command, words)."""
    ours = [i for i in j['trains'] if i in V and line_of(state, V[i])]; out = []
    def do(name, i, words, **a): out.append((f'{name} {i}', {'name': name, 'args': {'vehicle': i, **a}}, f'{words} (train {i})'))
    root = V.get(j['root'])
    if j['kind'] == 'stalled' and root and line_of(state, root):
        more = sorted((v for v in V.values() if v['loading'] and v['last_station'] == root['last_station'] and line_of(state, v)), key=lambda v: (v['id'] != j['root'], -v['load']))
        for v in more:
            if v['load']: do('skip_to', v['id'], 'let it leave with the load it has', position=next_stop(v))
        for v in sorted(more, key=lambda v: v['load']): do('to_depot', v['id'], 'let it rest in the depot')
    if j['kind'] == 'stopped' and root and line_of(state, root) and root['stopped'] and not root['in_depot']: do('start_stop', j['root'], 'start it, it stands in the way of others')
    if j['kind'] == 'signal':
        for i in ours:
            if not line_of(state, V[i]).get('loops'): do('pass_signal', i, 'pass the red signal, the track ahead is free')  # between passing places a wrong guess is a head-on crash
    if j['kind'] in ('ring', 'head-on', 'dead end', 'signal'):
        free = lambda i: rows[i]['behind']['open'] and not rows[i]['behind']['held']
        for i in sorted((i for i in ours if i in rows and free(i)), key=lambda i: (V[i]['load'], i)): do('turn', i, 'turn round, the track behind is free')
        for i in ours:
            if i in rows and any(e[0] == 'depot' for e in rows[i]['ahead']['ends']): do('to_depot', i, 'let it rest in the depot')
        if j['kind'] == 'ring':
            # Nobody has a free signal behind it, but one has just left a platform: back there it lets the others out. Two farm lines stood still for a year for want of this.
            back = lambda i: [e[0] for e in rows[i]['behind']['ends']]
            home = [i for i in ours if i in rows and not free(i) and not V[i]['loading'] and {'platform', 'end'} & set(back(i)) and set(rows[i]['behind']['by']) <= set(j['trains'])]
            for i in sorted(home, key=lambda i: ('platform' not in back(i), len(rows[i]['behind']['by']), i)): do('turn', i, 'turn round, back to the platform it came from, so that the others can pass')
    return out


def rebuilt(plan):
    """Tiles of stations that are no longer as first built, or are being rebuilt now. Around them the first plan says nothing."""
    first = {tuple(s['args']['tile']): (s['args'].get('platforms'), s['args'].get('length')) for s in plan['steps'] if s['name'] == 'station'}; f = config.DATA / 'stations.json'
    jobs = [n['job'] for n in json.loads(f.read_text(encoding='utf-8')).values() if 'job' in n] if f.exists() else []
    out = {tuple(s['tile']) for s in plan['stations'] if first.get(tuple(s['tile'])) != (s['platforms'], s['length'])} | {tuple(j[k]['tile']) for j in jobs for k in ('before', 'after') if 'tile' in j.get(k, {})}
    return out | (set(first) - {tuple(s['tile']) for s in plan['stations']})


def missing(c, line, state):
    """The builder, the plan and the pieces of track of a line that are gone."""
    import lines, strategy
    from world import World
    f = config.DATA / f"line_{line['id']}.json"
    if not f.exists() or line['state'] != 'running': return None, None, []
    if line.get('hook'):  # a branch that merge.py closed is not damaged
        import merge
        if not (merge.FOLDER / f"{line['hook']}.json").exists(): return None, None, []
        if merge.State.load(line['hook'])['state'] != 'on_trunk': return None, None, []
    plan = json.loads(f.read_text(encoding='utf-8')); steps = plan['steps'] if line['double'] else strategy.single(plan)
    steps = [s for s in steps if s['name'] in ('track', 'bridge', 'tunnel', 'signal', 'depot')]
    near = rebuilt(plan); steps = [s for s in steps if all(abs(s['args']['tile'][0] - x) + abs(s['args']['tile'][1] - y) > 30 for x, y in near)]
    # Where another line joins, hook.py has moved the signals on purpose.
    if any(q.get('main') in (line['id'], '-'.join(map(str, line.get('stations', ())))) for q in state['lines']): steps = [s for s in steps if s['name'] != 'signal']
    b = lines.Pipe(c, 0, company=config.COMPANY, server=config.SERVER, live=True, dry_run=False, reserve=World(c).reserve, stop_file=config.STOP,
                   log_file=config.DATA / f'build_log_{config.PORT}.jsonl')
    b.use(plan); gone = []
    try:
        for k in range(0, len(steps), 400): b._load(steps[k:k + 400]); gone += [s for s in steps[k:k + 400] if not b.exists(s)]
    finally: b.cache = None
    return b, plan, gone


def repair(c, line, state):
    """Lay the missing pieces of our own line again. Text for the log, or None when nothing is missing."""
    b, plan, gone = missing(c, line, state)
    if not gone: return None
    if len(gone) > MISSING: return f'{len(gone)} pieces differ from the plan, that is no damage: left alone'
    e = b.estimate(gone)
    if e['failures']: return f"cannot repair {tuple(e['failures'][0]['tile'])}: {e['failures'][0]['error']}"
    b.budget = int(e['cost'] * 1.3 + 300 * e['unpriced'] + 500); r = b.build(dict(plan, steps=gone))
    if r['status'] in ('stopped', 'uncertain', 'refused', 'slow'): raise Halt(r['status'], r.get('reason'))
    return f"{len(gone)} missing pieces, " + (f"laid again for {b.spent:,}" if r['status'] == 'done' else f"not all laid again: {r.get('reason')}")


def whole(ids, state):
    """These lines and the main lines that they use."""
    mine = [q for q in state['lines'] if q['id'] in ids]; mains = {q['main'] for q in mine if q.get('main')}
    return mine + [q for q in state['lines'] if q not in mine and (q['id'] in mains or '-'.join(map(str, q.get('stations', ()))) in mains)]


def same(j, d):
    if 'broken' in (j['kind'], d['kind']): return j['kind'] == d['kind'] and bool(set(j['lines']) & set(d['lines']))  # lost trains drive about
    return (set(j['lines']) & set(d['lines']) or j['lines'] == d['lines']) and abs(j['tile'][0] - d['tile'][0]) + abs(j['tile'][1] - d['tile'][1]) <= 12


def lasting(j, line):
    """Which fix would prevent this jam."""
    if j['kind'] == 'head-on' or (line and not line['double']): return 'second lane'
    if j['kind'] in ('queue', 'stalled'): return 'fewer trains'
    return {'station': 'platforms', 'junction': 'waiting track', 'ring': 'waiting track', 'signal': 'signals', 'dead end': 'signals'}.get(j['kind'], 'look')


def seeking(d, V):
    """Lost trains that look for a depot, not for a station."""
    return [i for i in d['trains'] if d['kind'] == 'broken' and i in V and V[i]['lost'] and 0 < V[i]['order'] < V[i]['orders'] - 1]


def stray(c, m, j, d, V, tick):
    """Trains that stay lost although their track is whole. First the other station of the line, when the way there is open: that costs nothing and
    from there they know the way. After ASTRAY days a depot, where a worn out one is sold (renewal.py) and another one waits until there
    is a way on. What is left is reported once a year. True when a train got an order."""
    book = m.setdefault('astray', {}); b = None
    for i in d['trains']:
        v, a = V[i], book.setdefault(str(i), {'tried': [], 'next': 0, 'said': -10 ** 9})
        if v['stopped'] or v['to_depot'] or str(i) in m['parked']: continue
        if tick >= a['next']:
            g = routes.goals(v); ends = routes.look(c).around(tuple(v['tile'])); p = next((p for p in sorted(g) if p != v['order'] and p not in a['tried'] and g[p] in ends), None)
            if p is not None:
                a['tried'].append(p); a['next'] = tick + RETRY * DAY; save(m); r = crew(c)._post({'name': 'skip_to', 'args': {'vehicle': i, 'position': p}})
                w.log(f"jam: train {i} cannot reach the next station from {tuple(v['tile'])}, " + ('so it goes to the other end of its line first' if r.get('ok') else f"and it does not take another order: {r.get('error')}")); return True
        if tick - m['trains'][str(i)]['lost'] < ASTRAY * DAY or tick < a['next']: continue
        # Whether a depot can be reached depends on where it drives just now, so this is asked at every look.
        if c.cmd('to_depot', {'vehicle': i}, test=True).get('ok'):
            m['parked'][str(i)] = {'line': d['line'], 'since': tick, 'order': None, 'stops': v['stops'], 'ids': sorted(V), 'why': 'astray'}; a['next'] = tick + RETRY * DAY; save(m)
            if crew(c)._post({'name': 'to_depot', 'args': {'vehicle': i}}).get('ok'): w.log(f"jam: train {i} has been lost for {(tick - m['trains'][str(i)]['lost']) // DAY} days and goes to a depot"); return True
            del m['parked'][str(i)]
        elif tick - m['trains'][str(i)]['lost'] >= 2 * ASTRAY * DAY and tick - a['said'] >= 365 * DAY:
            a['said'] = tick; w.log(f"jam: train {i} of {j['place']} has been lost for {(tick - m['trains'][str(i)]['lost']) // DAY} days near {tuple(v['tile'])}. No missing track of ours, no other station and no depot in reach. Somebody has to look at it.")
    return False


def act(c, m, j, d, V, rows, state, tick):
    """One step against an open jam."""
    line = next((q for q in state['lines'] if q['id'] == d['line']), None)
    if line is None: j['rest'] = tick + REST * DAY; w.log('jam: not one of my lines, only reported'); return
    if d['kind'] == 'queue':
        # To wait for a full load is no jam in itself: it raises the rating. So only those rest that nobody misses, however few paper wants.
        there = len(crew_of(line, V)); keep = paper = supported(c, line, V); j['acted'] = tick
        if line['double']: keep = max(paper, there - workless.lets_go(line, m, there), m.get('floors', {}).get(str(line['id']), 0))  # on a single track it is a hard limit: more could not pass each other
        if there <= keep: j['rest'] = tick + REST * DAY; save(m); w.log(f"jam: {there} trains fit the cargo of {line['a']}, they only drive too close together. Nothing to do." if there <= paper else f"jam: trains wait for a load at {line['a']}, but that keeps its rating up. Nothing to do."); return
        was = m.get('caps', {}).get(str(line['id']), {})
        m.setdefault('caps', {})[str(line['id'])] = {'keep': keep, 'since': tick, 'why': 'queue', 'rating': min((r for _, r in workless.goods(line, c.stations())), default=0)} | ({'rating': was['rating'], 'looked': was.get('looked', was['since'])} if 'rating' in was else {}); save(m)  # the rating of before the first one went to rest
        if keep != was.get('keep'): w.log(f"jam: {line['a']} has " + ('cargo' if line['double'] else 'a single track') + f" for {keep} trains and {there} drive there, so {there - keep} go to rest")
        trim(c, m, V, state, tick); return
    if d['kind'] == 'stalled' and (j['count'] > 1 or j.get('again')) and (there := len(crew_of(line, V))) > 1 and str(line['id']) not in m.get('caps', {}):
        # Sending it off with a part load helps once; when it happens again the line has a train too many.
        m.setdefault('caps', {})[str(line['id'])] = {'keep': max(there - 1, m.get('floors', {}).get(str(line['id']), 0)), 'since': tick, 'why': 'stalled', 'rating': min((r for _, r in workless.goods(line, c.stations())), default=0)}; w.log(f"jam: {line['a']} goes on with {there - 1} trains instead of {there}"); trim(c, m, V, state, tick)
    if d['kind'] in ('station', 'junction'):
        # It cannot take them all: every line that goes there runs with fewer trains, the largest one first.
        crews = {q['id']: len(crew_of(q, V)) for q in state['lines'] if q['id'] in d['lines']}; caps = m.get('caps', {})
        if any(str(i) in caps and caps[str(i)]['why'] in ('station', 'junction') and n > caps[str(i)]['keep'] for i, n in crews.items()): j['acted'] = tick; trim(c, m, V, state, tick); return  # still on the way to the last number
        before = sum(crews.values())
        for _ in range(max(1, len(d['trains']) - 2)):
            big = max(crews, key=lambda i: (crews[i], i))
            if crews[big] > 2: crews[big] -= 1
        for i, keep in crews.items(): m.setdefault('caps', {})[str(i)] = {'keep': keep, 'since': tick, 'why': d['kind']}
        j['acted'] = tick; j['rest'] = tick + 4 * EFFECT * DAY; save(m); w.log(f"jam: {d['place']} cannot take {before} trains, so {before - sum(crews.values())} of them go to rest"); trim(c, m, V, state, tick); return
    if seek := seeking(d, V):  # looking for a depot that cannot be reached, for example since a station was rebuilt: the check-up can wait, the cargo cannot
        j['acted'] = tick; b = crew(c); done = [i for i in seek if b._post({'name': 'skip_to', 'args': {'vehicle': i, 'position': V[i]['orders'] - 1}}).get('ok')]
        if not j.get('depot'): j['depot'] = True; w.log(f"jam: trains {', '.join(map(str, done))} of {line['a']} cannot reach the depot for their check-up; they skip it and drive on. The depot of {line['a']} has to be connected again.")
        return
    if d['kind'] in ('broken', 'dead end', 'ring', 'signal') and 'repair' not in j['tried']:
        j['tried'].append('repair'); j['acted'] = tick; save(m); done = [t for q in whole(d['lines'], state) if (t := repair(c, q, state))]
        for text in done: w.log('jam:', text)
        if d['kind'] == 'broken': j['rest'] = tick + (RETRY * DAY if any('missing piece' in t and 'not all' not in t for t in done) else 0); return  # it is lost until it has found its station
        if done: return
    if len(j['tried']) >= TRIES + ('repair' in j['tried']): todo = []
    else: todo = [o for o in options(d, V, rows, state) if o[0] not in j['tried']]
    b = crew(c)
    for key, cmd, words in todo:
        if str(cmd['args'].get('vehicle')) in m['parked']: j['tried'].append(key); j['acted'] = tick; return  # trim() has just sent it: a second order would undo that and forget the train
        if cmd['name'] == 'to_depot' and not routes.fit(c, V[cmd['args']['vehicle']]): j['tried'].append(key); continue
        test = c.cmd(cmd['name'], cmd['args'], test=True)
        if not test.get('ok') or test.get('cost', 0) > 0: j['tried'].append(key); continue
        # Written down first: turning twice would undo it, so a step is never repeated after a lost reply.
        j['tried'].append(key); j['acted'] = tick
        if cmd['name'] == 'to_depot': m['parked'][str(cmd['args']['vehicle'])] = resting(state, V[cmd['args']['vehicle']], tick, V)
        save(m); r = b._post(cmd); w.log('jam:', words if r.get('ok') else f"{words}: refused, {r.get('error')}")
        if r.get('ok'):
            if d['kind'] == 'stopped':  # that was the trouble, so the lines need no fewer trains
                for i in d['lines']:
                    if m.get('caps', {}).get(str(i), {}).get('why') in ('station', 'junction'): m['caps'].pop(str(i))
            return
        m['parked'].pop(str(cmd['args']['vehicle']), None)
    if j.get('depot'): j['rest'] = tick + EFFECT * DAY; return  # known and reported
    j['rest'] = tick + REST * DAY; w.log(f"jam: {j['place']} is still stuck at {tuple(j['tile'])} and I know no more safe steps. Somebody has to look at it.")


def resting(state, v, tick, V): return {'line': line_of(state, v)['id'], 'since': tick, 'order': v['order'] if v['loading'] else None, 'stops': v['stops'], 'ids': sorted(V)}


def follow(m, V):
    """The game renews an engine when the train enters a depot, and the train then has a new number. Without this it would stand there for good.
    It is the one stopped in a depot with the same orders that was not there when we sent the old one, and that nobody else put aside."""
    import renewal
    theirs = set(renewal.load()['sent'])
    for k in ('parked', 'held'):
        for i in [i for i in m.get(k, {}) if int(i) not in V and m[k][i].get('stops')]:
            r = m[k][i]; known = {*m.get('parked', {}), *m.get('held', {}), *theirs}
            n = next((v['id'] for v in V.values() if v['stopped'] and v['in_depot'] and v['stops'] == r['stops'] and v['id'] not in r['ids'] and str(v['id']) not in known), None)
            if n is not None: del m[k][i]; m[k][str(n)] = r


def renewing():
    """Lines whose trains renewal.py or move.py is working on: they stop some in a depot themselves, so nobody else puts trains aside there."""
    import move, renewal
    return {i for j in renewal.load()['jobs'] for i in j['lines']} | {i for q in move.load()['moves'] if q['phase'] in ('parking', 'changing', 'undoing') for i in (q['old'], q['new'])}
def crew_of(line, V): return [v for v in V.values() if v['stops'] == line['stations'] and not v['stopped'] and not (v['to_depot'] and str(v['id']) in load().get('parked', {}))]


def way(plan):
    """Tiles a train drives from one end to the other. A diagonal piece is half a tile, so this can be a third less than the distance that is paid for."""
    out = plan.get('mainline', {}).get('lanes', {}).get('out')
    return sum(.5 if p[2] != p[3] else p[4] + 2 if p[4] else 1 for p in out) + 2 * plan['stations'][0]['length'] + 7 if out else plan['stats']['distance']


def supported(c, line, V):
    """How many trains the source fills: one more than it takes to carry what it makes, so that one is always loading.
    A single track carries one train at a time, so there it is one on the way and one that loads."""
    if not line['double']: return max(2, 2 * len(line.get('loops', [])) + 1)
    import economy
    if isinstance(line['src'], str): return max(2, len(crew_of(line, V)) - 1)  # a town: nobody knows what it can fill, so one fewer each time
    at = next((i for i in c.call('industries')['industries'] if i['id'] == line['src']), {'produces': []}); made = next((p[1] for p in at['produces'] if p[0] == line['cargo']), 0)
    if at.get('turns'):  # a factory works in batches: one month says nothing, its year does
        import world
        made = max(made, world.usual(at, line['cargo']))
    plan = json.loads((config.DATA / f"line_{line['id']}.json").read_text(encoding='utf-8')); tiles = way(plan)
    speed = {e['id']: e['speed'] for e in c.engines()}; mine = [v for v in V.values() if v['stops'] == line['stations']]
    if not mine: return 1
    # Engines that are no longer for sale are not in the list; they were slower than what is.
    made = plan.get('supply') or made
    each = sum(v['room'] * 365 / (2 * tiles / (economy.TILES_A_DAY * speed.get(v['engine'], min(speed.values(), default=60) or 60) * .9) + 8) for v in mine) / len(mine)
    return max(1, int(made * 12 * .75 / max(each, 1) + .999) + 1)


def inside(b, i):
    """Whether a train that was just stopped stands wholly in its depot."""
    b._wait(lambda: (v := b._vehicle(i)) and v['stopped']); return bool((b._vehicle(i) or {}).get('in_depot'))


def trim(c, m, V, state, tick):
    """Bring a line back to the number of trains its cargo supports: all that wait in the depot at once, others when they stand in the station and one waits behind them."""
    busy = renewing()
    for n, cap in m.get('caps', {}).items():
        keep = cap['keep']
        if int(n) in busy: continue
        line = next((q for q in state['lines'] if str(q['id']) == n), None)
        if line is None: continue
        mine = crew_of(line, V); over = len(mine) - keep; still = [v for v in mine if m['trains'][str(v['id'])]['still']]
        if over <= 0: continue
        depots = {tuple(s['depot']) for s in json.loads((config.DATA / f'line_{n}.json').read_text(encoding='utf-8'))['stations']}
        go = [('start_stop', v) for v in sorted(still, key=lambda v: v['load']) if tuple(v['tile']) in depots and (not v['load'] or cap['why'] != 'queue')][:over]; loaders = [v for v in mine if v['loading'] and v['last_station'] == line['stations'][0]]
        if not go and (len(loaders) >= 2 and still or cap['why'] != 'queue' and loaders): go = [('to_depot', min(loaders, key=lambda v: v['load']))]
        if cap['why'] == 'no taker' and not go: go = [('to_depot', v) for v in mine if not v['to_depot'] and not v['in_depot']][:2]
        b, done = crew(c), []
        for name, v in go:
            if name == 'start_stop' and not next((u['speed'] == 0 and not u['stopped'] and u['tile'] == v['tile'] for u in b.c.vehicles() if u['id'] == v['id']), False): continue
            if not c.cmd(name, {'vehicle': v['id']}, test=True).get('ok') or name == 'to_depot' and not routes.fit(c, v): continue
            m['parked'][str(v['id'])] = resting(state, v, tick, V) | ({'why': 'no taker'} if cap['why'] == 'no taker' else {}); save(m)
            if not b._post({'name': name, 'args': {'vehicle': v['id']}}).get('ok'): m['parked'].pop(str(v['id'])); continue
            if name == 'start_stop' and not inside(b, v['id']): b._start(v['id']); m['parked'].pop(str(v['id'])); continue  # it was half out already, and would block the way for all
            done.append(v['id'])
        workless.rested(m, line, len(done))
        if done: w.log('jam:', f"train{'s' * (len(done) > 1)} {', '.join(map(str, done))} rest in the depot:", f"there is no work for them at {line['a']}" if cap['why'] in ('queue', 'stalled') else f"{line['b']} does not take their cargo" if cap['why'] == 'no taker' else f"the way to {line['b']} is too busy")


def may(p, tick): return tick >= p.get('again', 0)


def wake(c, m, i, v, tick, wish=None):
    """Start a resting train when there is a way on from its depot. Otherwise it stays, is looked at again later and is reported once a year."""
    p = m['parked'].pop(i); save(m)
    if routes.wake(c, crew(c), v, wish): return True
    p['again'] = tick + RETRY * DAY; m['parked'][i] = p
    if tick - p.get('said', -10 ** 9) >= 365 * DAY: p['said'] = tick; w.log(f"jam: train {i} rests in the depot at {tuple(v['tile'])} and cannot reach any station of its line from there, so it stays")
    save(m); return False


def strand(v, line, tick):
    """For renewal.py: this train lies in a depot without a way on; from now on it is looked after here."""
    m = load(); m.setdefault('parked', {})[str(v['id'])] = {'line': line, 'since': tick, 'order': None, 'stops': v['stops'], 'ids': [v['id']], 'why': 'astray'}; save(m)


def release(c, m, V, state, tick):
    """Bring back trains that rest because they were slow or lost, and forget who drives again. The others are in the hands of workless.py. state: with all lines."""
    busy = renewing()
    for i in [i for i in m['parked'] if int(i) in V and V[int(i)]['stopped'] and not V[int(i)]['in_depot']]:
        del m['parked'][i]; save(m); crew(c)._start(int(i)); w.log(f'jam: train {i} was put to rest half out of its depot and stands in the way, so it drives again'); return
    for i, p in list(m['parked'].items()):
        if p.get('why') == 'slow' and p['line'] in busy and int(i) in V and V[int(i)]['stopped'] and V[int(i)]['in_depot']:
            if not may(p, tick): continue
            if wake(c, m, i, V[int(i)], tick): w.log(f'jam: train {i} drives again to get its better engine'); return
            continue
        if p.get('why') == 'slow' and int(i) in V and V[int(i)]['stopped']: continue  # until somebody gives it another line or engine
        if p.get('why') == 'astray' and int(i) in V and V[int(i)]['stopped'] and V[int(i)]['in_depot']:
            import renewal
            if renewal.worn(V[int(i)]) and tick - p['since'] < 365 * DAY or not may(p, tick): continue  # renewal.py sells it
            if wake(c, m, i, V[int(i)], tick): w.log(f'jam: train {i} knows the way again and drives on'); return
            continue
        v, line = V.get(int(i)), next((q for q in state['lines'] if q['id'] == p['line']), None)
        if v is None or line is None: del m['parked'][i]; continue
        if not v['stopped']:
            if not v['to_depot'] and tick - p['since'] > 5 * DAY: del m['parked'][i]  # somebody started it
    for n in [n for n in m.get('caps', {}) if not any(str(p['line']) == n for p in m['parked'].values())]:
        line = next((q for q in state['lines'] if str(q['id']) == n), None)
        if line is None or (len(crew_of(line, V)) <= m['caps'][n]['keep'] and not any(line['id'] in j['lines'] and not j['cleared'] for j in m['jams'])): del m['caps'][n]


# -- spacing: a whole line in one bunch, or behind one slow engine, looks busy and carries little ------
def speeds(c, m, V):
    """Top speed by engine, also of engines that are no longer for sale."""
    known = m.setdefault('speeds', {})
    if any(str(v['engine']) not in known for v in V.values()): known.update({str(e['id']): e['speed'] for e in c.call('engines', all=True)['engines'] if not e.get('wagon')})
    return known


def around(line, v, ends):
    """Where a train is on its round, from 0 (leaves the source) over .5 (the other end) to 1."""
    a, z = (ends[n] for n in line['stations']); far = lambda t: abs(v['tile'][0] - t[0]) + abs(v['tile'][1] - t[1]); x = far(a) / max(1, far(a) + far(z))
    return 1 - x / 2 if v['order'] == 0 and not (v['loading'] and v['last_station'] == line['stations'][0]) else x / 2


def widest(places):
    p = sorted(places); return max([b - a for a, b in zip(p, p[1:])] + [1 - p[-1] + p[0]]) if p else 1


def spacing(c, m, V, state, tick):
    """Notice bunches and slow engines, a few looks long."""
    lines = [q for q in state['lines'] if q['state'] == 'running' and q['double'] and q.get('stations')]; top = speeds(c, m, V); stations = None
    for q in lines:
        mine = [v for v in V.values() if v['stops'] == q['stations'] and (not v['stopped'] or str(v['id']) in m.get('held', {}))]; b = m.setdefault('spacing', {}).setdefault(str(q['id']), {'seen': [], 'on': 0, 'last': 0, 'slow': {}})
        if len(mine) < 4 or any(str(v['engine']) not in top for v in mine): b.update(seen=[], on=0, slow={}); continue
        stations = stations or {s['id']: s for s in c.stations()}
        if any(n not in stations for n in q['stations']): continue
        ends = {n: stations[n]['tile'] for n in q['stations']}; at = {v['id']: around(q, v, ends) for v in mine}; hole = widest(at.values())
        waits = next((g[1] for g in stations[q['stations'][0]]['cargo'] if g[0] == q['cargo']), 0); room = sum(v['room'] for v in mine) / len(mine)
        # Without cargo that waits a bunch at the source is a queue, and the number of trains is the trouble. A small source never has two loads waiting:
        # there half a load is enough when no train stands at it.
        empty = not any(v['loading'] and v['last_station'] == q['stations'][0] for v in mine); b['seen'] = [*b['seen'], hole >= BUNCH and waits >= room * (.5 if empty else 2)][-SAMPLES:]
        if not HOLD: b.update(on=0)  # what an older version held back leaves by itself, see gaps()
        elif not b['on'] and sum(b['seen']) >= (HURRY if tick - m.get('urgent', {}).get(str(q['id']), -10 ** 9) < 60 * DAY else OFTEN):
            b['on'] = tick; w.log(f"jam: the {len(mine)} trains of {q['a']} - {q['b']} run in one bunch, {hole:.0%} of the round is empty and {waits} waits at {q['a']}. They leave one by one now.")
        elif b['on'] and hole <= max(SPREAD, 1.6 / len(mine)):  # four trains are never closer than a quarter of the round
            b.update(on=0, seen=[]); w.log(f"jam: the trains of {q['a']} - {q['b']} are spread again")
        fast = sorted(top[str(v['engine'])] for v in mine)[len(mine) // 2]
        for v in mine:
            i, own = str(v['id']), top[str(v['engine'])]
            if own > .75 * fast: b['slow'].pop(i, None); continue
            behind = [u for u in mine if top[str(u['engine'])] > 1.3 * own and not u['loading'] and not u['stopped'] and 0 < (at[v['id']] - at[u['id']]) % 1 < .15 and u['speed'] < 1.15 * own]
            if v['loading'] or v['stopped']: continue
            b['slow'][i] = [*b['slow'].get(i, []), len(behind) >= 2][-SAMPLES:]


def slow_ones(c, m, V, state, tick):
    """An engine that much faster ones queue behind goes to rest as soon as it is empty."""
    busy = renewing()
    for n, b in m.get('spacing', {}).items():
        q = next((q for q in state['lines'] if str(q['id']) == n), None)
        if int(n) in busy: continue
        for i, seen in list(b['slow'].items()):
            v = V.get(int(i))
            if q is None or v is None or v['stops'] != q['stations']: del b['slow'][i]; continue
            if sum(seen) < HELD_UP or v['load'] or v['order'] or v['to_depot'] or v['stopped'] or len(crew_of(q, V)) < 3: continue
            if not c.cmd('to_depot', {'vehicle': v['id']}, test=True).get('ok') or not routes.fit(c, v): continue  # not into the depot of another line
            m['parked'][i] = resting(state, v, tick, V) | {'why': 'slow'}; save(m)
            if crew(c)._post({'name': 'to_depot', 'args': {'vehicle': v['id']}}).get('ok'):
                del b['slow'][i]; w.log(f"jam: train {i} on {q['a']} - {q['b']} is much slower than the trains behind it and goes to rest. A faster engine would do its work.")
            else: del m['parked'][i]


def gaps(c, m, V, state, tick):
    """While a line runs in a bunch, a loaded train waits in the depot beside the source until the one before it is far enough away.
    That is a little less than an equal share of the round: with too much, every round takes longer and the line carries less than the bunch did."""
    held, busy = m.setdefault('held', {}), renewing()
    for i in [i for i, h in held.items() if int(i) not in V or not V[int(i)]['stopped'] and not V[int(i)]['to_depot'] and tick - h['since'] > 5 * DAY]: del held[i]
    for q in state['lines']:
        b = m.get('spacing', {}).get(str(q['id'])); own = [i for i, h in held.items() if h['line'] == q['id']]
        if not b or not (b['on'] or own): continue
        mine = [v for v in V.values() if v['stops'] == q['stations'] and (not v['stopped'] or str(v['id']) in held)]
        gap = .8 * trip(q, [m['speeds'].get(str(v['engine']), 60) for v in mine]) * DAY / max(1, len(mine)); far = tick - b['last']; crw = crew(c)
        ready = sorted((i for i in own if V[int(i)]['stopped'] and V[int(i)]['in_depot']), key=lambda i: held[i]['since'])
        if ready and far >= gap:
            i = ready[0]; v = V[int(i)]; del held[i]; b['last'] = far = tick; save(m)
            crw._post({'name': 'skip_to', 'args': {'vehicle': int(i), 'position': v['orders'] - 1}}); crw._start(int(i)); far = 0; b['gone'] = {**b.get('gone', {}), i: tick}
        if not b['on'] or q['id'] in busy: continue
        depot = json.loads((config.DATA / f"line_{q['id']}.json").read_text(encoding='utf-8'))['stations'][0]['depot']; gone = b['gone'] = {i: t for i, t in b.get('gone', {}).items() if int(i) in V and V[int(i)]['order']}
        for v in mine:
            i = str(v['id']); full = v['loading'] and v['last_station'] == q['stations'][0] and v['load'] >= v['room']
            leaves = v['order'] == 1 and v['orders'] == 3 and not v['loading'] and abs(v['tile'][0] - depot[0]) + abs(v['tile'][1] - depot[1]) <= 9
            if i in held or i in gone or v['stopped'] or not (full or leaves): continue
            if far >= gap and not ready: b['last'] = tick; gone[i] = tick; far = 0; continue
            if not c.cmd('to_depot', {'vehicle': v['id']}, test=True).get('ok') or not routes.fit(c, v): continue  # not into the depot of another line
            held[i] = {'line': q['id'], 'since': tick, 'stops': v['stops'], 'ids': sorted(V)}; save(m)
            if not crw._post({'name': 'to_depot', 'args': {'vehicle': v['id']}}).get('ok'): del held[i]


def trip(line, fast):
    """Days for a round at the speed most trains have."""
    import economy
    tiles = way(json.loads((config.DATA / f"line_{line['id']}.json").read_text(encoding='utf-8')))
    return 2 * tiles * 1.15 / (economy.TILES_A_DAY * sorted(fast)[len(fast) // 2] * .85) + 10


# -- the loop ---------------------------------------------------------------
def closed(m, state):
    """The open jams, and an entry of kind 'rest' for every other line that must not get more trains."""
    out = [j for j in m['jams'] if not j['cleared']]; known = {i for j in out for i in j['lines']}
    for q in state['lines']:
        a = advice(q['id'], m, q)
        if q['id'] not in known and not a['add_trains']: out.append({'kind': 'rest', 'line': q['id'], 'lines': [q['id']], 'place': f"{q['a']} - {q['b']}", 'why': a['why']})
    return out


def step(c, state):
    """One look, and at most one step. Returns closed()."""
    if config.STOP.exists() or not state['lines']: return []
    s = c.status()
    if not s.get('in_game') or s.get('company') != config.COMPANY or s.get('paused') or (s.get('networking') and s.get('server_address') != config.SERVER): return []
    m, tick = memory(s), s['tick']
    every = state; state = {**state, 'lines': [q for q in state['lines'] if q['state'] not in ('moving', 'moved', 'parked', 'ending')]}  # move.py and faults.py look after those
    if 0 <= tick - m['tick'] < LOOK * DAY:
        if m.get('held') or any(b['on'] for b in m.get('spacing', {}).values()):  # trains leave between two looks
            V = {v['id']: v for v in c.vehicles() if v['primary']}; follow(m, V)
            try: gaps(c, m, V, state, tick)
            finally: save(m)
        return closed(m, state)
    trains = [v for v in c.vehicles() if v['primary']]; V = {v['id']: v for v in trains}
    follow(m, V); remember(m, tick, trains); m['tick'] = tick
    for i in list(m.get('astray', {})):  # a train that knows its way for a season starts with a clean sheet
        if int(i) in V and V[int(i)]['lost']: m['astray'][i]['last'] = tick
        elif int(i) not in V or tick - m['astray'][i].get('last', 0) > 90 * DAY: del m['astray'][i]
    try: spacing(c, m, V, state, tick); slow_ones(c, m, V, state, tick); gaps(c, m, V, state, tick)
    finally: save(m)
    m['queues'] = {n: m.get('queues', {}).get(n, tick) for n, g in idle(m, V, state).items() if len(g) >= 3}
    for q in state['lines']:  # nobody takes the cargo of this line, and that could not be helped: its trains only fill the track
        gone, cap = bool(q.get('trouble') and q.get('refused')), m.get('caps', {}).get(str(q['id']))
        if gone and (not cap or cap['why'] != 'no taker'): m.setdefault('caps', {})[str(q['id'])] = {'keep': 0, 'since': tick, 'why': 'no taker'}
        elif not gone and cap and cap['why'] == 'no taker': del m['caps'][str(q['id'])]
    waiting = [int(i) for i, r in m['trains'].items() if r['still'] and tick - r['since'] >= STUCK * DAY]
    lost = any(r['lost'] and tick - r['lost'] >= STUCK * DAY for r in m['trains'].values()); active = [j for j in m['jams'] if not j['cleared']]
    found, rows, stations = [], {}, c.stations(); workless.watch(m, state, trains, stations, tick)
    if waiting or lost or active or m['parked'] or m.get('caps') or any(tick - t >= QUEUE * DAY for t in m['queues'].values()):
        if waiting:
            try: rows = {r['id']: r for k in range(0, len(waiting), 256) for r in c.call('traffic', list=waiting[k:k + 256])['traffic']}
            except BridgeError as e:
                if 'unknown op' not in str(e): raise
                if not m.get('old client'): m['old client'] = True; w.log('jam: the bot client is too old to see why trains wait: build it again')
        found = diagnose(m, tick, V, rows, stations, state)
        # Believe it only when the look before saw it too: the game moves on between two questions.
        before, m['seen'] = m.get('seen', []), [{k: d[k] for k in ('lines', 'tile', 'kind')} for d in found]; found = [d for d in found if any(same(q, d) and q['kind'] == d['kind'] for q in before)]
        # The queue behind a jam needs time to drain; it is not a jam of its own.
        behind = lambda d: d['kind'] in ('station', 'junction') and any(j['kind'] not in ('station', 'junction', 'queue') and set(j['lines']) & set(d['lines']) and tick - j['last'] < QUEUE * DAY for j in [*m['jams'], *({**x, 'last': tick} for x in found)])
        found = [d for d in found if not behind(d)]
        for d in found:  # what queues up behind another trouble starts to count when that is over
            if d['kind'] not in ('queue', 'station'): m['queues'].update({n: tick for q in state['lines'] if q['id'] in d['lines'] for n in map(str, q.get('stations', ())) if n in m['queues']})
        note(m, found, tick, state)
        try:
            for d in found:
                j = next(j for j in m['jams'] if same(j, d) and not j['cleared'])
                if d['kind'] == 'broken' and 'repair' in j['tried'] and not seeking(d, V):
                    if tick >= j['rest'] and stray(c, m, j, d, V, tick): break
                    continue
                if (tick >= j['rest'] or seeking(d, V)) and tick - j['acted'] >= EFFECT * DAY: act(c, m, j, d, V, rows, state, tick); break
            else:
                if m.get('caps') and tick - m.get('trimmed', 0) >= EFFECT * DAY: m['trimmed'] = tick; trim(c, m, V, state, tick)
                if m['parked'] or m.get('caps'): release(c, m, V, every, tick)
        finally: save(m)
    if not config.STOP.exists():
        try: workless.step(c, m, V, every, stations, tick)
        finally: save(m)
    return closed(m, state)


def note(m, found, tick, state):
    """Keep the list of jams: new ones, ones that come back, ones that are over."""
    for d in found:  # back within two seasons is the same jam that was not solved yet, not a new one
        if not any(same(j, d) and not j['cleared'] for j in m['jams']):
            j = next((j for j in reversed(m['jams']) if same(j, d) and j['kind'] == d['kind'] and tick - j['last'] < SOON * DAY), None)
            if j: j.update(cleared=False, again=j.get('again', 0) + 1, tried=[] if d['kind'] == 'stalled' else j['tried']); j.get('depot') or w.log(f"jam: {j['place']} is stuck again")
    for d in found:
        old = [j for j in m['jams'] if same(j, d) and tick - j['last'] < AGAIN * DAY]; j = next((j for j in old if not j['cleared']), None)
        if j is None:
            if d['kind'] == 'stopped' and old: tried = [t for t in old[-1]['tried'] if t == f"start_stop {d['root']}"]  # whoever stops it again means it
            else: tried = []
            j = {'line': d['line'], 'lines': d['lines'], 'place': d['place'], 'tile': d['tile'], 'kind': d['kind'], 'first': tick, 'acted': -10 ** 9, 'rest': 0, 'tried': tried, 'count': sum((j['kind'] in ACCIDENTS) == (d['kind'] in ACCIDENTS) for j in old) + 1, 'cleared': False}; m['jams'].append(j)
            line = next((q for q in state['lines'] if q['id'] == d['line']), None); fix = lasting(d, line)
            w.log(f"jam: {CAUSES[d['kind']]} at {tuple(d['tile'])}, {d['place']}. Trains {d['trains'][:8]} " + (f"stand for up to {d['days']} days." if d['kind'] != 'broken' else 'are lost.')
                  + (f" This is number {j['count']} here; the lasting fix is {FIXES[fix]}." if j['count'] > 1 and fix != 'look' else ''))
        j.update(kind=d['kind'], last=tick, trains=d['trains'], lines=sorted({*j['lines'], *d['lines']}))
    for j in m['jams']:
        if not j['cleared'] and tick - j['last'] >= CALM * DAY: j['cleared'] = True; j.get('depot') and j.get('again') or w.log(f"jam: traffic flows again at {j['place']}")
    m['jams'] = [j for j in m['jams'] if not j['cleared'] or tick - j['last'] < AGAIN * DAY][-200:]


def advice(line_id, m=None, line=None):
    """May the growth loop add trains to this line, and which fix comes first?"""
    m = load() if m is None else m; rows = [j for j in m.get('jams', []) if line_id in j['lines']]
    active = [j for j in rows if not j['cleared']]; resting = sum(p['line'] == line_id and p.get('why') != 'slow' for p in m.get('parked', {}).values())
    recent = [j for j in rows if m['tick'] - j['last'] < 365 * DAY and j['kind'] not in ACCIDENTS]
    out = {'add_trains': not (active or resting or recent), 'why': '', 'fix': None, 'priority': 0, 'spare': sorted(int(i) for i, p in m.get('parked', {}).items() if p['line'] == line_id)}
    if m.get('spacing', {}).get(str(line_id), {}).get('on'): out.update(add_trains=False, why='its trains run in one bunch and are being spread', priority=1); return out
    if not rows and not resting: return out
    j = max(active or rows, key=lambda j: (j['count'], j['last']), default=None)
    if j: out['why'] = f"{CAUSES[j['kind']]} at {j['place']}, {j['count']} time{'s' * (j['count'] > 1)}"
    if resting: out['why'] += f"{'; ' * bool(j)}{resting} trains rest in the depot because there is too little work"
    if j and (j['count'] > 1 or active): out['fix'] = lasting(j, line)
    out['priority'] = 3 if active and j['count'] > 1 else 2 if active or (j and j['count'] > 1 and recent) else 1 if recent or resting else 0
    return out


def fixes(state):
    """[(line, advice)] for lines that need a lasting fix, most urgent first."""
    m = load(); rows = [(q, advice(q['id'], m, q)) for q in state['lines']]
    return sorted(((q, a) for q, a in rows if a['fix']), key=lambda r: -r[1]['priority'])
