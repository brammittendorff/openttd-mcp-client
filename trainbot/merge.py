"""Lets one running line use part of another line's track, when that makes its own trip shorter. Always a pair: one host, one guest.

  merge.py find [N]              rank the best N pairs (default 8); reads only
  merge.py plan GUEST HOST       plan the links of a pair (line ids from `find`); reads only
  merge.py reserve ID [--build]  build the links without their first piece: no train can enter
  merge.py switch ID [--build]   open the links and take one old piece out per direction: all trains change over
  merge.py watch ID [DAYS] [--build]  watch the trains; with --build it goes back by itself when something is wrong
  merge.py back ID [--build]     put the old piece back and close the links
  merge.py drop ID [--build]     remove links that are not in use
  merge.py status                all merges

Without --build nothing is changed in the game. The state is kept in data/merge/ID.json, so every step can be repeated after a stop.
"""
import json
import math
import os
import sys
import time

import config
import economy
import link
import tracks
from bridge_client import BridgeError
from builder import SIGNAL_BIT, SIGNAL_MASK, Halt, command, step_tiles

DAY = 74                  # ticks
MAX_TOGETHER = 24         # trains of a pair on one track
LEAST = 40                # tiles a direction must get shorter
FOLDER = config.DATA / 'merge'
LOADING = .15             # measured share of time that trains stand at stations
BRIDGES = (12, 11, 10, 8, 7, 6, 9, 5, 4, 3, 2, 1, 0)  # fastest first


def log(*a): print(time.strftime('%H:%M:%S'), *a, flush=True)
def plain(o): return o.item() if hasattr(o, 'item') else str(o)
def tiles_per_day(speed): return max(speed, 1) * .75 / 192 / 16 * DAY


# -- state -----------------------------------------------------------------
class State(dict):
    """One merge on disk. Written before and after every change, never half."""

    @classmethod
    def load(cls, name):
        f = FOLDER / f'{name}.json'
        if not f.exists(): sys.exit(f'No such merge: {name}. Known: {", ".join(sorted(p.stem for p in FOLDER.glob("*.json"))) or "none"}')
        return cls(json.loads(f.read_text(encoding='utf-8')))

    def save(self, **kw):
        self.update(kw); FOLDER.mkdir(parents=True, exist_ok=True); f = FOLDER / f"{self['id']}.json"
        tmp = f.with_suffix('.new'); tmp.write_text(json.dumps(self, default=plain), encoding='utf-8'); os.replace(tmp, f); return self

    @staticmethod
    def all(): return [State.load(p.stem) for p in sorted(FOLDER.glob('*.json'))]


def key(step): return [step['name'], *step['args']['tile'], step['args'].get('track', -1)]


def tiles_of(steps):
    """Every tile a step stands on or spans."""
    out = set()
    for s in steps:
        if s['name'] in ('station', 'lower'): out |= step_tiles(s); continue
        (x, y), (u, v) = s['args']['tile'], s['args'].get('end') or s['args']['tile']
        out |= {(i, j) for i in range(min(x, u), max(x, u) + 1) for j in range(min(y, v), max(y, v) + 1)}
    return out


# -- the map ---------------------------------------------------------------
class Tiles:
    """Rows of a set of tiles, read in one go."""

    def __init__(self, c, company, tiles):
        t = sorted({tuple(x) for x in tiles}); self.me, self.row = company, {}
        for i in range(0, len(t), 2000):
            self.row.update(zip(t[i:i + 2000], c.call('tiles_at', list=[list(x) for x in t[i:i + 2000]])['tiles']))

    def bits(self, t):
        """Our tracks on a tile of plain rail, else 0."""
        r = self.row[tuple(t)]
        return r[6] & 63 if r[0] >> 4 == tracks.RAIL and r[3] & 31 == self.me and r[6] >> 6 < 2 else 0

    def signal(self, t, track): r = self.row[tuple(t)]; return r[4] >> 4 & SIGNAL_MASK[track] if self.bits(t) and r[6] >> 6 == 1 else 0
    def free(self, t): return self.row[tuple(t)][0] >> 4 in (0, 4)

    def has(self, s):
        """Is this step's result on the map and ours?"""
        a = s['args']; r = self.row[tuple(a['tile'])]
        if s['name'] == 'lower': return r[1] <= s['to']
        if s['name'] == 'track':
            if r[0] >> 4 == tracks.ROAD and r[6] >> 6 == 1: return s.get('crossing', False) and r[3] & 31 == self.me  # made by a town or long there
            return bool(self.bits(a['tile']) >> a['track'] & 1)
        if s['name'] == 'signal': return self.signal(a['tile'], a['track']) == SIGNAL_BIT[a['track'], s['facing']]
        if s['name'] == 'depot': return r[0] >> 4 == tracks.RAIL and r[3] & 31 == self.me and r[6] >> 6 == 3 and r[6] & 3 == a['dir']
        if s['name'] == 'station': return all(self.row[t][0] >> 4 == tracks.STATION and self.row[t][3] & 31 == self.me for t in step_tiles(s))
        head = lambda q: self.row[tuple(q)][0] >> 4 == tracks.BRIDGE and self.row[tuple(q)][3] & 31 == self.me
        return head(a['tile']) and head(a['end'])


def as_steps(pieces, line):
    return [{'name': p['kind'], 'line': line, 'args': {'tile': list(p['tile'])} | ({'track': p['track']} if p['kind'] == 'track' else {'end': list(p['end'])})}
            | ({'crossing': True} if p.get('crossing') else {}) for p in pieces]


