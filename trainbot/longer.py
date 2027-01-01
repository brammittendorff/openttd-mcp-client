"""Longer platforms for the lines there are, so that they can run longer and fewer trains. A plug-in of the growth loop, see options.py.

The platforms of a line are dead ends: behind their last tile nothing drives. So the station simply grows there, by one joined piece of both
platforms. No train notices it, nothing is taken away, and a piece that is half paid for or refused leaves the station as it was. The land may be
levelled by one step; whatever anybody else has built there stays. Both ends of a line must have the new length before it counts, because a
train that sticks out over the points cannot leave again. The longer trains follow by themselves: renewal.py picks the best train for the platforms.

Where something stands behind the platforms they grow towards the line instead, see front.py. That stops the trains there for a while, so it is
done for few lines at a time, and only when longer trains earn it back or the money lies idle anyway.

Of a station with three platforms or more, one at the edge may be given up when only that one cannot grow: its track is cut, and no train comes there
any more. Fewer long platforms carry more than many short ones, for the shortest station sets the length of every train on all lines that end there.

Stations with a separate way in and out are as long as they can be when they are built, see stations.py.
"""
import json
import time

import builder, config, front, planner, renewal, stations
import lines_base as w
from builder import Halt
from options import Option
from stations import NoRoom

SMALL = .01   # part of the cash that a change without a calculated profit may cost, lost income included
ATONCE = 3    # jobs that keep the trains of a line in their depots
AGAIN = 180   # days before a line without room is looked at again
LATER = {}    # {line: tick of the last refusal}
SAID = set()  # reasons that are in the log already


def ends(state):
    """{station: (plan row, rail type)} of every station of our lines. A hook-up knows only its own first station."""
    out = {}
    for q in state['lines']:
        f = config.DATA / f"line_{q['id']}.json"
        if q['state'] != 'running' or not q.get('stations') or not f.exists(): continue
        plan = json.loads(f.read_text(encoding='utf-8'))
        for sid, info in zip(q['stations'], plan['stations'][:1 if q.get('hook') else 2]): out.setdefault(sid, (info, plan['railtype']))
    return out


def stretch(c, info, sid, longest, spread, kept=()):
    """(length, commands, row given up or None) for the longest platforms that fit behind this station. NoRoom with the reason when there is no room for one tile more."""
    try: best, why = _stretch(c, info, sid, longest, spread, kept), None
    except NoRoom as e: best, why = None, e
    rows = stations.Place(info).rows
    if info.get('kind') == 'ends' and len(rows) >= 3 and (not best or best[0] < longest):
        for v in (min(rows), max(rows)):
            try: n, steps = _stretch(c, info, sid, longest, spread, kept, v)
            except NoRoom: continue
            if n >= info['length'] + 2 and (not best or n >= best[0] + 2): best = n, steps, v  # a platform less for a single tile is no gain
    if not best: raise why
    return best if len(best) == 3 else (*best, None)


def _stretch(c, info, sid, longest, spread, kept=(), drop=None):
    if info.get('kind') == 'through': raise NoRoom('its trains leave at the far end')
    place = stations.Place(info); land = stations.Land(c, place, 15); here = land[tuple(info['tile'])]; st = next((s for s in c.stations() if s['id'] == sid), None)
    if not st or here[0] >> 4 != planner.STATION or here[2] != sid: raise NoRoom('our station is not there')
    rows = [v for v in place.rows if v != drop]; lo, hi, why = min(rows), max(rows), None; mine = lambda t: (r := land[t])[0] >> 4 == planner.STATION and r[2] == sid
    for n in range(longest, place.length, -1):
        try:
            new = [place.at(u, v) for u in range(-n, -place.length) for v in range(lo, hi + 1)]; todo = [t for t in new if not mine(t)]  # a piece from before an interruption counts
            for t in todo:
                if not land.free(t) or t in kept: raise NoRoom(f'{t} is not free')
            far = [*new, tuple(st['tile']), (st['tile'][0] + st['w'] - 1, st['tile'][1] + st['h'] - 1), *map(tuple, st.get('feet', []))]
            if any(max(t[k] for t in far) - min(t[k] for t in far) >= spread for k in (0, 1)): raise NoRoom('larger than the server allows a station to spread')
            steps = stations.levelling(land, set(todo), here[8])[0]
            if todo: steps.append({'name': 'station', 'line': 'station_a', 'args': {'tile': place.corner(range(-n, -place.length), range(lo, hi + 1)), 'railtype': info.get('railtype', 0), 'axis': info['axis'],
                                                                                   'platforms': hi - lo + 1, 'length': n - place.length, 'join': sid}})
            return n, json.loads(json.dumps(steps, default=w.plain))
        except NoRoom as e: why = why if n < longest and why else e
    raise why or NoRoom('the platforms have their full length already')


