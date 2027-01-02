"""Tests for the buttons of the live map (live_control.py and the POST side of live_view.py). No game is contacted."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

TMP = tempfile.TemporaryDirectory()
os.environ.update(BOT_DATA=TMP.name, OTTD_SERVER="127.0.0.1:3999", OTTD_COMPANY="3", OTTD_SERVER_PASSWORD="hunter-two", BOT_LINE_BUDGET="5000000",
                  BOT_RESERVE="1000000", OTTD_GAME_PID="0")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "trainbot"))
import config
import live_control as lc
import live_view

KEY = "AB" * 32
IN = {"in_game": True, "company": 2, "server_address": "127.0.0.1:3999", "public_key": KEY}


class Status(unittest.TestCase):
    def state(self, *a, **k):
        return lc.classify(*a, **k)["state"]

    def test_states(self):
        self.assertEqual(self.state(False, "none", {}, "", 0), "off")
        self.assertEqual(self.state(True, "none", {}, "", 5), "joining")
        self.assertEqual(self.state(True, "ok", IN, "", 5), "in")
        self.assertEqual(self.state(True, "ok", IN | {"company": 255}, "", 5), "joining")
        self.assertEqual(self.state(True, "ok", IN | {"server_address": "203.0.113.5:3979"}, "", 99), "refused")
        self.assertEqual(self.state(True, "ok", {"in_game": False}, "", 99), "refused")
        self.assertEqual(self.state(True, "busy", {}, "", 99), "busy")
        self.assertEqual(self.state(True, "busy", {}, "", 5, building=True), "busy")

    def test_not_allowed_gives_the_exact_command(self):
        with mock.patch.object(lc.config, "get", lambda k, d="": "yes" if k == "LIVE_VIEW_ONLY" else d):
            self.assertEqual(lc.classify(True, "ok", IN | {"company": 255}, "", 99)["state"], "watching")
        r = lc.classify(True, "ok", IN | {"company": 255}, "", 99)
        self.assertEqual((r["state"], r["command"]), ("refused", f"authorized_key add company:3 {KEY}"))
        self.assertEqual(lc.classify(True, "ok", IN | {"company": 255, "public_key": "x\nquit"}, "", 99)["command"], "")

    def test_reasons_from_the_client_log(self):
        self.assertIn("password is wrong", lc.log_reason("[t] dbg: [net:0] Server error 10: Wrong password"))
        self.assertIn("does not answer", lc.log_reason("[t] dbg: [net:0] Timeout while connecting to 127.0.0.1:3992"))
        self.assertEqual(lc.log_reason("all fine"), "")

    def test_clean(self):
        t = lc.clean(f"password hunter-two key {KEY}\n in C:\\Users\\someone\\data\\STOP")
        self.assertEqual(t, "password *** key *** in STOP")


class Output(unittest.TestCase):
    def test_price(self):
        est = '18:34:53 {"status": "dry_run", "dry_run": true, "estimate": {"cost": 237681, "todo": 489, "failures": []}, "built": 0}\n'
        out = "18:34:50 A - B - C try 0 222 tiles, houses [563, 521]\n" + est
        self.assertEqual(lc.read_price(out + "18:34:53 A - B - C dry run\n", "A", "B - C"), ("dry run", 237681))
        self.assertEqual(lc.read_price("18:34:53 A - B no route: no route found between A and B\n", "A", "B"), ("no route: no route found between A and B", None))
        self.assertEqual(lc.read_price(out, "A", "B - C"), (None, 237681))

    def test_explain(self):
        self.assertEqual(lc.explain("done"), ("done", "Finished"))
        self.assertEqual(lc.explain("todo")[0], "waiting")
        for s in ("budget", "town refuses X", "no route: too few people in reach: best site has 200", "uncertain", "KeyError: 'x'"):
            self.assertEqual(lc.explain(s)[0], "failed")
        self.assertIn("X", lc.explain("town refuses X")[1])

    def test_failure(self):
        self.assertEqual(lc.failure('12:00:00 {"status": "budget", "reason": "needs 5, has 4"}\n12:00:00 finished'), "needs 5, has 4")


class Actions(unittest.TestCase):
    def setUp(self):
        self.c = lc.Control(); self.c.bot = {"state": "in", "reason": "", "command": ""}
        self.c.towns = {"Halle": (5, 5, 100), "Ulft": (90, 90, 100)}; self.c.money = 9_000_000
        config.STOP.unlink(missing_ok=True)
        config.TOKEN_FILE.write_text("t" * 64)
        (config.DATA / "queue.json").write_text("[]")
        self.ran = []
        for name, new in (("look", lambda: None), ("settings", lambda: None), ("fleet", lambda plan, n: n * 100_000), ("bot_py", self.bot_py)):
            p = mock.patch.object(self.c, name, new); p.start(); self.addCleanup(p.stop)
        self.end = "done"

    def bot_py(self, *args, out="", timeout=0, **env):
        """What bot.py does with the queue, without a game."""
        self.ran.append((args, env)); folder = Path(env.get("BOT_DATA", config.DATA)); f = folder / "queue.json"
        q = json.loads(f.read_text()) if f.exists() else []
        if args[0] == "add":
            q.append({"id": len(q) + 1, "a": args[1], "b": args[2], "trains": int(args[3]), "state": "todo"}); f.write_text(json.dumps(q))
            return 0, f"queued as line {len(q)}\n"
        if "--build" in args:
            q[-1].update(state=self.end, spent=5); f.write_text(json.dumps(q)); return 0, '12:00:00 {"status": "failed", "reason": "too high"}\n12:00:00 finished'
        (folder / "plan_1.json").write_text(json.dumps({"stats": {"distance": 170}, "stations": [{"houses": 500}, {"houses": 600}]}))
        return 0, '12:00:00 {"status": "dry_run", "estimate": {"cost": 200000}}\n12:00:00 Halle - Ulft dry run\n'

    def act(self, name, **body):
        self.c.act(name, body)
        while self.c.job:
            time.sleep(.01)

    def queue(self):
        return json.loads((config.DATA / "queue.json").read_text())

    def test_price_never_touches_the_real_queue(self):
        self.act("price", a="Halle", b="Ulft", trains=4); o = self.c.offer
        self.assertEqual((o["ok"], o["total"], o["people"], o["distance"]), (True, 600_000, [5000, 6000], 170))
        self.assertEqual(self.queue(), [])
        self.assertTrue(all("--build" not in a and e["BOT_DATA"] != str(config.DATA) for a, e in self.ran))

    def test_build_needs_the_offer_and_uses_it_once(self):
        with self.assertRaises(lc.Refused):
            self.act("build", offer="anything")
        self.act("price", a="Halle", b="Ulft", trains=4); offer = self.c.offer["id"]
        with self.assertRaises(lc.Refused):
            self.act("build", offer="0" * 16)
        self.act("build", offer=offer)
        self.assertEqual([(j["a"], j["state"]) for j in self.queue()], [("Halle", "done")])
        with self.assertRaises(lc.Refused):
            self.act("build", offer=offer)

    def test_build_refused_when_halted_waiting_or_old(self):
        self.act("price", a="Halle", b="Ulft", trains=4); offer = self.c.offer["id"]
        self.act("halt"); self.assertTrue(config.STOP.exists())
        with self.assertRaises(lc.Refused):
            self.act("build", offer=offer)
        self.act("resume"); (config.DATA / "queue.json").write_text(json.dumps([{"id": 7, "a": "X", "b": "Y", "trains": 1, "state": "todo"}]))
        with self.assertRaises(lc.Refused):
            self.act("build", offer=offer)
        self.act("remove", line=7); self.assertEqual(self.queue(), [])
        self.c.offer["at"] -= lc.OFFER_TIME + 1
        with self.assertRaises(lc.Refused):
            self.act("build", offer=offer)
        self.assertFalse(any("--build" in a for a, _ in self.ran))

    def test_line_the_bot_never_started_is_not_left_waiting(self):
        self.end = "todo"; self.act("price", a="Halle", b="Ulft", trains=4); self.act("build", offer=self.c.offer["id"])
        self.assertEqual(self.queue()[0]["state"], "not started"); self.assertFalse(self.c.note["ok"])

    def test_failed_line_shows_the_reason(self):
        self.end = "failed"; self.act("price", a="Halle", b="Ulft", trains=4); self.act("build", offer=self.c.offer["id"])
        self.assertEqual(self.c.view()["queue"][0]["why"], "too high")

    def test_too_expensive(self):
        self.c.money = 1_500_000; self.act("price", a="Halle", b="Ulft", trains=4)
        self.assertFalse(self.c.offer["ok"]); self.assertIn("Not enough money", self.c.offer["reason"])

    def test_one_job_at_a_time_but_halt_always_works(self):
        go = threading.Event(); self.c.start_job("build", "building", lambda: go.wait(5) and None)
        for name, body in (("price", {"a": "Halle", "b": "Ulft", "trains": 1}), ("stop", {}), ("start", {}), ("resume", {})):
            with self.assertRaises(lc.Refused):
                self.c.act(name, body)
        self.c.act("halt", {}); self.assertTrue(config.STOP.exists()); go.set()

    def test_no_stop_or_resume_while_a_build_from_before_runs(self):
        (config.DATA / "queue.json").write_text(json.dumps([{"id": 1, "a": "X", "b": "Y", "trains": 1, "state": "building"}])); self.c.bot["state"] = "busy"
        for name in ("stop", "resume"):
            with self.assertRaises(lc.Refused):
                self.c.act(name, {})
        self.assertEqual(self.c.view()["queue"][0]["kind"], "building")

    def test_bad_input(self):
        for body in ({}, {"a": "Halle", "b": "Ulft"}, {"a": "Halle", "b": "Ulft", "trains": True}, {"a": "Halle", "b": "Ulft", "trains": "4"},
                     {"a": "Halle\n", "b": "Ulft", "trains": 4}, {"a": "H" * 101, "b": "Ulft", "trains": 4}, {"a": "Halle", "b": "Ulft", "trains": 4, "x": 1}, []):
            with self.assertRaises(ValueError):
                self.c.act("price", body)
        for a, b, n in (("Nowhere", "Ulft", 4), ("--build", "Ulft", 4), ("Halle", "Halle", 4), ("Halle", "Ulft", 0), ("Halle", "Ulft", 41)):
            with self.assertRaises(lc.Refused):
                self.c.act("price", {"a": a, "b": b, "trains": n})
        self.assertEqual(self.ran, [])


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = live_view.ThreadingHTTPServer(("127.0.0.1", 0), live_view.Page); cls.host = f"127.0.0.1:{cls.srv.server_port}"
        cls.patch = mock.patch.object(live_view.Page, "HOSTS", (cls.host,)); cls.patch.start()
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close(); cls.patch.stop()

    def ask(self, path, data=None, **headers):
        try:
            r = urllib.request.urlopen(urllib.request.Request(f"http://{self.host}{path}", data, headers), timeout=5)
            return r.status, r.read().decode(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), e.headers

    def halt(self, data=b"{}", **change):
        config.STOP.unlink(missing_ok=True)
        h = {"Origin": f"http://{self.host}", "Content-Type": "application/json", "X-Page-Key": live_view.control.token} | change
        code = self.ask("/do/halt", data, **{k: v for k, v in h.items() if v is not None})[0]
        return code, config.STOP.exists()

    def test_only_our_own_page_can_change_something(self):
        self.assertEqual(self.halt(), (200, True))
        for change, code in (({"X-Page-Key": None}, 403), ({"X-Page-Key": "x"}, 403), ({"Origin": None}, 403), ({"Origin": "null"}, 403), ({"Origin": "http://evil.example"}, 403),
                             ({"Host": "evil.example"}, 403), ({"Sec-Fetch-Site": "cross-site"}, 403), ({"Content-Type": "text/plain"}, 415),
                             ({"data": b"[" * 1900}, 400), ({"data": b"{"}, 400), ({"data": b'{"x":1}'}, 400), ({"data": b" " * 3000}, 413)):
            self.assertEqual(self.halt(**change), (code, False), change)
        self.assertEqual(self.ask("/do/halt")[0], 404)
        self.assertFalse(config.STOP.exists())

    def test_page_and_state_hold_no_secrets(self):
        code, page, headers = self.ask("/"); state = self.ask("/state")[1]
        self.assertEqual(code, 200); self.assertIn(live_view.control.token, page); self.assertNotIn("{{", page)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn(live_view.control.token, state)
        for secret in ("hunter-two", "t" * 64, TMP.name):
            self.assertNotIn(secret, page + state)
        self.assertEqual(self.ask("/", Host="evil.example")[0], 403)

    def test_page_never_builds_html_from_text(self):
        page = (lc.HERE / "live_view.html").read_text(encoding="utf-8")
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(bad, page)

    def test_read_only_without_a_bot(self):
        with mock.patch.object(live_view, "control", lc.Control()) as c:
            c.configured = False
            self.assertEqual(json.loads(self.ask("/state")[1])["control"], {"configured": False, "run": c.run_id})
            self.assertIn('name="key" content=""', self.ask("/")[1]); self.assertEqual(self.halt(**{"X-Page-Key": ""}), (403, False))
            self.assertEqual(self.halt(), (409, False))


if __name__ == "__main__":
    unittest.main()