def problems(c, company, S):
    """What on the live map no longer fits the plan. Read-only."""
    on_trunk = S['state'] in ('switching', 'on_trunk', 'returning')
    T = Tiles(c, company, tiles_of(S['steps'] + S['old'] + S['host'] + S['gates'] + S['cuts'])); bad = []
    say = lambda why, s: bad.append(f"{why}: {s['name']} at {tuple(s['args']['tile'])}")
    for s in S['steps']:
        if not T.has(s): say('link piece missing', s)
    cut = [key(s) for s in S['cuts']]
    for s in S['old']:
        if key(s) not in cut and not T.has(s): say('old track broken', s)
    for s in S['host']:
        if not T.has(s): say('main line broken', s)
    for s in S['cuts']:
        t, b = s['args']['tile'], 1 << s['args']['track']
        if T.bits(t) != b and not (on_trunk and T.free(t)): say('old piece to take out is not plain track of ours', s)
        elif T.signal(t, s['args']['track']): say('a signal stands on the old piece to take out', s)
    for s in S['gates']:
        have, own = T.bits(s['args']['tile']), 1 << s['on']
        if have not in (own, own | 1 << s['args']['track']): say('switch tile is not plain track of ours', s)
    return bad


# -- planning --------------------------------------------------------------
def world(c):
    """(status, grid, lines, reasons)"""
    import planner
    s = c.status(); grid = planner.grid_from_bridge(c._exchange, tuple(s['map']))
    R, L, odd = tracks.read_lines(grid, s['company'], c.stations(), c.vehicles()); return s, grid, L, odd


def reserved_tiles(but=None):
    """Tiles of other merges, and of lines the bot is building right now."""
    out = set().union(*(tiles_of(S['steps'] + S['gates'] + S['cuts']) for S in State.all() if S['id'] != but and S['state'] not in ('planned', 'dropped')))
    for f in config.DATA.glob('claim_*.json'):
        if time.time() - f.stat().st_mtime < 400: out |= {tuple(t) for t in json.loads(f.read_text())}
    for f in config.DATA.glob('mainline_*.json'):  # the second lane of a line that has only one yet
        M = json.loads(f.read_text(encoding='utf-8'))
        for v in set(M['lanes']) - set(M.get('built', M['lanes'])):
            out |= {(x + int(tracks.DX[d]) * k, y + int(tracks.DY[d]) * k) for x, y, d, _, n in M['lanes'][v] for k in range(n + 2 if n else 1)}
    return out


# Measured with tests/capacity.py (two maps, one double line, two platforms at the shared end, 112 km/h): at most 62 and 65 arrivals a year
# with 3-tile trains, 30 and 38 with 7-tile trains. The formula follows the lower ones. Up to USE of that, trains hardly wait. The limit of the lane itself was not reached in those tests, so that one is an assumption.
USE = .75
BLOCK = 8                 # tiles between two signals of the open line (planner._line_signals): a train may follow when the one before it has left that stretch
STOP = 6                  # days a train stands at a platform


def arrivals(platforms, length, tiles_a_day):
    """Trains a day an end station takes at most."""
    return platforms / (2.6 + 10.5 * length / tiles_a_day)


class Load:
    """What already runs over a main line: trains a day on a lane and at each end station {station: (trains a day, platforms)}."""

    def __init__(self, lane, ends, through=(), calm=None): self.lane, self.ends, self.full, self.through, self.calm = lane, ends, '', set(through), calm or {}  # calm: trains a day counted where they hardly wait

    def most(self, end, length, speed):
        """Trains a day an end station may get. One with a separate way in and out was measured by stations.py and takes nearly twice as many long trains.
        Those measurements were made with few platforms on test tracks. Where many trains were counted and hardly one waited, the count is the proof."""
        import stations
        n = self.ends[end][1]; table = USE * (arrivals(n, length, economy.TILES_A_DAY * speed * .85) if end not in self.through else stations.capacity('through', n, length, speed) / 30.4)
        return max(table, stations.GROWS * self.calm.get(end, 0))

    def room(self, summary, speed, length, end=None, run=None):
        """Trains of one more line that still fit. summary: of its plan; end: the station of the main line it unloads at, or None.

        run: length of the trains that really run there. The platforms are for 7 tiles, but in 1950 a train has 3 or 4: counting those as 7 called a double
        track full with three mines on it, and every next mine got a station of its own. In the games such tracks carried 66% more without one jam.
        """
        length = min(length, run or length)
        v = economy.TILES_A_DAY * (speed or 100) * .85; trip = summary['round_trip'] / v + 2 * STOP; lane = USE * v / (BLOCK + length + 2); free = lane - self.lane
        self.full = f'the track is full: {self.lane:.3f} of {lane:.3f} trains a day'
        if end is not None:
            used, n = self.ends[end]; most = self.most(end, length, speed or 100)
            if most - used < free: free = most - used; self.full = f'the end station is full: {used:.3f} of {most:.3f} trains a day at {n} platforms'
        return max(0, int(free * trip))


def platforms(grid, s):
    """(number, length) of the platforms of a station, as they lie on the map."""
    x, y = s['tile']; return (s['w'], s['h']) if grid['m5'][y, x] & 1 else (s['h'], s['w'])


def rows(grid, s):
    """All platforms of a station, those of its parts with tracks of their own too."""
    return platforms(grid, s)[0] + sum(platforms(grid, {'tile': p[:2], 'w': p[2], 'h': p[3]})[0] for p in s.get('parts', []))


