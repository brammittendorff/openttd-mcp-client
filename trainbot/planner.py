"""Plans a two-track railway between two towns on raw OpenTTD tile data. Pure computation: it builds nothing.

Directions: 0 NE (-x), 1 SE (+y), 2 SW (+x), 3 NW (-y). Headings are eighths: 2*d straight, odd ones diagonal.
Each line is one-way. A line never uses a road tile: it bridges over, so there are no level crossings.
"""
import heapq
import json
import sys
import time

import numpy as np
from numba import njit

DX, DY = np.array([-1, 0, 1, 0]), np.array([0, 1, 0, -1])
X, Y, UPPER, LOWER, LEFT, RIGHT = range(6)
CLEAR, RAIL, ROAD, HOUSE, TREES, STATION, WATER = range(7)
CATCHMENT = 4
NAMES = ("type", "height", "m2", "m1", "m3", "m4", "m5", "slope", "z")

# Track joining the edge we enter through (opposite of d) with exit edge e; -1 is impossible.
TRACK = np.full((4, 4), -1, np.int64)
for _d in range(4):
    TRACK[_d, _d] = X if _d % 2 == 0 else Y
    for _e in ((_d + 1) % 4, (_d + 3) % 4):
        TRACK[_d, _e] = {frozenset((0, 3)): UPPER, frozenset((1, 2)): LOWER,
                         frozenset((2, 3)): LEFT, frozenset((0, 1)): RIGHT}[frozenset(((_d + 2) % 4, _e))]

# rail_cmd.cpp: tracks that need no foundation, or are valid on a levelled one, per non-steep slope.
_NOFOUND = [63, 1 << RIGHT, 1 << UPPER, 1 << X, 1 << LEFT, 0, 1 << Y, 1 << LOWER, 1 << LOWER, 1 << Y, 0, 1 << LEFT,
            1 << X, 1 << UPPER, 1 << RIGHT, 0]
_LEVEL = [0, 1 << LEFT, 1 << LOWER, 1 << Y | 1 << LOWER | 1 << LEFT, 1 << RIGHT, 63, 1 << X | 1 << LOWER | 1 << RIGHT, 63,
          1 << UPPER, 1 << X | 1 << UPPER | 1 << LEFT, 63, 63, 1 << Y | 1 << UPPER | 1 << RIGHT, 63, 63, 63]
SLOPE_OK = np.zeros(256, np.int64)
for _s in range(16):
    SLOPE_OK[_s] = _NOFOUND[_s] | _LEVEL[_s] | (3 if _s in (1, 2, 4, 8) else 0)


class PlanError(RuntimeError):
    pass


# -- loaders ---------------------------------------------------------------
def _derive(g):
    """Slope and lowest corner from the corner heights, as GetTileSlopeZ does."""
    h = g["height"].astype(np.int64)
    p = np.pad(h, ((0, 1), (0, 1)), mode="edge")
    n, w, e, s = p[:-1, :-1], p[:-1, 1:], p[1:, :-1], p[1:, 1:]
    lo = np.minimum(np.minimum(n, w), np.minimum(e, s))
    hi = np.maximum(np.maximum(n, w), np.maximum(e, s))
    g["slope"] = (w > lo) * 1 + (s > lo) * 2 + (e > lo) * 4 + (n > lo) * 8 + (hi - lo > 1) * 16
    g["z"] = lo
    return g


def grid_from_game(game):
    """Whole map from game.Game (read-only memory access). Arrays are indexed [y, x]."""
    sx, sy = game.map_size()
    base, = game.p.unpack("Q", game.tiles_addr)
    raw = np.frombuffer(game.p.read(base, sx * sy * 8), dtype=np.dtype(
        [("type", "u1"), ("height", "u1"), ("m2", "<u2"), ("m1", "u1"), ("m3", "u1"), ("m4", "u1"), ("m5", "u1")]))
    raw = raw.reshape(sy, sx)
    return _derive({k: raw[k].copy() for k in raw.dtype.names})


def grid_from_bridge(request, size):
    """Whole map through the bridge. `request` takes a request dict and returns the reply dict; size is (w, h)."""
    w, h = size
    out = np.zeros((h, w, len(NAMES)), np.int64)
    for y in range(0, h, 128):
        for x in range(0, w, 128):
            cw, ch = min(128, w - x), min(128, h - y)
            r = request({"op": "tiles", "x": x, "y": y, "w": cw, "h": ch})
            if not r.get("ok"):
                raise PlanError(f"tiles request failed: {r.get('error')}")
            out[y:y + ch, x:x + cw] = np.array(r["tiles"], np.int64).reshape(ch, cw, len(NAMES))
    return {k: out[..., i] for i, k in enumerate(NAMES)}


# -- terrain ---------------------------------------------------------------
def ground(grid):
    """Added price per tile of open land, where one tile of track counts 10. The game asks five times as much for track on farm fields and more than
    double on rocks. Half of that is counted, because a way around costs track too and makes every trip longer."""
    kind, m5 = grid["type"].astype(np.int64) >> 4, grid["m5"].astype(np.int64); what = np.where(kind == CLEAR, m5 >> 2 & 7, 0)
    return np.where(kind == TREES, 3, 0) + np.where(what == 3, 20, 0) + np.where(what == 2, 7, 0) + np.where(what == 1, 1, 0)


def below(grid):
    """The heights at which tunnels run under every tile, as bits: two at one height may not cross. grid['planned']: those that are not dug yet, [(mouth, mouth, height)]."""
    out = np.zeros(grid["type"].shape, np.int64); h, w = out.shape; rows = list(grid.get("planned", []))
    for y, x in np.argwhere((grid["type"] >> 4 == 9) & (grid["m5"] & 0x80 == 0)):
        d, level = int(grid["m5"][y, x]) & 3, int(grid["z"][y, x])
        for n in range(1, max(h, w)):
            u, v = int(x + DX[d] * n), int(y + DY[d] * n)
            if not (0 <= u < w and 0 <= v < h): break
            if int(grid["z"][v, u]) == level: rows.append(((int(x), int(y)), (u, v), level)); break
    for a, b, level in rows: out[min(a[1], b[1]):max(a[1], b[1]) + 1, min(a[0], b[0]):max(a[0], b[0]) + 1] |= 1 << level
    return out


