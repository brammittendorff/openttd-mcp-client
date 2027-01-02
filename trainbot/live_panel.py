"""What the menu of the live map shows, from the files the bot keeps in its data folder. Used by live_view.py. It only reads.
Names come from other players: they go to the page as plain text."""
import json, re, time
import config
from live_control import clean

DAY = 74                                  # ticks in a game day, as in jams.py
STUCK = 8                                 # days of standing still before a train counts as stuck, as in jams.py
SHOWN = 60                                # most rows of one kind of problem that go to the page
GONE = ("moved", "given up", "parked")    # lines that the bot has replaced or never finished
STATES = {"running": "Running", "building": "Being built", "waiting": "Waiting", "ending": "Ending", "closing": "Source closed", "moving": "Moving to a main line",
          "moved": "Moved to another line", "given up": "Given up", "parked": "Not in use"}
CARGO = {"PASS": "Passengers", "LVST": "Livestock", "GRAI": "Grain", "IORE": "Iron ore", "STEL": "Steel", "VALU": "Valuables", "OIL_": "Oil", "GOOD": "Goods", "WHEA": "Wheat",
         "RUBR": "Rubber", "FRUT": "Fruit", "FRVG": "Fruit", "MAIZ": "Maize", "CORE": "Copper ore", "WATR": "Water", "DIAM": "Diamonds", "PAPR": "Paper", "SUGR": "Sugar", "TOYS": "Toys",
         "BATT": "Batteries", "SWET": "Sweets", "TOFF": "Toffee", "COLA": "Cola", "CTCD": "Candyfloss", "BUBL": "Bubbles", "PLST": "Plastic", "FZDR": "Fizzy drinks"}
JAMS = {"broken": "a train does not find its station", "ring": "trains wait for each other", "head-on": "trains meet head-on on single track", "dead end": "a train cannot turn",
        "signal": "a train waits at a signal although the track ahead is free", "stalled": "a train waits for a full load and gets no cargo", "queue": "more trains than there is cargo for",
        "station": "the station is full", "stopped": "a stopped train stands in the way", "junction": "the junction is too busy"}      # as jams.CAUSES, which is slow to load
FIRST = ("trouble", "queue", "way out", "dead end", "rating", "no train waits", "rails", "bends", "left")  # what costs most comes first
_files = {}


def read(name, make=json.loads, empty=None):
    """A file of the data folder, read again only when it has changed. The last good answer stays while the bot is writing it."""
    f = config.DATA / name
    try:
        s = f.stat(); mark = s.st_mtime_ns, s.st_size
        if name not in _files or _files[name][0] != mark: _files[name] = mark, make(f.read_text(encoding="utf-8", errors="replace"))
    except FileNotFoundError: _files.pop(name, None)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError): pass
    got = _files.get(name)
    return got[1] if got else empty


def cargo(label): return CARGO.get(label, str(label).strip("_").capitalize())
def spot(p): return [p["x"], p["y"]] if p else None
def lines(): return [q for q in (read("play.json") or {}).get("lines", []) if isinstance(q, dict) and "id" in q and "a" in q and "b" in q]
def title(q): return f"{q['a']} - {q['b']}"


def owners():
    """{train id: line}, as the bot wrote it down at its last look at the lines."""
    return {int(i): q for q in lines() if q.get("state") not in GONE for i in q.get("earned") or {}}


def name(v): return v.get("name") or f"Train {v['number']}"
def goods(v): return ", ".join(cargo(k) for k in v["cargo"])


def condition(v):
    """What a train does now, in a word or two."""
    if v["crashed"]: return "Crashed"
    if v["stopped"]: return "In depot" if v["hidden_in_depot_or_tunnel"] else "Stopped"
    if v["lost"]: return "Lost"
    if v["order"]["type"] == "loading": return "Loading"
    return "Running" if v["speed_kmh"] else "Waiting"


def trains(seen):
    """One short row for every train. The page sorts them and shows a part."""
    if seen.get("trains") is None: return {"trains": None}
    own, rows = owners(), []
    for v in seen["trains"]:
        q, load = own.get(v["id"]), v["cargo"].values()
        rows.append([v["id"], name(v), condition(v), title(q) if q else "", v["order"].get("station") or "", v["speed_kmh"], sum(c["loaded"] for c in load), sum(c["capacity"] for c in load),
                     goods(v), v["profit_this_year"], v["profit_last_year"], v["age_years"], v["max_age_years"], v["reliability_pct"]])
    return {"trains": rows}


def _plan(text):
    p = json.loads(text)
    return {"distance": p.get("stats", {}).get("distance"), "stations": [[s.get("platforms"), s.get("length")] for s in p.get("stations", [])]}


