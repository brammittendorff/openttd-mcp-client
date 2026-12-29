"""Hooks a new line onto an existing double track: a new station gets a short branch that joins and leaves the main line.

  hook.py find LINE                          towns near a main line; reads only
  hook.py plan PLACE LINE STATION [--trains N] [--cargo N] [--force]
                                             PLACE: a town name, or x,y of an industry. LINE: line id from `merge.py find` or part of its name.
                                             STATION: the end of the main line the new trains run to (part of its name)
  then, as for a merge:  merge.py reserve | switch | watch | back | drop ID [--build]

reserve builds station and branch, with the way off the main line still closed. switch opens it and buys the trains. back sends the new trains
to a depot and closes the branch, so the main line is as before; switch starts them again. Trains are never sold.
A branch bridges over the other lane, roads and rail: nothing crosses on the level. Its last signal stands right before the merge, and the way
in is long enough for two waiting trains, so a branch train never waits on the main line.
"""
import json
import sys

import numpy as np

import config
import link
import merge
import planner
import tracks
from bridge_client import BridgeError
from builder import Halt, command
from merge import DAY, Worker, assemble_base, pick_bridges, plain, tiles_of, world

REACH = 25           # station within this many tiles of a town centre
INDUSTRY = 8         # tile type


def values(c, grid, place):
    """(centre, value per tile, name) of a town name or an "x,y" industry tile."""
    kind = grid['type'].astype(np.int64) >> 4; W = np.zeros(kind.shape, np.int64)
    if ',' in place and place.replace(',', '').strip().isdigit():
        x, y = map(int, place.split(','))
        if kind[y, x] != INDUSTRY: sys.exit(f'No industry at {place}.')
        todo, seen = [(x, y)], {(x, y)}
        while todo:
            u, v = todo.pop(); W[v, u] = 1
            for q in ((u + i, v + j) for i in (-2, -1, 0, 1, 2) for j in (-2, -1, 0, 1, 2)):
                if q not in seen and abs(q[0] - x) < 9 and abs(q[1] - y) < 9 and 0 <= q[0] < W.shape[1] and 0 <= q[1] < W.shape[0] and kind[q[1], q[0]] == INDUSTRY and grid['m2'][q[1], q[0]] == grid['m2'][y, x]:
                    seen.add(q); todo.append(q)
        return (x, y), W, f'industry {x},{y}'
    T = {t['name'].lower(): t for t in c.call('towns')['towns']}; m = [T[place.lower()]] if place.lower() in T else [t for n, t in T.items() if place.lower() in n]
    if len(m) != 1: sys.exit(f"'{place}' fits {len(m)} towns.")
    x, y = m[0]['tile']; r = REACH + 10
    for h in c.call('houses', x=max(0, x - r), y=max(0, y - r), w=2 * r, h=2 * r)['houses']: W[h[1], h[0]] = h[2]
    for s in c.stations(): u, v = s['tile']; W[max(0, v - 4):v + s['h'] + 4, max(0, u - 4):u + s['w'] + 4] = 0  # served already
    return (x, y), W, m[0]['name']


def branch(net, site, M, to_b, over=.8):
    """The two links of one site: out onto the lane towards the destination, in from the other lane. None when there is no way."""
    X, Y = (f'{M.id} out', f'{M.id} back') if to_b else (f'{M.id} back', f'{M.id} out'); n, d = site.length, site.d
    x, y = net.lines[X], net.lines[Y]; at = np.array([site.at(n + 7, 1)])
    def close(T): D = tracks._dist(at, T['xy'])[0]; return D < D.min() + 70
    ok, no = close(x), close(y)
    join = {k: v for k, v in net.join(X, cost=over * (x['pos'][-1] - x['pos'])).items() if ok[v[1][1]]}
    low = min((v[0] for v in join.values()), default=0); join = {k: (v[0] - low, v[1]) for k, v in join.items()}
    one = net.link(f'{site.town} out', [(*site.at(n + 7, 1), d, 1, 0, None)], join)
    if not one: return None
    leave = [w for w in net.leave(Y, cost=over * y['pos']) if no[w[5][1]]]
    two = net.link(f'{site.town} in', leave, {(*site.at(n + 6, 0), (d + 2) % 4, r): (0, None) for r in (0, 1, 2)})
    if not two or two['pos'][-1] < 2 * (net.L + 1): return None
    return one, two


def traffic(L, M):
    """(lines that use track of M, their trains)."""
    own = {t for w in M.ways.values() for p in w for t in [p['tile']]}
    on = [l for l in L if l is M or sum(p['tile'] in own for w in l.ways.values() for p in w) > 10]; return on, sum(len(l.trains) for l in on)


