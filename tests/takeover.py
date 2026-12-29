"""Loads a saved private world again, joins its company with the bot client that founded it, and lets the bot of this folder take over.

  python tests/takeover.py DIR --from OLD_DIR [--save FILE] [--days 900] [--port 3994 --bridge 47994] --server-exe EXE [--client-exe EXE] [--no-move] [--ask] [--back] [--only NAME]

OLD_DIR is a finished run of tests/growth.py that was started with --set gui.autosave_interval=1. This PC only, no windows; stopped at the end.
Writes DIR/looks.jsonl: one line a month with money, trains, lines and moves.
"""
import argparse, json, os, shutil, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace as N

ROOT = Path(__file__).resolve().parent.parent; sys.path[:0] = [str(ROOT / 'tests'), str(ROOT / 'trainbot')]
p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); p.add_argument('dir', type=Path); p.add_argument('--from', dest='old', type=Path, required=True); p.add_argument('--save')
for n, v in (('days', 900), ('port', 3994), ('bridge', 47994), ('fast', 1500)): p.add_argument('--' + n, type=int, default=v)
p.add_argument('--server-exe', required=True); p.add_argument('--client-exe', default=str(ROOT / 'build' / 'out' / 'openttd.exe')); p.add_argument('--no-move', action='store_true'); p.add_argument('--ask', action='store_true', help='only show what every line would earn on the main line'); p.add_argument('--back', action='store_true', help='undo the first move at the end and run 200 days more'); p.add_argument('--drop', action='store_true', help='rehearse giving up a hook-up whose land another line took, then stop'); p.add_argument('--only', help='move only the lines whose source starts with this (a comma between several) and build nothing else; "none" is the comparison without any move'); a = p.parse_args()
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
        if a.ask:
            st = strategy.load(); st['main'] = max((q for q in st['lines'] if q['state'] == 'running' and q['double']), key=lambda q: q['expected'])['id']; move.ASK = 99; free = os.environ.get('FREE_LAND')
            if free: merge.reserved_tiles = lambda but=None: set()  # what would be possible without land kept for later
            move.save = lambda m: None
            for o in move.options(c, st, 99, lambda x: say('  ', x)): say(f'OFFER {o.text}; price {o.price:,.0f}, gain {o.gain:,.0f}')
            a.days = 0
        if a.drop:
            import config, hook, planner
            from lines import Pipe
            st = strategy.load(); w = World(c); q = max((q for q in st['lines'] if q['state'] == 'running' and q['double']), key=lambda q: q['expected']); ml = json.loads((config.DATA / f"mainline_{q['id']}.json").read_text(encoding='utf-8'))
            o = next(o for x in st['lines'] if x['state'] == 'running' for o in hook.hook_options(c, w, ml, [x['src']], lambda t: None, 1, {x['src']: None})); S = o.plan; S.save(); T = [x for x in S['steps'] if x['name'] == 'track' and not x.get('crossing')][5:40]; say('hook-up', S['names'][0], len(S['steps']), 'pieces')
            work = lambda budget: hook.Hook(c, merge.State.load(S['id']), True, budget=budget, reserve=0)
            # kind, owner, track or signal bits; not the height or the grass, which grows
            see = lambda steps: {t: (x[0] >> 4 if x[0] >> 4 != 4 else 0, x[3] & 31, x[6], x[4] >> 4 if x[0] >> 4 == 1 and x[6] >> 6 == 1 else 0) if x[0] >> 4 not in (0, 4) else 0 for t, x in merge.Tiles(c, S['company'], merge.tiles_of(steps)).row.items()}
            def equal(old): new = see(everything); bad = {t: (old[t], new[t]) for t in old if old[t] != new[t]}; say('different tiles:', bad); return not bad
            def attempt(budget, stop_after=None):
                W = work(budget); build = W.b.build
                def part(plan): build({'steps': plan['steps'][:stop_after]}); raise strategy.Halt('stopped', 'interrupted by the test')
                if stop_after: W.b.build = part
                try: W.reserve(); say('laid', len(merge.State.load(S['id'])['built']), 'pieces')
                except strategy.Halt as h: say('halted:', h.status, h.reason, '- pieces of ours:', len(merge.State.load(S['id'])['built']))
            everything = S['steps'] + S['gates'] + S['host']; before = see(everything)
            attempt(0); b = Pipe(c, 500_000, company=config.COMPANY, server=config.SERVER, live=True, dry_run=False, reserve=0, log_file=config.DATA / 'x.jsonl', stop_file=config.STOP); b.use({'steps': T})
            say('another line lays', len(T), 'pieces there:', b.build({'steps': T})['status']); there = see(everything); r = work(20_000).drop(); say('given up:', r); same = equal(there); say('other line untouched:', same)
            (config.DATA / 'line_900.json').write_text(json.dumps({'steps': T})); attempt(200_000, 12); r = work(20_000).drop(); say('half laid and given up:', r); T2 = merge.Tiles(c, S['company'], merge.tiles_of(T)); kept = all(T2.has(x) for x in T); say('other line still complete:', kept)
            for x in T: b._post({'name': 'remove_track', 'args': {'tile': x['args']['tile'], 'track': x['args']['track']}})
            time.sleep(5); (config.DATA / 'line_900.json').unlink(); attempt(200_000); r = work(20_000).drop(); say('laid completely and given up:', r['status'], r['removed'])
            clean = equal(before); say('land as before:', clean); say('RESULT', 'OK' if same and kept and clean else 'WRONG'); a.days = 0
        if a.only:  # the same world with and without the move: nothing else is built or bought
            names = [x for x in a.only.split(',') if x != 'none']; st = strategy.load(); st['main'] = max((q for q in st['lines'] if q['state'] == 'running' and q['double']), key=lambda q: q['expected'])['id']; strategy.save(st)
            move.MORE = -1; real_movable = move.movable; move.movable = lambda w, s, m: [r for r in real_movable(w, s, m) if any(r[0]['a'].startswith(x) for x in names)]
            def only(c, state, *rest):
                move.step(c, state)
                if not move.open_move(move.load()) and (o := move.options(c, state, 99, lambda x: say('  ', x))): say(o[0].text, f'price {o[0].price:,.0f}'); move.do(c, o[0], state)
            strategy.grow = only; strategy.watch = lambda c, state, last: None
        def run(days):
            t = c.status()['tick'] + days * 74; (D / 'speed').write_text(str(a.fast))
            while c.status()['tick'] < t: time.sleep(.05)
            (D / 'speed').write_text('100')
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
                                        'income': w.year()['income'], 'last': w.year(1)['result'], 'lines': sum(q['state'] == 'running' for q in st['lines']), 'hooks': sum(bool(q.get('hook')) and q['state'] == 'running' for q in st['lines']), 'by_line': {f"{q['a']} {q['id']}": [len(v := move.trains(w, q)), sum(x['profit'] for x in v), sum(x['profit_last'] for x in v)] for q in st['lines'] if q['state'] in ('running', 'moving')}, 'moves': [(q['old'], q['phase']) for q in move.load()['moves']]}) + '\n')
        if a.back and (m := move.load())['moves']:
            q = m['moves'][0]; st = strategy.load(); say('undoing a move that is', q['phase']); (D / 'speed').write_text('400'); move.undo(c, st, m, q, 'test'); run(200); w = World(c); old, new = move.line(st, q['old']), move.line(st, q['new'])
            for name, x in (('old', old), ('new', new)): say(name, [(v['id'], 'stopped' if v['stopped'] else 'runs', 'lost' if v['lost'] else '', v['profit']) for v in move.trains(w, x)], x['state'])
finally:
    (D / 'speed').write_text('100'); P.stop(world)
