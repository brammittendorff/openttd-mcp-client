"""The things a company can put its money in, compared on one scale. Other modules plug in here.

hook.hook_options(c, world, mainline) and hook.hook(c, option, state) connect new sources to a main line; hook.resume(c, line, state) finishes one.
A module in PROVIDERS offers investments:
  options(c, state) -> list of Option       (or options(c, state, years): what pays back within so many) reads only; price and gain (profit a year) in pounds, days until the money starts to come in
  do(c, option, state)                      builds it, keeps play.json up to date, raises builder.Halt when it could not
jams.step(c, state) -> ids of lines that must not get more trains; it may also clear a jam.
A module that is not there yet is skipped.
"""
import importlib
import inspect
import json
import traceback
from dataclasses import dataclass, field

import config
import lines_base as w
from bridge_client import BridgeError
from builder import Halt

PLATFORMS = 2     # no larger stations until a long run has shown that all trains still find their way through them
PROVIDERS = ['stations']  # not renewal.py: in a long run it left trains standing in depots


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


ASK, AGAIN = 2, 180  # sources planned in one look, and days before a refused one is tried again


def ask(name, function, *args, default=None):
    """Call a plugged-in module. When it cannot do its work that is logged once, and everything else goes on."""
    m = module(name, function) if name else None
    if name and not m: return default
    call = getattr(m, function) if name else function; name = name or function.__name__
    try: return call(*args)
    except Halt as h:
        if h.status == 'stopped': raise
        if (name, h.reason) not in _told: _told.add((name, h.reason)); w.log(f'{name}: {h.status}, {h.reason}')
    except BridgeError: raise
    except Exception as e:  # a mistake in one module must not stop the company
        where = traceback.extract_tb(e.__traceback__)[-1]; text = f'{type(e).__name__}: {e} ({where.name}, line {where.lineno})'
        if (name, text) not in _told: _told.add((name, text)); w.log(f'{name} does not work: {text}')
    return default


def hooks(c, world, state, memory):
    """New sources that can join one of our main lines. Planning one takes seconds, so only the most promising few at a time."""
    import strategy
    m, out = module('hook', 'hook_options', 'hook'), []
    if not m: return out
    for q in state['lines']:
        f = config.DATA / f"mainline_{q['id']}.json"
        if q['state'] != 'running' or not q['double'] or q.get('hook') or q.get('trouble') or not (q['id'] == state.get('main') or q['id'] in state.get('mains', [])) or not f.exists(): continue
        main = json.loads(f.read_text(encoding='utf-8')); day, asked = strategy.day_of(world.status), memory.setdefault('asked', {})
        kept = memory.setdefault('hooks', {}); open_ = strategy.joining(world, state, main)
        for k in [k for k, (since, _) in kept.items() if k[0] == q['id'] and (k[1] not in open_ or day - since > 90)]: del kept[k]
        out += [o for k, (_, o) in kept.items() if k[0] == q['id']]  # planned at an earlier look
        ids = [i for i in open_ if day - asked.get((q['id'], i), -AGAIN) >= AGAIN and (q['id'], i) not in kept][:1 if strategy.flush(world) else ASK]
        if not ids: continue
        try: found = m.hook_options(c, world, main, ids)
        except Halt as h: w.log(f"{q['a']} - {q['b']} takes no other lines now: {h.reason}"); continue
        for i in set(ids) - {o.src['id'] for o in found}: asked[q['id'], i] = day
        new = [Option('hook', f"{o.src['name']} onto the main line {q['a']} - {q['b']}: {o.reason}", o.capital, o.profit, o.offer.first, 'hook', {'option': o}) for o in found]
        kept.update({(q['id'], o.data['option'].src['id']): (day, o) for o in new}); out += new
    return out


def do(c, option, state):
    m = module(option.maker)
    return m.hook(c, option.data['option'], state) if option.maker == 'hook' else m.do(c, option, state)


def sensible(world, state, job):
    """Whether a larger station can help. Trains before a loading station often wait for cargo, not for a platform."""
    if job['after']['platforms'] > PLATFORMS: return False
    if job['which'] == 1: return True
    lines_ = [q for q in state['lines'] if q['state'] == 'running' and q.get('stations', [None])[0] == job['station']]
    sizes = {e['id']: e['capacity'] for e in world.engines}; goods = {s['id']: s['cargo'] for s in world.stations}.get(job['station'], [])
    return any(g[1] >= 2 * sizes.get(q['train']['wagon'], 0) * q['train']['wagons'] for q in lines_ for g in goods if g[0] == q['cargo'])


def offered(c, world, state, memory, years=4):
    """What every plugged-in module proposes now."""
    out = hooks(c, world, state, memory)
    for name in PROVIDERS:
        if m := module(name, 'options', 'do'):
            for o in ask(name, 'options', c, state, *([years] if len(inspect.signature(m.options).parameters) > 2 else []), default=()):
                if o.kind != 'station' or sensible(world, state, o.data['job']): o.maker = name; out.append(o)
    return out


SEPARATE = 1.25   # a separate line must pay back this much faster than a hook-up on a main line: that one makes the main line busier, not the map


def rank(found, money, daily, longest=90):
    """(option to take now, option worth saving for, days to save). Fastest payback first; saving only when it wins including the wait."""
    now = min((o for o in found if o.price * 1.03 + 1_000 <= money), key=lambda o: o.payback, default=None)
    later, wait = None, 0
    for o in found:
        days = (o.price - money) / daily if daily > 0 else float('inf')
        if 0 < days <= longest and o.payback + days / 365 < min((x.payback for x in (now, later) if x), default=float('inf')): later, wait = o, days
    return now, later, wait
