"""One line from start to finish: plan, build, repair or undo, buy trains."""
import json, os, time
import builder, config, planner
H, SERVER, PORT = config.DATA, config.SERVER, config.PORT
plain = lambda o: o.item() if hasattr(o, 'item') else str(o)
def log(*a): print(time.strftime('%H:%M:%S'), *(x.replace('bot.cmd', 'bot' + config.CMD) if isinstance(x, str) else x for x in a), flush=True)

class Fast(builder.Builder):
    def __init__(self, *a, **k): super().__init__(*a, **k); self.mine = []; self.tracks = {}
    def use(self, plan):
        self.tracks = {}
        for s in plan['steps']:
            if s['name'] == 'track': self.tracks.setdefault(tuple(s['args']['tile']), set()).add(s['args']['track'])
    def _forbidden(self, step):
        if super()._forbidden(step): return True
        if step['name'] != 'track': return False
        t = self._tile(step['args']['tile'])  # never join another line: foreign track bits on this tile
        if t[0] >> 4 != 1: return False
        bits = {i for i in range(6) if t[6] >> i & 1}
        return bool(bits - self.tracks.get(tuple(step['args']['tile']), set()))
    def _build_step(self, i, step):
        r = super()._build_step(i, step)
        if r == 'built': self.mine.append(step)
        return r
    def estimate(self, steps):
        res = []
        for i in range(0, len(steps), 200): res += self.c.test_many([builder.command(s) for s in steps[i:i + 200]])
        touched, cost, fails, later, there, dig = set(), 0, [], 0, 0, 0
        for i, (s, r) in enumerate(zip(steps, res, strict=True)):
            t = builder.step_tiles(s); e = r.get('error') or ''
            if r.get('ok'): cost += max(0, r['cost']); dig = max(0, r['cost']) if s['name'] == 'lower' else dig
            elif builder.ALREADY.search(e): pass
            elif t & touched or builder.TRANSIENT.search(e): later += 1; cost += 4 * dig if s['name'] == 'tunnel' else 0  # it cannot be priced before its mouths are dug
            elif self.exists(s): there += 1  # built by an earlier try: a town that refuses a second copy is no failure
            else: fails.append({'step': i, 'name': s['name'], 'tile': s['args']['tile'], 'error': e})
            touched |= t
        return {'cost': cost, 'todo': len(steps), 'existing': there, 'unpriced': later, 'failures': fails}

real_sites = planner.find_sites
def site_of(info):
    ref = planner.Site(0, 0, info['exit'], info['length'], 0, None)
    pts = [ref.at(u, v) for u in range(info['length']) for v in (0, 1)]
    return planner.Site(info['tile'][0] - min(p[0] for p in pts), info['tile'][1] - min(p[1] for p in pts),
                        info['exit'], info['length'], info['houses'], None)

def route(c, grid, job, blocked):
    """Plan with the bridges and train speeds that exist in this game now."""
    rt = job.get('railtype', config.RAILTYPE); bridges = c.call('bridges')['bridges']
    speed = max((e['speed'] for e in c.engines() if not e['wagon'] and e['railtypes'] >> rt & 1), default=0)
    old, planner.MAX_SPAN = planner.MAX_SPAN, min(20, max((b[3] for b in bridges), default=1))
    try: return planner.plan_route(grid, tuple(job['a_xy']), tuple(job['b_xy']), names=(job['a'], job['b']), blocked=blocked, railtype=rt, bridges=bridges, speed=speed)
    finally: planner.MAX_SPAN = old

def make_plan(c, job, blocked, fixed):
    size = tuple(c.status()['map']); grid = planner.grid_from_bridge(c._exchange, size)
    own = c.stations()  # the bridge lists only our own
    calls = iter((0, 1))
    def sites(grid, free, kind, town, length, toward, radius=30, keep=12):
        n = next(calls)
        if fixed: return [site_of(fixed[n])]
        k = kind.copy()  # houses our stations already serve do not count for a new one
        for s in own:
            x, y = s['tile'] if 'tile' in s else (s['x'], s['y'])
            a = k[max(0, y - 9):y + 10, max(0, x - 9):x + 10]; a[a == planner.HOUSE] = planner.TREES
        return real_sites(grid, free, k, town, length, toward, radius, keep)
    planner.find_sites = sites
    try: plan = route(c, grid, job, blocked)
    finally: planner.find_sites = real_sites
    plan['steps'].sort(key=lambda s: not str(s.get('line', '')).startswith('station'))
    return json.loads(json.dumps(plan, default=plain))

