"""Batched building (one bot, 12 commands per round) and spread stations. """
import time
import builder, config
from bridge_client import Out, Slow, seen, settle
from builder import Halt, command, step_tiles
BATCH = 12

def runs(steps):
    """Group consecutive track steps into straight or diagonal stretches the game can lay with one drag."""
    out = []
    for s in steps:
        if out and s['name'] == 'track' and out[-1][-1]['name'] == 'track' and len(out[-1]) < 64:
            g, a, b = out[-1], out[-1][-1]['args'], s['args']; dx, dy = b['tile'][0] - a['tile'][0], b['tile'][1] - a['tile'][1]; t, u = a['track'], b['track']
            same = len(g) < 2 or (dx, dy) == (a['tile'][0] - g[-2]['args']['tile'][0], a['tile'][1] - g[-2]['args']['tile'][1])
            straight = t == u and ((t == 0 and dy == 0 and abs(dx) == 1) or (t == 1 and dx == 0 and abs(dy) == 1)) and same
            back = len(g) < 2 or b['tile'] != g[-2]['args']['tile']
            diagonal = {t, u} in ({2, 3}, {4, 5}) and abs(dx) + abs(dy) == 1 and back
            if a['railtype'] == b['railtype'] and (straight or diagonal): g.append(s); continue
        out.append([s])
    return out
def split(g, old):
    out = []; cur = []
    for s in g:
        if id(s) in old:
            if cur: out.append(cur)
            cur = []
        else: cur.append(s)
    return out + ([cur] if cur else [])
def run_command(g):
    if len(g) == 1: return command(g[0])
    a = g[0]['args']; return {'name': 'track_line', 'args': {'tile': a['tile'], 'end': g[-1]['args']['tile'], 'railtype': a['railtype'], 'track': a['track']}}

