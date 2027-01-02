"""Longer platforms towards the line, for a station with something behind it: the points move outwards by up to four tiles. Used by longer.py.

The platforms take over the first tiles of the points, so no train may be near. First every train that calls there stops in a depot, as for other
rails (renewal.py); nothing is changed until all are in, and until then it can still be called off. The old depot stays. Because trains from
one of the two platforms may no longer reach it, a new one is built at the same place beside the new points, and the orders name that one.

If the game refuses the piece of station, the old points are laid again and the trains drive on. Once it is there only track and signals are
missing, and every later look goes on with that. Local tiles (u, v) as in stations.py.
"""
import json

import builder, config, jams, planner, routes, stations
import lines_base as w
from builder import Halt
from stations import B, F, THROAT, NoRoom

MOST = 4       # tiles in one go: the old depot must stay beside the new points
GATHER = 300   # days until all trains must be in, otherwise it is called off
CALL = 45      # days after which trains no longer wait for the depot in their orders


def bits(r): return {i for i in range(6) if r[6] >> i & 1} if r[0] >> 4 == planner.RAIL and r[6] >> 6 < 2 else set()


def plan(c, info, sid, rt, k, spread, kept=()):
    """Everything needed to move the points of this station k tiles outwards. NoRoom with the reason when that is not possible. Reads only."""
    if info.get('kind') or info.get('front'): raise NoRoom('it has a shape of its own')
    if not 0 < k <= MOST: raise NoRoom('too far for one time')
    place = stations.Place(info); land = stations.Land(c, place, 24); h = land[tuple(info['tile'])][8]; me = c.status()['company']; line = 'station_a'
    st = next(s for s in c.stations() if s['id'] == sid); old, new, have, facing = {}, {}, {}, {}
    for uv, a, b, _ in THROAT: old.setdefault(uv, set()).add(place.track(a, b)); new.setdefault((uv[0] + k, uv[1]), set()).add(place.track(a, b))
    lane = place.track(F, F); zone = [(u, v) for u in range(k + 7) for v in (0, 1)]
    for uv in zone:
        t = place.at(*uv); r = land[t]; have[uv] = bits(r)
        if r[3] & 31 != me or have[uv] != old.get(uv, {lane}) or r[7] or r[8] != h: raise NoRoom(f'the track at {t} is not two straight lanes on flat land')
        facing[uv] = [e for e in (F, B) if r[6] >> 6 == 1 and r[4] >> 4 & builder.SIGNAL_BIT[lane, (place.d + e) % 4]]
    new.setdefault((4, 1), set()).update(old[4, 1])  # the old depot stays in use
    depot = place.at(k + 4, 2)
    if not land.free(depot) or depot in kept:
        if k > 2: raise NoRoom(f'no room for a depot at {depot}')
        depot = None  # so near the points both platforms still reach the old one
        for t in (place.track(F, stations.R), place.track(stations.M, F)): new[k + 4, 1].discard(t)
    far = [place.at(k - 1, 0), place.at(k - 1, 1), tuple(st['tile']), (st['tile'][0] + st['w'] - 1, st['tile'][1] + st['h'] - 1), *map(tuple, st.get('feet', []))]
    if any(max(t[i] for t in far) - min(t[i] for t in far) >= spread for i in (0, 1)): raise NoRoom('larger than the server allows a station to spread')
    spot = depot or next((t for u in range(3, k + 9) for v in (3, -1, 4, -2, 5, -3) if land.free(t := place.at(u, v))), place.at(k + 4, 2))
    ask = c.cmd('station', {'tile': list(spot), 'railtype': rt, 'axis': info['axis'], 'platforms': 1, 'length': 1}, test=True)
    if 'authority' in (ask.get('error') or ''): raise NoRoom(ask['error'])
    track = lambda name, uv, t: {'name': name, 'args': {'tile': list(place.at(*uv)), 'track': t} | ({'railtype': rt} if name == 'track' else {}), 'line': line}
    signal = lambda uv, e: {'name': 'signal', 'args': {'tile': list(place.at(*uv)), 'track': lane}, 'facing': (place.d + e) % 4, 'line': line}
    cut = [(uv, t) for uv in zone if uv[0] < k + 5 for t in sorted(have[uv]) if uv[0] < k or t not in new[uv] or t == lane and facing[uv]]
    steps = {'depot': stations.levelling(land, {depot}, h)[0] + [{'name': 'depot', 'args': {'tile': list(depot), 'railtype': rt, 'dir': info['depot_dir']}, 'line': line}] if depot else [],
             'open': [track('remove_track', *q) for q in cut],
             'platforms': [{'name': 'station', 'line': line, 'args': {'tile': place.corner(range(k), (0, 1)), 'railtype': rt, 'axis': info['axis'], 'platforms': 2, 'length': k, 'join': sid}}],
             'points': [track('track', uv, t) for uv in zone if k <= uv[0] < k + 5 for t in sorted(new[uv]) if t not in have[uv] or (uv, t) in cut] + [signal((k + 5, 0), B), signal((k + 5, 1), F)],
             'undo': [track('track', *q) for q in cut] + [signal(uv, e) for uv in zone if uv[0] < k + 5 for e in facing[uv]]}
    steps = json.loads(json.dumps(steps, default=w.plain)); unit = stations.unit_prices(c, land, rt)
    after = info | {'tile': place.corner(range(-place.length, k), (0, 1)), 'length': place.length + k, 'depot': list(depot or info['depot']), 'front': k}
    known = [track('track', uv, t) for uv in zone for t in sorted(have[uv] | new.get(uv, set()))]
    return json.loads(json.dumps({'station': sid, 'k': k, 'railtype': rt, 'before': info, 'after': after, 'zone': [place.at(*uv) for uv in zone], 'known': known, **steps,
                                  'price': round(sum(stations.price(c, steps[n], unit) for n in ('depot', 'open', 'points')) + 2 * k * unit['station'] * 1.1)}, default=w.plain))


