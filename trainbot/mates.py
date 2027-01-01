"""A farm makes grain and livestock, and the same factory takes both. The second cargo gets trains of its own on the track and at the stations of the first:
nothing is built, so it is the cheapest line there is. Such a line has 'mate': the id of the line whose track it uses; both have 'mates': their trains are told apart by what they carry."""
import json

import config
import economy
import lines_base as w
import options as choices
import strategy
from builder import Halt
from world import World, both_goods, is_town

MOST = 3  # trains to begin with; more follow as for every line


def path(q): return config.DATA / f"line_{q['id']}.json"
def read(q): return json.loads(path(q).read_text(encoding='utf-8'))


def sync(world, state):
    """The track of a pair belongs to its first line. What changes there, such as longer platforms, counts for the other one, and so does the room that is left on the track."""
    lines = {q['id']: q for q in state['lines']}
    for q in state['lines']:
        o = lines.get(q.get('mate'))
        if not o or q['state'] != 'running' or not path(o).exists(): continue
        new = _share(read(o))
        if not path(q).exists() or read(q) != new: path(q).write_text(json.dumps(new), encoding='utf-8')
        q['double'] = o['double']
        if 'room' in o: q['room'] = len(strategy.trains_of(world, q)) + max(0, o['room'] - len(strategy.trains_of(world, o)))


def _share(plan): return {k: v for k, v in plan.items() if k != 'supply'} | {'steps': []}


def options(c, state):
    world = World(c); sync(world, state); here = world.places(); out = []
    for q, cargo in both_goods(state['lines'], world.industries):
        i, j = here.get(q['src']), here.get(q['dst']); mine = strategy.trains_of(world, q)
        if q['state'] != 'running' or not q['double'] or q.get('trouble') or q.get('settle') or q.get('adding') or q['id'] in world.renewing or not i or not j or not mine or not path(q).exists(): continue
        room = min(MOST, world.slots, q.get('room', 99) - len(mine)); made = next(n for g, n, _ in i['produces'] if g == cargo)
        if room < 1 or strategy.stuck(world, q): continue
        plan = read(q); far = plan['stats']['distance']; least, _ = strategy.pace(world, state, q)
        good = [o for o in economy.offers(strategy.fast_only(world, least), plan['railtype'], cargo, made, far, far * 1.15, lambda double: 0, strategy.fits(q, plan, state), room, bonus=strategy.beyond(world, cargo, i, j, made)) if o.double and o.need <= world.spendable and o.net > 0]
        if not good: continue
        o = max(good, key=lambda o: o.worth); name = world.cargos[cargo]['name']
        out.append(choices.Option('mates', f"{name} of {q['a']} on the track it has to {q['b']}: {o.trains} {o.engine['name']} with {o.wagons} {o.wagon['name']}", o.capital, o.net, o.first, data={'line': q['id'], 'cargo': cargo, 'offer': o}))
    return out


def do(c, option, state):
    world = World(c); q = next(q for q in state['lines'] if q['id'] == option.data['line']); cargo, o = option.data['cargo'], option.data['offer']
    if not any(p is q and g == cargo for p, g in both_goods(state['lines'], world.industries)): raise Halt('failed', 'this cargo has a line already')
    n = max(p['id'] for p in state['lines']) + 1; q['mates'] = True
    new = {k: q[k] for k in ('src', 'dst', 'a', 'b', 'stations', 'double', 'main') if k in q} | {'id': n, 'mate': q['id'], 'mates': True, 'state': 'running', 'cargo': cargo, 'trains': 0, 'train': {'engine': o.engine['id'], 'wagon': o.wagon['id'], 'wagons': o.wagons},
           'train_cost': o.train_cost, 'track_cost': 5_000, 'capital': round(o.capital), 'expected': round(o.net), 'before': [], 'started': [world.status['year'], world.status['month']]}
    (config.DATA / f'line_{n}.json').write_text(json.dumps(_share(read(q))), encoding='utf-8'); state['lines'].append(new); strategy.save(state)
    w.log(f"{q['a']} sends its {world.cargos[cargo]['name']} along the same track and from the same station.")
    strategy.add_trains(c, choices.Option('trains', option.text, option.price, option.gain, option.days, data={'line': n, 'offer': o}), state)
