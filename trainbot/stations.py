"""Larger stations with a separate way in and out, built around a station that stays in use, one stage at a time. See docs/stations.md.

Local tiles (u, v): u counts from the first tile of the throat (0) towards the open line, platforms lie at u = -1 .. -length.
Row v = 0 is the lane that arrives, v = 1 the lane that departs. F = towards the line, B = away from it, R = to higher v, M = to lower v.

'through': trains arrive over row 0, a cross track at u = 0 leads to every platform, they leave at the far end, and a return
track around the station brings them back to the departing lane at u = 3. Arriving and departing trains never share a tile.
'ends':    the platforms are dead ends as before, only more of them: for places where the return track does not fit.
"""
import json, math, time
from collections import Counter
import builder, config, planner
import lines, lines_base as w
from builder import Halt

F, R, B, M = 0, 1, 2, 3            # added to the exit direction this gives the direction on the map
MOST = 8                           # platforms of the largest stage
FREE = (planner.CLEAR, planner.TREES)
OLD_WAY = [((1, 0), F, R), ((2, 1), F, F), ((1, 1), R, F), ((3, 1), F, F)]  # what only a train that leaves backwards needs; the first two cut it


class NoRoom(planner.PlanError):
    pass


# -- shape --------------------------------------------------------------------
def pieces_through(length, rows, end):
    """The track of a through station as phases, each a list of (tile, in, out, signal). end: the last row the return track goes around."""
    L, lo, hi = length, min(rows), max(rows)
    ring = [((3, 1), M, F, 0)] + [((3, v), M, M, 0) for v in range(2, end + 1)] + [((3, end + 1), F, M, 0)]
    ring += [((u, end + 1), F, F, u == 1 - L) for u in range(2, -L, -1)]
    # A little detour, because a train cannot turn 90 degrees at once.
    ring += [((-L, end + 1), M, F, 0), ((-L, end + 2), F, M, 0), ((-L - 1, end + 2), F, F, 0), ((-L - 2, end + 2), R, F, 0), ((-L - 2, end + 1), R, R, 0)]
    out = [((-L - 2, v), R, R, 0) for v in range(end, lo, -1)]
    ends = [((-L - 1, v), B, B, 1) for v in rows]
    links = [((-L - 2, v), B, R, 0) for v in rows]
    into = []
    for side, turn in (([v for v in range(-1, lo - 1, -1)], M), ([v for v in range(2, hi + 1)], R)):
        if not side: continue
        into += [((0, v), turn, B, 0) for v in side if v in rows] + [((0, v), turn, turn, 0) for v in reversed(side[:-1])]
        if turn == R: into.append(((0, 1), R, R, 0))
        into.append(((0, 0), B, turn, 0))
    return {'way out': ring + out, 'platform ends': ends, 'links': links, 'way in': into}


def pieces_ends(rows):
    """Extra dead-end platforms, at most two on each side: every row joins the throat in its first columns."""
    lo, hi, out = min(rows), max(rows), []
    if lo <= -2: out += [((0, -2), F, R, 0), ((1, -1), F, R, 0), ((1, 0), R, F, 0), ((2, 0), F, R, 0), ((2, 1), R, F, 0)]
    if lo <= -1: out += [((0, -1), F, R, 0), ((0, 0), R, F, 0)] + ([((0, -1), R, F, 0)] if lo <= -2 else [])
    if hi >= 3: out += [((0, 3), F, M, 0), ((0, 2), M, F, 0), ((1, 2), F, M, 0), ((1, 1), M, F, 0)]
    if hi >= 2: out += [((0, 2), F, M, 0), ((0, 1), M, F, 0)]
    seen = []
    return {'way in': [p for p in out if not (p in seen or seen.append(p))]}