def plan(c, place, line, end, trains=3, cargo=0, force=False):
    s, grid, L, _ = world(c); M = merge.pick(L, line)
    if M.single: sys.exit('This line has only one track. A branch needs a double track.')
    want = [i for i, n in ((M.a, M.names[0]), (M.b, M.names[1])) if end.lower() in n.lower() or end == str(i)]
    if len(want) != 1: sys.exit(f"'{end}' must be one end of {M.name}.")
    dest = want[0]; to_b = dest == M.b; on, there = traffic(L, M); why = merge.too_busy(c, on, M, trains, dest)
    if why and not force: sys.exit(f'{why}\nUse --force to plan it anyway.')
    if why: print('warning:', why)
    rt = merge.same_rail(c, M)
    if rt is None: sys.exit('The main line has no single rail type.')
    centre, W, name = values(c, grid, place); size = merge.train_length(M); blocked = merge.reserved_tiles(); refused = []
    xy = np.array([p['tile'] for w in M.ways.values() for p in w]); toward = tuple(map(int, xy[np.abs(xy - centre).sum(1).argmin()]))
    for _ in range(6):
        best = None
        for keep in (1, 0):
            net = tracks.Net(grid, s['company'], blocked, keep, size); merge.add(net, M)
            planner.WEIGHT = W
            try: sites = planner.find_sites(grid, planner.masks(grid, blocked)[1], net.kind, centre, size, toward, REACH, 10)
            finally: planner.WEIGHT = None
            for site in sites:
                k = net.snapshot(); site.town = name
                for x, y in site.footprint(): net.free[y, x] = net.over[y, x] = False
                got = branch(net, site, M, to_b)
                if got:
                    score = site.houses / sites[0].houses - sum(float(g['pos'][-1]) for g in got) / 150
                    if best is None or score > best[0]: best = score, net.snapshot(), site
                net.restore(k)
            if best: break
        if not best: sys.exit(f'No station site with a branch to the main line near {name}' + (f'; the game refused {refused[-1]}' if refused else '') + '.')
        net.restore(best[1]); S = assemble(net, best[2], M, to_b, rt, trains, cargo, [l.id for l in on]); pick_bridges(c, S['steps'])
        T = [x for x in S['steps'] if x['name'] != 'signal']; bad = []; seen = set()
        for i in range(0, len(T), 200):
            for x, r in zip(T[i:i + 200], c.test_many([command(x) for x in T[i:i + 200]])):
                if not r.get('ok') and 'already' not in r['error'].lower() and not tiles_of([x]) & seen: bad.append((x, r['error']))
                seen |= tiles_of([x])
        if not bad: break
        for x, why in bad: blocked |= tiles_of([x]) if x['name'] == 'station' else {tuple(x['args']['tile'])}; refused.append(f"{tuple(x['args']['tile'])}: {why}")
    else: sys.exit(f'No plan the game accepts: {refused[-1]}')
    S['cost'] = merge.price(c, S['steps'] + S['gates']); S['company'] = s['company']; S['server'] = s.get('server_address'); return merge.State(S).save()


def assemble(net, site, M, to_b, rt, trains, cargo, others):
    st, throat, depot, sig, info = planner._station_steps(site, rt, 'station_c'); gap = net.L + 1
    t1, s1, _, end = net.steps(f'{site.town} out', rt, gap); t2, s2, first, _ = net.steps(f'{site.town} in', rt, gap)
    Y = net.lines[f"{M.id} {'back' if to_b else 'out'}"]; i = net.lines[f'{site.town} in']['start'][1]; X = net.lines[f"{M.id} {'out' if to_b else 'back'}"]; j = net.lines[f'{site.town} out']['end'][1]
    links = [float(net.lines[f'{site.town} {k}']['pos'][-1]) for k in ('out', 'in')]
    S = assemble_base(f"hook_{site.x}_{site.y}", M, rt) | {
        'kind': 'hook', 'guest': site.town, 'names': [f'{site.town} (new)', M.name], 'site': info, 'dest': M.b if to_b else M.a, 'want': trains, 'cargo': cargo, 'trains': [], 'with': others,
        'steps': st + throat + t1 + t2 + [end] + depot + sig + s1 + s2, 'gates': [first | {'on': Y['pieces'][i]['track'], 'way': 'in', 'kind': 'on'}],
        'host': [q for v, w in M.ways.items() for q in merge.as_steps(w, f'{M.id} {v}')]}
    S['zones'] = [{'way': 'in', 'tiles': [list(p['tile']) for p in Y['pieces'][max(0, i - 12):i + 4]]}]
    trip = links[0] + float(X['pos'][-1] - X['pos'][j]), links[1] + float(Y['pos'][i]); S['longest'] = max(*trip, *(tracks.total(w) for w in M.ways.values()))
    S['summary'] = {'links': [round(x) for x in links], 'round_trip': round(sum(trip)), 'value': site.houses, 'trains': trains}
    S['route'] = sorted(tiles_of(S['steps'] + S['host'])); S['hubs'] = [S['dest']]; return json.loads(json.dumps(S, default=plain))


