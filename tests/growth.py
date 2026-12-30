"""Measures how fast `bot.py play --build` grows a company, in private worlds on this PC (see private_world.py).

  python tests/growth.py run DIR --commit 9429732 --seed 3003 --years 5 --port 4021 --bridge 48021 [--year 1950] [--map 8] [--set a.b=c] [--add REV:file.py] [--define module.NAME=value]
  python tests/growth.py queue JOBS.json    many runs: {"workers": 3, "jobs": [{"dir": ..., "commit": ..., "seed": ..., ...}]}; finished ones are skipped
  python tests/growth.py compare DIR DIR                  two runs next to each other, per year
  python tests/growth.py lines DIR                        what each line was expected to earn and what it did earn
  python tests/growth.py rebuilt DIR                      lines whose station was rebuilt: a year before and after, lost trains
  python tests/growth.py unpaid DIR                       lines whose trains brought in nothing for 8 months or more
  python tests/growth.py stock DIR                        ratings per source, age, reliability and makes of the trains, per year
  python tests/growth.py stop DIR                         close a world that was left open

run writes DIR/years.jsonl, one line per finished game year, and DIR/months.jsonl. busy_s: seconds the bot was at work (2 seconds are a day);
pause_s: how much of that it was silent for over a second, which is planning. The bot under test comes from the given git commit.

Time: with a test server that reads OTTD_TEST_SPEED_FILE (fast_server.patch) the game runs at its normal speed while the bot works and fast
while the bot only waits for its next look. The bot then has as much real time per game day as on a real server. Give --official with an
unmodified server to run everything at normal speed.
"""
import argparse, io, json, msvcrt, os, re, runpy, shutil, socket, subprocess, sys, tarfile, threading, time
from pathlib import Path

HERE = Path(__file__).resolve(); ROOT = HERE.parent.parent
HIDDEN = {'creationflags': 0x08000000} if os.name == 'nt' else {}
DAY, TICK, FAST = 74, .027, 4000  # ticks in a day; seconds in a tick; speed in percent while the bot sleeps
LOOK = 6                      # seconds of normal time between two looks: about three game days
FULL = 120                    # days with the same load and no new station: such a train does not find its way
RESTARTS = 8                  # how often a bot that ended by itself is started again
OUT = 'years.jsonl'


