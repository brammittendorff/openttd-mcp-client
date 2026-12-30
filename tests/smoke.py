"""Tests the ready-made Linux or macOS package from start to finish against a throwaway server on this computer (127.0.0.1 only).
No other game or server is contacted. Windows has smoke.ps1.

usage: python3 tests/smoke.py [ARCHIVE] [--game-port 3981] [--link-port 47981] [--seed 12345] [--dir DIR] [--keep] [--sign-in]"""
import argparse, json, os, re, secrets, shutil, signal, socket, stat, subprocess, sys, tarfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
a.add_argument("archive", nargs="?", type=Path); a.add_argument("--game-port", type=int, default=3981); a.add_argument("--link-port", type=int, default=47981)
a.add_argument("--seed", type=int, default=12345); a.add_argument("--dir", type=Path, default=ROOT / "build"); a.add_argument("--keep", action="store_true")
a.add_argument("--sign-in", action="store_true", help="also really turn on the start at sign-in for this user, and off again; for a computer that is thrown away")
a = a.parse_args()
archive = a.archive or next(ROOT.glob("openttd-trainbot-*.tar.gz"))
GAME, ADMIN, MAP, LINK = a.game_port, a.game_port + 1, a.game_port + 2, a.link_port
PAGE = f"http://127.0.0.1:{MAP}"
D = (a.dir / f"smoke-{secrets.token_hex(6)}").resolve()       # a new folder each time, so it also tells our processes from any other
P, SRV = D / "openttd-trainbot", D / "server"
EXE = P / "build" / "out" / "openttd"
password, wrong, key = secrets.token_hex(12), secrets.token_hex(12), ""
server, others = None, []


def ok(good, what):
    if not good:
        raise SystemExit(f"FAILED: {what}")
    print("ok   ", what, flush=True)


def until(fn, seconds=60, pause=1.0):
    end = time.time() + seconds
    while not (r := fn()) and time.time() < end:
        time.sleep(pause)
    return r


def processes():
    """Pid and command line of everything that runs from this test's own folder."""
    rows = subprocess.run(["ps", "-A", "-ww", "-o", "pid=,stat=,args="], capture_output=True, text=True).stdout.splitlines()
    rows = [r.split(None, 2) for r in rows]
    return {int(r[0]): r[2] for r in rows if len(r) == 3 and D.name in r[2] and "Z" not in r[1] and int(r[0]) != os.getpid()}


def clients():
    return [p for p, c in processes().items() if c.startswith(str(EXE)) and " -D " not in c]


def tool(name, *args, seconds=60):
    """One of the package's commands. Through a pipe on purpose: a client it leaves behind must not keep that open."""
    r = subprocess.run([str(P / f"{name}.sh"), *args], cwd=D, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=seconds)
    return r.returncode, r.stdout.strip()


def background(name, *args):
    with open(D / f"{name}.log", "ab") as f:
        others.append(subprocess.Popen([str(P / f"{name}.sh"), *args], cwd=D, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT))
    return others[-1]


def settings(word, company, more=""):
    (P / ".env").write_text(f"OTTD_SERVER=127.0.0.1:{GAME}\nOTTD_COMPANY={company}\nOTTD_SERVER_PASSWORD={word}\nOTTD_BOT_NAME=smoketest\nOTTD_BRIDGE_PORT={LINK}\nLIVE_VIEW_PORT={MAP}\n{more}\n")


def status(pattern, seconds=90):
    end = time.time() + seconds
    while True:
        r = tool("bot", "status")
        if re.search(pattern, r[1]) or time.time() > end:
            return r
        time.sleep(1)


def read(f):
    return f.read_text(errors="replace") if f.exists() else ""


def get(path):
    with urllib.request.urlopen(PAGE + path, timeout=20) as r:
        return r.read()


def press(action, body=None, with_key=None):
    q = urllib.request.Request(f"{PAGE}/do/{action}", json.dumps(body or {}).encode(), {"Content-Type": "application/json", "X-Page-Key": with_key or key, "Origin": PAGE})
    try:
        return urllib.request.urlopen(q, timeout=20).status
    except urllib.error.HTTPError as e:
        return e.code


def page(test, seconds=90):
    end = time.time() + seconds
    while True:
        s = json.loads(get("/state"))
        if test(s) or time.time() > end:
            return s
        time.sleep(1)


def stop():
    tool("stop")
    ok(not clients(), "the client is gone as soon as stop.sh ends")
    ok(server.poll() is None, "the server keeps running")


