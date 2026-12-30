"""Starts a private test world and a bot client in it, both on this PC only (127.0.0.1) and without windows.

  python tests/private_world.py start DIR --port 4011 --bridge 48011 --seed 1 [--year 1950] [--map 8] [--speed 100] [--set difficulty.max_loan=300000]
  python tests/private_world.py stop DIR

The bot client founds a new company with the normal starting loan; nobody gives it money. DIR/bot.env holds the settings for bot.py:
set BOT_ENV=DIR/bot.env first. --speed above 100 only works with a test build of the server (see --speed in tests/fast_server.patch).
The server program must be called openttd.exe: stop leaves every other program alone.
"""
import argparse, os, secrets, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HIDDEN = {'creationflags': 0x08000000} if os.name == 'nt' else {}  # CREATE_NO_WINDOW


def unseen():
    """A server opens a console of its own; this keeps that window hidden from its start."""
    if os.name != 'nt': return {}
    s = subprocess.STARTUPINFO(); s.dwFlags |= subprocess.STARTF_USESHOWWINDOW; s.wShowWindow = 0; return HIDDEN | {'startupinfo': s}


def config(path, sections):
    path.write_text(''.join(f'[{k}]\n' + ''.join(f'{a} = {b}\n' for a, b in v.items()) for k, v in sections.items()))


def client(d, exe, port, bridge, company):
    c = d / 'client'; c.mkdir(parents=True, exist_ok=True)
    if not (c / 'openttd.cfg').exists():
        config(c / 'openttd.cfg', {'gui': {'autosave_interval': 0}, 'version': {'version_string': '16.0', 'ini_version': 8}})
        config(c / 'private.cfg', {'network': {'client_name': os.environ.get('OTTD_BOT_NAME') or 'Emma Baker'}})
        config(c / 'secrets.cfg', {'network': {'client_secret_key': secrets.token_hex(32).upper()}})
        (d / 'bridge_token.txt').write_text(secrets.token_hex(24))
    env = {**os.environ, 'OTTD_BRIDGE_PORT': str(bridge), 'OTTD_BRIDGE_TOKEN': (d / 'bridge_token.txt').read_text()}
    where = f'127.0.0.1:{port}' + (f'#{company}' if company else '')
    p = subprocess.Popen([exe, '-c', str(c / 'openttd.cfg'), '-x', '-v', 'null:ticks=0', '-s', 'null', '-m', 'null', '-d', 'net=1', '-n', where],
                         cwd=Path(exe).parent, env=env, stdin=subprocess.DEVNULL, stdout=open(d / 'client.log', 'a'), stderr=subprocess.STDOUT, **HIDDEN)
    (d / 'client.pid').write_text(str(p.pid))


def start(a):
    d = a.dir.resolve(); s = d / 'server'; s.mkdir(parents=True, exist_ok=True)
    sections = {'network': {'server_name': 'Private test world', 'server_game_type': 'local', 'server_port': a.port, 'pause_on_join': 'false',
                            'min_active_clients': 0, 'autoclean_companies': 'false'},
                'game_creation': {'map_x': a.map, 'map_y': a.map, 'starting_year': a.year, 'land_generator': 1},
                'difficulty': {'max_no_competitors': 0}, 'gui': {'autosave_interval': 0}, 'version': {'version_string': '16.0', 'ini_version': 8}}
    for x in a.set:
        k, v = x.split('=', 1); sec, key = k.split('.', 1); sections.setdefault(sec, {})[key] = v
    config(s / 'openttd.cfg', sections)
    env = {**os.environ, 'OTTD_TEST_SPEED': str(a.speed), 'OTTD_BRIDGE_PORT': ''}
    p = subprocess.Popen([a.server_exe, '-D', f'127.0.0.1:{a.port}', '-c', str(s / 'openttd.cfg'), '-x', '-g'] + (['%s' % a.load] if a.load else []) + ['-G', str(a.seed)],
                         cwd=Path(a.server_exe).parent, env=env, stdin=subprocess.DEVNULL, stdout=open(d / 'server.log', 'a'), stderr=subprocess.STDOUT, **unseen())
    (d / 'server.pid').write_text(str(p.pid)); time.sleep(a.wait)
    client(d, a.exe, a.port, a.bridge, a.company)
    (d / 'bot.env').write_text(f'OTTD_SERVER=127.0.0.1:{a.port}\nOTTD_COMPANY=1\nOTTD_BRIDGE_PORT={a.bridge}\nBOT_DATA={d}\n')
    sys.path.insert(0, str(ROOT / 'trainbot'))
    from bridge_client import BridgeClient, BridgeError
    for _ in range(90):  # until the client is in its new company
        try:
            with BridgeClient(a.bridge, d / 'bridge_token.txt') as c:
                if c.status().get('money') is not None: print('ready', d); return
        except BridgeError: pass
        time.sleep(1)
    sys.exit(f'The client did not get into the game, see {d}')


def kill(pid):
    """Only when it is still the game, not another program that got the same number."""
    import psutil
    try:
        p = psutil.Process(pid)
        if p.name() in ('openttd', 'openttd.exe'): p.kill(); p.wait(15)
    except psutil.NoSuchProcess: pass


def stop(a):
    for n in ('client', 'server'):
        f = a.dir / f'{n}.pid'
        if f.exists(): kill(int(f.read_text())); f.unlink()
    print('stopped')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); q = p.add_subparsers(required=True)
    exe = str(ROOT / 'build' / 'out' / ('openttd.exe' if os.name == 'nt' else 'openttd'))
    x = q.add_parser('start'); x.set_defaults(fn=start); x.add_argument('dir', type=Path)
    for n, v in (('port', 4011), ('bridge', 48011), ('seed', 1), ('year', 1950), ('map', 8), ('speed', 100), ('wait', 6)): x.add_argument('--' + n, type=int, default=v)
    x.add_argument('--set', action='append', default=[]); x.add_argument('--load'); x.add_argument('--company', type=int, help='join this company instead of a new one'); x.add_argument('--exe', default=exe); x.add_argument('--server-exe', default=exe)
    x = q.add_parser('stop'); x.set_defaults(fn=stop); x.add_argument('dir', type=Path)
    a = p.parse_args(); a.fn(a)