def undo(b, steps):
    """Remove only the open-line pieces this worker built for this plan."""
    if hasattr(b, 'undo_batch'): return b.undo_batch([s for s in steps if s.get('line') in ('out', 'back') and s['name'] in ('track', 'bridge', 'tunnel')])
    for s in reversed(steps):
        if s.get('line') not in ('out', 'back') or s['name'] not in ('track', 'bridge', 'tunnel') or not b.exists(s): continue
        a = s['args']
        cmd = {'name': 'remove_track', 'args': {'tile': a['tile'], 'track': a['track']}} if s['name'] == 'track' else {'name': 'clear', 'args': {'tile': a['tile']}}
        b._post(cmd); b._wait(lambda: not b.exists(s))

def line(c, job, dry_run=True):
    b = Fast(c, config.BUDGET, company=config.COMPANY, server=SERVER, live=True, dry_run=dry_run, reserve=config.RESERVE,
             log_file=H / f'build_log_{PORT}.jsonl', stop_file=config.STOP)
    blocked = [tuple(t) for t in job.get('blocked', [])]; fixed = None
    if job.get('repair') and not dry_run:
        old = json.load(open(H / job['repair'])); b.use(old)
        undo(b, old['steps'][:job['built']]); fixed = old['stations']
    began = time.time()
    for attempt in range(6):
        if attempt and time.time() - began > 180: return 'gave up after 180 s', b.spent
        plan = make_plan(c, job, blocked, fixed); b.use(plan); b.mine = []
        json.dump(plan, open(H / f"plan_{job['id']}.json", 'w'))
        log(job['a'], '-', job['b'], 'try', attempt, plan['stats']['distance'], 'tiles, houses', [s['houses'] for s in plan['stations']])
        r = b.build(plan); log(json.dumps(r, default=plain)[:450])
        if r['status'] in ('done', 'dry_run'): break
        if r['status'] != 'failed': return r['status'], b.spent
        bad = [tuple(f['tile']) for f in r['estimate']['failures']] or ([tuple(r['avoid'])] if r.get('avoid') else [])
        no = [f['tile'] for f in r['estimate']['failures'] if 'authority' in f['error'].lower()] or ([r['avoid']] if r.get('avoid') and 'authority' in str(r.get('reason', '')).lower() else [])
        if no:  # another site in the same town would be refused too
            d = lambda k: abs(job[k][0] - no[0][0]) + abs(job[k][1] - no[0][1])
            return 'town refuses ' + (job['a'] if d('a_xy') < d('b_xy') else job['b']), b.spent
        if not bad: return 'failed', b.spent
        blocked += bad
        if any(s.get('line') in ('station_a', 'station_b') for s in b.mine) or fixed:
            st = [i for i, s in enumerate(plan['steps']) if str(s.get('line')).startswith('station')]
            if r.get('step', 0) in st: return 'station blocked', b.spent
            fixed = plan['stations']; undo(b, b.mine)
    else: return 'failed', b.spent
    if dry_run: return 'dry run', 0
    b.budget = min(config.BUDGET * 3 // 2, max(b.budget, b.spent + job['trains'] * 140_000 + 60_000))  # an expensive track must not cost the line its trains
    t = b.trains(plan, job['trains']); log(json.dumps(t, default=plain)[:300])
    return ('done' if t['status'] == 'done' else 'trains ' + t['status']), b.spent

class Lock:
    def __enter__(self):
        while True:
            try: self.f = os.open(H / 'queue.lock', os.O_CREAT | os.O_EXCL); return
            except (FileExistsError, PermissionError): time.sleep(.05)
    def __exit__(self, *a): os.close(self.f); os.remove(H / 'queue.lock')
def update(fn):
    with Lock():
        q = json.load(open(H / 'queue.json')); r = fn(q); json.dump(q, open(H / 'queue.json', 'w'), indent=1); return r
