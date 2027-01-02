"""Live view of the train bot: python live_view.py, then open http://127.0.0.1:8765
Reads the player's own game client (or the bot's, see player_game.py) and the bot's log files. The buttons on the page (live_control.py) work only when .env names a server.
Only reachable from this PC. Changes need a POST from this page with its random key."""
import glob, hmac, io, json, os, re, secrets, threading, time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import numpy as np
from PIL import Image
import config, live_panel
from live_control import Control, Refused
from live_panel import urgent  # noqa: F401  (used by the tests)

HERE = Path(__file__).resolve().parent
LIVE, SERVER, ME = config.DATA, config.SERVER, config.COMPANY
PORT = int(config.get("LIVE_VIEW_PORT", "8765"))
LABEL = {"track": "Laid track", "signal": "Placed signals", "bridge": "Built bridges", "tunnel": "Dug tunnels", "lower": "Lowered land", "station": "Built station parts", "depot": "Built a depot",
         "clear": "Cleared tiles", "buy": "Bought engines and wagons", "attach": "Coupled wagons", "clone": "Bought trains", "start_stop": "Started trains",
         "order_station": "Set orders", "remove_track": "Removed track", "statue": "Built a statue", "depot_order": "Sent trains to depot", "to_depot": "Sent trains to depot", "check_up": "Sent trains for a check-up", "convert": "Converted track to maglev", "sell": "Sold old trains", "level": "Levelled land", "tree": "Planted trees"}
state = {"ok": False, "error": "Starting"}
png = b""
builds, feed = deque(maxlen=4000), deque(maxlen=60)
seq, lock = 0, threading.Lock()
seen, asked = {}, 0          # the game as read last, for the menu; when somebody last opened a tab that needs stations and industries
control = Control()


def tiles(args):
    return [v for v in args.values() if isinstance(v, list) and len(v) == 2 and all(isinstance(i, int) for i in v)]


def add_event(d, bot):
    """One bot log row -> map flashes and a feed line."""
    global seq
    if d.get("event") == "reply":
        if not d.get("ok"):
            with lock:
                feed.appendleft({"t": d["time"][11:19], "bot": bot, "text": "Refused: " + str(d.get("error"))[:120], "n": 1, "at": 0, "bad": True, "xy": None})
        return
    if d.get("server") != SERVER:
        return
    cmds = d.get("cmds") or ([d] if d.get("event") == "post" else [])
    at = datetime.fromisoformat(d["time"]).timestamp()
    with lock:
        for c in cmds:
            name, ts = c["name"], tiles(c.get("args") or {})
            for x, y in ts:
                seq += 1
                builds.append((seq, x, y, name, at))
            text = LABEL.get(name, name.replace("_", " ").capitalize())
            old = next((f for f in list(feed)[:12] if f["text"] == text and f["bot"] == bot and at - f["at"] < 8), None)
            if old:
                old["n"] += 1; old["at"] = at; old["t"] = d["time"][11:19]; old["xy"] = ts[0] if ts else old["xy"]
            else:
                feed.appendleft({"t": d["time"][11:19], "bot": bot, "text": text, "n": 1, "at": at, "bad": False, "xy": ts[0] if ts else None})


def follow_logs():
    """Tail every bot log. Existing logs start near their end, new ones at the beginning."""
    pos, first = {}, True
    while True:
        for f in glob.glob(str(LIVE / "build_log_*.jsonl")):
            try:
                size = os.path.getsize(f)
                if f not in pos or size < pos[f]:
                    pos[f] = max(0, size - 60_000) if first else 0
                if size == pos[f]:
                    continue
                with open(f, "rb") as h:
                    h.seek(pos[f]); raw = h.read()
                end = raw.rfind(b"\n") + 1          # keep a half-written line for next time
                pos[f] += end
                bot = re.search(r"(\d+)\.jsonl$", f).group(1)
                for line in raw[:end].splitlines():
                    try:
                        add_event(json.loads(line), bot)
                    except (ValueError, KeyError, TypeError):
                        pass                          # first line after a seek is usually cut in half
            except OSError:
                pass
        first = False
        time.sleep(.4)


def is_bot(name):
    """The bot has a normal name; service.py keeps it in this file. The server adds " #1" when the name is taken."""
    try: m = re.search(r'^\s*client_name\s*=\s*"?([^"\r\n]+)', (config.DATA / "client" / "private.cfg").read_text("utf-8-sig"), re.M)
    except OSError: m = None
    return bool(name) and (re.sub(r" #\d+$", "", name) == m[1].strip() if m else "bot" in name.lower())


