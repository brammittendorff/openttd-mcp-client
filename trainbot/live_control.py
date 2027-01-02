"""The buttons of the live map: start and stop the bot, price a line, build it. Used by live_view.py.
Every job runs bot.py or service.py as a separate program with a list of arguments, one job at a time."""
import json, os, re, secrets, shutil, subprocess, sys, threading, time
from pathlib import Path
import psutil
import config, service
from bridge_client import BridgeClient, BridgeError
from link import find_bot

HERE, ROOT, DATA = Path(__file__).resolve().parent, config.ROOT, config.DATA
EXE = config.EXE
PID_FILE, CLIENT_LOG = config.DATA / "bot.pid", config.DATA / "client.log"     # as in service.py
MAX_TRAINS, JOIN_TIME, OFFER_TIME = 40, 60, 900
SECRETS = [v for v in (config.get("OTTD_SERVER_PASSWORD"), config.get("OTTD_IDENTITY_FILE")) if v]


class Refused(Exception):
    """The request can't be done now. The text is shown on the page."""


def clean(text):
    """Program output for the page: one short line without passwords, tokens or folders."""
    for s in SECRETS:
        text = text.replace(s, "***")
    text = re.sub(r"\b[0-9A-Fa-f]{64}\b", "***", text)
    text = re.sub(r"[A-Za-z]:[\\/][^\"'<>|]*[\\/]", "", text)
    text = re.sub(r"(?<![\w/:])(?:/[^\"'<>|/\s]+)+/", "", text)
    return re.sub(r"\s+", " ", text).strip()[:300]


def log_reason(log):
    """Why the game client could not join, from the end of its log."""
    for line in reversed(log.splitlines()[-40:]):
        if m := re.search(r"Server error \d+: (.+)", line):
            t = clean(m[1])
            if "password" in t.lower():
                return "The server password is wrong. Correct OTTD_SERVER_PASSWORD in .env."
            if "revision" in t.lower() or "version" in t.lower():
                return "The server runs another version of OpenTTD. The bot needs 16.0."
            return f"The server said: {t}"
        if "Timeout while connecting" in line or "Could not connect" in line:
            return "The server does not answer. Is it running, and is OTTD_SERVER in .env right?"
    return ""


def playing(now=None):
    """True while `bot.py play` works in any window: it then keeps writing its log or its list of lines. A round can be silent for some minutes."""
    def at(f):
        try: return f.stat().st_mtime
        except OSError: return 0
    return (now or time.time()) - max(at(DATA / "play.log"), at(DATA / "play.json")) < 300


def classify(alive, link, status, log, age, building=False, plays=False):
    """Bot status for the page. link: 'ok', 'busy' (another program holds it), 'none' or 'bad'. plays: see playing()."""
    company = config.COMPANY + 1
    out = lambda state, reason="", command="": {"state": state, "reason": reason, "command": command}
    if config.get("LIVE_VIEW_ONLY").lower() in ("yes", "1", "true"):
        return out("watching", "This page only watches. The bot plays from another program, so it cannot be started or stopped here.")
    if not alive:
        return out("off", log)
    if link == "ok" and status.get("in_game"):
        if status.get("server_address") != config.SERVER:
            return out("refused", "The bot is on another server than OTTD_SERVER in .env.")
        if status.get("company") == config.COMPANY:
            return out("in")
        if age < 10:                                       # joins as a spectator first, then moves into the company
            return out("joining")
        key = str(status.get("public_key") or "")
        return out("refused", f"Company {company} does not allow the bot yet. Someone in the company can allow it in the game's list of players, "
                   "or the server host can type the command below. Then restart the bot.",
                   f"authorized_key add company:{company} {key}" if re.fullmatch(r"[0-9A-Fa-f]{64}", key) else "")
    if link == "busy" and building:
        return out("busy", "The bot is building.")
    if link == "busy" and plays:                           # before the log: an old message there must not offer a restart
        return out("busy", "The bot is playing by itself and uses its link to the game. Planning a line here has to wait.")
    if log:
        return out("refused", log)
    if age < JOIN_TIME:
        return out("joining")
    if link == "busy":
        return out("busy", "Another program is using the bot now, for example bot" + config.CMD + " in another window.")
    if link == "bad":
        return out("refused", "The bot does not accept this page's key. Stop the bot and start it again.")
    return out("refused", "The bot can't get into the game. Check the address and the password in .env.")


