"""Plays a company from the state the world is in: assess, choose the line that pays best for the money there is, borrow, build, watch.

  bot.py play                  assessment and choice in plain words; changes nothing
  bot.py play --build          a new company first takes the maximum loan; then it builds the lines that earn most together for that money,
                               keeps watching and puts every bit of spare cash into extra trains and further lines, coal first.
                               The loan is repaid when nothing worth building is left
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
        self.doubles = [o for o in offers if o.double and o.net > 0]  # also those that cost more than there is now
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


def orders(line, plan):
    """Wait for a full load at the first station, pass the depot for service, unload at the other end."""
    a, z = line['stations']
    return [{'name': 'order_station', 'args': {'station': a, 'full_load': True}}, {'name': 'order_service', 'args': {'tile': plan['stations'][0]['depot']}},
            {'name': 'order_station', 'args': {'station': z}}]


def keep_single(line, reason, state):
    w.log(f"{line['a']} - {line['b']}: no room for the second lane ({reason}), it stays single track")
    line.pop('doubling', None); line.update(state='running', double=False, trains=1, no_double=True); save(state)


def build(c, line, state):
    """Build or finish a line: money, track, trains. Everything that is already there is left alone."""
    plan = json.loads((config.DATA / f"line_{line['id']}.json").read_text(encoding='utf-8'))
    steps = plan['steps'] if line['double'] else single(plan)
    world = World(c); b = crew(c, 0, world.reserve); b.use(plan); b.pick = line['train']
    ours = trains_of(world, line) if 'stations' in line else []
    e = b.estimate(steps); todo = e['cost'] * 1.06 + 150 * e['unpriced']
    if e['failures'] and line.get('doubling'): keep_single(line, e['failures'][0]['error'], state); return
    if e['failures'] and not e['existing']: line['state'] = 'given up'; line['reason'] = e['failures'][0]['error']; save(state)
    if e['failures']: raise Halt('failed', e['failures'][0]['error'], tile=e['failures'][0]['tile'])
    trains = max(0, line['trains'] - sum(not v['stopped'] for v in ours)) * line['train_cost']
    b.budget = int((todo + trains) * 1.25 + 5_000)
    if (short := todo + trains + world.reserve - world.money) > 0:
        if short > world.borrowable: raise Halt('budget', f'{short:,.0f} more is needed than there is, and the bank lends only {world.borrowable:,}')
        bank(b, short)
    r = b.build(dict(plan, steps=steps)); w.log('track', r['status'], 'built', r.get('built'), 'spent', r['spent'], r.get('reason', ''))
    if r['status'] != 'done':
        if r['status'] == 'failed' and line.get('doubling'): lines.scrap(b); keep_single(line, r.get('reason'), state); return
        if r['status'] == 'failed': lines.scrap(b); line['state'] = 'given up'; line['reason'] = r.get('reason'); save(state)
        raise Halt(r['status'], r.get('reason'), tile=r.get('avoid'))
    f = config.DATA / f"mainline_{line['id']}.json"; main = json.loads(f.read_text(encoding='utf-8'))
    main['built'] = ['out', 'back'] if line['double'] else ['out']; f.write_text(json.dumps(main), encoding='utf-8')
    ids = {tuple(s['tile']): s['id'] for s in c.stations()}; a, z = (ids[tuple(s['tile'])] for s in plan['stations'])
    line['stations'] = [a, z]; save(state)
    ours, stops = trains_of(World(c), line), orders(line, plan)
    for v in ours: b._start(v['id'])
    if (missing := line['trains'] - len(ours)) > 0:
        # A template is copied and not counted as bought, so ask for exactly what is missing.
        t = b.trains(plan, missing, template=ours[0]['id'] if ours else None, stops=stops); w.log('trains', t['status'], t['trains'], t.get('reason', ''))
        if t['status'] != 'done': raise Halt(t['status'], t.get('reason'))
    line.pop('doubling', None); line.update(state='running', spent=line.get('spent', 0) + b.spent); save(state)


def watch(c, state, last):
    """Report once a game month, and notice industries that closed or make nothing any more."""
    s = c.status(); now = (s['year'], s['month'])
    if now == last: return now
    world = World(c); y, old = world.year(), world.year(1); goods = {q['id']: q['cargo'] for q in world.stations}
    here = {i['id']: i for i in world.industries}
    for q in state['lines']:
        if q['state'] != 'running': continue
        i, j = here.get(q['src']), here.get(q['dst']); made = next((p[1] for p in i['produces'] if p[0] == q['cargo']), 0) if i else 0
        trouble = f"{q['a']} has closed" if not i or i['name'] != q['a'] else f"{q['b']} has closed" if not j or j['name'] != q['b'] else f"{q['a']} makes nothing any more" if not made else ''
        if trouble != q.get('trouble', ''):
            q['trouble'] = trouble; save(state)
            w.log(f"{q['a']} - {q['b']}: {trouble}. Its trains have no work; nothing is sold without asking you." if trouble else f"{q['a']} - {q['b']} works again.")
    row = {'year': s['year'], 'month': s['month'], 'cash': world.money, 'loan': world.loan, 'trains': len(world.trains), 'income': y['income'],
           'costs': y['costs'], 'built': y['built'], 'result_last_year': old['result'],
           'train_profit': sum(v['profit'] for v in world.trains), 'train_profit_last': sum(v['profit_last'] for v in world.trains)}
    with open(config.DATA / 'history.jsonl', 'a', encoding='utf-8') as f: f.write(json.dumps(row) + '\n')
    waiting = ', '.join(f"{g[1]} waiting at {q['a']} ({g[2]}% rating)" for q in state['lines'] if 'stations' in q for g in goods.get(q['stations'][0], []) if g[0] == q['cargo'])
    w.log(f"{s['month']}-{s['year']}: cash {world.money:,}, loan {world.loan:,}, {len(world.trains)} trains, income {y['income']:,}, costs {y['costs']:,}, "
          f"trains earned {row['train_profit']:,} this year, {row['train_profit_last']:,} last year; {waiting}")
    return now


# -- growing ----------------------------------------------------------------
PAYBACK = 4       # years: what takes longer to earn its price back is not worth building
def day_of(s): return s['year'] * 365 + s['month'] * 30 + s['day']
def trains_of(world, line):
    if any('stops' not in v for v in world.trains): raise Halt('refused', 'the bot client is too old to tell which train runs where: build it again')
    return [v for v in world.trains if v['stops'] == line.get('stations')]


def busy_lines(world, state):
    """Lines where cargo piles up although trains run: (payback in years, line, number of trains to add, price, yearly gain, waiting).

    The price of a single line includes the second lane, which it needs before it can carry more trains.
    """
    out, goods, here = [], {q['id']: q['cargo'] for q in world.stations}, {i['id']: i for i in world.industries}
    kinds = {e['id']: e for e in world.engines}
    for q in state['lines']:
        if q['state'] != 'running' or q.get('trouble') or q.get('no_double') or q['src'] not in here: continue
        e, wagon, mine = kinds.get(q['train']['engine']), kinds.get(q['train']['wagon']), trains_of(world, q)
        if not e or not wagon or not mine: continue
        far = json.loads((config.DATA / f"line_{q['id']}.json").read_text(encoding='utf-8'))['stats']['distance']
        cap = wagon['capacity'] * q['train']['wagons']; trip = 2.4 * far / (economy.TILES_A_DAY * e['speed'] * .85) + 10
        if day_of(world.status) - q.get('added', 0) < trip: continue  # let the last ones make their first round
        waiting = next((g[1] for g in goods.get(q['stations'][0], []) if g[0] == q['cargo']), 0)
        made = next((p[1] for p in here[q['src']]['produces'] if p[0] == q['cargo']), 0)
        room = int(min(12, trip / 5)) - len(mine)  # two platforms at each end
        if waiting < 1.5 * cap or room < 1: continue
        each = cap * 365 / trip; spare = max(0, made * 12 * .75 - len(mine) * each) + waiting
        # The first lane was built with both stations, so its price is a safe guess for the second.
        train = e['cost'] + q['train']['wagons'] * wagon['cost']; track = 0 if q['double'] else max(5_000, q['capital'] - q['trains'] * q['train_cost'])
        n = min(room, max(1, int(spare / each)), 3, int((world.spendable - track) / (train + .75 * e['running'])))
        if n < 1: continue
        price = track + n * train
        gain = economy.income(world.cargos[q['cargo']], min(spare, n * each), far, trip / 2) - n * (e['running'] + train / 15) - track * .03
        if gain > 0 and price / gain < PAYBACK: out.append((price / gain, q, n, price, gain, waiting))
    return sorted(out, key=lambda r: r[0])


def daily(world):
    """What the company has earned a day since the start of last year."""
    days = day_of(world.status) - world.status['year'] * 365 - 30
    return (world.year(0)['result'] + world.year(1)['result']) / (days + (365 if world.year(1)['income'] else 0) or 1)


def worth_waiting(world, d, most=90):
    """The double line that is only a little saving away and earns clearly more than the single line that can be paid now: (offer, days) or None."""
    if d.offer.double or daily(world) <= 0: return None
    best = None
    for o in d.doubles:
        days = (o.need - world.spendable) / daily(world)
        # Compare three years of profit, less the price and what the single line would have earned in the meantime.
        if 0 < days <= most: gain = o.net * (3 - days / 365) - o.capital
        else: continue
        if gain > 1.1 * (3 * d.offer.net - d.offer.capital) and (best is None or gain > best[0]): best = gain, o, days
    return best and best[1:]


def add_trains(c, line, count, state):
    """More trains on a running line, copied from one that is there."""
    world = World(c); plan = json.loads((config.DATA / f"line_{line['id']}.json").read_text(encoding='utf-8'))
    b = crew(c, count * line['train_cost'] * 1.5 + 5_000, world.reserve); b.use(plan); b.pick = line['train']
    line['adding'] = True; save(state)
    t = b.trains(plan, count, template=next((v['id'] for v in trains_of(world, line) if v['engine'] == line['train']['engine']), None),
                 stops=orders(line, plan))
    line['added'] = day_of(world.status); line['trains'] += len(t['trains'])
    if t['status'] == 'done': line['adding'] = False
    save(state); w.log('extra trains', t['status'], t['trains'], t.get('reason', ''))
    if t['status'] != 'done': raise Halt(t['status'], t.get('reason'))


def grow(c, state, memory):
    """Put spare cash to work: finish what is open, then extra trains where cargo waits, then the next line; repay only when nothing is worth building."""
    s = c.status()
    if s.get('paused'): return
    for q in state['lines']:
        if q['state'] == 'building': build(c, q, state); return
        if q.get('adding'):  # interrupted while buying: start what still stands in the depot
            plan = json.loads((config.DATA / f"line_{q['id']}.json").read_text(encoding='utf-8')); b = crew(c, 0, 0)
            for v in trains_of(World(c), q):
                if v['stopped'] and list(v['tile']) == list(plan['stations'][0]['depot']): b._start(v['id'])
            q['adding'] = False; save(state)
    money = s['money'] - s['loan']
    # Look again when there is clearly more money than at the last look that found nothing, or after two months.
    if 'looked' in memory and money < memory['money'] and day_of(s) - memory['looked'] < 60: return
    world = World(c)
    if world.borrowable and not world.steady: bank(crew(c, 0, 0), world.borrowable); world = World(c)
    for payback, q, n, price, gain, waiting in busy_lines(world, state)[:1]:
        w.log(f"{waiting} waiting at {q['a']}: {n} more trains for about {price:,.0f} earn about {gain:,.0f} a year and pay back in {payback:.1f} years.")
        if q['double']: add_trains(c, q, n, state)
        else:
            w.log('It gets its second lane first.')
            q.update(state='building', doubling=True, double=True, trains=q['trains'] + n, added=day_of(world.status)); save(state); build(c, q, state)
        memory.clear(); return
    quiet = []
    if world.spendable >= 3 * w_cheapest(world) and expand(c, True, state, quiet.append, 1, memory): w.log(quiet[-1]); memory.clear(); return
    world = World(c); memory.update(looked=day_of(world.status), money=(world.money - world.loan) + memory.pop('short', max(5_000, .15 * world.spendable)))
    if len(quiet) > 1: w.log('Nothing to build now:', quiet[-2].strip())
    # With this much cash any line could be built, so nothing is worth it: the bank gets its money back.
    if world.loan and world.steady and world.spendable > .5 * world.most_loan: bank(crew(c, 0, world.reserve), world.reserve - world.money)


def w_cheapest(world): return min((e['cost'] for t in world.railtypes() for e in world.locomotives(t)), default=10 ** 12)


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
    return expand(c, act, state, say)


def expand(c, act, state, say, most=3, memory=None):
    """Choose and build up to `most` lines for the money there is. True when something was built."""
    built, tries = 0, 0
    while tries < 5 and built < most:
        world = World(c); picks, why = choose(c, world, say, most - built)
        picks = [d for d in picks if d.offer.net * PAYBACK > d.offer.capital]; say(why if picks else 'No line pays back soon enough.' if why.startswith(('Coal', 'There is a coal')) else why)
        if picks and memory is not None and (later := worth_waiting(world, picks[0])) and day_of(world.status) - memory.setdefault('since', day_of(world.status)) < 120:
            o, days = later; memory['short'] = max(1_000, o.need - world.spendable)
            say(f"{picks[0].src['name']} - {picks[0].dst['name']}: waiting about {days:.0f} days for a double track line that earns {o.net:,.0f} a year instead of {picks[0].offer.net:,.0f}.")
            say(''); break
        if not picks:
            if not built: say('Nothing is built.')
            break
        for d in picks:
            o = d.offer; (say if most > 1 or not act else w.log)(f"Choice: {d.src['name']} - {d.dst['name']}, {o.words()}. Price about {o.capital:,.0f}, profit about {o.net:,.0f} a year.")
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


def play(connect, act, once=False, pause=2):
    """connect() gives (client, status). The link is held only while there is work, so other commands can use it in between."""
    if act and config.STOP.exists(): w.log('data/STOP exists: nothing is changed'); return
    def held(fn):
        with link.Lock(config.DATA / 'link.lock', wait=60):
            c, _ = connect()
            with c: return fn(c)
    try:
        if not held(lambda c: start(c, act)) or once: return
    except Halt as h: w.log('halted:', h.status, h.reason, '- run play --build again to go on'); raise SystemExit(1)
    last, memory, rest = None, {}, pause
    while not config.STOP.exists():
        def look(c):
            nonlocal last
            last = watch(c, load(), last); grow(c, load(), memory)
        try: held(look); rest = pause
        except link.Busy: pass  # another command is at work
        except Halt as h: w.log('halted:', h.status, h.reason); rest = min(300, rest * 2)  # do not hammer on a lasting problem
        until = time.time() + rest
        while time.time() < until and not config.STOP.exists(): time.sleep(min(1, pause))
    w.log('data/STOP exists: stopped')