def load_of(engines, M, L, grid, stations, counted=False):
    """Load of main line M by all lines L that use its track or its stations. counted: an end station where trains hardly wait counts with the traffic
    that was really seen. Only for a company with idle money: in a young one more trains per line cost growth elsewhere."""
    speed = {e['id']: e['speed'] for e in engines}; own = {p['tile'] for w in M.ways.values() for p in w}; lane, ends = 0, {M.a: 0, M.b: 0}
    for l in L:
        if not l.trains: continue
        flow = len(l.trains) / (l.length / (economy.TILES_A_DAY * .85 * min(speed.get(v['engine']) or 100 for v in l.trains)) + 2 * STOP)
        if l.id == M.id or sum(p['tile'] in own for w in l.ways.values() for p in w) > 10: lane += flow
        for s in ends: ends[s] += flow * (s in (l.a, l.b))
    import stations as measured
    calm = {s: real for s in ends if (real := measured.calm(s)) is not None}
    for s in calm if counted else (): ends[s] = min(ends[s], calm[s])  # trains stand long at their source, so on paper far more of them arrive than in the game
    return Load(lane, {e: (f, rows(grid, next(s for s in stations if s['id'] == e))) for e, f in ends.items()}, through(), calm)


def through():
    """Our stations with a separate way in and out."""
    f = config.DATA / 'play.json'; out = set()
    for q in json.loads(f.read_text(encoding='utf-8'))['lines'] if f.exists() else ():
        p = config.DATA / f"line_{q['id']}.json"
        if q.get('stations') and not q.get('hook') and q['state'] != 'given up' and p.exists():
            out |= {s for s, i in zip(q['stations'], json.loads(p.read_text(encoding='utf-8'))['stations']) if i.get('kind') == 'through'}
    return out


def in_use(): return {i for S in State.all() if S['state'] not in ('planned', 'dropped') for i in (S['guest'], S['host_id'])}
def train_length(line): return max(2, max(math.ceil(v['length'] / 16 if 'length' in v else v['parts'] / 2) for v in line.trains))


def gain(own, new):
    """Estimated change of station calls per train, when standing time stays the same."""
    stand = LOADING / (1 - LOADING) * own
    return (own + stand) / (new + stand) - 1


def same_rail(c, *lines):
    """The one rail type all these lines use, or None."""
    out = set()
    for l in lines:
        t = [list(p['tile']) for w in l.ways.values() for p in w]
        for i in range(0, len(t), 4000): out |= {tuple(r) if r else None for r in c.call('railtypes', list=t[i:i + 4000])['types']}
    return next(iter(out))[1] if len(out) == 1 and None not in out and next(iter(out))[0] else None


def plan_pair(net, G, H):
    """Links of guest G on host H on this net: {'out': facts, 'back': facts}, only directions that get shorter; the links stay laid."""
    res = {}
    for v in ('out', 'back'):
        best = None
        for y in ('out', 'back'):
            a, b = net.lines[f'{G.id} {v}'], net.lines[f'{H.id} {y}']
            if tracks.guess(a, b) > -LEAST / 2: continue
            keep = net.snapshot(); f = tracks.ride(net, f'{G.id} {v}', f'{H.id} {y}', f'{G.id} {v}', least=LEAST); net.restore(keep)
            if f and (best is None or f['new'] < best[0]['new']): best = f, y
        if best:
            f = tracks.ride(net, f'{G.id} {v}', f"{H.id} {best[1]}", f'{G.id} {v}', fix=best[0]['split'])
            if f: res[v] = f
    return res


def add(net, *lines):
    for l in lines:
        for v, p in l.ways.items(): net.add_line(f'{l.id} {v}', p)


def make_net(grid, company, lines, keep, blocked):
    net = tracks.Net(grid, company, blocked, keep, max(train_length(l) for l in lines)); add(net, *lines); return net


def best_plan(grid, company, G, H, blocked):
    """Prefers links well away from roads and houses."""
    for keep in (2, 1, 0):
        net = make_net(grid, company, (G, H), keep, blocked); f = plan_pair(net, G, H)
        if f: return net, f
    return net, {}


def summary(G, H, f):
    own = G.length; new = own - sum(x['own'] - x['new'] for x in f.values())
    return {'own': round(own), 'new': round(new), 'saving': round(own - new), 'gain': gain(own, new), 'trains': len(G.trains) + len(H.trains),
            'link_tiles': round(sum(sum(x['links']) for x in f.values())), 'shared': round(sum(x['ride'] for x in f.values())), 'directions': list(f)}


def find(c, top=8):
    s, grid, L, odd = world(c); used = in_use()
    for l in L:
        if l.unsure: odd.append(f'line {l.id} {l.name}: {l.unsure} trains at its station may belong to it or to another line')
    L = [l for l in L if l.id not in used and not l.unsure]; net = tracks.Net(grid, s['company']); add(net, *L); score = []
    for G in L:
        for H in L:
            if G is H or len(G.trains) + len(H.trains) > MAX_TOGETHER: continue
            e = [min(tracks.guess(net.lines[f'{G.id} {v}'], net.lines[f'{H.id} {y}']) for y in ('out', 'back')) for v in ('out', 'back')]
            e = sum(x for x in e if x <= -LEAST)
            if e < 0: score.append((e * len(G.trains), G, H))
    score.sort(key=lambda x: x[0]); rows = []; blocked = reserved_tiles(); seen = {}
    log(f'{len(L)} lines read from the map, {len(score)} pairs look shorter; planning the best {min(top, len(score))}')
    for m in odd: log('left out:', m)
    for _, G, H in score:
        if len(rows) >= top or sum(seen.values()) >= 3 * top: break
        if seen.get(G.id, 0) >= 3: continue
        seen[G.id] = seen.get(G.id, 0) + 1
        if same_rail(c, G, H) is None: continue
        net, f = best_plan(grid, s['company'], G, H, blocked)
        if not f: continue
        r = summary(G, H, f) | {'guest': G.id, 'host': H.id, 'names': f'{G.name}  on  {H.name}'}
        r['cost'] = price(c, [t for n in net.links for t in (lambda q: q[0] + q[1])(net.steps(n, same_rail(c, G), signal_gap(G, H)))]); rows.append(r)
    rows.sort(key=lambda r: -r['gain'] * r['trains']); return rows


