"""Works out where the world is at: year, trains that exist now, money, towns, industries, other companies, server limits.

Read-only. Nothing here assumes an era or a climate: every number comes from the game that is running.
"""
import json

import config


def cheapest(engines): return min((e['cost'] for e in engines if not e['wagon'] and e['cost']), default=10_000)


def reserve_for(status, engines, running, own_trains):
    """Cash that must stay in the company: half a year of fixed costs, at least one cheap engine, growing with wealth."""
    if config.RESERVE is not None: return config.RESERVE
    price = cheapest(engines)
    interest = status.get('loan', 0) * status['limits']['interest'] / 100
    return int(max(price, (running + interest) / 2, status['money'] * .03))


def remember(world):
    """Note once a month what each factory made. It only makes what is brought to it, so one month says nothing about a year."""
    f = config.DATA / 'made.json'; known = json.loads(f.read_text(encoding='utf-8')) if f.exists() else {}
    for i in world.industries:
        if not i.get('turns'): continue
        for cargo, made, _ in i['produces']: k = f"{i['id']} {cargo}"; known[k] = [*known.get(k, []), made][-12:]
    f.write_text(json.dumps(known), encoding='utf-8')


def usual(industry, cargo):
    """What a factory made a month over the last year. It stands still in months in which nothing is brought, which is no reason for alarm."""
    f = config.DATA / 'made.json'; known = json.loads(f.read_text(encoding='utf-8')) if f.exists() and industry.get('turns') else {}
    rows = known.get(f"{industry['id']} {cargo}", []); return sum(rows) / len(rows) if rows else 0


def is_town(place): return isinstance(place['id'], str)


GONE = 'given up', 'moved'  # states of a line that serves nothing any more. A moved line has a successor, and only that one counts: when it ends, the source is free again


def runs(v, q):
    """Is this a train of that line? By its stations, and where two cargoes of one source share them by what it carries."""
    if v['stops'] != q.get('stations'): return False
    carry = max((u for u in v.get('units') or () if u[2]), key=lambda u: u[2], default=None)
    return not q.get('mates') or carry is None or carry[1] == q['cargo']


def both_goods(lines, industries):
    """(line, cargo): what a source makes besides and its destination takes too, as grain and livestock, while nobody has it yet."""
    here = {i['id']: i for i in industries}; taken = {(q['src'], q['cargo']) for q in lines if q['state'] not in GONE}; out = []
    for q in lines:
        i, j = here.get(q['src']), here.get(q['dst'])
        if not i or not j or q['state'] not in ('running', 'building') or q.get('mate') or q.get('trouble') or q.get('loops') or q.get('no_double') or i.get('turns') or i['platform']: continue
        for g, made, _ in i['produces']:
            if made and g in j['accepts'] and (q['src'], g) not in taken: taken.add((q['src'], g)); out.append((q, g))
    return out


def stranded(lines):
    """(source, cargo) of lines whose destination takes nothing any more and that no other line of ours serves: those need a new one.
    empty: a line that has had no trains for a year. It carries nothing, so it must not keep another one away."""
    dead = lambda q: bool(q.get('empty') or q.get('trouble') and q.get('refused')); live = {(q['src'], q['cargo']) for q in lines if q['state'] not in GONE and not dead(q)}
    return {(q['src'], q['cargo']) for q in lines if q['state'] == 'running' and dead(q)} - live


SPARE = 3  # trains fewer than the server allows, on one that allows many


