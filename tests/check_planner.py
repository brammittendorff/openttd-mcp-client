"""Independent validation of planner.py plans: replays the build steps on a virtual map and drives trains over it."""
import sys
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent / 'trainbot')]
import json
import sys
import time
from collections import Counter, deque
import planner
from lanes import lane_problems

STEP = {0: (-1, 0), 1: (0, 1), 2: (1, 0), 3: (0, -1)}
# edges (NE, SE, SW, NW = 0..3) joined by each track, straight from track_type.h
EDGES = {0: (0, 2), 1: (3, 1), 2: (3, 0), 3: (2, 1), 4: (3, 2), 5: (0, 1)}
# signal bits per (track, exit edge): _signal_along_trackdir in table/signal_data.h
ALONG = {(0, 0): 8, (0, 2): 4, (1, 1): 8, (1, 3): 4, (2, 0): 8, (2, 3): 4, (3, 1): 2, (3, 2): 1,
         (4, 2): 4, (4, 3): 8, (5, 1): 1, (5, 0): 2}
ON_TRACK = {0: 12, 1: 12, 2: 12, 3: 3, 4: 12, 5: 3}


def heading(d_in, e):
    ax, ay = STEP[d_in]
    bx, by = STEP[e]
    return (ax + bx, ay + by)


def bend(h1, h2):
    """Eighth turns between two headings given as vectors."""
    ring = [(-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1)]
    sign = lambda v: (v > 0) - (v < 0)
    a, b = (ring.index((sign(x), sign(y))) for x, y in (h1, h2))
    return min((a - b) % 8, (b - a) % 8)


def head_base(sl, outer):
    """Base height of a bridge head after its foundation, from corner heights; None when the game refuses it.

    Written from the corners on purpose, not from the planner's table: W=1 S=2 E=4 N=8, sides NE SE SW NW.
    """
    if sl >= 15:
        return None
    up = {c for c, b in (("W", 1), ("S", 2), ("E", 4), ("N", 8)) if sl & b}
    out = ({"N", "E"}, {"S", "E"}, {"S", "W"}, {"N", "W"})[outer]
    if not up or up == out:
        return 0
    if len(up) == 1:  # inclined foundation: raises the whole side that holds this corner
        return 0 if up <= out else None
    if up == {"N", "E", "S", "W"} - out:
        return None  # already an incline, facing the wrong way
    return 1  # levelled to the highest corner