def current_lines():
    """What each active bot is busy with, from its text output."""
    out = []
    for f in LIVE.glob("*.out"):
        try:
            if time.time() - f.stat().st_mtime > 600:
                continue
            rows = f.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
        except OSError:
            continue
        for r in reversed(rows):
            if m := re.match(r"(\S+) == (.+? - .+?) (done|failed|trains|no |town refuses|gave up|station blocked|stopped|refused|uncertain|budget|hold|\w+Error)", r):
                out.append({"line": m[2], "status": "Finished" if m[3] == "done" else "Stopped" if m[3] == "stopped" else "Failed", "t": m[1]}); break
            if m := re.match(r"(\S+) (.+ - .+) try \d+ (\d+) tiles", r):
                out.append({"line": m[2], "status": f"Building, {m[3]} tiles", "t": m[1]}); break
            if m := re.match(r"(\S+) (CONVERT|grow|STATUES|GROW added) (.{0,90})", r):
                out.append({"line": {"CONVERT": "Maglev conversion", "STATUES": "Statues"}.get(m[2], "Extra trains"), "status": f"{n[1]} trains bought for £{int(n[2]) / 1e6:.1f}M" if (n := re.match(r"(\d+) spent (\d+)", m[3])) else "Running", "t": m[1]}); break
    return sorted(out, key=lambda x: x["t"], reverse=True)[:4]


def draw_map(G):
    """Make the picture of the map. Returns the corners of our own network, or None."""
    global png
    raw = G.raw_map(); sy, sx = raw.shape[:2]
    t, owner = raw[..., 0] >> 4, raw[..., 4] & 31
    img = np.empty((sy, sx, 3), np.uint8)
    h = np.minimum(raw[..., 1], 15).astype(np.uint8)
    img[...] = np.stack([27 + h, 31 + h, 28 + h], -1)
    for k, col in ((2, (52, 52, 52)), (3, (96, 92, 84)), (4, (30, 40, 31)), (5, (74, 74, 74)), (6, (24, 36, 52)), (8, (84, 74, 58)), (1, (72, 72, 72))):
        img[t == k] = col
    img[(t == 1) & (owner == ME)] = (51, 140, 237)
    for y, x in np.argwhere((t == 9) & (owner == ME)):       # our bridges: colour the whole span between both ends
        img[y, x] = (51, 140, 237)
        m5 = int(raw[y, x, 7]); dx, dy = ((-1, 0), (0, 1), (1, 0), (0, -1))[m5 & 3]
        if m5 & 0x80 and (dx > 0 or dy > 0):
            for n in range(1, 130):
                xx, yy = x + dx * n, y + dy * n
                if not (0 <= xx < sx and 0 <= yy < sy):
                    break
                img[yy, xx] = (51, 140, 237)
                if t[yy, xx] == 9 and raw[yy, xx, 7] & 0x80 and (raw[yy, xx, 7] & 3) == (m5 & 3) ^ 2:
                    break
    img[(t == 5) & (owner == ME)] = (140, 194, 250)
    b = io.BytesIO(); Image.fromarray(img).save(b, "PNG"); png = b.getvalue()
    ours = np.isin(t, (1, 5, 9)) & (owner == ME); xs, ys = np.flatnonzero(ours.any(0)), np.flatnonzero(ours.any(1))
    return [int(v) for v in (xs[0], ys[0], xs[-1], ys[-1])] if len(xs) else None


def books(c):
    """What came in and went out of our company: [[what, this year, last year], ...]."""
    both, out = (c["this_year"], c["last_year"]), []
    for text, keys in (("Income from trains", ("train_income",)), ("Other income", ("road_income", "aircraft_income", "ship_income")),
                       ("Running costs", ("train_running", "road_running", "aircraft_running", "ship_running", "property")), ("Loan interest", ("loan_interest",)),
                       ("Building", ("construction",)), ("New vehicles", ("new_vehicles",)), ("Other", ("other",))):
        row = [sum(y.get(k) or 0 for k in keys) for y in both]
        if any(row): out.append([text, *row])
    return out


def read_game():
    global state, seen
    G, slow, map_at, near_at, far_at, extra, ver, box, near = None, 0, 0, 0, 0, {}, 0, None, {}
    while True:
        start = time.time()
        try:
            if G is None:
                from player_game import Game      # skips the bot's own copy of the game
                G = Game(); near, near_at, far_at = {"cargos": G.cargos()}, 0, 0
            if start - slow > 5:
                comp = []
                for c in G.companies():
                    y, last, q = c["this_year"], c["last_year"], c["last_quarter"] or {}
                    comp.append({"id": c["id"], "name": c["name"], "money": c["money"], "loan": c["loan"], "trains": c["vehicles"]["train"], "planes": c["vehicles"]["aircraft"],
                                 "profit": sum(y.values()) - (y.get("construction") or 0) - (y.get("new_vehicles") or 0),
                                 "last_profit": sum(last.values()) - (last.get("construction") or 0) - (last.get("new_vehicles") or 0),
                                 "score": q.get("performance")})
                extra = {"date": G.date(), "companies": comp, "bots": [c["name"] for c in G.clients() if c["company"] == ME and is_bot(c["name"])][:1],
                         "towns": [[t["name"], t["location"]["x"], t["location"]["y"], t["population"]] for t in sorted(G.towns(), key=lambda t: -t["population"])[:45]],
                         "books": next((books(c) for c in G.companies() if c["id"] == ME), []), "years": live_panel.years(), "problems": live_panel.worries(seen)}
                slow = start
            if start - map_at > 12:
                box = draw_map(G); map_at = start; ver += 1
            if start - asked < 30 and start - near_at > 10:          # only while somebody looks at them: a large map has thousands
                near["stations"] = [q for q in G.stations() if q["owner_id"] == ME]; near_at = start
                if start - far_at > 60:
                    near["industries"] = {i["id"]: i for i in G.industries()}; far_at = start
            vs = G.vehicles(ME, "train"); seen = {**near, "trains": vs}
            tr = [[v["id"], v["location"]["x"], v["location"]["y"], v["speed_kmh"], sum(c["loaded"] for c in v["cargo"].values()), sum(c["capacity"] for c in v["cargo"].values()),
                   v["profit_this_year"], v["order"].get("station") or "", v["order"]["type"], live_panel.condition(v), live_panel.name(v), live_panel.goods(v)] for v in vs]
            state = {"ok": True, "map": ver, "box": box, "trains": tr, "now": current_lines(), "stopped": (LIVE / "STOP").exists(), **extra}
        except Exception as e:                      # game closed or restarted: keep the page up and try again
            G = None; seen = {}; state = {"ok": False, "retry": True, "error": f"Can't read the game ({type(e).__name__}). " + ("Is the bot started?" if config.VIEW == "bot" else "Is OpenTTD open and in the session?")}
            time.sleep(4)
        time.sleep(max(.1, 1 - (time.time() - start)))