def plan(q): return read(f"line_{q['id']}.json", _plan) or {"distance": None, "stations": []}


def made(q, seen):
    """What the source made last month and how much of it was collected, or None. A number is used again after an industry closes, so the name must fit."""
    i = (seen.get("industries") or {}).get(q.get("src")); label = (seen.get("cargos") or {}).get(q.get("cargo"))
    if not i or not (i["name"] == q["a"] if i["name"] else str(q["a"]).startswith(i["town"] or "?")): return None
    return next(([p["last_month"], p["transported_pct"]] for p in i["produces"] if p["cargo"] == label), None)


def line_rows(seen):
    """The lines of the bot, those that work first."""
    have = {v["id"]: v for v in seen.get("trains") or []}; places = {s["id"]: s for s in seen.get("stations") or []}; rows = []
    for q in lines():
        ids = [have[int(i)] for i in q.get("earned") or {} if int(i) in have]; ends = [places.get(i) for i in q.get("stations") or []]
        label = (seen.get("cargos") or {}).get(q.get("cargo")); at = ends[0]["cargo"].get(label) if ends and ends[0] else None; m = made(q, seen)
        rows.append({"id": q["id"], "name": title(q), "cargo": cargo(label) if label else "", "state": STATES.get(q.get("state"), str(q.get("state"))), "over": q.get("state") in GONE,
                     "trains": q.get("trains"), "profit": sum(v["profit_this_year"] for v in ids) if ids else None, "last": sum(v["profit_last_year"] for v in ids) if ids else None,
                     "expected": q.get("expected"), "distance": plan(q)["distance"], "since": (q.get("started") or [None])[0], "made": m and m[0], "moved": m and m[1],
                     "rating": at and at["rating_pct"], "waiting": at and at["waiting"], "trouble": str(q.get("trouble") or q.get("reason") or ""),
                     "ends": [spot(s["location"]) for s in ends if s and s["location"]]})
    return {"lines": sorted(rows, key=lambda r: (r["over"], -(r["profit"] or 0))), "wait": seen.get("stations") is None and seen.get("trains") is not None}


def station_rows(seen):
    """Our own stations, the lowest rating first. Stations that only unload have no rating and come last."""
    if seen.get("stations") is None: return {"stations": None, "wait": seen.get("trains") is not None}
    notes, use, size, rows = read("stations.json") or {}, {}, {}, []
    for q in lines():
        if q.get("state") in GONE: continue
        p = plan(q)["stations"]
        for k, i in enumerate(q.get("stations") or []):
            use.setdefault(i, []).append((k, q))
            if k < len(p) and not (k and q.get("hook")): size.setdefault(i, p[k])            # the plan of a branch does not describe the far station
    for s in seen["stations"]:
        here, shape = use.get(s["id"], []), (notes.get(str(s["id"])) or {}).get("shape") or {}; platforms, length = size.get(s["id"]) or (None, None)
        into = {(q["src"], q["cargo"]): made(q, seen) for k, q in here if k}; known = [m[0] for m in into.values() if m]
        rows.append({"id": s["id"], "name": s["name"], "xy": spot(s["location"]), "cargo": sorted(([cargo(k), g["waiting"], g["rating_pct"]] for k, g in s["cargo"].items()), key=lambda g: g[2]),
                     "platforms": platforms, "length": length, "most": len(shape["stages"][-1]) if shape.get("stages") else None, "lines": len(here),
                     "trains": sum(q.get("trains") or 0 for _, q in here), "sources": len(into), "coming": sum(known) if known else None})
    return {"stations": sorted(rows, key=lambda r: (not r["cargo"], r["cargo"][0][2] if r["cargo"] else 0, r["name"] or ""))}


def urgent(rows):
    """The list of what is wrong, clogged stations first and what nobody collects last; of the same kind the oldest first."""
    kind = lambda k: next((i for i, f in enumerate(FIRST) if k.startswith(f + " ")), 0)
    return [r for _, r in sorted(rows.items(), key=lambda q: (kind(q[0]), q[1]["since"]))]


def _faults(text):
    """faults.json -> the real faults and, apart from them, cargo that nobody collects: that is only a chance."""
    rows = json.loads(text)["list"]; split = lambda left: urgent({k: r for k, r in rows.items() if k.startswith("left ") == left})
    row = lambda r: {"text": r["text"], "sub": "Since {}-{:02}".format(*r["since"]), "xy": [int(m[1]), int(m[2])] if (m := re.search(r"at \((\d+), (\d+)\)", r["text"])) else None}
    return [(len(f), [row(r) for r in f[:SHOWN]]) for f in (split(False), split(True))]