# -- inside the bot's process ------------------------------------------------
class Recorder:
    """Rides along on the bot's own connection, because the client answers only one. It only reads."""
    def __init__(self, d, until, warp, hurry=None):
        self.d, self.until, self.warp, self.shift, self.busy = d, until, warp, 0.0, False
        self.clock, self.start = time.monotonic, None
        f = d / 'recorder.json'; self.m = json.loads(f.read_text()) if f.exists() else {'year': None, 'sum': {}, 'seen': {}, 'lines': {}, 'last': None}
        self.next = 0; self.link = 0.0; self.nap = 0.0; self.mark = self.clock(); self.gap = 0.0
        self.stretch, self.napped, self.calm = 1.0, 0.0, None
        self.hurry, self.base = hurry, 100  # from which year on the server runs at which speed while the bot works

    def patch(self, bridge_client):
        real, nap, mono, wall, me = bridge_client.BridgeClient._exchange, time.sleep, time.monotonic, time.time, self
        def exchange(c, req):
            a = mono(); pause = a - me.mark; me.gap = max(me.gap, pause)
            if pause > 1: me.add('pauses', 1); me.add('pause_s', pause); me.m['sum']['longest'] = max(me.m['sum'].get('longest', 0), pause)
            r = real(c, req); me.mark = mono(); me.link += me.mark - a
            if not me.busy and 'token' not in req and me.now() >= me.next:
                me.busy = True
                try: me.look(lambda op: real(c, {'op': op}))
                finally: me.busy = False; me.next = me.now() + LOOK; me.mark = mono()
            return r
        def sleep(s):
            a = mono()
            if me.warp and s >= 1 and threading.active_count() == 1:
                me.warp.write_text(str(FAST)); nap(s * 100 / FAST * me.stretch); me.warp.write_text(str(me.base)); me.shift += s - (mono() - a); me.mark = mono(); me.napped += s; me.add('idle_s', s)
            else: nap(s)
            me.nap += s
            if s >= 1: me.snapshot()
        bridge_client.BridgeClient._exchange, time.sleep = exchange, sleep
        time.monotonic, time.time, self.clock = (lambda: mono() + me.shift), (lambda: wall() + me.shift), mono

    def snapshot(self):
        """Keep the world and the notes of the bot as they are now, every January, between two rounds of work. `run --start` goes on from there."""
        if not self.warp or not self.m.get('month') or self.m['month'][1] != 1 or (to := self.d / 'snap' / str(self.m['month'][0])).exists(): return
        name = f'at{to.name}'; sav = self.d / 'server' / 'save' / f'{name}.sav'; (self.d / 'speed.save').write_text(name); end, size = self.clock() + 20, -1
        nap = threading.Event()
        while self.clock() < end:
            nap.wait(.3); new = sav.stat().st_size if sav.exists() else -1
            if new > 0 and new == size: break
            size = new
        else: return
        shutil.copytree(self.d, to, ignore=lambda at, names: [n for n in names if Path(at) == self.d and n in ('server', 'snap', 'code', 'speed', 'link.lock', 'client.pid', 'server.pid', 'run.json') or n.endswith('.log')])
        shutil.copy(sav, to / 'world.sav'); self.mark = self.clock()

    def now(self): return self.clock() + self.shift

    def add(self, k, v): self.m['sum'][k] = self.m['sum'].get(k, 0) + v

    def look(self, ask):
        s = ask('status')
        if not s.get('in_game') or 'money' not in s: return
        V, S = ask('vehicles')['vehicles'], ask('stations')['stations']; m, tick = self.m, s['tick']
        f = self.d / 'play.json'
        try: known = json.loads(f.read_text(encoding='utf-8'))['lines'] if f.exists() else []
        except (OSError, ValueError): known = []
        if m['year'] is not None and s['year'] != m['year']: self.close_year(ask('companies'), s, V, known, ask('engines').get('engines', []))
        if self.warp and self.hurry and s['year'] >= self.hurry[0] and self.base != self.hurry[1]: self.base = self.hurry[1]; self.warp.write_text(str(self.base))
        m['year'] = s['year']; days = max(0, min(400, (tick - m['last']) / DAY)) if m['last'] else 0; m['last'] = tick
        self.pace(tick); T = [v for v in V if v['primary']]; self.add('days', days); self.add('cash', days * s['money']); self.add('unused_loan', days * (s['max_loan'] - s['loan']))
        self.add('train_days', days * len(T)); seen, now = {}, {}
        for v in T:
            i = str(v['id']); old = m['seen'].get(i); since = tick
            what = 'crashed' if v['crashed'] else 'stopped' if v['stopped'] else 'loading' if v['loading'] else 'moving' if v['speed'] else 'waiting'
            self.add(what, days)
            if v['lost']: self.add('lost', days)
            unloaded = max(0, old['load'] - v['load']) if old else 0; self.add('delivered', unloaded)
            if what == 'waiting' and old and old['tile'] == v['tile']:
                since = old['since']
                if tick - since >= 30 * DAY > old['still']: self.add('stalls', 1)
            same = old and v['load'] and not v['loading'] and (old['load'], old['at']) == (v['load'], v['last_station'])
            seen[i] = {'tile': v['tile'], 'load': v['load'], 'since': since, 'still': tick - since, 'at': v['last_station'], 'full': old['full'] if same else tick, 'year': s['year'], 'profit': v['profit']}
            n = self.line_of(v, known); lost, full = bool(v['lost']), tick - seen[i]['full'] >= FULL * DAY
            made = v['profit'] - old['profit'] if old and old['year'] == s['year'] else v['profit'] + (v['profit_last'] - old['profit'] if old else 0)
            t = now.setdefault(str(n), [0, 0, 0]); t[0] += 1; t[1] += lost; t[2] += full
            earned = m.setdefault('earned', {}); earned[str(n)] = earned.get(str(n), 0) + made
            if n is None: continue
            r = m['lines'].setdefault(str(n), {})
            for k, x in (('train_days', days), (what, days), ('delivered', unloaded)): r[k] = r.get(k, 0) + x
        with open(self.d / 'trains.jsonl', 'a') as f:  # to find out afterwards where a line stood still
            f.write(json.dumps([s['year'], s['month'], s['day'], [[v['id'], self.line_of(v, known), *v['tile'], v.get('speed'), v['load'], v['last_station'], int(bool(v['lost'])) + 2 * int(bool(v['loading'])) + 4 * int(bool(v['stopped'])), round(seen[str(v['id'])]['still'] / DAY)] for v in T if str(v['id']) in seen]], separators=(',', ':')) + '\n')
        worst = m.setdefault('worst', [0, 0]); m['worst'] = [max(worst[k], sum(x[k + 1] for x in now.values())) for k in (0, 1)]
        m['seen'] = seen; at = {q['id']: q for q in S}; self.month(ask, s, len(T), known, now); sizes = m.setdefault('sizes', {})
        for q in S:
            k, size = str(q['id']), [q['w'], q['h']]
            if k in sizes and sizes[k] != size:
                with open(self.d / 'rebuilt.jsonl', 'a') as f:
                    f.write(json.dumps({'date': [s['year'], s['month'], s['day']], 'station': q['id'], 'from': sizes[k], 'to': size, 'loads_for': [x['id'] for x in known if x.get('stations') and x['stations'][0] == q['id']],
                                        'unloads_for': [x['id'] for x in known if x.get('stations') and x['stations'][-1] == q['id']]}) + '\n')
            sizes[k] = size
        for q in known:
            if not q.get('stations') or q['stations'][0] not in at or q.get('state') == 'given up': continue
            for g in at[q['stations'][0]]['cargo']:
                if g[0] == q['cargo'] and g[2]:
                    r = m['lines'].setdefault(str(q['id']), {})
                    for k, x in (('rated', days), ('rating', days * g[2]), ('heap', days * g[1])): r[k] = r.get(k, 0) + x
        with open(self.d / 'looks.jsonl', 'a') as f:  # date, tick, cash, loan, trains, lines, longest silence of the bot in seconds
            f.write(json.dumps([s['year'], s['month'], s['day'], tick, s['money'], s['loan'], len(T), sum(q.get('state') == 'running' for q in known), round(self.gap, 1)]) + '\n')
        self.gap = 0.0; self.flush(); (self.d / 'recorder.json').write_text(json.dumps(m))
        if s['year'] >= self.until: (self.d / 'finished').write_text('years'); os._exit(0)

    def month(self, ask, s, trains, known, per_line):
        """One line in months.jsonl at the first look of every month: what was spent since the start, and how long the bot has worked for it."""
        m, now = self.m, [s['year'], s['month']]
        if m.get('month') == now: return
        m['month'] = now; books = ask('companies'); y = books['years']; t = m['sum']; spent = lambda q: -q.get('construction', 0) - q.get('new_vehicles', 0)
        if m.get('books') != s['year']: m['before'] = m.get('before', 0) + (spent(y[1]) if m.get('books') and len(y) > 1 else 0); m['books'] = s['year']
        row = {'date': [*now, s['day']], 'spent': m['before'] + spent(y[0]), 'earned_this_year': y[0].get('train_income', 0) + y[0].get('train_running', 0), 'cash': s['money'], 'loan': s['loan'], 'trains': trains,
               'lines': len(set(per_line) - {'None'}), 'value': next(q['value'] for q in books['companies'] if q['ours']),
               'lost': m['worst'][0], 'full_for_long': m['worst'][1], 'per_line': {k: [m['earned'].get(k, 0), *v] for k, v in per_line.items()},  # earned since the start, trains, lost, full
               'this_year': {'pauses': t.get('pauses', 0), 'pause_s': round(t.get('pause_s', 0)), 'longest': round(t.get('longest', 0), 1), 'busy_s': round(t.get('s_all', 0) - t.get('idle_s', 0))}}
        with open(self.d / 'months.jsonl', 'a') as f: f.write(json.dumps(row, separators=(',', ':')) + '\n')
        m['worst'] = [0, 0]

    def pace(self, tick):
        """The game must pass as many days in a nap as it would at normal speed; and between naps the server must really reach normal speed."""
        n = self.now()
        if self.calm and tick > self.calm[0]:
            passed, due = (tick - self.calm[0]) * TICK, n - self.calm[1]
            if self.napped > .3 * due: self.stretch = min(12, max(.5, self.stretch * min(1.5, max(.67, due / passed)) ** .5))
            elif not self.napped: self.add('work_s', due); self.add('work_ticks_s', passed)
        self.calm, self.napped = (tick, n), 0.0

    @staticmethod
    def line_of(v, known):
        return next((q['id'] for q in known if v['stops'] and set(v['stops']) <= set(q.get('stations', []))), None)

    def flush(self):
        """Where the bot's own time went, in seconds of normal game time."""
        n = self.now(); self.start = self.start if self.start is not None else n
        self.add('s_link', self.link); self.add('s_wait', self.nap); self.add('s_all', n - self.start); self.link = self.nap = 0.0; self.start = n

    @staticmethod
    def stock(T, names):
        """Age in years, reliability in percent and make of these trains. old: past the life the maker gives them."""
        if not T: return {}
        makes = {}
        for v in T: k = names.get(str(v['engine']), str(v['engine'])); makes[k] = makes.get(k, 0) + 1
        return {'age': round(sum(v['age'] for v in T) / len(T) / 365, 1), 'oldest': round(max(v['age'] for v in T) / 365, 1), 'old': sum(v['age'] > v['max_age'] for v in T),
                'reliability': round(sum(v['reliability'] for v in T) / len(T)), 'worst': round(min(v['reliability'] for v in T)), 'makes': makes}

    def close_year(self, books, s, V, known, engines=()):
        names = self.m.setdefault('engines', {}); names.update({str(e['id']): e['name'] for e in engines})  # a make that is no longer sold drops out of the list
        self.flush(); m, t = self.m, self.m['sum']; g = lambda k: t.get(k, 0); days = max(g('days'), 1); old = books['years'][1] if len(books['years']) > 1 else {}
        us = next(q for q in books['companies'] if q['ours']); td = max(g('train_days'), 1); per, rows = {}, {}
        whose = {}
        for v in V:
            if v['primary']: per.setdefault(str(self.line_of(v, known)), []).append(v['profit_last']); whose.setdefault(str(self.line_of(v, known)), []).append(v)
        for n, r in m['lines'].items():
            d, rated = max(r.get('train_days', 0), 1), max(r.get('rated', 0), 1)
            rows[n] = {'profit': sum(per.get(n, [])), 'trains': len(per.get(n, [])), 'delivered': r.get('delivered', 0), 'rating': round(r.get('rating', 0) / rated),
                       'heap': round(r.get('heap', 0) / rated), 'waiting': round(r.get('waiting', 0) / d, 3), 'loading': round(r.get('loading', 0) / d, 3), **self.stock(whose.get(n, []), names)}
        row = {'year': m['year'], 'value': us['value'], 'cash': s['money'], 'loan': s['loan'], 'income': old.get('train_income', 0),
               'result': sum(old.get(k, 0) for k in ('train_income', 'train_running', 'property', 'interest', 'other')), 'track_cost': -old.get('construction', 0), 'train_cost': -old.get('new_vehicles', 0),
               'trains': us['vehicles'], 'rail': us['rail'], 'lines': len(set(per) - {'None'}), 'given_up': sum(q.get('state') == 'given up' for q in known),
               'delivered': g('delivered'), 'idle_cash': round(g('cash') / days), 'unused_loan': round(g('unused_loan') / days)}
        row |= {k: round(g(k) / td, 3) for k in ('waiting', 'loading', 'moving', 'lost', 'crashed', 'stopped')}
        row |= {'speed': round(g('days') * DAY * TICK / max(g('s_all'), 1), 2), 'work_speed': round(g('work_ticks_s') / g('work_s'), 2) if g('work_s') else None, 'stalls': g('stalls'), 'seen_days': round(days), 'busy_s': round(g('s_all') - g('idle_s')), 'pauses': g('pauses'), 'pause_s': round(g('pause_s')), 'longest': round(g('longest'), 1), 's_think': round(g('s_all') - g('s_link') - g('s_wait')), 's_link': round(g('s_link')), 's_wait': round(g('s_wait')), 'per_line': rows}
        row['stock'] = self.stock([v for v in V if v['primary']], names)
        with open(self.d / OUT, 'a') as f: f.write(json.dumps(row, separators=(',', ':')) + '\n')
        m['sum'], m['lines'] = {}, {}