class Page(BaseHTTPRequestHandler):
    timeout = 15
    HOSTS = (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def do_GET(self):
        if self.headers.get("Host") not in self.HOSTS:          # another website that points its name at this PC
            return self.reply(b"", "text/plain", 403)
        path = self.path.split("?")[0]
        if path == "/":
            nonce = secrets.token_urlsafe(16)
            html = (HERE / "live_view.html").read_text(encoding="utf-8").replace("{{key}}", control.token if control.configured else "").replace("{{nonce}}", nonce)
            return self.reply(html.encode(), "text/html; charset=utf-8", csp=f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
                              "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        if path == "/map.png":
            return self.reply(png, "image/png")
        if path == "/towns":
            return self.json([[n, *t] for n, t in sorted(control.towns.items())])
        if path == "/state":
            m = re.search(r"since=(\d+)", self.path); since = int(m[1]) if m else 0
            with lock:
                now = time.time(); new = [[s, x, y, n, round(now - at, 1)] for s, x, y, n, at in builds if s > since][-1500:]
                body = {**state, "me": ME, "builds": new, "seq": seq, "feed": list(feed)}
            return self.json({**body, "doing": live_panel.doing(), "control": control.view()})
        if path.startswith("/panel/") and (make := live_panel.TABS.get(path[7:])):       # one tab of the menu; the page asks only for the one it shows
            global asked
            if path[7:] in ("lines", "stations"):
                asked = time.time()
            return self.json(make(seen))
        self.reply(b"", "text/plain", 404)

    def do_POST(self):
        """The only way to change something: this page's address, its key, JSON, a known action and exactly its fields."""
        h, name = self.headers, self.path.removeprefix("/do/")
        size = h.get("Content-Length") or ""
        if not re.fullmatch(r"[0-9]{1,4}", size) or int(size) > 2000:
            return self.json({"error": "Wrong size."}, 413)
        raw = self.rfile.read(int(size))                         # read first: Windows drops the answer when input is left unread
        if h.get("Host") not in self.HOSTS or h.get("Origin") not in [f"http://{a}" for a in self.HOSTS] or h.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            return self.json({"error": "Not allowed."}, 403)
        if not hmac.compare_digest((h.get("X-Page-Key") or "").encode("utf-8", "replace"), control.token.encode()):
            return self.json({"error": "This page is out of date. Reload it."}, 403)
        if not self.path.startswith("/do/") or name not in control.ACTIONS:
            return self.json({"error": "Unknown action."}, 404)
        if (h.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return self.json({"error": "JSON only."}, 415)
        try:
            control.act(name, json.loads(raw.decode("utf-8")))
        except Refused as e:
            return self.json({"error": str(e)}, 409)
        except (ValueError, RecursionError):
            return self.json({"error": "That is not a valid request."}, 400)
        except OSError as e:
            return self.json({"error": f"Could not write a file ({type(e).__name__})."}, 500)
        self.json({"ok": True, "control": control.view()})

    def json(self, body, code=200):
        self.reply(json.dumps(body, ensure_ascii=False).encode("utf-8", "replace"), "application/json; charset=utf-8", code)

    def reply(self, body, kind, code=200, csp="default-src 'none'; frame-ancestors 'none'"):
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                     ("X-Frame-Options", "DENY"), ("Referrer-Policy", "no-referrer"), ("Cross-Origin-Resource-Policy", "same-origin"), ("Content-Security-Policy", csp)):
            self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Page)
    for f in (follow_logs, read_game, *([control.watch] if control.configured else [])):
        threading.Thread(target=f, daemon=True).start()
    print(f"Live view: http://127.0.0.1:{PORT}  (Ctrl+C to stop)", flush=True)
    srv.serve_forever()