def signal_gap(*lines): return max(train_length(l) for l in lines) + 1


def pick_bridges(c, steps):
    """Fastest bridge the game accepts now; which ones exist depends on the year and the length."""
    for s in steps:
        if s['name'] != 'bridge': continue
        r = c.test_many([{'name': 'bridge', 'args': s['args'] | {'bridge': b}} for b in BRIDGES])
        s['args']['bridge'] = next((b for b, x in zip(BRIDGES, r) if x.get('ok')), s['args']['bridge'])
    return steps


def price(c, steps):
    """Cost in a dry run; None when the game refuses a piece."""
    cost = dig = 0; dug = set(); pick_bridges(c, steps)
    for i in range(0, len(steps), 200):
        for s, r in zip(steps[i:i + 200], c.test_many([command(s) for s in steps[i:i + 200]])):
            if r.get('ok'):
                cost += max(0, r['cost'])
                if s['name'] == 'lower': dig = max(0, r['cost']); dug |= tiles_of([s])
            elif dug & tiles_of([s]): cost += 4 * dig if s['name'] == 'tunnel' else 0  # it cannot be priced before its mouths are dug
            elif s['name'] != 'signal' and 'already' not in (e := r.get('error', '').lower()) and 'train in the way' not in e: return None
    return cost


def pick(L, want):
    m = [l for l in L if l.id == want] or [l for l in L if want.lower() in l.name.lower()]
    if len(m) != 1: sys.exit(f"'{want}' fits {len(m)} lines. Use a line id: " + ', '.join(f'{l.id} ({l.name})' for l in (m or L)[:12]))
    return m[0]


def plan(c, guest, host):
    s, grid, L, _ = world(c); G, H = pick(L, guest), pick(L, host)
    if G is H: sys.exit('A line cannot join itself.')
    if G.id in in_use() or H.id in in_use(): sys.exit('One of these lines is already part of a merge.')
    for l in (G, H):
        if l.unsure: sys.exit(f'{l.name}: {l.unsure} trains at its station may belong to it or to another line, so they cannot be watched. Try again later.')
    n = len(G.trains) + len(H.trains)
    if n > MAX_TOGETHER: sys.exit(f'{n} trains would share the track; more than {MAX_TOGETHER} was not shown to pay.')
    rt = same_rail(c, G, H)
    if rt is None: sys.exit('The two lines do not use one and the same rail type.')
    blocked = reserved_tiles(f'{G.id}_{H.id}'); refused = []
    for _ in range(6):
        net, f = best_plan(grid, s['company'], G, H, blocked)
        if not f: sys.exit('No way over the main line that is shorter' + (f'; the game refused {refused[-1]}' if refused else '') + '.')
        S = assemble(net, G, H, f, rt); pick_bridges(c, S['steps'])
        T = [x for x in S['steps'] + S['gates'] if x['name'] != 'signal']; bad = []
        for i in range(0, len(T), 200):
            bad += [(x['args'], r['error']) for x, r in zip(T[i:i + 200], c.test_many([command(x) for x in T[i:i + 200]])) if not r.get('ok') and 'already' not in r['error'].lower()]
        if not bad: break
        for a, why in bad: blocked |= {tuple(a['tile'])} | ({tuple(a['end'])} if a.get('end') else set()); refused.append(f"{tuple(a['tile'])}: {why}")
    else: sys.exit(f'No plan the game accepts: {refused[-1]}')
    S['cost'] = price(c, S['steps'] + S['gates']); S['company'] = s['company']; S['server'] = s.get('server_address')
    S = State(S); why = problems(c, s['company'], S | {'steps': []})
    if why: sys.exit('The map changed while planning: ' + why[0])
    return S.save()


def assemble_base(name, host, rt):
    return {'id': name, 'kind': 'merge', 'state': 'planned', 'host_id': host.id, 'host_stations': [host.a, host.b], 'railtype': rt, 'stations': [], 'steps': [], 'gates': [], 'cuts': [],
            'old': [], 'host': [], 'route': [], 'zones': [], 'built': [], 'trying': [], 'checked': True, 'spent': 0, 'history': [], 'hubs': []}


