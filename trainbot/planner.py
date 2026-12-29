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


def find_sites(grid, free, kind, town, length, toward, radius=30, keep=12):
    """Flat free sites, best house coverage first, with near-duplicates dropped."""
    h, w = kind.shape
    value = (kind == HOUSE) if WEIGHT is None else WEIGHT  # WEIGHT: optional people per tile, in tens
    acc = np.pad(value.astype(np.int64), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    flat = free & (grid["slope"] == 0)
    tx, ty = town
    found = []
    for d in range(4):
        ref = Site(0, 0, d, length, 0, None)
        need = np.array(ref.footprint())
        ahead = np.array(ref.runout(0) + ref.runout(1))
        plat = np.array([ref.at(u, v) for u in range(length) for v in (0, 1)])
        x0, y0 = plat.min(0) - CATCHMENT
        x1, y1 = plat.max(0) + CATCHMENT + 1
        lo, hi = np.vstack((need, ahead)).min(0), np.vstack((need, ahead)).max(0)
        ys, xs = np.mgrid[max(ty - radius, 1 - lo[1]):min(ty + radius + 1, h - 1 - hi[1]),
                          max(tx - radius, 1 - lo[0]):min(tx + radius + 1, w - 1 - hi[0])]
        ok = np.ones(xs.shape, bool)
        z = grid["z"][ys, xs]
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
            out.append(Site(x, y, d, length, c, None))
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
RUN = 8  # tiles since the last curve, capped; a 7 tile train then never bends twice


@njit(cache=True)
def _search(free, over, slope, z, trees, track, slope_ok, head, max_span, sx, sy, sd, gx, gy, gd, limit):
    ddx = (-1, 0, 1, 0)
    ddy = (0, 1, 0, -1)
    h, w = free.shape
    per = 4 * 3 * RUN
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
        if not free[y, x]:
            continue
        g = best[s]
        for turn in (0, 1, -1):  # new heading is 2d + turn
            bend = abs(turn - rel)
            if bend > 1:
                continue  # 90 degrees
            e = (d + turn) % 4
            if not slope_ok[slope[y, x]] >> track[d, e] & 1:
                continue
            c = (10 if turn == 0 else 7) + (8 if slope[y, x] else 0) + (3 if trees[y, x] else 0)
            nrun = min(run + 1, RUN - 1)
            if bend:
                c += 5 + 12 * (RUN - 1 - run)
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
        # bridge: this tile is the first head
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
            c = 60 + 14 * (n + 2) + (25 * (n - 9) if n > 9 else 0) + (40 if n == 1 else 0) + (8 if slope[y, x] else 0) + (8 if slope[ey, ex] else 0)
            nrun = min((0 if bend else run) + n + 2, RUN - 1)
            if bend:
                c += 5 + 12 * (RUN - 1 - run)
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


def find_line(grid, kind, free, over, start, sd, goal, gd, margin=70, retries=8):
    """A line that never crosses itself: every tile where it would is closed and the search runs again."""
    for _ in range(retries):
        pieces = _find_line(grid, kind, free, over, start, sd, goal, gd, margin)
        clash = pieces and self_clash(pieces)
        if not clash:
            return pieces
        free, over = free.copy(), over.copy()
        free[clash[1], clash[0]] = over[clash[1], clash[0]] = False
    return None


def _find_line(grid, kind, free, over, start, sd, goal, gd, margin=70):
    """Pieces from `start` (first tile to lay, entered going sd) until about to enter `goal` going gd."""
    h, w = free.shape
    for m in (margin, margin * 3):
        x0, x1 = max(0, min(start[0], goal[0]) - m), min(w, max(start[0], goal[0]) + m + 1)
        y0, y1 = max(0, min(start[1], goal[1]) - m), min(h, max(start[1], goal[1]) + m + 1)
        cut = np.s_[y0:y1, x0:x1]
        s, cost, parent, span = _search(
            np.ascontiguousarray(free[cut]), np.ascontiguousarray(over[cut]), np.ascontiguousarray(grid["slope"][cut].astype(np.int64)),
            np.ascontiguousarray(grid["z"][cut].astype(np.int64)), np.ascontiguousarray(kind[cut] == TREES), TRACK, SLOPE_OK, HEAD, MAX_SPAN,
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
        if n:
            pieces.append({"kind": "bridge", "tile": (x, y), "end": (int(x + DX[d] * (n + 1)), int(y + DY[d] * (n + 1))),
                           "span": n, "d": d, "e": d})
        else:
            pieces.append({"kind": "track", "tile": (x, y), "track": int(TRACK[d, e]), "d": d, "e": e})
    return pieces


# -- plan assembly ---------------------------------------------------------
def signal_cycles(d, e):
    """rail_cmd.cpp starts a path signal on KillFirstBit(SignalOnTrack), which serves headings N, NE, E and SE.

    Each cycle flips it to the other side, so the four opposite headings need exactly one.
    """
    heading = 2 * d if d == e else (2 * d + 1) % 8 if e == (d + 1) % 4 else (2 * d - 1) % 8
    return 0 if heading in (7, 0, 1, 2) else 1


def bridge_type(span):
    """Tubular silicon needs a span of 2 or more; the steel girder is the fastest for a single tile."""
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


def _line_steps(pieces, rt, line):
    out = []
    for p in pieces:
        if p["kind"] == "track":
            out.append(_track(p["tile"], p["track"], rt, line))
        else:
            out.append({"name": "bridge", "args": {"tile": list(p["tile"]), "end": list(p["end"]),
                                                   "bridge": bridge_type(p["span"]), "railtype": rt}, "line": line})
    return out


def _line_signals(pieces, line, length):
    """One-way signals at least a train length + 1 apart (16 units a tile, 8 for a diagonal half tile)."""
    gap = 16 * (length + 1)
    size = [16 * (p["span"] + 2) if p["kind"] == "bridge" else 16 if p["d"] == p["e"] else 8 for p in pieces]
    left = sum(size)
    since, out = 16, []
    for p, n in zip(pieces, size):
        since += n
        left -= n
        if p["kind"] == "track" and since >= gap and left >= gap - 32:
            out.append(_signal(p["tile"], p["d"], p["e"], line))
            since = 0
    return out


def plan_route(grid, town_a, town_b, railtype=2, platform_len=7, blocked=(), names=("A", "B"), radius=30, tries=6):
    """Plan a route. Pass tiles that failed a dry run in `blocked` and call again to plan around them."""
    t0 = time.time()
    kind, free, over = masks(grid, blocked)
    sa = find_sites(grid, free, kind, town_a, platform_len, town_b, radius)
    sb = find_sites(grid, free, kind, town_b, platform_len, town_a, radius)
    for sites, name in ((sa, names[0]), (sb, names[1])):
        if not sites:
            raise PlanError(f"no flat free station site within {radius} tiles of {name}")
        for s in sites:
            s.town = name
    pairs = sorted(((i, j) for i in range(len(sa)) for j in range(len(sb))),
                   key=lambda p: (-(sa[p[0]].houses + sb[p[1]].houses), p))
    a = b = out = back = None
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
        out = find_line(grid, kind, f1, o, a.at(n + 7, 1), a.d, b.at(n + 6, 0), (b.d + 2) % 4)
        if out is None:
            continue
        for p in out:
            if p["kind"] == "track":
                f[p["tile"][1], p["tile"][0]] = False  # flat rail may still be bridged over
            else:
                x, y = p["tile"]
                d = p["d"]
                close((int(x + DX[d] * k), int(y + DY[d] * k)) for k in range(p["span"] + 2))
        back = find_line(grid, kind, f, o, b.at(n + 7, 1), b.d, a.at(n + 6, 0), (a.d + 2) % 4)
        if back is not None:
            break
    if out is None or back is None:
        raise PlanError(f"no route found between {names[0]} and {names[1]} in {min(tries, len(pairs))} site pairs")

    st_a, th_a, dep_a, sig_a, info_a = _station_steps(a, railtype, "station_a")
    st_b, th_b, dep_b, sig_b, info_b = _station_steps(b, railtype, "station_b")
    steps = st_a + st_b + th_a + th_b + _line_steps(out, railtype, "out") + _line_steps(back, railtype, "back") + dep_a + dep_b
    steps += sig_a + sig_b + _line_signals(out, "out", platform_len) + _line_signals(back, "back", platform_len)

    def stats(pieces):
        br = [p["span"] for p in pieces if p["kind"] == "bridge"]
        return {"tiles": sum(p["span"] + 2 if p["kind"] == "bridge" else 1 for p in pieces), "bridges": len(br),
                "longest_span": max(br, default=0),
                "curves": sum((p["d"] != p["e"]) != (q["d"] != q["e"]) for p, q in zip(pieces, pieces[1:])),
                "sloped_tiles": sum(p["kind"] == "track" and bool(grid["slope"][p["tile"][1], p["tile"][0]]) for p in pieces)}

    (ax, ay), (bx, by) = a.at(0, 0), b.at(0, 0)
    return {"railtype": railtype, "steps": steps, "stations": [info_a, info_b],
            "stats": {"out": stats(out), "back": stats(back), "distance": abs(ax - bx) + abs(ay - by), "steps": len(steps),
                      "signals": sum(s["name"] == "signal" for s in steps), "site_pairs_tried": attempt,
                      "seconds": round(time.time() - t0, 1)}}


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
