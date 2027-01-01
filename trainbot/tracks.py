"""Reads running lines from the map and plans links between one-way tracks. Pure computation: it builds nothing.

A line is a pair of stations whose trains run between them. Its track is followed on the live map, so no plan files are needed.
Rules of a link: it leaves one track and joins another, never crosses a track on the level (it bridges over), its first signal is a
full train length behind the switch and its last one right before the merge, so a waiting train never stands on a main line.
Lengths are travel time in straight-tile units: a corner (half) tile counts 2/3.
"""
import heapq
from collections import Counter

import numpy as np
from numba import njit

import planner
from builder import SIGNAL_BIT, SIGNAL_MASK
from planner import DEEP, DUG, DX, DY, EARLY, HEAD, MAX_SPAN, RUN, SIDES, SLOPE_OK, TRACK, TREES

RAIL, ROAD, STATION, BRIDGE = 1, 2, 5, 9
NEVER = 1e9
CROSS = 90  # price of any bridge or tunnel, in tenths of a tile, besides its length: around a small town there is a better way than over or under it
BEND = 16   # price in tenths for every tile that a bend comes too early after the last one, see RUN
APART = 5   # added price per tile, in tenths, for a track that does not run beside the other one of its branch


def heading(d, e):
    """Eighths; d is the edge direction we came in with, e the one we leave with."""
    return (2 * d + (e - d + 1) % 4 - 1) % 8


