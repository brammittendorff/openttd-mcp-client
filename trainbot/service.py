"""Starts and stops the bot's own invisible game client. It builds nothing by itself.

  service.py start               joins the server from .env (start.cmd, start.sh)
  service.py stop [--restart]    stops the client, and the keeper (bot.py watch) too without --restart (stop.cmd, stop.sh)
"""
import locale, os, random, re, secrets, subprocess, sys
from pathlib import Path
import psutil
import config, link

FILE = Path(__file__).resolve()
PYTHON = re.sub(r"pythonw\.exe$", "python.exe", sys.executable or "python", flags=re.I)
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DATA = config.DATA.absolute()                        # follows BOT_DATA and BOT_ENV, like every other part of the bot
CLIENT = DATA / "client"
FIRST = {"nl": "Anna Bram Daan Eva Femke Hugo Jasper Lotte Maud Pieter Sanne Willem".split(),
         "en": "Alice Arthur Charlie Edith Emma George Grace Harry Lucy Oliver Rose Thomas".split()}
LAST = {"nl": ["Bakker", "de Boer", "Dekker", "Jansen", "Kuiper", "Meijer", "Mulder", "Smit", "van Dijk", "Visser", "de Vries", "Vos"],
        "en": "Baker Bennett Carter Clarke Cooper Fletcher Harris Mason Palmer Turner Walker Wright".split()}


def private(path, text):
    """Write a file that only this user can read. On Windows the folder's own rights count."""
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def find(path, name):
    """The value of one line of an OpenTTD settings file, or ''."""
    try:
        m = re.search(rf'^\s*{name}\s*=\s*"?([^"\r\n]+)', path.read_text(encoding="utf-8-sig", errors="replace"), re.M)
    except OSError:
        return ""
    return m[1].strip() if m else ""


def language():
    """Language of the user's own game, or else of the system."""
    if config.WINDOWS:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf)
        places = [Path(buf.value) / "OpenTTD"]
    else:
        home = Path.home()
        places = [Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "openttd", home / ".openttd", home / "Documents" / "OpenTTD"]
    for p in places:
        if text := find(p / "openttd.cfg", "language"):
            return text
    return locale.getlocale()[0] or ""


def player_name(wanted, speaks=""):
    """A normal name in the language of the game, or in OTTD_BOT_LANGUAGE, chosen once and then kept. OTTD_BOT_NAME in .env wins."""
    kept = find(CLIENT / "private.cfg", "client_name")
    if wanted or kept not in ("", "trainbot"):
        return wanted or kept
    lang = "nl" if re.match(r"dutch|nederlands|nl", speaks or language(), re.I) else "en"
    return f"{random.choice(FIRST[lang])} {random.choice(LAST[lang])}"


def start():
    env_file = Path(os.environ.get("BOT_ENV") or config.ROOT / ".env").absolute()
    if not env_file.exists():
        sys.exit("Copy .env.example to .env and fill it in first.")
    if not config.EXE.exists():
        sys.exit("Build the client first: client/build" + (".ps1" if config.WINDOWS else ".sh"))
    env = config._read(env_file)
    if not env.get("OTTD_SERVER"):
        sys.exit("OTTD_SERVER is empty in .env")
    if not re.fullmatch(r"\d+", env.get("OTTD_COMPANY", "")):
        sys.exit("OTTD_COMPANY must be the company number")
    identity = env.get("OTTD_IDENTITY_FILE")
    if identity:
        identity = Path(identity).expanduser().absolute()
        if not identity.exists():
            sys.exit("OTTD_IDENTITY_FILE does not exist")
    # Any client from this folder is the bot, also when bot.pid is gone. A server that somebody hosts with it (-D) is not.
    if old := link.find_bot(config.EXE):
        sys.exit(f"The bot already runs (pid {old.pid}).")
    CLIENT.mkdir(parents=True, exist_ok=True)

    token, key, cfg = DATA / "bridge_token.txt", CLIENT / "secrets.cfg", CLIENT / "openttd.cfg"
    if not token.exists():
        private(token, secrets.token_hex(32).upper())
    # The bot's own player key. It is kept, so a company has to allow the bot only once.
    if not key.exists():
        private(key, f"[network]\nclient_secret_key = {secrets.token_hex(32).upper()}\n")
    if not cfg.exists():
        private(cfg, "[gui]\nautosave_interval = 0\n[version]\nversion_string = 16.0\nini_version = 8\n")
    name = player_name(env.get("OTTD_BOT_NAME"), env.get("OTTD_BOT_LANGUAGE", ""))
    private(CLIENT / "private.cfg", f"[network]\nclient_name = {name}\n")
    if not config.WINDOWS:                           # also files that were copied from somewhere else
        for folder in (DATA, CLIENT):
            folder.chmod(0o700)
        for f in (env_file, token, key, CLIENT / "private.cfg"):
            f.chmod(0o600)

    # The token and the place of .env go through the environment: a command line can be read by others.
    child = {**os.environ, "OTTD_BRIDGE_PORT": env.get("OTTD_BRIDGE_PORT") or "47990", "OTTD_BRIDGE_TOKEN": token.read_text(encoding="ascii").strip(),
             "OTTD_ENV_FILE": str(env_file), **({"OTTD_IDENTITY_FILE": str(identity)} if identity else {})}
    args = [str(config.EXE), "-c", str(cfg), "-x", "-v", "null:ticks=0", "-s", "null", "-m", "null", "-d", "net=1", "-n", f"{env['OTTD_SERVER']}#{env['OTTD_COMPANY']}"]
    how = {"creationflags": HIDDEN | subprocess.CREATE_NEW_PROCESS_GROUP} if config.WINDOWS else {"start_new_session": True}
    with open(DATA / "client.out", "wb") as out, open(DATA / "client.log", "wb") as err:
        p = subprocess.Popen(args, cwd=config.EXE.parent, env=child, stdin=subprocess.DEVNULL, stdout=out, stderr=err, **how)
    try:
        p.wait(1)
        sys.exit(f"The game client stopped at once (code {p.returncode}). See data/client.log.")
    except subprocess.TimeoutExpired:
        pass
    (DATA / "bot.pid").write_text(str(p.pid), encoding="ascii")
    print(f"Bot started as {name} (pid {p.pid}). Check it with: bot{config.CMD} status")


def stop(restart):
    if not restart and DATA.exists():
        (DATA / "watch_stop").touch()
    bots = list(link.find_bots(config.EXE))
    for p in bots:
        try:
            p.kill()
            p.wait(15)                               # it is really gone when this program ends
        except psutil.NoSuchProcess:
            continue
        except psutil.TimeoutExpired:
            sys.exit(f"The bot (pid {p.pid}) does not stop.")
        print(f"Stopped the bot (pid {p.pid}).")
    if not bots:
        print("The bot is not running.")
    (DATA / "bot.pid").unlink(missing_ok=True)


if __name__ == "__main__":
    a = sys.argv[1:]
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if a == ["start"]:
        start()
    elif a in (["stop"], ["stop", "--restart"]):
        stop(len(a) > 1)
    else:
        sys.exit(__doc__)