class PipeMixin:
    cache = None
    @property
    def log_built(self): return self.__dict__.setdefault('_built', [])
    def _build_step(self, i, step):
        r = super()._build_step(i, step)
        if r == 'built': self.log_built.append(step)
        return r
    def _tile(self, xy):
        if self.cache is not None and tuple(xy) in self.cache: return self.cache[tuple(xy)]
        return super()._tile(xy)
    def _load(self, steps):
        t = sorted({tuple(x) for s in steps for x in step_tiles(s)})
        self.cache = dict(zip(t, self.c.call('tiles_at', list=[list(x) for x in t])['tiles']))
    def estimate(self, steps):
        """Also find track that would join another line or cross a road, which the game itself allows."""
        out = super().estimate(steps); known = {f['step'] for f in out['failures']}
        try:
            for k in range(0, len(steps), 400):
                self._load(steps[k:k + 400])
                out['failures'] += [{'step': i, 'name': s['name'], 'tile': s['args']['tile'], 'error': 'would make a level crossing or join another line'}
                                    for i, s in enumerate(steps[k:k + 400], k) if s['name'] == 'track' and i not in known and self._forbidden(s)]
        finally: self.cache = None
        out['failures'].sort(key=lambda f: f['step']); return out
    def _batch(self, start, groups):
        """Post up to BATCH independent runs. Every tile is checked before and after; leftovers go one by one."""
        self._check_stop(); self._late(); steps = [s for g in groups for s in g]; done = set()
        try:
            self._load(steps)
            for i, s in enumerate(steps):
                if self._forbidden(s): raise Halt('failed', 'would make a level crossing or join another line', start + i, s['args']['tile'])
            old = {id(s) for s in steps if self.exists(s)}
            # A run that is partly there already is cut at the pieces that exist.
            todo = [r for g in groups for r in split(g, old)]
            for k in range(0, len(todo), BATCH):
                part = todo[k:k + BATCH]; cmds = [run_command(r) for r in part]
                good = [(r, x, t['cost']) for r, x, t in zip(part, cmds, self.c.test_many(cmds)) if t.get('ok')]
                if not good: continue
                cost = sum(max(0, g[2]) for g in good); st = self._guard(); self._afford(cost, st['money'])
                self._log(event='post_many', cmds=[g[1] for g in good], cost=cost, company=st['company'], server=st.get('server_address'))
                self.spent += cost; self.posted += len(good)
                try: res = self.c.call('post_many', cmds=[g[1] for g in good])['results']
                except Slow as e: self.spent -= cost; self.posted -= len(good); raise Halt('slow', str(e)) from e
                except builder.BridgeError as e: raise Halt('uncertain', f'no reply after a batch: {e}') from e
                sent = [s for g, r in zip(good, res) if r.get('ok') and r.get('posted') for s in g[0]]; end = time.monotonic() + 6
                while sent and time.monotonic() < end:
                    self._load(steps)
                    if all(self.exists(s) for s in sent): seen(self.c); break
                    time.sleep(.03)
                else:  # a slow server, or it refused something: only when all of it is through does the map say what is missing
                    if sent: self._through(); self._load(steps)
                for s in sent:
                    if self.exists(s): done.add(id(s)); self.mine.append(s); self.log_built.append(s)
        finally: self.cache = None
        for i, s in enumerate(steps):
            if id(s) in old: self.count['existing'] += 1
            elif id(s) in done: self.count['built'] += 1
            else: self.count[self._build_step(start + i, s)] += 1
    def _late(self):
        """Pieces of a halted look may still be on their way. Sent twice, the first ones would pass for the second."""
        if getattr(getattr(self.c, 'queue', None), 'late', False): self.cache = None; self._through()
    def _through(self):
        try: settle(self.c)
        except Slow as e: raise Halt('slow', str(e)) from e
    def undo_batch(self, steps):
        """Remove our own open-line pieces of an abandoned plan."""
        for i in range(0, len(steps), BATCH):
            part = steps[i:i + BATCH]; self._check_stop(); self._late(); self._load(part); there = [s for s in part if self.exists(s)]; self.cache = None
            cmds = [{'name': 'remove_track', 'args': {'tile': s['args']['tile'], 'track': s['args']['track']}} if s['name'] == 'track' else {'name': 'clear', 'args': {'tile': s['args']['tile']}} for s in there]
            if not cmds: continue
            st = self._guard(); self._log(event='post_many', cmds=cmds, cost=0, company=st['company'], server=st.get('server_address'))
            try: self.c.call('post_many', cmds=cmds)
            except Slow as e: raise Halt('slow', str(e)) from e
            end = time.monotonic() + 5
            while time.monotonic() < end:
                self._load(there); gone = not any(self.exists(s) for s in there); self.cache = None
                if gone: seen(self.c); break
                time.sleep(.03)
            else: self._through()
            key = lambda s: (s['name'], tuple(s['args']['tile']), s['args'].get('track'))
            self._load(there); dead = {key(s) for s in there if not self.exists(s)}; self.cache = None
            self.log_built[:] = [s for s in self.log_built if key(s) not in dead]  # another bot may build here next
    def build(self, plan):
        steps = plan['steps']; self.count = {'built': 0, 'existing': 0}
        out = {'status': 'dry_run', 'dry_run': self.dry_run}
        try:
            est = out['estimate'] = self.estimate(steps)
            if est['failures']: f = est['failures'][0]; raise Halt('failed', f['error'], f['step'], f['tile'])
            if est['cost'] > self.budget: raise Halt('budget', f"estimate {est['cost']} exceeds budget")
            if not self.dry_run:
                self._guard(); i = 0
                while i < len(steps):
                    kind = 'signal' if steps[i]['name'] == 'signal' else 'rail' if steps[i]['name'] in ('track', 'bridge', 'tunnel') else None
                    if kind is None: self.count[self._build_step(i, steps[i])] += 1; i += 1; continue
                    names = ('signal',) if kind == 'signal' else ('track', 'bridge', 'tunnel'); j = i
                    while j < len(steps) and steps[j]['name'] in names: j += 1
                    batch, used, at = [], set(), i
                    for g in runs(steps[i:j]):
                        t = set().union(*(step_tiles(x) for x in g))
                        if batch and (len(batch) >= BATCH or used & t): self._batch(at, batch); at += sum(map(len, batch)); batch, used = [], set()
                        batch.append(g); used |= t
                    if batch: self._batch(at, batch)
                    i = j
                out['status'] = 'done'
        except Halt as h: out.update(status=h.status, reason=h.reason, step=h.step, avoid=h.tile)
        except builder.BridgeError as e: out.update(status='refused' if isinstance(e, Out) else 'uncertain', reason=str(e))
        return out | self.count | {'spent': self.spent}