class Place:
    """Turns local tiles into map tiles for one station of a plan."""

    def __init__(self, info):
        self.d, self.axis, self.length = info['exit'], info['axis'], info['length']
        self.rows = info.get('rows') or [0, 1]
        dx, dy = planner.DX, planner.DY; d, s = self.d, (self.d + 1) % 4
        self.step = [(int(dx[(d + k) % 4]), int(dy[(d + k) % 4])) for k in range(4)]
        own = [(u, v) for u in range(-self.length, 0) for v in self.rows]
        px = [u * dx[d] + v * dx[s] for u, v in own]; py = [u * dy[d] + v * dy[s] for u, v in own]
        self.x, self.y = int(info['tile'][0] - min(px)), int(info['tile'][1] - min(py))

    def at(self, u, v):
        (ax, ay), (bx, by) = self.step[0], self.step[1]
        return self.x + u * ax + v * bx, self.y + u * ay + v * by

    def corner(self, us, vs):
        t = [self.at(u, v) for u in us for v in vs]
        return [min(p[0] for p in t), min(p[1] for p in t)]

    def track(self, a, b): return int(planner.TRACK[(self.d + a) % 4, (self.d + b) % 4])

    def steps(self, pieces, rt, line):
        """Track first, then its signal, in the order given."""
        out = []
        for uv, a, b, signal in pieces:
            t = list(self.at(*uv)); out.append({'name': 'track', 'args': {'tile': t, 'railtype': rt, 'track': self.track(a, b)}, 'line': line})
        for uv, a, b, signal in pieces:
            if signal: out.append({'name': 'signal', 'args': {'tile': list(self.at(*uv)), 'track': self.track(a, b)}, 'facing': (self.d + b) % 4, 'line': line})
        return out

    def platform_tiles(self): return {self.at(u, v): v for u in range(-self.length, 0) for v in self.rows}


# -- land ---------------------------------------------------------------------
class Land:
    """The tiles around a station, read once."""

    def __init__(self, c, place, reach=30):
        size = c.status()['map']; self.x0, self.y0 = max(0, place.x - reach), max(0, place.y - reach)
        self.w, self.h = min(2 * reach + 1, size[0] - self.x0), min(2 * reach + 1, size[1] - self.y0)
        self.rows = c.tiles(self.x0, self.y0, self.w, self.h); self.size = size

    def __getitem__(self, t):
        x, y = t[0] - self.x0, t[1] - self.y0
        if not (0 <= x < self.w and 0 <= y < self.h) or not (1 < t[0] < self.size[0] - 3 and 1 < t[1] < self.size[1] - 3): raise NoRoom(f'{tuple(t)} is too close to the edge of the map')
        return self.rows[y * self.w + x]

    def free(self, t):
        r = self[t]; return r[0] >> 4 in FREE and not r[0] & 0x0C and not (r[0] >> 4 == planner.TREES and r[2] >> 6 & 7 == 3)


def levelling(land, tiles, h):
    """Commands that make these tiles flat at height h, and how many corners they move. Only free land beside them may change, by one step."""
    want = {(x + i, y + j) for x, y in tiles for i in (0, 1) for j in (0, 1)}
    move = {q for q in want if land[q][1] != h}; now = lambda q: h if q in want else land[q][1]
    for x, y in move:
        if abs(land[x, y][1] - h) > 1: raise NoRoom(f'the land at {(x, y)} is too high or too low')
        if any(abs(now((x + i, y + j)) - h) > 1 for i, j in ((0, 1), (1, 0), (0, -1), (-1, 0))): raise NoRoom(f'the land around {(x, y)} is too steep')
        for i in (0, -1):
            for j in (0, -1):
                if not land.free((x + i, y + j)): raise NoRoom(f'levelling at {(x, y)} would touch something at {(x + i, y + j)}')
    steps, left = [], set(move)
    while left:
        best = None
        for q in left:
            for i, j in ((0, 1), (1, 0), (0, -1), (-1, 0)):
                start = q[0] - i, q[1] - j
                if start in left or now(start) != h or (start not in want and land[start][1] != h): continue
                run = [q]
                while (nxt := (run[-1][0] + i, run[-1][1] + j)) in left: run.append(nxt)
                if best is None or len(run) > len(best[1]): best = start, run
        if best is None: raise NoRoom('no corner of the right height to level from')
        steps.append({'name': 'level', 'args': {'tile': list(best[0]), 'end': list(best[1][-1])}, 'z': h, 'corners': len(best[1])}); left -= set(best[1])
    return steps, len(move)