class World:
    """One look at the game. Take a new one before every decision."""

    def __init__(self, c):
        s = self.status = c.status()
        self.engines, self.trains, self.stations = c.engines(), [v for v in c.vehicles() if v['primary']], c.stations()
        self.cargos = {q['id']: q for q in c.call('cargos')['cargos']}
        self.industries, self.towns = c.call('industries')['industries'], c.call('towns')['towns']
        self.bridges = c.call('bridges')['bridges']
        r = c.call('companies'); self.companies, self.years, self.delivered = r['companies'], r['years'], r.get('delivered')
        self.limits, self.money, self.loan = s['limits'], s['money'], s['loan']
        # What the houses in the middle of each town take: enough of them must stand together before a station there accepts a cargo.
        middle = [[max(1, x - 1), max(1, y - 1), 3, 3] for x, y in (t['tile'] for t in self.towns)]
        areas = [a for k in range(0, len(middle), 256) for a in c.call('catchment', list=middle[k:k + 256])['areas']]  # the bridge takes 256 at a time
        self.town_takes = {t['id']: {int(g) for g, n in a['accepts'].items() if n >= 8} for t, a in zip(self.towns, areas) if 'id' in t}
        f = config.DATA / 'renewal.json'; jobs = json.loads(f.read_text(encoding='utf-8')).get('jobs', []) if f.exists() else []
        self.renewing = {i for j in jobs for i in j['lines']}; self.wishes = {int(i): t for j in jobs for i, t in j.get('todo', {}).items()}  # what their trains become
        self.converting = {i for j in jobs if j.get('kind') == 'rail' and j.get('stage') != 'engines' for i in j['lines']}  # all their trains wait in a depot for other rails
        self.midway = {i for j in jobs if s['tick'] - j.get('from', 0) < 365 * 74 for i in j['lines']}  # so new that their trains are still being changed or counted
        self.held = sum(max(0, j['price'] - j['spent']) for j in jobs)  # money that open renewals still need
        self.reserve = reserve_for(s, self.engines, sum(v['running'] for v in self.trains), len(self.trains))

    @property
    def most_loan(self):
        """The largest loan the bot takes: what the server allows, but never the endless loan some servers have."""
        return min(self.status['max_loan'], 500 * cheapest(self.engines))

    @property
    def steady(self):
        """Has the company built up income of its own? Then it lives from that and borrows no more."""
        return self.year(1)['result'] >= .2 * self.most_loan > 0 or self.money - self.loan >= self.most_loan

    @property
    def borrowable(self): return 0 if self.steady else max(0, self.most_loan - self.loan)

    limit = None  # a function of the world: the years in which something must earn its price back while money lies idle, or None

    @property
    def scarce(self):
        """What a pound could earn elsewhere in a year: much while the company has little, little once cash piles up."""
        value = min(.5, max(.15, .5 * self.most_loan / max(self.spendable, 1))); years = self.limit(self) if self.limit else None
        return min(value, 1 / years) if years else value

    ahead = 0  # money that will be there soon and may be planned with, but not spent yet

    @property
    def spendable(self):
        """What may be invested now, loan included, without touching the reserve."""
        free = max(0, self.money + self.borrowable - self.reserve - self.held)
        return min(free, config.BUDGET) if config.BUDGET is not None else free

    def railtypes(self):
        """Rail types we may build that have an engine to run on them."""
        have = {t for t in range(64) if self.status['railtypes'] >> t & 1 and self.locomotives(t)}
        return sorted(have & {config.RAILTYPE} if config.RAILTYPE is not None else have)

    def locomotives(self, railtype):
        return [e for e in self.engines if not e['wagon'] and e['power'] and e['speed'] and e['railtypes'] >> railtype & 1]

    def wagon(self, railtype, cargo):
        """The largest, then lightest wagon for a cargo, or None. Wagons that must be refitted count too."""
        w = [e for e in self.engines if e['wagon'] and e['capacity'] and e['railtypes'] >> railtype & 1 and (e['cargo'] == cargo or e['refit'] >> cargo & 1)]
        return max(w, key=lambda e: (e['cargo'] == cargo, e['capacity'] / e['length'], -e['weight']), default=None)

    def places(self):
        """Every industry and town a line can serve, by the id used in play.json (a town's has a t in front). Made once: a large map has thousands."""
        if (kept := self.__dict__.get('_places')) and kept[0] is self.industries and kept[1] is self.towns: return dict(kept[2])
        towns = {f"t{t['id']}": {'id': f"t{t['id']}", 'name': t['name'], 'tile': t['tile'], 'w': 1, 'h': 1, 'population': t['population'], 'other_stations': 0, 'own_stations': 0,
                                 'produces': t.get('supply', []), 'accepts': sorted(self.town_takes.get(t['id'], ()))} for t in self.towns if 'id' in t}
        out = {i['id']: i for i in self.industries} | towns; self._places = self.industries, self.towns, out; return dict(out)

    def usual(self, industry, cargo): return usual(industry, cargo)

    def town_routes(self, served, most=12):
        """(cargo, town, town, amount a month at each end that nobody carries yet), between the largest towns with room for one more line.

        served: (place, cargo) of every line we have. Half a town is a first guess of what a station reaches.
        """
        towns = [p for p in self.places().values() if is_town(p)]
        for cargo in sorted({q[0] for t in towns for q in t['produces']}):
            left = {t['id']: sum(max(0, made - carried) for g, made, carried in t['produces'] if g == cargo) for t in towns}
            big = sorted((t for t in towns if left[t['id']] and t['population'] > (1000 if self.spendable > self.most_loan else 2500) * served.count((t['id'], cargo))), key=lambda t: -left[t['id']])[:most]
            for n, a in enumerate(big):
                for b in big[n + 1:]: yield cargo, a, b, min(left[a['id']], left[b['id']]) * .5

    def routes(self):
        """(cargo, producing industry, accepting industry or town, amount a month that nobody carries yet)."""
        towns = [p for p in self.places().values() if is_town(p)]
        f = config.DATA / 'play.json'; lines = json.loads(f.read_text(encoding='utf-8'))['lines'] if f.exists() else []; lost = stranded(lines)
        kept = {(q['src'], g) for q, g in both_goods(lines, self.industries)}  # these go along on the track that is there, see mates.py
        f = config.DATA / 'made.json'; known = json.loads(f.read_text(encoding='utf-8')) if f.exists() else {}
        for i in self.industries:
            if i['platform']: continue
            for cargo, made, carried in i['produces']:
                if i.get('turns'): made = min(made, sum(known.get(f"{i['id']} {cargo}", [])) / 12)  # months before the first delivery count as nothing
                if (i['id'], cargo) in lost: carried = 0  # its trains only move it to and fro
                if (i['id'], cargo) in kept: continue
                if made <= carried or self.cargos[cargo]['town']: continue
                for j in self.industries:
                    if j is not i and cargo in j['accepts'] and not j['platform']: yield cargo, i, j, made - carried
                for t in towns:
                    if cargo in t['accepts']: yield cargo, i, t, made - carried

    @property
    def slots(self):
        """How many more trains may be bought. The last few the server allows stay free: a new train is bought before the old one is sold."""
        most = self.limits['trains']; return max(0, most - (SPARE if most >= 100 else 0) - len(self.trains))

    def year(self, n=0):
        """Our books of n years ago."""
        y = self.years[n] if n < len(self.years) else {}
        g = lambda *k: sum(y.get(x, 0) for x in k)
        income = g('train_income', 'road_income', 'aircraft_income', 'ship_income')
        cost = -g('train_running', 'road_running', 'aircraft_running', 'ship_running', 'property', 'interest', 'other')
        return {'income': income, 'costs': cost, 'built': -g('construction', 'new_vehicles'), 'result': income - cost}

    def report(self):
        """The assessment in plain words."""
        s, L, name = self.status, self.limits, lambda q: self.cargos[q]['name']
        out = [f"It is {s['day']}-{s['month']}-{s['year']} on a map of {s['map'][0]} x {s['map'][1]} tiles.",
               f"We have {self.money:,} in cash and a loan of {self.loan:,} (at most {s['max_loan']:,}, {L['interest']}% interest). "
               f"{self.reserve:,} stays in reserve, so {self.spendable:,} can be invested, borrowed money included."]
        y, last = self.year(), self.year(1)
        out.append(f"We run {len(self.trains)} trains. Result this year {y['result']:,} (income {y['income']:,}), last year {last['result']:,}.")
        rts = self.railtypes()
        if not rts: out.append('No rail type has an engine for it, so no trains can run yet.')
        for t in rts:
            loco = sorted(self.locomotives(t), key=lambda e: e['speed'])
            out.append(f"Engines for rail type {t}: " + '; '.join(f"{e['name']}, {e['speed']} km/h, {e['power']} hp, costs {e['cost']:,} and {e['running']:,} a year, {e['reliability']}% reliable" for e in loco) + '.')
        big = sorted(self.towns, key=lambda t: -t['population'])
        out.append(f"{len(big)} towns; the largest: " + ', '.join(f"{t['name']} ({t['population']:,})" for t in big[:4]) + '.')
        made = {}
        for i in self.industries:
            for cargo, n, carried in i['produces']:
                if n: m = made.setdefault(cargo, [0, 0, 0]); m[0] += 1; m[1] += n; m[2] += carried
        out.append('Industries make each month: ' + ', '.join(f"{name(q)} {m[1]:,} at {m[0]} places ({m[2] * 100 // m[1]}% carried)" for q, m in sorted(made.items(), key=lambda x: -x[1][1])) + '.')
        near = sum(i['own_stations'] > 0 for i in self.industries); other = sum(i['other_stations'] > 0 for i in self.industries)
        out.append(f"{near} industries have a station of ours, {other} one of somebody else.")
        rivals = [q for q in self.companies if not q['ours']]
        out.append(f"{len(rivals)} other companies" + (f", the largest worth {max(q['value'] for q in rivals):,} with at most {max(q['vehicles'] for q in rivals)} vehicles." if rivals else '.'))
        out.append(f"Server limits: trains up to {L['train_length']} tiles long and {L['trains']} in number, stations spread {L['station_spread']} tiles, breakdowns {['off', 'reduced', 'normal'][min(2, L['breakdowns'])]}.")
        return out


AUTO = {n for n in ('RAILTYPE', 'BUDGET', 'RESERVE') if getattr(config, n) is None}


def fill_settings(c):
    """For the commands that build passenger lines between towns: decide the settings that .env leaves empty, from the state of now."""
    if not AUTO: return
    for n in AUTO: setattr(config, n, None)
    w = World(c)
    if config.RAILTYPE is None:
        afford = lambda t: max((e['speed'] for e in w.locomotives(t) if e['cost'] * 4 <= max(w.spendable, 1)), default=0)
        config.RAILTYPE = max(w.railtypes(), key=afford, default=0)
    if config.RESERVE is None: config.RESERVE = w.reserve
    if config.BUDGET is None: config.BUDGET = max(0, w.money - w.reserve)
