"""Checks on the paired layout of a plan: adjacent lanes, one driving side, never two directions on one track. Used by the tests."""
STEP = [(-1, 0), (0, 1), (1, 0), (0, -1)]


def tiles(piece):
    x, y, d, _, span = piece
    return [(x + STEP[d][0] * k, y + STEP[d][1] * k) for k in range(span + 2 if span else 1)]


def lane_problems(plan):
    """(problems, number of tiles of the second lane that are not adjacent)."""
    lanes, bad = plan["mainline"]["lanes"], []
    if plan["mainline"]["drive"] != "right":
        bad.append("trains must keep to the right")
    used, left, ways = {}, set(), {}
    for name in ("out", "back"):
        for p in lanes[name]:
            x, y, d, e, span = p
            for t in tiles(p):
                key = (t, "span" if span and t not in (tiles(p)[0], tiles(p)[-1]) else frozenset(((d + 2) % 4, e)))
                if key in used and used[key] != name and key[1] != "span":
                    bad.append(f"head-on: both lanes use the same track at {t}")
                used[key] = name
                if name == "out":
                    for q in (d, e):
                        left.add((t[0] + STEP[(q + 3) % 4][0], t[1] + STEP[(q + 3) % 4][1]))
                    if d == e:
                        ways.setdefault((t[0] + STEP[(d + 3) % 4][0], t[1] + STEP[(d + 3) % 4][1]), set()).add(d)
                    if not span and e == (d + 1) % 4:
                        left.add(t)
    apart = 0
    for p in lanes["back"]:
        for t in tiles(p):
            apart += t not in left
    for p in lanes["back"]:  # next to a straight stretch, on its left, trains must come the other way
        for t in tiles(p):
            if p[2] == p[3] and t in ways and p[2] % 2 == min(ways[t]) % 2 and p[2] ^ 2 not in ways[t]:
                bad.append(f"both lanes run the same way at {t}")
    return bad, apart