PLAIN = (("done", "Finished"), ("todo", "Waiting"), ("building", "Building"), ("interrupted", "Interrupted halfway. Check the line in the game."),
         ("not started", "Not built"), ("stopped", "Stopped halfway by the emergency stop. Check the line in the game."),
         ("uncertain", "The link to the game was lost halfway. Check the line in the game."), ("budget", "Too expensive: the money limit was reached"),
         ("refused", "The bot was not in the right game or company"), ("station blocked", "Something is in the way of a station"),
         ("no train slots left", "The company has no room for more trains"), ("gave up after", "Tried too long without finding a free route"),
         ("trains", "Track is built, but not all trains were bought"), ("failed", "The game refused a part of the line"))


def explain(state):
    """A queue state of bot.py -> (kind, plain English). kind: waiting, building, done or failed."""
    state = str(state)
    kind = {"done": "done", "todo": "waiting", "building": "building"}.get(state, "failed")
    if m := re.match(r"town refuses (.+)", state):
        return kind, f"The town council of {m[1]} does not allow building. Its opinion of the company is too low."
    if m := re.match(r"no route: (.+)", state):
        e = m[1]
        if p := re.search(r"too few people in reach: best site has (\d+)", e):
            return kind, f"Too few new people near a possible station (at most {int(p[1]):,}). People your stations already serve do not count."
        if p := re.search(r"no flat free station site within (\d+) tiles of (.+)", e):
            return kind, f"No flat, free place for a station near {p[2]}."
        return kind, "No free route between these towns."
    return kind, next((text for key, text in PLAIN if state.startswith(key)), clean(state))


def failure(output):
    """The game's own reason in the output of bot.py."""
    for row in reversed(output.splitlines()):
        if m := re.search(r'"reason": "((?:[^"\\]|\\.)*)"', row) or re.search(r'"error": "((?:[^"\\]|\\.)*)"', row):
            return clean(json.loads(f'"{m[1]}"'))
    return ""


def last_line(output):
    return clean((output.strip().splitlines() or ["no answer"])[-1])


def read_price(output, a, b):
    """Result and track cost from 'bot.py run'. Returns (state, cost or None)."""
    costs, state = re.findall(r'"estimate": \{"cost": (\d+)', output), None
    for row in output.splitlines():
        rest = row[9:]
        if re.match(r"\d\d:\d\d:\d\d ", row) and rest.startswith(f"{a} - {b} ") and not re.match(r"try \d", rest[len(f"{a} - {b} "):]):
            state = rest[len(f"{a} - {b} "):].strip()
    return state, int(costs[-1]) if costs else None


