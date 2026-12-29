"""The things a company can put its money in, compared on one scale. Other modules plug in here.

A module in PROVIDERS offers investments:
  options(c, state) -> list of Option       reads only; price and gain (profit a year) in pounds, days until the money starts to come in
  do(c, option, state)                      builds it, keeps play.json up to date, raises builder.Halt when it could not
jams.step(c, state) -> ids of lines that must not get more trains; it may also clear a jam.
renewal.step(c, state) -> True when it changed something.
A module that is not there yet is skipped.
"""
import importlib
from dataclasses import dataclass, field

import lines_base as w

PROVIDERS = ['hook', 'stations']


@dataclass
class Option:
    kind: str; text: str; price: float; gain: float; days: float = 0
    maker: str = ''  # name of the module whose do() builds it
    data: dict = field(default_factory=dict)

    @property
    def payback(self): return self.price / self.gain + self.days / 365 if self.gain > 0 else float('inf')


_told = set()


def module(name, *needs):
    """A plugged-in module, or None when it is missing or has another shape."""
    try: m = importlib.import_module(name)
    except ImportError as e:
        if e.name != name and name not in _told: _told.add(name); w.log(f'{name} cannot be used: {e}')
        return None
    return m if all(hasattr(m, n) for n in needs) else None


def offered(c, state):
    """What every plugged-in module proposes now."""
    out = []
    for name in PROVIDERS:
        if m := module(name, 'options', 'do'):
            for o in m.options(c, state): o.maker = name; out.append(o)
    return out


def rank(found, money, daily, longest=90):
    """(option to take now, option worth saving for, days to save). Fastest payback first; saving only when it wins including the wait."""
    now = min((o for o in found if o.price <= money), key=lambda o: o.payback, default=None)
    later, wait = None, 0
    for o in found:
        days = (o.price - money) / daily if daily > 0 else float('inf')
        if 0 < days <= longest and o.payback + days / 365 < min((x.payback for x in (now, later) if x), default=float('inf')): later, wait = o, days
    return now, later, wait