def dry(grid):
    """Land that may sink one step: no sea near enough to flood it, and no tunnel below it."""
    sea = np.pad((grid["type"] >> 4 == WATER) & (grid["z"] == 0), 3); near = np.zeros_like(sea)
    for dy in range(-3, 4):
        for dx in range(-3, 4): near |= np.roll(sea, (dy, dx), (0, 1))
    dug = np.pad(below(grid) != 0, 2); beside = np.zeros_like(dug)
    for dy in range(-2, 3):
        for dx in range(-2, 3): beside |= np.roll(dug, (dy, dx), (0, 1))
    return ((grid["z"] >= 2) | (grid["z"] == 1) & ~near[3:-3, 3:-3]) & ~beside[2:-2, 2:-2]


def masks(grid, blocked=()):
    kind = grid["type"].astype(np.int64) >> 4
    under_bridge = (grid["type"] & 0x0C) != 0
    shore_trees = (kind == TREES) & ((grid["m2"] >> 6 & 7) == 3)
    free = ((kind == CLEAR) | (kind == TREES)) & ~shore_trees & ~under_bridge & (grid["slope"] < 16)
    depot = ((kind == ROAD) & (grid["m5"] >> 6 == 2)) | ((kind == RAIL) & (grid["m5"] >> 6 == 3))
    plain_water = (kind == WATER) & (grid["m5"] >> 4 == 0)
    over = (((kind == CLEAR) | (kind == TREES) | (kind == RAIL) | (kind == ROAD)) & ~depot | plain_water) & ~under_bridge
    free[:2], free[-3:], free[:, :2], free[:, -3:] = False, False, False, False
    for x, y in blocked:
        free[y, x] = False
        over[y, x] = False
    return kind, free, over


# -- stations --------------------------------------------------------------
class Site:
    """Terminus in local coordinates: u runs from the buffer stops to the open line, v=0 arrives, v=1 departs."""

    def __init__(self, x, y, d, length, houses, town):
        self.x, self.y, self.d, self.length, self.houses, self.town = x, y, d, length, houses, town

    def at(self, u, v):
        s = (self.d + 1) % 4
        return int(self.x + u * DX[self.d] + v * DX[s]), int(self.y + u * DY[self.d] + v * DY[s])

    def footprint(self):
        n = self.length
        return [self.at(u, v) for u in range(n + 7) for v in (0, 1)] + [self.at(n + 4, 2)]

    def runout(self, v):
        return [self.at(u, v) for u in range(self.length + 7, self.length + 11)]


WEIGHT = None


EDGE = (12, 6, 3, 9)  # the two corners at the side of a tile in each direction, as bits of the slope


def level_with(d, length):
    """Slopes on which each tile of a terminus still becomes level, on a foundation as high as its highest corner: {(u, v): table per slope}."""
    n, right, left = length, (d + 1) % 4, (d + 3) % 4
    tracks = {(u, v): [TRACK[d, d]] for u in range(n, n + 7) for v in (0, 1)}
    for at, more in (((n + 1, 0), [TRACK[d, right]]), ((n + 1, 1), [TRACK[right, d]]), ((n + 2, 1), [TRACK[d, left]]), ((n + 2, 0), [TRACK[left, d]]), ((n + 4, 1), [TRACK[d, right], TRACK[left, d]])):
        tracks[at] += more
    out = {at: np.array([s == 0 or s < 16 and all(_LEVEL[s] >> t & 1 for t in ts) for s in range(256)]) for at, ts in tracks.items()}
    ends = EDGE[d], EDGE[(d + 2) % 4]
    platform = np.array([s == 0 or s < 16 and bool(s & ends[0]) and bool(s & ends[1]) for s in range(256)])
    out |= {(u, v): platform for u in range(n) for v in (0, 1)}
    out[n + 4, 2] = np.array([s == 0 or s < 16 and bool(s & EDGE[left]) for s in range(256)])
    out |= {(n + 6, v): np.arange(256) == 0 for v in (0, 1)}  # the open line starts at the height of the ground
    return out