def turn8(a, b): return min((a - b) % 8, (b - a) % 8)
def length(p): return p['span'] + 2 if p['kind'] != 'track' else 1 if p['d'] == p['e'] else 2 / 3
def halves(pieces):
    """A way in steps of half a tile, the length of one wagon: [(heading, tile)]."""
    return [(heading(p['d'], p['e']), tuple(p['tile'])) for p in pieces for _ in range(units(p) // 8)]


def curve_speed(H):
    """km/h that the game allows a train that lies over these half tiles, or None without a limit (train_cmd.cpp, GetCurveSpeedLimit, on plain rails)."""
    turns = [(i, (H[i + 1] - H[i] + 4) % 8 - 4) for i in range(len(H) - 1) if H[i] != H[i + 1]]; gaps = [b - a for (a, _), (b, _) in zip(turns, turns[1:])]
    if any(abs(k) > 1 for _, k in turns): return 61
    if gaps and min(gaps) <= 1: return 88
    if not gaps or len(turns) == 2 and turns[0][1] != turns[1][1]: return None
    return 232 - (13 - max(1, min(12, sum(gaps) // len(gaps)))) ** 2


def tight(pieces, wagons, speed):
    """Places where a train of so many vehicles has to go slower than `speed` in the bends: [(tile, km/h)], one for each slow stretch."""
    U, out, slow = halves(pieces), [], None
    for i in range(len(U)):
        v = curve_speed([h for h, _ in U[i:i + wagons]])
        if v is None or v >= speed: slow = None
        elif slow is None: slow = [U[i][1], v]; out.append(slow)
        else: slow[1] = min(slow[1], v)
    return [tuple(s) for s in out]


def total(pieces): return float(sum(length(p) for p in pieces))
def units(p): return 16 * (p['span'] + 2) if p['kind'] != 'track' else 16 if p['d'] == p['e'] else 8


# -- reading the map -------------------------------------------------------
class Railway:
    """Our own rail on the map, as one-way moves."""

    def __init__(self, grid, company, stations):
        self.g = {k: grid[k] for k in ('type', 'm1', 'm2', 'm3', 'm5', 'z')}
        self.me, self.stations = company, {s['id']: s for s in stations}
        self.h, self.w = grid['type'].shape
        self.at = {}
        for s in stations:
            for x0, y0, w_, h_ in ((*s['tile'], s['w'], s['h']), *s.get('parts', [])):
                if x0 >= self.w or y0 >= self.h: continue  # a station without rail
                for x in range(x0, x0 + w_):
                    for y in range(y0, y0 + h_):
                        if self.kind(x, y) == STATION and self.own(x, y) and int(self.g['m2'][y, x]) == s['id']: self.at[x, y] = s['id']

    def kind(self, x, y): return int(self.g['type'][y, x]) >> 4
    def own(self, x, y): return int(self.g['m1'][y, x]) & 31 == self.me

    def rails(self, x, y):
        """Track numbers on a plain rail or crossing tile of ours."""
        k, m5 = self.kind(x, y), int(self.g['m5'][y, x])
        if not self.own(x, y): return ()
        if k == RAIL and m5 >> 6 < 2: return tuple(i for i in range(6) if m5 >> i & 1)
        if k == ROAD and m5 >> 6 == 1: return (0 if m5 & 1 else 1,)  # rail runs across the road
        return ()

    def signal(self, x, y, track):
        """Bits of the signals on this track, 0 when there are none."""
        return int(self.g['m3'][y, x]) >> 4 & SIGNAL_MASK[track] if self.kind(x, y) == RAIL and int(self.g['m5'][y, x]) >> 6 == 1 else 0

    def other_end(self, x, y, d):
        """(tile, tiles in between) of the far head of our bridge or tunnel."""
        m5, z = int(self.g['m5'][y, x]), int(self.g['z'][y, x])
        for n in range(1, 130):
            u, v = int(x + DX[d] * n), int(y + DY[d] * n)
            if not (0 <= u < self.w and 0 <= v < self.h): return None
            if self.kind(u, v) != BRIDGE: continue
            q = int(self.g['m5'][v, u])
            if q & 0x80 == m5 & 0x80 and q & 3 == (d + 2) % 4 and (m5 & 0x80 or int(self.g['z'][v, u]) == z): return (u, v), n - 1

    def moves(self, x, y, d, last):
        """Pieces a train can take when it enters tile (x, y) in direction d; `last` is its heading."""
        k = self.kind(x, y)
        if k == BRIDGE:
            m5 = int(self.g['m5'][y, x])
            if not self.own(x, y) or m5 & 3 != d or m5 >> 2 & 3 or turn8(last, 2 * d) > 1: return
            far = self.other_end(x, y, d)
            if far: yield {'kind': 'bridge' if m5 & 0x80 else 'tunnel', 'tile': (x, y), 'end': far[0], 'span': far[1], 'd': d, 'e': d}
            return
        for t in self.rails(x, y):
            for e in range(4):
                if TRACK[d, e] != t or turn8(last, heading(d, e)) > 1: continue
                s = self.signal(x, y, t)
                if s and not s & SIGNAL_BIT[t, e]: continue  # a one-way signal facing us
                yield {'kind': 'track', 'tile': (x, y), 'track': t, 'd': d, 'e': e} | ({'crossing': True} if k == ROAD else {})

    def routes(self, sid):
        """Shortest way out of station `sid` to every station next to it: {station: pieces}."""
        heap, seen, parent, out, n = [], {}, {}, {}, 0
        for (x, y), s in self.at.items():
            if s != sid: continue
            axis = int(self.g['m5'][y, x]) & 1
            for d in (axis, axis + 2):
                u, v = int(x + DX[d]), int(y + DY[d])
                if self.at.get((u, v)) != sid: heap.append((0., n, (u, v, d, 2 * d), None, None)); n += 1
        heapq.heapify(heap)
        while heap:
            c, _, q, was, p = heapq.heappop(heap)
            if q in seen: continue
            seen[q], parent[q] = c, (was, p); x, y, d, last = q
            if not (0 <= x < self.w and 0 <= y < self.h): continue
            s = self.at.get((x, y))
            if s is not None:
                if s != sid and s not in out and int(self.g['m5'][y, x]) & 1 == d % 2:
                    P = []
                    while parent[q][0] is not None: P.append(parent[q][1]); q = parent[q][0]
                    out[s] = P[::-1]
                continue
            for p in self.moves(x, y, d, last):
                a = p.get('end', p['tile']); e = p['e']
                heapq.heappush(heap, (c + length(p), n, (int(a[0] + DX[e]), int(a[1] + DY[e]), e, heading(d, e)), q, p)); n += 1
        return out


class Line:
    """A running line: stations a and b, pieces of both directions, and its trains."""

    def __init__(self, a, b, names, out, back, trains):
        self.a, self.b, self.names, self.trains, self.unsure = a, b, names, trains, 0
        self.ways = {'out': out, 'back': back}

    id = property(lambda s: f'{s.a}-{s.b}')
    name = property(lambda s: ' - '.join(s.names))
    single = property(lambda s: bool({(p['tile'], p.get('track')) for p in s.ways['out']} & {(p['tile'], p.get('track')) for p in s.ways['back']}))  # one track for both ways
    length = property(lambda s: sum(total(p) for p in s.ways.values()))


def groups(vehicles):
    """{(station, station): [trains]} by their orders. An older client does not tell orders; then by the stations that trains with shared orders were last seen at."""
    by, out = {}, {}
    for v in vehicles:
        if v['primary']: by.setdefault(v['shared'], []).append(v)
    for vs in by.values():
        st = set(vs[0]['stops']) if 'stops' in vs[0] else {v['last_station'] for v in vs} - {65535}
        out.setdefault(tuple(sorted(st)), []).extend(vs)
    return out


def trains_of(a, b, vehicles, hubs=(), memory=None):
    """Trains of line a-b now. Ids change when a train is renewed, so they are never stored.
    Only for a client that does not tell orders: hubs are stations several lines use, where one call says too little; memory is a dict kept
    by the caller to learn over several looks."""
    known = {} if memory is None else memory
    for v in vehicles:
        if v['primary'] and 'stops' in v: known[v['shared']] = set(v['stops'])
        elif v['primary'] and v['last_station'] != 65535: known.setdefault(v['shared'], set()).add(v['last_station'])
    told = {v['shared'] for v in vehicles if 'stops' in v}
    mine = {g for g, st in known.items() if st <= {a, b} and (len(st) == 2 or st and g not in told and not st & set(hubs))}
    return [v for v in vehicles if v['primary'] and v['shared'] in mine]


def line_between(railway, a, b, trains=()):
    """The line between two stations as it lies on the map, or None."""
    out, back = railway.routes(a).get(b), railway.routes(b).get(a); n = {k: v['name'] for k, v in railway.stations.items()}
    return Line(a, b, (n[a], n[b]), out, back, list(trains)) if out and back else None


def read_lines(grid, company, stations, vehicles):
    """(railway, lines, reasons why other groups of trains are left out)."""
    R = Railway(grid, company, stations); names = {s['id']: s['name'] for s in stations}
    lines, odd, routes, unsure, G = {}, [], {}, {}, groups(vehicles)
    def way(s):
        if s not in routes: routes[s] = R.routes(s)
        return routes[s]
    for st, vs in G.items():
        if not st: odd.append(f'{len(vs)} new trains that have not called anywhere yet'); continue
        what = f"{len(vs)} trains last at {', '.join(names.get(s, '?') for s in st)}"
        if any(s not in names for s in st): odd.append(f'{what}: station is gone'); continue
        if len(st) == 1:
            pair = sorted({(min(st[0], q), max(st[0], q)) for q in way(st[0]) if st[0] in way(q)})
            if len(pair) != 1:
                odd.append(f'{what}: other end not known yet'); unsure[st[0]] = unsure.get(st[0], 0) + len(vs); continue
            st = pair[0]
        if len(st) != 2: odd.append(f'{what}: more than two stations'); continue
        a, b = st
        if b not in way(a) or a not in way(b): odd.append(f'{what}: no closed two-way route'); continue
        if (a, b) in lines: lines[a, b].trains += vs
        else: lines[a, b] = Line(a, b, (names[a], names[b]), way(a)[b], way(b)[a], list(vs))
    for l in lines.values(): l.unsure = unsure.get(l.a, 0) + unsure.get(l.b, 0)
    return R, list(lines.values()), odd


# -- planning links --------------------------------------------------------
@njit(cache=True)
def _mouth(free, slope, z, x, y, d, level):
    """Can the land sink one step between this tile and the next one in direction d, with nothing beside it that stands in the way?"""
    h, w = free.shape
    ax, ay = (-1, 0, 1, 0)[d], (0, 1, 0, -1)[d]
    for u in (0, 1):
        for v in (-1, 0, 1):
            i, j = x + ax * u + ay * v, y + ay * u + ax * v
            if not (1 <= i < w - 1 and 1 <= j < h - 1) or not free[j, i] or slope[j, i] or z[j, i] != level:
                return False
    return True


@njit(cache=True)
def _search(free, over, slope, z, trees, track, slope_ok, head, max_span, dry, under, starts, goal, box, limit):
    """As planner._search, but from many starts (x, y, d, rel, cost, tiles since the last bend) to many goals; trees: added price per tile; goal[y, x, d*3+rel] >= 0 is the cost of ending there."""
    ddx = (-1, 0, 1, 0)
    ddy = (0, 1, 0, -1)
    h, w = free.shape
    per = 12 * RUN
    best = np.full(h * w * per, 2**31 - 1, np.int32)
    parent = np.full(h * w * per, -1, np.int32)
    span = np.zeros(h * w * per, np.int8)
    done = np.zeros(h * w * per, np.bool_)
    gx0, gy0, gx1, gy1 = box

    def est(x, y):
        a, b = max(gx0 - x, 0, x - gx1), max(gy0 - y, 0, y - gy1)
        return 14 * min(a, b) + 10 * abs(a - b)
    heap = [(0, 0)]
    heap.pop()
    for k in range(len(starts)):
        x, y, d, rel, c, run = starts[k]
        s = (y * w + x) * per + (d * 3 + rel) * RUN + run
        if c < best[s]:
            best[s] = c
            heapq.heappush(heap, (int(c + est(x, y)), int(s)))
    pops, bs, bc = 0, -1, 2**31 - 1
    while heap:
        f, s = heapq.heappop(heap)
        if bs >= 0 and f >= bc:
            break
        if done[s]:
            continue
        done[s] = True
        pops += 1
        if pops > limit:
            return -1, parent, span
        t, r = divmod(s, per)
        y, x = divmod(t, w)
        r, run = divmod(r, RUN)
        d, rel = divmod(r, 3)
        rel -= 1
        g = best[s]
        q = goal[y, x, d * 3 + rel + 1]
        if q >= 0:
            c = g + q + BEND * (RUN - 1 - run)
            if c < bc:
                bc, bs = c, s
            continue
        if not free[y, x]:
            continue
        for turn in (0, 1, -1):
            bend = abs(turn - rel)
            if bend > 1:
                continue
            e = (d + turn) % 4
            if not slope_ok[slope[y, x]] >> track[d, e] & 1:
                continue
            c = (10 if turn == 0 else 7) + (3 if slope[y, x] else 0) + trees[y, x]
            nrun = min(run + 1, RUN - 1)
            if bend:
                c += 3 + BEND * (RUN - 1 - run)
                nrun = 0
            nx, ny = x + ddx[e], y + ddy[e]
            if not (0 <= nx < w and 0 <= ny < h):
                continue
            ns = (ny * w + nx) * per + (e * 3 - turn + 1) * RUN + nrun
            if g + c < best[ns]:
                best[ns], parent[ns], span[ns] = g + c, s, 0
                heapq.heappush(heap, (int(g + c + est(nx, ny)), int(ns)))
        # tunnel: this tile slopes up ahead and the way comes out where the land is as low again; what stands on top does not matter
        if slope[y, x] == SIDES[d] and True:
            for n in range(1, DEEP + 2):
                ex, ey = x + ddx[d] * n, y + ddy[d] * n
                nx, ny = ex + ddx[d], ey + ddy[d]
                if not (0 <= nx < w and 0 <= ny < h):
                    break
                if under[ey, ex] >> z[y, x] & 1:
                    break
                if z[ey, ex] != z[y, x]:
                    continue
                if n == 1 or slope[ey, ex] != SIDES[(d + 2) % 4] or not free[ey, ex]:
                    break
                bend = abs(rel)
                c = CROSS + 12 * (n + 1) + 30 * max(0, n - 7)
                nrun = min((0 if bend else run) + n + 1, RUN - 1)
                if bend:
                    c += 3 + BEND * (RUN - 1 - run)
                ns = (ny * w + nx) * per + (d * 3 + 1) * RUN + nrun
                if g + c < best[ns]:
                    best[ns], parent[ns], span[ns] = g + c, s, 1 - n
                    heapq.heappush(heap, (int(g + c + est(nx, ny)), int(ns)))
                break
        # tunnel under flat land: the land sinks one step right before something that stands in the way
        shut = past = False
        if slope[y, x] == 0 and dry[y, x]:
            for k in range(2, EARLY + 2):
                i, j = x + k * ddx[d], y + k * ddy[d]
                shut |= 0 <= i < w and 0 <= j < h and not free[j, i]
        if shut and _mouth(free, slope, z, x, y, d, z[y, x]):
            for n in range(2, DEEP + 2):
                ex, ey = x + ddx[d] * (n + 1), y + ddy[d] * (n + 1)
                nx, ny = ex + 2 * ddx[d], ey + 2 * ddy[d]
                if not (0 <= nx < w and 0 <= ny < h) or z[ey - ddy[d], ex - ddx[d]] < z[y, x] or under[ey - ddy[d], ex - ddx[d]] >> (z[y, x] - 1) & 1:
                    break
                past |= not free[ey - ddy[d], ex - ddx[d]]
                if not past or not dry[ey, ex] or not _mouth(free, slope, z, ex, ey, d, z[y, x]):
                    continue
                bend = abs(rel)
                c = CROSS + 12 * (n + 1) + 5 * max(0, n - 7)
                nrun = min((0 if bend else run) + n + 3, RUN - 1)
                if bend:
                    c += 3 + BEND * (RUN - 1 - run)
                ns = (ny * w + nx) * per + (d * 3 + 1) * RUN + nrun
                if g + c < best[ns]:
                    best[ns], parent[ns], span[ns] = g + c, s, 1 - n - DUG
                    heapq.heappush(heap, (int(g + c + est(nx, ny)), int(ns)))
                break
        base = head[slope[y, x], (d + 2) % 4]
        if base < 0:
            continue
        base += z[y, x]
        bend = abs(rel)
        for n in range(1, max_span + 1):
            mx, my = x + ddx[d] * n, y + ddy[d] * n
            if not (0 <= mx < w and 0 <= my < h) or not over[my, mx]:
                break
            if z[my, mx] + (0 if slope[my, mx] == 0 else 1 if slope[my, mx] < 16 else 2) > base:
                break
            ex, ey = mx + ddx[d], my + ddy[d]
            nx, ny = ex + ddx[d], ey + ddy[d]
            if not (0 <= nx < w and 0 <= ny < h):
                break
            if not free[ey, ex] or head[slope[ey, ex], d] < 0 or z[ey, ex] + head[slope[ey, ex], d] != base:
                continue
            c = CROSS + 30 + 14 * (n + 2)
            nrun = min((0 if bend else run) + n + 2, RUN - 1)
            if bend:
                c += 3 + BEND * (RUN - 1 - run)
            ns = (ny * w + nx) * per + (d * 3 + 1) * RUN + nrun
            if g + c < best[ns]:
                best[ns], parent[ns], span[ns] = g + c, s, n
                heapq.heappush(heap, (int(g + c + est(nx, ny)), int(ns)))
    return bs, parent, span


def crooked(H):
    """Price of a switch, by the headings of the track through it one after another: its first two bends are too close together when a train is in both at once."""
    at = [k for k in range(1, min(len(H), 2 * RUN)) if H[k] != H[k - 1]][:2]
    return BEND * max(0, RUN - at[1] + at[0]) if len(at) == 2 else 0


def near(mask, n):
    out = mask.copy()
    for _ in range(n):
        p = np.pad(out, 1); out = p[1:-1, 1:-1] | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
    return out


class Net:
    """The map with one-way tracks on it; links are planned on it one after another and keep clear of each other."""

    limit = 25_000_000  # steps of one search

    def __init__(self, grid, company, blocked=(), keep=0, train=7, max_span=None):
        """keep: tiles that links stay away from roads, houses and foreign rail. train: longest train in tiles."""
        self.grid, self.L, self.max_span = grid, train, max_span or MAX_SPAN
        self.kind, self.free, self.over = planner.masks(grid, blocked)
        road = (self.kind == ROAD) & (grid['m5'] >> 6 != 1); foreign = (self.kind == RAIL) & (grid['m1'] & 31 != company)
        if keep: self.free &= ~near(road | foreign | (self.kind == planner.HOUSE), keep)
        self.trees = (self.kind == TREES).astype(np.int64); self.dry = planner.dry(grid); self.under = planner.below(grid)
        self.town = near(road | (self.kind == planner.HOUSE), 2)  # a gap here could be built over by a town
        self.lines, self.busy, self.links = {}, {}, []

    def snapshot(self): return self.free.copy(), self.over.copy(), dict(self.lines), dict(self.busy), list(self.links), self.dry.copy(), self.under.copy()
    def restore(self, k): self.free, self.over, self.lines, self.busy, self.links = k[0].copy(), k[1].copy(), dict(k[2]), dict(k[3]), list(k[4]); self.dry, self.under = k[5].copy(), k[6].copy()

    def add_line(self, name, pieces):
        """An existing track. Its ends (station throats, depots) and every tile with a signal or a second track are no place for a switch."""
        g = self.grid
        for p in pieces:
            x, y = p['tile']
            if p['kind'] != 'track': continue
            if self.kind[y, x] == RAIL and g['m5'][y, x] >> 6 == 1: self.busy[p['tile']] = 'signal'
            elif self.kind[y, x] != RAIL or bin(int(g['m5'][y, x]) & 63).count('1') != 1: self.busy[p['tile']] = 'junction'
        n = len(pieces); throat = lambda R: max((i for i in R if self.busy.get(pieces[i]['tile']) == 'junction' and min(i, n - 1 - i) < 14), default=None)
        lo, hi = throat(range(min(14, n))), max(0, n - 14)
        first = next((i for i in range(hi, n) if self.busy.get(pieces[i]['tile']) == 'junction'), n - 1)
        ends = [p.get('end', p['tile']) for p in pieces]
        self.lines[name] = {'pieces': pieces, 'pos': np.cumsum([length(p) for p in pieces]), 'xy': np.array([p['tile'] for p in pieces]), 'ends': ends,
                            'lo': max(8, (lo or 0) + 2), 'hi': min(n - 8, first - 1)}

    # -- searching
    def find(self, starts, goals, margin, limit=25_000_000):
        """starts: [(x, y, d, rel, cost, tag)], goals: {(x, y, d, rel): (cost, tag)}; rel is previous heading - 2d + 1."""
        if not starts or not goals: return None
        xs, ys = [q[0] for q in starts] + [q[0] for q in goals], [q[1] for q in starts] + [q[1] for q in goals]; h, w = self.free.shape
        low = min(q[4] for q in starts)
        x0, x1, y0, y1 = max(0, min(xs) - margin), min(w, max(xs) + margin + 1), max(0, min(ys) - margin), min(h, max(ys) + margin + 1)
        cut = np.s_[y0:y1, x0:x1]; G = np.full((y1 - y0, x1 - x0, 12), -1, np.int32)
        for (x, y, d, r), (c, _) in goals.items(): G[y - y0, x - x0, d * 3 + r] = c
        S = np.array([[x - x0, y - y0, d, r, c - low, RUN - 1 if tag is None else 0] for x, y, d, r, c, tag in starts], np.int64); a = np.array([g[:2] for g in goals])
        C = lambda m: np.ascontiguousarray(m[cut])
        st, parent, span = _search(C(self.free), C(self.over), C(self.grid['slope']).astype(np.int64), C(self.grid['z']).astype(np.int64), C(self.trees), TRACK, SLOPE_OK, HEAD,
                                   self.max_span, C(self.dry), C(self.under), S, G, (int(a[:, 0].min() - x0), int(a[:, 1].min() - y0), int(a[:, 0].max() - x0), int(a[:, 1].max() - y0)), limit)
        if st < 0: return None
        per, cw, chain, q = 12 * RUN, x1 - x0, [], int(st)
        while q >= 0:
            t, r = divmod(q, per); chain.append((t % cw + x0, t // cw + y0, r // RUN // 3, r // RUN % 3, int(span[q]))); q = int(parent[q])
        chain.reverse(); P = []
        for (x, y, d, _, _), (_, _, e, _, n) in zip(chain, chain[1:]):
            if n <= -DUG:
                m = -n - DUG; near, a, b, far = [planner.step((x, y), d, k) for k in (0, 1, m + 2, m + 3)]; t = lambda q: {'kind': 'track', 'tile': q, 'track': int(TRACK[d, d]), 'd': d, 'e': d}
                P += [t((x, y)), {'kind': 'tunnel', 'tile': a, 'end': b, 'span': m, 'd': d, 'e': d, 'dig': [planner.sink(self.grid, near, a, d, 1), planner.sink(self.grid, far, b, d, 1)]}, t(far)]
            elif n: m = abs(n); P.append({'kind': 'bridge' if n > 0 else 'tunnel', 'tile': (x, y), 'end': (int(x + DX[d] * (m + 1)), int(y + DY[d] * (m + 1))), 'span': m, 'd': d, 'e': d})
            else: P.append({'kind': 'track', 'tile': (x, y), 'track': int(TRACK[d, e]), 'd': d, 'e': e})
        return (P, next(q[5] for q in starts if q[:4] == chain[0][:4]), goals[chain[-1][:4]][1]) if P else None

    def _ok(self, p):
        x, y = p['tile']
        return p['kind'] == 'track' and p['tile'] not in self.busy and self.grid['slope'][y, x] == 0

    def leave(self, line, lo=None, hi=None, cost=None, cut=False):
        """Every way to branch off `line`. cut: only where the next old piece is plain, so that it can be taken out and put back."""
        T = self.lines[line]; P = T['pieces']; out = []
        for i in range(max(lo or 0, T['lo'], 1), min(hi or len(P), T['hi'])):
            p, n = P[i], P[i + 1]
            if not self._ok(p) or P[i - 1]['kind'] != 'track' or P[i - 1]['tile'] in self.busy: continue
            if cut and not (n['kind'] == 'track' and n['tile'] not in self.busy and not self.town[n['tile'][1], n['tile'][0]]): continue
            room = 0  # a train waiting at the next signal should clear the switch
            for q in P[i + 1:i + 30]:
                room += units(q) / 16
                if self.busy.get(q['tile']) == 'signal' or room > self.L: break
            c = (10 * cost[i] if cost is not None else 0) + 40 * max(0, self.L + 1 - room)
            past = [heading(q['d'], q['e']) for q in P[i - 1:max(0, i - 2 * RUN):-1]]
            for t in (-1, 0, 1):
                e = (p['d'] + t) % 4; hd = (2 * p['d'] + t) % 8
                if e == p['e'] or turn8(heading(P[i - 1]['d'], P[i - 1]['e']), hd) > 1: continue
                x, y = int(p['tile'][0] + DX[e]), int(p['tile'][1] + DY[e])
                if self.free[y, x]:
                    out.append((x, y, int(e), 1 - t, int(c) + crooked([hd, *past]), (line, i, {'kind': 'track', 'tile': p['tile'], 'track': int(TRACK[p['d'], e]), 'd': p['d'], 'e': int(e)})))
        return out

    def join(self, line, lo=None, hi=None, cost=None):
        """Every way to merge into `line`."""
        T = self.lines[line]; P = T['pieces']; out = {}
        for i in range(max(lo or 0, T['lo'], 1), min(hi or len(P), T['hi'])):
            p, n = P[i], P[i + 1]
            if not self._ok(p) or n['kind'] != 'track' or n['tile'] in self.busy: continue
            ahead = [heading(q['d'], q['e']) for q in P[i + 1:i + 2 * RUN]]
            for t in (-1, 0, 1):
                d = (p['e'] - t) % 4; hd = (2 * d + t) % 8
                if d == p['d'] or (d + 2) % 4 == p['e'] or turn8(heading(n['d'], n['e']), hd) > 1: continue
                q = {'kind': 'track', 'tile': p['tile'], 'track': int(TRACK[d, p['e']]), 'd': int(d), 'e': p['e']}
                for rel in (0, 1, 2):
                    if abs(rel - 1 - t) <= 1: out[(*p['tile'], int(d), rel)] = ((int(10 * cost[i]) if cost is not None else 0) + crooked([(2 * d + rel - 1) % 8, hd, *ahead]), (line, i, q))
        return out

    def beside(self, link):
        """Price per tile that keeps the other track next to this one, as people build: together around a town instead of one on each side."""
        m = np.zeros(self.free.shape, bool); h, w = m.shape
        for p in self.lines[link]['pieces']:
            for k in range(p.get('span', -2) + 2 or 1):
                for e in {int(p['d']), int(p['e'])}:
                    for off in range(1, 3):  # only on its left, where the other track lies at the station too: on the right it would have to cross this one
                        x, y = int(p['tile'][0] + DX[p['d']] * k + DX[(e + 3) % 4] * off), int(p['tile'][1] + DY[p['d']] * k + DY[(e + 3) % 4] * off)
                        if 0 <= x < w and 0 <= y < h: m[y, x] = True
        return self.trees + np.where(m, 0, APART)

    def link(self, name, starts, goals, margins=(60,), beside=None):
        """Find and lay a link. Returns it or None. A start or goal tag is (line, piece index, switch piece) or None for a station. beside: the link that it should follow."""
        if beside:
            old, self.trees = self.trees, self.beside(beside)
            try: return self.link(name, starts, goals, margins)
            finally: self.trees = old
        for m in margins:
            f, o = self.free, self.over; self.free, self.over = f.copy(), o.copy(); got = None
            for _ in range(12):  # a link must not cross itself
                got = self.find(starts, goals, m, self.limit)
                bad = got and planner.self_clash(got[0])
                if not bad: break
                self.free[bad[1], bad[0]] = self.over[bad[1], bad[0]] = False; got = None
            self.free, self.over = f, o
            if got: break
        if not got: return None
        P, a, z = got
        for p in P:
            if p['kind'] == 'tunnel':
                (x0, x1), (y0, y1) = (sorted((p['tile'][k], p['end'][k])) for k in (0, 1)); level = p['dig'][0][2] if p.get('dig') else int(self.grid['z'][p['tile'][1], p['tile'][0]])
                self.under[y0:y1 + 1, x0:x1 + 1] |= 1 << level; self.dry[max(0, y0 - 2):y1 + 3, max(0, x0 - 2):x1 + 3] = False
            (x, y), d = p['tile'], p['d']; self.free[y, x] = False
            for k in range(p.get('span', -2) + 2): u, v = int(x + DX[d] * k), int(y + DY[d] * k); self.free[v, u] = self.over[v, u] = False
            for (x0, y0), (x1, y1), _ in p.get('dig', []):  # nothing flat comes beside the mouth of a tunnel any more, and no switch on the slope before it
                self.free[y0 - 1:y1 + 1, x0 - 1:x1 + 1] = False; self.busy.update({(i, j): 'slope' for i in range(x0 - 1, x1 + 1) for j in range(y0 - 1, y1 + 1)})
        for j in (a, z):
            if j: self.busy[j[2]['tile']] = 'junction'
        L = {'pieces': P, 'pos': np.cumsum([length(p) for p in P]), 'xy': np.array([p['tile'] for p in P]), 'start': a, 'end': z, 'lo': 0, 'hi': len(P)}
        self.lines[name] = L; self.links.append(name); return L

    def signals(self, name, gap):
        """Pieces of a link that get a one-way signal: none within a train length of the switch it starts at, always one right before the merge."""
        T = self.lines[name]; P = T['pieces']; pos = np.cumsum([units(p) for p in P]); full = 16 * (self.L + 1)
        first = full if T['start'] else 48; out, since = [], 0
        for i, p in enumerate(P):
            since += units(p)
            if p['kind'] == 'track' and pos[i] >= first and (since >= 16 * gap or not out): out.append(i); since = 0
        if T['end']:
            i = max((i for i in range(len(P)) if P[i]['kind'] == 'track'), default=None)
            if i is not None and pos[i] >= first and i not in out: out = [j for j in out if pos[i] - pos[j] >= full] + [i]
        else: out = [i for i in out if pos[-1] - pos[i] >= full]  # the station has its own entry signal
        return out

    def steps(self, name, railtype, gap):
        """(track steps, signal steps, first piece or None, last piece or None): the two switch pieces are separate."""
        T = self.lines[name]; P = T['pieces']; tr = lambda j: planner._track(j[2]['tile'], j[2]['track'], railtype, name) if j else None
        return (planner._line_steps(P, railtype, name), [planner._signal(P[i]['tile'], P[i]['d'], P[i]['e'], name) for i in self.signals(name, gap)],
                tr(T['start']), tr(T['end']))


def _dist(a, b):
    dx, dy = np.abs(a[:, None, 0] - b[None, :, 0]), np.abs(a[:, None, 1] - b[None, :, 1])
    return np.maximum(dx, dy) + np.minimum(dx, dy) / 3


def _bounds(g, h, D, ride):
    """on[i, k]: cost until host piece k when leaving the guest at i; off[k, q]: cost from there on when returning at q (own distance saved)."""
    return g[:, None] + D - ride * h[None], D + ride * h[None] - g[:, None]


def guess(guest, host, step=4):
    """Estimated change (negative = shorter) of one direction of a guest riding on one direction of a host, with straight links."""
    s = np.s_[9:-9:step]; g, h = guest['pos'][s], host['pos'][s]
    if len(g) < 12 or len(h) < 12: return 0.
    on, off = _bounds(g, h, _dist(guest['xy'][s], host['xy'][s]) * 1.25 + 10, 1.)
    A, B = np.minimum.accumulate(on.min(0)), np.minimum.accumulate(off.min(0)[::-1])[::-1]
    return min(0., float((A[:-6] + B[6:]).min()))


def ride(net, G, H, name, least=40, slack=150, over=.9, shortest_ride=60, fix=None):
    """Best way for line G to ride on H between two links. None when it saves less than `least`. `fix`: a split from an earlier call, which is then laid.
    over < 1 prefers riding on the main line to building new track of the same length."""
    a, b = net.lines[G], net.lines[H]; g, h = a['pos'], b['pos']; n = len(h)
    on, off = _bounds(g, h, _dist(a['xy'], b['xy']) * 1.05 + 5, over)
    on[:a['lo']] = NEVER; off[a['hi']:] = NEVER; on[:, :b['lo']] = NEVER; off[:, b['hi']:] = NEVER
    Eon, Eoff = np.minimum.accumulate(on.min(0)), np.minimum.accumulate(off.min(0)[::-1])[::-1]
    cand = sorted(range(b['lo'] + 10, b['hi'] - 10, 15), key=lambda k: Eon[k] + Eoff[k])
    cand = cand[:1] + [k for k in cand[1:] if abs(k - cand[0]) > 100][:1] if cand else []
    if not fix and (not cand or Eon[cand[0]] + Eoff[cand[0]] > -least): return None
    best = None
    for sp in ([fix] if fix else cand):
        keep = net.snapshot(); f = None
        p_ok, i_ok = on[:, :sp + 1].min(1) < Eon[sp] + slack, on.min(0) < Eon[sp] + slack
        j_ok, q_ok = off.min(0) < Eoff[sp] + slack, off[:, sp:].min(1) < Eoff[sp] + slack
        A = [w for w in net.leave(G, cost=g, cut=True) if p_ok[w[5][1]]]
        Z = {k: v for k, v in net.join(H, None, sp + 1, cost=over * (h[-1] - h)).items() if i_ok[v[1][1]]}
        one = net.link(name + ' on', A, Z)
        if one:
            p, i = one['start'][1], one['end'][1]
            A = [w for w in net.leave(H, max(sp, i + 20), None, cost=over * h) if j_ok[w[5][1]]]
            Z = {k: v for k, v in net.join(G, p + 20, None, cost=g[-1] - g).items() if q_ok[v[1][1]]}
            two = net.link(name + ' off', A, Z)
            if two:
                j, q = two['start'][1], two['end'][1]; old = float(g[q] - g[p]); links = [float(one['pos'][-1]), float(two['pos'][-1])]
                new = float(g[-1]) - old + sum(links) + float(h[j] - h[i])
                f = {'host': H, 'ride': float(h[j] - h[i]), 'links': links, 'own': float(g[-1]), 'new': new, 'switch': p, 'back_on': q, 'host_on': i, 'host_off': j, 'split': sp}
        if fix: return f
        net.restore(keep)
        if f and f['own'] - f['new'] >= least and f['ride'] >= shortest_ride and (best is None or f['new'] - (1 - over) * f['ride'] < best['new'] - (1 - over) * best['ride']): best = f
    return best
