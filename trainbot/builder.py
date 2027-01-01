"""Carries out a railway plan through the bridge, with spending limits, a stop file and a command log.

Nothing is posted unless dry_run=False and every guard in Builder._guard passes, checked before each command.
"""
import json
import re
import time
from pathlib import Path

from bridge_client import BridgeError, Out, Slow

HERE = Path(__file__).parent
DIRS = [(-1, 0), (0, 1), (1, 0), (0, -1)]  # NE, SE, SW, NW
TILE_RAIL, TILE_ROAD, TILE_STATION, TILE_BRIDGE = 1, 2, 5, 9
# (track, edge the train leaves through) -> present-signal bit in m3 >> 4 (table/signal_data.h)
SIGNAL_BIT = {(0, 0): 8, (0, 2): 4, (1, 1): 8, (1, 3): 4, (2, 0): 8, (2, 3): 4,
              (3, 1): 2, (3, 2): 1, (4, 2): 4, (4, 3): 8, (5, 1): 1, (5, 0): 2}
SIGNAL_MASK = {0: 12, 1: 12, 2: 12, 3: 3, 4: 12, 5: 3}
VAIN = 3  # purchases that may fail to appear in one depot
TRANSIENT = re.compile(r"(train|vehicle|ship|aircraft) in the way|road works in progress|\(paused\?\)", re.I)
ALREADY = re.compile(r"already (built|flat)", re.I)


LATER = "stopped", "refused", "slow"  # no fault of what was tried: leave everything as it is and go on at another look

NOWHERE = 65535  # last_station of a train that has never been at one


def off(h, c):
    """Did this Halt come from outside, so that it says nothing about the work itself? Also when the link broke in the middle of it."""
    return h.status in LATER or getattr(c, "_sock", True) is None


class Halt(Exception):
    """Stops the build. status is one of: budget, stopped, refused, failed, uncertain, slow (the server is behind; go on at the next look)."""

    def __init__(self, status, reason, step=None, tile=None):
        super().__init__(reason)
        self.status, self.reason, self.step, self.tile = status, reason, step, tile


def is_loopback(address):
    host = (address or "").rsplit(":", 1)[0].strip("[]").lower()
    return host == "localhost" or host == "::1" or re.fullmatch(r"127\.\d+\.\d+\.\d+", host) is not None


def signal_cycles(track, facing):
    """A new one-way signal gets the higher bit of its pair; one cycle turns it round."""
    bit = SIGNAL_BIT.get((track, facing))
    if bit is None:
        raise ValueError(f"track {track} has no exit in direction {facing}")
    return 0 if bit in (8, 2) else 1


def command(step):
    """The bridge command for a plan step."""
    args = dict(step["args"])
    if step["name"] == "signal" and step.get("facing") is not None:
        args["cycles"] = signal_cycles(args["track"], step["facing"])
    return {"name": step["name"], "args": args}


def step_tiles(step):
    """Tiles a step touches: every tile of areas, both heads of a bridge."""
    a = step["args"]
    if "tile" not in a:
        return set()
    (x, y), end = a["tile"], a.get("end")
    if step["name"] == "station":
        w, h = (a["length"], a["platforms"]) if a["axis"] == 0 else (a["platforms"], a["length"])
        return {(i, j) for i in range(x, x + w) for j in range(y, y + h)}
    if step["name"] == "lower":  # corners of the land: every tile that touches them
        return {(i, j) for i in range(x - 1, end[0] + 1) for j in range(y - 1, end[1] + 1)}
    if end and step["name"] == "level":
        (x0, x1), (y0, y1) = sorted((x, end[0])), sorted((y, end[1]))
        return {(i, j) for i in range(x0, x1 + 1) for j in range(y0, y1 + 1)}
    return {(x, y)} | ({tuple(end)} if end else set())


