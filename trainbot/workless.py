"""Trains without work: who they are, whether they are needed again, on which line, or that they are sold. jams.py calls this at every look.

  queued(line, trains, stations)   Do trains already wait here for a load? '' or why. Everybody who buys or lengthens trains asks this first
                                   (strategy.py, ratings.py, renewal.py), so nobody buys for a line where jams.py then finds a train too many
  short(line, trains, stations)    Does its cargo need a train more, whatever paper says? '' or why. The same limits as for a sale in renewal.py
  step(...)                        finds trains the bot left in a depot, also when the notes have lost them; puts them to work or sells them

One train that waits for a load is good: it raises the rating. What counts is how many wait on average over some weeks.
A train that somebody else stopped is never touched. Where it is not certain who did it, it stays and the log says so once.
"""
import json
import types
from world import runs

import config, routes
import lines_base as w
from builder import Halt

DAY = 74
GOOD = 75          # percent: with a lower rating at a station of the line no train is one too many (renewal.py)
SEEN, KEEP = 30, 45  # days a line must have been watched; days an average looks back
MANY = 1.5         # so many trains waiting on average: one of them is too many
SHORT, SELL = 30, 90  # days in the depot before a train may go to another line, and before it is sold
WAIT = 20          # days between two trains that go back to one line, or a round trip when that is longer: the first must show what it does
GONE = 365         # days nobody has taken the cargo of a line before its trains get other work; until then they wait, for a town may take it again
SLIP = 5           # points the rating may lose after trains were put to rest


# -- the shared questions -----------------------------------------------------
def ends(q):
    """Stations where its trains wait for a full load."""
    return q['stations'][:1] if not isinstance(q['src'], str) else [i for i in q['stations'] if i in q.get('waits', [])]


def goods(q, stations):
    """(units that wait, rating) at each station where the line loads."""
    ids = q['stations'][:1 + isinstance(q['src'], str)]
    return [(g[1], g[2]) for s in stations if s['id'] in ids for g in s.get('cargo', ()) if g[0] == q['cargo']]


def waiting(sid, cargo_lines, trains, heap):
    """Trains that stand at this station, or on their way in, and only wait for cargo. cargo_lines: the station lists of all lines that load it here."""
    out = []
    for v in trains:
        if not any(runs(v, q) if isinstance(q, dict) else v['stops'] == q for q in cargo_lines) or v['stopped'] or v['crashed'] or v.get('load', 0) >= v.get('room', 0): continue
        if v['loading']: here = v['last_station'] == sid
        else: here = v['speed'] == 0 and not v.get('load') and v.get('order') == 0 and v['stops'][0] == sid
        if here and heap < 2 * v['room']: out.append(v['id'])
    return out


def watch(m, state, trains, stations, tick):
    """Keep the average number of waiting trains at every station, for queued(). Called by jams.step."""
    old, now = m.get('waits', {}), {}
    for q in state['lines']:
        if q['state'] != 'running' or not q.get('stations'): continue
        for sid in ends(q):
            if str(sid) in now: continue
            rows = goods(q, [s for s in stations if s['id'] == sid]); heap = max((n for n, _ in rows), default=0); rate = min((r for _, r in rows), default=None)
            n = len(waiting(sid, [o for o in state['lines'] if o.get('stations') and o['stations'][0] == sid and o['cargo'] == q['cargo'] or o is q], trains, heap))
            p = old.get(str(sid)); days = (tick - p['tick']) / DAY if p else 0
            if p and 0 <= days < KEEP: part = min(1, days / min(KEEP, max(days, (tick - p['since']) / DAY + 1))); now[str(sid)] = {'mean': p['mean'] + part * (n - p['mean']), 'since': p['since'], 'tick': tick}
            else: part, now[str(sid)] = 1, {'mean': n, 'since': tick, 'tick': tick}
            if rate is not None: was = (p or {}).get('rating'); now[str(sid)]['rating'] = rate if was is None else was + part * (rate - was)
    m['waits'] = now


def mean(q, m, least=SEEN):
    """Average number of trains that wait for a load, or None when the line was not watched long enough."""
    rows = [r for i in ends(q) if (r := m.get('waits', {}).get(str(i))) and r['tick'] - r['since'] >= least * DAY]
    return min(r['mean'] for r in rows) if rows else None