def find_sites(grid, free, kind, town, length, toward, radius=30, keep=12, slopes=False, fit=None):
    """Flat free sites, best house coverage first, with near-duplicates dropped. slopes: also where foundations make it level, and with little room in front. fit: a test that each site must pass."""
    h, w = kind.shape
    value = (kind == HOUSE) if WEIGHT is None else WEIGHT  # WEIGHT: optional people per tile, in tens
    acc = np.pad(value.astype(np.int64), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    flat = free & (grid["slope"] == 0)
    tx, ty = town
    found = []
    for d in range(4):
        ref = Site(0, 0, d, length, 0, None)
        need = np.array(ref.footprint())
        run = 1 if slopes else 4  # where room is short the way may turn at once
        ahead = np.array(ref.runout(0)[:run] + ref.runout(1)[:run])
        plat = np.array([ref.at(u, v) for u in range(length) for v in (0, 1)])
        x0, y0 = plat.min(0) - CATCHMENT
        x1, y1 = plat.max(0) + CATCHMENT + 1
        lo, hi = np.vstack((need, ahead)).min(0), np.vstack((need, ahead)).max(0)
        ys, xs = np.mgrid[max(ty - radius, 1 - lo[1]):min(ty + radius + 1, h - 1 - hi[1]),
                          max(tx - radius, 1 - lo[0]):min(tx + radius + 1, w - 1 - hi[0])]
        ok = np.ones(xs.shape, bool)
        z = grid["z"][ys, xs]
        if slopes:
            (ox, oy), top = ref.at(length + 6, 0), grid["z"] + (grid["slope"] > 0)
            z = top[ys + oy, xs + ox]
            for (u, v), table in level_with(d, length).items():
                dx, dy = ref.at(u, v)
                ok &= free[ys + dy, xs + dx] & table[grid["slope"][ys + dy, xs + dx]] & (top[ys + dy, xs + dx] == z)
        else:
            for dx, dy in need:
                ok &= flat[ys + dy, xs + dx] & (grid["z"][ys + dy, xs + dx] == z)
        for dx, dy in ahead:
            ok &= free[ys + dy, xs + dx]
        ax, bx = np.clip(xs + x0, 0, w), np.clip(xs + x1, 0, w)
        ay, by = np.clip(ys + y0, 0, h), np.clip(ys + y1, 0, h)
        n = acc[by, bx] - acc[ay, bx] - acc[by, ax] + acc[ay, ax]
        away = DX[d] * (toward[0] - tx) + DY[d] * (toward[1] - ty) < 0
        for i in np.flatnonzero(ok & (n > 0)):
            c = int(n.flat[i])
            found.append((c - (6 if away else 0), c, int(xs.flat[i]), int(ys.flat[i]), d))
    found.sort(reverse=True)
    out = []
    for _, c, x, y, d in found:
        if all(abs(x - s.x) + abs(y - s.y) > 5 or s.d != d for s in out):
            site = Site(x, y, d, length, c, None)
            if fit and not fit(site):
                continue
            out.append(site)
            if len(out) == keep:
                break
    return out


# -- line search -----------------------------------------------------------
MAX_SPAN = 30
# Bridge heads (tunnelbridge_cmd.cpp CheckBridgeSlope). HEAD[slope, outer] = base height above the tile's lowest corner,
# -1 = not allowed. `outer` is the side pointing away from the span; the deck lies one level above the base.
HEAD = np.full((256, 4), -1, np.int64)
_SIDE = (12, 6, 3, 9)  # the two corners at the NE, SE, SW and NW side (W=1 S=2 E=4 N=8)
for _s in range(15):
    for _o in range(4):
        if _s == 0 or _s == _SIDE[_o]: HEAD[_s, _o] = 0
        elif _s == _SIDE[(_o + 2) % 4]: pass
        elif _s in (1, 2, 4, 8): HEAD[_s, _o] = 0 if _s & _SIDE[_o] else -1
        else: HEAD[_s, _o] = 1
SIDES = np.array(_SIDE)
DEEP = 12  # tiles under ground at most: each costs an eighth more than the one before
DUG = 64  # added to the span of a tunnel under flat land: one tile down before it and one up behind it
EARLY = 5  # so many tiles before an obstacle a tunnel may begin: beside a diagonal railway there is no room for its mouth
RUN = 8  # tiles since the last curve, capped; a 7 tile train then never bends twice
BEND = 60  # price in tenths of a tile for every tile that a bend comes too early after the last one
WHOLE = 64  # bit in the allowed tracks: nothing else is on the tile, so a bridge may start here
APART = 150  # price of every tile where the two lanes would not lie next to each other: only an obstacle is worth that


@njit(cache=True, nogil=True)
def _mouth(allow, slope, z, x, y, d, level):
    """Can the land sink one step between this tile and the next one in direction d, for two lanes, with nothing beside it that stands in the way?"""
    h, w = allow.shape
    ax, ay = (-1, 0, 1, 0)[d], (0, 1, 0, -1)[d]
    lx, ly = (-1, 0, 1, 0)[(d + 3) % 4], (0, 1, 0, -1)[(d + 3) % 4]
    for u in (0, 1):
        for v in (-1, 0, 1, 2):
            i, j = x + ax * u + lx * v, y + ay * u + ly * v
            if not (1 <= i < w - 1 and 1 <= j < h - 1) or allow[j, i] & 127 != 127 or slope[j, i] or z[j, i] != level:
                return False
    return True


# Slopes on which one tile can hold both parallel halves of a diagonal pair.
DOUBLE_OK = np.array([s < 16 and SLOPE_OK[s] == 63 for s in range(256)])


@njit(cache=True, nogil=True)  # so strategy.py can plan in the background
def _search(allow, over, slope, z, trees, extra, pair, double, track, head, max_span, apart, dry, under, sx, sy, sd, gx, gy, gd, limit):
    """dry: land that may sink a step without the sea coming in. under: heights of the tunnels below, as bits. trees: added price per tile of open land. allow and pair: tracks this lane and its partner on the left may lay per tile, as bits. extra: added price per tile."""
    ddx = (-1, 0, 1, 0)
    ddy = (0, 1, 0, -1)
    h, w = allow.shape
    per = 4 * 3 * RUN

    def partner(x, y, d, tr):
        px, py = x + ddx[(d + 3) % 4], y + ddy[(d + 3) % 4]
        return 0 <= px < w and 0 <= py < h and (pair[py, px] >> tr & 1) == 1
    best = np.full(h * w * per, 2**31 - 1, np.int32)
    parent = np.full(h * w * per, -1, np.int32)
    span = np.zeros(h * w * per, np.int8)
    done = np.zeros(h * w * per, np.bool_)

    def est(x, y):
        a, b = abs(x - gx), abs(y - gy)
        return 14 * min(a, b) + 10 * abs(a - b)

    # state = the tile about to be laid, the direction we enter it, previous heading - 2d + 1, run length
    s = (sy * w + sx) * per + (sd * 3 + 1) * RUN + RUN - 1
    best[s] = 0
    heap = [(est(sx, sy), s)]
    pops = 0
    while heap:
        f, s = heapq.heappop(heap)
        if done[s]:
            continue
        done[s] = True
        pops += 1
        if pops > limit:
            return s, -2, parent, span
        t, r = divmod(s, per)
        y, x = divmod(t, w)
        r, run = divmod(r, RUN)
        d, rel = divmod(r, 3)
        rel -= 1
        if x == gx and y == gy:
            if d == gd:
                return s, best[s], parent, span
            continue
        if not allow[y, x]:
            continue
        g = best[s] + extra[y, x]
        for turn in (0, 1, -1):  # new heading is 2d + turn
            bend = abs(turn - rel)
            if bend > 1:
                continue  # 90 degrees
            e = (d + turn) % 4
            if not allow[y, x] >> track[d, e] & 1:
                continue
            c = (10 if turn == 0 else 7) + (8 if slope[y, x] else 0) + trees[y, x]
            # Moved one tile to the left, the same track is the partner lane; on a right-hand curve piece both halves share this tile.
            if apart and not (partner(x, y, d, track[d, e]) and partner(x, y, e, track[d, e]) and (turn != 1 or double[y, x])):
                c += apart
            nrun = min(run + 1, RUN - 1)
            if bend:
                c += 5 + BEND * (RUN - 1 - run)
                nrun = 0
            nx, ny = x + ddx[e], y + ddy[e]
            if not (0 <= nx < w and 0 <= ny < h):
                continue
            # arriving diagonally in direction e: heading 2d+turn = 2e-turn
            ns = (ny * w + nx) * per + (e * 3 - turn + 1) * RUN + nrun
            if g + c < best[ns]:
                best[ns] = g + c
                parent[ns] = s
                span[ns] = 0
                heapq.heappush(heap, (g + c + est(nx, ny), ns))
        if not allow[y, x] & WHOLE:
            continue
        # tunnel: this tile slopes up ahead and the way comes out where the land is as low again; what stands on top does not matter
        if slope[y, x] == SIDES[d] and True:
            way = 0  # what the tiles in between would cost as track: a bridge or tunnel is no way around that price
            for n in range(1, DEEP + 2):
                ex, ey = x + ddx[d] * n, y + ddy[d] * n
                nx, ny = ex + ddx[d], ey + ddy[d]
                if not (0 <= nx < w and 0 <= ny < h):
                    break
                if under[ey, ex] >> z[y, x] & 1:
                    break
                if z[ey, ex] != z[y, x]:
                    way += extra[ey, ex]
                    continue
                if n == 1 or slope[ey, ex] != SIDES[(d + 2) % 4] or not allow[ey, ex] & WHOLE:
                    break
                bend = abs(rel)
                c = 50 + 14 * (n + 1) + 40 * max(0, n - 7) + way + extra[ey, ex] + (apart if apart and not partner(x, y, d, 6) else 0) + (apart if apart and not partner(ex, ey, d, 6) else 0)
                nrun = min((0 if bend else run) + n + 1, RUN - 1)
                if bend:
                    c += 5 + BEND * (RUN - 1 - run)
                ns = (ny * w + nx) * per + (d * 3 + 1) * RUN + nrun
                if g + c < best[ns]:
                    best[ns], parent[ns], span[ns] = g + c, s, 1 - n
                    heapq.heappush(heap, (g + c + est(nx, ny), ns))
                break
        # tunnel under flat land: the land sinks one step right before something that stands in the way, for both lanes at once
        if apart and slope[y, x] == 0 and dry[y, x]:
            lx, ly = ddx[(d + 3) % 4], ddy[(d + 3) % 4]
            shut = False
            for k in range(2, EARLY + 2):
                i, j = x + k * ddx[d], y + k * ddy[d]
                shut |= 0 <= i < w and 0 <= j < h and not allow[j, i]
                shut |= 0 <= i + lx < w and 0 <= j + ly < h and not allow[j + ly, i + lx]
            past = False
            if shut and _mouth(allow, slope, z, x, y, d, z[y, x]):
                for n in range(2, DEEP + 2):
                    ex, ey = x + ddx[d] * (n + 1), y + ddy[d] * (n + 1)
                    nx, ny = ex + 2 * ddx[d], ey + 2 * ddy[d]
                    if not (0 <= nx < w and 0 <= ny < h) or (under[ey - ddy[d], ex - ddx[d]] | under[ey - ddy[d] + ly, ex - ddx[d] + lx]) >> (z[y, x] - 1) & 1:
                        break
                    if z[ey - ddy[d], ex - ddx[d]] < z[y, x] or z[ey - ddy[d] + ly, ex - ddx[d] + lx] < z[y, x]:
                        break
                    past |= not allow[ey - ddy[d], ex - ddx[d]] or not allow[ey - ddy[d] + ly, ex - ddx[d] + lx]
                    if not past or not dry[ey, ex] or not _mouth(allow, slope, z, ex, ey, d, z[y, x]):
                        continue
                    bend = abs(rel)
                    c = 20 + 12 * (n + 1) + 30 + 6 * max(0, n - 7) + extra[ey, ex]
                    nrun = min((0 if bend else run) + n + 3, RUN - 1)
                    if bend:
                        c += 5 + BEND * (RUN - 1 - run)
                    ns = (ny * w + nx) * per + (d * 3 + 1) * RUN + nrun
                    if g + c < best[ns]:
                        best[ns], parent[ns], span[ns] = g + c, s, 1 - n - DUG
                        heapq.heappush(heap, (g + c + est(nx, ny), ns))
                    break
        # bridge: this tile is the first head
        base = head[slope[y, x], (d + 2) % 4]
        if base < 0:
            continue
        base += z[y, x]
        bend = abs(rel)
        way = 0
        for n in range(1, max_span + 1):
            mx, my = x + ddx[d] * n, y + ddy[d] * n
            if not (0 <= mx < w and 0 <= my < h) or not over[my, mx]:
                break
            way += extra[my, mx]
            if z[my, mx] + (0 if slope[my, mx] == 0 else 1 if slope[my, mx] < 16 else 2) > base:
                break
            ex, ey = mx + ddx[d], my + ddy[d]
            nx, ny = ex + ddx[d], ey + ddy[d]
            if not (0 <= nx < w and 0 <= ny < h):
                break
            if not allow[ey, ex] & WHOLE or head[slope[ey, ex], d] < 0 or z[ey, ex] + head[slope[ey, ex], d] != base:
                continue
            side = 0
            if apart:  # the partner needs its own bridge beside this one
                if not partner(x, y, d, 6):
                    side = apart
                if not partner(ex, ey, d, 6):
                    side += apart
            c = side + way + extra[ey, ex] + 60 + 14 * (n + 2) + (25 * (n - 9) if n > 9 else 0) + (40 if n == 1 else 0) + (8 if slope[y, x] else 0) + (8 if slope[ey, ex] else 0)
            nrun = min((0 if bend else run) + n + 2, RUN - 1)
            if bend:
                c += 5 + BEND * (RUN - 1 - run)
            ns = (ny * w + nx) * per + (d * 3 + 1) * RUN + nrun
            if g + c < best[ns]:
                best[ns] = g + c
                parent[ns] = s
                span[ns] = n
                heapq.heappush(heap, (g + c + est(nx, ny), ns))
    return -1, -1, parent, span


def self_clash(pieces):
    """First tile the line uses twice in a way that cannot be built, or None. The search does not remember its own path."""
    heads, spans, rails = set(), set(), {}
    for p in pieces:
        t = tuple(int(v) for v in p["tile"])
        if p["kind"] == "track":
            # two half tiles may share a tile only as the parallel pairs upper+lower and left+right; flat rail may lie under a span
            if t in heads or any({p["track"], q} not in ({UPPER, LOWER}, {LEFT, RIGHT}) for q in rails.get(t, ())):
                return t
            rails.setdefault(t, []).append(p["track"])
            continue
        d, n = p["d"], p["span"] + 1
        row = [(int(t[0] + DX[d] * k), int(t[1] + DY[d] * k)) for k in range(n + 1)]
        for q in (row[0], row[-1]):
            if q in heads or q in rails or q in spans:
                return q
        for q in row[1:-1]:
            if q in heads or q in spans:
                return q
        heads |= {row[0], row[-1]}
        spans.update(row[1:-1])
    return None


def allowed(grid, free):
    """Tracks that may be laid per tile, as bits, plus WHOLE; 0 where nothing may be built."""
    return np.where(free, SLOPE_OK[grid["slope"].astype(np.int64)] | WHOLE, 0)


def find_line(grid, kind, free, over, start, sd, goal, gd, margin=70, retries=8, pair=None, extra=None):
    """A line that never crosses itself: every tile where it would is closed and the search runs again."""
    for _ in range(retries):
        pieces = _find_line(grid, kind, free, over, start, sd, goal, gd, margin, pair, extra)
        clash = pieces and self_clash(pieces)
        if not clash:
            return pieces
        free, over = free.copy(), over.copy()
        free[clash[1], clash[0]] = over[clash[1], clash[0]] = 0
    return None


def _find_line(grid, kind, free, over, start, sd, goal, gd, margin=70, pair=None, extra=None):
    """Pieces from `start` (first tile to lay, entered going sd) until about to enter `goal` going gd.

    free: free tiles, or the tracks allowed per tile. pair: the same for a second lane that has to fit on the left.
    """
    h, w = free.shape
    allow = allowed(grid, free) if free.dtype == bool else free
    none = np.zeros(free.shape, np.int64)
    pair, extra, apart = none if pair is None else pair, none if extra is None else extra, 0 if pair is None else APART
    for m in (margin, margin * 3):
        x0, x1 = max(0, min(start[0], goal[0]) - m), min(w, max(start[0], goal[0]) + m + 1)
        y0, y1 = max(0, min(start[1], goal[1]) - m), min(h, max(start[1], goal[1]) + m + 1)
        cut = np.s_[y0:y1, x0:x1]
        s, cost, parent, span = _search(
            np.ascontiguousarray(allow[cut].astype(np.int64)), np.ascontiguousarray(over[cut]), np.ascontiguousarray(grid["slope"][cut].astype(np.int64)),
            np.ascontiguousarray(grid["z"][cut].astype(np.int64)), np.ascontiguousarray(ground(grid)[cut].astype(np.int64)),
            np.ascontiguousarray(extra[cut].astype(np.int64)), np.ascontiguousarray(pair[cut].astype(np.int64)),
            np.ascontiguousarray(DOUBLE_OK[grid["slope"][cut].astype(np.int64)]), TRACK, HEAD, grid.get("max_span", MAX_SPAN), apart, np.ascontiguousarray(dry(grid)[cut]), np.ascontiguousarray(below(grid)[cut]),
            start[0] - x0, start[1] - y0, sd, goal[0] - x0, goal[1] - y0, gd, 40_000_000)
        if cost >= 0:
            break
    else:
        return None
    per, cw = 12 * RUN, x1 - x0
    chain = []
    while s >= 0:
        t, r = divmod(int(s), per)
        chain.append((t % cw + x0, t // cw + y0, r // RUN // 3, int(span[s])))
        s = parent[s]
    chain.reverse()
    pieces = []
    for (x, y, d, _), (nx, ny, e, n) in zip(chain, chain[1:]):
        if n <= -DUG:
            n = -n - DUG
            a, b = step((x, y), d), step((x, y), d, n + 2)
            dig = [sink(grid, (x, y), a, d), sink(grid, step(b, d), b, d)]
            pieces += [{"kind": "track", "tile": (x, y), "track": int(TRACK[d, d]), "d": d, "e": d},
                       {"kind": "tunnel", "tile": a, "end": b, "span": n, "d": d, "e": d, "dig": dig},
                       {"kind": "track", "tile": step(b, d), "track": int(TRACK[d, d]), "d": d, "e": d}]
        elif n:
            kind_, n = "bridge" if n > 0 else "tunnel", abs(n)
            pieces.append({"kind": kind_, "tile": (x, y), "end": (int(x + DX[d] * (n + 1)), int(y + DY[d] * (n + 1))),
                           "span": n, "d": d, "e": d})
        else:
            pieces.append({"kind": "track", "tile": (x, y), "track": int(TRACK[d, e]), "d": d, "e": e})
    return pieces


# -- two lanes, one main line ----------------------------------------------
def step(t, d, n=1):
    return int(t[0] + DX[d] * n), int(t[1] + DY[d] * n)


def sink(grid, near, mouth, d, lanes=2):
    """The edge between the last open tile and a tunnel mouth, for a lane going d and, with two lanes, the one on its left: [corner, corner, its new height]."""
    t = [mouth, step(mouth, (d + 3) % 4)][:lanes]
    low = [max(mouth[0], near[0]), max(mouth[1], near[1])] if d % 2 == 0 else [min(p[0] for p in t), max(mouth[1], near[1])]
    if d % 2 == 0: low[1] = min(p[1] for p in t); high = [low[0], low[1] + lanes]
    else: high = [low[0] + lanes, low[1]]
    return [low, high, int(grid["z"][mouth[1], mouth[0]]) - 1]


def sunk(grid, pieces):
    """The land as it will lie once the tunnel mouths of these pieces are dug."""
    low = {(x, y): to for p in pieces for (x0, y0), (x1, y1), to in p.get("dig", []) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)}
    dug = [(tuple(p["tile"]), tuple(p["end"]), p["dig"][0][2] if p.get("dig") else int(grid["z"][p["tile"][1], p["tile"][0]])) for p in pieces if p.get("kind") == "tunnel"]
    if dug: grid = grid | {"planned": [*grid.get("planned", []), *dug]}
    if not low: return grid
    grid = grid | {"z": grid["z"].copy(), "slope": grid["slope"].copy()}
    for x, y in {(x - i, y - j) for x, y in low for i in (0, 1) for j in (0, 1)}:
        was, s = int(grid["z"][y, x]), int(grid["slope"][y, x])
        high = [low.get(c, was + (s >> k & 1)) for k, c in enumerate(((x + 1, y), (x + 1, y + 1), (x, y + 1), (x, y)))]
        grid["z"][y, x] = min(high); grid["slope"][y, x] = sum(1 << k for k, v in enumerate(high) if v > min(high))
    return grid


def piece_tiles(p):
    return [step(p["tile"], p["d"], k) for k in range(p["span"] + 2)] if p["kind"] != "track" else [tuple(int(v) for v in p["tile"])]


def beside(pieces):
    """Tiles directly on the left of a lane, where the lane of the other direction belongs (trains keep to the right)."""
    out = set()
    for p in pieces:
        for t in piece_tiles(p):
            out |= {step(t, (p["d"] + 3) % 4), step(t, (p["e"] + 3) % 4)}
        if p["kind"] == "track" and p["e"] == (p["d"] + 1) % 4:
            out.add(tuple(int(v) for v in p["tile"]))  # the other half of the same tile
    return out


def allow_beside(grid, free, pieces):
    """Tracks the second lane may use once the first is laid: the free half of a diagonal tile stays open."""
    allow, half = allowed(grid, free), {UPPER: LOWER, LOWER: UPPER, LEFT: RIGHT, RIGHT: LEFT}
    for p in pieces:
        for x, y in piece_tiles(p):
            allow[y, x] = 1 << half[p["track"]] if p["kind"] == "track" and p["track"] in half and DOUBLE_OK[grid["slope"][y, x]] and allow[y, x] else 0
    return allow


def apart_tiles(out, back):
    """Tiles of the second lane that do not lie next to the first."""
    near = beside(out)
    return [t for p in back for t in piece_tiles(p) if t not in near]


SLOT = 8  # tiles of straight, flat, paired track where a branch can leave and join


def junction_slots(grid, out, back, length, every=20):
    """Places for a branch, as piece ranges [first, last] of both lanes, clear of the stations by the length of a train."""
    flat = lambda p: p["kind"] == "track" and p["d"] == p["e"] and grid["slope"][p["tile"][1], p["tile"][0]] == 0
    where = {tuple(map(int, p["tile"])): j for j, p in enumerate(back) if flat(p)}
    slots, i = [], length + 2
    while i + SLOT + 2 * (length + 1) < len(out):
        part = out[i:i + SLOT]
        other = [where.get(step(p["tile"], (p["d"] + 3) % 4)) for p in part]
        level = len({int(grid["z"][p["tile"][1], p["tile"][0]]) for p in part}) == 1
        if all(map(flat, part)) and level and None not in other and other == list(range(other[0], other[0] - SLOT, -1)) \
                and other[-1] > length + 2 and other[0] + 2 * (length + 1) < len(back):
            slots.append({"out": [i, i + SLOT - 1], "back": [other[-1], other[0]], "dir": int(part[0]["d"]),
                          "first": list(map(int, part[0]["tile"])), "last": list(map(int, part[-1]["tile"]))})
            i += every
        else:
            i += 1
    return slots


# -- plan assembly ---------------------------------------------------------
def signal_cycles(d, e):
    """rail_cmd.cpp starts a path signal on KillFirstBit(SignalOnTrack), which serves headings N, NE, E and SE.

    Each cycle flips it to the other side, so the four opposite headings need exactly one.
    """
    heading = 2 * d if d == e else (2 * d + 1) % 8 if e == (d + 1) % 4 else (2 * d - 1) % 8
    return 0 if heading in (7, 0, 1, 2) else 1


def bridge_type(span, bridges=None, speed=0):
    """The cheapest bridge that does not slow a train of this speed much. bridges: rows [id, speed, shortest, longest, price].

    Without a list: tubular silicon needs a span of 2 or more; the steel girder is the fastest for a single tile.
    """
    if bridges is not None:
        fit = [b for b in bridges if b[2] <= span <= b[3]]
        if not fit:
            raise PlanError(f"no bridge type spans {span} tiles")
        quick = [b for b in fit if b[1] >= 0.6 * speed]
        return min(quick, key=lambda b: b[4])[0] if quick else max(fit, key=lambda b: b[1])[0]
    return 12 if span >= 2 else 9


def _track(tile, track, rt, line):
    return {"name": "track", "args": {"tile": list(tile), "railtype": rt, "track": int(track)}, "line": line}


def _signal(tile, d, e, line):
    return {"name": "signal", "args": {"tile": list(tile), "track": int(TRACK[d, e]), "cycles": signal_cycles(d, e)},
            "facing": int(e), "line": line}


def _station_steps(s, rt, line):
    n, d = s.length, s.d
    right, left = (d + 1) % 4, (d + 3) % 4
    plat = [s.at(u, v) for u in range(n) for v in (0, 1)]
    corner = [min(p[0] for p in plat), min(p[1] for p in plat)]
    axis = 0 if d % 2 == 0 else 1
    station = [{"name": "station", "args": {"tile": corner, "railtype": rt, "axis": axis, "platforms": 2, "length": n}, "line": line}]
    throat = [_track(s.at(u, v), TRACK[d, d], rt, line) for u in range(n, n + 7) for v in (0, 1)]
    throat += [_track(s.at(n + 1, 0), TRACK[d, right], rt, line), _track(s.at(n + 1, 1), TRACK[right, d], rt, line),
               _track(s.at(n + 2, 1), TRACK[d, left], rt, line), _track(s.at(n + 2, 0), TRACK[left, d], rt, line)]
    exit_dir = left  # the depot sits beside the departing row and opens towards it
    depot = [_track(s.at(n + 4, 1), TRACK[d, right], rt, line), _track(s.at(n + 4, 1), TRACK[left, d], rt, line),
             {"name": "depot", "args": {"tile": list(s.at(n + 4, 2)), "railtype": rt, "dir": exit_dir}, "line": line}]
    back = (d + 2) % 4
    signals = [_signal(s.at(n + 5, 0), back, back, line), _signal(s.at(n + 5, 1), d, d, line)]
    info = {"town": s.town, "tile": corner, "axis": axis, "platforms": 2, "length": n, "houses": s.houses,
            "exit": d, "depot": list(s.at(n + 4, 2)), "depot_dir": exit_dir}
    return station, throat, depot, signals, info


def _line_steps(pieces, rt, line, bridges=None, speed=0):
    out = [{"name": "lower", "args": {"tile": a, "end": b}, "to": to, "line": line} for p in pieces for a, b, to in p.get("dig", [])]
    for p in pieces:
        if p["kind"] == "track":
            out.append(_track(p["tile"], p["track"], rt, line))
        elif p["kind"] == "tunnel":
            out.append({"name": "tunnel", "args": {"tile": list(p["tile"]), "end": list(p["end"]), "railtype": rt}, "line": line})
        else:
            out.append({"name": "bridge", "args": {"tile": list(p["tile"]), "end": list(p["end"]),
                                                   "bridge": bridge_type(p["span"], bridges, speed), "railtype": rt}, "line": line})
    return out


def _line_signals(pieces, line, length, slots=()):
    """One-way signals at least a train length + 1 apart (16 units a tile, 8 for a diagonal half tile).

    A slot gets a signal right before it and none until a whole train fits behind it, so nothing ever waits on a junction.
    """
    gap = 16 * (length + 1)
    size = [16 * (p["span"] + 2) if p["kind"] != "track" else 16 if p["d"] == p["e"] else 8 for p in pieces]
    left = sum(size)
    since, out, total = 16, [], left
    first, clear = {a - 1 for a, _ in slots}, {i for a, b in slots for i in range(a, b + 1)}
    for i, (p, n) in enumerate(zip(pieces, size)):
        since += n
        left -= n
        if i in clear:
            since = 0
            continue
        if p["kind"] == "track" and (since >= gap or i in first and total - left >= gap) and left >= gap - 32:
            out.append(_signal(p["tile"], p["d"], p["e"], line))
            since = 0
    return out


def second_lane(grid, plan, sites, blocked=(), bridges=None, speed=0):
    """The plan of a single line with another second lane, or None: something was built on the land of the planned one, so it goes around that.
    The first lane lies there already and stays. sites: the Site of both stations."""
    main, rt, (a, b) = plan["mainline"], plan["railtype"], sites
    n, (kind, free, over) = main["train_length"], masks(grid, blocked)
    out = [{"kind": "bridge", "tile": (x, y), "end": step((x, y), d, k + 1), "span": k, "d": d, "e": d} if k else
           {"kind": "track", "tile": (x, y), "track": int(TRACK[d, e]), "d": d, "e": e} for x, y, d, e, k in main["lanes"]["out"]]
    for x, y in a.footprint() + b.footprint() + [t for p in out if p["kind"] != "track" for t in piece_tiles(p)]:
        free[y, x] = over[y, x] = False
    allow, half = allowed(grid, free), {UPPER: LOWER, LOWER: UPPER, LEFT: RIGHT, RIGHT: LEFT}
    for p in out:
        x, y = p["tile"]
        if p["kind"] == "track":
            allow[y, x] = 1 << half[p["track"]] if p["track"] in half and DOUBLE_OK[grid["slope"][y, x]] and (x, y) not in blocked else 0
    far = np.full(free.shape, APART, np.int64)
    for x, y in beside(out):
        if 0 <= y < far.shape[0] and 0 <= x < far.shape[1]:
            far[y, x] = 0
    # Beside the first lane is best, but not at the price of a ring of bridges around a wood to get there.
    ways = [find_line(grid, kind, allow, over, b.at(n + 7, 1), b.d, a.at(n + 6, 0), (a.d + 2) % 4, extra=far * k // 10) for k in (10, 3, 1)]
    ways = [q for q in ways if q]
    if not ways:
        return None
    back = min(ways, key=lambda q: sum(p["span"] + 2 + (10 if p["kind"] == "bridge" else 4) if p["kind"] != "track" else 1 if p["d"] == p["e"] else .7 for p in q) + .3 * len(apart_tiles(out, q)))
    slots = junction_slots(grid, out, back, n)
    keep = [s for s in plan["steps"] if s["line"] != "back" and not (s["line"] == "out" and s["name"] == "signal")]
    steps = [s for s in keep if s["name"] != "signal"] + _line_steps(back, rt, "back", bridges, speed) + [s for s in keep if s["name"] == "signal"]
    steps += _line_signals(out, "out", n, [s["out"] for s in slots]) + _line_signals(back, "back", n, [s["back"] for s in slots])
    lane = [[*map(int, p["tile"]), int(p["d"]), int(p["e"]), p["span"] if p["kind"] != "track" else 0] for p in back]
    return plan | {"steps": steps, "mainline": main | {"lanes": main["lanes"] | {"back": lane}, "slots": slots}}


def plan_route(grid, town_a, town_b, railtype=2, platform_len=7, blocked=(), names=("A", "B"), radius=30, tries=6,
               sites=None, bridges=None, speed=0):
    """Plan a route. Pass tiles that failed a dry run in `blocked` and call again to plan around them.

    sites: two lists of Site to use instead of searching for houses. bridges, speed: see bridge_type.
    """
    t0 = time.time()
    kind, free, over = masks(grid, blocked)
    if sites is None:
        sites = [find_sites(grid, free, kind, town_a, platform_len, town_b, radius),
                 find_sites(grid, free, kind, town_b, platform_len, town_a, radius)]
    sa, sb = sites
    for sites, name in ((sa, names[0]), (sb, names[1])):
        if not sites:
            raise PlanError(f"no flat free station site within {radius} tiles of {name}")
        for s in sites:
            s.town = name
    pairs = sorted(((i, j) for i in range(len(sa)) for j in range(len(sb))),
                   key=lambda p: (-(sa[p[0]].houses + sb[p[1]].houses), p))
    best = None
    for attempt, (i, j) in enumerate(pairs[:tries], 1):
        a, b = sa[i], sb[j]
        if set(a.footprint()) & set(b.footprint()):
            continue
        n = platform_len
        f, o = free.copy(), over.copy()

        def close(tiles):
            for x, y in tiles:
                f[y, x] = False
                o[y, x] = False

        close(a.footprint() + b.footprint())
        f1 = f.copy()
        for x, y in a.runout(0) + b.runout(1):  # keep the approach of the second line open
            f1[y, x] = False
        out = find_line(grid, kind, f1, o, a.at(n + 7, 1), a.d, b.at(n + 6, 0), (b.d + 2) % 4, pair=allowed(grid, f))
        if out is None:
            continue
        for p in out:
            if p["kind"] != "track":
                close(piece_tiles(p))  # flat rail may still be bridged over
        far = np.full(f.shape, APART, np.int64)
        for x, y in beside(out):
            if 0 <= y < far.shape[0] and 0 <= x < far.shape[1]:
                far[y, x] = 0
        land = sunk(grid, out)
        back = find_line(land, kind, allow_beside(land, f, out), o, b.at(n + 7, 1), b.d, a.at(n + 6, 0), (a.d + 2) % 4, extra=far)
        if back is None:
            continue
        apart = len(apart_tiles(out, back))
        if best is None or apart < best[0]:
            best = apart, a, b, out, back, land
        if apart * 20 <= len(back):  # lanes together almost everywhere: no need to look at lesser sites
            break
    if best is None:
        raise PlanError(f"no route found between {names[0]} and {names[1]} in {min(tries, len(pairs))} site pairs")

    _, a, b, out, back, grid = best
    st_a, th_a, dep_a, sig_a, info_a = _station_steps(a, railtype, "station_a")
    st_b, th_b, dep_b, sig_b, info_b = _station_steps(b, railtype, "station_b")
    slots = junction_slots(grid, out, back, platform_len)
    steps = st_a + st_b + th_a + th_b + _line_steps(out, railtype, "out", bridges, speed) + _line_steps(back, railtype, "back", bridges, speed) + dep_a + dep_b
    steps += sig_a + sig_b + _line_signals(out, "out", platform_len, [s["out"] for s in slots])
    steps += _line_signals(back, "back", platform_len, [s["back"] for s in slots])
    lane = lambda pieces: [[*map(int, p["tile"]), int(p["d"]), int(p["e"]), p["span"] if p["kind"] != "track" else 0] for p in pieces]

    def stats(pieces):
        br = [p["span"] for p in pieces if p["kind"] != "track"]
        return {"tiles": sum(p["span"] + 2 if p["kind"] != "track" else 1 for p in pieces), "bridges": len(br),
                "longest_span": max(br, default=0),
                "curves": sum((p["d"] != p["e"]) != (q["d"] != q["e"]) for p, q in zip(pieces, pieces[1:])),
                "sloped_tiles": sum(p["kind"] == "track" and bool(grid["slope"][p["tile"][1], p["tile"][0]]) for p in pieces)}

    (ax, ay), (bx, by) = a.at(0, 0), b.at(0, 0)
    return {"railtype": railtype, "steps": steps, "stations": [info_a, info_b],
            "mainline": {"version": 1, "drive": "right", "railtype": railtype, "train_length": platform_len,
                         "lanes": {"out": lane(out), "back": lane(back)}, "slots": slots},
            "stats": {"out": stats(out), "back": stats(back), "distance": abs(ax - bx) + abs(ay - by), "steps": len(steps),
                      "signals": sum(s["name"] == "signal" for s in steps), "site_pairs_tried": attempt,
                      "not_adjacent": len(apart_tiles(out, back)), "slots": len(slots), "seconds": round(time.time() - t0, 1)}}


if __name__ == "__main__":
    from game import Game
    game = Game()
    towns = {t["name"]: (t["location"]["x"], t["location"]["y"]) for t in game.towns()}
    one, two = sys.argv[1:3]
    plan = plan_route(grid_from_game(game), towns[one], towns[two], names=(one, two))
    if len(sys.argv) > 3:
        with open(sys.argv[3], "w", encoding="utf-8") as fh:
            json.dump(plan, fh)
    print(json.dumps({"stations": plan["stations"], "stats": plan["stats"]}, ensure_ascii=False))