SPREAD, R = 12, 4
def spread(b, tile, w, h, *, keep_rating=250, max_new=5, max_demolish=2, min_gain=250):
    """Join single tiles to the station at `tile` so its catchment covers the most people. Never touches roads, rail or other owners."""
    c = b.c; st = next((s for s in c.stations() if s['tile'] == list(tile) and (s['w'], s['h']) == (w, h)), None)
    if not st: return {'status': 'no such station (already spread?)'}
    size = c.status()['map']; x0, y0 = tile; m = SPREAD + R + 1; ox, oy = max(2, x0 - m), max(2, y0 - m); W, H = min(size[0] - 2 - ox, w + 2 * m), min(size[1] - 2 - oy, h + 2 * m)
    rows = c.tiles(ox, oy, W, H); T = {(ox + k % W, oy + k // W): r for k, r in enumerate(rows)}
    houses = {(q[0], q[1]): q for q in c.call('houses', x=ox, y=oy, w=W, h=H)['houses']}
    rating = {t['id']: t['rating'] for t in c.call('towns')['towns']}
    cover = lambda x, y: {(i, j) for i in range(x - R, x + R + 1) for j in range(y - R, y + R + 1) if (i, j) in houses}
    have = set().union(*(cover(x, y) for x in range(x0, x0 + w) for y in range(y0, y0 + h)))
    pop = lambda s: sum(houses[t][2] for t in s)
    before = pop(have); box = [x0, y0, x0 + w - 1, y0 + h - 1]; new = []; razed = 0; bad = set()
    def near_rail(x, y): return any(T.get((x + i, y + j), [0])[0] >> 4 in (1, 5, 9) for i, j in ((0, 1), (1, 0), (0, -1), (-1, 0)))
    while len(new) < max_new:
        best = None
        for x in range(box[2] - SPREAD + 1, box[0] + SPREAD):
            for y in range(box[3] - SPREAD + 1, box[1] + SPREAD):
                t = T.get((x, y))
                if t is None or (x, y) in bad or t[0] & 0x0C: continue
                nb = (min(box[0], x), min(box[1], y), max(box[2], x), max(box[3], y))
                if nb[2] - nb[0] >= SPREAD or nb[3] - nb[1] >= SPREAD or near_rail(x, y): continue
                kind = t[0] >> 4; q = houses.get((x, y))
                if kind in (0, 4): price = 0
                elif q and q[5] and razed < max_demolish and rating.get(q[3], -999) - q[4] >= keep_rating: price = 600 + 2 * q[2]
                else: continue
                gain = pop(cover(x, y) - have) - price
                if gain > min_gain and (best is None or gain > best[0]): best = (gain, x, y, bool(q), nb)
        if not best: break
        _, x, y, house, nb = best; place = {'name': 'station', 'args': {'tile': [x, y], 'railtype': config.RAILTYPE or 0, 'axis': 0, 'platforms': 1, 'length': 1, 'join': st['id']}}
        if house:
            r = b._post({'name': 'clear', 'args': {'tile': [x, y]}})
            if not r.get('ok') or not b._wait(lambda: b._tile((x, y))[0] >> 4 == 0): bad.add((x, y)); continue
            razed += 1; rating[houses[(x, y)][3]] -= houses[(x, y)][4]; houses.pop((x, y)); have.discard((x, y))
        r = b._post(place)
        if not r.get('ok') or not b._wait(lambda: b._tile((x, y))[0] >> 4 == 5): bad.add((x, y)); continue
        have |= cover(x, y); box = list(nb); new.append((x, y)); T[(x, y)] = [0x50] + T[(x, y)][1:]
    return {'status': 'ok', 'id': st['id'], 'people_before': before, 'people_after': pop(have), 'new': new, 'demolished': razed}