class Hook(Worker):
    """The steps of a merge for a new line: opening buys the trains, going back parks them in a depot."""

    def maker(self):
        from lines import Pipe

        class Freight(Pipe):
            def _buy(self, cmd, found):  # only the first station waits for a full load
                if cmd['name'] == 'order_station' and cmd['args']['position']: cmd['args']['full_load'] = False
                return super()._buy(cmd, found)
        return Freight

    def _home(self):
        if self.S.get('station') is None: self.S['station'] = next((s['id'] for s in self.c.stations() if s['tile'] == self.S['site']['tile']), None)
        return self.S['station']

    def reserve(self):
        r = super().reserve()
        if not self.dry: self.S['stations'] = [self._home(), self.S['dest']]; self._save()
        return r

    def guests(self, vehicles, known=None):
        S = self.S; by = {v['id']: v for v in tracks.trains_of(*S['stations'], vehicles, S['hubs'], known)} if len(S['stations']) == 2 else {}
        for v in vehicles:  # trains that have not called anywhere yet
            if v['id'] in S['trains'] and v['primary'] and v['last_station'] in (65535, *S['stations']): by[v['id']] = v
        S['trains'] = sorted(by); return list(by.values())

    def _change_over(self):
        S = self.S; self._lay(S['gates']); have = self.guests(self.c.vehicles())
        for v in have:
            if v['stopped'] and v['in_depot']: self.b._start(v['id']); self.b._sleep(.5)
        while len(have) < S['want']:
            dest = next(s for s in self.c.stations() if s['id'] == S['dest'])
            plan = {'railtype': S['railtype'], 'stations': [S['site'], S['site'] | {'tile': dest['tile'], 'town': dest['name'], 'length': S['site']['length']}]}
            r = self.b.trains(plan, 1, template=have[0]['id'] if have else None, full_load=bool(S['cargo']), pass_cargo=S['cargo'], mail_cargo=-1 if S['cargo'] else 2)
            S['trains'] += r['trains']; self._save()
            if r['status'] != 'done': raise Halt(r['status'], r.get('reason'), tile=r.get('avoid'))
            have = self.guests(self.c.vehicles())

    def _return(self, days=400):
        t0 = self.c.status()['tick']; told = {}
        while out := [v for v in self.guests(self.c.vehicles()) if not (v['stopped'] and v['in_depot'])]:
            t = self.c.status()['tick']
            for v in out:
                if not v['to_depot'] and t - told.get(v['id'], -DAY) >= DAY: self.b._post({'name': 'to_depot', 'args': {'vehicle': v['id']}}); told[v['id']] = t
            if t - t0 > days * DAY: raise Halt('failed', f'{len(out)} trains did not reach a depot; the branch stays open', tile=out[0]['tile'])
            self.b._sleep(.5)
        for g in self.S['gates']: self._clear(self._zone(g['way'])); self._remove_own(g)

    def drop(self):
        if self.guests(self.c.vehicles()): raise Halt('refused', 'this line has trains in a depot; they are never sold by the bot, so the branch stays. Sell them yourself first')
        return super().drop()


def find(c, line):
    s, grid, L, _ = world(c); M = merge.pick(L, line); xy = np.array([p['tile'] for w in M.ways.values() for p in w]); rows = []
    near = {tuple(x['tile']) for x in c.stations()}
    for t in c.call('towns')['towns']:
        d = np.abs(xy - t['tile']).sum(1); served = any(abs(t['tile'][0] - x) + abs(t['tile'][1] - y) < 15 for x, y in near)
        ends = [int(np.abs(np.array(M.ways['out'][k]['tile']) - t['tile']).sum()) for k in (0, -1)]
        if d.min() <= 70 and not served and max(ends) > 40: rows.append((t['population'], t['name'], int(d.min()), M.names[int(np.argmax(ends))], max(ends)))
    on, n = traffic(L, M); return M, sorted(rows, reverse=True), on, n


def main(a):
    force, opt = '--force' in a, {}
    a = [x for x in a if x != '--force']
    for k in ('--trains', '--cargo'):
        if k in a: i = a.index(k); opt[k[2:]] = int(a[i + 1]); del a[i:i + 2]
    if not a or a[0] not in ('find', 'plan') or len(a) < {'find': 2, 'plan': 4}[a[0]]: sys.exit(__doc__)
    with link.Lock(config.DATA / 'link.lock', wait=30):
        c, _ = merge.connect()
        if a[0] == 'find':
            M, rows, on, n = find(c, a[1]); print(f'{M.name}: {len(on)} lines with {n} trains use this track. Towns within 70 tiles without a station of ours nearby:')
            for p, name, d, end, far in rows[:15]: print(f'{p:>7} people  {name:<28} {d:>3} tiles from the track; {far} tiles to {end}')
            return
        S = plan(c, *a[1:4], force=force, **opt); r = S['summary']
        print(f"planned as {S['id']}: {S['names'][0]}  on  {S['names'][1]}\n branch {r['links'][0]} + {r['links'][1]} tiles, round trip {r['round_trip']} tiles, {r['trains']} trains, track about {S['cost'] or 0:,}\n"
              f" next: merge.py reserve {S['id']}")


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    try: main(sys.argv[1:])
    except link.Busy: sys.exit('Another bot command is using the link. Try again when it is finished.')
    except Halt as h: sys.exit(f'{h.status}: {h.reason}')
    except BridgeError as e: sys.exit(f'Link to the bot failed: {e}')