def keep_estimates(d, strategy):
    """Write down the whole estimate of every line; play.json has only part of it."""
    real = getattr(strategy, 'open_line', None)
    if not real: return
    def open_line(world, choice, *k, **kw):
        line = real(world, choice, *k, **kw)
        try:
            import economy
            o, cargo, far = choice.offer, world.cargos[choice.cargo], choice.plan['stats']['distance']
            row = {'line': line['id'], 'cargo': cargo['name'], 'distance': far, 'trains': o.trains, 'engine': o.engine['name'], 'wagons': o.wagons, 'double': o.double, 'platform': o.length,
                   'capital': round(o.capital), 'net': round(o.net), 'carried': round(o.carried), 'round_trip': round(o.days), 'income': round(economy.income(cargo, o.carried, far, o.days * .55)),
                   'running': round(o.trains * (o.engine['running'] + o.wagons * o.wagon['running'])),
                   'made': next((n for i in world.industries if i['id'] == choice.src['id'] for g, n, _ in i['produces'] if g == choice.cargo), None), 'when': [world.status['year'], world.status['month']]}
            with open(d / 'estimates.jsonl', 'a') as f: f.write(json.dumps(row) + '\n')
        except Exception as e: print('estimate not kept:', type(e).__name__, e, flush=True)
        return line
    strategy.open_line = open_line


