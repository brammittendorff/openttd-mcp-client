"""Signals every two tiles along a whole line, once there is money for it.

A lane takes as many trains as its longest stretch without a signal allows. A new line gets a signal for every train length, which is cheap and enough
for its first trains; close signals let the next trains follow sooner. The community advises every second tile, see
https://wiki.openttd.org/en/Community/Railway%20Designs. A signal belongs before a junction and never closely behind one: a train that waits there
would stand on the junction. stations.close_signals() leaves a whole train length free there, and where a branch may still come.

Bridges and tunnels cannot have signals. Long stretches of them are written in the log.
"""
import json
import time

import config, stations
import lines_base as w
from builder import Halt

FILE = config.DATA / 'signals.json'
AGAIN = 180    # days before a line is looked at again: branches come and corners are laid anew
SHARE = .02    # part of the free money that the signals of one line may cost
PIECE = 40     # signals in one go; the time is checked in between
LONG = 40      # tiles without a signal that are worth a line in the log


def load(): return json.loads(FILE.read_text(encoding='utf-8')) if FILE.exists() else {}


def gap(lane, signals):
    """(tiles, where it ends) of the longest stretch of this lane without a signal. signals: their tiles."""
    worst, n = (0, None), 0
    for x, y, d, e, span in lane:
        n += span + 2 if span else 1 if d == e else .5
        if (x, y) in signals: worst, n = max(worst, (n, (x, y)), key=lambda q: q[0]), 0
    return worst


def step(c, world, state, seconds=40):
    """Fill up the signals of the lines, the one with the most trains first. Returns how many were built."""
    import options, strategy
    began, done, memory, day = time.monotonic(), 0, load(), strategy.day_of(world.status); busy = {*options.ask('move', 'busy', default=()), *world.renewing}
    for q in sorted(state['lines'], key=lambda q: -len(strategy.trains_of(world, q)) if q.get('stations') else 0):
        key, f = str(q['id']), config.DATA / f"line_{q['id']}.json"
        if q['state'] != 'running' or not q.get('double') or q.get('trouble') or q.get('settle') or q['id'] in busy or day - memory.get(key, -10 ** 9) < AGAIN or not f.exists(): continue
        plan = json.loads(f.read_text(encoding='utf-8')); main = config.DATA / f"mainline_{q['id']}.json"
        if 'mainline' not in plan or set(plan['mainline'].get('built', ('out', 'back'))) != {'out', 'back'}: continue
        if main.exists(): plan['mainline'] |= {k: v for k, v in json.loads(main.read_text(encoding='utf-8')).items() if k in ('lanes', 'slots')}
        todo = stations.close_signals(c, plan, 0, whole=True)
        if todo:
            b = strategy.crew(c, SHARE * max(0, world.spendable), world.reserve); cost = b.estimate(todo[:PIECE])['cost'] * len(todo) / len(todo[:PIECE])
            if cost * 1.3 > SHARE * world.spendable: continue  # when there is more money
            b.railtype = plan['railtype']
            for k in range(0, len(todo), PIECE):
                if time.monotonic() - began > seconds: return done  # the rest at the next look: what stands is found on the map
                try: r = b.build({'steps': todo[k:k + PIECE]})
                except Halt as h:
                    if strategy.off(h, c) or h.status == 'slow': raise
                    r = {'status': h.status, 'reason': h.reason}
                if r['status'] != 'done': w.log(f"signals of {q['a']} - {q['b']}: {r['status']}, {r.get('reason')}"); break
                done += len(todo[k:k + PIECE])
            else: w.log(f"{q['a']} - {q['b']}: {len(todo)} more signals, so trains follow each other sooner, for {b.spent:,.0f}")
        memory[key] = day; FILE.write_text(json.dumps(memory), encoding='utf-8')
        for lane in plan['mainline']['lanes'].values():
            rows = c.call('tiles_at', list=[list(p[:2]) for p in lane])['tiles']; n, at = gap(lane, {tuple(p[:2]) for p, r in zip(lane, rows) if r[0] >> 4 == 1 and r[6] >> 6 == 1})
            if n > LONG: w.log(f"{q['a']} - {q['b']}: {n:.0f} tiles without a signal before {at}, because of its bridges and tunnels: one train at a time there")
    return done
