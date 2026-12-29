"""Loads a saved private world again, joins its company with the bot client that founded it, and lets the bot of this folder take over.

  python tests/takeover.py DIR --from OLD_DIR [--save FILE] [--days 900] [--port 3994 --bridge 47994] --server-exe EXE [--client-exe EXE] [--no-move]

OLD_DIR is a finished run of tests/growth.py that was started with --set gui.autosave_interval=1. This PC only, no windows; stopped at the end.
Writes DIR/looks.jsonl: one line a month with money, trains, lines and moves.
"""
import argparse, json, os, shutil, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace as N

ROOT = Path(__file__).resolve().parent.parent; sys.path[:0] = [str(ROOT / 'tests'), str(ROOT / 'trainbot')]
p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); p.add_argument('dir', type=Path); p.add_argument('--from', dest='old', type=Path, required=True); p.add_argument('--save')
for n, v in (('days', 900), ('port', 3994), ('bridge', 47994), ('fast', 1500)): p.add_argument('--' + n, type=int, default=v)
p.add_argument('--server-exe', required=True); p.add_argument('--client-exe', default=str(ROOT / 'build' / 'out' / 'openttd.exe')); p.add_argument('--no-move', action='store_true'); a = p.parse_args()
D, O = a.dir.resolve(), a.old.resolve(); save = a.save or max((O / 'server' / 'save' / 'autosave').glob('*.sav'), key=lambda f: f.stat().st_mtime)
if D.exists(): shutil.rmtree(D)
D.mkdir(parents=True); shutil.copytree(O / 'client', D / 'client'); shutil.copy(O / 'bridge_token.txt', D)
for f in [*O.glob('*line_*.json'), O / 'play.json', O / 'made.json']:
    if f.exists(): shutil.copy(f, D)
shutil.copy(save, D / 'start.sav'); (D / 'speed').write_text('100'); os.environ.update(OTTD_TEST_SPEED_FILE=str(D / 'speed'), BOT_ENV=str(D / 'bot.env'))
import private_world as P  # noqa: E402
real = P.client; P.client = lambda d, exe, port, bridge, company: real(d, exe, port, bridge, 1)  # into the company of before
world = N(dir=D, port=a.port, bridge=a.bridge, seed=3003, year=1950, map=8, speed=100, wait=6, set=[], load=str(D / 'start.sav'), exe=a.client_exe, server_exe=a.server_exe)


def say(*x): print(time.strftime('%H:%M:%S'), *x, flush=True)


try:
    P.start(world)
    import link, merge, move, options, strategy  # noqa: E402  only after the settings are there
    from world import World  # noqa: E402
    if a.no_move: options.PROVIDERS.remove('move')
    with link.Lock(strategy.config.DATA / 'link.lock', wait=60):
        c, _ = merge.connect(False); t0 = c.status()['tick']; last, memory, month = None, {}, None
        while (t := c.status()['tick']) - t0 < a.days * 74:
            try: last = strategy.watch(c, strategy.load(), last); strategy.grow(c, strategy.load(), memory)
            except strategy.Halt as h: say('halted:', h.status, h.reason)
            s = c.status(); (D / 'speed').write_text(str(a.fast)); goal = s['tick'] + 3 * 74
            while c.status()['tick'] < goal: time.sleep(.05)
            (D / 'speed').write_text('100')
            if s['month'] != month:
                month = s['month']; w = World(c); st = strategy.load()
                with open(D / 'looks.jsonl', 'a') as f:
                    f.write(json.dumps({'y': s['year'], 'm': month, 'net': w.money - w.loan, 'trains': len(w.trains), 'stopped': sum(v['stopped'] for v in w.trains), 'lost': sum(v['lost'] for v in w.trains), 'crashed': sum(v['crashed'] for v in w.trains),
                                        'income': w.year()['income'], 'last': w.year(1)['result'], 'lines': sum(q['state'] == 'running' for q in st['lines']), 'hooks': sum(bool(q.get('hook')) and q['state'] == 'running' for q in st['lines']), 'moves': [(q['old'], q['phase']) for q in move.load()['moves']]}) + '\n')
finally:
    (D / 'speed').write_text('100'); P.stop(world)
