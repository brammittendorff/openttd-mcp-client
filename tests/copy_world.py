"""A copy of a saved private world, with the bot's notes of that moment, on this PC only and without windows. For rehearsals that start from a grown company.

  python tests/copy_world.py start DIR --save FILE --data FOLDER --port N --bridge N --server-exe EXE --client-exe EXE [--name TEXT]
  python tests/copy_world.py run DIR --days N [--fast 1000]     the bot plays; between its looks the world runs fast (a server that knows OTTD_TEST_SPEED_FILE)
  python tests/copy_world.py coal DIR [--cargo 1]               what the lines of one cargo deliver and earn now
  python tests/copy_world.py stop DIR

--without gather,move switches modules off, for the comparison. run writes DIR/looks.jsonl, one row a month. FOLDER is only read.
"""
import argparse, json, os, shutil, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent; sys.path[:0] = [str(ROOT / 'tests'), str(ROOT / 'trainbot')]
import private_world as P  # noqa: E402


def say(*x): print(time.strftime('%H:%M:%S'), *x, flush=True)


def start(a):
    from bridge_client import BridgeClient, BridgeError
    d = a.dir
    if d.exists(): sys.exit(f'{d} is there already')
    shutil.copytree(a.data, d); s = d / 'server'; (s / 'scripts').mkdir(parents=True); shutil.copy(a.save, d / 'start.sav'); (d / 'speed').write_text('100')
    for f in ('STOP', 'link.lock', 'watch_stop'): (d / f).unlink(missing_ok=True)
    P.config(s / 'openttd.cfg', {'network': {'server_name': 'Private rehearsal', 'server_game_type': 'local', 'server_port': a.port, 'pause_on_join': 'false', 'min_active_clients': 0, 'autoclean_companies': 'false'},
                                 'gui': {'autosave_interval': 0}, 'version': {'version_string': '16.0', 'ini_version': 8}})
    (s / 'scripts/on_server_connect.scr').write_text(''.join(f'authorized_key add company:1 client:{i}\n' for i in range(2, 8)))
    p = subprocess.Popen([a.server_exe, '-D', f'127.0.0.1:{a.port}', '-c', str(s / 'openttd.cfg'), '-x', '-g', str(d / 'start.sav')], cwd=str(Path(a.server_exe).parent),
                         env={**os.environ, 'OTTD_BRIDGE_PORT': '', 'OTTD_TEST_SPEED_FILE': str(d / 'speed')}, stdin=subprocess.DEVNULL, stdout=open(d / 'server.log', 'a'), stderr=subprocess.STDOUT, **P.HIDDEN)
    (d / 'server.pid').write_text(str(p.pid)); time.sleep(6); os.environ['OTTD_BOT_NAME'] = a.name
    (d / 'bot.env').write_text(f'OTTD_SERVER=127.0.0.1:{a.port}\nOTTD_COMPANY=1\nOTTD_BRIDGE_PORT={a.bridge}\nBOT_DATA={d}\nOTTD_RENEW={a.renew}\n'); P.client(d, a.client_exe, a.port, a.bridge, 1); st = {}
    for i in range(60):
        try:
            with BridgeClient(a.bridge, d / 'bridge_token.txt') as c:
                st = c.status()
                if st.get('in_game') and st.get('company') == 0: say('in', st['year'], st['month'], 'money', st['money'], 'map', st['map']); return
        except BridgeError: pass
        time.sleep(1)
        if i == 25: subprocess.run(['taskkill', '/F', '/PID', (d / 'client.pid').read_text()], capture_output=True, **P.HIDDEN); P.client(d, a.client_exe, a.port, a.bridge, 1)
    stop(a); sys.exit(f"not in the company: {st.get('in_game')}, {st.get('company')}")


def stop(a): P.stop(a)


def table(world, state, cargo):
    """One row a line of this cargo: where to, trains, what the source makes a month, rating, profit this year and last."""
    here = {i['id']: i for i in world.industries}; rows = []
    for q in state['lines']:
        if q['cargo'] != cargo or not q.get('stations') or q['state'] == 'given up': continue
        vs = [v for v in world.trains if v['stops'] == q['stations']]; st = next((s for s in world.stations if s['id'] == q['stations'][0]), None); g = next((r for r in st['cargo'] if r[0] == cargo), None) if st else None
        made = next(((n, k) for r, n, k in here[q['src']]['produces'] if r == cargo), (0, 0)) if q['src'] in here else (0, 0)
        rows.append({'line': q['id'], 'from': q['a'], 'to': q['b'], 'state': q['state'], 'stations': q['stations'], 'trains': len(vs), 'stopped': sum(v['stopped'] for v in vs), 'made': made[0], 'carried': made[1],
                     'cargo': g, 'profit': sum(v['profit'] for v in vs), 'last': sum(v['profit_last'] for v in vs)})
    return rows


def link_up(a):
    os.environ.update(BOT_ENV=str(a.dir / 'bot.env'))
    import merge
    return merge.connect(False)[0]


def coal(a):
    c = link_up(a)
    import strategy
    from world import World
    w = World(c); say(w.status['year'], w.status['month'], 'money', w.money)
    for r in table(w, strategy.load(), a.cargo): print(r)


def run(a):
    os.environ.update(BOT_ENV=str(a.dir / 'bot.env')); D = a.dir
    import link, merge, move, options, strategy
    from world import World
    for name in filter(None, a.without.split(',')):
        if name in options.PROVIDERS: options.PROVIDERS.remove(name)
        else: __import__(name).step = lambda c, state: None
    with link.Lock(strategy.config.DATA / 'link.lock', wait=60):
        c, _ = merge.connect(False); t0 = c.status()['tick']; last, memory, month = None, {}, None
        while c.status()['tick'] - t0 < a.days * 74 and not (D / 'end').exists():
            try: last = strategy.watch(c, strategy.load(), last); strategy.grow(c, strategy.load(), memory)
            except strategy.Halt as h: say('halted:', h.status, h.reason)
            s = c.status(); (D / 'speed').write_text(str(a.fast)); goal = s['tick'] + 3 * 74
            while c.status()['tick'] < goal: time.sleep(.05)
            (D / 'speed').write_text('100')
            if s['month'] == month: continue
            month = s['month']; w = World(c); st = strategy.load(); y, z = w.year(), w.year(1)
            with open(D / 'looks.jsonl', 'a') as f:
                f.write(json.dumps({'y': s['year'], 'm': month, 'net': w.money - w.loan, 'trains': len(w.trains), 'stopped': sum(v['stopped'] for v in w.trains), 'lost': [v['id'] for v in w.trains if v['lost']], 'crashed': sum(v['crashed'] for v in w.trains),
                                    'income': y['income'], 'costs': y['costs'], 'last': z['result'], 'rows': table(w, st, a.cargo), 'moves': [(q['old'], q['phase']) for q in move.load()['moves']]}) + '\n')
    say('done')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); p.add_argument('do', choices=('start', 'run', 'coal', 'stop')); p.add_argument('dir', type=lambda t: Path(t).resolve())
    for n in ('save', 'data'): p.add_argument('--' + n, type=Path)
    for n, v in (('port', 4019), ('bridge', 48019), ('days', 730), ('fast', 1000), ('cargo', 1), ('renew', 0)): p.add_argument('--' + n, type=int, default=v)
    for n, v in (('server-exe', ''), ('client-exe', ''), ('name', 'Emma Baker'), ('without', '')): p.add_argument('--' + n, default=v)
    a = p.parse_args(); globals()[a.do](a)
