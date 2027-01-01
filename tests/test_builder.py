"""Tests for builder.py and bridge_client.py against a fake game. No real game is contacted."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'trainbot'))
import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path

from bridge_client import BridgeClient, BridgeError
from builder import SIGNAL_BIT, SIGNAL_MASK, Builder, build_plan

LOCAL, REMOTE = "127.0.0.1:3999", "203.0.113.5:3979"  # REMOTE is a documentation address


class FakeGame:
    """Enough of bridge.cpp to build on. Posted commands take effect after `delay` further requests."""

    def __init__(self, money=10_000_000, address=LOCAL, company=2, delay=2):
        self.money, self.address, self.company, self.delay = money, address, company, delay
        self.grid, self.st, self.veh, self.queue, self.posts = {}, [], {}, [], []
        self.prices = {"buy": 5000, "clone": 100000, "attach": 0, "start_stop": 0, "order_station": 0}
        self.fail, self.busy, self.cost, self.drop, self.next, self.on_post = {}, {}, 1000, 0, 100, None

    def _tick(self):
        self.queue = [(n - 1, f) for n, f in self.queue]
        for n, f in [q for q in self.queue if q[0] <= 0]:
            f()
        self.queue = [q for q in self.queue if q[0] > 0]

    def status(self):
        self._tick()
        s = {"ok": True, "in_game": True, "networking": True, "server": False, "company": self.company, "money": self.money}
        return s | ({"server_address": self.address} if self.address else {})

    def row(self, x, y):
        return self.grid.setdefault((x, y), [0, 1, 0, 16, 0, 0, 0, 0, 1])

    def tiles(self, x, y, w=1, h=1):
        self._tick()
        return [list(self.row(i, j)) for j in range(y, y + h) for i in range(x, x + w)]

    def stations(self):
        self._tick()
        return list(self.st)

    def vehicles(self):
        self._tick()
        return [dict(v) for v in self.veh.values()]

    def call(self, op):
        # Arctic and tropic give these cargoes other numbers, so the bot has to ask.
        return {"cargos": [{"id": 1, "label": "COAL"}, {"id": 2, "label": "MAIL"}, {"id": 0, "label": "PASS"}]}

    def engines(self):
        def e(i, name, wagon, cargo, speed, cap, cost):
            return {"id": i, "name": name, "wagon": wagon, "railtypes": 4, "cargo": cargo, "speed": speed, "capacity": cap, "cost": cost}
        return [e(1, "Slow", False, 0, 300, 0, 9000), e(2, "Fast", False, 0, 500, 50, 60000), e(3, "Pax", True, 0, 0, 45, 5000),
                e(4, "Mail", True, 2, 0, 35, 4000), e(5, "Coal", True, 1, 0, 25, 3000)]

    def test_many(self, cmds):
        return [self.cmd(c["name"], c["args"]) for c in cmds]

    def cmd(self, name, a, test=True):
        self._tick()
        t = tuple(a.get("tile", ()))
        if t in self.fail:
            return {"ok": False, "error": self.fail[t]}
        if not test or name != "signal":
            if self.busy.get(t, 0) > 0:
                self.busy[t] -= 1
                return {"ok": False, "error": "train in the way"}
        if name == "signal" and not (self.row(*t)[0] >> 4 == 1 and self.row(*t)[6] >> a["track"] & 1):
            return {"ok": False, "error": "there is no railway track"}
        cost = self.prices.get(name, self.cost)
        if test:
            return {"ok": True, "cost": cost}
        if cost > self.money:
            return {"ok": False, "error": "not enough money"}
        self.posts.append((name, a))
        if self.on_post:
            self.on_post()
        if self.drop:
            self.drop -= 1
        else:
            self.money -= cost
            self.queue.append((self.delay, lambda: self.apply(name, a, t)))
        return {"ok": True, "cost": cost, "posted": True}

    def new(self, **kw):
        self.next += 1
        self.veh[self.next] = {"id": self.next, "crashed": False, "orders": 0, "stopped": True, "parts": 1, "primary": True} | kw

    def apply(self, name, a, t):
        r = self.row(*t) if t else None
        if name == "track":
            r[0], r[3], r[6] = 0x10, self.company, (r[6] & 0x7F if r[0] >> 4 == 1 else 0) | 1 << a["track"]
        elif name == "signal":
            mask = SIGNAL_MASK[a["track"]]
            bits, low = r[4] >> 4 & mask, mask & -mask
            high = mask & ~low
            bits = (low if bits == high else high) if bits else (low if a.get("cycles") else high)
            r[4], r[6] = ((r[4] >> 4 & ~mask) | bits) << 4, r[6] | 0x40
        elif name == "depot":
            r[0], r[3], r[6] = 0x10, self.company, 0xC0 | a["dir"]
        elif name == "station":
            w, h = (a["length"], a["platforms"]) if a["axis"] == 0 else (a["platforms"], a["length"])
            again, r[0] = r[0] == 0x50, 0x50  # over a station of ours: it stays the station that it was
            old = next((q for q in self.st if q["id"] == a["join"]), None) if "join" in a else None
            if old and w * h > 1 and (t[0] > old["tile"][0] + old["w"] or t[0] + w < old["tile"][0] or t[1] > old["tile"][1] + old["h"] or t[1] + h < old["tile"][1]):  # platforms with tracks of their own, as the client reports them
                old.setdefault("parts", []).append([*t, w, h]); old.setdefault("feet", []).extend([list(t), [t[0] + w - 1, t[1] + h - 1]])
            elif old:  # the station grows, and so does its rectangle
                x, y = min(old["tile"][0], t[0]), min(old["tile"][1], t[1])
                old.update(w=max(old["tile"][0] + old["w"], t[0] + w) - x, h=max(old["tile"][1] + old["h"], t[1] + h) - y, tile=[x, y])
            elif not again: self.st.append({"id": len(self.st) + 7, "name": "S", "tile": list(t), "w": w, "h": h})
        elif name == "bridge":
            dx, dy = a["end"][0] - t[0], a["end"][1] - t[1]
            d = [(-1, 0), (0, 1), (1, 0), (0, -1)].index(((dx > 0) - (dx < 0), (dy > 0) - (dy < 0)))
            for xy, k in ((t, d), (tuple(a["end"]), (d + 2) % 4)):
                q = self.row(*xy)
                q[0], q[3], q[6] = 0x90, self.company, 0x80 | k
        elif name == "buy":
            if a["engine"] >= 3:
                chain = [v for v in self.veh.values() if v["engine"] == a["engine"] and not v["primary"]]
                if chain:
                    chain[0]["parts"] += 1
                else:
                    self.new(tile=list(t), engine=a["engine"], primary=False, stopped=False)
            else:
                self.new(tile=list(t), engine=a["engine"], parts=2)
        elif name == "attach":
            w = self.veh[a["vehicle"]]
            w["parts"] -= 1
            if not w["parts"]:
                del self.veh[a["vehicle"]]
            self.veh[a["to"]]["parts"] += 1
        elif name == "order_station":
            self.veh[a["vehicle"]]["orders"] += 1
        elif name == "start_stop":
            self.veh[a["vehicle"]]["stopped"] ^= True
        elif name == "clone":
            src = self.veh[a["vehicle"]]
            self.new(tile=list(t), engine=src["engine"], parts=src["parts"], orders=src["orders"])


def plan():
    def s(name, line="out", facing=None, **args):
        return {"name": name, "args": args, "line": line} | ({} if facing is None else {"facing": facing})
    st = {"axis": 0, "platforms": 2, "length": 7}
    return {"railtype": 2, "stats": {}, "steps": [
        s("station", "station_a", tile=[10, 10], railtype=2, **st), s("depot", "station_a", tile=[21, 12], railtype=2, dir=3),
        *[s("track", tile=[x, 11], railtype=2, track=0) for x in range(17, 30)],
        s("signal", facing=2, tile=[22, 11], track=0), s("signal", facing=0, tile=[25, 11], track=0),
        s("bridge", tile=[30, 11], end=[34, 11], bridge=0, railtype=2),
        s("station", "station_b", tile=[35, 10], railtype=2, **st)],
        "stations": [{"town": "A", "tile": [10, 10], "depot": [21, 12], "depot_dir": 3, "houses": 9} | st,
                     {"town": "B", "tile": [35, 10], "depot": [36, 13], "depot_dir": 3, "houses": 9} | st]}


class Checks(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.stop, self.log = Path(self.dir.name) / "STOP", Path(self.dir.name) / "log.jsonl"
        self.opt = {"company": 2, "server": LOCAL, "stop_file": self.stop, "log_file": self.log, "retry_wait": 0,
                    "appear_timeout": 0.3, "poll": 0}

    def go(self, g, budget=5_000_000, dry_run=False, **kw):
        return build_plan(g, plan(), budget, dry_run, **(self.opt | kw))

    def test_dry_run_is_default_and_posts_nothing(self):
        g = FakeGame()
        r = build_plan(g, plan(), 5_000_000, stop_file=self.stop, log_file=self.log)
        self.assertEqual((r["status"], g.posts, r["estimate"]["unpriced"], self.log.exists()), ("dry_run", [], 2, False))
        self.assertEqual(r["estimate"]["cost"], 17000)

    def test_full_build_and_signal_directions(self):
        g = FakeGame()
        r = self.go(g)
        self.assertEqual((r["status"], r["built"], r["spent"]), ("done", 19, 19000), r)
        self.assertEqual((g.row(22, 11)[4] >> 4, g.row(25, 11)[4] >> 4), (4, 8))
        rows = [json.loads(x) for x in self.log.read_text().splitlines()]
        self.assertEqual(sum(x["event"] == "post" for x in rows), len(g.posts))

    def test_wrong_way_signal_is_turned(self):
        g = FakeGame()
        self.go(g)
        g.row(22, 11)[4] = 8 << 4
        self.assertEqual((self.go(g)["built"], g.row(22, 11)[4] >> 4), (1, 4))

    def test_signal_table_covers_both_ways(self):
        for t, mask in SIGNAL_MASK.items():
            self.assertEqual(sum(b for (k, _), b in SIGNAL_BIT.items() if k == t), mask)

    def test_budget_and_reserve(self):
        g = FakeGame()
        r = self.go(g, budget=18000)  # the estimate cannot price the two signals
        self.assertEqual((r["status"], r["spent"], len(g.posts)), ("budget", 18000, 18))
        g = FakeGame()
        self.assertEqual((self.go(g, budget=9000)["status"], g.posts), ("budget", []))
        g = FakeGame(money=50_000)
        r = self.go(g, reserve=45_000)
        self.assertEqual((r["status"], g.money), ("budget", 45_000))

    def test_resume(self):
        g = FakeGame()
        self.go(g, budget=17500)
        done = len(g.posts)
        r = self.go(g)
        self.assertEqual((r["status"], r["existing"], len(g.posts)), ("done", done, 19))

    def test_retry_transient_and_lost_command(self):
        g = FakeGame()
        g.busy[(20, 11)] = 4
        g.drop = 1
        self.assertEqual(self.go(g)["status"], "done")

    def test_real_failure_names_tile(self):
        g = FakeGame()
        g.fail[(24, 11)] = "object in the way"
        r = self.go(g)
        self.assertEqual((r["status"], r["avoid"], g.posts), ("failed", [24, 11], []))

    def test_late_failure_stops(self):
        g = FakeGame()
        g.on_post = lambda: g.fail.update({(24, 11): "Town local authority refuses to allow this"})
        r = self.go(g)
        self.assertEqual((r["status"], r["avoid"]), ("failed", [24, 11]))
        self.assertNotIn([24, 11], [a["tile"] for _, a in g.posts])

    def test_no_level_crossings(self):
        g = FakeGame()
        g.row(20, 11)[0] = 0x20
        r = self.go(g)
        self.assertEqual((r["status"], r["avoid"], g.posts), ("failed", [20, 11], []))

    def test_stop_file(self):
        g = FakeGame()
        g.on_post = lambda: len(g.posts) == 5 and self.stop.touch()
        self.assertEqual((self.go(g)["status"], len(g.posts)), ("stopped", 5))
        self.assertEqual((self.go(g)["status"], len(g.posts)), ("stopped", 5))

    def test_refusals(self):
        for game, opt in ((FakeGame(company=3), {}), (FakeGame(), {"company": None}), (FakeGame(address=None), {}),
                          (FakeGame(address=None), {"live": True}), (FakeGame(address=REMOTE), {}),
                          (FakeGame(address=REMOTE), {"server": REMOTE}), (FakeGame(address=REMOTE), {"live": True}),
                          (FakeGame(address=REMOTE), {"server": REMOTE, "live": "yes"})):
            r = self.go(game, **opt)
            self.assertEqual((r["status"], game.posts), ("refused", []), opt)
        g = FakeGame(address=REMOTE)
        self.assertEqual(self.go(g, server=REMOTE, live=True)["status"], "done")

    def test_company_change_halts_midway(self):
        g = FakeGame()
        g.on_post = lambda: len(g.posts) == 4 and setattr(g, "company", 0)
        self.assertEqual((self.go(g)["status"], len(g.posts)), ("refused", 4))

    def builder(self, g, budget=5_000_000, dry_run=False):
        return Builder(g, budget, dry_run=dry_run, **self.opt)

    def test_trains(self):
        g = FakeGame()
        self.go(g)
        n = len(g.posts)
        self.assertEqual((self.builder(g, dry_run=True).trains(plan(), 3)["status"], len(g.posts)), ("dry_run", n))
        r = self.builder(g).trains(plan(), 3)
        self.assertEqual((r["status"], len(r["trains"])), ("done", 3), r)
        self.assertEqual({(v["engine"], v["parts"], v["orders"], v["stopped"]) for v in g.veh.values()}, {(2, 14, 2, False)})
        bought = [a["engine"] for k, a in g.posts if k == "buy"]
        self.assertEqual((bought.count(3), bought.count(4)), (10, 2))
        self.assertEqual([a["share"] for k, a in g.posts if k == "clone"], [True, True])

    def test_train_resume_and_no_double_buy(self):
        g = FakeGame()
        self.go(g)
        g.on_post = lambda: sum(k == "buy" for k, _ in g.posts) == 5 and self.stop.touch()
        self.assertEqual(self.builder(g).trains(plan(), 1)["status"], "stopped")
        g.on_post = None
        self.stop.unlink()
        self.assertEqual(self.builder(g).trains(plan(), 1)["status"], "done")
        self.assertEqual([(v["parts"], v["orders"]) for v in g.veh.values()], [(14, 2)])
        self.assertEqual(sum(k == "buy" for k, _ in g.posts), 13)
        g.drop, n = 1, len(g.posts)
        self.assertEqual((self.builder(g).trains(plan(), 1)["status"], len(g.posts)), ("uncertain", n + 1))

    def test_a_vehicle_may_have_number_0(self):
        for start in (-1, -2):  # the engine gets it, the first wagon gets it
            g = FakeGame()
            self.go(g)
            g.next = start
            r = self.builder(g).trains(plan(), 2)
            self.assertEqual((r["status"], len(r["trains"])), ("done", 2), r)
            self.assertEqual(sum(k == "buy" for k, _ in g.posts), 13)
            self.assertEqual({v["parts"] for v in g.veh.values()}, {14})

    def reuse(self, g, at):
        """Before purchase number `at` of a whole train the renewal sells train 50, which is under way elsewhere, and the new one gets its number."""
        real, seen = g.apply, []
        def apply(name, a, t):
            if name == "clone" or name == "buy" and a["engine"] < 3:
                seen.append(name)
                if len(seen) == at:
                    del g.veh[50]; g.next = 49
                    real(name, a, t); g.next = 500; g.veh[50] |= {"last_station": 65535}; return
            real(name, a, t)
        g.apply = apply
        g.veh[50] = {"id": 50, "crashed": False, "orders": 2, "stopped": False, "parts": 9, "primary": True, "tile": [90, 90], "engine": 2, "last_station": 3}

    def test_a_number_that_a_renewal_has_just_freed_is_a_new_train(self):
        for at in (1, 2):  # the first train gets it, a copy gets it
            g = FakeGame(); self.go(g); self.reuse(g, at)
            r = self.builder(g).trains(plan(), 3)
            self.assertEqual((r["status"], len(set(r["trains"])), 50 in r["trains"]), ("done", 3, True), r)
            self.assertEqual({(v["parts"], v["orders"], v["stopped"]) for v in g.veh.values()}, {(14, 2, False)})
            self.assertEqual(([k for k, _ in g.posts].count("clone"), sum(k == "buy" and a["engine"] == 2 for k, a in g.posts)), (2, 1))

    def test_a_train_of_another_line_in_the_same_depot_is_never_taken(self):
        depot = plan()["stations"][0]["depot"]; row = {"crashed": False, "orders": 2, "stopped": True, "parts": 14, "primary": True, "engine": 2, "last_station": 7}
        for came in (False, True):  # it rests there already; it comes in between the list and the purchase
            for lost in ("buy", "clone"):  # and the purchase itself does not appear, so the other train is the only one to be seen
                g = FakeGame(); self.go(g); g.veh[50] = row | {"id": 50, "tile": [90, 90] if came else list(depot), "stopped": not came}; real = g.apply
                def apply(name, a, t):
                    if came and (name == lost): g.veh[50].update(tile=list(depot), stopped=True)
                    if name != lost or name == "buy" and a["engine"] > 2: real(name, a, t)
                g.apply = apply; r = self.builder(g).trains(plan(), 2)
                self.assertEqual((r["status"], 50 in r["trains"], g.veh[50]["parts"], g.veh[50]["orders"], g.veh[50]["stopped"]), ("uncertain", False, 14, 2, True), (came, lost, r))

    def test_a_train_of_another_line_that_is_renewed_in_the_depot_is_not_taken(self):
        depot = plan()["stations"][0]["depot"]; stops = [{"name": "order_station", "args": {"station": i}} for i in (7, 8, 9)]
        for renewed in (True, False):  # it gets a new number at the moment of the purchase; it rests there with fewer orders than ours will have
            g = FakeGame(); self.go(g); real = g.apply
            g.veh[50] = {"id": 50, "crashed": False, "orders": 2, "stops": [3, 4], "stopped": True, "parts": 14, "primary": True, "engine": 2, "last_station": 3, "tile": list(depot)}
            def apply(name, a, t):
                if renewed and name == "buy" and 50 in g.veh: g.veh = {51: g.veh.pop(50) | {"id": 51}} | g.veh
                real(name, a, t)
            g.apply = apply; r = self.builder(g).trains(plan(), 1, stops=stops); other = g.veh[51 if renewed else 50]
            self.assertEqual((r["status"], other["id"] in r["trains"], other["orders"], other["parts"], other["stopped"]), ("done", False, 2, 14, True), r)

    def test_a_purchase_that_never_appears_is_not_repeated_for_ever(self):
        g, date = FakeGame(), [1000]
        self.go(g)
        status, apply = g.status, g.apply
        g.status = lambda: status() | {"date": date[0]}
        g.prices["sell"] = 0
        def lost(name, a, t):
            if name == "sell":
                del g.veh[a["vehicle"]]
            elif name != "buy" or a["engine"] < 3 or not any(v["parts"] for v in g.veh.values() if v["primary"] and v["parts"] > 3):
                apply(name, a, t)  # from the third part on the wagons do not appear
        g.apply = lost
        g.new(tile=plan()["stations"][0]["depot"], engine=9, primary=False)
        said = [self.builder(g).trains(plan(), 1) for _ in range(6)]
        self.assertEqual([r["status"] for r in said], ["uncertain"] * 2 + ["failed"] * 4, said)
        self.assertFalse([v for v in g.veh.values() if not v["primary"]])
        n = len(g.posts); b = self.builder(g); b.trains(plan(), 1); self.assertEqual((b.stuck, len(g.posts)), (True, n))
        date[0] += 365; g.apply = apply
        self.assertEqual(self.builder(g).trains(plan(), 2)["status"], "done")

    def test_train_budget(self):
        g = FakeGame()
        self.go(g)
        r = self.builder(g, budget=250_000).trains(plan(), 9)
        self.assertEqual((r["status"], len(r["trains"]), r["spent"]), ("budget", 2, 165_000))


class ClientChecks(unittest.TestCase):
    TOKEN = "test-token-0123456789"

    def serve(self, silent=False):
        srv = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(srv.close)

        def loop():
            conn, _ = srv.accept()
            with conn, conn.makefile("rwb") as f:
                if json.loads(f.readline()).get("token") != self.TOKEN:
                    return
                f.write(b'{"ok":true}\n')
                f.flush()
                for line in f:
                    if silent:
                        continue
                    q = json.loads(line)
                    f.write(json.dumps({"ok": q["op"] == "status", "company": 2, "error": "unknown op"}).encode() + b"\n")
                    f.flush()
        threading.Thread(target=loop, daemon=True).start()
        return srv.getsockname()[1]

    def client(self, port, token=TOKEN):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "token"
            p.write_text(token + "\n")
            c = BridgeClient(port, p, timeout=0.5)
        self.addCleanup(c.close)
        return c

    def test_login_query_and_error(self):
        c = self.client(self.serve())
        self.assertEqual(c.status()["company"], 2)
        self.assertRaisesRegex(BridgeError, "unknown op", c.engines)

    def test_wrong_token(self):
        self.assertRaisesRegex(BridgeError, "login failed", self.client, self.serve(), "wrong")

    def test_timeout_closes(self):
        c = self.client(self.serve(silent=True))
        self.assertRaises(BridgeError, c.status)
        self.assertRaisesRegex(BridgeError, "closed", c.status)


if __name__ == "__main__":
    unittest.main()
