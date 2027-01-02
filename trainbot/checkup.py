"""Trains that keep breaking down get a check-up at the nearest depot, without waiting until their orders lead them past one.

A train passes the depot in its orders once a round. On a busy track a round takes ever longer, so the reliability falls, more trains break down and every one of them
stops all trains behind it: one main line ended with reliabilities of 0 to 20 percent and ratings below 35 percent, with millions in the bank. A check-up breaks that circle.
The train drives on by itself afterwards, see "check_up" in client/autolink.cpp. An older client does not know that command, and then nothing happens.
"""
import json

import config
import lines_base as w

LOW = 35       # percent of reliability below which a train that has broken down since its last check-up goes to a depot now
EVERY = 10     # days between two looks
AGAIN = 60     # days before the same train is sent again
SHARE = 6      # of so many trains of a line one goes at a time, so that the track before the depot stays free
STATE = config.DATA / 'checkup.json'


def load(): return json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {}
def save(m): tmp = STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(m), encoding='utf-8'); tmp.replace(STATE)


def worn(v):
    """Whether this train needs a check-up now and can go: it drives, and nobody has sent it to a depot."""
    return v['reliability'] < LOW and v['breakdowns'] > 0 and not (v['stopped'] or v['crashed'] or v['in_depot'] or v['to_depot'] or v['loading'] or v['lost'])


def choose(trains, sent, day):
    """The worst trains, a few of each line."""
    out = []
    for stops in {tuple(v['stops']) for v in trains}:
        mine = [v for v in trains if tuple(v['stops']) == stops]; under_way = sum(v['to_depot'] for v in mine)
        bad = sorted((v for v in mine if worn(v) and day - sent.get(str(v['id']), -AGAIN) >= AGAIN), key=lambda v: v['reliability'])
        out += bad[:max(0, max(1, len(mine) // SHARE) - under_way)]
    return out


def step(c, state):
    """Send them. True when one went."""
    import routes, strategy
    if config.STOP.exists() or not strategy.renews(state) or not (s := c.status()).get('limits', {}).get('breakdowns') or s.get('paused'): return False
    m = load(); day = strategy.day_of(s)
    if 0 <= day - m.get('looked', -EVERY) < EVERY: return False
    m['looked'] = day; sent = m['sent'] = {k: d for k, d in m.get('sent', {}).items() if 0 <= day - d < AGAIN}; went = []; b = None
    ours = {i for q in state['lines'] if q['state'] == 'running' for i in q.get('stations') or ()}
    for v in choose([v for v in c.vehicles() if v['primary'] and v['stops'] and set(v['stops']) <= ours], sent, day):
        if not c.cmd('check_up', {'vehicle': v['id']}, test=True).get('ok') or not routes.fit(c, v): continue  # no depot on its way, or one from which it cannot go on
        b = b or strategy.crew(c, 0, 0); sent[str(v['id'])] = day
        if b._post({'name': 'check_up', 'args': {'vehicle': v['id']}}).get('ok'): went.append(v)
    save(m)
    if went: w.log(f"check-up: {len(went)} trains that keep breaking down go to the nearest depot, reliability {min(v['reliability'] for v in went)}-{max(v['reliability'] for v in went)}%")
    return bool(went)