def whole(c, job):
    """What a train could not reach after the change: empty when all is well."""
    place = stations.Place(job['after']); land = stations.Land(c, place, 24); d = place.d; bad = []; e = job['after']['depot_dir']; x, y = job['after']['depot']
    gate = x + int(planner.DX[e]), y + int(planner.DY[e])
    for v in (0, 1):
        got = stations.reached(land, place.at(-1, v), d)
        if (place.at(6, 1), d, d) not in got: bad.append((v, 'line'))
        if (gate, d, (e + 2) % 4) not in got: bad.append((v, 'depot'))
    got = {t for t, _, _ in stations.reached(land, place.at(6, 0), (d + 2) % 4)}
    return bad + [(v, 'way in') for v in (0, 1) if place.at(-place.length, v) not in got]


def build(c, b, job):
    """Move the points now; no train may be near. Goes on where it was interrupted. True when done, False when the old points are back."""
    crew = stations.Crew(c, b.budget - b.spent, company=config.COMPANY, server=config.SERVER, live=True, dry_run=False, reserve=b.reserve, log_file=b.log_file, stop_file=config.STOP)
    crew.railtype = job['railtype']; crew.use({'steps': job['known']}); was = crew.spent
    def lay(name):
        nonlocal was
        try: r = crew.build({'steps': job[name]})
        finally: b.spent += crew.spent - was; was = crew.spent
        if r['status'] != 'done': raise Halt(r['status'], f"{name} at {job['before']['town']}: {r.get('reason')}", tile=r.get('avoid'))
    there = crew.exists(job['platforms'][0])
    if not there:
        near = {tuple(t) for t in job['zone']}
        if any(tuple(v['tile']) in near for v in c.vehicles()): raise Halt('waiting', 'a train is still near the points')
        if any(crew.reserved(s) for s in job['open'] if not crew.exists(s)): raise Halt('waiting', 'a train has claimed the points')
        try: lay('depot'); lay('open'); lay('platforms')
        except Halt as h:
            if h.status != 'failed' or crew.exists(job['platforms'][0]): raise
            w.log(h.reason); lay('undo'); return False
    lay('points')
    if bad := whole(c, job): raise Halt('uncertain', f"the new points at {job['before']['town']} do not lead everywhere: {bad}")
    return True


def trim(job):
    """The lanes in the plan files begin behind the points, so they lose the first tiles, and the numbers of the waiting tracks move along."""
    k, spot = job['k'], job['before']
    for f in [*config.DATA.glob('line_*.json'), *config.DATA.glob('mainline_*.json')]:
        d = json.loads(f.read_text(encoding='utf-8')); main = d.get('mainline') or d; at = [i for i, s in enumerate(d.get('stations', [])) if s['tile'] == spot['tile'] and s['exit'] == spot['exit']]
        if not at or 'lanes' not in main: continue
        for i in at:
            first, last = ('out', 'back') if i == 0 else ('back', 'out')
            main['lanes'][first] = main['lanes'][first][k:]; main['lanes'][last] = main['lanes'][last][:-k]
            for q in main.get('slots', []): q[first] = [n - k for n in q[first]]
        tmp = f.with_suffix('.tmp'); tmp.write_text(json.dumps(d), encoding='utf-8'); tmp.replace(f)