def assemble(net, G, H, facts, rt):
    """The plan as plain data. steps: all of the links but their first pieces (the gates)."""
    S = assemble_base(f'{G.id}_{H.id}', H, rt) | {'guest': G.id, 'stations': [G.a, G.b], 'names': [G.name, H.name], 'facts': facts, 'summary': summary(G, H, facts)}
    gap = signal_gap(G, H); track, sig = [], []
    for v, f in facts.items():
        P = net.lines[f'{G.id} {v}']['pieces']; Q = net.lines[f['host']]['pieces']
        for k in (' off', ' on'):  # the way out of the main line opens first
            t, g, first, last = net.steps(f'{G.id} {v}{k}', rt, gap); track += t + [last]; sig += g
            host = Q[f['host_off']] if k == ' off' else P[f['switch']]
            S['gates'].append(first | {'on': host['track'], 'way': v, 'kind': k.strip()})
        old = as_steps(P[f['switch'] + 1:f['back_on'] + 1], f'{G.id} {v}'); S['old'] += old
        S['cuts'].append(old[0] | {'args': old[0]['args'] | {'railtype': rt}, 'way': v})
        S['host'] += as_steps(Q[f['host_on']:f['host_off'] + 1], f['host'])
        S['zones'].append({'way': v, 'tiles': [list(p['tile']) for p in P[max(0, f['switch'] - 12):f['switch'] + 4]]})
    S['steps'] = track + sig
    S['route'] = sorted({t for l in (G, H) for w in l.ways.values() for t in tiles_of(as_steps(w, ''))} | tiles_of(S['steps']))
    S['longest'] = max(max(f['own'], f['new']) for f in facts.values()) if facts else 0
    return json.loads(json.dumps(S, default=plain))


