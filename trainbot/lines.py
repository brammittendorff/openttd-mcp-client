"""Fast building: batched commands, sites chosen by population, stations spread over the city."""
import json, time
import numpy as np
import builder, config, planner
import lines_base as w
from pipe import PipeMixin, spread
class Pipe(PipeMixin, w.Fast): pass
def houses(c, x, y, r=60):
    x0, y0 = max(0, x - r), max(0, y - r)
    return c.call('houses', x=x0, y=y0, w=2 * r, h=2 * r)['houses']
BUILDER = [None]
def level_site(c, name, xy, toward, W, blocked, max_cost=150_000):
    """Make one flat station site near a town by moving land at most one step. Only free land; checked flat afterwards."""
    b = BUILDER[0]
    if b is None or b.dry_run: return False
    grid = planner.grid_from_bridge(c._exchange, tuple(c.status()['map'])); kind, free, _ = planner.masks(grid, blocked)
    x, y = xy; near = grid['z'][max(0, y - 30):y + 31, max(0, x - 30):x + 31]; found = []
    planner.WEIGHT, cat, planner.CATCHMENT = W, planner.CATCHMENT, 7
    try:
        for h in np.unique(near):
            ok = free & (abs(grid['z'].astype(int) - int(h)) <= 1)
            g = dict(grid, slope=np.where(ok, 0, 1), z=np.full(grid['z'].shape, h, grid['z'].dtype))
            found += [(s.houses, int(h), s) for s in planner.find_sites(g, ok, kind, xy, 7, toward, 30, 4)]
    finally: planner.WEIGHT, planner.CATCHMENT = None, cat
    for value, h, s in sorted(found, key=lambda f: -f[0])[:12]:
        t = s.footprint() + s.runout(0) + s.runout(1); x0, y0, x1, y1 = min(p[0] for p in t), min(p[1] for p in t), max(p[0] for p in t) + 1, max(p[1] for p in t) + 1
        for a, e in (((x0, y0), (x1, y1)), ((x1, y1), (x0, y0)), ((x0, y1), (x1, y0)), ((x1, y0), (x0, y1))):
            if int(grid['height'][a[1], a[0]]) != h: continue
            cmd = {'name': 'level', 'args': {'tile': list(a), 'end': list(e)}}; r = c.cmd('level', cmd['args'], test=True)
            if not r.get('ok') or r['cost'] > max_cost or not b._post(cmd).get('ok'): break
            b.appear_timeout = 4
            flat = b._wait(lambda: all(q[7] == 0 for q in c.call('tiles_at', list=[list(p) for p in s.footprint()])['tiles']))
            b.appear_timeout = 20.0; w.log('level', name, s.at(0, 0), 'people/10', value, 'cost', r['cost'], 'flat' if flat else 'not flat')
            if flat: return True
            break
    return False
def weights(c, job):
    size = tuple(c.status()['map']); W = np.zeros(size[::-1], np.int64)
    for t in ('a_xy', 'b_xy'):
        for q in houses(c, *job[t]): W[q[1], q[0]] = q[2] // 10
    for s in c.stations():
        x, y = s['tile']; W[max(0, y - 4):y + s['h'] + 4, max(0, x - 4):x + s['w'] + 4] = 0
    return W
def tiles_of(plan):
    out = set()
    for q in plan['steps']:
        if q['name'] == 'signal': continue
        if q['name'] == 'bridge':
            (x, y), (u, v) = q['args']['tile'], q['args']['end']; out |= {(i, j) for i in range(min(x, u), max(x, u) + 1) for j in range(min(y, v), max(y, v) + 1)}
        else: out |= {tuple(t) for t in builder.step_tiles(q)}
    return out
def claims():
    """Tiles other bots are building on right now."""
    out = set()
    for f in w.H.glob('claim_*.json'):
        if f.name != f'claim_{w.PORT}.json' and time.time() - f.stat().st_mtime < 400: out |= {tuple(t) for t in json.load(open(f))}
    return out
def make_plan(c, job, blocked, fixed):
    """Plan around the lines other bots have in progress, then reserve our own tiles."""
    for attempt in range(3):
        other = claims(); plan = plan_free(c, job, list(blocked) + sorted(other), fixed); mine = tiles_of(plan)
        with w.Lock():
            if not mine & (claims() - other):
                json.dump(sorted(mine), open(w.H / f'claim_{w.PORT}.json', 'w')); return plan
        w.log('another bot took part of this route, planning again')
    raise planner.PlanError('no route found: other bots keep building there')