class Builder:
    """
    budget: most this Builder may ever spend. reserve: cash that must remain in the company.
    company: company id that status() must report. server: exact "host:port" that status() must report as server_address.
    live: must also be True for any server that is not on this PC.
    """

    def __init__(self, client, budget, *, company=None, server=None, live=False, reserve=0, dry_run=True,
                 stop_file=HERE / "STOP", log_file=HERE / "build_log.jsonl", retries=20, retry_wait=1.0, appear_timeout=20.0,
                 poll=0.1):
        self.c, self.budget, self.company, self.server, self.live = client, budget, company, server, live
        self.reserve, self.dry_run = reserve, dry_run
        self.stop_file, self.log_file = Path(stop_file), Path(log_file)
        self.retries, self.retry_wait, self.appear_timeout, self.poll = retries, retry_wait, appear_timeout, poll
        self.spent = 0
        self.posted = 0
        self.stuck = False  # see _vain

    # -- safety -----------------------------------------------------------
    def _check_stop(self):
        if self.stop_file.exists():
            raise Halt("stopped", f"stop file present: {self.stop_file}")

    def _sleep(self, seconds):
        end = time.monotonic() + seconds
        while True:
            self._check_stop()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, 0.25))

    def _guard(self):
        """Refuse unless this is provably the right game and company. Unknown means no."""
        self._check_stop()
        if self.dry_run:
            raise Halt("refused", "dry run")
        s = self.c.status()
        if not s.get("in_game"):
            raise Halt("refused", "not in a game")
        if self.company is None or s.get("company") != self.company:
            raise Halt("refused", f"expected company {self.company}, the game reports {s.get('company')}")
        if s.get("networking"):
            address = s.get("server_address")
            if not address:
                raise Halt("refused", "the bridge does not report server_address, so the server cannot be verified")
            if address != self.server:
                raise Halt("refused", f"connected to {address}, expected {self.server}")
            if not is_loopback(address) and self.live is not True:
                raise Halt("refused", f"{address} is not a private test server and live was not set")
        if "money" not in s:
            raise Halt("refused", "company money unknown")
        return s

    def _afford(self, cost, money):
        if self.spent + cost > self.budget:
            raise Halt("budget", f"needs {cost}, spent {self.spent} of budget {self.budget}")
        if cost > 0 and money - cost < self.reserve:
            raise Halt("budget", f"needs {cost}, has {money}, reserve {self.reserve}")

    def _log(self, **row):
        with self.log_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), **row}, ensure_ascii=False) + "\n")

    def _post(self, cmd):
        """Test, check limits, post. Returns the reply; raises Halt on limits. A refused test is returned unposted."""
        test = self.c.cmd(cmd["name"], cmd["args"], test=True)
        if not test.get("ok"):
            return test
        cost = max(0, test.get("cost", 0))
        s = self._guard()
        self._afford(cost, s["money"])
        self._log(event="post", **cmd, cost=cost, company=s["company"], server=s.get("server_address"))
        self.spent += cost  # counted before sending: a lost reply may still have been carried out
        self.posted += 1
        try:
            r = self.c.cmd(cmd["name"], cmd["args"], test=False)
        except Slow as e:
            self.spent -= cost
            self.posted -= 1
            self._log(event="not_sent", error=str(e))
            raise Halt("slow", str(e)) from e
        except BridgeError as e:
            self._log(event="reply_lost", error=str(e))
            raise Halt("uncertain", f"no reply after posting {cmd['name']}: {e}") from e
        sent = bool(r.get("ok") and r.get("posted"))
        if sent:
            self.spent += max(0, r.get("cost", 0) - cost)
        else:
            self.spent -= cost
        self._log(event="reply", ok=sent, cost=r.get("cost"), error=r.get("error"))
        if r.get("ok") and not sent:
            return {"ok": False, "error": "the game did not accept the command (paused?)"}
        return r

    def _wait(self, check):
        end = time.monotonic() + self.appear_timeout
        while True:
            v = check()
            if v or type(v) is int:  # a vehicle can have number 0
                return v
            if time.monotonic() > end:
                return None
            self._sleep(self.poll)

    # -- what is already there ---------------------------------------------
    def _tile(self, xy):
        return self.c.tiles(xy[0], xy[1])[0]

    def _own_rail(self, t):
        return t[0] >> 4 == TILE_RAIL and t[3] & 0x1F == self._me()

    def _me(self):
        if self.company is None:
            self.company = self.c.status().get("company") if self.dry_run else None
        return self.company

    def exists(self, step):
        """True when the result of a step is already on the map."""
        n, a = step["name"], step["args"]
        if n == "station":
            w, h = (a["length"], a["platforms"]) if a["axis"] == 0 else (a["platforms"], a["length"])
            return any(s["tile"] == list(a["tile"]) and s["w"] == w and s["h"] == h or [*a["tile"], w, h] in s.get("parts", []) for s in self.c.stations()) \
                and self._tile(a["tile"])[0] >> 4 == TILE_STATION
        if n == "level":
            (x0, x1), (y0, y1) = sorted((a["tile"][0], a["end"][0])), sorted((a["tile"][1], a["end"][1]))
            return len({(t[7], t[8]) for t in self.c.tiles(x0, y0, x1 - x0 + 1, y1 - y0 + 1)}) == 1 \
                and self._tile(a["tile"])[7] == 0
        if n == "lower":
            return self._tile(a["tile"])[1] <= step["to"]
        t = self._tile(a["tile"])
        rail, kind = self._own_rail(t), t[6] >> 6
        if n in ("track", "track_line", "remove_track"):
            def has(r):
                return self._own_rail(r) and r[6] >> 6 < 2 and bool(r[6] >> a["track"] & 1)
            if n == "remove_track":
                return not has(t)
            return has(t) and (n == "track" or has(self._tile(a["end"])))
        if n == "depot":
            return rail and kind == 3 and t[6] & 3 == a["dir"]
        if n == "signal":
            if not rail or kind != 1:
                return False
            present = t[4] >> 4 & SIGNAL_MASK[a["track"]]
            if step.get("facing") is None:
                return present != 0
            return present == SIGNAL_BIT[(a["track"], step["facing"])]
        if n == "clear":
            return t[0] >> 4 == 0
        if n in ("bridge", "tunnel"):
            def head(r):
                return r[0] >> 4 == TILE_BRIDGE and r[3] & 0x1F == self._me() and bool(r[6] & 0x80) == (n == "bridge")
            if not head(t):
                return False
            if n == "tunnel":
                return True
            dx, dy = a["end"][0] - a["tile"][0], a["end"][1] - a["tile"][1]
            d = DIRS.index(((dx > 0) - (dx < 0), (dy > 0) - (dy < 0)))
            e = self._tile(a["end"])
            return head(e) and t[6] & 3 == d and e[6] & 3 == (d + 2) % 4
        raise ValueError(f"unknown step {n}")

    def _joined(self, step):
        """True when a station was built, but the game made it part of one that was there: waiting or trying again does not help."""
        return step["name"] == "station" and self._tile(step["args"]["tile"])[0] >> 4 == TILE_STATION and not self.exists(step)

    def _forbidden(self, step):
        """Plain track on a road tile would make a level crossing, which is never wanted."""
        if step["name"] in ("track", "track_line"):
            tiles = [step["args"]["tile"]] + ([step["args"]["end"]] if "end" in step["args"] else [])
            return any(self._tile(t)[0] >> 4 == TILE_ROAD for t in tiles)
        return False

    # -- track ------------------------------------------------------------
    def estimate(self, steps):
        """Dry-run all steps. Failures on tiles an earlier step changes cannot be judged yet and are only counted."""
        todo = [(i, s) for i, s in enumerate(steps) if not self.exists(s)]
        results = []
        for i in range(0, len(todo), 200):
            self._check_stop()
            results += self.c.test_many([command(s) for _, s in todo[i:i + 200]])
        touched, cost, later, failures = set(), 0, 0, []
        for (i, s), r in zip(todo, results, strict=True):
            tiles = step_tiles(s)
            if self._forbidden(s):
                failures.append({"step": i, "name": s["name"], "tile": s["args"]["tile"], "error": "would make a level crossing"})
            elif r.get("ok"):
                cost += max(0, r.get("cost", 0))
            elif ALREADY.search(r.get("error", "")):
                pass
            elif tiles & touched or TRANSIENT.search(r.get("error", "")):
                later += 1
            else:
                failures.append({"step": i, "name": s["name"], "tile": s["args"]["tile"], "error": r.get("error")})
            touched |= tiles
        return {"cost": cost, "todo": len(todo), "existing": len(steps) - len(todo), "unpriced": later, "failures": failures}

    def _build_step(self, i, step):
        """Build one step; returns 'existing' or 'built'."""
        tile = step["args"].get("tile")
        cmd, error, sent = command(step), None, 0
        for attempt in range(self.retries + 1):
            self._check_stop()
            if self.exists(step):
                return "built" if sent else "existing"
            if attempt:
                self._sleep(self.retry_wait)
            if self._forbidden(step):
                raise Halt("failed", "would make a level crossing", i, tile)
            r = self._post(cmd)
            error = r.get("error", "")
            if r.get("ok"):
                sent += 1
                if self._wait(lambda: self.exists(step) or self._joined(step)):
                    if self._joined(step):
                        raise Halt("failed", "the station became part of another one", i, tile)
                    return "built"
                error = "posted but did not appear"
                if sent >= 3:
                    break
            elif ALREADY.search(error):
                # A signal or level step can be "already" done without matching exactly; trust only the map.
                if step["name"] == "level" or self.exists(step):
                    return "existing"
                raise Halt("failed", error, i, tile)
            elif not TRANSIENT.search(error) and "paused" not in error:
                raise Halt("failed", error, i, tile)
        raise Halt("failed", error or "gave up", i, tile)

    def build(self, plan):
        """Estimate, then (when not a dry run) build all steps. Always returns a report, never half-raises."""
        steps = plan["steps"]
        out = {"status": "dry_run", "dry_run": self.dry_run, "built": 0, "existing": 0}
        try:
            est = out["estimate"] = self.estimate(steps)
            if est["failures"]:
                f = est["failures"][0]
                raise Halt("failed", f["error"], f["step"], f["tile"])
            if est["cost"] > self.budget:
                raise Halt("budget", f"estimate {est['cost']} exceeds budget {self.budget}")
            if not self.dry_run:
                self._guard()
                for i, s in enumerate(steps):
                    out[self._build_step(i, s)] += 1
                out["status"] = "done"
        except Halt as h:
            out.update(status=h.status, reason=h.reason, step=h.step, avoid=h.tile)
        except BridgeError as e:
            out.update(status="refused" if isinstance(e, Out) else "uncertain", reason=str(e))
        out["spent"] = self.spent
        return out

    # -- trains -----------------------------------------------------------
    def _cargo(self, label):
        """The number of a cargo in this climate, or None."""
        return next((q["id"] for q in self.c.call("cargos")["cargos"] if q["label"] == label), None)

    def choose(self, railtype, length, pass_cargo=None, mail_cargo=None):
        """
        Fastest engine for the rail type, and passenger and mail wagons for it. Without numbers the cargoes are looked up by their label.
        Wagons: the fastest (0 = no limit), then the largest.
        """
        usable = [e for e in self.c.engines() if e["railtypes"] >> railtype & 1]
        engines = [e for e in usable if not e["wagon"] and e["speed"]]

        def wagon(cargo):
            w = [e for e in usable if e["wagon"] and e["cargo"] == cargo and e["capacity"]]
            return max(w, key=lambda e: (e["speed"] or 1 << 30, e["capacity"]), default=None)
        if not engines:
            raise Halt("failed", f"no engine available for rail type {railtype}")
        pax = wagon(self._cargo("PASS") if pass_cargo is None else pass_cargo)
        mail = wagon(self._cargo("MAIL") if mail_cargo is None else mail_cargo)
        if not pax:
            raise Halt("failed", f"no passenger wagon available for rail type {railtype}")
        return {"engine": max(engines, key=lambda e: (e["speed"], -e["cost"])), "pax": pax, "mail": mail, "max_parts": 2 * length}

    @staticmethod
    def wagon_list(pick, engine_parts):
        """Every vehicle in the original set is half a tile long. About one wagon in five carries mail."""
        n = max(0, pick["max_parts"] - engine_parts)
        mail = max(1, n // 5) if pick["mail"] and n > 1 else 0
        return [pick["pax"]] * (n - mail) + [pick["mail"]] * mail

    def _vehicle(self, vid):
        return next((v for v in self.c.vehicles() if v["id"] == vid), None)

    def _vain(self, depot, reason=None, clear=False):
        """Purchases in this depot that did not appear, kept in a file because a halt ends the program. After VAIN of them the loose wagons
        are sold and the depot buys nothing for a year: whatever is wrong there, buying again would only cost money."""
        f, key, today = self.log_file.with_name("purchases.json"), f"{depot[0]} {depot[1]}", self.c.status().get("date", 0)
        rows = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        n, day = rows.get(key, (0, today))
        if clear or not 0 <= today - day < 365:
            n = 0
        if reason:
            n += 1
        if (rows.get(key) or [0])[0] != n:
            rows[key] = [n, today]
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows), encoding="utf-8")
            tmp.replace(f)
        if n < VAIN:
            return
        self.stuck = True
        if reason:
            for v in self.c.vehicles():
                if not v["primary"] and list(v["tile"]) == list(depot):
                    self._post({"name": "sell", "args": {"vehicle": v["id"]}})
            print(f"{reason}. That happened {n} times in the depot at {tuple(depot)}, so its loose wagons are sold and nothing more is bought there for a year.", flush=True)
        raise Halt("failed", f"{n} purchases in the depot at {tuple(depot)} did not appear, so it buys nothing for a year")

    def _buy(self, cmd, found):
        """Post one purchase and wait for `found`. Never repeated after a timeout: that could buy twice."""
        depot = cmd["args"].get("tile") if cmd["name"] in ("buy", "clone") else None
        if depot:
            self._vain(depot)
        for attempt in range(self.retries + 1):
            if attempt:
                self._sleep(self.retry_wait)
            r = self._post(cmd)
            if r.get("ok"):
                got = self._wait(found)
                if got is None:
                    reason = f"{cmd['name']} was posted but its result did not appear"
                    if depot:
                        self._vain(depot, reason)
                    raise Halt("uncertain", reason)
                if depot:
                    self._vain(depot, clear=True)
                return got
            if not TRANSIENT.search(r.get("error", "")):
                raise Halt("failed", r.get("error"), tile=cmd["args"].get("tile"))
        raise Halt("failed", r.get("error"), tile=cmd["args"].get("tile"))

    def _start(self, vid):
        v = self._vehicle(vid)
        if v and v["stopped"]:  # the command is a toggle
            self._buy({"name": "start_stop", "args": {"vehicle": vid}},
                      lambda: (u := self._vehicle(vid)) and not u["stopped"])

    def _arrival(self, depot, engine=None, like=None):
        """Ask this before a purchase: it returns the check that finds the new train in this depot, for _buy.

        The number alone does not tell: a renewal can free one between the list and the purchase and the game gives it to the new train, and
        a train that is renewed in this depot gets a new one. So the train must be of the right type, stopped and without orders; a copy
        (like: the id of its original) has the orders of the original from the start. With a number that was there before it must not have
        stood in this depot, and a copy must never have been at a station: else a train of its line that has just come in would pass for it."""
        depot, was = list(depot), {v["id"]: v for v in self.c.vehicles()}
        src = was.get(like, {})
        engine, orders, stops = src.get("engine", engine), src.get("orders", 0), src.get("stops", [])

        def new(v):
            if not v["primary"] or list(v["tile"]) != depot or v["engine"] != engine or not v["stopped"] or v["crashed"]:
                return False
            if v["orders"] != orders or v.get("stops", stops) != stops:
                return False
            old = was.get(v["id"])
            return not old or list(old["tile"]) != depot and (like is None or v.get("last_station") == NOWHERE)
        return lambda: next((v["id"] for v in self.c.vehicles() if new(v)), None)

    def _first_train(self, depot, pick, stops, full_load):
        at = [v for v in self.c.vehicles() if v["tile"] == depot]
        # Finish a train an interrupted run left behind: stopped in this depot, without its full orders. Orders to other stations: another line's.
        calls = [q["args"].get("station") if isinstance(q, dict) else q for q in stops if not isinstance(q, dict) or q["name"] == "order_station"]
        left = [v for v in at if v["primary"] and v["stopped"] and not v["crashed"]
                and v["engine"] == pick["engine"]["id"] and v["orders"] < len(stops)
                and v.get("stops", []) == calls[:len(v.get("stops", []))]]
        if left:
            vid = left[0]["id"]
        else:
            vid = self._buy({"name": "buy", "args": {"tile": depot, "engine": pick["engine"]["id"]}},
                            self._arrival(depot, pick["engine"]["id"]))
        parts = self._vehicle(vid)["parts"]
        # A resumed train may already have wagons; only its bare engine length (1, or 2 when dual-headed) is known when new.
        engine_parts = parts if not left else min(parts, 2)
        wagons = self.wagon_list(pick, engine_parts)[parts - engine_parts:]
        for w in wagons:
            def loose():
                return next((v["id"] for v in self.c.vehicles()
                             if not v["primary"] and v["tile"] == depot and v["engine"] == w["id"]), None)
            # New wagons join a loose chain of the same type, so look for the chain rather than a new id.
            wid = loose()
            if wid is None:
                wid = self._buy({"name": "buy", "args": {"tile": depot, "engine": w["id"]}}, loose)
            have = self._vehicle(vid)["parts"]
            # "to" is the front engine: wagons go in behind it and the rear head of a dual-headed engine stays last.
            self._buy({"name": "attach", "args": {"vehicle": wid, "to": vid}},
                      lambda: (u := self._vehicle(vid)) and u["parts"] > have)
        for pos in range(self._vehicle(vid)["orders"], len(stops)):
            stop = stops[pos] if isinstance(stops[pos], dict) else {"name": "order_station", "args": {"station": stops[pos], "full_load": full_load}}
            self._buy({"name": stop["name"], "args": {**stop["args"], "vehicle": vid, "position": pos}},
                      lambda: (u := self._vehicle(vid)) and u["orders"] > pos)
        self._start(vid)
        return vid

    def trains(self, plan, count, *, template=None, full_load=False, pass_cargo=None, mail_cargo=None, stops=None):
        """Buy `count` trains at the first station's depot; `template` is an existing train to copy.

        stops: orders as bridge commands without vehicle and position; the two stations when left out.
        """
        out = {"status": "dry_run", "dry_run": self.dry_run, "trains": []}
        try:
            a, b = plan["stations"][:2]
            depot = list(a["depot"])
            pick = self.choose(plan["railtype"], min(a["length"], b["length"]), pass_cargo, mail_cargo)
            wagons = self.wagon_list(pick, 2)
            each = pick["engine"]["cost"] + sum(w["cost"] for w in wagons)
            out["estimate"] = {"cost": each * count, "each": each, "engine": pick["engine"]["name"],
                               "wagons": [w["name"] for w in wagons]}
            if self.dry_run or count < 1:
                return out | {"spent": self.spent}
            self._guard()
            if self.spent + each > self.budget:
                raise Halt("budget", f"one train costs about {each}, spent {self.spent} of budget {self.budget}")
            ids = {tuple(t): s["id"] for s in self.c.stations() for t in (*(p[:2] for p in s.get("parts", [])), s["tile"])}
            missing = [s["town"] for s in (a, b) if tuple(s["tile"]) not in ids]
            if missing:
                raise Halt("failed", f"station not built yet: {missing}")
            first = template
            if first is None:
                first = self._first_train(depot, pick, stops or [ids[tuple(a["tile"])], ids[tuple(b["tile"])]], full_load)
                out["trains"].append(first)
            while len(out["trains"]) < count:
                vid = self._buy({"name": "clone", "args": {"tile": depot, "vehicle": first, "share": True}},
                                self._arrival(depot, like=first))
                out["trains"].append(vid)
                self._start(vid)
            out["status"] = "done"
        except Halt as h:
            out.update(status=h.status, reason=h.reason, avoid=h.tile)
        except BridgeError as e:
            out.update(status="refused" if isinstance(e, Out) else "uncertain", reason=str(e))
        out["spent"] = self.spent
        return out


def build_plan(client, plan, budget, dry_run=True, **options):
    """Dry-run or build a plan's track. options are those of Builder; use one Builder to share a budget with trains."""
    return Builder(client, budget, dry_run=dry_run, **options).build(plan)