def keep_refusals(d, strategy):
    """Write down every look for new lines: what there was, what it would earn, and why it was not built."""
    real = strategy.choose
    def choose(c, world, say=print, *k, **kw):
        text = []; found = real(c, world, lambda t: (text.append(t), say(t)), *k, **kw)
        with open(d / 'refused.jsonl', 'a') as f:
            f.write(json.dumps({'when': [world.status['year'], world.status['month'], world.status['day']], 'spendable': world.spendable, 'patience': strategy.patience(world), 'built': [f"{q.src['name']} - {q.dst['name']}" for q in found[0]],
                                'why': found[1], 'unseen': getattr(world, 'unseen', 0), 'looks': [t.strip() for t in text if t.startswith('  ')]}) + '\n')
        return found
    strategy.choose = choose


def bot(a):
    """The bot under test, with the recorder on its connection."""
    sys.path.insert(0, str(a.dir / 'code' / 'trainbot'))
    import bridge_client, strategy
    for x in json.loads((a.dir / 'run.json').read_text()).get('define', []):  # another value for a constant of the bot
        k, v = x.split('=', 1); name, key = k.split('.'); m = __import__(name); getattr(m, key); setattr(m, key, json.loads(v))
    info = json.loads((a.dir / 'run.json').read_text()); hurry = info.get('hurry')
    Recorder(a.dir, a.until, a.dir / 'speed' if a.warp else None, [info['year'] + hurry[0], hurry[1]] if hurry else None).patch(bridge_client); keep_estimates(a.dir, strategy); keep_refusals(a.dir, strategy)
    sys.argv = ['bot.py', 'play', '--build']
    runpy.run_path(str(a.dir / 'code' / 'trainbot' / 'bot.py'), run_name='__main__')


