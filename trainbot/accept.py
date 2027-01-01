"""A town station that stopped accepting a cargo takes it again.

Houses come and go, and a station accepts a cargo only while enough of them in its reach take it. When that ends, the trains drive to and fro with
the same load and earn nothing. The remedy of any player: one more station tile, joined to the same station, on free land closer to the middle.
A council that is angry about felled trees refuses that. New trees make up for it; the bot never pays a council.
"""
import lines_base as w

WAIT = 60      # days until the next try
DAY = 74       # ticks
LOST = 180     # days without acceptance after which the source may get another line, also when only an angry council is in the way
ENOUGH = 8     # eighths: what the game asks for
MOST = 20_000  # the price of one tile, also when the land is dear
SPARE = 12     # below this a town station is made stronger before it is too late
TRIES = 20
TILES = 3      # at most this many tiles at a time: often no single one is enough, but a few together are
LOCAL = 20     # tiles: whose land it is, for the council
TREE = 7       # what one new tree adds to the opinion of the council
FRIEND = -150  # below -200 most councils refuse a station


def missing(world, line):
    """True when the last station of the line does not accept its cargo. The game leaves a cargo out that is neither rated nor accepted there."""
    s = next((s for s in world.stations if s['id'] == (line.get('stations') or [None])[-1]), None)
    return bool(s) and not next((g[3] for g in s['cargo'] if g[0] == line['cargo']), False)


