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
import time
import traceback
from dataclasses import dataclass, field

import config
import lines_base as w
from bridge_client import BridgeError
from builder import Halt
from world import GONE, stranded

PROVIDERS = ['mates', 'stations', 'longer', 'renewal', 'move', 'ratings', 'fund']


@dataclass
class Option:
    kind: str; text: str; price: float; gain: float; days: float = 0
    maker: str = ''  # name of the module whose do() builds it
    data: dict = field(default_factory=dict)
    must: bool = False  # goes first, whatever it earns: worn out trains

    @property
    def payback(self): return 0 if self.must else self.price / self.gain + self.days / 365 if self.gain > 0 else float('inf')


_told = set()
_failed = {}  # how often the same mistake came back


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
        if h.status in ('stopped', 'slow'): raise
        if (name, h.reason) not in _told: _told.add((name, h.reason)); w.log(f'{name}: {h.status}, {h.reason}')
    except BridgeError: raise
    except Exception as e:  # a mistake in one module must not stop the company
        where = traceback.extract_tb(e.__traceback__)[-1]; text = f'{type(e).__name__}: {e} ({where.name}, line {where.lineno})'
        n = _failed[name, text] = _failed.get((name, text), 0) + 1
        if str(n).strip('0') == '1': w.log(f'{name} does not work: {text}' + (f' (already {n} times)' if n > 1 else ''))  # the 1st, 10th, 100th time: what lasts must be seen
    return default


def hooks(c, world, state, memory):
    """New sources that can join one of our main lines. Planning one takes seconds, so only the most promising few at a time."""
    import strategy
    m, out, began = module('hook', 'hook_options', 'hook'), [], time.time()
    if not m: return out
    taken = {(q['src'], q['cargo']) for q in state['lines'] if q['state'] not in GONE} - stranded(state['lines'])
    for q in state['lines']:
        f = config.DATA / f"mainline_{q['id']}.json"
        if q['state'] != 'running' or not q['double'] or q.get('hook') or q.get('trouble') or q['id'] in world.renewing or not (q['id'] == state.get('main') or q['id'] in state.get('mains', [])) or not f.exists(): continue
        main = json.loads(f.read_text(encoding='utf-8')); day, asked = strategy.day_of(world.status), memory.setdefault('asked', {})
        kept = memory.setdefault('hooks', {}); open_ = strategy.joining(world, state, main)
        for k in [k for k, (since, _) in kept.items() if k[0] == q['id'] and (k[1] not in open_ or k[1:] in taken or day - since > 90)]: del kept[k]
        out += [o for k, (_, o) in kept.items() if k[0] == q['id']]  # planned at an earlier look
        ids = [i for i in open_ if day - asked.get((q['id'], i), -AGAIN) >= AGAIN and not any(k[:2] == (q['id'], i) for k in kept)][:1 if strategy.flush(world) else ASK]
        if not ids or time.time() - began > 6: continue  # the other main lines get their turn at the next look
        try: found = m.hook_options(c, strategy.fast_only(world, strategy.pace(world, state, q)[0]), main, ids)
        except Halt as h: w.log(f"{q['a']} - {q['b']} takes no other lines now: {h.reason}"); continue
        found = [o for o in found if (o.src['id'], o.cargo) not in taken]  # a farm has more than one cargo, and one of them may have its line
        for i in set(ids) - {o.src['id'] for o in found}: asked[q['id'], i] = day
        new = [Option('hook', f"{o.src['name']} onto the main line {q['a']} - {q['b']}: {o.reason}", o.capital, o.profit, o.offer.first, 'hook', {'option': o}) for o in found]
        kept.update({(q['id'], o.data['option'].src['id'], o.data['option'].cargo): (day, o) for o in new}); out += new
    said = memory.setdefault('alone', set())
    def say(text):
        if (name := text.split(' is not')[0]) not in said: said.add(name); w.log(text)
    own = ask(None, strategy.better_alone, c, world, [o.data['option'] for o in out if not any(q['cargo'] == o.data['option'].cargo and q['dst'] == o.data['option'].dst['id'] and q['double'] for q in state['lines'])], say, default=set())
    return [o for o in out if o.data['option'].src['id'] not in own]


def do(c, option, state):
    m = module(option.maker)
    if option.maker == 'hook' and any((q['src'], q['cargo']) == (option.data['option'].src['id'], option.data['option'].cargo) and q['state'] not in GONE for q in state['lines']) and (option.data['option'].src['id'], option.data['option'].cargo) not in stranded(state['lines']):
        raise Halt('failed', 'this source has a line for this cargo already')
    return m.hook(c, option.data['option'], state) if option.maker == 'hook' else m.do(c, option, state)


def offered(c, world, state, memory, years=4):
    """What every plugged-in module proposes now."""
    out = hooks(c, world, state, memory)
    import strategy
    rich = strategy.swims(world)
    for name in PROVIDERS:
        if name == 'renewal' and not strategy.renews(state) or name == 'longer' and not config.LONGER: continue
        if m := module(name, 'options', 'do'):
            for o in ask(name, 'options', c, state, *([years] if len(inspect.signature(m.options).parameters) > 2 else []), default=()):
                if o.data.get('kind') == 'rail' and o.data['railtype'] != 1 and not rich: continue  # under the wire the old trains run on; monorail and maglev cost half a year of income, which only a company with idle money can miss
                if o.data.get('kind') == 'rail' and not config.ELECTRIC: continue
                o.maker = name; out.append(o)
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