# -- one run -------------------------------------------------------------------
def world(*what): return subprocess.run([sys.executable, str(HERE.parent / 'private_world.py'), *map(str, what)], stdin=subprocess.DEVNULL, **HIDDEN).returncode


def in_use(port):
    """Is somebody listening here? Two OpenTTD servers can share a port, and then a client ends up in the wrong world."""
    with socket.socket() as s: s.settimeout(1); return s.connect_ex(('127.0.0.1', port)) == 0


def close(d, *ports):
    """Stop the world and make sure that it is gone."""
    world('stop', d); end = time.time() + 15
    while any(map(in_use, ports)):
        if time.time() > end: raise SystemExit(f'the world in {d} did not stop')
        time.sleep(.5)


def git(*what): return subprocess.run(['git', '-C', str(ROOT), *what], capture_output=True, check=True, **HIDDEN).stdout


def run(a):
    d = a.dir.resolve(); f = d / 'finished'
    if f.exists(): print('already finished', d); return
    d.parent.mkdir(parents=True, exist_ok=True); lock = open(d.with_name(d.name + '.lock'), 'ab')  # Windows drops the lock when this process ends
    try: lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError: raise SystemExit(f'{d} is being measured by another command')
    if not a.official and Path(a.server_exe or 'openttd.exe').name.lower() != 'openttd.exe': raise SystemExit('the server must be called openttd.exe, or private_world.py cannot stop it')
    if a.client_exe and Path(a.client_exe).name.lower() != 'openttd.exe': raise SystemExit('the client must be called openttd.exe, or private_world.py cannot stop it')
    if d.exists(): world('stop', d); time.sleep(1)
    if used := [n for n in (a.port, a.bridge) if in_use(n)]: raise SystemExit(f'port {used} is in use, nothing was started')
    if d.exists(): shutil.rmtree(d)  # a run that was cut off starts again: its world is gone
    if a.start: shutil.copytree(a.start, d)
    (d / 'code').mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(git('archive', '--format=tar', a.commit, 'trainbot'))) as z: z.extractall(d / 'code', filter='data')
    for x in a.add:  # a file that another branch has and this commit does not have yet
        rev, name = x.split(':', 1); (d / 'code' / 'trainbot' / name).write_bytes(git('show', f'{rev}:trainbot/{name}'))
    info = {'commit': git('rev-parse', '--short', a.commit).decode().strip(), 'seed': a.seed, 'year': a.year, 'map': a.map, 'official': a.official, 'start': a.start and '/'.join(a.start.resolve().parts[-3:]), 'set': a.set, 'add': a.add, 'define': a.define, 'hurry': [int(x) for x in a.hurry.split(':')] if a.hurry else None, 'own_client': bool(a.client_exe)}
    (d / 'run.json').write_text(json.dumps(info)); (d / 'speed').write_text('100')
    if not a.official: os.environ['OTTD_TEST_SPEED_FILE'] = str(d / 'speed')
    exe = a.server_exe or (r'C:\Program Files\OpenTTD\openttd.exe' if a.official else str(ROOT / 'build' / 'warp2' / 'openttd.exe'))
    began, ends = time.time(), []; left = lambda: a.limit * 60 - (time.time() - began)
    try:
        if world('start', d, '--port', a.port, '--bridge', a.bridge, '--seed', a.seed, '--year', a.year, '--map', a.map, '--server-exe', exe, *(['--load', d / 'world.sav', '--company', 1] if a.start else []), '--wait', a.wait, *(['--exe', a.client_exe] if a.client_exe else []), *[x for s in a.set for x in ('--set', s)]):
            raise SystemExit(f'no world in {d}')
        env = {**os.environ, 'BOT_ENV': str(d / 'bot.env'), 'PYTHONIOENCODING': 'utf-8'}; what = [sys.executable, str(HERE), '_bot', str(d), '--until', str((int(a.start.name) if a.start else a.year) + a.years)] + ([] if a.official else ['--warp'])
        while not f.exists():
            with open(d / 'bot.log', 'a', encoding='utf-8') as log: p = subprocess.Popen(what, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **HIDDEN)
            try: p.wait(max(1, left()))
            except subprocess.TimeoutExpired: p.kill(); p.wait(); f.write_text('time limit')
            except BaseException: p.kill(); raise
            if f.exists(): break
            ends.append(p.returncode)
            if len(ends) > RESTARTS: f.write_text('the bot kept ending'); break
            if a.official: time.sleep(60)  # somebody starts it again a month later
            else: (d / 'speed').write_text(str(FAST)); time.sleep(1.5); (d / 'speed').write_text('100')
        info.update(ended=ends, minutes=round((time.time() - began) / 60, 1), how=f.read_text()); (d / 'run.json').write_text(json.dumps(info))
    finally: close(d, a.port, a.bridge)
    print(json.dumps(info), flush=True)


