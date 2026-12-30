"""Settings from .env in the project folder. Real environment variables win over the file."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = os.name == "nt"
EXE = ROOT / "build" / "out" / ("openttd.exe" if WINDOWS else "openttd")   # the bot's own game client
CMD = ".cmd" if WINDOWS else ".sh"                   # bot.cmd or bot.sh
if not WINDOWS:
    os.umask(0o077)                                  # keys, tokens and logs are for this user only


def _read(path):
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"')
    return out


_env = {**_read(Path(os.environ.get("BOT_ENV") or ROOT / ".env")), **os.environ}  # BOT_ENV: another settings file, for tests
get = lambda name, default="": _env.get(name) or default

SERVER = get("OTTD_SERVER")                          # numeric "ip:port": the game reports the address it is really connected to
COMPANY = int(get("OTTD_COMPANY", "1")) - 1          # .env uses the number shown in the game, the code counts from 0
PORT = int(get("OTTD_BRIDGE_PORT", "47990"))
_opt = lambda name: int(v) if (v := get(name)) else None
# Optional overrides. Empty: the bot decides from what it finds in the game (see world.fill_settings).
RAILTYPE = _opt("BOT_RAILTYPE")                      # 0 rail, 1 electric, 2 monorail, 3 maglev
BUDGET = _opt("BOT_LINE_BUDGET")                     # most the bot may spend on one line
RESERVE = _opt("BOT_RESERVE")                        # cash that always stays in the company
MAX_TRAINS = int(get("BOT_MAX_TRAINS", "985"))
RENEW = get("OTTD_RENEW", "").strip()               # 1 or 0; empty: yes in a company with lines of the bot
LONGER = get("OTTD_LONGER", "1").strip() != "0"      # make the platforms of running lines longer
ELECTRIC = get("OTTD_ELECTRIC", "1").strip() != "0"  # put running lines under the wire
UPKEEP = get("BOT_UPKEEP", "0") == "1"                # let `bot.py watch` also look after the trains
STOPPED_DAYS = max(1, int(get("BOT_STOPPED_DAYS", "90")))   # game days a train must stand stopped before it is started
LOW_PROFIT = int(get("BOT_LOW_PROFIT", "1000"))      # report trains that earned less than this in a year
DATA = Path(get("BOT_DATA", str(ROOT / "data")))     # queue, plans, logs and token; never committed
TOKEN_FILE = DATA / "bridge_token.txt"
VIEW = get("OTTD_VIEW", "game") if WINDOWS else "bot"  # what the map and the MCP server look at: "game" = your own game (Windows only), "bot" = the bot's client
STOP = DATA / "STOP"                                 # create this file to halt the bot at once
