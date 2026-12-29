"""Plays a company from the state the world is in: assess, choose the line that pays best for the money there is, borrow, build, watch.

  bot.py play                  assessment and choice in plain words; changes nothing
  bot.py play --build          a new company first takes the maximum loan; then it builds the lines that earn most together for that money,
                               keeps watching, and repays once the income is steady
  bot.py play --build --once   the same, but stop when the trains run

data/play.json keeps what was decided, so an interrupted build is finished instead of started again. data/STOP halts everything.
"""
import json, math, time
import numpy as np
import builder, config, economy, lines, link, planner
import lines_base as w
from builder import Halt
from world import World

GOOD = .15        # a first coal line should earn at least this part of its price every year, otherwise other freight may win
STATE = config.DATA / 'play.json'


# -- choosing ---------------------------------------------------------------
def industry_sites(c, grid, free, kind, there, toward, length, cargo, load, tries=60, keep=6):
    """Station sites that reach an industry, on the side of the other end. load: must it produce the cargo here, or accept it?"""
    x, y, iw, ih = *there['tile'], there['w'], there['h']; W = np.zeros(kind.shape, np.int64)
    W[y:y + ih, x:x + iw] = kind[y:y + ih, x:x + iw] == 8
    middle = (x + iw // 2, y + ih // 2); old = planner.WEIGHT, planner.CATCHMENT
    planner.WEIGHT, planner.CATCHMENT = W, 4
    try: found = planner.find_sites(grid, free, kind, middle, length, toward, max(iw, ih) + length + 10, tries)
    finally: planner.WEIGHT, planner.CATCHMENT = old
    if not found: return []
    rect = lambda s: [*np.min([s.at(u, v) for u in range(length) for v in (0, 1)], axis=0).tolist(), *((length, 2) if s.d % 2 == 0 else (2, length))]
    areas = c.call('catchment', list=[rect(s) for s in found])['areas']
    good = [s for s, a in zip(found, areas) if (there['id'] in a['industries'] if load else a['accepts'].get(str(cargo), 0) >= 8)]
    for s in good:  # planner tries the highest first: short way out, in the right direction
        px, py = s.at(length + 7, 0); s.houses = 10_000 - abs(px - toward[0]) - abs(py - toward[1])
    return sorted(good, key=lambda s: -s.houses)[:keep]


def single(plan):
    """The steps for one lane, used in both directions by one train: no second lane, no signals, no depot at the far end."""
    a, b = (w.site_of(s) for s in plan['stations']); n = a.length
    skip = {a.at(u, 0) for u in range(n + 3, n + 7)} | {b.at(u, 1) for u in range(n + 3, n + 7)} | {b.at(n + 4, 2)}
    return [s for s in plan['steps'] if s['line'] != 'back' and s['name'] != 'signal' and not (tuple(s['args']['tile']) in skip and s['line'].startswith('station'))]


def track_price(c, grid, free, railtype):
    """What one piece of plain track costs here, from the game itself."""
    flat = np.argwhere(free & (grid['slope'] == 0) & ((grid['type'] >> 4) == 0))
    for y, x in flat[:: max(1, len(flat) // 20)][:20]:
        r = c.cmd('track', {'tile': [int(x), int(y)], 'railtype': railtype, 'track': 0})
        if r.get('ok') and r['cost'] > 0: return r['cost']
    return 600


class Choice:
    """A priced plan with its best train."""
    def __init__(self, cargo, src, dst, plan, offers):
        if any(o.double and o.score > 0 for o in offers): offers = [o for o in offers if o.double]  # later lines can hook on to a double main line
        self.cargo, self.src, self.dst, self.plan, self.offers, self.offer = cargo, src, dst, plan, economy.ladder(offers), economy.best(offers)
    @property
    def rate(self): return self.offer.net / self.offer.capital


def rough(world, price, railtype, platforms, coal):
    """Every coal route (or every other freight route) with the best offer on estimated costs, best first."""
    out = []
    for cargo, i, j, amount in world.routes():
        if (world.cargos[cargo]['label'] == 'COAL') != coal: continue
        far = abs(i['tile'][0] - j['tile'][0]) + abs(i['tile'][1] - j['tile'][1])
        if not 25 <= far <= 250: continue
        if i['other_stations']: amount *= .5  # shared with somebody else's station
        tiles = far * 1.1; cost = lambda double: price * (tiles * (2.6 if double else 1.35) + 90)
        o = economy.best(o for n in platforms for o in economy.offers(world, railtype, cargo, amount, far, tiles, cost, n))
        if o and o.net > 0: out.append((o.score, cargo, i, j, amount, o))
    return sorted(out, key=lambda r: -r[0])


def detail(c, world, grid, railtype, cargo, i, j, amount, guess, blocked=()):
    """Plan and price one route for real. A text instead of a Choice says why it cannot be built."""
    kind, free, _ = planner.masks(grid, blocked); n = guess.length
    mid = lambda q: (q['tile'][0] + q['w'] // 2, q['tile'][1] + q['h'] // 2)
    sites = [industry_sites(c, grid, free, kind, i, mid(j), n, cargo, True), industry_sites(c, grid, free, kind, j, mid(i), n, cargo, False)]
    for q, found in zip((i, j), sites):
        if not found: return f"no flat free land for a {n}-tile station at {q['name']}"
    old, planner.MAX_SPAN = planner.MAX_SPAN, min(20, max((b[3] for b in world.bridges), default=1))
    try: plan = planner.plan_route(grid, mid(i), mid(j), railtype, n, blocked, (i['name'], j['name']), sites=sites, bridges=world.bridges, speed=guess.engine['speed'])
    except planner.PlanError as e: return str(e)
    finally: planner.MAX_SPAN = old
    plan = json.loads(json.dumps(plan, default=w.plain))
    crew = lines.Pipe(c, 0, company=config.COMPANY, server=config.SERVER, dry_run=True, stop_file=config.STOP)
    crew.use(plan); price = {}
    for double, steps in ((False, single(plan)), (True, plan['steps'])):
        e = crew.estimate(steps)
        if e['failures']: plan['failures'] = e['failures']
        price[double] = math.inf if e['failures'] else e['cost'] * 1.06 + 150 * e['unpriced']
    if price[False] == math.inf: return Choice(cargo, i, j, plan, [])
    s = plan['stats']; tiles = sum(.5 if p[2] != p[3] else p[4] + 2 if p[4] else 1 for p in plan['mainline']['lanes']['out']) + 2 * n + 7
    found = Choice(cargo, i, j, plan, list(economy.offers(world, railtype, cargo, amount, s['distance'], tiles, price.__getitem__, n)))
    return found if found.offer else f"needs about {price[False] + guess.train_cost:,.0f}, more than there is"


def survey(c, world, coal, count, say):
    """Really plan and price the best coal routes (or the best other freight routes)."""
    grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map'])); _, free, _ = planner.masks(grid)
    longest = min(world.limits['train_length'], 7); platforms = sorted({3, 4, 5, longest} & set(range(1, longest + 1))) or [longest]
    known = load()['lines']; served = {(q['src'], q['cargo']) for q in known if q['state'] != 'given up'}; tried = {(q['src'], q['dst'], q['cargo']) for q in known}
    rows = [(r, t) for t in world.railtypes() for r in rough(world, track_price(c, grid, free, t), t, platforms, coal)
            if (r[2]['id'], r[1]) not in served and (r[2]['id'], r[3]['id'], r[1]) not in tried]
    found, closed = [], reserved()
    for r, t in sorted(rows, key=lambda q: -q[0][0])[:count]:
        _, cargo, i, j, amount, guess = r; blocked = list(closed)
        for _ in range(5):
            d = detail(c, world, grid, t, cargo, i, j, amount, guess, blocked)
            if isinstance(d, str) or d.offer: break
            blocked += [tuple(f['tile']) for f in d.plan.get('failures', [])]
        name = f"  {world.cargos[cargo]['name']}: {i['name']} ({amount:.0f} a month) - {j['name']}"
        if isinstance(d, str) or d.offer is None: say(f"{name}: {d if isinstance(d, str) else d.plan['failures'][0]['error']}"); continue
        say(f"{name}, {d.plan['stats']['distance']} tiles: costs about {d.offer.capital:,.0f}, earns about {d.offer.net:,.0f} a year ({d.rate:.0%}). {d.offer.words()}")
        found.append(d)
    return found


def reserved():
    """Tiles kept free for the second lane of our single-track lines."""
    out = set()
    for q in load()['lines']:
        f = config.DATA / f"mainline_{q['id']}.json"
        if q['state'] == 'given up' or not f.exists(): continue
        main = json.loads(f.read_text(encoding='utf-8'))
        for name, lane in main['lanes'].items():
            if name not in main['built']: out |= {planner.step(p[:2], p[2], k) for p in lane for k in (range(p[4] + 2) if p[4] else (0,))}
    return out


def choose(c, world, say=print, most=3):
    """The lines that together earn most for the money there is, and why. Coal goes first when a good coal line exists."""
    is_coal = lambda d: world.cargos[d.cargo]['label'] == 'COAL'
    say('Coal lines:'); found = survey(c, world, True, 8, say); good = max((d.rate for d in found), default=0)
    say('Other freight lines:'); found += survey(c, world, False, 6, say)
    if not found: return [], 'No freight line can be built with this money.'
    groups = {}
    for d in found: groups.setdefault((d.src['id'], d.cargo), []).append(d)
    rows = [[o for d in g for o in d.offers] for g in groups.values()]; owner = {id(o): d for g in groups.values() for d in g for o in d.offers}
    picks = []
    for _, o in economy.combine(rows, world.spendable, most): d = owner[id(o)]; d.offer = o; picks.append(d)
    picks.sort(key=lambda d: (-is_coal(d), -d.rate))
    if not picks: return [], 'No line would earn enough to be worth its price.'
    if good < GOOD: why = 'There is no coal line that can be built with this money.' if not good else f'The best coal line would earn only {good:.0%} of its price a year.'
    elif is_coal(picks[0]): why = 'Coal first: a mine and a power station lie at a good distance.'
    else: why = 'There is a coal line, but other freight earns clearly more for this money.'
    return picks, why + (f' {len(picks)} lines together earn more than one.' if len(picks) > 1 else ' One line is the best use of this money.')


# -- acting -----------------------------------------------------------------
def load(): return json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {'lines': []}
def save(state):
    tmp = STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(state, indent=1, default=w.plain), encoding='utf-8'); tmp.replace(STATE)


class Crew(lines.Pipe):
    """The normal builder with all its guards, told which train to buy."""
    pick = None
    def choose(self, railtype, length, *_):
        p = self.pick; e = {q['id']: q for q in self.c.engines()}
        if p['engine'] not in e or p['wagon'] not in e: raise Halt('failed', 'the chosen engine or wagon is no longer for sale')
        return {'engine': e[p['engine']], 'pax': e[p['wagon']], 'mail': None, 'max_parts': p['wagons']}
    def wagon_list(self, pick, engine_parts): return [pick['pax']] * pick['max_parts']


def crew(c, budget, reserve):
    return Crew(c, int(budget), company=config.COMPANY, server=config.SERVER, live=True, dry_run=False, reserve=int(reserve),
                log_file=config.DATA / f'build_log_{config.PORT}.jsonl', stop_file=config.STOP)


def bank(b, amount):
    """Borrow (positive) or repay (negative) with the buttons of the finance window, and wait until it is booked."""
    s = b.c.status(); step = s['loan_interval']; want = math.ceil(amount / step) * step if amount > 0 else int(-amount // step * step)
    want = min(want, s['max_loan'] - s['loan'] if amount > 0 else s['loan'])
    if want <= 0: return 0
    r = b._post({'name': 'borrow' if amount > 0 else 'repay', 'args': {'amount': int(want)}})
    if not r.get('ok'): raise Halt('failed', r.get('error'))
    goal = s['loan'] + (want if amount > 0 else -want)
    if not b._wait(lambda: b.c.status()['loan'] == goal): raise Halt('uncertain', 'the bank did not answer')
    w.log('borrowed' if amount > 0 else 'repaid', f'{want:,}, loan now {goal:,}')
    return want


def open_line(world, choice, state):
    """Write the decision down before the first command, so that it can be finished after an interruption."""
    o, n = choice.offer, max((q['id'] for q in state['lines']), default=0) + 1
    main = choice.plan['mainline'] | {'id': n, 'built': [], 'stations': choice.plan['stations']}
    line = {'id': n, 'state': 'building', 'cargo': choice.cargo, 'src': choice.src['id'], 'dst': choice.dst['id'], 'a': choice.src['name'], 'b': choice.dst['name'],
            'double': o.double, 'trains': o.trains, 'train': {'engine': o.engine['id'], 'wagon': o.wagon['id'], 'wagons': o.wagons}, 'train_cost': o.train_cost,
            'capital': round(o.capital), 'expected': round(o.net), 'before': [v['id'] for v in world.trains], 'started': [world.status['year'], world.status['month']]}
    (config.DATA / f'line_{n}.json').write_text(json.dumps(choice.plan), encoding='utf-8')
    (config.DATA / f'mainline_{n}.json').write_text(json.dumps(main), encoding='utf-8')
    state['lines'].append(line); save(state); return line


def build(c, line, state):
    """Build or finish a line: money, track, trains. Everything that is already there is left alone."""
    plan = json.loads((config.DATA / f"line_{line['id']}.json").read_text(encoding='utf-8'))
    steps = plan['steps'] if line['double'] else single(plan)
    world = World(c); b = crew(c, 0, world.reserve); b.use(plan); b.pick = line['train']
    ours = [v for v in world.trains if v['id'] not in line['before']]
    e = b.estimate(steps); todo = e['cost'] * 1.06 + 150 * e['unpriced']
    if e['failures'] and not e['existing']: line['state'] = 'given up'; line['reason'] = e['failures'][0]['error']; save(state)
    if e['failures']: raise Halt('failed', e['failures'][0]['error'], tile=e['failures'][0]['tile'])
    trains = max(0, line['trains'] - sum(not v['stopped'] for v in ours)) * line['train_cost']
    b.budget = int((todo + trains) * 1.25 + 5_000)
    if (short := todo + trains + world.reserve - world.money) > 0:
        if short > world.borrowable: raise Halt('budget', f'{short:,.0f} more is needed than there is, and the bank lends only {world.borrowable:,}')
        bank(b, short)
    r = b.build(dict(plan, steps=steps)); w.log('track', r['status'], 'built', r.get('built'), 'spent', r['spent'], r.get('reason', ''))
    if r['status'] != 'done':
        if r['status'] == 'failed': lines.scrap(b); line['state'] = 'given up'; line['reason'] = r.get('reason'); save(state)
        raise Halt(r['status'], r.get('reason'), tile=r.get('avoid'))
    f = config.DATA / f"mainline_{line['id']}.json"; main = json.loads(f.read_text(encoding='utf-8'))
    main['built'] = ['out', 'back'] if line['double'] else ['out']; f.write_text(json.dumps(main), encoding='utf-8')
    ids = {tuple(s['tile']): s['id'] for s in c.stations()}; a, z = (ids[tuple(s['tile'])] for s in plan['stations'])
    line['stations'] = [a, z]; save(state)
    stops = [{'name': 'order_station', 'args': {'station': a, 'full_load': True}}, {'name': 'order_service', 'args': {'tile': plan['stations'][0]['depot']}},
             {'name': 'order_station', 'args': {'station': z}}]
    ours = [v for v in c.vehicles() if v['primary'] and v['id'] not in line['before'] and v['orders'] == len(stops)]
    for v in ours: b._start(v['id'])
    if (missing := line['trains'] - len(ours)) > 0:
        # A template is copied and not counted as bought, so ask for exactly what is missing.
        t = b.trains(plan, missing, template=ours[0]['id'] if ours else None, stops=stops); w.log('trains', t['status'], t['trains'], t.get('reason', ''))
        if t['status'] != 'done': raise Halt(t['status'], t.get('reason'))
    line.update(state='running', spent=line.get('spent', 0) + b.spent); save(state)


def watch(c, state, last):
    """Report once a game month. Once the income is steady, give the bank back what is not needed."""
    s = c.status(); now = (s['year'], s['month'])
    if now == last: return now
    world = World(c); y, old = world.year(), world.year(1); goods = {q['id']: q['cargo'] for q in world.stations}
    row = {'year': s['year'], 'month': s['month'], 'cash': world.money, 'loan': world.loan, 'trains': len(world.trains), 'income': y['income'],
           'costs': y['costs'], 'built': y['built'], 'result_last_year': old['result'],
           'train_profit': sum(v['profit'] for v in world.trains), 'train_profit_last': sum(v['profit_last'] for v in world.trains)}
    with open(config.DATA / 'history.jsonl', 'a', encoding='utf-8') as f: f.write(json.dumps(row) + '\n')
    waiting = ', '.join(f"{g[1]} waiting at {q['a']} ({g[2]}% rating)" for q in state['lines'] if 'stations' in q for g in goods.get(q['stations'][0], []) if g[0] == q['cargo'])
    w.log(f"{s['month']}-{s['year']}: cash {world.money:,}, loan {world.loan:,}, {len(world.trains)} trains, income {y['income']:,}, costs {y['costs']:,}, "
          f"trains earned {row['train_profit']:,} this year, {row['train_profit_last']:,} last year; {waiting}")
    if world.loan and world.steady and world.money - 2 * world.reserve >= s['loan_interval']: bank(crew(c, 0, world.reserve), 2 * world.reserve - world.money)
    return now


def start(c, act):
    """Assess, then finish an open line or choose and build one. False when there is nothing to watch."""
    state, world, say = load(), World(c), lambda t: print(t, flush=True)
    if act and world.status.get('paused'):
        say('The game is paused; the bot waits until it runs.')
        while c.status().get('paused'):
            if config.STOP.exists(): raise Halt('stopped', 'data/STOP exists')
            time.sleep(1)
    say('\n'.join(world.report()))
    todo = [q for q in state['lines'] if q['state'] == 'building']
    if todo:
        say(f"Unfinished: {todo[0]['a']} - {todo[0]['b']}. " + ('It is finished first.' if act else 'play --build finishes it.'))
        if act: build(c, todo[0], state)
        return act
    if any(q['state'] == 'running' for q in state['lines']): return act
    if world.borrowable: say(f"This company has no steady income yet, so it {'takes' if act else 'would take'} the maximum loan first: {world.most_loan:,} in all.")
    if act and world.borrowable: bank(crew(c, 0, 0), world.borrowable)
    built, tries = 0, 0
    while tries < 5 and built < 3:
        world = World(c); picks, why = choose(c, world, say, 3 - built); say(why)
        if not picks:
            if not built: say('Nothing is built.')
            break
        for d in picks:
            o = d.offer; say(f"Choice: {d.src['name']} - {d.dst['name']}, {o.words()}. Price about {o.capital:,.0f}, profit about {o.net:,.0f} a year.")
        if not act: say('Dry run: nothing was changed. Use play --build to do it.'); return False
        for n, d in enumerate(picks):
            if n:  # the line before it changed the map, so plan this one again
                world = World(c); grid = planner.grid_from_bridge(c._exchange, tuple(world.status['map']))
                amount = next((a for g, i, j, a in world.routes() if g == d.cargo and i['id'] == d.src['id'] and j['id'] == d.dst['id']), 0)
                again = detail(c, world, grid, d.plan['railtype'], d.cargo, d.src, d.dst, amount, d.offer, reserved())
                fits = [o for o in again.offers if o.need <= world.spendable] if not isinstance(again, str) else []
                if not fits: break  # look at everything afresh
                again.offer = max(fits, key=lambda o: o.worth); d = again
            line = open_line(world, d, state)
            try: build(c, line, state); built += 1
            except Halt as h:
                w.log('halted:', h.status, h.reason)
                if line['state'] != 'given up': raise  # part of it stands: the next start finishes it
                break
        tries += 1
    return built > 0


def play(connect, act, once=False, pause=5):
    """connect() gives (client, status). The link is held only while there is work, so other commands can use it in between."""
    if act and config.STOP.exists(): w.log('data/STOP exists: nothing is changed'); return
    def held(fn):
        with link.Lock(config.DATA / 'link.lock', wait=60):
            c, _ = connect()
            with c: return fn(c)
    try:
        if not held(lambda c: start(c, act)) or once: return
    except Halt as h: w.log('halted:', h.status, h.reason, '- run play --build again to go on'); raise SystemExit(1)
    last = None
    while not config.STOP.exists():
        try: last = held(lambda c: watch(c, load(), last))
        except link.Busy: pass  # another command is at work
        except Halt as h: w.log('halted:', h.status, h.reason)
        time.sleep(pause)
    w.log('data/STOP exists: stopped')