def room():
    """Is there processor time, over a minute, and memory for another world? A starved server or bot gives wrong results."""
    r = subprocess.run(['powershell', '-NoProfile', '-Command', '$n = foreach ($i in 1..12) { (Get-CimInstance Win32_Processor | Measure-Object LoadPercentage -Average).Average; Start-Sleep 4 }; ($n | Measure-Object -Average).Average; '
                        '(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory'], capture_output=True, text=True, **HIDDEN).stdout.split()
    return len(r) == 2 and float(r[0].replace(',', '.')) < 80 and int(r[1]) >= 10 * 2 ** 20


def queue(a):
    """Runs jobs side by side, each on its own port. Jobs may be added to the file while it runs."""
    ports, begun, busy = [*range(4021, 4029)], set(), {}
    try:
        while True:
            plan = json.loads(a.jobs.read_text()); most = min(plan['workers'], 6)
            jobs = [j for j in plan['jobs'] if j['dir'] not in begun and not (Path(j['dir']) / 'finished').exists()]
            busy = {n: p for n, p in busy.items() if p.poll() is None}
            if not jobs and not busy: break
            if jobs and len(busy) < most and room():
                n = next((n for n in ports if n not in busy and not in_use(n) and not in_use(n + 44000)), None)
                if n:
                    j = dict(jobs[0]); begun.add(j['dir']); x = [sys.executable, str(HERE), 'run', j.pop('dir'), '--port', str(n), '--bridge', str(n + 44000)]
                    for k in ('set', 'add', 'define'):
                        for v in j.pop(k, []): x += ['--' + k, v]
                    if j.pop('official', False): x += ['--official']
                    for k, v in j.items(): x += ['--' + k, str(v)]
                    print(time.strftime('%H:%M:%S'), *x[3:], flush=True); busy[n] = subprocess.Popen(x, creationflags=0x08004000); time.sleep(20)  # no window, and below normal priority: the user's own game goes first; starting one costs the most
            time.sleep(5)
    finally:
        for p in busy.values(): p.wait()


# -- reading results -------------------------------------------------------------
def rows(d): return [json.loads(x) for x in (d / OUT).read_text().splitlines()] if (d / OUT).exists() else []