def low(q, m):
    """The rating is low on average. That of one moment says little: it jumps up each time a train has just loaded."""
    return any((m.get('waits', {}).get(str(i)) or {}).get('rating', 100) < GOOD for i in ends(q))


def queued(q, trains, stations, m=None):
    import jams
    m = jams.load() if m is None else m
    if n := sum(p['line'] == q['id'] and p.get('why') not in ('slow', 'astray', 'moved') for p in m.get('parked', {}).values()): return f'{n} of its trains rest in a depot'
    heap = max((n for n, _ in goods(q, stations)), default=0); mine = [v for v in trains if runs(v, q) and not v['stopped']]
    if not mine or not q.get('stations') or heap >= 2 * max(v.get('room', 0) for v in mine): return ''
    if (n := mean(q, m)) is not None and n >= MANY: return f'{n:.1f} trains wait there for a load on average'
    first = lambda v: v.get('loading', False) and v['last_station'] == q['stations'][0]
    if sum(map(first, mine)) >= 2 and any(v.get('speed') == 0 and not (v.get('loading') or v.get('load') or v.get('order')) for v in mine): return 'trains stand there behind each other for a load'
    return ''


def short(q, trains, stations):
    rows = goods(q, stations); mine = [v for v in trains if runs(v, q) and not v['stopped'] and not v['crashed']]
    if not rows: return 'nothing known about its cargo'
    if (heap := max(n for n, _ in rows)) >= max((v.get('room', 0) for v in mine), default=1): return f'{heap:,} waiting'
    if (low := min(r for _, r in rows)) < GOOD: return f'a rating of {low}%'
    return ''


def rested(m, q, k):
    """So many of the trains that waited are away now."""
    for i in ends(q):
        if r := m.get('waits', {}).get(str(i)): r['mean'] = max(0, r['mean'] - k)


def lets_go(q, m, there):
    """How many trains of a line in a queue can rest without anybody missing them: one always stays behind the one that loads."""
    n = mean(q, m); return max(0, there - 1) if n is None else max(0, int(n + .5) - 2)


# -- who put it there? ----------------------------------------------------------
def ours(ids):
    """Trains among these that our own last command stopped, by the log of commands. Every start and stop of the bot is in it."""
    f, how = config.DATA / f'build_log_{config.PORT}.jsonl', {}
    if not ids or not f.exists(): return set()
    last = None
    with f.open(encoding='utf-8') as rows:
        for row in rows:
            if '"vehicle"' not in row and '"reply' not in row: continue
            try: r = json.loads(row)
            except ValueError: continue
            if r['event'] == 'reply' and last and not r.get('ok'): how[last[0]] = last[1]  # it was refused, so nothing changed
            last = None
            if r['event'] != 'post': continue
            i = r['args'].get('vehicle')
            if i not in ids or r['name'] not in ('to_depot', 'start_stop', 'sell'): continue
            was = how.get(i, 'new'); last = i, was
            # A train that was just bought stands still: its first command starts it. to_depot twice takes the order back.
            how[i] = {'sell': 'new', 'to_depot': 'drives' if was == 'called' else 'called', 'start_stop': 'stopped' if was == 'drives' else 'drives'}[r['name']]
    return {i for i, h in how.items() if h in ('called', 'stopped')}