def problems(seen):
    """Everything that is wrong now, in groups. 'all' also counts what 'rows' leaves out."""
    groups, add = [], lambda key, head, n, rows: groups.append({"key": key, "head": head, "all": n, "rows": rows[:SHOWN]})
    m = read("jams.json") or {}; m = m if str(m.get("game", "")).startswith(f"{config.SERVER} {config.COMPANY} ") else {}       # not of an earlier game
    days, own, out = lambda since: max(0, m.get("tick", 0) - since) // DAY, owners(), []
    for v in seen.get("trains") or []:
        how, r, why = condition(v), (m.get("trains") or {}).get(str(v["id"])) or {}, ""
        if how == "Crashed": why = "has crashed"
        elif how == "Lost": why = "is lost" + (f", for {d} days" if r.get("lost") and (d := days(r["lost"])) else "")
        elif how == "Stopped": why = "is stopped on the track"
        elif how == "Waiting" and r.get("still") and days(r["since"]) >= STUCK and list(r["at"]) == spot(v["location"]): why = f"has stood still for {days(r['since'])} days"
        if why: out.append({"text": f"{name(v)} {why}", "sub": title(own[v["id"]]) if v["id"] in own else "", "train": v["id"], "rank": ("Crashed", "Lost", "Stopped", "Waiting").index(how)})
    add("trains", "Trains", len(out), sorted(out, key=lambda r: r["rank"]))
    jams = [{"text": f"{j.get('place')}: {JAMS.get(j.get('kind'), j.get('kind'))}", "sub": f"For {days(j['first'])} days" if "first" in j else "", "xy": j.get("tile")} for j in m.get("jams", []) if not j.get("cleared")]
    add("jams", "Traffic jams", len(jams), jams)
    bad = [{"text": f"{title(q)}: {q['trouble']}"} for q in lines() if q.get("trouble") and q.get("state") not in GONE]; add("lines", "Lines in trouble", len(bad), bad)
    wrong, left = read("faults.json", _faults) or [(0, [])] * 2
    add("faults", "Found by the monthly check", *wrong); add("left", "Cargo that nobody collects", *left)
    return {"groups": groups}


def worries(seen): return sum(g["all"] for g in problems(seen)["groups"] if g["key"] != "left")


def _years(text):
    """history.jsonl -> [year, result, finished] of the last ten years. Rows of an earlier game are left out."""
    rows = []
    for line in text.splitlines():
        try: r = json.loads(line); at = r["year"], r["month"]; r["income"] - r["costs"]
        except (ValueError, KeyError, TypeError): continue                 # half written
        if rows and at < (rows[-1]["year"], rows[-1]["month"]): rows = []
        rows.append(r)
    out = {}
    for r in rows:
        out[r["year"]] = [r["year"], r["income"] - r["costs"], False]
        if r["year"] - 1 in out and r.get("result_last_year") is not None: out[r["year"] - 1] = [r["year"] - 1, r["result_last_year"], True]
    return sorted(out.values())[-10:]


def years(): return read("history.jsonl", _years) or []


def log_file():
    """(time, file) of the text output of the bot that changed last: play.log (bot.cmd play with its output in a file), another *.out, or the log of bot.cmd watch."""
    files = []
    for f in [config.DATA / "play.log", config.DATA / "watch.log", *config.DATA.glob("*.out")]:
        try: files.append((f.stat().st_mtime, f)) if f.name != "client.out" else None
        except OSError: pass
    return max(files, default=(0, None), key=lambda x: x[0])


def log(most=200, size=48_000):
    """The latest lines, the newest first."""
    at, f = log_file(); rows, cut = [], False
    if not f: return {"file": "", "age": 0, "lines": []}
    try:
        with open(f, "rb") as h:
            cut = h.seek(0, 2) > size; h.seek(-size if cut else 0, 2 if cut else 0); rows = h.read().decode("utf-8", "replace").splitlines()
    except OSError: pass
    return {"file": f.name, "age": max(0, round(time.time() - at)), "lines": [t for r in rows[cut:][-most:] if (t := clean(r))][::-1]}      # the first one is cut in half


DULL = re.compile(r"^\S+ (fault|ratings? )|does not join|: 0 routes to look at")      # lists that say nothing about what the bot is doing


def doing():
    """The latest thing the bot said it did: [time, text, seconds since the bot wrote anything]. None when it has been silent for ten minutes."""
    r = log(most=400)
    return next(([t[:8], t[9:], r["age"]] for t in r["lines"] if re.match(r"\d\d:\d\d:\d\d \S", t) and not DULL.search(t)), None) if r["file"] and r["age"] <= 600 else None


TABS = {"trains": trains, "lines": line_rows, "stations": station_rows, "problems": problems, "log": lambda seen: log()}
