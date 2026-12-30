"""Keeps the bot in the game. Restarts the client after a crash or a lost connection, but never argues with the server:
after a kick, a ban, a refused password or a company that does not allow the bot, it stops and says why.
"""
import contextlib
import re
import socket
import subprocess
import sys
import time

import config
import link
import bridge_client
import upkeep
from bridge_client import BridgeClient, BridgeError
from builder import Halt

HERE = config.DATA                                   # start_bot.ps1 keeps its files there too
EXE = config.ROOT / "build" / "out" / "openttd.exe"
STOPPED = HERE / "watch_stopped.txt"                 # why the keeper gave up; it stays off until `watch --again`
USER_STOP = HERE / "watch_stop"                      # made by stop_bot.ps1
FULL, FLOOD = 14, 15                                 # NetworkErrorCode: no room, and more commands waiting than the server allows
CHECK, FIRST_PAUSE, MAX_PAUSE = 15, 10, 600          # seconds
CONNECT, JOIN, SILENT, STEADY = 45, 300, 180, 600    # seconds
UPKEEP_EVERY = 60                                    # seconds, about 30 game days
# NetworkErrorCode in the 16.0 source. All other codes (lost connection, desync, full, too slow) are tried again.
FATAL = {5: "it uses NewGRFs the bot does not have", 6: "it does not authorise the bot", 8: "it runs another version of the game",
         10: "it refused the password (OTTD_SERVER_PASSWORD in .env)", 11: f"company {config.COMPANY + 1} cannot be joined there",
         12: "it kicked the bot", 13: "it says the bot cheats", 16: "it wants a password (OTTD_SERVER_PASSWORD in .env)", 20: "it does not accept the bot's name",
         21: "the bot is not on its list of allowed players", 22: "it wants another way to log in"}


class End(Exception):
    """The keeper is done. final: do not start again by itself, also not at the next sign-in."""

    def __init__(self, reason, final=True):
        super().__init__(reason)
        self.reason, self.final = reason, final


def said(log, code):
    return str(code) in re.findall(r"Server error (\d+):", log)


def verdict(log):
    """The reason to stay away according to client.log, or None."""
    for n in re.findall(r"Server error (\d+):", log):
        if int(n) in FATAL:
            kick = re.search(r"Kick message: (.*)", log)
            text = "".join(c for c in kick[1] if c.isprintable())[:200] if kick else ""
            return "The server refused the bot: " + FATAL[int(n)] + (f'. It said: "{text}"' if text else "")
    return None


class System:
    """Everything the keeper does outside its own head, so the tests can replace it."""
    now = staticmethod(time.monotonic)

    since, skip = 0, 0

    def begin(self):
        """From now on: an older stop.cmd or an older line in client.log is about another time."""
        self.since = time.time()
        try:
            self.skip = (HERE / "client.log").stat().st_size
        except OSError:
            self.skip = 0

    @contextlib.contextmanager
    def alone(self):
        """True while no keeper runs; it cannot start then either."""
        try:
            with link.Lock(HERE / "watch.lock"):
                yield True
        except link.Busy:
            yield False

    def keeping(self):
        with self.alone() as mine:
            return not mine

    def gave_up(self):
        return STOPPED.read_text(encoding="utf-8") if STOPPED.exists() and STOPPED.stat().st_mtime > self.since else ""

    def give_up(self, reason):
        STOPPED.write_text(reason, encoding="utf-8")

    def inside(self):
        try:
            s = self.link(lambda c: c.status())
        except (BridgeError, ValueError):
            return False
        return s != "busy" and s.get("in_game") and s.get("server_address") == config.SERVER and s["company"] == config.COMPANY

    def halted(self):
        return config.STOP.exists()

    def user_stop(self):
        return USER_STOP.exists() and USER_STOP.stat().st_mtime > self.since

    def running(self):
        """Pid of a client from this folder, also one whose bot.pid got lost."""
        p = link.find_bot(EXE)
        return p.pid if p else None

    def log_text(self):
        try:
            data = (HERE / "client.log").read_bytes()
            if len(data) < self.skip:                # a new log
                self.skip = 0
            return data[self.skip:].decode("utf-8", "replace")
        except OSError:
            return ""

    def door(self):
        """open, full, banned or offline. A server tells banned and surplus visitors so before they say anything."""
        host, port = config.SERVER.rsplit(":", 1)
        try:
            with socket.create_connection((host.strip("[]"), int(port)), 8) as s:
                s.settimeout(2)
                try:
                    head = s.recv(3)
                except OSError:
                    return "open"
        except OSError:
            return "offline"
        return {b"\x03\x00\x00": "full", b"\x03\x00\x01": "banned"}.get(head, "open")

    def script(self, name, *args):
        # Output goes to a file: the client inherits the handle, and with a pipe we would wait for it for ever.
        out = HERE / "watch_script.out"
        with out.open("wb") as f:
            code = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(config.ROOT / name), *args],
                                  stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, timeout=120,
                                  creationflags=subprocess.CREATE_NO_WINDOW).returncode
        lines = out.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        return code == 0, lines[0] if lines else ""

    def start(self):
        return self.script("start_bot.ps1")

    def stop(self):
        return self.script("stop_bot.ps1", "-Restart")

    def link(self, work):
        """Run work(client) when the link is free. Returns 'busy' while another bot command has it."""
        try:
            with link.Lock(config.DATA / "link.lock"), BridgeClient(port=config.PORT, token_file=config.TOKEN_FILE) as c:
                return work(c)
        except link.Busy:
            return "busy"