MCP = """
import asyncio, json, sys
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
async def main():
    async with Client(StdioTransport(sys.argv[1], ["server.py"])) as c:
        out = {}
        for name, args in (("game_status", {}), ("list_companies", {}), ("list_vehicles", {}), ("list_stations", {}), ("list_towns", {}), ("list_industries", {}),
                           ("list_subsidies", {}), ("list_signs", {}), ("tile_info", {"x": 20, "y": 20})):
            r = await c.call_tool(name, args); s = r.structured_content; out[name] = s["result"] if set(s) == {"result"} else s
        if v := out["list_vehicles"]["items"]:
            out["vehicle_orders"] = (await c.call_tool("vehicle_orders", {"vehicle_id": v[0]["id"]})).structured_content["result"]
        print(json.dumps(out))
asyncio.run(main())
"""
VIEW = """
import sys; sys.path.insert(0, "trainbot")
import config
from bridge_client import BridgeClient, BridgeError
from link_game import Game
g = Game(); print("ACCESS", g.map_size(), g.raw_map().any())
c = BridgeClient(config.PORT, config.TOKEN_FILE, view=True)
print("CMD", c.cmd("borrow", {"amount": 10000}, test=False)); print("DRY", c.cmd("borrow", {"amount": 10000}))
for name, args in (("order_load", {"vehicle": 0, "station": 0, "full": True}), ("shorten", {"vehicle": 0, "keep": 1})):
    print("NEW", c.cmd(name, args, test=False))
for op in ("post_many", "test_many"):
    try: c.call(op, cmds=[]); print("OPEN", op)
    except BridgeError as e: print("CLOSED", op, e)
"""

RUNS = """
import sys, time; sys.path.insert(0, "trainbot")
from link_game import Game
g = Game(); at = lambda: {v["id"]: (v["location"]["x"], v["location"]["y"]) for v in g.vehicles(vtype="train")}
first = at(); moved = set(); end = time.time() + 150
while len(moved) < len(first) and time.time() < end: time.sleep(2); moved |= {i for i, p in at().items() if first.get(i, p) != p}
print(len(moved), "of", len(first), "trains moved,", g.date()); sys.exit(len(moved) < 2)
"""


def python(code, *args, seconds=120):
    r = subprocess.run([str(P / "python" / "bin" / "python3"), "-s", "-c", code, *args], cwd=P, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=seconds)
    return r.returncode, r.stdout, r.stderr