def work(c, b, job, memory, state):
    """One look at such a job, for renewal.py."""
    import renewal
    qs = [q for q in state['lines'] if q['id'] in job['lines']]; tick = c.status()['tick']; days = (tick - job['from']) // renewal.DAY; sent = memory['sent']
    trains = lambda: [(q, v) for q in qs for v in renewal._fleet(c, q)]; still = lambda v: v['stopped'] and v['in_depot']
    def drive():
        rest = {**jams.load().get('parked', {}), **jams.load().get('held', {})}; renewal._pass_by(b, qs, {q['id']: renewal._fleet(c, q) for q in qs})
        for q, v in trains():
            if still(v):
                if str(v['id']) in rest: sent.pop(str(v['id']), None)
                else: renewal._go(b, v['id'], memory)
            elif v['to_depot']: sent.setdefault(str(v['id']), {'line': q['id'], 'since': tick, 'stops': v['stops'], 'ids': []})  # it cannot be called back, only awaited
        renewal.save(memory)
    if not job.get('stage'):
        job['count'] = {str(q['id']): len(renewal._fleet(c, q)) for q in qs}
        for q in qs:
            if q['id'] in job.setdefault('halt', []): continue
            for v in renewal._fleet(c, q): renewal._post(b, 'order_depot', vehicle=v['id'], position=renewal.DEPOT_ORDER, stop=True)
            job['halt'].append(q['id']); renewal.save(memory)
        out = [(q, v) for q, v in trains() if not still(v)]
        if out:
            if days > GATHER:
                w.log(f"renewal: called off, {len(out)} trains did not come to a depot"); memory['refused'][str(job['lines'][0])] = tick; drive(); return 'given up'
            for q, v in out:  # an empty train that passes a depot goes in at once, and in the end every train goes to the nearest one with what it has
                if str(v['id']) not in sent and not v['to_depot'] and (days > CALL + 45 * v['loading'] or not v['load'] and not v['loading'] and renewal._passes_depot(v, renewal._plan(q))) and routes.fit(c, v): renewal._send(b, v, q['id'], memory, tick)
            return 'busy'
        job['stage'] = 'build'; renewal.save(memory)
    for part in job['fronts']:
        if part.get('done'): continue
        if not build(c, b, part): memory['refused'][str(job['lines'][0])] = tick; job['text'] += ' (refused)'; part['done'] = 'undone'; renewal.save(memory); continue
        for q in qs:  # the depot in the orders
            if q['stations'][0] != part['station'] or part['after']['depot'] == part['before']['depot']: continue
            for i in [v['id'] for v in renewal._fleet(c, q)]:
                v = b._vehicle(i)
                if v['shared'] in part.setdefault('ordered', []) or i in part['ordered']: continue
                at = renewal.DEPOT_ORDER; n = lambda: b._vehicle(i)['orders']; part.setdefault('orders', {}).setdefault(str(i), n()); usual = part['orders'][str(i)]; renewal.save(memory)
                if n() == usual:
                    renewal._post(b, 'order_service', vehicle=i, position=at, tile=part['after']['depot'])
                    if not b._wait(lambda: n() == usual + 1): raise Halt('uncertain', 'the new depot did not get into the orders')
                renewal._post(b, 'order_delete_depot', vehicle=i, position=at + 1)
                if not b._wait(lambda: n() == usual): raise Halt('uncertain', 'the old depot did not leave the orders')
                part['ordered'] += [i, v['shared']]; renewal.save(memory)
        routes._last.clear(); trim(part); stations.record(part); part['done'] = 'done'; n = stations.notes(); note = n.setdefault(str(part['station']), {})
        for key in ('land', 'shape', 'no_room'): note.pop(key, None)
        stations.keep(n); renewal.save(memory); w.log(f"{part['before']['town']}: platforms of {part['after']['length']} tiles instead of {part['before']['length']}, with the points moved outwards")
    drive(); w.log(f"longer platforms done after {days} days without trains there"); return 'done'