class Watch:
    def __init__(self, system, log, again=False):
        self.x, self.log = system, log
        self.trust = not again                       # is client.log about a try that still counts?
        self.fails, self.retry_at, self.first = 0, None, True
        self.up = self.down = self.odd = None        # since when in the game / not in the game / in a wrong company
        self.quiet, self.upkeep_at, self.told = None, 0, set()
        self.flooded, self.back = False, float("-inf")

    def say(self, key, text):
        if self.quiet != key:
            self.quiet = key
            self.log(text)

    def step(self):
        """One round. Returns how many seconds to wait; raises End when done."""
        if self.x.user_stop():
            raise End("stopped with stop.cmd", final=False)
        if self.x.halted():
            self.down = None
            self.say("halt", "data\\STOP exists: doing nothing until it is gone")
            return 2
        if not self.x.running():
            self.up = None
            return self.fail("the client is not running")
        try:
            s = self.x.link(lambda c: c.status())
        except (BridgeError, ValueError) as e:
            return self.wait(SILENT, f"the client does not answer ({e})")
        if s == "busy":
            self.say("busy", "another bot command uses the link, so only looking whether the client runs")
            self.down = None
            return CHECK
        if s.get("in_game") and s.get("networking"):
            return self.good(s)
        self.up = None
        if s.get("networking"):
            return self.wait(JOIN, "joining takes too long")
        if self.trust and (why := verdict(self.x.log_text())):
            raise End(why)
        return self.wait(CONNECT, "no connection to the server")

    def wait(self, limit, reason):
        """Give the client some time before calling it a failure."""
        now = self.x.now()
        if self.down is None:
            self.down = now
        return 3 if now - self.down < limit and self.retry_at is None else self.fail(reason)

    def good(self, s):
        now = self.x.now()
        self.down = self.retry_at = None
        self.first = False
        if s.get("server_address") != config.SERVER:
            raise End(f"The bot is on {s.get('server_address')}, but .env says {config.SERVER}")
        if s["company"] != config.COMPANY:
            if self.odd is None:                     # just joined: look once more before believing it
                self.odd = now
                return 5
            raise End(f"The bot is on the server, but company {config.COMPANY + 1} does not allow it. Someone in that company can allow it, or the "
                      f"server host can type: authorized_key add company:{config.COMPANY + 1} {s.get('public_key')}")
        self.odd = None
        if self.up is None:
            self.up = now
        self.say("up", f"in the game, company {config.COMPANY + 1}")
        if now - self.up >= STEADY:
            self.fails = 0
        if config.UPKEEP and now >= self.upkeep_at:
            self.upkeep_at = now + UPKEEP_EVERY
            self.look_after()
        return CHECK

    def look_after(self):
        try:
            notes = self.x.link(lambda c: upkeep.run(c, True, self.log))
        except (BridgeError, Halt, OSError, ValueError, KeyError) as e:
            return self.log(f"upkeep failed: {type(e).__name__}: {e}")
        if notes == "busy":
            return
        key = lambda k, i, text: (k, i, re.sub(r"\d+", "", text))
        now = {key(*n) for n in notes}
        for k, i, text in notes:
            if key(k, i, text) not in self.told:              # each problem once
                self.log(f"{upkeep.KINDS[k]}: train {i}: {text}" if i else text)
        self.told = now

    def fail(self, reason):
        """Out of the game: start again, after a pause that doubles every time."""
        text = self.x.log_text() if self.trust else ""
        if why := verdict(text):
            raise End(why)
        now = self.x.now()
        if self.retry_at is None:
            pause = 0 if self.first else min(MAX_PAUSE, FIRST_PAUSE * 2 ** min(self.fails, 10))
            if said(text, FULL) or reason.endswith(" full"):   # no pushing at the door: the next one in may be a person
                pause, reason = MAX_PAUSE, "the server is full"
            elif said(text, FLOOD):                  # an automatic rule of the server, not a person: once more, later and with fewer at a time
                if self.flooded:
                    raise End("The server says again that the bot sends too many commands")
                self.flooded, bridge_client.LIMIT = True, min(6, bridge_client.LIMIT)
                pause, reason = MAX_PAUSE, "the server says the bot sends too many commands"
            self.fails += not self.first
            self.first, self.retry_at = False, now + pause
            self.quiet = None
            self.log(f"{reason}; " + (f"trying again in {pause} s" if pause else "starting it"))
        if now < self.retry_at:
            return min(5, self.retry_at - now)
        self.retry_at = None
        door = self.x.door()
        if door == "banned":
            raise End("The server has banned the bot")
        if door != "open":
            return self.fail(f"the server is {door}")
        if self.x.halted() or self.x.user_stop():
            return 0
        if self.x.running():
            self.x.stop()
        ok, text = self.x.start()
        self.up = self.down = self.odd = None
        if not ok:
            return self.fail(f"start_bot.ps1: {text}")
        self.trust = True                            # start_bot.ps1 began a new client.log
        self.log(text)
        return 3