COLUMNS = ('value', 'cash', 'loan', 'result', 'trains', 'rail', 'lines', 'delivered', 'idle_cash', 'waiting', 'lost', 'crashed', 'stalls', 'work_speed', 'busy_s', 'pause_s')


def short(v): return '-' if v is None else f'{v:.0%}' if isinstance(v, float) else f'{v / 1000:,.0f}k' if abs(v) >= 100_000 else f'{v:,}'


def compare(a):
    A, B = ({r['year']: r for r in rows(d)} for d in (a.first, a.second))
    for n, d in (('A', a.first), ('B', a.second)): print(n, (d / 'run.json').read_text())
    print('year ' + ' '.join(f'{c:>15}' for c in COLUMNS))
    for y in sorted(set(A) | set(B)): print(y, ' '.join(f"{short(A.get(y, {}).get(c)):>7}>{short(B.get(y, {}).get(c)):>7}" for c in COLUMNS))


def lines(a):
    """Per line: the estimate, then per year what it got. 'left' is what the cargo that stayed behind would have paid at a 70% rating, before the price of more trains."""
    R = rows(a.dir); f = a.dir / 'estimates.jsonl'; total = {}
    for e in (json.loads(x) for x in f.read_text().splitlines()) if f.exists() else ():
        hope = e['income'] - e['running']; pays = e['income'] / max(e['carried'], 1)
        print(f"line {e['line']} {e['cargo']} {e['distance']} tiles, {e['trains']} x {e['engine']} + {e['wagons']}, {'double' if e['double'] else 'single'}, {e['when'][1]}-{e['when'][0]}, made {e['made']} a month; "
              f"expected: income less running {hope:,}, capital {e['capital']:,}, carried {e['carried']:,}, round trip {e['round_trip']} days")
        for r in R:
            if not (q := r['per_line'].get(str(e['line']))): continue
            left = round(max(0, 8.4 * (e['made'] or 0) - q['delivered']) * pays); whole = r['year'] > e['when'][0]
            print(f"    {r['year']} earned {q['profit']:>8,} ({q['profit'] / max(hope, 1):.0%} of estimate{'' if whole else ', part of a year'}), {q['trains']} trains, delivered {q['delivered']:,}, "
                  f"rating {q['rating']}%, {q['heap']} waiting, trains standing {q['waiting']:.0%}, loading {q['loading']:.0%}, left {left:,}")
            if whole:
                t = total.setdefault((r['year'], 'above 100k' if e['capital'] > 100_000 else 'below 100k'), [0] * 5)
                for k, v in enumerate((1, e['capital'], hope, q['profit'], left)): t[k] += v
    for (year, size), (n, price, hope, got, left) in sorted(total.items()):
        print(f"{year}, {n} lines {size}: price {price:,}, expected {hope:,}, earned {got:,} ({got / max(hope, 1):.0%} of estimate, {got / price:.0%} of price), left {left:,}")


def rebuilt(a):
    """What the lines of a rebuilt station earned in the twelve months before and after it. The log says it, because a station can keep its size."""
    M = [json.loads(x) for x in (a.dir / 'months.jsonl').read_text().splitlines()]; at = lambda d: d[0] * 12 + d[1]
    print('worst month: lost trains', max(m['lost'] for m in M), '- trains full for very long', max(m['full_for_long'] for m in M))
    now, lines = None, json.loads((a.dir / 'play.json').read_text(encoding='utf-8'))['lines']
    for l in (a.dir / 'bot.log').read_text(encoding='utf-8', errors='replace').splitlines():
        if x := re.search(r' (\d+)-(\d{4}): cash', l): now = int(x[2]) * 12 + int(x[1])
        if not (x := re.search(r'^\S+ (.+): (\d+ platforms of \d+ tiles), spent', l)): continue
        print(f'{(now - 1) % 12 + 1}-{(now - 1) // 12} {x[1]}, {x[2]}')
        for q in lines:
            if x[1] not in (q['a'], q['b']): continue
            n = str(q['id']); T = {at(m['date']): m['per_line'][n] for m in M if n in m['per_line']}
            year = lambda u, v: T[v][0] - T[u][0] if u in T and v in T else None
            print(f"  line {n} {'loads' if x[1] == q['a'] else 'unloads'} there: 12 months before {short(year(now - 12, now))}, after {short(year(now + 1, now + 13))}; month by month from 6 before: "
                  + ' '.join(short(year(k, k + 1)) for k in range(now - 6, now + 13)) + f"; trains {T.get(now, '--')[1]} to {T.get(now + 13, '--')[1]}")


