"""Rehearsal: a new company builds one double main line, then hooks one source after another onto it.

  python tests/rehearse_hook.py DIR [--seed 3003] [--hooks 2] [--to Nuntfield] [--first Prenfield] [--days 200] [--port 3993 --bridge 47993] [--server-exe EXE]

Starts its own private world on this PC only, without windows, and stops it at the end (--keep leaves it running). The game runs fast between
the steps when the server is a test build that reads OTTD_TEST_SPEED_FILE; otherwise at normal speed.
"""
import argparse, json, os, shutil, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent; NONE = {'creationflags': 0x08000000} if os.name == 'nt' else {}
p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); p.add_argument('dir', type=Path); p.add_argument('--first'); p.add_argument('--to'); p.add_argument('--table', action='store_true', help='only show every coal mine to the shared end station'); p.add_argument('--keep', action='store_true'); p.add_argument('--enlarge', action='store_true', help='after the hooks enlarge the shared end station stage by stage, then hook one more')
for n, v in (('seed', 3003), ('hooks', 2), ('days', 200), ('port', 3993), ('bridge', 47993), ('fast', 2000), ('money', 60_000)): p.add_argument('--' + n, type=int, default=v)
exe = str(ROOT / 'build' / 'out' / 'openttd.exe'); p.add_argument('--server-exe', default=exe); a = p.parse_args(); D = a.dir.resolve(); W = str(ROOT / 'tests' / 'private_world.py')
if D.exists(): shutil.rmtree(D)
D.mkdir(parents=True); speed = D / 'speed'; speed.write_text('100'); os.environ['OTTD_TEST_SPEED_FILE'] = str(speed)
if subprocess.run([sys.executable, W, 'start', str(D), '--port', str(a.port), '--bridge', str(a.bridge), '--seed', str(a.seed), '--server-exe', a.server_exe], stdin=subprocess.DEVNULL, **NONE).returncode: sys.exit('no world')
os.environ['BOT_ENV'] = str(D / 'bot.env'); sys.path.insert(0, str(ROOT / 'trainbot'))
import config, hook, link, merge, strategy  # noqa: E402  only after the settings are there
from world import World  # noqa: E402


def held(fn):
    with link.Lock(config.DATA / 'link.lock', wait=60):
        c, _ = merge.connect(False)
        with c: return fn(c)


def say(*x): print(time.strftime('%H:%M:%S'), *x, flush=True)


def watch(line, days):
    """Fast game; the same watch as merge.py watch, for the hooked line and the main line."""
    S = merge.State.load(line['hook']); speed.write_text(str(a.fast))
    try: return held(lambda c: hook.Hook(c, S, True, budget=0, reserve=0).watch(days, poll=.2))
    finally: speed.write_text('100')


def first(c):
    """The best double coal line, to the place named with --to when given."""
    w = World(c); strategy.bank(strategy.crew(c, 0, 0), w.borrowable); w = World(c); found = [d for d in strategy.survey(c, w, 12, lambda t: None) if w.cargos[d.cargo]['label'] == 'COAL' and (not a.to or a.to.lower() in d.dst['name'].lower())]
    d, o = max(((d, o) for d in found for o in d.offers if o.double and o.need <= w.spendable), key=lambda x: x[1].worth); d.offer = o; state = strategy.load(); line = strategy.open_line(w, d, state)
    strategy.build(c, line, state); return line


def until(money):
    speed.write_text(str(a.fast))
    while held(lambda c: World(c).spendable) < money: time.sleep(1)
    speed.write_text('100')