class Rejoin:
    """Brings `play --build` back into the game with the rules of the keeper above. rejoin(why) returns None when the bot is in again,
    or when data/STOP exists, and the reason when it must stay away."""

    def __init__(self, log, system=None):
        self.x, self.log = system or System(), log
        self.w = Watch(self.x, log)
        self.w.upkeep_at = float("inf")              # looking after trains is not wanted here
        self.x.begin()

    def __call__(self, why, sleep=time.sleep):
        w, x = self.w, self.x
        w.up = w.down = w.odd = w.quiet = None
        w.first = x.now() - w.back >= STEADY         # out again soon after coming back: pauses go on growing
        if w.first:
            w.fails = 0
        try:
            with x.alone() as mine:
                if not mine:
                    self.log("the keeper (bot.cmd watch) brings it back")
                while not x.halted():
                    if mine or not x.keeping():
                        pause = w.step()
                    else:                            # the keeper does the work and knows when to give up
                        pause = 5
                        if x.gave_up():
                            raise End(x.gave_up())
                        if x.inside():
                            w.up = x.now()
                    if w.up is not None:
                        break
                    sleep(min(pause, 5))
        except End as e:
            if e.final and x.running():
                x.stop()
            if e.final:
                x.give_up(e.reason)
            return e.reason
        w.back = x.now()
        bridge_client.forget(config.PORT)            # a new client: nothing waits any more
        return None


def main(again):
    if not config.SERVER or ":" not in config.SERVER:
        sys.exit("Set OTTD_SERVER to address:port in .env first (copy .env.example).")
    HERE.mkdir(exist_ok=True)
    config.DATA.mkdir(exist_ok=True)

    def log(text):
        line = time.strftime("%Y-%m-%d %H:%M:%S ") + str(text)
        with (HERE / "watch.log").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        print(line, flush=True)

    def tell(text):
        log(text)
        if sys.stdout is None:                       # started at sign-in, without a window
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, "OpenTTD train bot", 0x30)

    how = "Fix it, then use: bot.cmd watch --again"
    try:
        with link.Lock(HERE / "watch.lock"):
            if again:
                STOPPED.unlink(missing_ok=True)
            if STOPPED.exists():
                tell(f"Not started. {STOPPED.read_text(encoding='utf-8')}. {how}")
                return 2
            USER_STOP.unlink(missing_ok=True)
            x = System()
            w = Watch(x, log, again)
            log("watching")
            try:
                while True:
                    try:
                        pause = w.step()
                    except (OSError, subprocess.SubprocessError) as e:
                        log(f"{type(e).__name__}: {e}")
                        pause = CHECK
                    end = x.now() + pause
                    while (left := end - x.now()) > 0 and not x.user_stop():
                        time.sleep(min(1, left))
            except End as e:
                if not e.final:
                    log(e.reason)
                    return 0
                STOPPED.write_text(e.reason, encoding="utf-8")
                if x.running():
                    x.stop()
                tell(f"{e.reason}. {how}")
                return 2
            except KeyboardInterrupt:
                log("the keeper stopped; the bot itself stays in the game")
                return 0
    except link.Busy:
        sys.exit("The keeper already runs.")