def main():
    global server, key
    for port in (GAME, ADMIN, MAP, LINK):
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", port))                       # raises when it is in use
    SRV.mkdir(parents=True)
    with tarfile.open(archive) as t:
        t.extractall(D, filter="tar")
    bad = re.compile(r"(\.env|secrets\.cfg|private\.cfg|openttd\.cfg|.*token.*\.txt|.*\.sav)$")
    ok(not [f for f in P.rglob("*") if bad.match(f.name)], "no settings, keys, tokens or saves in the package")
    for f in ("OpenTTD-GPL-2.0.md", "OpenGFX-GPL-2.0.txt", "Python.txt"):
        ok((P / "licences" / f).exists(), f"licence text {f}")

    # ini_version must be there: without it the game ignores private.cfg and secrets.cfg.
    (SRV / "secrets.cfg").write_text(f"[network]\nserver_password = {password}\n")
    (SRV / "private.cfg").write_text("[network]\nserver_name = smoke test\nclient_name = server\n")
    (SRV / "openttd.cfg").write_text(f"[network]\nserver_game_type = local\nserver_port = {GAME}\nserver_admin_port = {ADMIN}\nuse_relay_service = never\n[game_creation]\nmap_x = 8\nmap_y = 8\n"
                                     "starting_year = 1950\n[difficulty]\nnumber_towns = 1\nterrain_type = 0\n[economy]\nlarger_towns = 1\ninitial_city_size = 10\n[gui]\nautosave_interval = 0\n"
                                     "[version]\nversion_string = 16.0\nini_version = 8\n")
    # The server runs the same program as the bot, like a user who hosts with it. The scripts must keep the two apart.
    with open(SRV / "out.log", "wb") as f:
        server = subprocess.Popen([str(EXE), "-D", f"127.0.0.1:{GAME}", "-c", str(SRV / "openttd.cfg"), "-x", "-g", "-G", str(a.seed), "-d", "net=1"],
                                  cwd=EXE.parent, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT)

    def listens():
        try:
            return socket.create_connection(("127.0.0.1", GAME), 2).close() is None
        except OSError:
            return server.poll() is not None
    until(listens)
    ok(server.poll() is None and listens(), "the server from the package runs")

    settings(wrong, 1)
    r = tool("start"); ok(r[0] == 0, f"start.sh works: {r[1]}")
    until(lambda: "Server error" in read(P / "data" / "client.log"))
    ok(re.search(r"Server error[^\n]*[Pp]assword", read(P / "data" / "client.log")), "a wrong password is refused by the server")
    r = tool("bot", "status")
    ok(r[0] != 0 and not re.search("on the server|server_address", r[1]), f"a wrong password does not get in: {r[1]}")
    stop()

    # 254 asks the server for a new company, so this also creates the company used below.
    settings(password, 254)
    r = tool("start"); ok(r[0] == 0, "start.sh works again")
    ok("on the server, but not in company" in status("on the server, but not in company")[1], "the right password gets in")
    r = tool("start")
    ok(r[0] != 0 and "already runs" in r[1] and len(clients()) == 1, "a second bot is refused")
    lines = "\n".join(processes().values())
    ok(f"127.0.0.1:{GAME}#" in lines and password not in lines and wrong not in lines, "no password on any command line")
    ok(not any(w in read(P / "data" / f) for w in (password, wrong) for f in ("client.log", "client.out")), "no password in the log files")
    modes = {f: stat.S_IMODE((P / f).stat().st_mode) for f in (".env", "data/bridge_token.txt", "data/client/secrets.cfg", "data/client/private.cfg", "data/client.log", "data", "data/client")}
    ok(not any(m & 0o077 for m in modes.values()), f"only this user can read the settings, token, key and logs: { {k: oct(v) for k, v in modes.items()} }")
    player = read(P / "data" / "client" / "secrets.cfg")
    time.sleep(3); (P / "data" / "bot.pid").unlink()          # a lost pid file must not matter
    stop()

    # The live map and its buttons: start the bot, see the world, price a line and build it, stop the bot.
    settings(password, 1, "BOT_RESERVE=0\nBOT_LINE_BUDGET=4000000")
    the_map = background("map")

    def opens():
        try:
            return get("/").decode()
        except OSError:
            return ""
    html = until(opens)
    key = re.search(r'name="key" content="([^"]+)"', html or "")
    ok(key, "the live map opens"); key = key[1]
    ok(press("start", with_key="wrong") == 403, "the live map refuses a button press without its key")
    ok(press("start") == 200, "the Start button works")
    s = page(lambda s: s["control"]["bot"]["state"] == "in" and s["control"]["towns"] >= 2 and not s["control"]["job"])
    ok(s["control"]["bot"]["state"] == "in", f"the bot is allowed back into its company with its own key {s['control']['bot']}")
    s = page(lambda s: s["ok"] and s["map"] >= 1)
    ok(s["ok"] and s["towns"] and s["companies"] and s["bots"] == ["smoketest"] and get("/map.png")[:4] == b"\x89PNG", f"the live map shows the world: {s.get('error') or s['date']}")
    t = [x[0] for x in sorted(json.loads(get("/towns")), key=lambda x: -x[3])]
    ok(press("price", {"a": t[0], "b": t[1], "trains": 1}) == 200, "the Check price button works")
    c = page(lambda s: not s["control"]["job"], 180)["control"]
    ok(c["offer"] and c["offer"]["ok"], f"the live map prices a line: {c['offer'] or c['note']}")
    ok(press("build", {"offer": c["offer"]["id"]}) == 200, "the Build button works")
    s = page(lambda s: s["ok"] and s["control"]["bot"]["state"] == "busy" or not s["control"]["job"], 60)
    ok(s["ok"], "the live map still sees the game while the bot builds")
    c = page(lambda s: not s["control"]["job"], 300)["control"]
    ok(c["queue"][0]["kind"] == "done", f"the live map builds the town line: {c['note']}")
    s = page(lambda s: s["ok"] and s["trains"], 30)
    ok(s["trains"], "the new train is on the live map")
    ok(press("stop") == 200, "the Stop button works")
    c = page(lambda s: s["control"]["bot"]["state"] == "off" and not s["control"]["job"], 30)["control"]
    ok(c["bot"]["state"] == "off" and not clients(), "the Stop button stops the bot")
    the_map.terminate(); the_map.wait(10)

    keeper = background("bot", "watch")
    r = status('"company": 0')
    ok(r[0] == 0 and '"company": 0' in r[1], "bot.sh watch brings the bot into its company")
    ok(read(P / "data" / "client" / "secrets.cfg") == player, "the bot kept its own key")
    # Like a new company in a real game: no limits in .env, so the bot looks at the world, borrows and builds a first line with trains.
    settings(password, 1)
    r = tool("bot", "play", seconds=300); ok("bot.cmd" not in r[1], "texts name bot.sh"); print("\n".join(r[1].splitlines()[-4:]))
    ok(r[0] == 0, "bot.sh play says what it would do")
    r = tool("bot", "play", "--build", "--once", seconds=900); print("\n".join(r[1].splitlines()[-8:]))
    ok(r[0] == 0 and "track done" in r[1] and "trains done" in r[1], "bot.sh play --build builds a line and starts its trains")

    code, out, err = python(VIEW)
    ok(code == 0 and "ACCESS (256, 256) True" in out, f"the looking connection reads the map {err[-500:]}")
    ok(out.count("may only look") == 6 and "OPEN" not in out, "the looking connection cannot give commands")

    def look():
        code, out, err = python(MCP, str(P / "run.sh"))
        ok(code == 0, f"the MCP server answers {err[-1500:] if code else ''}")
        return json.loads(out.splitlines()[-1])
    m = look()
    trains = lambda m: {v["id"]: (v["location"]["x"], v["location"]["y"]) for v in m["list_vehicles"]["items"]}
    you = [c for c in m["list_companies"] if c["is_you"]]
    ok(m["game_status"]["your_company_id"] == 0 and m["game_status"]["map_size"] == [256, 256] and len(you) == 1, f"the MCP server knows the game: {m['game_status']['date']}")
    ok(m["list_towns"]["total"] > 1 and m["list_industries"]["total"] > 1 and m["list_stations"]["total"] > 3 and m["tile_info"]["x"] == 20, "the MCP server lists towns, industries and stations")
    ok(len(trains(m)) >= 2 and you[0]["vehicles"]["train"] >= 2 and len(m["vehicle_orders"]) >= 2, f"the MCP server lists the trains and their orders ({len(trains(m))} trains)")
    code, out, err = python(RUNS, seconds=200)
    ok(code == 0, f"trains run: {out.strip()} {err[-300:]}")

    first = clients(); ok(len(first) == 1, "one client runs")
    os.kill(first[0], signal.SIGKILL)
    ok(until(lambda: [p for p in clients() if p != first[0]]), "the bot is restarted after a crash")
    ok('"company": 0' in status('"company": 0')[1], "and gets back into its company")
    stop()
    ok(keeper.wait(20) == 0, "stop.sh stops the keeper too")
    time.sleep(5); ok(not clients(), "and the bot stays away")

    # Without the keeper: play itself brings the bot back after a crash.
    ok(tool("start")[0] == 0 and '"company": 0' in status('"company": 0')[1], "the bot is in the game again")
    playing = background("bot", "play", "--build"); text = lambda: read(D / "bot.log")
    time.sleep(20); ok(playing.poll() is None, "play --build goes on"); old = clients(); ok(len(old) == 1, "one client runs")
    os.kill(old[0], signal.SIGKILL)
    ok(until(lambda: "Back in the game" in text(), 120), "play --build brings the bot back after a crash")
    ok(clients() and clients() != old, "with a new client")
    (P / "data" / "STOP").touch(); ok(playing.wait(90) is not None, "data/STOP ends play"); (P / "data" / "STOP").unlink()
    ok(" does not work" not in text(), "no part of play failed")
    stop()

    # Start at sign-in: only the file is checked, in a folder of its own.
    r = tool("autostart", "--folder", str(SRV)); f = next((x for x in SRV.iterdir() if x.name.startswith("openttd-trainbot.")), None)
    ok(r[0] == 0 and f and str(P / "bot.sh") in f.read_text(), f"autostart.sh makes {f and f.name}")
    check = ["plutil", "-lint", str(f)] if sys.platform == "darwin" else ["systemd-analyze", "verify", "--user", str(f)]
    if shutil.which(check[0]):
        q = subprocess.run(check, capture_output=True, text=True); ok(q.returncode == 0, f"the system accepts {f.name} {(q.stdout + q.stderr)[-300:] if q.returncode else ''}")
    ok(tool("autostart", "--remove", "--folder", str(SRV))[0] == 0 and not f.exists(), "autostart.sh --remove removes it")
    if a.sign_in:
        r = tool("autostart"); ok(r[0] == 0, f"autostart.sh is accepted by the system: {r[1]}")
        ok('"company": 0' in status('"company": 0')[1], "the system starts the keeper, and that brings the bot into its company")
        r = tool("autostart", "--remove"); ok(r[0] == 0, f"autostart.sh --remove: {r[1]}")
        ok(until(lambda: not [c for c in processes().values() if "bot.py" in c], 20), "the keeper is gone")
        stop()
    print("SMOKE TEST PASSED")


try:
    passed = False
    main()
    passed = True
finally:
    if not passed:
        for f in (P / "data" / "client.log", P / "data" / "watch.log", P / "data" / "page_script.log", P / "data" / "price" / "page_job.log", P / "data" / "page_build.out", D / "map.log", D / "bot.log", SRV / "out.log"):
            print(f"--- {f.name}", *read(f).splitlines()[-30:], sep="\n")
    for pid in processes():                                    # only processes from this run's own folder
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    time.sleep(1)
    if not a.keep:
        shutil.rmtree(D, ignore_errors=True)