class Queue:
    """data/queue.json, shared with bot.py through the same lock file."""
    def __init__(self, folder):
        self.file, self.lock, self.last = folder / "queue.json", folder / "queue.lock", []

    def read(self):
        try:
            self.last = json.loads(self.file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.last = []
        except (OSError, ValueError):
            pass                                           # bot.py is writing it right now
        return self.last

    def update(self, fn):
        end = time.time() + 3
        while True:
            try:
                h = os.open(self.lock, os.O_CREAT | os.O_EXCL); break
            except (FileExistsError, PermissionError):
                if time.time() > end:
                    raise Refused("The queue is in use. Try again in a moment.")
                time.sleep(.05)
        try:
            q = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else []
            r = fn(q); self.file.write_text(json.dumps(q, indent=1), encoding="utf-8")
            return r
        finally:
            os.close(h); os.remove(self.lock)


class Control:
    def __init__(self):
        self.configured = bool(config.SERVER)
        self.run_id, self.token = secrets.token_hex(4), secrets.token_urlsafe(32)
        self.lock, self.link = threading.RLock(), threading.Lock()
        self.job = self.offer = self.note = None
        self.bot = {"state": "unknown", "reason": "", "command": ""}
        self.money, self.towns, self.towns_at, self.next = None, {}, 0, 0
        self.queue = Queue(DATA)

    # -- looking ----------------------------------------------------------
    def process(self):
        """The bot's own game client, or None."""
        return find_bot(EXE)

    def ask(self):
        """One short visit to the bot. Returns (link, status)."""
        try:
            with BridgeClient(port=config.PORT, token_file=config.TOKEN_FILE, timeout=3) as c:
                s = c.status()
                if s.get("in_game") and s.get("company") == config.COMPANY and s.get("server_address") == config.SERVER:
                    self.money = s.get("money")
                    if time.time() - self.towns_at > 120:
                        self.towns = {t["name"]: (*t["tile"], t["population"]) for t in c.call("towns")["towns"]}; self.towns_at = time.time()
                return "ok", s
        except (BridgeError, ValueError) as e:
            return ("busy" if "timed out" in str(e) else "bad" if "login failed" in str(e) else "none"), {}

    def look(self):
        """Refresh the bot status. The caller holds self.link."""
        p = self.process()
        try:
            log = log_reason(CLIENT_LOG.read_text(encoding="utf-8", errors="replace")) if p or PID_FILE.exists() else ""
        except OSError:
            log = ""
        try:
            age = time.time() - p.create_time() if p else 0
        except psutil.Error:
            p, age = None, 0
        link, s = self.ask() if p else ("none", {})
        self.bot = classify(bool(p), link, s, log, age, self.building(), playing())
        if self.bot["state"] in ("off", "refused"):
            self.towns, self.towns_at = {}, 0

    def watch(self):
        while True:
            if time.time() >= self.next and self.link.acquire(blocking=False):
                try:
                    self.look()
                except Exception as e:
                    self.bot = {"state": "off", "reason": f"Can't read the bot status ({type(e).__name__}).", "command": ""}
                finally:
                    self.link.release()
                self.next = time.time() + {"in": 10, "busy": 5}.get(self.bot["state"], 2)
            time.sleep(.5)

    def view(self):
        """Everything the page may know. Never a password, token or private key."""
        if not self.configured:
            return {"configured": False, "run": self.run_id}
        rows = []
        for j in self.queue.read()[-30:]:
            try:
                kind, text = explain(j["state"])
                if kind == "building" and not self.job and self.bot["state"] not in ("busy", "unknown"):
                    kind, text = "failed", "Interrupted halfway. Check the line in the game."
                rows.append({"id": j["id"], "a": j["a"], "b": j["b"], "trains": j["trains"], "kind": kind, "text": text,
                             "why": clean(str(j.get("why") or "")), "spent": j.get("spent")})
            except (KeyError, TypeError):
                pass
        job = self.job
        return {"configured": True, "run": self.run_id, "company": config.COMPANY + 1, "bot": self.bot, "playing": playing(), "stopped": config.STOP.exists(), "note": self.note,
                "job": {"kind": job["kind"], "text": job["text"], "seconds": round(time.time() - job["at"])} if job else None,
                "offer": self.offer, "queue": rows[::-1], "towns": len(self.towns), "max_trains": MAX_TRAINS}

    # -- doing ------------------------------------------------------------
    def start_job(self, kind, text, fn):
        """Run fn in the background. Only one job at a time."""
        with self.lock:
            if self.job:
                raise Refused(f"Please wait: {self.job['text']}")
            self.job, self.note = {"kind": kind, "text": text, "at": time.time()}, None

        def work():
            with self.link:
                try:
                    done = fn(); note = {"ok": True, "text": done, "kind": kind} if done else None
                except Refused as e:
                    note = {"ok": False, "text": str(e), "kind": kind}
                except Exception as e:
                    note = {"ok": False, "text": f"Something went wrong: {clean(f'{type(e).__name__}: {e}')}", "kind": kind}
                self.next = 0
                with self.lock:
                    self.job, self.note = None, note
        threading.Thread(target=work, daemon=True).start()

    def program(self, args, out, timeout=None, **env):
        """Run a program without a window and return its output. Output goes to a file: a pipe would stay open in the game client."""
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as f:
            p = subprocess.Popen(args, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, env={**os.environ, **env},
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                code = p.wait(timeout)
            except subprocess.TimeoutExpired:
                p.kill(); p.wait(); raise Refused("This took too long and was cancelled.")
        return code, out.read_text(encoding="utf-8", errors="replace")

    def script(self, what):
        code, text = self.program([service.PYTHON, str(service.FILE), what], DATA / "page_script.log", 60)
        if code:
            for part, plain in (("Copy .env.example", "There is no .env file yet. Copy .env.example to .env and fill it in."),
                                ("Build the client first", f"The bot's game client is missing (build/out/{EXE.name}). See Install in the README."),
                                ("already runs", "The bot is already running."), ("OTTD_COMPANY must", "OTTD_COMPANY in .env must be the company number."),
                                ("OTTD_IDENTITY_FILE does not", "The file in OTTD_IDENTITY_FILE does not exist.")):
                if part in text:
                    raise Refused(plain)
            raise Refused("The script failed. Its output is in data/page_script.log.")

    def bot_py(self, *args, out="page_job.log", timeout=60, **env):
        return self.program([sys.executable, str(HERE / "bot.py"), *args], DATA / out, timeout, **env)

    def building(self):
        return any(j.get("state") == "building" for j in self.queue.read())

    def working(self):
        """True while a build runs outside this page, for example one started before the page was restarted."""
        return self.bot["state"] in ("busy", "unknown") and self.building()

    def start(self):
        state = self.bot["state"]
        if not self.job and state not in ("off", "refused") and self.process():
            raise Refused("The bot is already running.")
        if not self.job and playing() and self.process():
            raise Refused("The bot is playing. Stop it first if you want to start it again.")

        def go():
            if self.process():
                self.script("stop")
            self.script("start"); self.bot = {"state": "joining", "reason": "", "command": ""}
        self.start_job("start", "starting the bot", go)

    def stop(self):
        if self.working():
            raise Refused("The bot is building. Use the emergency stop first, then stop the bot.")

        def go():
            self.script("stop"); self.offer = None
            self.bot = {"state": "off", "reason": "", "command": ""}
        self.start_job("stop", "stopping the bot", go)

    def halt(self):
        """Works at any moment, also during a job: bot.py checks this file before every command."""
        config.STOP.parent.mkdir(parents=True, exist_ok=True); config.STOP.touch()

    def resume(self):
        if self.working() or (self.job and self.job["kind"] == "build"):
            raise Refused("Please wait until the bot has stopped building.")
        config.STOP.unlink(missing_ok=True)

    def ready(self):
        """Inside a job: is the bot really there now?"""
        self.look()
        if self.bot["state"] != "in":
            raise Refused(self.bot["reason"] or "The bot is not in the company yet.")

    def price(self, a, b, trains):
        if self.bot["state"] != "in" and not self.job:
            raise Refused(self.bot["reason"] or "The bot is not in the company yet.")
        for t in (a, b):
            if t not in self.towns:
                raise Refused("Choose both towns from the list.")
        if a == b:
            raise Refused("Choose two different towns.")

        def go():
            self.offer = None; self.ready()
            self.settings()
            # A folder of its own: the real queue is never touched, so nothing here can ever be built by accident.
            box = DATA / "price"; box.mkdir(parents=True, exist_ok=True)
            for old in box.glob("*.json"):
                old.unlink()
            (box / "queue.lock").unlink(missing_ok=True); shutil.copyfile(config.TOKEN_FILE, box / "bridge_token.txt")
            env = {"BOT_DATA": str(box)}
            code, text = self.bot_py("add", a, b, str(trains), **env)
            if code:
                raise Refused(last_line(text))
            code, text = self.bot_py("run", timeout=300, **env)
            state, track = read_price(text, a, b)
            if code or state is None:
                raise Refused(last_line(text))
            offer = {"id": secrets.token_hex(8), "a": a, "b": b, "trains": trains, "at": time.time(), "ok": False, "reason": ""}
            if state != "dry run":
                offer["reason"] = explain(state)[1]
                if state.startswith("budget") and track:
                    offer["reason"] = f"The track costs about £{track:,}. That is more than your limit of £{config.BUDGET:,} for one line."
            else:
                plan = json.loads((box / "plan_1.json").read_text(encoding="utf-8")); fleet = self.fleet(plan, trains); total = track + fleet
                offer.update(track=track, fleet=fleet, total=total, distance=plan["stats"]["distance"], people=[s["houses"] * 10 for s in plan["stations"][:2]],
                             most=min(config.BUDGET * 3 // 2, max(config.BUDGET, track + trains * 140_000 + 60_000)))      # as in lines_base.line
                if total > offer["most"]:
                    offer["reason"] = f"This is more than the bot may spend on one line (£{offer['most']:,}). Use fewer trains or raise BOT_LINE_BUDGET in .env."
                elif self.money is None or self.money - total < config.RESERVE:
                    offer["reason"] = f"Not enough money. The bot always leaves £{config.RESERVE:,} in the company (BOT_RESERVE in .env)."
                else:
                    offer["ok"] = True
            self.offer = offer
        self.start_job("price", f"checking the price of {a} - {b}", go)

    def settings(self):
        """What .env leaves empty is decided from the state of the game."""
        import world
        with BridgeClient(port=config.PORT, token_file=config.TOKEN_FILE) as c:
            world.fill_settings(c)

    def fleet(self, plan, trains):
        """Price of the trains, asked from the game without buying."""
        import builder
        with BridgeClient(port=config.PORT, token_file=config.TOKEN_FILE) as c:
            r = builder.Builder(c, 0, company=config.COMPANY, server=config.SERVER, dry_run=True, stop_file=DATA / "price" / "STOP").trains(plan, trains)
        if "estimate" not in r:
            raise Refused("No train can be bought for this kind of track. Check BOT_RAILTYPE in .env.")
        return r["estimate"]["cost"]

    def build(self, offer):
        o = self.offer
        if not o or not o["ok"] or not secrets.compare_digest(o["id"], offer):
            raise Refused("Check the price first.")
        if time.time() - o["at"] > OFFER_TIME:
            self.offer = None; raise Refused("This price is too old. Check the price again.")
        if config.STOP.exists():
            raise Refused("The emergency stop is on. Allow building again first.")
        if w := next((j for j in self.queue.read() if j.get("state") == "todo"), None):
            raise Refused(f"{w['a']} - {w['b']} is still waiting in the queue and would be built too. Remove it first.")

        def go():
            self.offer = None; self.ready()
            code, text = self.bot_py("add", o["a"], o["b"], str(o["trains"]))
            m = re.search(r"queued as line (\d+)", text)
            if code or not m:
                raise Refused(last_line(text))
            code, text = self.bot_py("run", "--build", out="page_build.out", timeout=None)     # *.out also feeds "Working on"

            def finish(q):
                for j in q:
                    if j["id"] == int(m[1]):
                        if j["state"] == "todo":            # bot.py never came to it, so it must not be built later by surprise
                            j["state"] = "not started"; j["why"] = "The emergency stop was on." if config.STOP.exists() else last_line(text)
                        elif j["state"] not in ("done", "stopped"):
                            j["why"] = failure(text)
                        return dict(j)
            j = self.queue.update(finish)
            if j and j["state"] != "done":
                raise Refused(f"{o['a']} - {o['b']}: {explain(j['state'])[1]}")
            return f"{o['a']} - {o['b']} is finished."
        self.start_job("build", f"building {o['a']} - {o['b']}", go)

    def remove(self, line):
        def drop(q):
            for j in q:
                if j["id"] == line:
                    if j["state"] == "building" and (self.job or self.working()):
                        raise Refused("This line is being built now.")
                    q.remove(j); return
        self.queue.update(drop)

    ACTIONS = {"start": {}, "stop": {}, "halt": {}, "resume": {}, "price": {"a": str, "b": str, "trains": int}, "build": {"offer": str}, "remove": {"line": int}}

    def act(self, name, body):
        """One checked request from the page. Raises ValueError on anything unexpected."""
        want = self.ACTIONS[name]
        if not isinstance(body, dict) or set(body) != set(want) or any(type(body[k]) is not t for k, t in want.items()):
            raise ValueError("bad fields")
        if any(isinstance(v, str) and (not 0 < len(v) <= 100 or not v.isprintable()) for v in body.values()):
            raise ValueError("bad text")
        if name == "price" and not 1 <= body["trains"] <= MAX_TRAINS:
            raise Refused(f"Choose 1 to {MAX_TRAINS} trains.")
        if name == "build" and not body["offer"].isascii():
            raise ValueError("bad offer")
        if not self.configured:
            raise Refused("No bot is set up. Fill in .env first.")
        getattr(self, name)(**body)