# -- building --------------------------------------------------------------
class Worker:
    """Carries out one merge. All posting goes through the guarded builder of the bot."""

    def __init__(self, c, S, build=False, builder=None, budget=None, reserve=None):
        self.c, self.S, self.dry = c, S, not build
        if builder is None:
            builder = self.maker()(c, (config.BUDGET or 0) - S['spent'] if budget is None else budget, company=config.COMPANY, server=config.SERVER, live=True, dry_run=self.dry, reserve=(config.RESERVE or 0) if reserve is None else reserve,
                           log_file=config.DATA / 'merge_log.jsonl', stop_file=config.STOP)
            builder.use({'steps': [s for s in S['steps'] + S['gates'] + S['cuts'] + S['old'] + S['host'] + S.get('known', [])] + [{'name': 'track', 'args': {'tile': g['args']['tile'], 'track': g['on']}} for g in S['gates']]})
        self.b, self.base = builder, S['spent']

    def maker(self):
        from lines import Pipe
        return Pipe

    def _save(self, **kw): self.S.save(spent=self.base + self.b.spent, **kw)
    def _tiles(self, steps): return Tiles(self.c, self.S['company'], tiles_of(steps))

    def _note(self, event): self.S['history'].append([self.c.status()['tick'], event]); self._save()

    def _lay(self, steps):
        """Build steps. A piece counts as ours only when it was not on the map before and is there afterwards.
        What is about to be sent is noted as 'trying'; after a crash _settle() finds out what became of it."""
        self._settle(); T = self._tiles(steps); todo = [s for s in steps if not T.has(s)]
        self.S['trying'] = [key(s) for s in todo]; self._save()
        try: r = self.b.build({'steps': todo})
        finally: self._laid(todo)
        if r['status'] != 'done': raise Halt(r['status'], r.get('reason'), tile=r.get('avoid'))
        T = self._tiles(steps); gone = [s for s in steps if not T.has(s)]
        if gone: raise Halt('failed', f"not on the map after building: {gone[0]['name']}", tile=gone[0]['args']['tile'])

    def _laid(self, steps):
        """Note which of these pieces are on the map now; the others were never built and are forgotten."""
        T = self._tiles(steps); known = {tuple(k) for k in self.S['built']}
        self.S['built'] += [key(s) for s in steps if tuple(key(s)) not in known and T.has(s)]; self.S['trying'] = []; self._save()

    def _settle(self):
        """After a crash, and for files of older versions that noted pieces before they were laid: what is there and serves no other line is ours."""
        S = self.S
        if not S.get('checked'): S['trying'] = S.get('trying', []) + S['built']; S['built'] = []
        if S.get('trying'):
            want = {tuple(k) for k in S['trying']}; todo = [s for s in S['steps'] + S['gates'] + S['cuts'] if tuple(key(s)) in want]; used = self._used(todo) if todo else lambda s: False
            self._laid([s for s in todo if not used(s)])
        S['checked'] = True; self._save()

    def _used(self, steps):
        """used(step): does another line of ours need this piece? Asks the plans of all lines and merges, and the way the trains take on the map."""
        S = self.S; others = [q for x in State.all() if x['id'] != S['id'] and x['state'] not in ('planned', 'dropped') for q in x['steps'] + x['gates'] + x['cuts']]
        f = config.DATA / 'play.json'; lines = {q['id']: q for q in json.loads(f.read_text(encoding='utf-8'))['lines']} if f.exists() else {}
        for f in config.DATA.glob('line_*.json'):
            n = f.stem[5:]; q = lines.get(int(n)) if n.isdigit() else None
            if q and (q.get('hook') == S['id'] or q['state'] == 'given up'): continue
            others += json.loads(f.read_text(encoding='utf-8')).get('steps', [])
        for l in world(self.c)[2]:
            if {l.a, l.b} != set(S['stations']): others += [q for w in l.ways.values() for q in as_steps(w, l.name)]
        T = self._tiles(steps); on = [q for q in others if tiles_of([q]) & set(T.row)]; tracks_ = {tuple(key(q)) for q in on if q['name'] == 'track'}; rest = tiles_of([q for q in on if q['name'] not in ('track', 'signal')])
        rails = {tuple(q['args']['tile']) for q in on if q['name'] == 'track'}
        return lambda s: tuple(key(s)) in tracks_ if s['name'] in ('track', 'signal') else bool(tiles_of([s]) & (rest if s['name'] in ('bridge', 'tunnel') else rest | rails))

    def _take_out(self, s, others, tries=300):
        """Remove one track piece, only when it is exactly the piece we know. others: track bits that stay on the tile."""
        a = s['args']; cmd = {'name': 'remove_track', 'args': {'tile': a['tile'], 'track': a['track']}}
        for _ in range(tries):
            self.b._check_stop(); T = self._tiles([s]); have = T.bits(a['tile'])
            if not have >> a['track'] & 1: return
            if have != others | 1 << a['track'] or T.signal(a['tile'], a['track']): raise Halt('failed', 'this piece is no longer what we built or planned; left alone', tile=a['tile'])
            self.b._post(cmd); self._save()
            if self.b._wait(lambda: not self._tiles([s]).bits(a['tile']) >> a['track'] & 1): return
        raise Halt('failed', 'could not take out a piece: trains keep standing on it', tile=a['tile'])

    def _clear(self, tiles, seconds=60):
        """Wait until no train is near a switch we are about to change. Goes on after a while: the game itself refuses under a train."""
        Z = {tuple(t) for t in tiles}; end = time.monotonic() + seconds
        while any(tuple(v['tile']) in Z and not v['in_depot'] for v in self.c.vehicles()) and time.monotonic() < end: self.b._sleep(.1)

    def _zone(self, way): return next(z['tiles'] for z in self.S['zones'] if z['way'] == way)

    def _need(self, *states):
        if self.S['state'] not in states: raise Halt('refused', f"the merge is '{self.S['state']}', this step needs: {', '.join(states)}")

    def _sound(self):
        bad = problems(self.c, self.S['company'], self.S)
        if bad: raise Halt('failed', f'{len(bad)} problems on the map; ' + '; '.join(bad[:4]))

    def reserve(self):
        self._need('planned', 'reserving', 'reserved', 'dropped')
        if self.dry: return self.b.build({'steps': self.S['steps']})
        if self.S['state'] != 'reserved': self._save(state='reserving'); self._note('reserve')
        self._lay(self.S['steps']); self._sound(); self._save(state='reserved')

    def switch(self):
        self._need('reserved', 'back', 'switching', 'on_trunk'); self._sound()
        if self.dry: return {'status': 'dry_run', 'opens': [g['args']['tile'] for g in self.S['gates']], 'takes_out': [q['args']['tile'] for q in self.S['cuts']]}
        if self.S['state'] == 'on_trunk': return
        self._save(state='switching'); self._note('switch')
        self._change_over(); self._sound(); self._save(state='on_trunk')

    def _change_over(self):
        for cut in self.S['cuts']:
            gates = [g for g in self.S['gates'] if g['way'] == cut['way']]  # off, then on
            self._lay(gates[:1]); self._clear(self._zone(cut['way'])); self._lay(gates[1:]); self._clear(self._zone(cut['way'])); self._take_out(cut, 0)

    def back(self):
        """Old track first, then the way onto the main line closes. The way off it stays, for trains that are still on the main line."""
        self._need('switching', 'on_trunk', 'returning', 'back')
        T = self._tiles(self.S['cuts'] + self.S['gates'])
        if self.dry: return {'status': 'dry_run', 'puts_back': [q['args']['tile'] for q in self.S['cuts'] if not T.has(q)]}
        self._settle(); self._save(state='returning'); self._note('back'); self._return(); self._sound(); self._save(state='back')

    def _return(self):
        for cut in self.S['cuts']:
            self._lay([cut]); g = next(g for g in self.S['gates'] if g['way'] == cut['way'] and g['kind'] == 'on')
            self._clear(self._zone(cut['way'])); self._remove_own(g)

    def _remove_own(self, g):
        if not self._tiles([g]).has(g): return
        if key(g) not in self.S['built']: raise Halt('failed', 'this piece was not built by us; left alone', tile=g['args']['tile'])
        self._take_out(g, 1 << g['on'])

    def drop(self):
        """Remove the links again: only recorded pieces that are still exactly as we built them."""
        self._need('planned', 'reserving', 'reserved', 'back', 'dropping', 'dropped'); S = self.S
        if not self.dry: self._settle()
        T = self._tiles(S['steps'] + S['gates']); ours = {tuple(k) for k in S['built'] + (S.get('trying', []) if self.dry else [])}
        left = [s for s in S['steps'] + S['gates'] if s['name'] not in ('signal', 'lower') and tuple(key(s)) in ours and T.has(s)]; used = self._used(left) if left else None
        kept = [s for s in left if used(s)]; left = [s for s in left if not used(s)]
        if self.dry: return {'status': 'dry_run', 'removes': len(left), 'used_by_another_line': len(kept)}
        self._save(state='dropping'); self._note('drop'); ends = {tuple(s['args']['tile']) for s in left} & {tuple(q['args']['tile']) for q in S['host'] + S['old'] + S.get('known', [])}; skipped = [s['args']['tile'] for s in kept]
        inside = tiles_of([s for s in S['steps'] if tuple(s['args']['tile']) not in ends] + [q for q in S['host']])
        guests = {v['id'] for v in self.guests(self.c.vehicles())}; end = time.monotonic() + 600
        while any(v['id'] in guests and tuple(v['tile']) in inside for v in self.c.vehicles()):
            if time.monotonic() > end: raise Halt('failed', 'trains of the joining line are still on the main line')
            self.b._sleep(1)
        for g in S['gates']:
            if g in left: self._remove_own(g)
        for s in left:
            t = s['args']['tile']
            if s['name'] == 'track':
                T = self._tiles([s]); have = T.bits(t); mine = {q['args']['track'] for q in left if q['name'] == 'track' and q['args']['tile'] == t}
                rest = have & ~sum(1 << k for k in mine)
                if not have >> s['args']['track'] & 1: continue
                if rest and tuple(t) not in ends: skipped.append(t); continue
                self.b._post({'name': 'remove_track', 'args': {'tile': t, 'track': s['args']['track']}}); self.b._wait(lambda: not self._tiles([s]).has(s))
            elif self._tiles([s]).has(s):
                for q in sorted(step_tiles(s)) if s['name'] == 'station' else [t]: self.b._post({'name': 'clear', 'args': {'tile': list(q)}})
                self.b._wait(lambda: not self._tiles([s]).has(s))
        T = self._tiles(left); still = [s['args']['tile'] for s in left if T.has(s) and s['args']['tile'] not in skipped]
        if still: raise Halt('failed', f'{len(still)} pieces are still there; run drop again', tile=still[0])
        self._save(state='dropped', built=[key(s) for s in kept] + [key(s) for s in left if T.has(s)], trying=[])  # what was left alone is still ours
        return {'status': 'done', 'removed': len(left), 'left_alone': skipped}

    # -- watching
    def guests(self, vehicles, known=None): return tracks.trains_of(*self.S['stations'], vehicles, self.S['hubs'], known)

    def watch(self, days=150, poll=1.0, report=None, read=None):
        """Watch guest and host trains for `days`. Returns facts; 'wrong' lists the reasons to go back.
        read() -> (tick, vehicles); the default keeps this connection open."""
        read = read or (lambda: (self.c.status()['tick'], self.c.vehicles()))
        S = self.S; speed = {e['id']: e['speed'] for e in self.c.engines()}; near = {tuple(t) for t in S['route']}
        for s in self.c.stations():
            if s['id'] in S['stations'] + S['host_stations']: x, y = s['tile']; near |= {(i, j) for i in range(x - 20, x + s['w'] + 20) for j in range(y - 20, y + s['h'] + 20)}
        main = {tuple(t) for q in S.get('lanes', []) for t in q}; W = Watch(near, S['longest'], speed, {s['id']: s for s in self.c.stations()}, main); t0 = said = None; known = {}
        while True:
            t, V = read(); t0, said = t if t0 is None else t0, t if said is None else said
            lines = {'guest': self.guests(V, known), 'host': tracks.trains_of(*S['host_stations'], V, S['hubs'], known)}
            W.see(t, lines)
            if t - said >= 30 * DAY: said = t; (report or log)(f'day {(t - t0) // DAY}', W.facts())
            if W.wrong or t - t0 >= days * DAY: break
            self.b._sleep(poll)
        F = W.facts(); S['history'].append([t, 'watch', S['state'], F]); self._save(); return F


