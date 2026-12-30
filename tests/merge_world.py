"""A private loopback world for rehearsals: official dedicated server plus the bot's client, each with its own folder.

Needs the built client in build/out and the official game (OTTD_EXE, default the normal install folder). Loopback only.
OTTD_TEST_SPEED=500 runs five times as fast, but only with a server built with that test patch.
"""
import os, secrets, shutil, socket, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'trainbot'))
CLIENT = ROOT / 'build' / 'out' / 'openttd.exe'
SERVER = Path(os.environ.get('OTTD_EXE') or r'C:\Program Files\OpenTTD\openttd.exe')
VERSION = '[version]\nversion_string = 16.0\nini_version = 8\n'


def hidden(argv, **kw):
    """Start at low priority and without a window; the dedicated server opens its own console, which the start-up info hides too."""
    si = subprocess.STARTUPINFO(); si.dwFlags |= subprocess.STARTF_USESHOWWINDOW; si.wShowWindow = subprocess.SW_HIDE
    return subprocess.Popen(argv, startupinfo=si, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW, **kw)


class World:
    def __init__(self, folder, save, port, bridge, company=3):
        self.dir, self.save, self.port, self.bridge, self.company = Path(folder).resolve(), Path(save).resolve(), port, bridge, company
        self.data, self.procs, self.c = self.dir / 'data', {}, None

    def env(self):
        """Settings for trainbot code that must work on this world."""
        return {'OTTD_SERVER': f'127.0.0.1:{self.port}', 'OTTD_COMPANY': str(self.company), 'OTTD_BRIDGE_PORT': str(self.bridge),
                'BOT_DATA': str(self.data), 'OTTD_SERVER_PASSWORD': '', 'OTTD_IDENTITY_FILE': ''}

    def _client(self):
        from bridge_client import BridgeClient, BridgeError
        env = {**os.environ, 'OTTD_BRIDGE_PORT': str(self.bridge), 'OTTD_BRIDGE_TOKEN': (self.data / 'bridge_token.txt').read_text().strip()}
        for k in ('OTTD_ENV_FILE', 'OTTD_IDENTITY_FILE'): env.pop(k, None)
        with open(self.dir / 'client.log', 'a') as f:
            self.procs['client'] = hidden(
                [str(CLIENT), '-c', str(self.dir / 'client' / 'openttd.cfg'), '-x', '-v', 'null:ticks=0', '-s', 'null', '-m', 'null', '-d', 'net=1',
                 '-n', f'127.0.0.1:{self.port}#{self.company}'], cwd=CLIENT.parent, env=env, stdout=f, stderr=f)
        for _ in range(120):
            try: self.c = BridgeClient(port=self.bridge, token_file=self.data / 'bridge_token.txt', timeout=120); return self.c.status()
            except BridgeError: time.sleep(.5)
        raise RuntimeError('the client did not start')

    def _stop(self, name):
        if self.c and name == 'client': self.c.close(); self.c = None
        p = self.procs.pop(name, None)
        if p: p.kill(); p.wait()

    def start(self):
        for q in (self.port, self.bridge):
            with socket.socket() as s:
                if s.connect_ex(('127.0.0.1', q)) == 0: raise RuntimeError(f'port {q} is in use')
        for d in ('server/scripts', 'client', 'data'): (self.dir / d).mkdir(parents=True, exist_ok=True)
        for f, text in {'server/openttd.cfg': f'[network]\nserver_game_type = local\nserver_port = {self.port}\nserver_admin_port = 0\npause_on_join = false\n'
                                              f'min_active_clients = 0\n[gui]\nautosave_interval = 0\n{VERSION}',
                        'server/private.cfg': f'[network]\nserver_name = rehearsal\nclient_name = host\n{VERSION}',
                        'client/openttd.cfg': f'[gui]\nautosave_interval = 0\n{VERSION}', 'client/private.cfg': f'[network]\nclient_name = trainbot\n{VERSION}'}.items():
            (self.dir / f).write_text(text)
        for f, text in {'data/bridge_token.txt': secrets.token_hex(24), 'client/secrets.cfg': f'[network]\nclient_secret_key = {secrets.token_hex(32)}\n{VERSION}'}.items():
            if not (self.dir / f).exists(): (self.dir / f).write_text(text)
        shutil.copy(self.save, self.dir / 'world.sav')
        self._server(); known = self.dir / 'server' / 'scripts' / 'game_start.scr'
        if not known.exists():  # the first visit only shows the client's public key; the server reads the list of allowed keys when it starts
            self._client()
            while not (key := self.c.status().get('public_key')) or not self.c.status()['in_game']: time.sleep(.5)
            self.stop(); time.sleep(1)
            for f in ('on_dedicated', 'on_server_connect', 'game_start'): known.with_name(f'{f}.scr').write_text(f'authorized_key add company:{self.company} {key}\n')
            self._server()
        self._client(); s = {}
        for _ in range(240):
            s = self.c.status()
            if s.get('in_game') and s['networking'] and s.get('server_address') and s['company'] == self.company - 1 and 'money' in s: return s
            time.sleep(.5)
        self.stop(); raise RuntimeError(f'not in company {self.company}: {s}')

    def _server(self):
        with open(self.dir / 'server.log', 'w') as f:
            self.procs['server'] = hidden([str(SERVER), '-D', f'127.0.0.1:{self.port}', '-c', str(self.dir / 'server' / 'openttd.cfg'), '-x', '-g',
                                                     str(self.dir / 'world.sav'), '-d', 'net=1'], cwd=self.dir / 'server', env={k: v for k, v in os.environ.items() if not k.startswith('OTTD_BRIDGE')}, stdin=subprocess.PIPE, stdout=f, stderr=f)
        for _ in range(120):
            with socket.socket() as s:
                if s.connect_ex(('127.0.0.1', self.port)) == 0: break
            time.sleep(.5)
        time.sleep(1)

    def stop(self):
        for n in ('client', 'server'): self._stop(n)

    def __enter__(self):
        try: self.start()
        except BaseException: self.stop(); raise
        return self

    def __exit__(self, *a): self.stop()
