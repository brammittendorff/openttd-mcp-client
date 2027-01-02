"""Larger stations with a separate way in and out, built around a station that stays in use, one stage at a time. See docs/stations.md.

Local tiles (u, v): u counts from the first tile of the throat (0) towards the open line, platforms lie at u = -1 .. -length.
Row v = 0 is the lane that arrives, v = 1 the lane that departs. F = towards the line, B = away from it, R = to higher v, M = to lower v.

'through': trains arrive over row 0, a cross track at u = 0 leads to every platform, they leave at the far end, and a return
track around the station brings them back to the departing lane at u = 2, before the depot at u = 4: from u = 3 a train could not turn
into the depot that its orders send it to. Arriving and departing trains never use the same track.
'ends':    the platforms are dead ends as before, only more of them: for places where the return track does not fit.
"""
import json, math, time
from collections import Counter
import builder, config, economy, planner
import lines, lines_base as w
from builder import Halt

LENGTH = 7  # tiles: no platform is longer than the longest train that is planned, see strategy.full_length. A server may allow 25, and nothing would ever fill that

F, R, B, M = 0, 1, 2, 3            # added to the exit direction this gives the direction on the map
CLOSE = 2                          # tiles between signals near a station: a queue moves off faster, see docs/stations.md
REACH = 45                         # tiles of the line on which trains still gather speed or slow down
FREE = (planner.CLEAR, planner.TREES)
DEEP = 4                           # steps of height that land may be raised or lowered for a station
OLD_WAY = [((1, 0), F, R), ((2, 1), F, F), ((1, 1), R, F)]  # what only a train that leaves backwards needs; the first two cut it

THROAT = [((u, v), F, F, 0) for u in range(7) for v in (0, 1)] + [((1, 0), F, R, 0), ((1, 1), R, F, 0), ((2, 1), F, M, 0), ((2, 0), M, F, 0), ((4, 1), F, R, 0), ((4, 1), M, F, 0)]  # what every station starts with


class NoRoom(planner.PlanError):
    pass


# -- shape --------------------------------------------------------------------
def return_track(end): return [((2, 1), M, F, 0), ((3, 1), F, F, 0)] + [((2, v), M, M, 0) for v in range(2, end + 1)] + [((2, end + 1), F, M, 0)]


def pieces_through(length, rows, end):
    """The track of a through station as phases, each a list of (tile, in, out, signal). end: the last row the return track goes around."""
    L, lo, hi = length, min(rows), max(rows)
    ring = return_track(end)
    ring += [((u, end + 1), F, F, u < 2 and (u + L) % CLOSE == 1) for u in range(1, -L, -1)]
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


def pieces_wide(length, rows, end, k, low):
    """The same station with gentle curves. A train slows down when it is in two bends at once (train_cmd.cpp, GetCurveSpeedLimit): with both halves of
    a corner on one tile it drives 88 km/h at most. Here every platform joins a diagonal track behind the station with one bend, and each corner is a
    diagonal of 2k + 1 half tiles with k + 1 tiles of straight track to the next. low: the lowest row of the last stage, where the diagonal starts."""
    L, lo, tight = length, min(rows), pieces_through(length, rows, end); at = lambda v: -L - 2 - (v - low); c = at(end); x, v0 = c - k, end + 2 * k + 2; top = v0 + k
    out = [((2, 1), M, F, 0), ((3, 1), F, F, 0), ((2, 2), F, M, 0), ((1, 2), M, F, 0)] + [((1, v), M, M, 0) for v in range(3, top - k)] + [((1, top - k), F, M, 0)]
    for i in range(k): out += [((-i, top - k + i), M, F, 0), ((-i, top - k + i + 1), F, M, 0)]
    out += [((u, top), F, F, (u + L) % CLOSE == 1) for u in range(-k, c, -1)] + [((x + k, top), R, F, 0)]
    for i in range(k - 1, -1, -1): out += [((x + i + 1, v0 + i), F, R, 0), ((x + i, v0 + i), R, F, 0)]
    out += [((x, v), R, R, 0) for v in range(end + 2 * k + 1, end + k, -1)]
    for v in range(end + k, lo, -1): out += [((at(v), v), B, R, 0)] * (v not in rows) + [((at(v - 1), v), R, B, 0)]
    links = [((u, v), B, B, 0) for v in rows for u in range(-L - 2, at(v), -1)] + [((at(v), v), B, R, 0) for v in rows]
    return {'way out': out, 'platform ends': tight['platform ends'], 'links': links, 'way in': tight['way in']}


def pieces_loop(length, rows, side, straight=True, edge=None):
    """A through station whose way back to the line is laid by the planner around what stands there: only the tiles behind the platforms are fixed.
    side: where the track behind the platforms leads, R or M. straight: a tile before the departing lane, for a way that comes from ahead of it: no train turns 90 degrees.
    edge: the row where that way begins, for a station that got more platforms later."""
    L = length; run = list(range(rows[0], (rows[-1] + 1 if edge is None else edge) + 1)) if side == R else list(range(rows[-1], (rows[0] - 1 if edge is None else edge) - 1, -1))
    fixed = pieces_through(L, rows, max(rows))
    return {'way out': [((2, 1), M, F, 0), ((3, 1), F, F, 0)] + [((2, 2), M, M, 0)] * straight + [((-L - 2, v), side, side, 0) for v in run[1:]], 'platform ends': fixed['platform ends'],
            'links': [((-L - 2, v), B, side, 0) for v in rows], 'way in': fixed['way in']}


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

    def __init__(self, c, place, reach=None):
        reach = reach or max(30, place.length + 25)  # with everything behind long platforms: a way out that ends at the edge of this looks like a dead end
        size = c.status()['map']; self.x0, self.y0 = max(0, place.x - reach), max(0, place.y - reach)
        self.w, self.h = min(2 * reach + 1, size[0] - self.x0), min(2 * reach + 1, size[1] - self.y0)
        self.rows = c.tiles(self.x0, self.y0, self.w, self.h); self.size = size

    def __getitem__(self, t):
        x, y = t[0] - self.x0, t[1] - self.y0
        if not (0 <= x < self.w and 0 <= y < self.h) or not (1 < t[0] < self.size[0] - 3 and 1 < t[1] < self.size[1] - 3): raise NoRoom(f'{tuple(t)} is too close to the edge of the map')
        return self.rows[y * self.w + x]

    def free(self, t):
        r = self[t]
        if r[0] >> 4 == planner.WATER: return not r[0] & 0x0C and r[6] >> 4 < 2 and r[3] >> 5 & 3 == 0  # the sea and its coast can be filled up; a river, a canal, a lock and a ship depot stay
        return r[0] >> 4 in FREE and not r[0] & 0x0C and not (r[0] >> 4 == planner.TREES and r[2] >> 6 & 7 == 3)

    def takes(self, t, h, platforms=()):
        """Free for this station at height h? Track may also run under a bridge on flat land, a platform may not."""
        r = self[t]; return self.free(t) or t not in platforms and r[0] >> 4 in FREE and bool(r[0] & 0x0C) and r[7] == 0 and r[8] == h


def levelling(land, tiles, h, leave=()):
    """Commands that make these tiles flat at height h, and how many steps of height that moves in all. Hills are taken down and valleys and the sea are filled, up to DEEP steps.
    The land beside them slopes down or up to what is there; only free land may change. leave: corners that stay, see grade()."""
    want = {(x + i, y + j) for x, y in tiles for i in (0, 1) for j in (0, 1)} - set(leave)
    if h < 1 and any(land[t][0] >> 4 == planner.WATER for t in tiles): raise NoRoom('the station lies at sea level, so its land beside the sea cannot be dry')
    move = {q for q in want if land[q][1] != h}; goal = {q: h for q in want}; now = lambda q: goal.get(q, land[q][1]); todo = list(move)
    for x, y in move:
        if abs(land[x, y][1] - h) > DEEP: raise NoRoom(f'the land at {(x, y)} is too high or too low')
    while todo:  # two corners side by side differ one step at most, so the game moves the ones around them too
        x, y = todo.pop()
        for q in ((x, y + 1), (x + 1, y), (x, y - 1), (x - 1, y)):
            a, b = now((x, y)), now(q)
            if abs(a - b) <= 1: continue
            if q in want or q in leave: raise NoRoom(f'the land around {(x, y)} is too steep')
            goal[q] = a - 1 if b < a else a + 1; todo.append(q)
    touched = {q for q, z in goal.items() if land[q][1] != z}
    for x, y in touched:
        for i in (0, -1):
            for j in (0, -1):
                if not land.free((x + i, y + j)): raise NoRoom(f'levelling at {(x, y)} would touch something at {(x + i, y + j)}')
    steps, left = [], set(move)
    while left:
        best = None
        for q in left:
            for i, j in ((0, 1), (1, 0), (0, -1), (-1, 0)):
                start = q[0] - i, q[1] - j
                if start in left or start in touched and start not in want or now(start) != h or (start not in want and land[start][1] != h): continue
                run = [q]
                while (nxt := (run[-1][0] + i, run[-1][1] + j)) in left: run.append(nxt)
                if best is None or len(run) > len(best[1]): best = start, run
        if best is None: raise NoRoom('no corner of the right height to level from')
        steps.append({'name': 'level', 'args': {'tile': list(best[0]), 'end': list(best[1][-1])}, 'z': h, 'corners': len(best[1])}); left -= set(best[1])
    return steps, sum(abs(land[q][1] - goal[q]) for q in touched)