def find(m, V, state, tick):
    """Trains that stand stopped in a depot and are in nobody's notes."""
    import jams, move, renewal
    memory = renewal.load(); sent = {int(i) for i in memory['sent']}; busy = {i for j in memory['jobs'] for i in j['lines']} | move.busy(); known = jams.parked() | {int(i) for i in m['parked']} | sent
    lines = {tuple(q['stations']): q for q in state['lines'] if q.get('stations')}; seen = m.setdefault('stood', {}); done = {i for x in move.load()['moves'] for i, phase in ((x['old'], 'done'), (x['old'], 'closed'), (x['new'], 'undone')) if x['phase'] == phase}
    for i in [i for i in seen if int(i) not in V or not V[int(i)]['stopped']]: del seen[i]
    ask = []
    for i, v in V.items():
        q = lines.get(tuple(v['stops'])); q = next((o for o in state['lines'] if runs(v, o)), q) if q and q.get('mates') else q
        if not v['stopped'] or not v['in_depot'] or i in known or q is None or str(i) in seen or v['orders'] < 2: continue
        if q['id'] in busy or q.get('adding') or q.get('settle') or q['state'] in ('building', 'waiting', 'moving', 'closing', 'ending'): continue
        if q['state'] in ('moved', 'parked') and q['id'] in done: m['parked'][str(i)] = {'line': q['id'], 'since': tick, 'order': None, 'stops': v['stops'], 'ids': sorted(V), 'why': 'moved'}; continue
        if (p := m['trains'].get(str(i), {})) and p.get('drove'): seen[str(i)] = tick; w.log(f"jam: train {i} was stopped in the depot at {tuple(v['tile'])}, and not by me, so it stays there"); continue
        ask.append(i)
    mine = ours(set(ask))
    for i in ask:
        if i in mine: m['parked'][str(i)] = {'line': lines[tuple(V[i]['stops'])]['id'], 'since': tick, 'order': None, 'stops': V[i]['stops'], 'ids': sorted(V), 'why': 'found'}
        else: seen[str(i)] = tick; w.log(f"jam: train {i} stands stopped in the depot at {tuple(V[i]['tile'])}. I cannot tell whether I put it there, so it stays; start or sell it yourself.")
    for why, text in (('moved', 'their line was moved'), ('found', 'I put them there earlier')):
        if new := [i for i, p in m['parked'].items() if p.get('why') == why and p['since'] == tick]: w.log(f"jam: trains {', '.join(new)} stand in a depot without work, {text}: they get other work or are sold")


# -- other work -----------------------------------------------------------------
def suits(c, v, o, plan, state, V):
    """The train on line o that lends its orders to v, or None when v cannot work there: cargo, rails, length, speed, and the way from its depot."""
    import strategy
    mates = [u for u in V.values() if runs(u, o) and not u['stopped'] and not u['crashed'] and u['orders'] in (3, 4)]
    cars = [u for u in v.get('units', ()) if u[2]]; mine = config.DATA / f"line_{o['id']}.json"
    if not mates or not cars or any(u[1] != o['cargo'] for u in cars) or not mine.exists(): return None
    to = json.loads(mine.read_text(encoding='utf-8'))
    if plan is not None and plan.get('railtype') != to.get('railtype'): return None
    # Not longer than what drives there already: a waiting track before a junction may be shorter than the platforms.
    if v['length'] > min(16 * strategy.fits(o, to, state), max(u['length'] for u in mates)): return None
    fast = {e['id']: e['speed'] for e in c.call('engines', all=True)['engines']}; near = set(o['stations'])
    if fast.get(v['engine'], 0) < .8 * max(fast.get(u['engine'], 0) for u in V.values() if near & set(u['stops']) and not u['stopped']): return None  # it would hold up everybody
    return mates[0] if near <= routes.look(c).from_depot(tuple(v['tile'])) else None


def place(c, m, i, v, V, state, stations, tick, busy, say):
    """Give a resting train to the line that needs it most. True when it drives."""
    import accept, jams, strategy
    own = next((q for q in state['lines'] if q['id'] == m['parked'][i]['line']), None); f = own and config.DATA / f"line_{own['id']}.json"
    plan = json.loads(f.read_text(encoding='utf-8')) if f and f.exists() else None; rows = []
    for o in state['lines']:
        if o['state'] != 'running' or not o.get('stations') or o is own or o['id'] in busy or not (o['double'] or o.get('loops')) or o.get('trouble') or o.get('settle') or o.get('adding'): continue
        if v['load'] and accept.missing(types.SimpleNamespace(stations=stations), o): continue  # what it carries must be wanted there
        if not (why := wants(c, o, m, V, stations, tick)): continue
        crew = jams.crew_of(o, V)
        if len(crew) >= o.get('room', 99): continue
        if mate := suits(c, v, o, plan, state, V): rows.append((max((n for n, _ in goods(o, stations)), default=0) / max(1, v['room']) - min((r for _, r in goods(o, stations)), default=100) / 25, o['id'], o, mate, why))
    for _, _, o, mate, why in sorted(rows, key=lambda r: -r[0]):
        b = jams.crew(c)
        if not b._post({'name': 'share_orders', 'args': {'vehicle': v['id'], 'from': mate['id']}}).get('ok') or not b._wait(lambda: (u := b._vehicle(v['id'])) and runs(u, o)): continue
        m['parked'][i].update(line=o['id'], stops=o['stations'], since=tick, why='found'); jams.save(m); m.setdefault('released', {})[str(o['id'])] = tick
        if jams.wake(c, m, i, b._vehicle(v['id']), tick, 0 if not v['load'] else routes.unload(v)):
            o['trains'] = len(crew := jams.crew_of(o, V)) + 1; strategy.save(state)
            w.log(f"jam: train {i}, without work since {f"{own['b']} does not take its cargo" if own and own.get('shut') is not None and own.get('trouble') else 'its line has too little'}, works on {o['a']} - {o['b']} now: {why} there"); return True
        return False
    return False