def check(grid, plan):
    """Return a list of problems; empty means the plan is sound."""
    bad, grid = [], grid | {k: grid[k].copy() for k in ("z", "slope")}
    rail, owner, station, depot, bridge, signal = {}, {}, {}, {}, {}, {}
    over = set()
    kind = lambda t: int(grid["type"][t[1], t[0]]) >> 4
    slope = lambda t: int(grid["slope"][t[1], t[0]])
    z = lambda t: int(grid["z"][t[1], t[0]])

    def ground(t, what):
        if kind(t) not in (0, 4):
            bad.append(f"{what} at {t} sits on tile type {kind(t)}")
        if int(grid["type"][t[1], t[0]]) & 0x0C:
            bad.append(f"{what} at {t} is under an existing bridge")
        if slope(t) >= 16:
            bad.append(f"{what} at {t} is on a steep slope")

    def claim(t, line, what):
        if owner.setdefault(t, line) != line:
            bad.append(f"{what}: tile {t} used by both {owner[t]} and {line}")

    seen_signal = False
    for st in plan["steps"]:
        a, line, name = st["args"], st["line"], st["name"]
        t = tuple(a["tile"])
        if name != "signal" and seen_signal:
            bad.append(f"{name} at {t} comes after signals")
        if name == "track":
            ground(t, "track")
            halves = rail.get(t, set()) | {a["track"]}
            if halves not in ({2, 3}, {4, 5}):  # the two lanes may only share a tile as separate parallel halves
                claim(t, line, "track")
            elif len(halves) == 2 and slope(t) not in (0, 5, 7, 10, 11, 13, 14):
                bad.append(f"two half tracks on a slope that cannot hold them at {t}")
            if t in station or t in depot or t in bridge:
                bad.append(f"track at {t} overlaps a structure")
            if a["track"] in rail.setdefault(t, set()):
                bad.append(f"duplicate track at {t}")
            rail[t].add(a["track"])
        elif name == "station":
            w, h = (a["length"], a["platforms"]) if a["axis"] == 0 else (a["platforms"], a["length"])
            area = [(t[0] + i, t[1] + j) for i in range(w) for j in range(h)]
            for q in area:
                ground(q, "station")
                claim(q, line, "station")
                station[q] = (line, a["axis"], q[1] if a["axis"] == 0 else q[0])
            if len({(z(q), slope(q)) for q in area}) != 1 or slope(t):
                bad.append(f"station at {t} is not on flat level land")
        elif name == "depot":
            ground(t, "depot")
            claim(t, line, "depot")
            depot[t] = a["dir"]
            q = (t[0] + STEP[a["dir"]][0], t[1] + STEP[a["dir"]][1])
            if sum(((a["dir"] + 2) % 4) in EDGES[k] for k in rail.get(q, ())) != 2:
                bad.append(f"depot at {t} is not joined both ways at {q}")
        elif name == "bridge":
            e = tuple(a["end"])
            dx, dy = e[0] - t[0], e[1] - t[1]
            n = abs(dx) + abs(dy) - 1
            if (dx != 0) == (dy != 0) or n < 1:
                bad.append(f"bridge {t}-{e} is not straight")
                continue
            d = next(k for k, v in STEP.items() if v == ((dx > 0) - (dx < 0), (dy > 0) - (dy < 0)))
            for q in (t, e):
                ground(q, "bridge head")
                claim(q, line, "bridge head")
                if q in rail or q in station or q in depot or q in bridge:
                    bad.append(f"bridge head {q} overlaps")
            zt, ze = head_base(slope(t), (d + 2) % 4), head_base(slope(e), d)
            if zt is None or ze is None:
                bad.append(f"bridge {t}-{e} head on a slope that is not allowed")
                continue
            zt, ze = zt + z(t), ze + z(e)
            if zt != ze:
                bad.append(f"bridge {t}-{e} heads differ in height")
            if n > 64:
                bad.append(f"bridge {t}-{e} is longer than the server allows")
            if a["bridge"] == 12 and n < 2 or a["bridge"] == 9 and n > 2:
                bad.append(f"bridge {t}-{e} type {a['bridge']} cannot span {n}")
            for k in range(1, n + 1):
                q = (t[0] + STEP[d][0] * k, t[1] + STEP[d][1] * k)
                top = z(q) + (2 if slope(q) >= 16 else 1 if slope(q) else 0)
                m5 = int(grid["m5"][q[1], q[0]]) >> 6
                if kind(q) not in (0, 1, 2, 4, 6) or (kind(q), m5) in ((2, 2), (1, 3)):
                    bad.append(f"bridge {t}-{e} crosses tile type {kind(q)} at {q}")
                if top > zt:
                    bad.append(f"bridge {t}-{e} is too low at {q}")
                if q in over or int(grid["type"][q[1], q[0]]) & 0x0C or q in bridge or q in station or q in depot:
                    bad.append(f"bridge {t}-{e} collides at {q}")
                over.add(q)
            bridge[t], bridge[e] = (d, e), ((d + 2) % 4, t)
        elif name == "lower":
            (x0, y0), (x1, y1) = t, a["end"]
            for x in range(x0 - 1, x1 + 1):
                for y in range(y0 - 1, y1 + 1):
                    ground((x, y), "a tunnel mouth")
                    if (x, y) in rail or (x, y) in station or (x, y) in depot or (x, y) in bridge:
                        bad.append(f"land sinks under what was built at {(x, y)}")
            land = planner.sunk(grid, [{"dig": [[a["tile"], a["end"], st["to"]]]}])
            grid["z"][:], grid["slope"][:] = land["z"], land["slope"]
        elif name == "tunnel":
            e = tuple(a["end"])
            dx, dy = e[0] - t[0], e[1] - t[1]
            d = next(k for k, v in STEP.items() if v == ((dx > 0) - (dx < 0), (dy > 0) - (dy < 0)))
            n = abs(dx) + abs(dy) - 1
            for q in (t, e):
                ground(q, "tunnel mouth")
                claim(q, line, "tunnel mouth")
                if q in rail or q in station or q in depot or q in bridge:
                    bad.append(f"tunnel mouth {q} overlaps")
            if slope(t) != (12, 6, 3, 9)[d] or slope(e) != (12, 6, 3, 9)[(d + 2) % 4] or z(t) != z(e):
                bad.append(f"tunnel {t}-{e} does not begin and end in a slope at one height")
            if any(z((t[0] + STEP[d][0] * k, t[1] + STEP[d][1] * k)) <= z(t) for k in range(1, n + 1)):
                bad.append(f"tunnel {t}-{e} comes out on the way")
            bridge[t], bridge[e] = (d, e), ((d + 2) % 4, t)
        elif name == "signal":
            seen_signal = True
            if a["track"] not in rail.get(t, ()) or rail[t] not in ({a["track"]}, {2, 3}, {4, 5}):
                bad.append(f"signal at {t} is not on a single plain track")
                continue
            if (t, a["track"]) in signal:
                bad.append(f"two signals at {t}")
            bits = ON_TRACK[a["track"]] & (ON_TRACK[a["track"]] - 1)
            for _ in range(a["cycles"]):
                bits = ON_TRACK[a["track"]] & ~bits
            signal[t, a["track"]] = bits
            if st["facing"] not in EDGES[a["track"]] or ALONG[a["track"], st["facing"]] != bits:
                bad.append(f"signal at {t} does not serve direction {st['facing']}")
        else:
            bad.append(f"unknown step {name}")
    for t in over:
        if t in station or t in depot or t in bridge:
            bad.append(f"structure under a planned bridge at {t}")

    def moves(t, d, h):
        """Where a train entering tile t in direction d with heading h can go next: (tile, direction, heading)."""
        nxt = lambda q, e: (q[0] + STEP[e][0], q[1] + STEP[e][1])
        if t in bridge:
            bd, other = bridge[t]
            return [(nxt(other, d), d, STEP[d])] if d == bd else []
        if t in station:
            return [(nxt(t, d), d, STEP[d])] if d % 2 == station[t][1] else []
        out = []
        for k in rail.get(t, ()):
            if (d + 2) % 4 not in EDGES[k]:
                continue
            e = next(q for q in EDGES[k] if q != (d + 2) % 4)
            nh = heading(d, e)
            if bend(h, nh) > 1 or ((t, k) in signal and signal[t, k] != ALONG[k, e]):
                continue
            out.append((nxt(t, e), e, nh))
        return out

    def reach(start, d):
        seen, todo = {(start, d, STEP[d])}, deque([(start, d, STEP[d])])
        while todo:
            for s in moves(*todo.popleft()):
                if s not in seen:
                    seen.add(s)
                    todo.append(s)
        return {t for t, _, _ in seen}

    ends = plan["stations"]
    for one, two in (ends, ends[::-1]):
        rows = {}
        for q, v in station.items():
            rows.setdefault((v[0], v[2]), []).append(q)
        mine = station[tuple(one["tile"])][0]
        other = station[tuple(two["tile"])][0]
        targets = [set(v) for k, v in rows.items() if k[0] == other]
        for key, tiles in rows.items():
            if key[0] == mine:
                got = reach(tiles[0], one["exit"])
                if not all(g <= got for g in targets):
                    bad.append(f"platform {key} cannot reach every platform of {two['town']}")
        got = reach((one["depot"][0] + STEP[one["depot_dir"]][0], one["depot"][1] + STEP[one["depot_dir"]][1]), one["depot_dir"])
        if not all(g <= got for g in targets):
            bad.append(f"depot at {one['town']} cannot reach {two['town']}")

    problems, apart = lane_problems(plan)
    bad += problems
    if apart != plan["stats"]["not_adjacent"]:
        bad.append(f"{apart} tiles are not adjacent, the plan reports {plan['stats']['not_adjacent']}")
    # nothing may have to stop with its tail on a junction place
    for slot in plan["mainline"]["slots"]:
        for name in ("out", "back"):
            lane, (i, j) = plan["mainline"]["lanes"][name], slot[name]
            room = 0
            for q in range(i, len(lane)):
                x, y, d, e, span = lane[q]
                here = [k for (t, k) in signal if t == (x, y) and not span and {d ^ 2, e} == set(EDGES[k])]
                if here and room < plan["mainline"]["train_length"]:
                    bad.append(f"signal at {(x, y)} makes a train wait on the junction place of {name}")
                    break
                room += q > j and (span + 2 if span else 1 if d == e else 0.5)

    # each line as laid: every piece must hand over to the next one without a sharp turn
    for line in ("out", "back"):
        src, dst = (ends[0], ends[1]) if line == "out" else (ends[1], ends[0])
        pieces = [s for s in plan["steps"] if s["line"] == line and s["name"] in ("track", "bridge", "tunnel")]
        t, d, h = tuple(pieces[0]["args"]["tile"]), src["exit"], STEP[src["exit"]]
        for p in pieces:
            if tuple(p["args"]["tile"]) != t:
                bad.append(f"{line} breaks at {t}, next piece is {p['args']['tile']}")
                break
            got = moves(t, d, h)
            if len(got) != 1:
                bad.append(f"{line} has {len(got)} ways on at {t}")
                break
            t, d, h = got[0]
        else:
            if d != (dst["exit"] + 2) % 4 or owner.get(t) not in ("station_a", "station_b"):
                bad.append(f"{line} does not end at the {dst['town']} throat")
    return bad


