"""Trains that keep breaking down get a check-up at the nearest depot, without waiting until their orders lead them past one.

A train passes the depot in its orders once a round. On a busy track a round takes ever longer, so the reliability falls, more trains break down and every one of them
stops all trains behind it: one main line ended with reliabilities of 0 to 20 percent and ratings below 35 percent, with millions in the bank. A check-up breaks that circle.
The train drives on by itself afterwards, see "check_up" in client/autolink.cpp. An older client does not know that command, and then nothing happens.

The nearest depot of a loaded train often lies behind the plant, and then it may not go. So a line whose trains wear out also gets a second check-up in its orders, after
unloading: at the depot they pass there anyway. The game only leads a train in when it is due, so this costs nothing on a line that flows.
"""
import json
import math

import config
import lines_base as w

LOW = 35       # percent of reliability below which a train that has broken down since its last check-up goes to a depot now
EVERY = 10     # days between two looks
AGAIN = 60     # days before the same train is sent again
SHARE = 6      # of so many trains of a line one goes at a time, so that the track before the depot stays free
NEAR = 60      # a depot after unloading lies within so many tiles
PART = 3       # one in so many trains worn: then the line gets the second check-up
STATE = config.DATA / 'checkup.json'


def load(): return json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {}
def save(m): tmp = STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(m), encoding='utf-8'); tmp.replace(STATE)


def worn(v):
    """Whether this train needs a check-up now and can go: it drives, and nobody has sent it to a depot."""
    return v.get('reliability', 100) < LOW and v['breakdowns'] > 0 and not (v['stopped'] or v['crashed'] or v['in_depot'] or v['to_depot'] or v['loading'] or v['lost'])


def choose(trains, sent, day):
    """The worst trains, a few of each line."""
    out = []
    for stops in {tuple(v['stops']) for v in trains}:
        mine = [v for v in trains if tuple(v['stops']) == stops]; under_way = sum(v['to_depot'] for v in mine)
        bad = sorted((v for v in mine if worn(v) and day - sent.get(str(v['id']), -AGAIN) >= AGAIN), key=lambda v: v['reliability'])
        out += bad[:max(0, max(1, len(mine) // SHARE) - under_way)]
    return out


def wearing(trains):
    """Do so many trains of a line wear out that one check-up a round is not enough?"""
    return sum(v.get('reliability', 100) < LOW for v in trains) >= max(2, math.ceil(len(trains) / PART))


def behind(land, source, plant):
    """The first depot after unloading from which a train can reach its source again, or None."""
    tiles = [t for t, s in land.at.items() if s == plant]; found = land.reach([(x, y, d, 2 * d) for x, y in tiles for d in range(4)])[1]
    return next((t for t, far in sorted(found.items(), key=lambda r: r[1]) if far <= NEAR and source in land.from_depot(t)), None)


def second(c, state, trains):
    """Put a check-up after unloading into the orders of one line whose trains wear out. Returns the line or None."""
    import jams, routes, strategy
    busy = jams.renewing(); land = None
    for q in state['lines']:
        if q['state'] != 'running' or q['id'] in busy or not q.get('double') or isinstance(q['src'], str): continue
        mine = [v for v in trains if v['stops'] == q['stations']]; todo = [v for v in mine if v['orders'] == 3]
        if not todo or not wearing(mine): continue
        land = land or routes.look(c); at = behind(land, *q['stations'])
        if not at: continue
        b = strategy.crew(c, 0, 0); done = 0
        for i in [v['id'] for v in todo]:  # not all trains of a line share their orders
            v = b._vehicle(i)
            if not v or v['orders'] != 3: continue
            if not b._post({'name': 'order_service', 'args': {'vehicle': i, 'position': 3, 'tile': list(at)}}).get('ok') or not b._wait(lambda: (u := b._vehicle(i)) is None or u['orders'] == 4): break
            done += 1
        if done: w.log(f"check-up: the trains of {q['a']} - {q['b']} wear out, so they now also pass the depot at {tuple(at)} after unloading"); return q
    return None


def step(c, state):
    """Send them, and lead a line whose trains wear out past a second depot. True when something changed."""
    import routes, strategy
    if config.STOP.exists() or not strategy.renews(state) or not (s := c.status()).get('limits', {}).get('breakdowns') or s.get('paused'): return False
    m = load(); day = strategy.day_of(s)
    if 0 <= day - m.get('looked', -EVERY) < EVERY: return False
    m['looked'] = day; sent = m['sent'] = {k: d for k, d in m.get('sent', {}).items() if 0 <= day - d < AGAIN}; went = []; b = None
    ours = {i for q in state['lines'] if q['state'] == 'running' for i in q.get('stations') or ()}
    trains = [v for v in c.vehicles() if v['primary'] and v['stops'] and set(v['stops']) <= ours]; line = second(c, state, trains)
    for v in choose(trains, sent, day):
        if not c.cmd('check_up', {'vehicle': v['id']}, test=True).get('ok') or not routes.fit(c, v): continue  # no depot on its way, or one from which it cannot go on
        b = b or strategy.crew(c, 0, 0); sent[str(v['id'])] = day
        if b._post({'name': 'check_up', 'args': {'vehicle': v['id']}}).get('ok'): went.append(v)
    save(m)
    if went: w.log(f"check-up: {len(went)} trains that keep breaking down go to the nearest depot, reliability {min(v['reliability'] for v in went)}-{max(v['reliability'] for v in went)}%")
    return bool(went or line)