class Watch:
    """Judges trains from what the bridge shows. Lost means: the game says so (newer clients tell), away from its track, or no station call for long."""
    STAND = 30   # days on one tile outside a station. A branch train that waited 22 days behind a breakdown on the main line drove on by itself in a test; a real jam stays
    ASTRAY = 5   # days seen away from the known track

    def __init__(self, near, longest, speed, stations=None, main=()):
        self.stations, self.main = stations or {}, main
        self.near, self.longest, self.speed, self.wrong, self.t0, self.t = near, longest, speed, [], None, None
        self.v, self.calls, self.days, self.money = {}, {}, {}, {}

    def queues(self, who, v):
        """Empty and near the station where it loads: it waits for cargo. For a hooked train that is no excuse on the main line itself."""
        s = self.stations.get(v['stops'][0]) if v.get('stops') else None; (x, y), (u, w) = v['tile'], s['tile'] if s else (0, 0)
        return bool(s) and not v['load'] and u - 25 <= x < u + s['w'] + 25 and w - 25 <= y < w + s['h'] + 25 and (who == 'host' or (x, y) not in self.main)

    def see(self, t, lines):
        self.t0 = t if self.t0 is None else self.t0; dt = t - (self.t or t); self.t = t; now = set()
        for who, vs in lines.items():
            self.days[who] = self.days.get(who, 0) + len(vs) * dt / DAY
            for v in vs:
                i = v['id']; now.add(i); q = self.v.setdefault(i, {'tile': None, 'moved': t, 'call': t, 'st': v['last_station'], 'near': t, 'found': t, 'profit': v['profit'], 'speed': 0, 'stand': 0})
                if q['tile'] != v['tile'] or v['loading'] or v['stopped'] or v['in_depot']: q['moved'] = t
                if q['st'] != v['last_station'] or v['loading']:
                    if q['st'] != v['last_station']: self.calls[who] = self.calls.get(who, 0) + 1
                    q['call'] = t
                if v['stopped']: q['call'] = t
                if self.queues(who, v): q['moved'] = q['call'] = t
                if tuple(v['tile']) in self.near: q['near'] = t
                if not v.get('lost'): q['found'] = t
                gain = v['profit'] - q['profit']; self.money[who] = self.money.get(who, 0) + (gain if gain > -3000 else v['profit'])  # the counter restarts at new year
                q.update(tile=v['tile'], st=v['last_station'], profit=v['profit']); q['stand'] = max(q['stand'], t - q['moved'])
                limit = max(150, 3 * self.longest / tiles_per_day(self.speed.get(v['engine']) or 100))
                why = ('crashed' if v['crashed'] else f'stands still for {(t - q["moved"]) // DAY} days' if t - q['moved'] > self.STAND * DAY else
                       f'no station call for {(t - q["call"]) // DAY} days' if t - q['call'] > limit * DAY else 'lost' if t - q['found'] > self.ASTRAY * DAY else 'lost: away from its track' if t - q['near'] > self.ASTRAY * DAY else None)
                if why and len(self.wrong) < 20: self.wrong.append(f'{who} train {i} at {tuple(v["tile"])}: {why}')
        for i in set(self.v) - now: del self.v[i]  # renewed or sold

    def facts(self):
        y = {k: d / 365 for k, d in self.days.items() if d}
        return {'days': (self.t - self.t0) // DAY, 'trains_now': len(self.v), 'calls_per_train_year': {k: round(self.calls.get(k, 0) / n, 2) for k, n in y.items()},
                'income_per_train_year': {k: round(self.money.get(k, 0) / n) for k, n in y.items()}, 'longest_stand_days': round(max((q['stand'] for q in self.v.values()), default=0) / DAY, 1),
                'wrong': list(dict.fromkeys(self.wrong))}


