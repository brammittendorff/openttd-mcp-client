"""Tests for the larger stations: the track shape, every step of a rebuild, the price, interruptions and the load signal. No real game is contacted."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
from types import SimpleNamespace
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent / "trainbot")]
BOX = tempfile.TemporaryDirectory()
os.environ.update(BOT_ENV=str(Path(BOX.name) / "none"), BOT_DATA=BOX.name, OTTD_SERVER="127.0.0.1:3999", OTTD_COMPANY="3", BOT_RAILTYPE="", BOT_LINE_BUDGET="", BOT_RESERVE="")

import config
import planner
import stations as st
from builder import SIGNAL_BIT, SIGNAL_MASK, Halt
from planner import TRACK
from test_strategy import Island

DIRS = [(-1, 0), (0, 1), (1, 0), (0, -1)]
SIZES = [(3, 2), (7, 2), (7, 4), (7, 8)]


class Yard(Island):
    """The fake island with one line, joined platforms, levelling and removal of track."""

    def __init__(self, exit=0, length=3, at=(80, 80), **kw):
        super().__init__(money=kw.pop("money", 1_000_000), **kw)
        self.info = {"town": "Plant", "tile": list(at), "axis": exit % 2, "platforms": 2, "length": length, "exit": exit, "houses": 1}
        place = self.place = st.Place(self.info)
        self.info.update(depot=list(place.at(4, 2)), depot_dir=(exit + 3) % 4)
        self.st = [{"id": 7, "name": "Plant", "tile": list(at), "w": length if exit % 2 == 0 else 2, "h": 2 if exit % 2 == 0 else length}]
        for t in place.platform_tiles():
            self.row(*t)[:3] = [0x50, 1, 7]
        for s in place.steps(st.THROAT, 0, "station_a") + place.steps([((5, 0), st.B, st.B, 1), ((5, 1), st.F, st.F, 1)], 0, "station_a"):
            self.apply(s["name"], s["args"] | ({"cycles": 0} if s["name"] == "signal" else {}), tuple(s["args"]["tile"]))
            if s["name"] == "signal":
                self.row(*s["args"]["tile"])[4] = SIGNAL_BIT[s["args"]["track"], s["facing"]] << 4
        self.row(*place.at(4, 2))[:7] = [0x10, 1, 0, self.company, 0, 0, 0xC0 | (exit + 3) % 4]
        self.plan = {"railtype": 0, "stats": {"distance": 100}, "stations": [self.info | {"town": "Mine"}, self.info], "steps": [],
                     "mainline": {"train_length": 7, "slots": [], "lanes": {"out": [[*place.at(u, 0), (exit + 2) % 4, (exit + 2) % 4, 0] for u in range(40, 6, -1)], "back": []}}}

    def status(self):
        self.clock = getattr(self, "clock", 0) + 100
        return super().status() | {"tick": self.clock}

    def cmd(self, name, a, test=True):
        t = tuple(a.get("tile", ()))
        if name == "remove_track" and not (self.row(*t)[0] >> 4 == 1 and self.row(*t)[6] >> a["track"] & 1):
            return {"ok": False, "error": "there is no railway track"}
        if name == "level" and self.level(a, True) == 0:
            return {"ok": False, "error": "already flat"}
        return super().cmd(name, a, test)

    def level(self, a, test=False):
        h, n = self.row(*a["tile"])[1], 0
        for x in range(min(a["tile"][0], a["end"][0]), max(a["tile"][0], a["end"][0]) + 1):
            for y in range(min(a["tile"][1], a["end"][1]), max(a["tile"][1], a["end"][1]) + 1):
                n += self.row(x, y)[1] != h
                if not test:
                    self.row(x, y)[1] = h
        return n

    def apply(self, name, a, t):
        if name == "station" and "join" in a:
            w, h = (a["length"], a["platforms"]) if a["axis"] == 0 else (a["platforms"], a["length"])
            for i in range(w):
                for j in range(h):
                    self.row(t[0] + i, t[1] + j)[:3] = [0x50, 1, a["join"]]
        elif name == "remove_track":
            self.row(*t)[6] &= ~(1 << a["track"])
            if not self.row(*t)[6]: self.row(*t)[0] = 0  # the last piece of track leaves bare land
        elif name == "level":
            self.level(a)
        else:
            super().apply(name, a, t)


def follow(game, tile, d):
    """Every (tile, in, out) a train can reach that enters `tile` going d, with the rules for one-way signals and 90 degree turns."""
    todo, seen = [(tile, d, None)], set()
    while todo:
        (x, y), d, before = todo.pop()
        r = game.row(x, y)
        if r[0] >> 4 == 5:
            outs = [d]
        elif r[0] >> 4 == 1 and r[6] >> 6 < 2:
            outs = [e for e in range(4) if TRACK[d, e] >= 0 and r[6] >> int(TRACK[d, e]) & 1 and not (before is not None and before != d and e == (before + 2) % 4)]
        else:
            continue
        for e in outs:
            if r[0] >> 4 == 1 and r[6] >> 6 == 1:
                have = r[4] >> 4 & SIGNAL_MASK[int(TRACK[d, e])]
                if have and not have & SIGNAL_BIT[int(TRACK[d, e]), e]:
                    continue
            if ((x, y), d, e) not in seen:
                seen.add(((x, y), d, e))
                todo.append(((x + DIRS[e][0], y + DIRS[e][1]), e, d))
    return seen


def rows_reached(game, place, rows):
    """Rows whose platform a train from the line can get into."""
    got = {t for t, _, _ in follow(game, place.at(6, 0), (place.d + 2) % 4)}
    return {v for v in rows if place.at(-1, v) in got}


def can_leave(game, place, v):
    """Can a train in row v reach the line, going on at the far end or turning round?"""
    goal, back = (place.at(6, 1), place.d, place.d), (place.d + 2) % 4
    return goal in follow(game, place.at(-1, v), back) or goal in follow(game, place.at(-1, v), place.d)


def crew(game, budget=10 ** 7, reserve=0):
    return st.Crew(game, budget, company=2, server=config.SERVER, dry_run=False, reserve=reserve, stop_file=config.STOP, log_file=Path(BOX.name) / "log", retry_wait=.01, appear_timeout=1, poll=0)


def shape(lo, hi, length, stages=None, kind="through"):
    return {"kind": kind, "full_length": length, "low": lo, "high": hi, "stages": stages or [list(range(lo, hi + 1))]}


class Shape(unittest.TestCase):
    def built(self, exit, lo, hi, length, kind="through"):
        game = Yard(exit)
        job = st.plan_stage(game, game.plan, 1, shape(lo, hi, length, kind=kind), 0)
        st.build_stage(crew(game), game.plan, job)
        return game, st.Place(job["after"]), job

    def test_counted_traffic_beats_the_calculation_only_where_trains_do_not_wait(self):
        import merge
        day = st.DAY; note = lambda days, came, waited: {"meter": {"since": 0, "seen": days * day, "arrived": came, "waited": waited * day}}
        self.assertAlmostEqual(st.calm(1, note(150, 12, 3)), .08); self.assertIsNone(st.calm(1, {}))
        self.assertIsNone(st.calm(1, note(150, 12, 50)))   # they queue: the count says how little fits, not how much
        self.assertIsNone(st.calm(1, note(60, 12, 0))); self.assertIsNone(st.calm(1, note(150, 2, 0)))  # not counted long enough
        tight, free = merge.Load(0, {1: (.22, 2)}), merge.Load(0, {1: (.08, 2)}); trip = {"round_trip": 450}; self.assertGreater(free.room(trip, 112, 3, 1), tight.room(trip, 112, 3, 1))

    def test_a_young_company_keeps_the_calculated_load(self):
        import merge
        from unittest import mock
        line = SimpleNamespace(id='x', a=1, b=2, ways={'out': [{'tile': (5, 5)}]}, length=100, trains=[{'engine': 1}] * 4); eng = [{'id': 1, 'speed': 112}]
        with mock.patch.object(merge, 'platforms', lambda g, s: (2, 7)), mock.patch.object(merge, 'through', lambda: set()), mock.patch.object(st, 'calm', lambda sid: .001 if sid == 2 else None):
            load = lambda *a: merge.load_of(eng, line, [line], None, [{'id': 1}, {'id': 2}], *a).ends
            self.assertGreater(load()[2][0], .01); self.assertEqual(load(True)[2][0], .001); self.assertEqual(load(True)[1], load()[1])

    def test_every_platform_has_its_own_way_in_and_out(self):
        for exit in range(4):
            for lo, hi in ((0, 1), (-2, 1), (0, 3), (-1, 2), (-6, 1), (0, 7)):
                with self.subTest(exit=exit, rows=(lo, hi)):
                    game, place, job = self.built(exit, lo, hi, 7)
                    self.assertEqual(rows_reached(game, place, range(lo, hi + 1)), set(range(lo, hi + 1)))
                    plats = {place.at(u, v) for u in range(-7, 0) for v in range(lo, hi + 1)}
                    for v in range(lo, hi + 1):
                        out = follow(game, place.at(-7, v), (exit + 2) % 4)
                        self.assertIn((place.at(6, 1), exit, exit), out)
                        self.assertIn((place.at(4, 1), exit, (exit + 1) % 4), out, "trains must reach the depot in their orders")
                        self.assertNotIn((place.at(6, 0), exit, exit), follow(game, place.at(-1, v), exit), "no train may leave over the way in")
                    self.assertEqual(st.cut_off(game, job["after"]), [])
                    way_in = {(t, int(TRACK[a, b])) for t, a, b in follow_until(game, place.at(6, 0), (exit + 2) % 4, plats)}
                    way_out = {(t, int(TRACK[a, b])) for v in range(lo, hi + 1) for t, a, b in follow(game, place.at(-8, v), (exit + 2) % 4)}
                    self.assertFalse(way_in & way_out, "arriving and departing trains share a track")

    def test_dead_end_platforms_can_all_be_used(self):
        for exit in range(4):
            for lo, hi in ((-2, 1), (-1, 2), (0, 3), (-2, 3)):
                with self.subTest(exit=exit, rows=(lo, hi)):
                    game, place, _ = self.built(exit, lo, hi, 7, "ends")
                    self.assertEqual(rows_reached(game, place, range(lo, hi + 1)), set(range(lo, hi + 1)))
                    for v in range(lo, hi + 1):
                        self.assertIn((place.at(6, 1), exit, exit), follow(game, place.at(-1, v), exit))

    def test_signals_stand_close_together_but_not_behind_a_junction(self):
        game = Yard()
        place, lane = game.place, game.plan["mainline"]["lanes"]["out"]
        for x, y, d, e, _ in lane:
            game.apply("track", {"track": 0}, (x, y))
        steps = st.close_signals(game, game.plan, 1)
        at = [place.x - s["args"]["tile"][0] for s in steps]
        self.assertGreater(len(steps), 12)
        self.assertEqual({a - b for a, b in zip(at, at[1:])}, {2})
        self.assertTrue(all(s["facing"] == 2 for s in steps), "arriving trains drive away from the exit direction")
        # A train of 7 tiles that waits at u = 17 still leaves the junction at u = 25 free.
        game.apply("track", {"track": 3}, place.at(25, 0))
        behind = {place.at(u, 0) for u in range(18, 26)}
        self.assertFalse(behind & {tuple(s["args"]["tile"]) for s in st.close_signals(game, game.plan, 1)})


def follow_until(game, tile, d, stop):
    todo, seen = [(tile, d, None)], set()
    while todo:
        (x, y), d, before = todo.pop()
        if (x, y) in stop:
            continue
        r = game.row(x, y)
        if r[0] >> 4 != 1 or r[6] >> 6 > 1:
            continue
        for e in range(4):
            if TRACK[d, e] >= 0 and r[6] >> int(TRACK[d, e]) & 1 and not (before not in (None, d) and e == (before + 2) % 4) and ((x, y), d, e) not in seen:
                seen.add(((x, y), d, e))
                todo.append(((x + DIRS[e][0], y + DIRS[e][1]), e, d))
    return seen


class Bridge(unittest.TestCase):
    def test_a_train_reaches_what_lies_behind_a_bridge(self):
        import types
        rail = lambda bits: [0x10, 1, 0, 0, 0, 0, bits, 0, 1]; end = lambda d: [0x90, 1, 0, 0, 0, 0, 128 | d, 0, 1]; d = 2  # direction 2: x + 1
        x = 1 << int(st.planner.TRACK[d, d]); rows = [rail(x), end(d), [0, 0, 0, 0, 0, 0, 0, 0, 1], end(0), rail(x)]
        land = types.SimpleNamespace(x0=5, y0=5, w=5, h=1, rows=rows); self.assertIn(((9, 5), d, d), st.reached(land, (5, 5), d))
        rows[3] = end(d); self.assertNotIn(((9, 5), d, d), st.reached(land, (5, 5), d))


def slowest(pieces, start, goal, parts=14):
    """The lowest speed limit a train of this many half tiles gets between two tiles, by the rule of the game (GetCurveSpeedLimit)."""
    way, seen = {}, [(start, st.B, ())]
    for t, a, b, _ in pieces: way.setdefault((t, a), []).append(b)
    step = {st.F: (1, 0), st.R: (0, 1), st.B: (-1, 0), st.M: (0, -1)}
    while seen:
        t, a, path = seen.pop(0)
        if t == goal: break
        for b in way.get((t, a), []):
            if len(path) < 400: seen.append(((t[0] + step[b][0], t[1] + step[b][1]), b, path + ((a, b),)))
    turn = {st.F: 0, st.R: 2, st.B: 4, st.M: 6}; heads = []
    for a, b in path: p, q = turn[a], turn[b]; heads += [p, p] if p == q else [(p + (1 if (q - p) % 8 == 2 else 7)) % 8]
    low = 999
    for i in range(len(heads) - parts + 1):
        h = heads[i:i + parts]; bends = [(k, (h[k + 1] - h[k]) % 8) for k in range(parts - 1) if h[k] != h[k + 1]]; gaps = [b[0] - a[0] for a, b in zip(bends, bends[1:])]
        if any(d not in (1, 7) for _, d in bends): return 61
        if not gaps: continue
        if min(gaps) <= 1: low = min(low, 88)
        elif sorted(d for _, d in bends) != [1, 7]: low = min(low, 232 - (13 - min(12, sum(gaps) // len(gaps))) ** 2)
    return low


class Wide(unittest.TestCase):
    """Corners on one tile slow a long train down, so where there is room they are wider."""
    def test_a_long_train_drives_faster_through_wide_corners(self):
        for lo, hi in ((0, 1), (-1, 2), (-2, 4)):
            rows = list(range(lo, hi + 1)); every = lambda p: [q for part in p.values() for q in part]
            for v in rows:
                start, goal = (-8, v), (4, 1); speeds = [slowest(every(p), start, goal) for p in (st.pieces_through(7, rows, hi), *(st.pieces_wide(7, rows, hi, k, lo) for k in (1, 2, 3)))]
                self.assertEqual(speeds[0], 88); self.assertGreaterEqual(speeds[1], 110, (lo, hi, v)); self.assertGreaterEqual(min(speeds[2:]), 130, (lo, hi, v))

    def test_it_grows_without_trapping_a_train(self):
        for exit in range(4):
            for k in (1, st.WIDE):
                for lo, hi in ((0, 3), (-2, 1), (-1, 3)):
                    with self.subTest(exit=exit, k=k, rows=(lo, hi)):
                        order = st.order_of_rows(lo, hi); stages = [sorted(order[:n]) for n in range(2, len(order) + 1)]; game = Yard(exit); plan = game.plan; seen = []
                        for i in range(len(stages)):
                            job = st.plan_stage(game, plan, 1, shape(lo, hi, 7, stages) | {"wide": [k, lo]}, i); place = st.Place(job["after"]); real = game.apply
                            def look():
                                for v in rows_reached(game, place, range(lo, hi + 1)): seen.append(v); self.assertTrue(can_leave(game, place, v), (i, v))
                            game.apply = lambda *a: (real(*a), look()); st.build_stage(crew(game), plan, job); game.apply = real; plan = plan | {"stations": [plan["stations"][0], job["after"]]}
                            self.assertEqual(job["after"]["wide"], [k, lo]); self.assertEqual(st.cut_off(game, job["after"]), []); self.assertEqual(rows_reached(game, place, range(lo, hi + 1)), set(stages[i]))
                        self.assertGreater(len(seen), 20)

    def test_two_stations_never_count_on_the_same_land(self):
        game = Yard(0); alone = st.design(game, game.plan, 1, 7); mine = st.reserved(game.plan["stations"][1] | alone); theirs = {game.place.at(u, v) for u in range(-30, 7) for v in range(4, 12)}; self.assertTrue(mine & theirs)
        st.keep({"99": {"land": sorted(theirs)}}); self.addCleanup(st.NOTES.unlink, missing_ok=True)
        new = st.design(game, game.plan, 1, 7); self.assertFalse(st.reserved(game.plan["stations"][1] | new) & theirs); self.assertEqual(new["kind"], "through")

    def test_wide_only_where_there_is_room(self):
        game = Yard(0); new = st.design(game, game.plan, 1, 7); self.assertEqual(new["wide"], [st.WIDE, new["low"]])
        far = max(st.footprint("through", game.place, 7, range(new["low"], new["high"] + 1), new["high"], wide=new["wide"]), key=lambda t: sum(abs(a - b) for a, b in zip(t, game.place.at(0, 0))))
        game.row(*far)[0] = 0x30; less = st.design(game, game.plan, 1, 7); self.assertEqual(less["kind"], "through"); self.assertNotIn(far, st.reserved(game.plan["stations"][1] | less))

    def test_a_platform_less_for_wide_corners_but_never_under_four(self):
        """Where the largest station leaves no room beside it, a smaller one with wide corners is chosen; where only three rows would be left, the planner lays the way around. Never corners of one tile."""
        for room, wide in ((11, True), (7, True), (6, False)):
            game = Yard(0)
            for u in range(-30, 7):
                for v in (-3, room): game.row(*game.place.at(u, v))[0] = 0x30
            new = st.design(game, game.plan, 1, 7); self.assertEqual(bool(new.get("wide")), wide, (room, new)); self.assertTrue(new.get("wide") or new.get("loop"), (room, new))
            if wide: self.assertGreaterEqual(new["high"] - new["low"] + 1, st.LEAST)
            self.assertFalse([v for u, v in ((u, v) for u in range(-30, 7) for v in (-3, room)) if game.place.at(u, v) in st.reserved(game.plan["stations"][1] | new)])


class Rebuild(unittest.TestCase):
    def setUp(self):
        for f in Path(BOX.name).glob("*.json"):
            f.unlink()

    def test_no_train_is_ever_trapped_while_the_station_grows(self):
        """After every single command, each platform a train can get into has a way back to the line."""
        for exit in range(4):
            for lo, hi in ((-3, 1), (0, 4), (-1, 2)):
                order = st.order_of_rows(lo, hi)
                stages = [sorted(order[:2]), sorted(order[:4]), sorted(order)]
                game, plan = Yard(exit), None
                plan, length, checked = game.plan, 3, 0
                for i in range(3):
                    job = st.plan_stage(game, plan, 1, shape(lo, hi, 7, stages), i)
                    place = st.Place(job["after"])

                    def look():
                        nonlocal checked
                        for v in rows_reached(game, place, range(lo, hi + 1)):
                            checked += 1
                            self.assertTrue(can_leave(game, place, v), (exit, lo, hi, i, v))
                    real = game.apply
                    game.apply = lambda *a: (real(*a), look())
                    st.build_stage(crew(game), plan, job)
                    game.apply = real
                    plan = plan | {"stations": [plan["stations"][0], job["after"]]}
                self.assertGreater(checked, 50)
                self.assertEqual(rows_reached(game, place, range(lo, hi + 1)), set(range(lo, hi + 1)))

    def test_dead_ends_become_a_way_through_without_trapping_a_train(self):
        """The platforms stay, the points before them that trains used backwards go, and after every command each platform has a way back to the line."""
        for exit in range(4):
            for lo, hi in ((0, 2), (0, 3), (-1, 1), (-1, 2), (-2, 1), (-2, 3)):
                with self.subTest(exit=exit, rows=(lo, hi)):
                    game = Yard(exit); rows = list(range(lo, hi + 1)); job = st.plan_stage(game, game.plan, 1, shape(lo, hi, 3, kind="ends"), 0); st.build_stage(crew(game), game.plan, job)
                    plan = game.plan | {"stations": [game.plan["stations"][0], job["after"]]}; new = st.design(game, plan, 1, 7)
                    self.assertEqual(new["kind"], "through"); self.assertEqual(new["stages"][0], rows); self.assertEqual(st.next_stage(job["after"], new), 0)
                    job = st.plan_stage(game, plan, 1, new, 0); place = st.Place(job["after"]); real, seen = game.apply, []
                    def look():
                        for v in rows_reached(game, place, rows): seen.append(v); self.assertTrue(can_leave(game, place, v), (exit, lo, hi, v))
                    game.apply = lambda *a: (real(*a), look()); st.build_stage(crew(game), plan, job); game.apply = real
                    self.assertGreater(len(seen), 20); self.assertEqual(rows_reached(game, place, rows), set(rows)); self.assertEqual(st.cut_off(game, job["after"]), [])
                    for v in rows: self.assertNotIn((place.at(6, 1), exit, exit), follow(game, place.at(-1, v), exit), "no train may leave over the way in")

    def test_the_way_back_goes_around_what_stands_beside_the_station(self):
        from unittest import mock
        for exit in range(4):
            for lo, hi in ((0, 1), (0, 3), (-1, 1)):
                with self.subTest(exit=exit, rows=(lo, hi)):
                    game = Yard(exit); rows = list(range(lo, hi + 1)); plan = game.plan
                    if hi - lo > 1:
                        job = st.plan_stage(game, plan, 1, shape(lo, hi, 3, kind="ends"), 0); st.build_stage(crew(game), plan, job); plan = plan | {"stations": [plan["stations"][0], job["after"]]}
                    for t in (game.place.at(-2, hi + 1), game.place.at(-2, hi + 2)): game.row(*t)[0] = 0x30  # houses where the usual way back would lie
                    def ground(c):
                        size = 160; g = {k: np.zeros((size, size), np.int64) for k in planner.NAMES}
                        for x in range(size):
                            for y in range(size):
                                r = game.row(x, y)
                                for i, k in enumerate(planner.NAMES): g[k][y, x] = r[i] if i < len(r) else 0
                        return g
                    with mock.patch.object(st, "ground", ground): new = st.design(game, plan, 1, 7)
                    self.assertIn("loop", new); self.assertEqual(new["stages"], [rows]); houses = {game.place.at(-2, hi + 1), game.place.at(-2, hi + 2)}
                    job = st.plan_stage(game, plan, 1, new, 0); place = st.Place(job["after"]); real, seen = game.apply, []
                    def look():
                        for v in rows_reached(game, place, rows): seen.append(v); self.assertTrue(can_leave(game, place, v), (exit, lo, hi, v))
                    game.apply = lambda *a: (real(*a), look()); st.build_stage(crew(game), plan, job); game.apply = real
                    self.assertGreater(len(seen), 10); self.assertEqual(rows_reached(game, place, rows), set(rows)); self.assertEqual(st.cut_off(game, job["after"]), []); self.assertFalse(houses & st.reserved(job["after"]))
                    for v in rows: self.assertNotIn((place.at(6, 1), exit, exit), follow(game, place.at(-1, v), exit), "no train may leave over the way in")
                    self.grows(game, plan | {"stations": [plan["stations"][0], job["after"]]}, rows, houses)

    def grows(self, game, plan, rows, houses):
        """A station with a planned way back gets platform after platform; no train is trapped after any command and the houses stay."""
        shape, real = st.design(game, plan, 1, 7), game.apply; self.assertGreater(len(shape["stages"]), 2); self.assertEqual(shape["stages"][0], rows)
        for i in range(1, len(shape["stages"])):
            job = st.plan_stage(game, plan, 1, st.design(game, plan, 1, 7), i); place = st.Place(job["after"]); now = job["after"]["rows"]; seen = []
            def look():
                for v in rows_reached(game, place, now): seen.append(v); self.assertTrue(can_leave(game, place, v), (place.d, now, v))
            game.apply = lambda *a: (real(*a), look()); st.build_stage(crew(game), plan, job); game.apply = real
            self.assertGreater(len(seen), 5); self.assertEqual(rows_reached(game, place, now), set(now)); self.assertEqual(st.cut_off(game, job["after"]), []); self.assertFalse(houses & st.reserved(job["after"]))
            plan = plan | {"stations": [plan["stations"][0], job["after"]]}

    def test_track_may_run_under_a_bridge_but_a_platform_may_not(self):
        game = Yard(0); place = game.place; t = place.at(-2, 3); row = game.row(*t); land = st.Land(game, place); h = land[t][8]
        land[t][0] |= 4
        self.assertFalse(land.free(t)); self.assertTrue(land.takes(t, h)); self.assertFalse(land.takes(t, h, {t})); self.assertFalse(land.takes(t, h + 1))

    def lines(self, game):
        (config.DATA / "line_1.json").write_text(json.dumps(game.plan))
        (config.DATA / "mainline_1.json").write_text(json.dumps({"stations": game.plan["stations"]}))
        return {"lines": [{"id": 1, "state": "running", "double": True, "stations": [6, 7], "trains": 4, "expected": 40_000}]}

    def option(self, game, **kw):
        from options import Option
        job = st.plan_stage(game, game.plan, 1, shape(-2, 1, 7, [[0, 1], [-2, -1, 0, 1]]), 1)
        return Option("station", "", job["price"], 1000, data={"job": job, "line": 1})

    def test_it_grows_on_when_a_source_shares_the_corner_of_the_way_out(self):
        """What lies there is not built again, so it is no reason to refuse; new track beside another line still is."""
        for exit in range(4):
            game = Yard(exit); stages = [[0, 1], [0, 1, 2], [0, 1, 2, 3]]; job = st.plan_stage(game, game.plan, 1, shape(0, 3, 7, stages), 0); st.build_stage(crew(game), game.plan, job)
            plan = game.plan | {"stations": [game.plan["stations"][0], job["after"]]}; place = st.Place(job["after"]); corner = next(q for q in dict(job["phases"])["way out"] if q["name"] == "track" and q["args"]["track"] > 1 and bin(game.row(*q["args"]["tile"])[6] & 63).count("1") == 1)["args"]
            game.row(*corner["tile"])[6] |= 1  # the side line of a source that joined
            self.assertFalse(crew(game)._forbidden({"name": "track", "args": corner})); self.assertTrue(crew(game)._forbidden({"name": "track", "args": corner | {"track": next(k for k in range(1, 6) if not game.row(*corner["tile"])[6] >> k & 1)}}))
            for i in (1, 2): job = st.plan_stage(game, plan, 1, shape(0, 3, 7, stages), i); st.build_stage(crew(game), plan, job); plan = plan | {"stations": [plan["stations"][0], job["after"]]}
            self.assertEqual(rows_reached(game, place, range(4)), {0, 1, 2, 3})

    def test_an_interrupted_rebuild_is_finished(self):
        game = Yard()
        self.lines(game)
        option, posts = self.option(game), []

        def halt():
            posts.append(1)
            if len(posts) == 12:
                config.STOP.touch()
        game.on_post = halt
        with self.assertRaises(Halt):
            st.do(game, option)
        config.STOP.unlink()
        self.assertEqual(st.unfinished(), ["7"])
        st.finish(game, "7")
        self.assertEqual(st.unfinished(), [])
        after = json.loads((config.DATA / "line_1.json").read_text())["stations"][1]
        self.assertEqual((after["platforms"], after["length"], after["kind"]), (4, 7, "through"))
        self.assertEqual(json.loads((config.DATA / "mainline_1.json").read_text())["stations"][1]["tile"], after["tile"])
        n = len(game.posts)
        st.build_stage(crew(game), game.plan, option.data["job"])
        self.assertEqual(len(game.posts), n, "everything is there already")

    def test_an_enlargement_the_game_refuses_does_not_stay_open(self):
        for why, tries, left in (("platforms: station too spread out", 0, []), ("way in: train in the way", 0, ["7"]), ("way in: train in the way", st.TRIES - 1, [])):
            game = Yard(); self.lines(game); job = self.option(game).data["job"]; n = st.notes(); n.setdefault("7", {})["job"] = job | {"line": 1, "tries": tries}; st.keep(n)
            def refuse(*a): raise Halt("failed", why)
            with mock.patch.object(st, "build_stage", refuse), self.assertRaises(Halt): st.finish(game, "7")
            self.assertEqual([i for i, q in st.notes().items() if "job" in q], left); self.assertEqual("refused" in st.notes()["7"], not left)
            n = st.notes(); n.pop("7"); st.keep(n)

    def test_nothing_is_touched_when_it_cannot_be_paid(self):
        game = Yard()
        self.lines(game)
        option = self.option(game)
        game.money = option.price + 1000  # the reserve is more than that
        with self.assertRaises(Halt) as h:
            st.do(game, option)
        self.assertEqual((h.exception.status, game.posts, st.unfinished()), ("budget", [], []))

    def test_a_station_of_the_first_version_gets_its_way_to_the_depot(self):
        for exit in range(4):
            Rebuild.setUp(self)
            game, new = Yard(exit), st.return_track
            st.return_track = lambda end: [((3, 1), 3, 0, 0)] + [((3, v), 3, 3, 0) for v in range(2, end + 1)] + [((3, end + 1), 0, 3, 0), ((2, end + 1), 0, 0, 0)]
            good, st.cut_off = st.cut_off, lambda *a: []
            try:
                job = st.plan_stage(game, game.plan, 1, shape(-2, 3, 7), 0)
                st.build_stage(crew(game), game.plan, job)
            finally:
                st.return_track, st.cut_off = new, good
            game.apply("remove_track", {"track": int(TRACK[exit, exit])}, game.place.at(3, 1))
            job["after"].pop("ring")
            self.assertEqual({k for _, k in st.cut_off(game, job["after"])}, {"depot"})
            game.plan["stations"][1] = job["after"]
            (config.DATA / "play.json").write_text(json.dumps(self.lines(game)))
            self.assertEqual(st.unfinished(), ["7"])
            st.finish(game, "7")
            self.assertEqual((st.unfinished(), st.proving()), ([], ["7"]))
            self.assertEqual(st.cut_off(game, json.loads((config.DATA / "line_1.json").read_text())["stations"][1]), [])

    def test_new_trains_start_before_the_entry(self):
        for exit in range(4):
            game = Yard(exit)
            d = (exit + 2) % 4
            lane = [[*game.place.at(u, 0), d, d, 0] for u in range(40, -1, -1)]
            for x, y, *_ in lane[:-7]:
                game.apply("track", {"track": int(TRACK[d, d])}, (x, y))
            game.plan["mainline"]["lanes"]["back"], game.plan["stations"] = lane, [game.info, game.info]
            job = st.plan_stage(game, game.plan, 0, shape(-2, 1, 7), 0)
            st.build_stage(crew(game), game.plan, job)
            after = job["after"]
            self.assertEqual(after["service"], game.info["depot"])
            self.assertNotEqual(after["depot"], after["service"])
            self.assertEqual(st.cut_off(game, after), [])
            self.assertNotIn(tuple(after["depot"]), st.reserved(after))

    def test_the_price_known_beforehand_covers_what_is_spent(self):
        game = Yard()
        x, y = game.place.at(-9, 0)
        for i in range(12):
            game.row(x - i, y - 1)[1] = 0
        self.lines(game)
        option = self.option(game)
        spent = st.do(game, option)
        self.assertLessEqual(spent, option.price * 1.25)
        self.assertGreater(spent, 0)

    def test_the_old_way_out_stays_while_a_train_faces_it(self):
        game = Yard()
        job = st.plan_stage(game, game.plan, 1, shape(0, 1, 7), 0)
        game.veh[1] = {"id": 1, "primary": True, "tile": list(game.place.at(-1, 0)), "loading": False, "stopped": False, "speed": 0}
        b = crew(game)
        with self.assertRaises(Halt):
            old, st.close_old_way = st.close_old_way, lambda b, place, steps: old(b, place, steps, .3)
            try:
                st.build_stage(b, game.plan, job)
            finally:
                st.close_old_way = old
        self.assertNotIn("remove_track", [n for n, _ in game.posts])

    def test_other_property_and_steep_land_are_left_alone(self):
        game = Yard()
        for t, row in ((game.place.at(-9, 0), [0x30, 1]), (game.place.at(-8, 1), [0x20, 1]), (game.place.at(-9, 1), [0, 9])):  # a road, a house, a mountain; a lower hill is taken down
            keep = list(game.row(*t))
            game.row(*t)[:2] = row
            with self.assertRaises(st.NoRoom):
                st.plan_stage(game, game.plan, 1, shape(0, 1, 7), 0)
            game.row(*t)[:] = keep


class Widest(unittest.TestCase):
    def setUp(self): Rebuild.setUp(self)

    def test_a_station_may_become_as_wide_as_the_server_allows(self):
        game = Yard(0, 7); real = game.status; new = st.design(game, game.plan, 1, 7); self.assertEqual(new["kind"], "through"); self.assertEqual([len(r) for r in new["stages"]], list(range(2, 13)))
        game.status = lambda: (s := real()) | {"limits": s["limits"] | {"station_spread": 9}}; self.assertEqual(len(st.design(game, game.plan, 1, 7)["stages"][-1]), 9)
        game.status = lambda: (s := real()) | {"limits": s["limits"] | {"station_spread": 64}}; self.assertEqual(len(st.design(game, game.plan, 1, 7)["stages"][-1]), st.BLOCK)

    def test_a_plan_shrinks_when_something_else_became_a_part_of_the_station(self):
        game = Yard(0, 7); shape = st.design(game, game.plan, 1, 7); job = st.plan_stage(game, game.plan, 1, shape, 0); plan = game.plan | {"stations": [game.plan["stations"][0], job["after"]]}
        self.assertEqual(len(st.design(game, plan, 1, 7)["stages"][-1]), 12); low = game.place.at(-1, 0)
        game.st[0]["feet"] = [list(game.place.at(-1, 5))]; got = st.design(game, plan, 1, 7)["stages"]; self.assertLess(len(got[-1]), 12); self.assertGreater(len(got[-1]), 2)
        for r in got: t = [game.place.at(-1, v) for v in (min(r), max(r), 5)]; self.assertLess(max(max(q[k] for q in t) - min(q[k] for q in t) for k in (0, 1)), 12)


class Load(unittest.TestCase):
    def setUp(self):
        Rebuild.setUp(self)

    def train(self, i, last, tile=(1, 1), speed=50):
        return {"id": i, "stops": [6, 7], "last_station": last, "tile": list(tile), "speed": speed, "stopped": False, "primary": True}

    def test_trains_that_are_done_and_cannot_leave_are_counted(self):
        game = Yard(); state = Rebuild.lines(self, game); spot = next(iter(st.Place(game.plan["stations"][1]).platform_tiles()))
        for k in range(21):  # train 1 comes and goes; 2 is done and stands in its platform; 3 stands there and unloads
            st.look(game, state, [self.train(1, 7 if k % 2 else 6), self.train(2, 7, spot, 0), self.train(3, 7, spot, 0) | {"loading": True}], 1000 + k * 74 * 5)
        self.assertEqual(st.notes()["7"]["meter"]["out"], {"since": 1000, "came": 10, "held": 100 * 74}); self.assertEqual(st.held_up(7), 10); self.assertEqual(st.held_up(99), 0)

    def test_arrivals_and_waiting_are_counted(self):
        game = Yard()
        state, before = Rebuild.lines(self, game), game.place.at(12, 0)
        for k in range(9):
            st.look(game, state, [self.train(1, 7 if k % 2 else 6), self.train(2, 6, before, 0), self.train(3, 6, game.place.at(12, 9), 0)], 1000 + k * 74 * 5)
        m = st.notes()["7"]["meter"]
        self.assertEqual((m["arrived"], m["waited"] / 74), (4, 40)); days = (m["seen"] - m["since"]) / 74
        self.assertEqual(m["out"], {"since": 1000, "came": 4, "held": 0}); self.assertEqual(st.held_up(7), 0)
        st.look(game, state, [self.train(1, 7)], m["seen"] + 150 * 74); m = st.notes()["7"]["meter"]  # busy elsewhere for 150 days: that time does not count, the rest stays
        self.assertEqual((m["arrived"], m["waited"] / 74, (m["seen"] - m["since"]) / 74), (4, 40, days))

    def test_no_station_is_enlarged_before_a_train_got_through_the_last_one(self):
        game = Yard()
        state = Rebuild.lines(self, game)
        st.keep({"6": {"proof": {}}})
        st.look(game, state, [self.train(1, 6) | {"load": 90}], 1000)
        self.assertEqual((st.proving(), st.options(game, state)), (["6"], []))
        self.assertNotIn("lost", st.notes()["6"]["proof"])
        st.look(game, state, [self.train(1, 6) | {"load": 90, "lost": True}], 2000)
        self.assertTrue(st.notes()["6"]["proof"]["lost"])
        st.look(game, state, [self.train(1, 7) | {"load": 90}], 9000)
        self.assertEqual(st.proving(), [])

    def test_an_end_station_looks_at_what_its_sources_make(self):
        mine = lambda n, made: {"id": n, "produces": [[1, made, 0]]}; line = lambda src, sid=7, state="running": {"state": state, "src": src, "cargo": 1, "stations": [src + 20, sid], "train": {"wagon": 9, "wagons": 5}}
        world = SimpleNamespace(engines=[{"id": 9, "capacity": 20}], industries=[mine(0, 400), mine(1, 800), mine(2, 5000)])
        state = {"lines": [line(0), line(1), line(2, 8), line(2, state="given up")]}
        self.assertEqual(st.coming(world, state, 7), (400 + 800) * st.CARRIED / 100); world.industries[0]["produces"] = [[1, 1600, 0]]; self.assertEqual(st.coming(world, state, 7), 2400 * st.CARRIED / 100)

    def test_hills_go_and_the_sea_is_filled(self):
        class Land(dict):
            def free(self, t): return st.Land.free(self, t)
        def land(height, water=()): return Land({(x, y): [(planner.WATER if (x, y) in water else planner.CLEAR) << 4, height(x, y), 0, 0, 0, 0, 0, 0, 0] for x in range(30) for y in range(30)})
        box = {(x, y) for x in range(10, 16) for y in range(10, 13)}
        hill = land(lambda x, y: 2 + max(0, 3 - abs(x - 13) - abs(y - 11))); steps, moved = st.levelling(hill, box, 2); self.assertTrue(steps); self.assertGreater(moved, 10)
        sea = {(x, y) for x in range(12, 30) for y in range(30)}; steps, moved = st.levelling(land(lambda x, y: 0 if x >= 12 else 1, sea), box, 1)
        done = {(x, y) for s in steps for x in range(min(s["args"]["tile"][0], s["args"]["end"][0]), max(s["args"]["tile"][0], s["args"]["end"][0]) + 1) for y in range(min(s["args"]["tile"][1], s["args"]["end"][1]), max(s["args"]["tile"][1], s["args"]["end"][1]) + 1)}
        self.assertTrue({(x, y) for x in range(12, 17) for y in range(10, 14)} <= done)
        with self.assertRaises(st.NoRoom): st.levelling(land(lambda x, y: 0, sea), box, 0)             # at sea level it would flood
        with self.assertRaises(st.NoRoom): st.levelling(land(lambda x, y: 9 if x > 11 else 2), box, 2)  # a mountain stays
        river = land(lambda x, y: 1, sea); river[13, 11][3] = 2 << 5; self.assertFalse(river.free((13, 11))); self.assertTrue(river.free((14, 11)))
        deep = land(lambda x, y: 5 if (x, y) in {(a, b) for a in range(10, 17) for b in range(10, 14)} else 2); deep[9, 11][0] = planner.HOUSE << 4; st.levelling(deep, box, 5)
        pit = land(lambda x, y: 2); pit[8, 11][0] = planner.HOUSE << 4
        with self.assertRaises(st.NoRoom): st.levelling(pit, box, 5)                                   # the slope beside it would reach a house

    def test_three_sources_alone_are_no_reason_to_rebuild(self):
        game = Yard()
        state = Rebuild.lines(self, game)
        state["lines"] = [state["lines"][0] | {"cargo": 1, "train": {"wagon": 9, "wagons": 5}}] * 3
        train = self.train(1, 6) | {"engine": 1, "length": 48, "profit": 9000, "profit_last": 9000}
        world = SimpleNamespace(engines=[{"id": 9, "capacity": 20, "speed": 0}, {"id": 1, "speed": 112}], stations=[], trains=[train], industries=[], limits={"interest": 2}, status={"tick": 1000})
        real, st.earns = st.earns, lambda *a: 20_000
        try:
            row = next(r for r in st.status(game, state, 0, world) if r["station"] == 7)
            # What the watch over the jams saw twice counts for more than the table.
            import jams; from unittest import mock
            jam = {"kind": "station", "count": 1, "last": 900, "tile": list(next(iter(st.Place(st.places(state)[7][2]["stations"][1]).platform_tiles())))}
            with mock.patch.object(jams, "load", lambda: {"jams": [jam]}):
                look = lambda: next(r for r in st.status(game, state, 0, world) if r["station"] == 7)
                self.assertEqual(look()["advice"], "fine"); jam["count"] = 2; full = look(); self.assertEqual((full["advice"], full["full"]), ("enlarge", 1.0), full)
                jam["tile"] = [1, 1]; self.assertEqual(look()["advice"], "fine")
        finally:
            st.earns = real
        self.assertEqual(row["advice"], "fine", row)

    def test_trains_that_queue_for_cargo_do_not_need_platforms(self):
        line = {"cargo": 1, "train": {"wagon": 9, "wagons": 5}}
        for waiting, wanted in ((59, False), (150, True)):
            world = SimpleNamespace(engines=[{"id": 9, "capacity": 20}], stations=[{"id": 6, "cargo": [[1, waiting, 40]]}, {"id": 7, "cargo": [[1, 900, 40]]}])
            self.assertEqual(st.waits_for_platform(world, 6, line), wanted)

    def test_capacity_grows_with_the_station(self):
        for tiles in (3, 7):
            self.assertGreater(st.capacity("through", 4, tiles), st.capacity("old", 2, tiles))
        self.assertLess(st.capacity("old", 2, 3, 64), st.capacity("old", 2, 3, 112))


class Fast(unittest.TestCase):
    """Fast trains: the platforms are the limit, no longer the track before them."""
    def test_the_measured_table_still_holds_at_its_own_speed(self):
        for (kind, n), (short, long) in st.MEASURED.items():
            self.assertAlmostEqual(st.capacity(kind, n, 3), short); self.assertAlmostEqual(st.capacity(kind, n, 7), long)

    def test_four_platforms_handle_more_fast_trains_than_two(self):
        self.assertGreater(st.capacity('ends', 4, 7, 480), 1.4 * st.capacity('old', 2, 7, 480))
        self.assertAlmostEqual(st.capacity('ends', 4, 7), st.capacity('old', 2, 7), 1)  # and nothing for slow ones
        self.assertLess(st.capacity('ends', 4, 7, 10 ** 6), 4 * 30.4 / st.UNLOAD + .1)  # unloading takes its time at any speed


if __name__ == "__main__":
    unittest.main()