def unpaid(a, months=8, least=1500):
    """Lines with trains but without income for a long time: cargo that is no longer accepted, or a station that reaches nothing."""
    M = [json.loads(x) for x in (a.dir / 'months.jsonl').read_text().splitlines()]
    for q in json.loads((a.dir / 'play.json').read_text(encoding='utf-8'))['lines']:
        T = [(m['date'], *m['per_line'][str(q['id'])][:2]) for m in M if str(q['id']) in m['per_line']]; since = 0
        for k in range(1, len(T) + 1):
            if k < len(T) and T[k][1] - T[k - 1][1] <= least and T[k][2]: continue
            if k - 1 - since >= months: print(f"line {q['id']} {q['a']} - {q['b']}: {k - 1 - since} months without income from {T[since][0][1]}-{T[since][0][0]}{' to the end' if k == len(T) else ''}, trains {T[since][2]} to {T[k - 1][2]}")
            since = k


def stock(a):
    """Per year: profit, ratings at the sources, and how old and reliable the trains are. Then every line in the last year."""
    R, names = rows(a.dir), {str(q['id']): f"{q['a']} - {q['b']}" for q in json.loads((a.dir / 'play.json').read_text(encoding='utf-8'))['lines']}
    for r in R:
        rated = sorted(q['rating'] for q in r['per_line'].values() if q['trains'] and q['rating']); t = r.get('stock') or {}
        print(r['year'], f"result {r['result']:,}, value {r['value']:,}, cash {r['cash']:,}, {r['trains']} trains, ratings: middle {rated[len(rated) // 2] if rated else '-'}%, {sum(x < 60 for x in rated)} of {len(rated)} below 60%, {sum(x >= 70 for x in rated)} at 70% or more; "
              f"age {t.get('age')} on average, {t.get('oldest')} at most, {t.get('old')} past their life; reliability {t.get('reliability')}%, lowest {t.get('worst')}%; {t.get('makes')}")
    for n, q in sorted(R[-1]['per_line'].items(), key=lambda x: x[1]['rating']) if R else ():
        if q['trains']: print(f"  {names.get(n, n)}: rating {q['rating']}%, {q['heap']} waiting, {q['trains']} trains, age {q.get('age')} (oldest {q.get('oldest')}), reliability {q.get('reliability')}%, profit {q['profit']:,}, {q.get('makes')}")


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); q = p.add_subparsers(required=True)
    x = q.add_parser('run'); x.set_defaults(fn=run); x.add_argument('dir', type=Path); x.add_argument('--commit', default='HEAD'); x.add_argument('--set', action='append', default=[]); x.add_argument('--add', action='append', default=[]); x.add_argument('--define', action='append', default=[])
    for n, v in (('port', 4021), ('bridge', 48021), ('seed', 1), ('year', 1950), ('years', 5), ('map', 8), ('wait', 6), ('limit', 150)): x.add_argument('--' + n, type=int, default=v)
    x.add_argument('--hurry', help='6:300 runs the server at 300%% while the bot works, from the seventh year on: for runs of decades, in which the growth itself is slowed down')
    x.add_argument('--start', type=Path, help='go on from DIR/snap/YEAR of an earlier run, with the bot of --commit; --years counts from there')
    x.add_argument('--official', action='store_true'); x.add_argument('--server-exe'); x.add_argument('--client-exe', help='the client built from the client/ folder of the measured commit, called openttd.exe')
    x = q.add_parser('queue'); x.set_defaults(fn=queue); x.add_argument('jobs', type=Path)
    x = q.add_parser('compare'); x.set_defaults(fn=compare); x.add_argument('first', type=Path); x.add_argument('second', type=Path)
    x = q.add_parser('lines'); x.set_defaults(fn=lines); x.add_argument('dir', type=Path)
    x = q.add_parser('rebuilt'); x.set_defaults(fn=rebuilt); x.add_argument('dir', type=Path)
    x = q.add_parser('stock'); x.set_defaults(fn=stock); x.add_argument('dir', type=Path)
    x = q.add_parser('unpaid'); x.set_defaults(fn=unpaid); x.add_argument('dir', type=Path)
    x = q.add_parser('stop'); x.set_defaults(fn=lambda a: world('stop', a.dir.resolve())); x.add_argument('dir', type=Path)
    x = q.add_parser('_bot'); x.set_defaults(fn=bot); x.add_argument('dir', type=Path); x.add_argument('--until', type=int, required=True); x.add_argument('--warp', action='store_true')
    a = p.parse_args(); a.fn(a)