# -- command line ----------------------------------------------------------
def main(a):
    build = '--build' in a; a = [x for x in a if x != '--build']
    need = {'find': 1, 'plan': 3, 'status': 1, 'reserve': 2, 'switch': 2, 'watch': 2, 'back': 2, 'drop': 2}
    if not a or len(a) < need.get(a[0], 99): sys.exit(__doc__)
    if a[0] == 'status':
        for S in State.all(): print(f"{S['id']:<14} {S['state']:<10} {S['names'][0]}  on  {S['names'][1]}, spent {S['spent']:,}")
        return
    with link.Lock(config.DATA / 'link.lock', wait=30):
        c, s = connect()
        if a[0] == 'find': return show_find(find(c, int(a[1]) if len(a) > 1 else 8))
        if a[0] == 'plan': return show_plan(plan(c, a[1], a[2]))
        S = State.load(a[1]); W = worker(S)(c, S, build)
        if S['company'] != s['company'] or S['server'] != s.get('server_address'): sys.exit('This merge was planned on another server or in another company.')
        if a[0] != 'watch':
            r = getattr(W, a[0])(); print(json.dumps(r, default=plain) if r else S['state'])
            if not build: print('nothing was changed; add --build to do it')
            return
        c.engines = lambda e=c.engines(): e; c.stations = lambda e=c.stations(): e
        c.close()
    F = W.watch(int(a[2]) if len(a) > 2 else 150, poll=3, read=visit); print(json.dumps(F, indent=1))
    if F['wrong'] and S['state'] in ('on_trunk', 'switching'):
        if not build: sys.exit(f"Something is wrong. Run: merge.py back {S['id']} --build")
        log('something is wrong, going back')
        with link.Lock(config.DATA / 'link.lock', wait=300): W.b.c = W.c = connect()[0]; W.back()
        print('back on the old track')


def worker(S):
    if S.get('kind') != 'hook': return Worker
    import hook
    return hook.Hook


def connect(fill=True):
    """fill: fix the settings that .env leaves empty now. Not for work that plans with borrowed money, whose budget grows."""
    import world as now
    from bot import connect
    c, s = connect()
    if fill and (config.BUDGET is None or config.RESERVE is None): now.fill_settings(c)
    return c, s


def visit():
    """One look at the trains. The link is given back in between, so other bot commands can work during a long watch."""
    for wait in range(30):
        try:
            with link.Lock(config.DATA / 'link.lock', wait=60):
                c, s = connect()
                try: return s['tick'], c.vehicles()
                finally: c.close()
        except (link.Busy, BridgeError, SystemExit): time.sleep(10)  # the bot may be busy or restarting
    raise BridgeError('no contact with the game for a long time')


def show_find(rows):
    print(f"{'guest':<11} {'host':<11} {'now':>5} {'then':>5} {'saves':>5} {'shared':>6} {'trains':>6} {'gain':>6} {'links':>10}")
    for r in rows:
        print(f"{r['guest']:<11} {r['host']:<11} {r['own']:>5} {r['new']:>5} {r['saving']:>5} {r['shared']:>6} {r['trains']:>6} {r['gain']:>6.1%} {r['cost'] or 0:>10,}  {r['names']} ({'+'.join(r['directions'])})")
    print('now/then: tiles a train of the joining line drives for a round trip. gain: an ESTIMATE of extra trips of the joining line from the shorter way\n'
          'alone, not of company income. It leaves out waiting on the shared track. In earlier tests two equal runs differed by up to 7%.')


def show_plan(S):
    r = S['summary']
    print(f"planned as {S['id']}: {S['names'][0]}  on  {S['names'][1]}\n round trip {r['own']} -> {r['new']} tiles ({'+'.join(r['directions'])}), {r['shared']} of them shared, "
          f"{r['trains']} trains together, estimated gain {r['gain']:.1%}, links about {S['cost'] or 0:,}\n next: merge.py reserve {S['id']}")


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    try: main(sys.argv[1:])
    except link.Busy: sys.exit('Another bot command is using the link. Try again when it is finished.')
    except Halt as h: sys.exit(f'{h.status}: {h.reason}' + (f' at {tuple(h.tile)}' if h.tile else ''))
    except BridgeError as e: sys.exit(f'Link to the bot failed: {e}')