def footprint(kind, place, length, rows, end):
    """Every tile the station uses besides the throat that is there already."""
    p = pieces_through(length, rows, end) if kind == 'through' else pieces_ends(rows)
    track = {place.at(*q[0]) for part in p.values() for q in part}
    return track | {place.at(u, v) for u in range(-length, 0) for v in rows}


# -- planning -----------------------------------------------------------------
def order_of_rows(lo, hi):
    """The order in which rows are added: the two that exist, then outwards from the middle."""
    return [0, 1] + sorted((v for v in range(lo, hi + 1) if v not in (0, 1)), key=lambda v: (abs(v - .5), v))


def unit_prices(c, land, rt):
    """What single pieces cost here, from the game itself, for everything that cannot be tested before the piece below it exists."""
    spot = [(land.x0 + i % land.w, land.y0 + i // land.w) for i, r in enumerate(land.rows) if r[0] >> 4 == planner.CLEAR and not r[7] and not r[0] & 0x0C]
    ask = lambda name, args: next((r['cost'] for t in spot[:: max(1, len(spot) // 12)][:12] if (r := c.cmd(name, {'tile': list(t), 'railtype': rt, **args}, test=True)).get('ok')), None)
    track = ask('track', {'track': 0}) or 700
    return {'track': track, 'station': ask('station', {'axis': 0, 'platforms': 1, 'length': 1}) or 2 * track, 'signal': track, 'level': track, 'remove_track': 300}


def price(c, steps, unit):
    """Price of all steps. What the game cannot price yet is counted at the unit price, with a margin."""
    test = c.test_many([builder.command(s) for s in steps]) if steps else []; total = 0; bad = []
    per = max([r['cost'] / s['corners'] for s, r in zip(steps, test) if s['name'] == 'level' and r.get('ok')] or [unit['level']])
    for s, r in zip(steps, test):
        e = r.get('error') or ''
        if r.get('ok'): total += max(0, r['cost'])
        elif builder.ALREADY.search(e): pass
        else:
            if 'authority' in e.lower(): bad.append(e)
            a = s['args']; total += per * s['corners'] if s['name'] == 'level' else unit[s['name']] * (a['platforms'] * a['length'] if s['name'] == 'station' else 1)
    if bad: raise NoRoom(bad[0])
    return total * 1.1


def candidates(c, info, land, sid, spread, longest):
    """Largest shapes that fit, best first: (kind, length, lowest row, highest row, corners to level)."""
    place, h = Place(info), land[tuple(info['tile'])][8]; own = {place.at(u, v) for u in range(0, 7) for v in (0, 1)} | set(place.platform_tiles()) | {place.at(4, 2)}
    st = next(s for s in c.stations() if s['id'] == sid); out = []
    def fits(kind, L, lo, hi):
        new = footprint(kind, place, L, range(lo, hi + 1), hi) - own
        for t in new:
            if not land.free(t): raise NoRoom(f'{t} is not free')
        t = [place.at(u, v) for u in (-L, -1) for v in (lo, hi)] + [tuple(st['tile']), (st['tile'][0] + st['w'] - 1, st['tile'][1] + st['h'] - 1)]
        if any(max(p[k] for p in t) - min(p[k] for p in t) >= spread for k in (0, 1)): raise NoRoom('larger than the server allows a station to spread')
        return levelling(land, new, h)[1]
    why = None
    for kind, shapes in (('through', [(lo, hi) for n in range(MOST, 1, -1) for hi in range(1, n) for lo in [hi + 1 - n]]), ('ends', [(-2, 3), (-2, 2), (-1, 3), (-1, 2), (-2, 1), (0, 3), (-1, 1), (0, 2)])):
        for L in range(min(longest, spread), info['length'] - 1, -1):
            for lo, hi in shapes:
                try: out.append((kind, L, lo, hi, fits(kind, L, lo, hi)))
                except NoRoom as e: why = why or e
            if out: return sorted(out, key=lambda q: (q[2] - q[3], q[4]))
    raise why or NoRoom('no shape fits')


def design(c, plan, which, longest=None, land=None):
    """The largest station that fits here, with its stages. Changes nothing. Raises NoRoom with the reason."""
    info, s = plan['stations'][which], c.status(); limits = s['limits']; longest = longest or limits['train_length']
    place = Place(info); land = land or Land(c, place); t = land[tuple(info['tile'])]
    if t[0] >> 4 != planner.STATION or t[2] not in {q['id'] for q in c.stations()}: raise NoRoom('our station is not there')
    if info.get('kind'):  # built earlier: the shape is fixed
        return {k: info[k] for k in ('kind', 'full_length', 'low', 'high', 'stages')}
    best = candidates(c, info, land, t[2], limits['station_spread'], longest)
    # Every platform less is worth it only when it saves a lot of levelling.
    kind, L, lo, hi, _ = min(best, key=lambda q: q[4] - 25 * (q[3] - q[2]))
    order = order_of_rows(lo, hi); stages = [order[:n] for n in range(2 if kind == 'through' else 3, len(order) + 1) if n % 2 == 0 or n == len(order)]
    return {'kind': kind, 'full_length': L, 'low': lo, 'high': hi, 'stages': [sorted(q) for q in stages]}


def plan_stage(c, plan, which, shape, stage, land=None):
    """All commands that bring the station from what it is now to this stage, in an order that keeps it usable, with the full price."""
    info, rt = plan['stations'][which], plan['railtype']; place = Place(info); land = land or Land(c, place)
    L, rows, end = shape['full_length'], shape['stages'][stage], shape['high']; here = land[tuple(info['tile'])]; h, sid = here[8], here[2]
    line = f"station_{'ab'[which]}"; have = {place.at(u, v) for u in range(-place.length, 0) for v in place.rows}; phases = []
    parts = pieces_through(L, rows, end) if shape['kind'] == 'through' else pieces_ends(rows)
    old = {t for t in (place.at(u, v) for u in range(0, 7) for v in (0, 1))} | {place.at(4, 2)} | have
    if place.rows != [0, 1] or info.get('kind'): old |= footprint(shape['kind'], place, L, place.rows, end)
    new = footprint(shape['kind'], place, L, rows, end) - old
    for t in new:
        if not land.free(t): raise NoRoom(f'{t} is not free')
    phases.append(('land', levelling(land, new, h)[0]))
    blocks = []
    def block(us, vs): blocks.append({'name': 'station', 'line': line, 'args': {'tile': place.corner(us, vs), 'railtype': rt, 'axis': info['axis'], 'platforms': len(vs), 'length': len(us), 'join': sid}})
    if L > place.length: block(range(-L, -place.length), range(min(place.rows), max(place.rows) + 1))
    for side in ([v for v in rows if v < min(place.rows)], [v for v in rows if v > max(place.rows)]):
        if side: block(range(-L, 0), side)
    phases.append(('platforms', blocks))
    phases += [(k, place.steps(v, rt, line)) for k, v in parts.items()]
    if shape['kind'] == 'through':
        phases.append(('old way out', [{'name': 'remove_track', 'args': {'tile': list(place.at(*t)), 'track': place.track(a, b)}, 'line': line} for t, a, b in OLD_WAY]))
    phases = json.loads(json.dumps(phases, default=w.plain)); unit = unit_prices(c, land, rt); cost = sum(price(c, s, unit) for _, s in phases)
    after = info | {'tile': place.corner(range(-L, 0), rows), 'platforms': len(rows), 'length': L, 'rows': rows, 'kind': shape['kind'], 'full_length': L, 'low': shape['low'], 'high': end, 'stages': shape['stages'], 'stage': stage}
    return {'which': which, 'stage': stage, 'station': sid, 'price': round(cost), 'phases': phases, 'before': info, 'after': json.loads(json.dumps(after, default=w.plain))}


def reserved(info):
    """Tiles that later stages of a station still need: no line may be built there."""
    if not info.get('kind'): return set()
    place = Place(info); L, end = info['full_length'], info['high']
    return footprint(info['kind'], place, L, info['stages'][-1], end)


# -- building -----------------------------------------------------------------
class Crew(lines.Pipe):
    """The normal builder with all its guards, that also knows joined platforms, single corners of land and track in use."""

    def exists(self, step):
        a = step['args']
        if step['name'] == 'station' and 'join' in a:
            return all((t := self._tile(q))[0] >> 4 == builder.TILE_STATION and t[2] == a['join'] for q in builder.step_tiles(step))
        if step['name'] == 'level' and 'z' in step:
            (x0, x1), (y0, y1) = sorted((a['tile'][0], a['end'][0])), sorted((a['tile'][1], a['end'][1]))
            return all(t[1] == step['z'] for t in self.c.tiles(x0, y0, x1 - x0 + 1, y1 - y0 + 1))
        return super().exists(step)

    def _build_step(self, i, step):
        if step['name'] == 'level' and self._tile(step['args']['tile'])[1] != step['z']: raise Halt('failed', 'the land changed since the plan was made', i, step['args']['tile'])
        return super()._build_step(i, step)

    def reserved(self, step):
        """Has a train claimed this piece of track? (rail_map.h, GetRailReservationTrackBits)"""
        t = self._tile(step['args']['tile']); one = t[2] >> 8 & 7
        return bool(one) and (one - 1 == step['args']['track'] or bool(t[2] >> 11 & 1) or {one - 1, step['args']['track']} not in ({2, 3}, {4, 5}))


def leaving(b, place):
    """Trains that stand in a platform, done with loading: they wait for a free way and may already face the old exit."""
    spots = place.platform_tiles()
    return {v['id'] for v in b.c.vehicles() if v['primary'] and tuple(v['tile']) in spots and not v['loading'] and not v['stopped'] and not v['speed']}


def close_old_way(b, place, steps, patience=240):
    """Take away the way out over the arriving lane at a moment when no train uses it, and put it back when one turns out to need it."""
    todo = [s for s in steps if not b.exists(s)]
    if not todo: return
    if b.dry_run: raise Halt('refused', 'dry run')
    cut, rest = steps[:2], steps[2:]; end = time.monotonic() + patience
    while True:
        b._check_stop()
        if time.monotonic() > end: raise Halt('failed', 'the station never had a quiet moment; the next run tries again')
        if not leaving(b, place) and not any(b.reserved(s) for s in cut if not b.exists(s)):
            for s in cut: b._build_step(0, s)
            stuck = leaving(b, place); tick = b.c.status()['tick']
            while stuck and b.c.status()['tick'] - tick < 74 * 6: b._sleep(.2); stuck &= leaving(b, place)
            if not stuck: break
            w.log('a train still faces the old way out: it is opened again for a while')
            for s in reversed(cut): b._build_step(0, {'name': 'track', 'args': s['args'] | {'railtype': b.railtype}, 'line': s['line']})
        b._sleep(.1)
    for s in rest:
        while b.reserved(s) and not b.exists(s):
            if time.monotonic() > end: raise Halt('failed', 'a train keeps the old way out in use; the next run tries again')
            b._sleep(.1)
        b._build_step(0, s)


def build_stage(b, plan, job):
    """Build or finish a stage with this Crew. Everything that is already there is left alone, so it may be called again after an interruption."""
    place = Place(job['after']); steps = [s for _, p in job['phases'] for s in p]; b.railtype = plan['railtype']
    base = [s for s in plan['steps'] if s['line'] == f"station_{'ab'[job['which']]}" and s['name'] == 'track']
    b.use({'steps': base + [s for s in steps if s['name'] == 'track']}); place_now = Place(job['before'])
    # Rows of earlier stages have track on the tiles where the next rows join.
    if job['before'].get('kind'):
        p = pieces_through(job['before']['length'], job['before']['rows'], job['before']['high']) if job['before']['kind'] == 'through' else pieces_ends(job['before']['rows'])
        for s in place_now.steps([q for part in p.values() for q in part], plan['railtype'], ''):
            if s['name'] == 'track': b.tracks.setdefault(tuple(s['args']['tile']), set()).add(s['args']['track'])
    for name, part in job['phases']:
        if name == 'old way out': close_old_way(b, place, part)
        elif part:
            r = b.build({'steps': part})
            if r['status'] != 'done': raise Halt(r['status'], f"{name}: {r.get('reason')}", tile=r.get('avoid'))
    return b.spent
