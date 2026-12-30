"""Opt-in, for Linux and macOS: starts the keeper (bot.sh watch) when you sign in. Windows has autostart.cmd.

  autostart.py              turn it on, and start it now
  autostart.py --remove     turn it off
  --folder DIR              only write or remove the file there; the system is not told (for tests)

It is one file in your own folder: a systemd user service on Linux, a launch agent on macOS. Nothing else is changed."""
import argparse, os, plistlib, subprocess, sys
from pathlib import Path
import config

NAME = "openttd-trainbot"
MAC = sys.platform == "darwin"
RUN = [str(config.ROOT / "bot.sh"), "watch"]


def content():
    if MAC:
        return plistlib.dumps({"Label": NAME, "ProgramArguments": RUN, "RunAtLoad": True, "WorkingDirectory": str(config.ROOT),
                               "StandardOutPath": "/dev/null", "StandardErrorPath": "/dev/null"}).decode()
    quoted = " ".join('"' + a.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"' for a in RUN)
    # KillMode: the client is stopped by stop.sh, not together with the keeper. The keeper restarts the client itself.
    return f"[Unit]\nDescription=Keeps the OpenTTD train bot in the game\n\n[Service]\nExecStart={quoted}\nKillMode=process\n\n[Install]\nWantedBy=default.target\n"


def tell(*cmd):
    if subprocess.run(cmd).returncode:
        sys.exit("The system refused: " + " ".join(cmd))


def main():
    if config.WINDOWS:
        sys.exit("Use autostart.cmd.")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--remove", action="store_true")
    p.add_argument("--folder", type=Path)
    a = p.parse_args()
    home = Path.home()
    folder = a.folder or (home / "Library" / "LaunchAgents" if MAC else Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "systemd" / "user")
    f = folder / (NAME + (".plist" if MAC else ".service"))
    if a.remove:
        if not f.exists():
            return print("The bot was not set to start at sign-in.")
        if not a.folder:
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(f)] if MAC else ["systemctl", "--user", "disable", "--now", f.name])
        f.unlink()
        return print("The bot no longer starts at sign-in.")
    if not (config.ROOT / ".env").exists():
        sys.exit("Copy .env.example to .env and fill it in first.")
    folder.mkdir(parents=True, exist_ok=True)
    f.write_text(content(), encoding="utf-8")
    if not a.folder:
        if MAC:
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(f)], stderr=subprocess.DEVNULL)
            tell("launchctl", "bootstrap", f"gui/{os.getuid()}", str(f))
        else:
            tell("systemctl", "--user", "daemon-reload")
            tell("systemctl", "--user", "enable", "--now", f.name)
    print("The bot now starts when you sign in. Undo: ./autostart.sh --remove")


if __name__ == "__main__":
    main()
