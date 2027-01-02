"""Looks after the trains: starts trains that were left standing and reports the ones that do badly.

It only ever posts start_stop. It never sells, removes, builds or pays for anything.
The link does not tell when a train stopped, whether it is lost or what it earned last year, so every look is remembered
in data/upkeep.json and compared with the next one. Time is counted in game days, so a paused game does not count.
"""
import json
import os

import builder
import config
import jams
import routes

DAY, YEAR = 74, 365 * 74      # ticks
STILL_DAYS, LOST_DAYS = 90, 200
GAP = 100 * DAY               # longer without a look: start measuring the income again
KINDS = {"stopped": "Stopped", "crashed": "Crashed", "stuck": "Not stopped, but standing still (waiting for a signal?)",
         "lost": "Probably lost: no new station and no income", "low": "Earns very little"}


def load(path, key, tick):
    try:
        s = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s = {}
    if s.get("game") != key:
        return {"game": key, "tick": tick, "trains": {}, "started": {}}
    if tick < s["tick"]:  # the server went back to an older save
        s["trains"], s["started"] = {}, {i: t for i, t in s["started"].items() if t <= tick}
    return s


def save(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, path)


def look(state, status, vehicles, stopped_days=config.STOPPED_DAYS, low_profit=config.LOW_PROFIT):
    """Update the memory with one look at all trains. Returns (trains to start, [(kind, id, text)])."""
    tick, year = status["tick"], status["year"]
    gap = tick - state["tick"] > GAP
    old, now, go, notes = state["trains"], {}, [], []
    trains = [v for v in vehicles if v["primary"]]
    for v in trains:
        i, p = str(v["id"]), old.get(str(v["id"]))
        note = lambda kind, text: notes.append((kind, v["id"], f"{text}, at {v['tile'][0]},{v['tile'][1]}"))
        here = [v["tile"], v["order"], v["last_station"]]
        r = now[i] = dict(p) if p else {"progress": tick, "from": tick, "earned": 0}
        still = v["stopped"] or not (v["speed"] or v["loading"])
        if not p or not still or p["here"] != here or p["stopped"] != v["stopped"]:
            r["since"] = tick
        if p:
            same_year = p["year"] == year
            if v["loading"] or p["here"][1:] != here[1:] or (same_year and v["profit"] > p["profit"]):
                r["progress"] = tick
            if gap:
                r.update({"from": tick, "earned": 0})
            else:
                r["earned"] += v["profit"] - (p["profit"] if same_year else 0)
            if tick - r["from"] >= YEAR:
                r.update({"last": round(r["earned"] * YEAR / (tick - r["from"])), "from": tick, "earned": 0})
        r.update(here=here, stopped=v["stopped"], profit=v["profit"], year=year)
        days = (tick - r["since"]) // DAY
        if v["crashed"]:
            note("crashed", "crashed")
        elif v["stopped"]:
            where = "in a depot" if v["in_depot"] else "on the track"
            if v["orders"] < 2:
                note("stopped", f"{where}, without full orders: left alone")
            elif i in state["started"] and tick - state["started"][i] < YEAR:
                note("stopped", f"{where}, started less than a year ago and stopped again: left alone")
            elif days < stopped_days:
                note("stopped", f"{where}, seen standing for {days} of {stopped_days} days")
            else:
                go.append(v["id"])
                note("stopped", f"{where} for at least {days} days: to be started")
        elif still and days >= STILL_DAYS:
            note("stuck", f"{days} days")
        elif v["orders"] >= 2 and (tick - r["progress"]) // DAY >= LOST_DAYS:
            note("lost", f"{(tick - r['progress']) // DAY} days")
        elif r.get("last", low_profit) < low_profit:
            note("low", f"{r['last']} in a year")
    if len(go) > max(5, len(trains) // 5):  # a player who stops half the company is busy with something
        notes.append(("stopped", None, f"{len(go)} trains stand still at once, that looks deliberate: none started"))
        go = []
    state.update(tick=tick, trains=now)
    return go, notes


def aside():
    """Stations of lines whose trains wait in a depot on purpose: move.py gave their work to another line, or renewal.py is changing the rails outside. Started then,
    a train gets stuck half out of its depot, on rails it cannot use, and the change can never be finished."""
    read = lambda name: json.loads(f.read_text(encoding='utf-8')) if (f := config.DATA / name).exists() else {}
    rails = {i for j in read('renewal.json').get('jobs', []) if j['kind'] == 'rail' and j.get('stage') != 'engines' for i in j['lines']}
    return [q['stations'] for q in read('play.json').get('lines', []) if (q['state'] in ('moving', 'moved', 'parked') or q.get('id') in rails) and q.get('stations')]


def run(client, fix, log=print):
    """One look and, with fix, one start for every train that stood still long enough. Returns the notes."""
    s = client.status()
    if not s.get("in_game") or s.get("company") != config.COMPANY or "tick" not in s or "year" not in s:
        raise builder.Halt("refused", "the bot is not in the right game and company")
    path = config.DATA / "upkeep.json"
    state = load(path, f"{config.SERVER} {config.COMPANY} {s['map']}", s["tick"])
    rest, away = jams.parked(), aside()  # jams.py and move.py put these aside on purpose
    go, notes = look(state, s, [v for v in client.vehicles() if v['id'] not in rest and v.get('stops') not in away])
    save(path, state)
    if not fix or not go:
        return notes
    b = builder.Builder(client, 0, company=config.COMPANY, server=config.SERVER, live=True, reserve=config.RESERVE, dry_run=False,
                        stop_file=config.STOP, log_file=config.DATA / f"build_log_{config.PORT}.jsonl", retries=2)
    for vid in go:
        # Written down first: start_stop is a toggle, so a train must never get a second one after a lost reply.
        state["started"][str(vid)] = s["tick"]
        save(path, state)
        posted = b.posted
        try:
            v = b._vehicle(vid)
            if v and v["stopped"] and v["tile"] == state["trains"][str(vid)]["here"][0]:
                if not v.get("in_depot"):
                    b._start(vid)
                elif not routes.wake(client, b, v):
                    log(f"train {vid} stays in its depot: none of its stations can be reached from there")
                    continue
                log(f"started train {vid}")
        except builder.Halt as h:
            if h.status != "failed" and b.posted == posted:  # halted before anything was sent
                del state["started"][str(vid)]
                save(path, state)
            log(f"train {vid} not started: {h.reason}")
            if h.status != "failed":
                break
    return notes


def show(notes, vehicles, limit=15):
    print(sum(v["primary"] for v in vehicles), "trains")
    for kind, title in KINDS.items():
        rows = [(i, t) for k, i, t in notes if k == kind]
        if rows:
            print(f"{title}: {sum(i is not None for i, _ in rows)}")
            for i, t in rows[:limit]:
                print(f"  {f'train {i}: ' if i is not None else ''}{t}")
            if len(rows) > limit:
                print(f"  and {len(rows) - limit} more")
    low = sorted((v for v in vehicles if v["primary"]), key=lambda v: v["profit"])[:5]
    print("Lowest income so far this year:", ", ".join(f"train {v['id']}: {v['profit']}" for v in low) or "-")