def wants(c, q, m, V, stations, tick):
    """Why a line needs one train more now, or ''."""
    import jams
    ago = tick - m.get('released', {}).get(str(q['id']), -10 ** 9)
    if ago < WAIT * DAY: return ''
    if any(q['id'] in j['lines'] and not j['cleared'] for j in m['jams']): return ''
    if (cap := m.get('caps', {}).get(str(q['id']))) and cap['why'] not in ('queue', 'stalled') and (cap['why'] == 'no taker' or tick - cap['since'] < 365 * DAY): return ''  # the way is too busy, or nobody takes its cargo
    n = mean(q, m, 0); why = short(q, V.values(), stations); crew = jams.crew_of(q, V)
    if not why or n is not None and n >= MANY: return ''
    if len(crew) >= jams.supported(c, q, V):
        if not q['double']: return ''  # a hard limit: more trains could not pass each other
        # Trains enough on paper: they come in a bunch, and many more made that worse (eight instead of four: 65 instead of 70%). Unless a real
        # heap lies there, or the rating fell when the others went to rest. One more is what ratings.py would buy for a low rating.
        if len(crew) == jams.supported(c, q, V) and low(q, m) and n is not None and n < 1: return why
        if max((n for n, _ in goods(q, stations)), default=0) < 2 * max((v['room'] for v in crew), default=0) and len(crew) >= m.get('floors', {}).get(str(q['id']), 0): return ''
    if ago < 2 * 365 * DAY and ago < jams.trip(q, [m.get('speeds', {}).get(str(v['engine'])) or 100 for v in jams.crew_of(q, V)] or [100]) * DAY: return ''  # the last one must have made its round first
    if 'waiting' in why: return why
    # Without a heap one train more only helps when often nobody stands there to load.
    return why if n is not None and n < 1 or any(p['line'] == q['id'] and p.get('why') not in ('slow', 'astray') for p in m['parked'].values()) and (n is None or n < 1) else ''


# -- the loop ---------------------------------------------------------------------
def check(m, V, state, stations, tick):
    """Trains were put to rest and now the rating falls: that was one too many. The line keeps one more from now on."""
    for n, cap in m.get('caps', {}).items():
        q = next((q for q in state['lines'] if str(q['id']) == n and q.get('stations')), None)
        if q is None or cap['why'] not in ('queue', 'stalled') or 'rating' not in cap or tick - cap.get('looked', cap['since']) < SEEN * DAY: continue
        now = min((r for _, r in goods(q, stations)), default=cap['rating']); cap['looked'] = tick
        if now < cap['rating'] - SLIP and now < GOOD: cap['keep'] += 1; m.setdefault('floors', {})[n] = cap['keep']; w.log(f"jam: {q['a']} fell from {cap['rating']}% to {now}% since trains rest, so it keeps {cap['keep']} of them")


