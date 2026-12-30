"""Tests for the keeper (watch.py), upkeep.py and link.py against a fake game. No real game or server is contacted."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ |= {"OTTD_SERVER": "127.0.0.1:3999", "OTTD_COMPANY": "3", "BOT_UPKEEP": "0", "BOT_STOPPED_DAYS": "90", "BOT_LOW_PROFIT": "1000"}
sys.path[:0] = [str(Path(__file__).resolve().parent.parent / "trainbot"), str(Path(__file__).resolve().parent)]
import config
import link
import routes
import upkeep
import watch
from bridge_client import BridgeError
from builder import Halt
from test_builder import LOCAL, FakeGame

DAY = upkeep.DAY


class FakeSystem:
    """A computer with a client and a server. `after` says what the client reports once started."""

    def __init__(self):
        self.t, self.pid, self.starts, self.stops, self.log = 0.0, None, [], 0, ""
        self.stop_file = self.user = False
        self.doors, self.state, self.after = "open", None, self.playing()
        self.start_log, self.started_ok = "", True

    @staticmethod
    def playing(**kw):
        return {"in_game": True, "networking": True, "company": 2, "server_address": LOCAL, "public_key": "abc"} | kw

    def now(self): return self.t
    def halted(self): return self.stop_file
    def user_stop(self): return self.user
    def running(self): return self.pid
    def log_text(self): return self.log
    def door(self): return self.doors

    def start(self):
        assert self.pid is None, "a second bot was started"
        self.starts.append(self.t)
        if self.started_ok:
            self.pid, self.state, self.log = 1, self.after, self.start_log
        return self.started_ok, "started"

    def stop(self):
        self.pid, self.stops = None, self.stops + 1

    def link(self, work):
        if self.state == "busy":
            return "busy"
        if self.state is None:
            raise BridgeError("no answer")
        return dict(self.state)


OFFLINE = {"in_game": False, "networking": False, "company": 255}


class WatchChecks(unittest.TestCase):
    def setUp(self):
        self.x, self.lines = FakeSystem(), []
        self.w = watch.Watch(self.x, self.lines.append)

    def run_for(self, seconds):
        end = self.x.t + seconds
        while self.x.t < end:
            self.x.t += max(1, self.w.step())

    def test_starts_and_comes_back_after_a_crash(self):
        self.run_for(60)
        self.assertEqual(len(self.x.starts), 1)
        self.x.pid = None
        self.run_for(60)
        self.assertEqual(len(self.x.starts), 2)

    def test_lost_connection(self):
        self.run_for(60)
        self.x.state = OFFLINE
        self.run_for(30)
        self.assertEqual(len(self.x.starts), 1)  # the client may still reconnect by itself
        self.run_for(60)
        self.assertEqual((len(self.x.starts), self.x.stops), (2, 1))

    def test_silent_client(self):
        self.run_for(60)
        self.x.state = None
        self.run_for(watch.SILENT + 60)
        self.assertEqual(len(self.x.starts), 2)

    def test_pauses_grow_and_shrink_again(self):
        self.x.started_ok = False
        self.run_for(5000)
        gaps = [round(b - a) for a, b in zip(self.x.starts, self.x.starts[1:])]
        self.assertEqual(gaps[:4], [10, 20, 40, 80])
        self.assertLessEqual(max(gaps), watch.MAX_PAUSE + 5)
        self.x.started_ok = True
        self.run_for(watch.MAX_PAUSE + watch.STEADY + 60)
        self.assertEqual(self.w.fails, 0)

    def test_server_offline_or_full_starts_nothing(self):
        for self.x.doors in ("offline", "full"):
            self.run_for(1000)
        self.assertEqual(self.x.starts, [])

    def gives_up(self, text, seconds=400):
        n = len(self.x.starts)
        with self.assertRaisesRegex(watch.End, text) as e:
            self.run_for(seconds)
        self.assertTrue(e.exception.final)
        self.assertEqual(len(self.x.starts), n)

    def test_kicked(self):
        self.run_for(60)
        self.x.state, self.x.log = OFFLINE, "dbg: Server error 12: You were kicked (with kick message)\ndbg: Kick message: no bots\x07\n"
        self.gives_up('kicked the bot. It said: "no bots"$')

    def test_kicked_before_the_pc_restarted(self):
        self.x.log = "Server error 12: You were kicked out of the game\n"
        self.gives_up("kicked")
        self.w = watch.Watch(self.x, self.lines.append, again=True)
        self.run_for(60)
        self.assertEqual(len(self.x.starts), 1)

    def test_banned(self):
        self.x.doors = "banned"
        self.gives_up("banned")

    def test_wrong_password(self):
        self.x.after, self.x.start_log = OFFLINE, "Server error 10: Wrong password\n"
        self.w.step()
        self.gives_up("password")

    def test_harmless_errors_are_tried_again(self):
        for n in (1, 3, 14, 17, 19):
            self.assertIsNone(watch.verdict(f"Server error {n}: whatever"))

    def test_company_not_allowed(self):
        self.x.after = FakeSystem.playing(company=255)
        self.w.step()
        self.gives_up("does not allow it.*company:3 abc")

    def test_wrong_server(self):
        self.x.after = FakeSystem.playing(server_address="127.0.0.1:1")
        self.w.step()
        self.gives_up("but .env says")

    def test_busy_link_is_left_alone(self):
        self.run_for(60)
        self.x.state = "busy"
        self.run_for(5000)
        self.assertEqual((len(self.x.starts), self.x.stops), (1, 0))

    def test_stop_file_holds_everything(self):
        self.x.stop_file = True
        self.run_for(500)
        self.assertEqual(self.x.starts, [])
        self.x.stop_file = False
        self.run_for(10)
        self.assertEqual(len(self.x.starts), 1)

    def test_stop_script_ends_the_keeper(self):
        self.run_for(60)
        self.x.pid, self.x.user = None, True
        with self.assertRaises(watch.End) as e:
            self.w.step()
        self.assertFalse(e.exception.final)


def train(i, **kw):
    return {"id": i, "primary": True, "tile": [5, 5], "order": 0, "last_station": 1, "stopped": False, "in_depot": False, "crashed": False,
            "speed": 100, "loading": False, "orders": 2, "profit": 0} | kw


class LookChecks(unittest.TestCase):
    def setUp(self):
        self.state = {"game": "g", "tick": 0, "trains": {}, "started": {}}

    def look(self, day, *trains, year=1):
        others = [train(100 + i, tile=[day, i], order=day % 2, last_station=day) for i in range(10)]
        go, notes = upkeep.look(self.state, {"tick": day * DAY, "year": year}, [*trains, *others], 90, 1000)
        return go, [(k, i) for k, i, _ in notes if (i or 0) < 100]

    def test_stopped_long_enough(self):
        t = train(1, stopped=True, speed=0)
        self.assertEqual(self.look(0, t), ([], [("stopped", 1)]))
        self.assertEqual(self.look(60, t)[0], [])
        self.assertEqual(self.look(90, t)[0], [1])

    def test_moved_in_between(self):
        self.look(0, train(1, stopped=True, speed=0))
        self.look(60, train(1, stopped=True, speed=0, tile=[9, 9]))
        self.assertEqual(self.look(100, train(1, stopped=True, speed=0, tile=[9, 9]))[0], [])

    def test_once_a_year(self):
        t = train(1, stopped=True, speed=0)
        self.state["started"]["1"] = 0
        self.look(10, t)
        self.assertEqual(self.look(200, t)[0], [])
        self.assertEqual(self.look(365, t)[0], [1])

    def test_unfinished_and_crashed_trains_are_left_alone(self):
        t = train(1, stopped=True, speed=0, orders=1), train(2, stopped=True, speed=0, crashed=True)
        self.look(0, *t)
        self.assertEqual(self.look(200, *t), ([], [("stopped", 1), ("crashed", 2)]))

    def test_many_at_once_look_deliberate(self):
        t = [train(i, stopped=True, speed=0) for i in range(1, 9)]
        self.look(0, *t)
        self.assertEqual(self.look(200, *t)[0], [])

    def test_stuck_and_lost(self):
        self.look(0, train(1, speed=0), train(2))
        self.assertEqual(self.look(100, train(1, speed=0), train(2, tile=[6, 5]))[1], [("stuck", 1)])
        self.assertIn(("lost", 2), self.look(210, train(1, speed=0), train(2, tile=[7, 5], profit=-50))[1])

    def test_low_income_over_a_year_change(self):
        for day, year, a, b in ((0, 1, 0, 0), (90, 1, 50, 4000), (180, 1, 100, 8000), (270, 2, 20, 2000), (365, 2, 40, 5000)):
            notes = self.look(day, train(1, profit=a, order=day), train(2, profit=b, order=day), year=year)[1]
        self.assertEqual(notes, [("low", 1)])
        self.assertEqual(self.state["trains"]["2"]["last"], 13000)


class UpkeepRuns(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for name, value in {"DATA": Path(d.name), "STOP": Path(d.name) / "STOP"}.items():
            p = mock.patch.object(config, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.g, self.day, self.lines = FakeGame(address=LOCAL), 0, []
        status = self.g.status
        self.g.status = lambda: status() | {"tick": self.day * DAY, "year": 2050, "map": [64, 64]}
        self.g.veh = {1: train(1, stopped=True, speed=0, in_depot=True)}
        self.way = True
        p = mock.patch.object(routes, "wake", lambda c, b, v: self.way and (b._start(v["id"]) or True))
        p.start()
        self.addCleanup(p.stop)

    def run_at(self, day, fix=True):
        self.day = day
        return upkeep.run(self.g, fix, self.lines.append)

    def test_dry_run_posts_nothing(self):
        self.run_at(0, False)
        self.run_at(100, False)
        self.assertEqual(self.g.posts, [])

    def test_starts_once_then_respects_the_player(self):
        self.run_at(0)
        self.run_at(100)
        self.assertEqual(self.g.posts, [("start_stop", {"vehicle": 1})])
        self.assertFalse(self.g.veh[1]["stopped"])
        self.g.veh[1]["stopped"] = True
        self.run_at(110)
        self.run_at(300)
        self.assertEqual(len(self.g.posts), 1)

    def test_stop_file(self):
        self.run_at(0)
        config.STOP.touch()
        self.run_at(100)
        self.assertEqual(self.g.posts, [])
        config.STOP.unlink()
        self.run_at(101)
        self.assertEqual(len(self.g.posts), 1)

    def test_lost_reply_is_never_repeated(self):
        self.run_at(0)
        real = self.g.cmd

        def broken(name, args, test=True):
            r = real(name, args, test)
            if not test:
                raise BridgeError("gone")
            return r
        self.g.cmd = broken
        self.run_at(100)
        self.g.veh[1]["stopped"] = True
        self.run_at(101)
        self.assertEqual(len(self.g.posts), 1)

    def test_wrong_company_or_server(self):
        self.run_at(0)
        self.g.address = "127.0.0.1:1"
        self.run_at(100)
        self.g.company = 5
        self.assertRaises(Halt, self.run_at, 101)
        self.assertEqual(self.g.posts, [])

    def test_older_save_forgets_what_did_not_happen(self):
        self.run_at(1000)
        self.run_at(1100)
        self.g.veh[1]["stopped"] = True
        self.run_at(500)
        self.run_at(600)
        self.assertEqual(len(self.g.posts), 2)


class LockChecks(unittest.TestCase):
    def test_other_process_and_crash(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "link.lock"
            code = f"import sys, time; sys.path.insert(0, {str(Path(link.__file__).parent)!r}); import link, pathlib; " \
                   f"k = link.Lock(pathlib.Path({str(path)!r})); k.__enter__(); print('ok', flush=True); time.sleep(60)"
            p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
            p.stdout.readline()
            with self.assertRaises(link.Busy), link.Lock(path):
                pass
            p.kill()
            p.communicate()
            with link.Lock(path, wait=5), self.assertRaises(link.Busy), link.Lock(path):
                pass


if __name__ == "__main__":
    unittest.main()