def one(c):
    w = World(c); main = json.loads((config.DATA / 'mainline_1.json').read_text(encoding='utf-8')); say(f"{w.status['day']}-{w.status['month']}-{w.status['year']}, {w.spendable:,.0f} to spend"); src = None
    if a.first and len(strategy.load()['lines']) < 2: src = [i for i in w.industries if a.first.lower() in i['name'].lower() and any(p[1] and w.cargos[p[0]]['label'] == 'COAL' for p in i['produces'])]
    elif w.industries: src = [i for i in w.industries if not i['own_stations'] and any(p[1] and w.cargos[p[0]]['label'] == 'COAL' for p in i['produces'])]
    R = hook.hook_options(c, w, main, src, lambda t: say('  ', t)); return hook.hook(c, R[0], strategy.load()) if R else None


try:
    while held(lambda c: c.status()['month']) < 2: speed.write_text(str(a.fast)); time.sleep(1)  # a full month of production is known then
    speed.write_text('100'); q = held(first); say('main line', q['a'], '-', q['b'], q['trains'], 'trains'); done, facts = [], {}
    if a.table:
        until(250_000); hook.FAR = 999; hook.SHARED = 99; main = json.loads((config.DATA / 'mainline_1.json').read_text(encoding='utf-8'))
        def table(c): w = World(c); return hook.hook_options(c, w, main, [i for i in w.industries if any(p[1] and w.cargos[p[0]]['label'] == 'COAL' for p in i['produces'])], lambda t: say('  ', t), 99)
        for o in held(table): say(f"{o.src['name']} - {o.dst['name']}: track {o.price:,}, {o.trains} trains, with trains {o.capital:,.0f}, profit {o.profit:,.0f} a year")
        a.hooks = 0
    while len(done) < a.hooks:
        until(a.money)
        q = held(one)
        if not q: say('nothing more to hook on'); break
        done.append(q); say('hooked on:', q['a'], '-', q['b'], q['trains'], 'trains, spent', f"{q['spent']:,}")
        F = watch(q, a.days); facts[q['a']] = F; say(json.dumps(F)); trains = held(lambda c: [(v['id'], v['stops'], v['load'], v['profit']) for v in c.vehicles() if v['primary']]); say(trains)
        if F['wrong']: say('WRONG'); break
    if a.enlarge and done:
        import stations
        def stages(c): plan = json.loads((config.DATA / 'line_1.json').read_text(encoding='utf-8')); return len(stations.design(c, plan, 1)['stages'])
        for i in range(held(stages)):
            def grow(c):
                plan = json.loads((config.DATA / 'line_1.json').read_text(encoding='utf-8')); info = plan['stations'][1]
                if info.get('kind') and i <= info['stage']: return None
                job = stations.plan_stage(c, plan, 1, stations.design(c, plan, 1), i); stations.do(c, SimpleNamespace(data={'job': job, 'line': 1})); return job['after']
            until(60_000); new = held(grow)
            if not new: continue
            say('end station now', new['platforms'], 'platforms of', new['length'], new['kind'])
            for q in done: F = watch(q, 200); facts[f"{q['a']} stage {i}"] = F; say(q['a'], json.dumps(F))
            if any(F['wrong'] for F in facts.values()): break
        until(a.money); q = held(one)
        if q: done.append(q); say('hooked onto the enlarged station:', q['a'], '-', q['b'], q['trains'], 'trains'); F = watch(q, a.days); facts['last'] = F; say(json.dumps(F))
    if done and not any(F['wrong'] for F in facts.values()):  # way back and forth again for the last one
        S = merge.State.load(done[-1]['hook']); W2 = lambda c: hook.Hook(c, merge.State.load(S['id']), True, budget=20_000, reserve=0)
        speed.write_text('600'); held(lambda c: W2(c).back()); say('back:', merge.State.load(S['id'])['state']); held(lambda c: W2(c).switch()); say('again:', merge.State.load(S['id'])['state'])
        F = watch(done[-1], a.days); say(json.dumps(F)); say('RESULT', 'WRONG' if F['wrong'] else 'OK')
finally:
    speed.write_text('100')
    if not a.keep: subprocess.run([sys.executable, W, 'stop', str(D)], stdin=subprocess.DEVNULL, **NONE)
