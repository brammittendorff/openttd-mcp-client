"""What a line would earn: cargo payment, travel times, and the best train for the money. Pure computation."""
import math
from dataclasses import dataclass, field

TILES_A_DAY = .036          # per km/h: a train at 100 km/h covers 3.6 tiles a day
HORIZON = 730               # days: money that starts coming in later than this is hardly worth waiting for
TOWN_WAIT = False           # True: between towns every train waits until it is full. Off: ratings.py lets them wait only where people come fast enough
PERIOD = 2.5                # days in one transit period of the cargo payment


def income(cargo, amount, distance, days):
    """The game's payment formula. cargo is a row of the bridge's cargos."""
    p = days / PERIOD; over = max(0, p - cargo['days'][0]); late = max(0, over - cargo['days'][1])
    return amount * distance * max(31, 255 - over - late) * cargo['payment'] / 2 ** 21


def cover(units, made, goal=.75):
    """The part of what a source gives at a good rating that trains can take, which carry so many units a year. made: what it makes a month.
    Everybody who buys, lengthens or sells trains asks this, so that one does not sell what another finds too little."""
    return units / max(1, made * 12 * goal)


def speed_on(engine, tonnes, on_slope, slope):
    """Steady speed in km/h of a train of `tonnes` with `on_slope` tonnes on a ramp of `slope` percent."""
    v = engine['speed']
    for _ in range(30):
        drag = tonnes * (10 + 15 * (512 + v) / 512) + on_slope * slope * 100
        possible = engine['power'] * 746 / max(drag, 1) * 3.6
        if drag > engine['tractive']: return 0
        if possible >= v: return v
        v = (v + possible) / 2
    return v


@dataclass
class Offer:
    """One way to run a line, with what it costs and earns in a year."""
    engine: dict; wagon: dict; wagons: int; trains: int; double: bool; length: int
    capital: float = 0; net: float = 0; carried: float = 0; days: float = 0; train_cost: float = 0; first: float = 0
    score: float = field(default=-math.inf); bonus: float = 0; rate: float = .2

    @property
    def need(self):
        """Money to set aside: the price, and the running costs until well after the first income."""
        return self.capital + .75 * self.trains * self.engine['running']

    @property
    def payback(self):
        """Years until the price has come back."""
        return self.capital / self.net + self.first / 365 if self.net > 0 else math.inf

    @property
    def worth(self):
        """Profit a year, less for a late start and for the money it keeps from other uses."""
        return self.worth_at(self.rate)

    def worth_at(self, rate): return self.net * max(.1, 1 - self.first / HORIZON) - rate * self.capital + self.bonus

    def words(self):
        return (f"{self.trains} x {self.engine['name']} with {self.wagons} {self.wagon['name']}, {'double' if self.double else 'single'} track, "
                f"round trip {self.days:.0f} days, {self.carried:,.0f} a year, first income after about {self.first:.0f} days")


def offers(world, railtype, cargo_id, supply, distance, tiles, line_cost, platform, max_trains=12, both=False, bonus=0, rated=None):
    """All sensible trains for a line. supply: amount a month (at each end when both). line_cost(double): price of track and stations.

    both: between towns, loaded in both directions, without waiting for a full load.
    rated: the station rating when other trains keep it up already, so that one more train is not judged as if it were alone there.
    bonus: extra profit a year that the whole supply makes possible elsewhere, such as the goods a factory makes of it.
    The score weighs profit against the money it ties up: a poor company gets the best return, a rich one the largest profit.
    """
    cargo, wagon = world.cargos[cargo_id], world.wagon(railtype, cargo_id)
    if wagon is None: return
    room, slope, load = platform * 16, world.limits['slope'], wagon['capacity']
    max_trains, rate = min(max_trains, world.slots), world.scarce
    full = wagon['weight'] + load * cargo['weight'] / 16
    money = max(world.spendable + world.ahead, 1)
    for e in world.locomotives(railtype):
        own = e['length'] * (2 if e['dual'] else 1)
        for n in range(1, int((room - own) // wagon['length']) + 1):
            weigh = e['weight'] * (2 if e['dual'] else 1); tonnes = weigh + n * full
            ramp = min(tonnes, weigh + full)  # two vehicles fit on one tile of ramp
            up, flat = speed_on(e, tonnes, ramp, slope), speed_on(e, tonnes, 0, slope)
            if up < min(20, e['speed'] / 3): break
            there = tiles / (TILES_A_DAY * (.85 * flat + .15 * up) * .9); back = tiles / (TILES_A_DAY * e['speed'] * .9)
            if world.limits['breakdowns']: slow = 1 + (100 - e['reliability']) / 400; there *= slow; back *= slow
            if both: back = there
            cap = n * load; stop = 4  # days to load or unload once the cargo is there
            for double in (False, True):
                for k in range(1, (max_trains if double else 1) + 1):
                    trip = there + back + 2 * stop; away = max(0, trip / k - stop)
                    # The station rating falls while no train stands there (measured: about 35% with one train that is away for 90 days).
                    rating = max(.25, .75 - .0045 * away)
                    # Between towns the first months are quiet. When no train waits there, fewer people come (measured: 34 to 52% with one to three trains).
                    if both: rating = max(.25, .68 - .0045 * away) if TOWN_WAIT else max(.15, .5 - .003 * away)
                    if rated: rating = rated
                    fill = cap / max(supply / 30.4 * rating, .01)
                    possible = k * cap * 365 / trip; carried = min(possible, supply * 12 * rating)
                    o = Offer(e, wagon, n, k, double, platform, rate=rate, days=trip, carried=carried, first=(90 if both else fill) + there + stop)
                    if both: carried *= 2; o.carried = carried
                    o.train_cost = e['cost'] + n * wagon['cost']; o.capital = line_cost(double) + k * o.train_cost
                    life = max(5, e['life'] / 365)
                    o.net = income(cargo, carried, distance, there + stop) - k * (e['running'] + n * wagon['running'] + o.train_cost / life) \
                        - o.capital * world.limits['interest'] / 100 - line_cost(double) * .01
                    # What comes after it never counts for more than half of what the line earns itself.
                    o.bonus = min(bonus * min(1, carried / max(supply * 12 * .7, 1)), .5 * max(0, o.net))
                    o.score = o.net * max(.1, 1 - o.first / HORIZON) / (o.capital + money / 4) if o.capital <= money else -math.inf
                    yield o
                    if possible > supply * 12 * .7 * 1.3: break


def best(rows):
    return max((o for o in rows if o.score > -math.inf), key=lambda o: o.score, default=None)


def ladder(rows):
    """The offers worth comparing: each costs more than the one before and also earns more."""
    out = []
    for o in sorted((o for o in rows if o.score > -math.inf and o.net > 0), key=lambda o: (o.need, -o.worth)):
        if not out or o.worth > out[-1].worth: out.append(o)
    return out


def combine(groups, money, most=3, bins=200):
    """The set of offers, at most one per group and `most` in all, that is worth most for the money. Returns [(group, offer)]."""
    unit = max(money, 1) / bins
    table = {(0, 0): (0, ())}  # (money used in units, number of lines) -> (worth, choices)
    for g, rows in enumerate(groups):
        new = dict(table)
        for (used, n), (worth, picked) in table.items():
            if n == most: continue
            for o in rows:
                key = used + math.ceil(o.need / unit), n + 1
                if key[0] <= bins and worth + o.worth > new.get(key, (0, ()))[0]: new[key] = worth + o.worth, picked + ((g, o),)
        table = new
    return list(max(table.values(), key=lambda v: v[0])[1])