def layout(kind, length, rows, end, loop=None, wide=None):
    if wide: return pieces_wide(length, rows, end, *wide)
    if loop: return pieces_loop(length, rows, loop['side'], loop['straight'], loop.get('edge'))
    return pieces_through(length, rows, end) if kind == 'through' else pieces_ends(rows)


def loop_tiles(loop):
    """Tiles on the ground of a way back that the planner laid."""
    return {tuple(t) for p in loop['way'] for t in ([p['tile'], p['end']] if p['kind'] != 'track' else [p['tile']])} if loop else set()


def footprint(kind, place, length, rows, end, loop=None, wide=None):
    """Every tile the station uses besides the throat that is there already."""
    p = layout(kind, length, rows, end, loop, wide)
    track = {place.at(*q[0]) for part in p.values() for q in part}
    return track | {place.at(u, v) for u in range(-length, 0) for v in rows} | loop_tiles(loop)


# -- planning -----------------------------------------------------------------
def order_of_rows(lo, hi):
    """The order in which rows are added: the two that exist, then outwards from the middle."""
    return [0, 1] + sorted((v for v in range(lo, hi + 1) if v not in (0, 1)), key=lambda v: (abs(v - .5), v))


def unit_prices(c, land, rt):
    """What single pieces cost here, from the game itself, for everything that cannot be tested before the piece below it exists."""
    spot = [(land.x0 + i % land.w, land.y0 + i // land.w) for i, r in enumerate(land.rows) if r[0] >> 4 == planner.CLEAR and not r[7] and not r[0] & 0x0C]
    ask = lambda name, args: next((r['cost'] for t in spot[:: max(1, len(spot) // 12)][:12] if (r := c.cmd(name, {'tile': list(t), 'railtype': rt, **args}, test=True)).get('ok')), None)
    track = ask('track', {'track': 0}) or 700
    return {'track': track, 'station': ask('station', {'axis': 0, 'platforms': 1, 'length': 1}) or 2 * track, 'signal': track, 'level': track, 'remove_track': 300, 'bridge': 40 * track, 'tunnel': 60 * track, 'depot': 4 * track}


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


BLOCK = 12         # platforms that one pair of tracks gets at most. A server may let a station spread to 64 tiles: that is for more of these blocks, each with its own pair


def candidates(c, info, land, sid, spread, longest):
    """Largest shapes that fit, best first: (kind, length, lowest row, highest row, corners to level)."""
    place, h = Place(info), land[tuple(info['tile'])][8]; own = {place.at(u, v) for u in range(0, 7) for v in (0, 1)} | set(place.platform_tiles()) | {place.at(4, 2)} | dead_ends(info, place)
    st = next(s for s in c.stations() if s['id'] == sid); out = []; kept = kept_land(sid)
    def fits(kind, L, lo, hi):
        new = footprint(kind, place, L, range(lo, hi + 1), hi) - own; stand = {place.at(u, v) for u in range(-L, 0) for v in range(lo, hi + 1)}
        for t in new:
            if not land.takes(t, h, stand): raise NoRoom(f'{t} is not free')
            if t in kept: raise NoRoom(f'{t} is kept for a station beside it')
        t = [place.at(u, v) for u in (-L, -1) for v in (lo, hi)] + [tuple(st['tile']), (st['tile'][0] + st['w'] - 1, st['tile'][1] + st['h'] - 1), *map(tuple, st.get('feet', []))]
        if any(max(p[k] for p in t) - min(p[k] for p in t) >= spread for k in (0, 1)): raise NoRoom('larger than the server allows a station to spread')
        return levelling(land, new, h)[1]
    why = None; through = [(lo, hi) for n in range(min(spread, BLOCK), len(place.rows) - 1, -1)  # as many platforms as the server lets a station spread
                for hi in range(1, n) for lo in [hi + 1 - n] if lo <= min(place.rows) and hi >= max(place.rows)]
    for kind, shapes in (('through', through), ('ends', [] if info.get('kind') else [(-2, 3), (-2, 2), (-1, 3), (-1, 2), (-2, 1), (0, 3), (-1, 1), (0, 2)])):  # dead ends may become a way through, never other dead ends
        for L in range(min(longest, spread), info['length'] - 1, -1):
            for lo, hi in shapes:
                try: out.append((kind, L, lo, hi, fits(kind, L, lo, hi)))
                except NoRoom as e: why = why or e
            if out: return sorted(out, key=lambda q: (q[2] - q[3], q[4]))
    raise why or NoRoom('no shape fits')


def grade(land, place, pieces, h, mine):
    """Corners that stay as they are although track comes there, because something stands on the other side: the game puts a foundation below the track.
    Raises NoRoom when a piece would not lie level at height h then. mine: tiles the station has already."""
    need = {}
    for t, a, b, _ in pieces:
        if (at := place.at(*t)) not in mine: need.setdefault(at, set()).add(place.track(a, b))
    fixed = lambda q: any(not land.free((q[0] + i, q[1] + j)) for i in (0, -1) for j in (0, -1)); around = lambda t: [(t[0] + i, t[1] + j) for i, j in ((1, 0), (1, 1), (0, 1), (0, 0))]  # west, south, east, north, as the bits of a slope
    leave = {q for t in need for q in around(t) if land[q][1] != h and fixed(q)}
    for t, tracks in need.items():
        low = [q in leave and land[q][1] for q in around(t)]
        if any(z is not False and z != h - 1 for z in low): raise NoRoom(f'the land at {t} is too high or too low')
        slope = sum(1 << k for k, z in enumerate(low) if z is False)
        if slope != 15 and (not slope or not all(planner._LEVEL[slope] >> k & 1 for k in tracks)): raise NoRoom(f'the track at {t} would not lie level')
    return leave


LOOP = 60          # pieces of the longest way back around what stands beside a station
_ground = {}


def ground(c):
    """The map for the planner. One picture serves all stations that are looked at in the same days."""
    s = c.status(); key = (config.SERVER, config.COMPANY, config.PORT)
    if _ground.get('key') != key or not 0 <= s['tick'] - _ground['tick'] < 3 * DAY: _ground.update(key=key, tick=s['tick'], grid=planner.grid_from_bridge(c._exchange, tuple(s['map'])) | {'max_span': min(20, max((b[3] for b in c.call('bridges')['bridges']), default=1))})
    return _ground['grid']


def loop(c, info, land):
    """A separate way in and out where the usual shape does not fit: the platforms stay as they are and the way back goes around or over what is there."""
    place = Place(info); rows, L, h = sorted(place.rows), info['length'], land[tuple(info['tile'])][8]; best, why = None, None; kept = kept_land(land[tuple(info['tile'])][2])
    mine = {place.at(u, v) for u in range(7) for v in (0, 1)} | {place.at(4, 2)} | set(place.platform_tiles()) | dead_ends(info, place)
    for side in (R, M):
        for straight in (False, True):
            pieces = [q for part in pieces_loop(L, rows, side, straight).values() for q in part]; tiles = {place.at(*q[0]) for q in pieces} - mine
            try:
                if bad := next((t for t in tiles if not land.free(t) or t in kept), None): raise NoRoom(f'{bad} behind the platforms is not free')
                levelling(land, tiles, h, leave := grade(land, place, pieces, h, mine))
            except NoRoom as e: why = why or e; continue
            grid = dict(ground(c)); grid['height'] = grid['height'].copy()
            for x, y in {(x + i, y + j) for x, y in tiles for i in (0, 1) for j in (0, 1)} - leave: grid['height'][y, x] = h
            kind, free, over = planner.masks(grid := planner._derive(grid), kept)
            for x, y in tiles | mine: free[y, x] = over[y, x] = False
            v = rows[-1] + 2 if side == R else rows[0] - 2; start, goal = place.at(-L - 2, v), place.at(2, 2 if straight else 1)
            if not free[start[1], start[0]]: why = why or NoRoom(f'{start} behind the platforms is not free'); continue
            way = planner.find_line(grid, kind, free, over, start, (place.d + side) % 4, goal, (place.d + M) % 4, margin=15)
            if not way or len(way) > LOOP or not straight and way[-1]['d'] == (place.d + B) % 4: continue
            if best is None or len(way) < len(best[2]): best = side, straight, way
    if not best: raise why or NoRoom('no way around what stands beside it')
    return {'kind': 'through', 'full_length': L, 'low': rows[0], 'high': rows[-1], 'stages': [rows], 'loop': json.loads(json.dumps({'side': best[0], 'straight': best[1], 'way': best[2]}, default=w.plain))}


def dead_ends(info, place):
    """Tiles of the points before dead-end platforms that stand already."""
    return {place.at(*q[0]) for q in pieces_ends(place.rows)['way in']} if info.get('kind') == 'ends' else set()


def next_stage(info, shape):
    """The first stage that is not there yet. Dead ends that get a way through start with its first stage."""
    return info['stage'] + 1 if info.get('kind') == shape['kind'] else 0


def old_way(place, info, parts):
    """What only a train that leaves backwards needs, as (tile, in, out); what comes first, up to the count, cuts every way back."""
    if info.get('kind') != 'ends': return OLD_WAY, 2
    keep = {(t, place.track(a, b)) for p in parts.values() for t, a, b, _ in p} | {(t, place.track(a, b)) for t, a, b, _ in THROAT}; cut = OLD_WAY[:2]
    mine = [(t, a, b) for t, a, b, _ in pieces_ends(place.rows)['way in'] if (t, place.track(a, b)) not in keep]
    first = [q for q in mine if q[0] == (2, 1)]  # the outer row goes around the two pieces that cut the others
    return [*cut, *first, *OLD_WAY[2:], *(q for q in mine if q not in first)], 2 + len(first)


def within(place, st, L, rows, spread):
    """Whether the server lets this station spread to these rows, together with everything that is a part of it now."""
    t = [place.at(u, v) for u in (-L, -1) for v in (min(rows), max(rows))] + [tuple(st['tile']), (st['tile'][0] + st['w'] - 1, st['tile'][1] + st['h'] - 1), *map(tuple, st.get('feet', []))]
    return all(max(p[k] for p in t) - min(p[k] for p in t) < spread for k in (0, 1))


def further(c, place, land, sid, shape, spread):
    """The shape of a station that has all its platforms, with more rows: away from its way back as many as there is room for, and one between the platforms and a
    way back that the planner laid around something. Without room it stays the same."""
    if shape.get('wide'): return shape  # its diagonal starts at the lowest row
    L, rows, h = shape['full_length'], sorted(shape['stages'][-1]), land[place.at(-1, 0)][8]; kept = kept_land(sid); st = next(s for s in c.stations() if s['id'] == sid)
    way = shape.get('loop'); up = bool(way) and way['side'] == M; low, high, stages = shape['low'], shape['high'], list(shape['stages']); first = stages[0]
    if way and 'edge' not in way: way = way | {'edge': min(first) - 1 if up else max(first) + 1}  # the row where the planned way begins: the track behind the platforms ends there
    parts = lambda r: layout('through', L, r, max(r) if way else high, way); throat = {place.at(u, v) for u in range(7) for v in (0, 1)} | {place.at(4, 2)}
    def fits(more):
        mine = footprint('through', place, L, rows, max(rows) if way else high, way) | throat; new = footprint('through', place, L, more, max(more) if way else high, way) - mine
        stand = {place.at(u, v) for u in range(-L, 0) for v in more}; ends = [place.at(u, v) for u in (-L, -1) for v in (more[0], more[-1])] + [tuple(st['tile']), (st['tile'][0] + st['w'] - 1, st['tile'][1] + st['h'] - 1), *map(tuple, st.get('feet', []))]
        if any(t in kept or not land.takes(t, h, stand) for t in new) or stand & loop_tiles(way) or any(max(p[k] for p in ends) - min(p[k] for p in ends) >= spread for k in (0, 1)): return False
        try: levelling(land, new, h, grade(land, place, [q for p in parts(more).values() for q in p], h, mine) if way else ())
        except NoRoom: return False
        return True
    while len(rows) < min(spread, BLOCK):
        sides = [[rows[0] - 1, *rows], [*rows, rows[-1] + 1]]; sides = sides[:1] if not way else sides[::-1] if up else sides
        if way: sides = [r for r in sides if (min(r) >= way['edge'] if up else max(r) <= way['edge'])]
        if not (more := next((r for r in sides if fits(r)), None)): break
        rows = more; stages.append(rows); low, high = min(low, rows[0]), max(high, rows[-1])
    return shape | {'low': low, 'high': high, 'stages': stages} | ({'loop': way} if way else {})


def design(c, plan, which, longest=None, land=None):
    """The largest station that fits here, with its stages. Changes nothing. Raises NoRoom with the reason."""
    info, s = plan['stations'][which], c.status(); limits = s['limits']; longest = max(longest or min(limits['train_length'], LENGTH), info['length'])
    place = Place(info); land = land or Land(c, place); t = land[tuple(info['tile'])]
    if t[0] >> 4 != planner.STATION or t[2] not in {q['id'] for q in c.stations()}: raise NoRoom('our station is not there')
    if info.get('part') is not None: raise NoRoom('it is a part of a larger station')
    if info.get('front'): raise NoRoom('its points were moved, see front.py')
    if info.get('kind') and (info['kind'] == 'through' or info['stage'] + 1 < len(info['stages'])):  # built earlier: the shape is fixed
        shape = {k: info[k] for k in ('kind', 'full_length', 'low', 'high', 'stages', 'loop', 'wide') if k in info}
        if info['kind'] != 'through': return shape
        here = next(s for s in c.stations() if s['id'] == t[2]); left = [r for r in shape['stages'][info['stage'] + 1:] if within(place, here, shape['full_length'], r, limits['station_spread'])]
        shape['stages'] = shape['stages'][:info['stage'] + 1] + left  # something else may have become a part of it since this was planned
        return shape if left else further(c, place, land, t[2], shape, limits['station_spread'])
    try: best = candidates(c, info, land, t[2], limits['station_spread'], longest)
    except NoRoom as e: best, why = [], e
    if not any(q[0] == 'through' for q in best):
        try: return loop(c, info, land)
        except NoRoom as e:
            if not best: raise NoRoom(f'{why}, and {e}')
    # Every platform less is worth it only when it saves a lot of levelling.
    kind, L, lo, hi, _ = min(best, key=lambda q: q[4] - 25 * (q[3] - q[2])); wide = None
    if kind == 'through' and info.get('kind') is None:  # a platform less is better than a loop that every train crawls through
        for q in sorted((q for q in best if q[0] == kind and q[3] - q[2] + 1 >= LEAST), key=lambda q: (q[2] - q[3], q[4])):
            if wide := gentle(info, land, t[2], *q[1:4]): _, L, lo, hi, _ = q; break
        if not wide:  # never corners of one tile while there is another way: one that the planner lays with long corners, or fewer platforms
            try: return loop(c, info, land)
            except NoRoom: pass
            for q in sorted((q for q in best if q[0] == kind and q[3] - q[2] + 1 < LEAST), key=lambda q: (q[2] - q[3], q[4])):
                if wide := gentle(info, land, t[2], *q[1:4]): _, L, lo, hi, _ = q; break
    order = place.rows + [v for v in order_of_rows(lo, hi) if v not in place.rows]; first = max(len(place.rows), 2 if kind == 'through' else 3)
    stages = [order[:n] for n in range(first, len(order) + 1)]
    return {'kind': kind, 'full_length': L, 'low': lo, 'high': hi, 'stages': [sorted(q) for q in stages]} | ({'wide': wide} if wide else {})


WIDE = 3           # the widest corners, see pieces_wide: 2 * 3 + 1 = 7 half tiles, half of the longest train. So a train never has both halves of a corner close together: 196 km/h, where a corner on one tile gives 88
LEAST = 4          # platforms that a station with wide corners must be able to get
CORNERS = 400      # steps of height that may be moved for wider curves; the price decides as well


def gentle(info, land, sid, L, lo, hi):
    """The widest curves there is free and nearly level land for, or None: then the corners stay on one tile."""
    place, h = Place(info), land[tuple(info['tile'])][8]; mine = {place.at(u, v) for u in range(7) for v in (0, 1)} | set(place.platform_tiles()) | {place.at(4, 2)}; kept = kept_land(sid)
    for k in range(max(WIDE, L // 2), 0, -1):
        try:
            new = footprint('through', place, L, range(lo, hi + 1), hi, wide=(k, lo)) - mine
            if not any(t in kept or not land.free(t) for t in new) and levelling(land, new, h)[1] <= CORNERS: return [k, lo]
        except NoRoom: pass


def plan_stage(c, plan, which, shape, stage, land=None):
    """All commands that bring the station from what it is now to this stage, in an order that keeps it usable, with the full price."""
    info, rt = plan['stations'][which], plan['railtype']; place = Place(info); land = land or Land(c, place)
    L, rows, end = shape['full_length'], shape['stages'][stage], shape['high']; here = land[tuple(info['tile'])]; h, sid = here[8], here[2]
    line = f"station_{'ab'[which]}"; have = {place.at(u, v) for u in range(-place.length, 0) for v in place.rows}; phases = []
    way, wide = shape.get('loop'), shape.get('wide'); parts = layout(shape['kind'], L, rows, end, way, wide)
    old = {t for t in (place.at(u, v) for u in range(0, 7) for v in (0, 1))} | {place.at(4, 2)} | have
    if info.get('kind') not in (None, shape['kind']): old |= dead_ends(info, place)
    elif place.rows != [0, 1] or info.get('kind'): old |= footprint(shape['kind'], place, L, place.rows, max(place.rows) if way else end, way if info.get('kind') else None, wide)
    new = footprint(shape['kind'], place, L, rows, end, way, wide) - old
    for t in new:
        if not land.takes(t, h, {place.at(u, v) for u in range(-L, 0) for v in rows}): raise NoRoom(f'{t} is not free')
    phases.append(('land', levelling(land, new - loop_tiles(way), h, grade(land, place, [q for p in parts.values() for q in p], h, old) if way else ())[0]))
    blocks = []
    def block(us, vs): blocks.append({'name': 'station', 'line': line, 'args': {'tile': place.corner(us, vs), 'railtype': rt, 'axis': info['axis'], 'platforms': len(vs), 'length': len(us), 'join': sid}})
    if L > place.length: block(range(-L, -place.length), range(min(place.rows), max(place.rows) + 1))
    for side in ([v for v in rows if v < min(place.rows)], [v for v in rows if v > max(place.rows)]):
        if side: block(range(-L, 0), side)
    phases.append(('platforms', blocks))
    phases += [(k, place.steps(v, rt, line)) for k, v in parts.items()]
    if way and info.get('kind') != 'through': phases.insert(2, ('way back', planner._line_steps(way['way'], rt, line, c.call('bridges')['bridges'] if any(p['kind'] == 'bridge' for p in way['way']) else None, 999)))
    if shape['kind'] == 'through':
        away, cut = old_way(place, info, parts)
        phases.append(('old way out', [{'name': 'remove_track', 'args': {'tile': list(place.at(*t)), 'track': place.track(a, b)}, 'line': line, 'cut': n < cut} for n, (t, a, b) in enumerate(away)]))
    gate, known, after = entry_depot(c, plan, which, info | {'kind': shape['kind'], 'full_length': L, 'high': end, 'stages': shape['stages'], 'rows': place.rows}, land) if shape['kind'] == 'through' else ([], [], info)
    phases.insert(-1, ('entry depot', gate))
    phases.append(('close signals', close_signals(c, plan, which, {tuple(q['args']['tile']) for q in gate})))
    phases = json.loads(json.dumps(phases, default=w.plain)); unit = unit_prices(c, land, rt); cost = sum(price(c, s, unit) for _, s in phases)
    after = after | {'tile': place.corner(range(-L, 0), rows), 'platforms': len(rows), 'length': L, 'rows': rows, 'kind': shape['kind'], 'full_length': L, 'low': shape['low'], 'high': end, 'stages': shape['stages'], 'stage': stage} | ({'ring': 2} if shape['kind'] == 'through' else {}) | ({'loop': way} if way else {}) | ({'wide': wide} if wide else {})
    return {'which': which, 'stage': stage, 'station': sid, 'price': round(cost), 'phases': phases, 'known': known, 'before': info, 'after': json.loads(json.dumps(after, default=w.plain))}


def entry_depot(c, plan, which, info, land):
    """A depot beside the arriving lane, from which a new train drives straight into the station: (steps, known track, new info).

    A train that starts in the first depot leaves on the departing lane and, once the old way is closed, first makes a whole empty trip.
    """
    same = info | {'service': info.get('service') or info['depot']}
    if which != 0 or 'service' in info or 'mainline' not in plan: return [], [], same
    lane = plan['mainline']['lanes']['back']; rt = plan['railtype']; line = 'station_a'; kept = reserved(info); straight = lambda q: q[2] == q[3] and not q[4]
    for i in range(len(lane) - 9, max(1, len(lane) - 24), -1):
        x, y, d = (int(k) for k in lane[i][:3]); here = land[x, y]; track = int(planner.TRACK[d, d])
        if not all(map(straight, lane[i - 1:i + 2])) or here[0] >> 4 != planner.RAIL or here[6] != 1 << track: continue  # plain track without a signal
        for side in ((d + 1) % 4, (d + 3) % 4):
            t = x + int(planner.DX[side]), y + int(planner.DY[side]); back = (side + 2) % 4
            if t in kept or not land.free(t): continue
            steps = [{'name': 'depot', 'args': {'tile': list(t), 'railtype': rt, 'dir': back}, 'line': line}]
            steps += [{'name': 'track', 'args': {'tile': [x, y], 'railtype': rt, 'track': int(planner.TRACK[a, b])}, 'line': line} for a, b in ((back, d), (d, side))]
            if all(q.get('ok') for q in c.test_many([builder.command(q) for q in steps])):
                return steps, [{'name': 'track', 'args': {'tile': [x, y], 'railtype': rt, 'track': track}, 'line': line}], same | {'depot': list(t), 'depot_dir': back}
    return [], [], same


def close_signals(c, plan, which, skip=(), whole=False):
    """Extra one-way signals on the last tiles before and the first tiles after a station, or on both lanes from end to end (whole). None where a train that waits would stand on a junction."""
    if 'mainline' not in plan: return []
    main = plan['mainline']; out, back = ('out', 'back') if which == 0 else ('back', 'out'); steps = []; half = {2: 3, 3: 2, 4: 5, 5: 4}
    for name, part in ((out, slice(0, None if whole else REACH)), (back, slice(0 if whole else -REACH, None))):
        lane = main['lanes'][name]; first, last, _ = part.indices(len(lane)); size = main['train_length'] + 1
        near = lane[max(0, first - size):last]; rows = c.call('tiles_at', list=[list(q[:2]) for q in near])['tiles']
        planned = {i for q in main.get('slots', []) for i in range(q[name][0], q[name][1] + size + 1)}; clear, since = 0, 0
        for i, (q, r) in enumerate(zip(near, rows), max(0, first - size)):
            track = int(planner.TRACK[q[2], q[3]]); bits = {k for k in range(6) if r[6] >> k & 1} if r[0] >> 4 == planner.RAIL and r[6] >> 6 < 2 else set()
            clear, since = max(0, clear - 1), since + 1
            if bits - {track, half.get(track)}: clear = size  # another line joins or leaves here
            signal = r[6] >> 6 == 1 and bool(r[4] >> 4 & builder.SIGNAL_MASK[track]) if bits else False
            if signal: since = 0
            if tuple(q[:2]) in skip or signal or q[4] or not bits or clear or i in planned or i < first or since < CLOSE: continue
            since = 0; steps.append({'name': 'signal', 'args': {'tile': list(q[:2]), 'track': track}, 'facing': int(q[3]), 'line': 'station_' + 'ab'[which]})
    return steps


def to_come(sid):
    """Corners of all the platforms this station will have when it is as large as planned, or [] when nothing more is planned. Whatever else becomes a part of it
    must leave room for these within what the server allows a station to spread, or it can never grow again."""
    f = config.DATA / 'play.json'; shape = notes().get(str(sid), {}).get('shape')
    if not shape or not shape.get('stages') or not f.exists(): return []
    state = json.loads(f.read_text(encoding='utf-8')); now = places({**state, 'lines': [q for q in state['lines'] if sid in (q.get('stations') or ())]}).get(sid)  # only the plans that matter
    if not now or now[2]['stations'][now[1]].get('part') is not None: return []
    info = now[2]['stations'][now[1]]; rows = shape['stages'][-1]
    if info.get('kind') and len(info.get('rows', [0, 1])) >= len(rows): return []
    return [Place(info).at(u, v) for u in (-shape['full_length'], -1) for v in (min(rows), max(rows))]


def reserved(info):
    """Tiles that later stages of a station still need: no line may be built there."""
    if not info.get('kind'): return set()
    place = Place(info); L, end = info['full_length'], info['high']
    return footprint(info['kind'], place, L, info['stages'][-1], end, info.get('loop'), info.get('wide'))


def reached(land, tile, d):
    """Every (tile, in, out) that a train entering `tile` in direction d can reach, with one-way signals and without turns of 90 degrees."""
    todo, seen = [(tuple(tile), d, None)], set()
    while todo:
        (x, y), d, before = todo.pop()
        if not (land.x0 <= x < land.x0 + land.w and land.y0 <= y < land.y0 + land.h): continue
        t = land.rows[(y - land.y0) * land.w + x - land.x0]
        if t[0] >> 4 == builder.TILE_BRIDGE:  # over the bridge or through the tunnel: on behind its other end
            if t[6] & 3 != d or ((x, y), d, d) in seen: continue
            seen.add(((x, y), d, d)); dx, dy = int(planner.DX[d]), int(planner.DY[d]); x, y = x + dx, y + dy
            while land.x0 <= x < land.x0 + land.w and land.y0 <= y < land.y0 + land.h:
                q = land.rows[(y - land.y0) * land.w + x - land.x0]
                if q[0] >> 4 == builder.TILE_BRIDGE and q[6] & 3 == (d + 2) % 4 and q[6] & 128 == t[6] & 128: todo.append(((x + dx, y + dy), d, None)); break
                x, y = x + dx, y + dy
            continue
        rail = t[0] >> 4 == planner.RAIL and t[6] >> 6 < 2
        for e in range(4):
            track = int(planner.TRACK[d, e])
            if t[0] >> 4 == builder.TILE_STATION: ok = e == d
            else: ok = rail and track >= 0 and t[6] >> track & 1 and not (before not in (None, d) and e == (before + 2) % 4)
            if not ok or ((x, y), d, e) in seen: continue
            if rail and t[6] >> 6 == 1 and (have := t[4] >> 4 & builder.SIGNAL_MASK[track]) and not have & builder.SIGNAL_BIT[track, e]: continue
            seen.add(((x, y), d, e)); todo.append(((x + int(planner.DX[e]), y + int(planner.DY[e])), e, d))
    return seen


def cut_off(c, info):
    """What trains cannot reach from the platforms of a through station: [(row, 'line' or 'depot')]. Empty when all is well."""
    place = Place(info); land = Land(c, place); d = place.d; goals = {'line': (place.at(6, 1), d, d), 'depot': (place.at(4, 1), d, (d + 1) % 4)}
    found = {v: reached(land, place.at(-place.length, v), (d + 2) % 4) for v in place.rows}
    bad = [(v, k) for v in place.rows for k, g in goals.items() if g not in found[v]]
    if info.get('service', info['depot']) != info['depot']:
        d = info['depot_dir']; start = info['depot'][0] + int(planner.DX[d]), info['depot'][1] + int(planner.DY[d]); got = {t for t, _, _ in reached(land, start, d)}
        bad += [(v, 'entry depot') for v in place.rows if place.at(-1, v) not in got]
    return bad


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

    def _forbidden(self, step):
        """What already lies there is not built again, so it cannot join anything: a source that joined later may share the corner of the way out."""
        return not (step['name'] == 'track' and self.exists(step)) and super()._forbidden(step)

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
    cut = [s for n, s in enumerate(steps) if s.get('cut', n < 2)]; rest = [s for s in steps if s not in cut]; end = time.monotonic() + patience
    while True:
        b._check_stop()
        if time.monotonic() > end: raise Halt('failed', 'the station never had a quiet moment; the next run tries again')
        if not leaving(b, place) and not any(b.reserved(s) for s in cut if not b.exists(s)):
            for s in cut: b._build_step(0, s)
            stuck = leaving(b, place); tick = b.c.status()['tick']
            while stuck and b.c.status()['tick'] - tick < DAY * 6: b._sleep(.2); stuck &= leaving(b, place)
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
    place_now = Place(job['before'])
    b.use({'steps': place_now.steps(THROAT, plan['railtype'], '') + [s for s in steps if s['name'] == 'track'] + job.get('known', [])})
    # Rows of earlier stages have track on the tiles where the next rows join.
    if job['before'].get('kind'):
        p = layout('through', job['before']['length'], job['before']['rows'], job['before']['high'], wide=job['before'].get('wide')) if job['before']['kind'] == 'through' else pieces_ends(job['before']['rows'])
        for s in place_now.steps([q for part in p.values() for q in part], plan['railtype'], ''):
            if s['name'] == 'track': b.tracks.setdefault(tuple(s['args']['tile']), set()).add(s['args']['track'])
    for name, part in job['phases']:
        if name == 'old way out':
            if bad := cut_off(b.c, job['after']): raise Halt('failed', f'the new way out does not lead everywhere, so the old one stays open: {bad}')
            close_old_way(b, place, part)
        elif part:
            r = b.build({'steps': part})
            if r['status'] != 'done': raise Halt(r['status'], f"{name}: {r.get('reason')}", tile=r.get('avoid'))
    return b.spent


# -- how full is it? ----------------------------------------------------------
# Trains a month one station handles, measured in a test world at 112 km/h: {(kind, platforms): (3-tile trains, 7-tile trains)}. See docs/stations.md.
MEASURED = {("old", 2): (5.6, 2.7), ("ends", 4): (5.7, 2.7), ("through", 2): (7.5, 5), ("through", 4): (7.1, 4.8)}
FAST = 200                         # km/h from which the platforms are the limit and not the track before them, see capacity()
UNLOAD = 4                         # days a train stands at the platform to unload
OFFERED = 2                        # platforms of the largest stage offered: more share the same exit, do not raise the flow and make single trains wait for months
DAY = 74                           # ticks
PAYBACK = 4                        # years
SHARED = 3                         # sources on one end station: time for a separate way in and out
WARN = .8                          # from here on there is time to build before the station is really full
BUSY = .5                          # share of the measured flow from which waiting means that the station is short of room
AWAY = 120                         # days between two looks in which no train makes a whole round unseen
GROWS = 1.6                        # a station where trains hardly wait handles at least so many times what was counted: the next count shows whether that is true
REFUSED = 2 * 365                  # days in which an enlargement that the game refused is not planned again
TRIES = 24                         # times an enlargement that stops half-way is tried, once a month
PATIENT = 4                        # days of waiting before the entry that count as this full
NOTES = config.DATA / 'stations.json'


def capacity(kind, platforms, tiles, speed=112):
    """Trains a month: what the platforms can handle, or the shared track before them when that is less.

    A train keeps a platform for as long as it unloads, whatever its speed, and for the way in and out, which is shorter for a fast one. So the shared track
    is the limit for slow trains, where more than two platforms bring nothing, and the platforms are for fast ones. The table was measured at 112 km/h. At
    480 km/h 4 platforms handled 15 trains a month (4 tiles) and 11 (7 tiles), and 2 platforms 9 (7 tiles).
    """
    size = min(1, max(0, (tiles - 3) / 4)); at = lambda p: MEASURED[kind, p][0] * (1 - size) + MEASURED[kind, p][1] * size
    known = sorted(p for k, p in MEASURED if k == kind); pair = MEASURED['old', 2] if kind == 'ends' else MEASURED[kind, 2]
    days = 2 * 30.4 / (pair[0] * (1 - size) + pair[1] * size); ratio = speed / 112  # how long one train has a platform at 112 km/h
    each = UNLOAD + max(0, days - UNLOAD) / ratio; track = at(min(known, key=lambda p: (abs(p - platforms), p))) * ratio
    return min(platforms * 30.4 / each, track) if platforms > 2 or kind != 'old' else platforms * 30.4 / each


def notes(): return json.loads(NOTES.read_text(encoding='utf-8')) if NOTES.exists() else {}
def keep(n):
    tmp = NOTES.with_suffix('.tmp'); tmp.write_text(json.dumps(n, default=w.plain), encoding='utf-8'); tmp.replace(NOTES)


def plan_file(line): return config.DATA / f"line_{line['id']}.json"


def widest(sid):
    """How many platforms this station can ever get, or None when that is not worked out yet."""
    shape = notes().get(str(sid), {}).get('shape')
    return len(shape['stages'][-1]) if shape and shape.get('stages') else None


def places(state):
    """{station id: (line, 0 or 1, plan)} of all double lines that run. Lines that share a station count once, the oldest leads."""
    out = {}
    for q in state['lines']:
        if q['state'] != 'running' or not q.get('double') or 'stations' not in q or not plan_file(q).exists(): continue
        plan = json.loads(plan_file(q).read_text(encoding='utf-8'))
        # A line that was hooked on knows only its own first station; the other end belongs to the main line.
        for i in (0, 1) if 'mainline' in plan else (0,):
            if q['stations'][i] not in out and 'exit' in plan['stations'][i]: out[q['stations'][i]] = q, i, plan
    return out


def approach(plan, which, tiles=45):
    """The last tiles of the lane that leads to a station, where trains wait for the entry."""
    p = Place(plan['stations'][which]); near = {p.at(5, 0), p.at(6, 0)}
    if 'mainline' not in plan: return near | {p.at(u, v) for u in range(5, tiles) for v in (-2, -1, 0)}
    lane = plan['mainline']['lanes']['back' if which == 0 else 'out'][-tiles:]
    return near | {planner.step(q[:2], q[2], k) for q in lane for k in (range(q[4] + 2) if q[4] else (0,))}


def queue(trains, sid, zone):
    """Trains that stand still before the entry of a station."""
    return [v for v in trains if sid in v['stops'] and v.get('last_station') != sid and not v.get('speed', 1) and not v['stopped'] and tuple(v['tile']) in zone]


def spots_of(plan, which): return set(map(tuple, Place(plan['stations'][which]).platform_tiles()))


def held(trains, sid, spots):
    """Trains that are done at this station and stand in its platforms: the way out is not free."""
    return [v for v in trains if sid in v['stops'] and v.get('last_station') == sid and not v.get('speed', 1) and not v['stopped'] and not v.get('loading') and tuple(v['tile']) in spots]


def held_up(sid):
    """Days a train that is done here waits on average before it can leave, or 0 while too little is counted. More platforms do not help against that, and more trains make it worse."""
    m = notes().get(str(sid), {}).get('meter') or {}; o = m.get('out')
    return o['held'] / DAY / o['came'] if o and m['seen'] - o['since'] >= DAY * 60 and o['came'] >= 3 else 0


def look(c, state, trains=None, tick=None):
    """Count arrivals and waiting trains. Call it on every round of the watch loop: the more often, the better the numbers."""
    n = notes(); tick = tick if tick is not None else c.status()['tick']; trains = trains if trains is not None else [v for v in c.vehicles() if v['primary']]
    for sid, (_, which, plan) in places(state).items():
        q = n.setdefault(str(sid), {}); m = q.get('meter')
        if not m or tick < m['seen']: m = {'since': tick, 'seen': tick, 'arrived': 0, 'waited': 0, 'last': {}}  # first look, or an older world
        elif tick - m['seen'] >= DAY * AWAY:
            if 'out' in m: m['out']['since'] += tick - m['seen']
            m['since'] += tick - m['seen']; m['seen'], m['last'] = tick, {}  # away for too long: that time does not count, what was counted before stays
        last = {}; came = m['arrived']; o = m.setdefault('out', {'since': m['seen'], 'came': 0, 'held': 0})
        for v in trains:
            if sid not in v['stops']: continue
            k = str(v['id']); last[k] = v.get('last_station'); m['arrived'] += last[k] == sid and m['last'].get(k, sid) != sid
        m['waited'] += (tick - m['seen']) * len(queue(trains, sid, approach(plan, which))); o['came'] += m['arrived'] - came; o['held'] += (tick - m['seen']) * len(held(trains, sid, spots_of(plan, which))); m['last'], m['seen'] = last, tick
        if tick - o['since'] > DAY * 240: o['since'] += (tick - o['since']) // 2; o['came'] /= 2; o['held'] /= 2
        if tick - m['since'] > DAY * 240: m['since'] += (tick - m['since']) // 2; m['arrived'] /= 2; m['waited'] /= 2  # old numbers count for less and less
        q['meter'] = m; prove(q, sid, plan['stations'][which]['town'], trains, tick)
    keep(n)


def prove(q, sid, name, trains, tick):
    """After a rebuild: does a train that was loaded or unloaded here reach the next station? Lost trains are reported at once."""
    p = q.get('proof')
    if p is None or p.get('done'): return
    p.setdefault('since', tick); left = p.setdefault('left', {})
    for v in trains:
        if sid not in v['stops']: continue
        k, now = str(v['id']), v.get('last_station')
        if v.get('lost') and k in left and not p.get('lost'): p['lost'] = True; w.log(f'{name}: a train is lost since the station was rebuilt. No other station is enlarged.')
        if now == sid and not v.get('loading') and v.get('speed'): left[k] = v.get('load', 0)
        elif k in left and now != sid and not v.get('lost'): p['done'] = True; w.log(f'{name}: the first train after the rebuild reached the next station with {left[k]} units.'); return
    if tick - p['since'] > DAY * 300 and not p.get('late'): p['late'] = True; w.log(f'{name}: no train reached the next station in 300 days after the rebuild.')


def proving(): return [sid for sid, q in notes().items() if 'proof' in q and not q['proof'].get('done')]


def visitors(world, sid): return [v for v in world.trains if sid in v['stops'] and not v['stopped']]


def waits_for_platform(world, sid, line):
    """Whether more platforms at a loading station would help: a full train load is waiting. Otherwise the trains queue for cargo."""
    size = next((e['capacity'] for e in world.engines if e['id'] == line['train']['wagon']), 0) * line['train']['wagons']
    return any(g[1] >= max(1, size) for q in world.stations if q['id'] == sid for g in q['cargo'] if g[0] == line['cargo'])


def calm(sid, note=None):
    """Trains a day that were counted at a station where they hardly wait, or None: not counted long enough, or they do wait and then the count says nothing about room."""
    m = (note if note is not None else notes().get(str(sid), {})).get('meter')
    if not m or m['seen'] - m['since'] < DAY * 120 or m['arrived'] < 5 or m['waited'] / DAY / m['arrived'] > 1: return None
    return m['arrived'] / ((m['seen'] - m['since']) / DAY)


def fullness(world, sid, line, which, plan, meter):
    """How busy a station is: trains a month, what it can handle, days of waiting before the entry, and the share in use (1 = full)."""
    trains, info = visitors(world, sid), plan['stations'][which]; kinds = {e['id']: e for e in world.engines}
    tiles = sum(v.get('length', 8 * v.get('parts', 6)) for v in trains) / 16 / len(trains) if trains else 3
    speed = min((kinds[v['engine']]['speed'] for v in trains if v['engine'] in kinds), default=112)
    can = capacity(info.get('kind') or 'old', info['platforms'], tiles, speed); trip = 2.4 * plan['stats']['distance'] / (economy.TILES_A_DAY * speed * .85) + 10
    month = len(trains) * 30.4 / trip; waits = len(queue(trains, sid, approach(plan, which))) / max(month / 30.4, .01) if trains else 0  # one look: trains waiting / trains a day
    if which == 0 and not waits_for_platform(world, sid, line): waits = 0
    if meter and meter['seen'] - meter['since'] >= DAY * 60 and meter['arrived'] >= 3:
        days = (meter['seen'] - meter['since']) / DAY; month = meter['arrived'] / days * 30.4; waits = meter['waited'] / DAY / meter['arrived'] if which or waits_for_platform(world, sid, line) else 0; trip = max(10, len(trains) * 30.4 / month)
        # The table was measured with slow trains. Where many came and hardly one waited, the count is the proof and not the table: room for a step more.
        if days >= 120 and meter['arrived'] >= 5 and meter['waited'] / DAY / meter['arrived'] < PATIENT / 2: can = max(can, month * GROWS)
        # Trains that run in one bunch wait for each other at an almost empty station too: that is no lack of room, and no reason for a second destination.
        full = max(month / can, min(1, WARN * waits / PATIENT) if month / can >= BUSY else 0)
    else: full = month / can  # one look at the queue proves nothing yet
    return {'can': round(can, 1), 'trains': len(trains), 'tiles': tiles, 'speed': speed, 'trip': trip, 'month': round(month, 1), 'waits': round(waits, 1), 'full': round(full, 2)}


def earns(world, line, trains):
    """What one more train on these tracks brings in a year."""
    old = [v['profit_last'] for v in trains if v.get('age', 0) > 500]
    return max(0, sum(old) / len(old) if old else line.get('expected', 0) / max(1, line.get('trains', 1)))


def jammed(info, tick):
    """Was this station full more than once in the last two years? Then what it handles now is all it can, whatever the table says."""
    import jams
    own = set(map(tuple, Place(info).platform_tiles()))
    return any(j['kind'] == 'station' and j['count'] > 1 and tick - j['last'] < 730 * DAY and tuple(j['tile']) in own for j in jams.load().get('jams', []))


BIG = 500          # cargo a month from which a loading station gets a separate way in and out and platforms of 10 tiles or more
LONGEST = 15       # tiles, for the largest sources
CARRIED = .75      # part of the production that trains collect at a good rating


def made_at(world, state, sid):
    """Cargo a month that is made for this loading station, of all its sources and kinds together."""
    made = {(i['id'], g): a for i in world.industries for g, a, _ in i['produces']}
    return sum(made.get(k, 0) for k in {(q.get('src'), q.get('cargo')) for q in state['lines'] if q['state'] == 'running' and q.get('stations') and q['stations'][0] == sid})


def tiles_for(made, most):
    """How long the platforms of a source should be: more than BIG a month is worth trains of 10 tiles and more."""
    return min(most, LENGTH if made <= BIG else max(10, min(LONGEST, round(made / 200))))


def coming(world, state, sid, end=-1):
    """Trains a month that an end station (end=0: a loading station) gets when the trains of every source on it carry what that source makes. Trains are bought after the cargo, and a
    station takes long to build: so it must grow with the production and the number of sources, not with the trains that come already."""
    made = {(i['id'], g): a for i in world.industries for g, a, _ in i['produces']}; size = {e['id']: e.get('capacity', 0) for e in world.engines}; out = 0
    for q in state['lines']:
        if q['state'] != 'running' or not q.get('stations') or q['stations'][end] != sid or not q.get('train'): continue
        load = size.get(q['train'].get('wagon'), 0) * q['train'].get('wagons', 0)
        if load: out += made.get((q.get('src'), q.get('cargo')), 0) * CARRIED / load
    return out


# -- what the growth loop calls -----------------------------------------------
def status(c, state, more=0, world=None):
    """How full every station of a double line is and what to do about it, the fullest first.

    advice: 'fine'; 'enlarge' (then price, gain, trains and job are there too); or 'second destination' / 'second loading station' when another stage does not pay.
    more: trains that are about to be added.
    """
    from world import World
    world = world or World(c); n, out = notes(), []; shared = Counter(q['stations'][1] for q in state['lines'] if q['state'] == 'running' and 'stations' in q)
    for sid, (line, which, plan) in places(state).items():
        info, q = plan['stations'][which], n.get(str(sid), {}); use = fullness(world, sid, line, which, plan, q.get('meter'))
        if which == 1 and use['full'] < 1 and use['month'] and jammed(info, world.status['tick']): use.update(can=min(use['can'], use['month']), full=1.0)
        trains, trip = use['trains'], use['trip']
        ahead = coming(world, state, sid, -which); made = ahead  # where cargo is loaded one train always waits for its load, and that keeps one platform
        if which == 0 and ahead: ahead += WARN * use['can'] / info['platforms']
        extra = max(more, math.ceil((ahead - use['month']) * trip / 30.4)) if ahead > use['month'] else more  # trains still to come
        soon = round(max(use['full'] + more * 30.4 / trip / use['can'], ahead / use['can']), 2); third = which == 1 and shared[sid] >= SHARED and info.get('kind') != 'through'
        made_ = made_at(world, state, sid) if which == 0 else 0; big = made_ > BIG and info.get('kind') != 'through'  # from so much cargo on it does not wait until the station is full
        if big: soon = max(soon, WARN)
        row = {'station': sid, 'name': info['town'], 'line': line['id'], 'which': which, 'soon': soon, **use, 'advice': 'fine', 'reason': f"{info['town']} uses {soon:.0%} of what it can handle"}; out.append(row)
        if soon < WARN and not third: continue
        why = f"{info['town']} gets {use['month']} trains a month of at most {use['can']}, they wait {use['waits']} days before the entry" + (f"; {'its sources make' if which else 'what is made here is'} enough for {made:.0f}" + ('' if which else ', and one platform is for the train that waits for its load') if ahead > use['month'] else '') + (f'; {shared[sid]} sources share it' if third else '')
        other = 'second destination' if which == 1 else 'second loading station'; need = max(use['month'] + more * 30.4 / trip, ahead) / WARN
        if big: why += f'; {made_:,} a month is made here, and from {BIG} on a station gets a separate way in and out'
        try:
            if (no := q.get('refused')) and world.status['tick'] - no['tick'] < REFUSED * DAY: raise NoRoom(no['why'])
            shape = design(c, plan, which, tiles_for(made_, world.limits['train_length']) if big else None); best = None; big = big and shape['kind'] == 'through'
            each = earns(world, line, visitors(world, sid)); wait = min(.5, use['waits'] / trip)
            turns = info.get('kind') == 'ends' and shape['kind'] == 'through'  # trains no longer meet on the points before the platforms
            for i in range(next_stage(info, shape), len(shape['stages'])):
                if len(shape['stages'][i]) > OFFERED and use['speed'] < FAST and not ((turns or big) and best is None): break
                can = capacity(shape['kind'], len(shape['stages'][i]), use['tiles'], use['speed'])
                if can < use['can'] * 1.1 and not (big and best is None): continue
                job = plan_stage(c, plan, which, shape, i); room = max(0, int((can * WARN - use['month']) * trip / 30.4))
                # Trains no longer wait, and there is room for trains the present station cannot take: at most a quarter more. But every trip gets longer.
                now = max(0, int((use['can'] * WARN - use['month']) * trip / 30.4)); a = job['after']
                detour = 0 if a['kind'] != 'through' or info.get('kind') == 'through' else (len(a['loop']['way']) + 2 * a['length'] if a.get('loop') else 2 * a['length'] + 2 * a['high'] + 10) / (2.4 * plan['stats']['distance'])
                gain = each * (trains * (wait - detour) + max(0, min(room, max(extra, math.ceil(trains / 4))) - now)) - job['price'] * world.limits['interest'] / 100
                best = {'price': job['price'], 'trains': room, 'gain': round(gain), 'job': job, 'will': round(can, 1)}
                if can >= need: break
            if best and big and best['price'] <= world.spendable / 4:
                a = best['job']['after']; row.update(best, advice='enlarge', must=True, reason=why + f". {a['platforms']} platforms of {a['length']} tiles with a separate way in and out handle {best['will']}")
            elif best is None and soon < WARN: pass
            elif best is None: row.update(advice=other, reason=why + '. More platforms would not help, the track to the entry is the limit')
            elif soon < WARN and (best['gain'] <= 0 or best['price'] / best['gain'] > PAYBACK): row['reason'] += '. A separate way in and out does not pay yet: it makes every trip longer'
            elif (best['gain'] <= 0 or best['price'] / best['gain'] > PAYBACK) and not (turns and best['price'] <= world.spendable / 100): row.update(advice=other, reason=why + f". Enlarging for {best['price']:,} would take too long to pay back")
            else:
                a = best['job']['after']
                row.update(best, advice='enlarge', reason=why + f". {a['platforms']} platforms of {a['length']} tiles" + (' with a separate way in and out' if a['kind'] == 'through' else '') + f" handle {best['will']}")
        except NoRoom as e: row.update(advice=other if soon >= WARN else 'fine', reason=why + f'. No room to enlarge: {e}')
    return sorted(out, key=lambda r: -r['soon'])


def options(c, state):
    """For options.py: the stations worth enlarging now."""
    from options import Option
    if proving(): return []  # first see that trains get through the last one
    return [Option('station', r['reason'], r['price'], r['gain'], 0, 'stations', {'job': r['job'], 'line': r['line']}, must=r.get('must', False)) for r in status(c, state) if r['advice'] == 'enlarge' and r['soon'] >= WARN]  # only a crowded one: a year with three sources earned no more after it


def room(plan, trip, tiles=3, speed=112):
    """Trains that both stations of a line can handle together without becoming too full. trip: days for a round trip."""
    return int(min(capacity(s.get('kind') or 'old', s['platforms'], tiles, speed) for s in plan['stations']) * WARN * trip / 30.4)


def prices(c, plan, which):
    """Every stage of a station with its price from today's situation and the trains a month it handles (3-tile, 7-tile)."""
    shape = design(c, plan, which); info = plan['stations'][which]; out = []
    for i in range(next_stage(info, shape), len(shape['stages'])):
        job = plan_stage(c, plan, which, shape, i); n = len(shape['stages'][i])
        out.append({'stage': i, 'platforms': n, 'length': shape['full_length'], 'kind': shape['kind'], 'price': job['price'], 'month': [round(capacity(shape['kind'], n, t), 1) for t in (3, 7)]})
    return out


def do(c, option, state=None):
    """Build an option. Returns what was spent. Nothing is touched when the whole price cannot be paid from what lies above the reserve."""
    from world import World
    world = World(c); job = option.data['job']; sid = str(job['station']); free = max(0, world.money - world.reserve)
    if config.STOP.exists(): raise Halt('stopped', 'data/STOP exists')
    if job['price'] > free: raise Halt('budget', f"enlarging costs {job['price']:,}, there is {free:,} above the reserve")
    n = notes(); n.setdefault(sid, {})['job'] = job | {'line': option.data['line']}; keep(n)
    return finish(c, sid, world)


def unfinished(): return [sid for sid, q in notes().items() if 'job' in q] + [sid for sid in first_rings() if 'job' not in notes().get(sid, {})]


def first_rings():
    """Stations of earlier versions: the return track joins too late to turn into the depot, or new trains have no depot before the entry."""
    f = config.DATA / 'play.json'; state = json.loads(f.read_text(encoding='utf-8')) if f.exists() else {'lines': []}
    return {str(sid): (line, which, plan) for sid, (line, which, plan) in places(state).items() if (s := plan['stations'][which]).get('kind') == 'through' and (s.get('ring') != 2 or which == 0 and 'service' not in s)}


def mend(c, sid, world):
    """Lead the return track of such a station into the departing lane one tile earlier, so that every train can turn into the depot, and add the entry depot."""
    line, which, plan = first_rings()[str(sid)]; info = plan['stations'][which]; place = Place(info); land = Land(c, place); rt = plan['railtype']
    pieces = return_track(info['high']); new = {place.at(*q[0]) for q in pieces if q[0][1] > 1 and q[0][1] <= info['high']}
    for t in new:
        if not land.free(t) and land[t][0] >> 4 != planner.RAIL: raise NoRoom(f'{t} is not free')
    steps = levelling(land, {t for t in new if land.free(t)}, land[tuple(info['tile'])][8])[0]
    gate, lane, after = entry_depot(c, plan, which, info, land)
    # From the lane outwards: the new way opens only with its last piece.
    track = json.loads(json.dumps(steps + place.steps(pieces, rt, 'station_' + 'ab'[which]) + gate, default=w.plain)); cost = price(c, track, unit_prices(c, land, rt))
    b = Crew(c, int(cost * 1.25 + 2_000), company=config.COMPANY, server=config.SERVER, live=True, dry_run=False, reserve=0, log_file=config.DATA / f'build_log_{config.PORT}.jsonl', stop_file=config.STOP)
    b.railtype = rt; ring = pieces_through(info['length'], info['rows'], info['high'])
    known = [((u, v), a, z, 0) for u in (2, 3) for v in range(1, info['high'] + 2) for a, z in ((M, F), (M, M), (F, M), (F, F))]
    b.use({'steps': place.steps([q for part in ring.values() for q in part] + THROAT + known, rt, '') + lane + [s for s in track if s['name'] == 'track']})
    r = b.build({'steps': track})
    if r['status'] != 'done': raise Halt(r['status'], f"return track: {r.get('reason')}", tile=r.get('avoid'))
    after = json.loads(json.dumps(after | {'ring': 2}, default=w.plain))
    if bad := cut_off(c, after): raise Halt('failed', f'the new way out does not lead everywhere: {bad}')
    record({'before': info, 'after': after}); n = notes(); n.setdefault(str(sid), {})['proof'] = {}; keep(n)
    w.log(f"{info['town']}: trains can reach the depots, spent {b.spent:,}"); return b.spent


def finish(c, sid, world=None):
    """Build a stage that was written down, from the start or after an interruption, then record the new station in the files of its lines."""
    from world import World
    world = world or World(c)
    if 'job' not in notes().get(str(sid), {}): return mend(c, sid, world)
    job = notes()[str(sid)]['job']; f = config.DATA / f"line_{job['line']}.json"; plan = json.loads(f.read_text(encoding='utf-8'))
    b = Crew(c, int(job['price'] * 1.25 + 2_000), company=config.COMPANY, server=config.SERVER, live=True, dry_run=False, reserve=int(world.reserve),
             log_file=config.DATA / f'build_log_{config.PORT}.jsonl', stop_file=config.STOP)
    try: spent = build_stage(b, plan, job)
    except Halt as h:
        n = notes(); q = n[str(sid)]; tries = q['job']['tries'] = q['job'].get('tries', 0) + 1
        # Refused before anything of it was joined to the tracks, or hopeless: an open job keeps all rails that hang together with it from ever becoming modern.
        if h.status == 'failed' and (h.reason.startswith(('land:', 'platforms:')) or tries >= TRIES):
            q.pop('job'); q['refused'] = {'tick': world.status['tick'], 'why': h.reason}; w.log(f"{job['after']['town']} stays as it is: {h.reason}")
        keep(n); raise
    record(job); n = notes(); q = n[str(sid)]; q.pop('job'); q.pop('refused', None); q.pop('meter', None); q['proof'] = {}; q['spent'] = q.get('spent', 0) + spent; keep(n)
    w.log(f"{job['after']['town']}: {job['after']['platforms']} platforms of {job['after']['length']} tiles, spent {spent:,}"); return spent


def record(job):
    """The new size in the plan and main line files of every line that ends here."""
    old, new = job['before'], job['after']
    for f in [*config.DATA.glob('line_*.json'), *config.DATA.glob('mainline_*.json')]:
        d = json.loads(f.read_text(encoding='utf-8')); hit = False
        for i, s in enumerate(d.get('stations', [])):
            if s['tile'] == old['tile'] and s['exit'] == old['exit']: d['stations'][i] = s | new; hit = True
        if hit: tmp = f.with_suffix('.tmp'); tmp.write_text(json.dumps(d), encoding='utf-8'); tmp.replace(f)


def reserve(c, state):
    """Work out once how large each station can become and write its land down, so that no line is built over it."""
    n = notes()
    for sid, (_, which, plan) in places(state).items():
        q = n.setdefault(str(sid), {})
        if 'land' in q: continue
        try: q['shape'] = design(c, plan, which); q['land'] = sorted(reserved(plan['stations'][which] | q['shape']))
        except NoRoom as e: q['land'] = []; q['no_room'] = str(e)
    keep(n)


def give(sid, tiles):
    """Land that was kept for a station is used by platforms with tracks of their own, which are a part of it."""
    n = notes(); q = n.get(str(sid))
    if q and q.get('land'): q['land'] = [t for t in q['land'] if tuple(t) not in tiles]; keep(n)


def kept_land(but=None):
    """Tiles to keep free for later stages of all stations. but: the station that asks, which may use its own."""
    return {tuple(t) for sid, q in notes().items() if sid != str(but) for t in q.get('land', [])}