def step(c, m, V, state, stations, tick):
    """Trains without work. state: with all lines, also those that were moved."""
    import jams, move, strategy
    find(m, V, state, tick); check(m, V, state, stations, tick)
    busy = jams.renewing() | move.busy(); lines = {q['id']: q for q in state['lines']}; b, sold, room = None, {}, {}
    for i, p in sorted(m['parked'].items(), key=lambda r: (-V.get(int(r[0]), {}).get('load', 0), r[1]['since'])):  # those with a load first
        v, q = V.get(int(i)), lines.get(p['line'])
        if v is None or q is None or not v['stopped'] or not v['in_depot'] or q['id'] in busy: continue
        gone = q['state'] != 'running'; cap = m.get('caps', {}).get(str(q['id']), {}).get('why')
        lost = p.get('why') == 'astray'
        if lost and tick - p['since'] < 365 * DAY: continue  # jams.release starts it as soon as there is a way
        dead = cap == 'no taker'
        if dead:
            if tick - q.get('shut', tick) < GONE * DAY or tick < p.get('asked', 0): continue  # somebody may take the cargo again
            p['asked'] = tick + WAIT * DAY; p.setdefault('offered', tick)
            if place(c, m, i, v, V, state, stations, tick, busy, w.log): return
            # Other lines take one train at a time, so as long as one of them took any lately, the next may go there too. A load is never thrown away.
            if v['load'] or p['line'] != q['id'] or tick - p['offered'] < SELL * DAY or any(o['cargo'] == q['cargo'] and tick - m.get('released', {}).get(str(o['id']), -10 ** 9) < SELL * DAY for o in state['lines']): continue
        if not dead: p.pop('offered', None)
        if not gone and not dead and p.get('why') == 'no taker':  # somebody takes it again
            if jams.wake(c, m, i, v, tick, jams.next_stop(v) if v['load'] else None): w.log(f"jam: train {i} goes to work again on {q['a']} - {q['b']}"); return
            continue
        if not gone and not lost and p.get('why') != 'slow' and tick >= p.get('again', 0) and tick - p['since'] >= WAIT / 2 * DAY and (why := wants(c, q, m, V, stations, tick)):
            m.setdefault('released', {})[str(q['id'])] = tick
            if c_ := m.get('caps', {}).get(str(q['id'])): c_['keep'] = max(c_['keep'], len(jams.crew_of(q, V)) + 1)
            if jams.wake(c, m, i, v, tick, jams.next_stop(v) if v['load'] or v['order'] == p['order'] else None): w.log(f"jam: train {i} goes to work again on {q['a']} - {q['b']}: {why}"); return
            continue
        if tick - p['since'] < SHORT * DAY and p.get('why') not in ('moved', 'found'): continue
        if not dead and tick >= p.get('asked', 0):
            p['asked'] = tick + WAIT * DAY
            if place(c, m, i, v, V, state, stations, tick, busy, w.log): return
        if tick - p['since'] < SELL * DAY or not strategy.renews(state) or config.STOP.exists(): continue
        # The same rule as in renewal.py: nothing is sold while cargo waits or the rating is low.
        if not gone and not lost and not dead and ends(q) and mean(q, m) is None: continue  # one look says little: a month first
        if not gone and not lost and not dead and (short(q, V.values(), stations) or low(q, m) or len(jams.crew_of(q, V)) < 1): continue
        b = b or jams.crew(c); worth = v.get('value', 0)
        if dead and ((u := b._vehicle(v['id'])) is None or u['load'] or not runs(u, q)): continue  # it got other orders meanwhile
        if not b._post({'name': 'sell', 'args': {'vehicle': v['id']}}).get('ok'): p['since'] = tick; continue
        if not b._wait(lambda: b._vehicle(v['id']) is None): raise Halt('uncertain', 'a train was sold but is still there')
        del m['parked'][i]; jams.save(m); sold.setdefault(q['id'], []).append(i); room[q['id']] = room.get(q['id'], 0) + worth
    for n, ids in sold.items():
        q = lines[n]; w.log(f"jam: train{'s' * (len(ids) > 1)} {', '.join(ids)} of {q['a']} - {q['b']} {'are' if len(ids) > 1 else 'is'} sold for {room[n]:,}: " + ('that line was moved' if q['state'] != 'running' else 'nobody takes their cargo any more' if q.get('trouble') and q.get('refused') else 'the others carry all there is') + ' and no other line can use ' + ('them' if len(ids) > 1 else 'it'))
        if q['state'] == 'running': q['trains'] = len(jams.crew_of(q, V)); strategy.save(state)