def leads(c, info, v):
    """The tile in front of platform v, and the tracks there that touch the platform."""
    place = stations.Place(info); t = place.at(0, v); r = c.tiles(*t, 1, 1)[0]
    return t, [k for k in {place.track(0, a) for a in (0, 1, 3)} if r[0] >> 4 == planner.RAIL and r[6] >> 6 < 2 and r[6] >> k & 1]


PATIENCE = 20  # seconds to wait for an empty platform


def give_up(c, b, info, v, wait=PATIENCE):
    """Cut the track to platform v while no train stands there. True when it is cut."""
    place = stations.Place(info); inside = {place.at(u, v) for u in range(-info['length'], 1)}; until = time.time() + wait
    there = lambda: any(tuple(q['tile']) in inside for q in c.vehicles())
    while True:
        t, cut = leads(c, info, v)
        if not cut: return True
        if not there():
            done = [k for k in cut if b._post({'name': 'remove_track', 'args': {'tile': list(t), 'track': k}}).get('ok')]
            b._wait(lambda: not set(done) & set(leads(c, info, v)[1]))
            if not leads(c, info, v)[1] and not there(): return True
            for k in done: b._post({'name': 'track', 'args': {'tile': list(t), 'railtype': b.railtype, 'track': k}})  # a train got in, or not all of it could go: open it again
            b._wait(lambda: set(cut) <= set(leads(c, info, v)[1]))
        if time.time() > until: return False
        time.sleep(1)


def further(c, world, state, info, sid, rt, most, spread, kept):
    """front.plan() for as many tiles as fit, or NoRoom. most: what is missing after the piece behind the platforms."""
    qs = [q for q in state['lines'] if sid in (q.get('stations') or ())]
    if any(q['state'] != 'running' or q['id'] in world.renewing or q.get('trouble') or q.get('settle') or q.get('loops') for q in qs): return NoRoom('a line there is not running normally')
    if any(v['stops'] not in [q['stations'] for q in qs] or v['orders'] != 3 for v in world.trains if sid in v['stops']): return NoRoom('other trains call there too')
    if 'job' in stations.notes().get(str(sid), {}): return NoRoom('it is being rebuilt')
    why = None
    for k in range(min(front.MOST, most), 0, -1):
        try: return front.plan(c, info, sid, rt, k, spread, kept)
        except NoRoom as e: why = why or e
    return why


def options(c, state, years=4):
    import strategy
    from world import World
    if not strategy.renews(state): return []
    world = World(c); memory = renewal.load(); at, longest, out, known, moved = ends(state), strategy.full_length(world), [], {}, {}; kept = strategy.reserved(world)
    spread = world.limits['station_spread']; waiting = sum(j['kind'] == 'front' for j in memory['jobs']) >= ATONCE; lines = renewal.look(c, world, state)
    for a in lines:
        q = a.q; now = a.room // 16
        if q['id'] in world.renewing or q.get('trouble') or now >= longest or any(s not in at for s in q['stations']) or world.status['tick'] - LATER.get(q['id'], -10 ** 9) < AGAIN * renewal.DAY: continue
        real = memory['real'].get(str(q['id']), .8); old = a.top(a.railtype, real); a.room = longest * 16; new = a.top(a.railtype, real)
        rich = strategy.swims(world)  # then they are made as long as they can be: a source that is served well grows, and the trains with it
        if not old or not new or new[0] <= old[0] and not (rich and a.made > 0): continue
        best = None
        for ahead in (False,) if waiting else (False, True):  # behind the platforms first; towards the line only when that gives more
            jobs, fronts, room, cost, why = [], [], longest, 0, None
            for sid in q['stations']:
                info, rt = at[sid]; n = info['length']
                if n >= longest: continue
                own = kept - set(map(tuple, stations.notes().get(str(sid), {}).get('land', ())))
                if sid not in known:
                    try:
                        m, steps, drop = stretch(c, info | {'railtype': rt}, sid, longest, spread, own)
                        known[sid] = m, steps, drop, stations.price(c, steps, stations.unit_prices(c, stations.Land(c, stations.Place(info), 15), rt))
                    except NoRoom as e: known[sid] = e
                if isinstance(known[sid], NoRoom): why = why or f"{info['town']}: {known[sid]}"
                else: n, steps, drop, p = known[sid]; jobs.append({'station': sid, 'length': n, 'steps': steps, 'railtype': rt, 'drop': drop}); cost += p
                if ahead and n < longest:
                    if sid not in moved: moved[sid] = further(c, world, state, info, sid, rt, longest - n, spread, own)
                    if isinstance(moved[sid], NoRoom): why = f"{why or info['town'] + ': one end stays short'}; {moved[sid]}"
                    else: fronts.append(moved[sid]); cost += moved[sid]['price']; n += moved[sid]['k']
                room = min(room, n)
            if room > now and (best is None or room > best[2]): best = jobs, fronts, room, cost
        if not best and waiting: continue  # towards the line was not looked at
        if not best:
            LATER[q['id']] = world.status['tick']
            text = f"longer platforms for {q['a']} - {q['b']}: no, {why or 'one end stays as short as it is'}"
            if text not in SAID: SAID.add(text); w.log(text)
            continue
        jobs, fronts, room, cost = best; a.room = room * 16; new = a.top(a.railtype, real)
        if not new or (gain := new[0] - old[0]) <= 0 and not rich: LATER[q['id']] = world.status['tick']; continue
        text = f"{q['a']} - {q['b']}: platforms of {room} tiles instead of {now}, best with {new[4]} x {new[1]['name']} and {new[3]} {new[2]['name']}"; data = {'lines': [q['id']], 'jobs': jobs}; must = rich
        if fronts:
            sids = {f['station'] for f in fronts}; there = [b for b in lines if sids & set(b.q['stations'])]
            idle = sum(max(0, b.net(*b.usual, memory['real'].get(str(b.q['id']), .8))) * (1.5 * b.days + 30) / 365 for b in there)  # until the last train is in
            must = rich and room >= now + 2 and cost + idle <= SMALL * world.money  # nobody stops trains for a single tile
            if not must and gain * years <= cost + idle: LATER[q['id']] = world.status['tick']; continue
            waiting = True  # one new one at a look
            data |= {'kind': 'front', 'lines': [b.q['id'] for b in there], 'todo': {}, 'fronts': fronts}; text += f"; the trains of {len(there)} lines wait meanwhile, which costs about {idle:,.0f}"
        out.append(Option('longer platforms', text, cost, max(0, gain), a.days, 'longer', data, must=must))
    return out