def plan_free(c, job, blocked, fixed):
    if job.get('sites') and not fixed:  # the pair of sites the offline checker proved
        F = {t for s in job['sites'] for t in w.site_of(s).footprint()}
        if not F & {tuple(t) for t in blocked}:
            try: return plan_once(c, job, blocked, job['sites'])
            except planner.PlanError as e: w.log('checked sites no longer work:', e)
    for attempt in range(3):
        try: return plan_once(c, job, blocked, fixed)
        except planner.PlanError as e:
            if fixed or attempt == 2 or 'no flat' not in str(e): raise
            side = 'a' if str(e).endswith('of ' + job['a']) else 'b'; other = 'b' if side == 'a' else 'a'
            if not level_site(c, job[side], tuple(job[side + '_xy']), tuple(job[other + '_xy']), weights(c, job), blocked): raise
MIN_PEOPLE = 300  # in tens, within reach after spreading: a station with nobody around it never earns
def enough(sites):
    good = [s for s in sites if s.houses >= MIN_PEOPLE]
    if sites and not good: raise planner.PlanError(f'too few people in reach: best site has {max(s.houses for s in sites) * 10}')
    return good
def plan_once(c, job, blocked, fixed):
    size = tuple(c.status()['map']); grid = planner.grid_from_bridge(c._exchange, size); W = np.zeros(size[::-1], np.int64)
    for t in ('a_xy', 'b_xy'):
        for q in houses(c, *job[t]): W[q[1], q[0]] = q[2] // 10
    for s in c.stations():  # people our stations already serve do not count
        x, y = s['tile']; W[max(0, y - 4):y + s['h'] + 4, max(0, x - 4):x + s['w'] + 4] = 0
    n = iter((0, 1)); real, cat = planner.find_sites, planner.CATCHMENT
    planner.WEIGHT, planner.CATCHMENT = W, 7
    planner.find_sites = lambda *a, **k: [w.site_of(fixed[i])] if (i := next(n)) is not None and fixed else enough(real(*a, **k))
    try: plan = planner.plan_route(grid, tuple(job['a_xy']), tuple(job['b_xy']), names=(job['a'], job['b']), blocked=blocked, railtype=job.get('railtype', config.RAILTYPE))
    finally: planner.find_sites, planner.WEIGHT, planner.CATCHMENT = real, None, cat
    plan['steps'].sort(key=lambda s: not str(s.get('line', '')).startswith('station'))
    return json.loads(json.dumps(plan, default=w.plain))
def size(st): return (st['length'], st['platforms']) if st['axis'] == 0 else (st['platforms'], st['length'])
def scrap(b):
    """Clear what this worker itself built for a line that was given up, so the site and the houses stay usable."""
    own = {}
    for s in b.log_built: own[(s['name'], tuple(s['args']['tile']), s['args'].get('track'))] = s
    left = [s for s in own.values() if s['name'] in ('track', 'bridge', 'station', 'depot')]
    b.undo_batch([s for s in left if s['name'] in ('track', 'bridge')]); n = 0
    for s in left:
        if s['name'] not in ('station', 'depot') or not b.exists(s): continue
        for t in builder.step_tiles(s): b.c.cmd('clear', {'tile': list(t)}, test=False); n += 1; time.sleep(.05)
    w.log('scrapped', len(left), 'pieces', n, 'station/depot tiles')
def line(c, job, dry_run=True):
    made = []; base = Pipe
    class P(base):
        def __init__(s, *a, **k): super().__init__(*a, **k); made.append(s); BUILDER[0] = s
    w.Fast, keep = P, w.Fast; mp, w.make_plan = w.make_plan, make_plan
    try: st, spent = w.line(c, job, dry_run)
    except planner.PlanError as e: st, spent = f'no route: {e}', made[-1].spent if made else 0
    finally: w.Fast, w.make_plan = keep, mp
    finally_claim = w.H / f'claim_{w.PORT}.json'
    if finally_claim.exists(): finally_claim.unlink()
    if made and made[-1].posted and not st.startswith(('done', 'trains', 'uncertain', 'refused', 'stopped')): scrap(made[-1])
    if st == 'done' or st.startswith('trains '):  # also when trains fell short: an unspread station may reach no houses at all
        plan = json.load(open(w.H / f"plan_{job['id']}.json")); b = made[-1]
        for s in plan['stations']:
            try: w.log('spread', s['town'], json.dumps(spread(b, s['tile'], *size(s)), default=w.plain))
            except builder.Halt as h: w.log('spread stopped', h.status, h.reason)
        spent = b.spent
    return st, spent
