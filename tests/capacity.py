"""Measures how many trains one double main line with branches carries before they hold each other up. Private world, this PC only, no windows.

  python tests/capacity.py DIR --length 3 [--hooks 2] [--steps 6,12,18,24,30] [--days 365] [--port 3993 --bridge 47993] --server-exe EXE

Every train drives without waiting for a full load, so the track and the end station are the limit and not the mines. After each step
of extra trains it runs 90 days and then counts station calls per train for --days. Calls that drop mean trains that wait.
"""
import argparse, json, os, shutil, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent; NONE = {'creationflags': 0x08000000} if os.name == 'nt' else {}
p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); p.add_argument('dir', type=Path); p.add_argument('--steps', default='6,12,18,24,30,36'); p.add_argument('--to', default='')
for n, v in (('seed', 3003), ('length', 3), ('hooks', 2), ('days', 365), ('port', 3993), ('bridge', 47993), ('fast', 2000)): p.add_argument('--' + n, type=int, default=v)
p.add_argument('--server-exe', required=True); a = p.parse_args(); D = a.dir.resolve(); W = str(ROOT / 'tests' / 'private_world.py')
if D.exists(): shutil.rmtree(D)
D.mkdir(parents=True); speed = D / 'speed'; speed.write_text('100'); os.environ['OTTD_TEST_SPEED_FILE'] = str(speed)
if subprocess.run([sys.executable, W, 'start', str(D), '--port', str(a.port), '--bridge', str(a.bridge), '--seed', str(a.seed), '--server-exe', a.server_exe, '--set', 'difficulty.max_loan=4000000', '--set', 'difficulty.vehicle_breakdowns=0'],
                  stdin=subprocess.DEVNULL, **NONE).returncode: sys.exit('no world')
os.environ['BOT_ENV'] = str(D / 'bot.env'); sys.path.insert(0, str(ROOT / 'trainbot'))
import config, hook, link, merge, planner, strategy, tracks  # noqa: E402
from world import World  # noqa: E402


def say(*x): print(time.strftime('%H:%M:%S'), *x, flush=True)
def run(days):
    t = c.status()['tick'] + days * 74; speed.write_text(str(a.fast))
    while c.status()['tick'] < t: time.sleep(.2)
    speed.write_text('100')


try:
    with link.Lock(config.DATA / 'link.lock', wait=60):
        c, _ = merge.connect(False); speed.write_text(str(a.fast))
        while c.status()['month'] < 2: time.sleep(.3)
        speed.write_text('100'); w = World(c); strategy.bank(strategy.crew(c, 0, 0), w.borrowable); w = World(c); state = strategy.load(); grid = planner.grid_from_bridge(c._exchange, tuple(w.status['map']))
        for _, cargo, i, j, amount, o in strategy.rough(w, 600, 0, [a.length], True):
            if a.to.lower() not in j['name'].lower(): continue
            d = strategy.detail(c, w, grid, 0, cargo, i, j, amount, o)
            if not isinstance(d, str) and d.offer: break
        d.offer = max((q for q in d.offers if q.double), key=lambda q: q.worth); e, wagon = d.offer.engine, d.offer.wagon; d.offer.trains = 0
        line = strategy.open_line(w, d, state); strategy.build(c, line, state); say('main line', i['name'], '-', j['name'], d.plan['stats']['distance'], 'tiles, trains of', a.length, 'tiles,', e['name'], e['speed'], 'km/h')
        main = json.loads((config.DATA / 'mainline_1.json').read_text(encoding='utf-8')); homes = [(d.plan, line['stations'])]
        for _ in range(a.hooks):
            w = World(c); src = [q for q in w.industries if not q['own_stations'] and any(z[1] and w.cargos[z[0]]['label'] == 'COAL' for z in q['produces'])]
            R = [o for o in hook.hook_options(c, w, main, src, lambda t: say('  ', t), 3) if o.shared]
            if not R: break
            R[0].offer.trains = 0; q = hook.hook(c, R[0], strategy.load()); S = merge.State.load(q['hook']); homes.append(({'railtype': 0, 'stations': [S['sites'][0], main['stations'][1]]}, S['stations'])); say('hooked', q['a'], S['summary'])
        pick = {'engine': e['id'], 'wagon': wagon['id'], 'wagons': 2 * a.length - 1}; have = [[] for _ in homes]; rows = []
        grid = planner.grid_from_bridge(c._exchange, tuple(w.status['map'])); R = tracks.Railway(grid, c.status()['company'], c.stations())
        trips = [tracks.line_between(R, *s).length for _, s in homes]; near = set()
        for _, s in homes:
            for way in tracks.line_between(R, *s).ways.values(): near |= merge.tiles_of(merge.as_steps(way, ''))
        for s in c.stations(): x, y = s['tile']; near |= {(u, v) for u in range(x - 20, x + 25) for v in range(y - 20, y + 25)}
        for total in map(int, a.steps.split(',')):
            speed.write_text('300')
            while sum(map(len, have)) < total:
                k = min(range(len(homes)), key=lambda k: len(have[k])); plan, (s, z) = homes[k]; b = strategy.crew(c, 10 ** 7, 0); b.pick = pick
                r = b.trains(dict(plan, stations=[q | {'length': a.length} for q in plan['stations']]), 1, template=have[k][0] if have[k] else None, stops=[{'name': 'order_station', 'args': {'station': q}} for q in (s, z)])
                if r['status'] != 'done': say('no more trains:', r.get('reason')); break
                have[k] += r['trains']
            run(90); T = merge.Watch(near, max(trips), {e['id']: e['speed']}); lines = {str(k): set(h) for k, h in enumerate(have)}; t0 = t = c.status()['tick']; speed.write_text(str(a.fast)); slow = n = 0
            while t - t0 < a.days * 74 and not T.wrong:
                t = c.status()['tick']; V = c.vehicles(); T.see(t, {k: [v for v in V if v['id'] in h] for k, h in lines.items()}); time.sleep(.15)
                moving = [v for v in V if v['primary'] and not v['loading'] and not v['in_depot']]; n += len(moving); slow += sum(v['speed'] < 5 for v in moving)
            speed.write_text('100'); F = T.facts(); rows.append(total); calls = sum(T.calls.values()) / max(1, F['days']) * 365
            say(json.dumps({'trains': total, 'calls_a_year': round(calls), 'calls_per_train': round(calls / total, 2), 'by_line': F['calls_per_train_year'], 'standing_%': round(100 * slow / max(1, n), 1), 'longest_stand': F['longest_stand_days'], 'wrong': F['wrong'][:3]}))
            if T.wrong: break
        say('RESULT', 'round trips', [round(x) for x in trips])
finally:
    speed.write_text('100'); subprocess.run([sys.executable, W, 'stop', str(D)], stdin=subprocess.DEVNULL, **NONE)
