"""Rehearses a merge with the real command line on a private copy of a world: 127.0.0.1 only, hidden, about 2 seconds per game day.

  rehearse_merge.py WORLD.sav FOLDER [--company 3] [--railtype 3] [--guest ID --host ID] [--days 365] [--check 150]

Plans, reserves, watches (the year before), switches, watches (the year after), goes back, and switches again. Without --guest it takes the best pair of `find`.
"""
import argparse, json, os, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from merge_world import ROOT, World

p = argparse.ArgumentParser(); p.add_argument('world'); p.add_argument('folder'); p.add_argument('--company', type=int, default=3); p.add_argument('--railtype', default='3')
p.add_argument('--guest'); p.add_argument('--host'); p.add_argument('--days', type=int, default=365); p.add_argument('--check', type=int, default=150)
p.add_argument('--port', type=int, default=3993); p.add_argument('--bridge', type=int, default=47993); a = p.parse_args()
W = World(a.folder, a.world, a.port, a.bridge, a.company)
ENV = {**os.environ, **W.env(), 'BOT_RAILTYPE': a.railtype, 'BOT_LINE_BUDGET': '20000000', 'BOT_RESERVE': '1000000', 'PYTHONUTF8': '1'}


def cmd(*args):
    print('\n>', 'merge.py', *args, flush=True); t = time.time()
    r = subprocess.run([sys.executable, '-u', str(ROOT / 'trainbot' / 'merge.py'), *map(str, args)], env=ENV, capture_output=True, text=True, encoding='utf-8')
    print(r.stdout + r.stderr, f'[{time.time() - t:.0f} s, exit {r.returncode}]', flush=True)
    if r.returncode: raise SystemExit(f'failed: {args}')
    return r.stdout


def watch(mid, days):
    o = cmd("watch", mid, days, "--build"); return json.loads(o[o.index("\n{\n") + 1:o.rindex("}") + 1])


with W:
    print(W.c.status(), flush=True); W.c.close(); W.c = None
    if not a.guest:
        rows = [r.split() for r in cmd('find', 4).splitlines() if '  on  ' in r]
        a.guest, a.host = rows[0][:2]
    cmd('plan', a.guest, a.host); mid = f'{a.guest}_{a.host}'
    cmd('reserve', mid); cmd('reserve', mid, '--build'); cmd('reserve', mid, '--build')  # dry, real, and once more: nothing left to do
    before = watch(mid, a.days); cmd('switch', mid); cmd('switch', mid, '--build'); cmd('switch', mid, '--build')
    watch(mid, 60)  # settling: every train passes the switch once
    after = watch(mid, a.days); cmd('back', mid, '--build'); old = watch(mid, a.check)
    cmd('switch', mid, '--build'); again = watch(mid, a.check); cmd('back', mid, '--build'); cmd('drop', mid); cmd('drop', mid, '--build'); cmd('status')
    bad = sum((x['wrong'] for x in (before, after, old, again)), [])
    print('\n' + json.dumps({'before': before, 'after': after, 'back': old, 'again': again}, indent=1)); print('RESULT', 'FAILED ' + '; '.join(bad) if bad else 'OK', flush=True)
