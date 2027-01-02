"""Where a train can go on our own track, read from the live map. Pure reading: it builds and moves nothing.

The game sends a train to the nearest depot it can reach. Since lines share track that may be the depot of another line, and from there
its own next station may be out of reach: the train then drives about for years. So before a train is sent to a depot, and before one
that rests is started, somebody asks here. Like the game, a route does not count on turning round in a station on the way.
"""
import heapq

import config, planner, tracks
from bridge_client import BridgeError
from planner import DX, DY
from tracks import RAIL, STATION, heading, length

KEEP = 3 * 74                # ticks a picture of the map is used again


class Land(tracks.Railway):
    def depot(self, x, y): return self.kind(x, y) == RAIL and self.own(x, y) and int(self.g['m5'][y, x]) >> 6 == 3

    def reach(self, starts, turn=False):
        """({station id: distance}, {depot tile: distance}) from [(x, y, d, heading)]: the train enters tile (x, y) in direction d.
        turn: also what comes after turning round where the track ends, as a train does that has lost its way."""
        heap, seen, stations, depots, n = [(0., i, s, None) for i, s in enumerate(starts)], set(), {}, {}, len(starts)
        heapq.heapify(heap)
        def go(c, a, d, h, p):
            nonlocal n
            heapq.heappush(heap, (c, n, (int(a[0] + DX[d]), int(a[1] + DY[d]), d, h), p)); n += 1
        while heap:
            c, _, q, was = heapq.heappop(heap)
            if q in seen: continue
            seen.add(q); x, y, d, last = q; on = False
            if 0 <= x < self.w and 0 <= y < self.h:
                s = self.at.get((x, y))
                if s is not None and int(self.g['m5'][y, x]) & 1 == d % 2:
                    stations.setdefault(s, c); go(c + 1, (x, y), d, 2 * d, {'tile': (x, y), 'd': d, 'e': d}); on = True
                elif self.depot(x, y):
                    if int(self.g['m5'][y, x]) & 3 == (d + 2) % 4: depots.setdefault((x, y), c); continue
                else:
                    for p in self.moves(x, y, d, last): go(c + length(p), p.get('end', p['tile']), p['e'], heading(d, p['e']), p); on = True
            if not on and turn and was: go(c + 1, was['tile'], (was['d'] + 2) % 4, heading((was['e'] + 2) % 4, (was['d'] + 2) % 4), None)
        return stations, depots

    def leaving(self, tile):
        """Start of a train that leaves this depot."""
        x, y = tile; d = int(self.g['m5'][y, x]) & 3; return [(int(x + DX[d]), int(y + DY[d]), d, 2 * d)]

    def from_depot(self, tile): return set(self.reach(self.leaving(tile))[0]) if self.depot(*tile) else set()

    def heads(self, tiles):
        """Starts of a train that stands on these tiles, front first. Without a second tile, or in a station, it may leave either way."""
        (x, y), d = tiles[0], None
        if self.depot(x, y): return self.leaving((x, y))
        if self.kind(x, y) == tracks.BRIDGE:
            d = int(self.g['m5'][y, x]) & 3; back = (d + 2) % 4; return [(x, y, d, 2 * d), (int(x + DX[back]), int(y + DY[back]), back, 2 * back)]
        if len(tiles) > 1 and (x, y) not in self.at: d = next((d for d in range(4) if (tiles[1][0] + DX[d], tiles[1][1] + DY[d]) == (x, y)), None)
        return [(x, y, e, 2 * e) for e in (range(4) if d is None else (d,))]

    def around(self, tile): return set(self.reach(self.heads([tile]), turn=True)[0])

    def nearest_depot(self, tiles):
        found = self.reach(self.heads(tiles))[1]; return min(found, key=found.get) if found else None


_last = {}
def look(c):
    """The map of now. One picture serves everybody who asks in the same days."""
    s = c.status(); key = (config.SERVER, config.COMPANY, config.PORT)
    if _last.get('key') != key or not 0 <= s['tick'] - _last['tick'] < KEEP:
        _last.update(key=key, tick=s['tick'], land=Land(planner.grid_from_bridge(c._exchange, tuple(s['map'])), s['company'], c.stations()))
    return _last['land']


def unload(v):
    """Position of the order to unload. The orders are: load, service, unload, and on lines where trains wear out (checkup.py) service again."""
    return min(v['orders'], 3) - 1


def goals(v):
    """{position in the orders: station}."""
    return {0: v['stops'][0], unload(v): v['stops'][1]} if len(v['stops']) == 2 and v['orders'] > 1 else {}


def after(v):
    """Position of the station a train drives to, also when a check-up comes first."""
    return v['order'] if v['order'] in (0, unload(v)) else unload(v) if v['order'] < unload(v) else 0


def onward(v, ends, wish=None):
    """Position of the order a train should drive to when it can reach these stations: the one it wants, else its other station, else None."""
    g = goals(v); wish = v['order'] if wish is None else wish
    if not g: return wish
    if wish not in g: wish = after({**v, 'order': wish})  # a check-up on the way to the other end
    return next((p for p in sorted(g, key=lambda p: p != wish) if g[p] in ends), None)


def fit(c, v):
    """May this train be sent to a depot now? Not when the nearest one it can reach is a depot from which its next station is out of reach."""
    tiles = [v['tile']]
    try: tiles = c.call('traffic', list=[v['id']])['traffic'][0].get('tiles') or tiles
    except IndexError: pass
    except BridgeError as e:
        if 'unknown op' not in str(e): raise
    land = look(c); depot = land.nearest_depot(tiles); g = goals(v)
    if not depot: return False
    if not g: return True
    want = after(v)
    if v['loading'] and g[want] == v['last_station']: want = next(p for p in g if p != want)  # it is there already: the other end comes next
    return g[want] in land.from_depot(depot)


def wake(c, b, v, wish=None):
    """Start a train that rests in a depot, towards a station that it can reach from there. wish: position of the order it should go to.
    False, and it stays, when there is no way on."""
    p = onward(v, look(c).from_depot(tuple(v['tile'])), wish)
    if p is None: return False
    at_check_up = wish is None and v['order'] not in (0, unload(v)) and p == after(v)  # its own order leads there already
    if p != v['order'] and not at_check_up: b._post({'name': 'skip_to', 'args': {'vehicle': v['id'], 'position': p}})
    b._start(v['id']); return True