def do(c, option, state):
    from world import World
    world = World(c)
    if option.price * 1.25 + 2_000 > world.money - world.reserve: raise Halt('budget', 'not enough money above the reserve')
    b = stations.Crew(c, int(option.price * 1.25 + 2_000), company=config.COMPANY, server=config.SERVER, live=True, dry_run=False, reserve=int(world.reserve),
                      log_file=config.DATA / f'build_log_{config.PORT}.jsonl', stop_file=config.STOP)
    for job in option.data['jobs']:
        info, _ = ends(state)[job['station']]; place = stations.Place(info)
        if info['length'] >= job['length']: continue  # done for another line that ends here too
        b.railtype = job['railtype']; drop = job.get('drop'); rows = [v for v in place.rows if v != drop]
        if drop is not None:
            if not give_up(c, b, info, drop): raise Halt('slow', f"a platform at {info['town']} has to be empty first")
            w.log(f"{info['town']}: one of its {len(place.rows)} platforms cannot grow and is closed, so that the others can")
        r = b.build({'steps': job['steps']})
        if r['status'] != 'done':
            if r['status'] == 'failed': LATER.update({q: world.status['tick'] for q in option.data['lines']})  # the same plan would fail again next month
            raise Halt(r['status'], f"platforms at {info['town']}: {r.get('reason')}", tile=r.get('avoid'))
        after = info | {'length': job['length'], 'tile': [int(k) for k in place.corner(range(-job['length'], 0), range(min(rows), max(rows) + 1))]} | ({'rows': rows, 'platforms': len(rows)} if drop is not None else {})
        stations.record({'before': info, 'after': after}); n = stations.notes(); note = n.setdefault(str(job['station']), {})
        for k in ('land', 'shape', 'no_room'): note.pop(k, None)  # worked out for the old size
        stations.keep(n); w.log(f"{info['town']}: platforms of {job['length']} tiles instead of {info['length']}")
    if option.data.get('fronts'):  # behind the platforms is done; the rest is a job of its own, because it takes months
        for f in option.data['fronts']:  # the station may just have grown at its other end
            info = ends(state)[f['station']][0]; more = info['length'] - f['before']['length']; tile = stations.Place(info).corner(range(-info['length'], f['k']), (0, 1))
            f['before'] = info; f['after'] = f['after'] | {'length': f['after']['length'] + more, 'tile': [int(t) for t in tile]}
        renewal.do(c, Option(option.kind, option.text, sum(f['price'] for f in option.data['fronts']), option.gain, data={k: v for k, v in option.data.items() if k != 'jobs'}), state); return b.spent
    w.log(f'longer platforms done, spent {b.spent:,}'); return b.spent