def spots(c, s, cargo, limit, size, source=None, least=ENOUGH):
    """Free tiles near the station with which it would accept the cargo, or reach the industry `source`, as (tile, axis): the best first, those beside track last."""
    ends = [s['tile'], [s['tile'][0] + s['w'] - 1, s['tile'][1] + s['h'] - 1], *s.get('feet', [])]; xs, ys = zip(*ends); x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    ox, oy = max(1, x1 - limit), max(1, y1 - limit); W, H = min(size[0] - 2, x0 + limit) - ox + 1, min(size[1] - 2, y0 + limit) - oy + 1
    T = {(ox + k % W, oy + k // W): r[0] >> 4 for k, r in enumerate(c.tiles(ox, oy, W, H))}
    fits = lambda x, y: max(x1, x) - min(x0, x) < limit and max(y1, y) - min(y0, y) < limit
    rail = lambda x, y, *way: any(T.get((x + i, y + j), 0) in (1, 5, 9) for i, j in way)  # its own rails must never meet the track beside it
    axes = {t: [a for a, way in enumerate((((1, 0), (-1, 0)), ((0, 1), (0, -1)))) if not rail(*t, *way)] for t, kind in T.items() if kind in (0, 4) and fits(*t) and not any(T.get((t[0] + i, t[1] + j), 0) == 5 for i, j in ((1, 0), (-1, 0), (0, 1), (0, -1)))}
    free = [t for t, a in axes.items() if a]; out = []
    for k in range(0, len(free), 256):
        some = free[k:k + 256]; out += [(a['accepts'].get(str(cargo), 0) if source is None else ENOUGH * (source in a['industries']), t) for t, a in zip(some, c.call('catchment', list=[[*t, 1, 1] for t in some], join=s['id'])['areas'])]
    return [(t, axes[t][0]) for n, t in sorted(out, key=lambda q: (len(axes[q[1]]) < 2, -q[0], q[1])) if n >= least]


def plant(c, world, town, crew):
    """Trees on open grass around a town until its council thinks well enough of us. Returns how many."""
    (x, y), size = town['tile'], world.status['map']; ox, oy = max(1, x - LOCAL), max(1, y - LOCAL); W, H = min(size[0] - 2, x + LOCAL) - ox + 1, min(size[1] - 2, y + LOCAL) - oy + 1
    T = {(ox + k % W, oy + k // W): r for k, r in enumerate(c.tiles(ox, oy, W, H))}; far = lambda t, p: abs(t[0] - p[0]) + abs(t[1] - p[1])
    mine = lambda t: all(far(t, q['tile']) > far(t, town['tile']) for q in world.towns if q is not town)
    grass = lambda r: r[0] >> 4 == 0 and r[6] >> 2 & 7 == 0
    track = lambda t: any(T.get((t[0] + i, t[1] + j), [0])[0] >> 4 in (1, 5, 9) for i in (-2, -1, 0, 1, 2) for j in (-2, -1, 0, 1, 2))  # there a station may have to grow
    spots = sorted((t for t, r in T.items() if grass(r) and far(t, town['tile']) < LOCAL and mine(t)), key=lambda t: (track(t), -far(t, town['tile'])))
    b, n = crew(c, MOST, world.reserve), 0
    for t in spots[:max(0, (FRIEND - town['rating']) // TREE + 1)]:
        r = b._post({'name': 'trees', 'args': {'tile': list(t), 'end': list(t)}})
        if not r.get('ok') and 'limit' in str(r.get('error')): break
        n += bool(r.get('ok'))
    return n


def apart_from_source(c, world, line):
    """True when the first station does not reach the industry whose cargo it should load."""
    import hook
    here = any(s['id'] == line['stations'][0] for s in world.stations)
    return here and isinstance(line['src'], int) and any(i['id'] == line['src'] for i in world.industries) and line['src'] not in hook.serves(c, line['stations'][0], world.stations)


def extend(c, world, line, s, crew, goal, least=1):
    """Joins up to TILES tiles to station s, each time the one that adds most, until it accepts the cargo with `goal` eighths.
    Returns (eighths before, eighths now, [tiles], price, whether a council refused)."""
    takes = lambda: c.call('catchment', list=[[*s['tile'], 1, 1]], join=s['id'])['areas'][0]['accepts'].get(str(line['cargo']), 0)
    first = now = takes(); built, paid, angry = [], 0, False
    while now < goal and len(built) < TILES:
        for tile, axis in spots(c, s, line['cargo'], world.limits['station_spread'], world.status['map'], least=now + least)[:TRIES]:
            args = {'tile': list(tile), 'railtype': 0, 'axis': axis, 'platforms': 1, 'length': 1, 'join': s['id']}; test = c.cmd('station', args, test=True)
            angry |= 'authority' in str(test.get('error', ''))
            if test.get('ok') and paid + test.get('cost', 0) <= min(MOST, world.spendable): break
        else: break
        b = crew(c, MOST, world.reserve); b._buy({'name': 'station', 'args': args}, lambda: b._tile(tile)[0] >> 4 == 5)
        built.append(tuple(tile)); paid += test['cost'];
        s = s | {'feet': [*s.get('feet', []), list(tile)]}; was, now = now, takes()  # the next one must keep the whole station within the spread
        if now <= was: break
    return first, now, built, paid, angry


def strengthen(c, world, line, crew):
    """A town station that accepts the cargo with hardly a house to spare gets one more tile, before the next demolished house ends the line."""
    if not isinstance(line['dst'], str): return False
    s = next((s for s in world.stations if s['id'] == (line.get('stations') or [None])[-1]), None)
    if not s or missing(world, line): return False
    now = c.call('catchment', list=[[*s['tile'], 1, 1]], join=s['id'])['areas'][0]['accepts'].get(str(line['cargo']), 0); what = world.cargos[line['cargo']]['name']
    if not ENOUGH <= now < SPARE: return False
    first, now, built, paid, _ = extend(c, world, line, s, crew, SPARE)
    if built: w.log(f"{s['name']} accepts {what} with {first} eighths where 8 are needed, so it got {len(built)} more tile{'s' * (len(built) > 1)} at {', '.join(map(str, built))} for {paid:,}: {now} now"); return True
    w.log(f"{s['name']} accepts {what} with {first} eighths where 8 are needed, and no free tile near it adds to that: a few demolished houses would end {line['a']} - {line['b']}"); return False


def widen(c, world, line, crew, today, source=False):
    """Join one tile to the last station of the line, or with `source` to the first. True when that was done."""
    if today - line.get('widened', -9999) < WAIT: return False
    line['widened'] = today; angry = False; s = next(s for s in world.stations if s['id'] == line['stations'][0 if source else -1]); what = world.cargos[line['cargo']]['name']; does = f"it reaches {line['a']}" if source else f'it accepts {what} again'
    if not source:
        first, now, built, paid, angry = extend(c, world, line, s, crew, ENOUGH)
        if built: w.log(f"{line['a']} - {line['b']}: the station has {len(built)} more tile{'s' * (len(built) > 1)} at {', '.join(map(str, built))} for {paid:,}, and accepts {what} with {now} eighths instead of {first}; 8 are needed")
        if now >= ENOUGH: line['paid'] = today; return True
    for tile, axis in spots(c, s, line['cargo'], world.limits['station_spread'], world.status['map'], line['src'])[:TRIES] if source else ():
        args = {'tile': list(tile), 'railtype': 0, 'axis': axis, 'platforms': 1, 'length': 1, 'join': s['id']}; test = c.cmd('station', args, test=True)
        angry |= 'authority' in str(test.get('error', ''))
        if not test.get('ok') or test.get('cost', 0) > min(MOST, world.spendable): continue
        b = crew(c, MOST, world.reserve); b._buy({'name': 'station', 'args': args}, lambda: b._tile(tile)[0] >> 4 == 5)
        w.log(f"{line['a']} - {line['b']}: the station has one more tile at {tile} for {test['cost']:,}, so {does}"); line['paid'] = today; return True
    town = next((t for t in world.towns if 't%s' % t.get('id') == line.get('dst') and not source), None)
    if not source: line['refused'] = not angry or world.status['tick'] - line.get('shut', world.status['tick']) >= LOST * DAY  # then the factory may get a line to another town
    if angry and not town: town = min(world.towns, key=lambda t: abs(t['tile'][0] - s['tile'][0]) + abs(t['tile'][1] - s['tile'][1]), default=None)
    if angry and town and (n := plant(c, world, town, crew)):
        line['widened'] = today - WAIT; w.log(f"{line['a']} - {line['b']}: the council of {town['name']} refuses another station tile ({town['rating']}), so {n} trees were planted there"); return False
    w.log(f"{line['a']} - {line['b']}: no free tile near the station would help: with one {does}"); return False