def sabotage(grid, plan):
    """The checker must notice a broken plan; returns the damages it missed."""
    missed = []
    first = lambda p, f: next(i for i, s in enumerate(p["steps"]) if f(s))
    for label, edit in {
        "missing track": lambda p: p["steps"].pop(first(p, lambda s: s["line"] == "out" and s["name"] == "track")),
        "reversed signal": lambda p: p["steps"][first(p, lambda s: s["name"] == "signal" and s["line"] == "back")]["args"].update(
            cycles=1 - p["steps"][first(p, lambda s: s["name"] == "signal" and s["line"] == "back")]["args"]["cycles"]),
        "moved piece": lambda p: p["steps"][first(p, lambda s: s["line"] == "back" and s["name"] == "track")]["args"].update(tile=[5, 5]),
    }.items():
        copy = json.loads(json.dumps(plan))
        edit(copy)
        if not check(grid, copy):
            missed.append(label)
    return missed


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    from player_game import Game
    from planner import PlanError, grid_from_game, plan_route
    game = Game()
    towns = {t["name"]: (t["location"]["x"], t["location"]["y"]) for t in game.towns()}
    grid = grid_from_game(game)
    if len(sys.argv) != 3:
        sys.exit('usage: check_planner.py "Town A" "Town B"')
    pairs = [tuple(sys.argv[1:])]
    failed = 0
    for one, two in pairs:
        t0 = time.time()
        try:
            plan = plan_route(grid, towns[one], towns[two], names=(one, two))
        except PlanError as e:
            print(f"FAIL {one} - {two}: {e}")
            failed += 1
            continue
        plan = json.loads(json.dumps(plan))
        bad = check(grid, plan) + [f"checker missed: {m}" for m in sabotage(grid, plan)]
        failed += bool(bad)
        print("FAIL" if bad else "OK  ", one, "-", two, json.dumps(plan["stats"]), f"total {time.time() - t0:.1f}s")
        for s in plan["stations"]:
            print("    ", s["town"], "station", s["tile"], "axis", s["axis"], "exit", s["exit"], "houses", s["houses"], "depot", s["depot"])
        for b in bad[:12]:
            print("    !", b)
        for b, n in Counter(x.split(" at ")[0] for x in bad).most_common(4) if len(bad) > 12 else ():
            print("    !", n, "x", b)
    sys.exit(bool(failed))
