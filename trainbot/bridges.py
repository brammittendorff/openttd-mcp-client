"""Faster bridges. A bridge keeps the speed of the year it was built in: 80 or 96 km/h from the fifties, also under a train that does 600, and every
train behind it waits. New rails do not change that. The game replaces a bridge in place, the track and the trains on it stay.

step(c, state)  once a game month, with idle money: every own railway bridge becomes the fastest kind that can span it.
The game tells through the bridge what a tile looks like but not which kind of bridge lies there. So the wanted kind is only tested: it is refused when it lies there already.
"""
import json
import time

import builder
import config
import lines_base as w
import planner
import strategy
from builder import Halt
from planner import DX, DY
from world import World

STATE = config.DATA / 'bridges.json'
ATONCE = 40      # bridges in one round: the rest of the work goes on in between
AGAIN = 720      # days before a refused one is tried again
SLOW = 20        # seconds the server gets to carry out one


def load(): return {'looked': None, 'known': {}} | (json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {})
def save(m): STATE.write_text(json.dumps(m), encoding='utf-8')


def ours(grid, me):
    """Own railway bridges: (one head, the other head, tiles in between), each once."""
    kind, m5, out = grid['type'] >> 4, grid['m5'], []; h, width = kind.shape
    for y, x in zip(*((kind == builder.TILE_BRIDGE) & (m5 & 0x8C == 0x80) & (grid['m1'] & 31 == me)).nonzero()):
        d = int(m5[y, x]) & 3; dx, dy = int(DX[d]), int(DY[d]); i, j, n = int(x) + dx, int(y) + dy, 0
        if dx + dy < 0: continue  # found from its other head
        while 0 <= i < width and 0 <= j < h:
            if kind[j, i] == builder.TILE_BRIDGE and m5[j, i] & 0x8C == 0x80 and m5[j, i] & 3 == (d + 2) % 4: out.append(((int(x), int(y)), (i, j), n)); break
            i += dx; j += dy; n += 1
    return out


def best(span, bridges):
    """The fastest kind for this length; of equal ones the cheapest. bridges: rows [id, speed, shortest, longest, price]."""
    return max((b for b in bridges if b[2] <= span <= b[3]), key=lambda b: (b[1], -b[4]), default=None)


def step(c, state):
    if config.STOP.exists() or (s := c.status()).get('paused'): return False
    memory = load(); now = [s['year'], s['month']]
    if memory['looked'] == now: return False
    world = World(c)
    if not (strategy.swims(world) or strategy.flush(world)): return False
    today, known = strategy.day_of(s), memory['known']; todo = []
    for a, z, span in ours(planner.grid_from_bridge(c._exchange, tuple(s['map'])), s['company']):
        b, old = best(span, world.bridges), known.get(f'{a[0]},{a[1]}')
        if b and not (old and old[0] == b[0] and (old[1] is None or today - old[1] < AGAIN)): todo.append((a, z, b))
    if not todo: memory['looked'] = now; save(memory); return False
    import renewal
    rails = c.call('railtypes', list=[list(a) for a, _, _ in todo])['types']; done = spent = 0; crew = renewal._crew(c, max(0, world.spendable), world.reserve)
    try:
        for (a, z, b), rail in list(zip(todo, rails))[:ATONCE]:
            if not rail: continue
            cmd = {'name': 'bridge', 'args': {'tile': list(a), 'end': list(z), 'bridge': b[0], 'railtype': rail[1]}}; r = crew._post(cmd)
            if r.get('ok'):
                end = time.monotonic() + SLOW  # it lies there when the game would not build it again
                while c.cmd('bridge', cmd['args'], test=True).get('ok'):
                    if time.monotonic() > end: raise Halt('slow', 'the server is slow to replace a bridge; the next look goes on with it')
                    crew._sleep(.05)
                done += 1; known[f'{a[0]},{a[1]}'] = [b[0], None]
            else: known[f'{a[0]},{a[1]}'] = [b[0], None if 'already' in str(r.get('error')).lower() else today]
        if len(todo) <= ATONCE: memory['looked'] = now
    finally:
        save(memory)
        if done: w.log(f'{done} faster bridges for {crew.spent:,}' + (f', {len(todo) - ATONCE} still to look at' if len(todo) > ATONCE else ''))
    return bool(done)
