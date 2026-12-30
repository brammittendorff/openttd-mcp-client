"""One bot command at a time. The client answers one connection, so every command takes data/link.lock before it connects.

The system drops the lock when a process ends, also after a crash, so it can never stay behind."""
import os
import time

import psutil

if os.name == "nt":
    import msvcrt
    take = lambda f: msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    drop = lambda f: msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl
    take = lambda f: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    drop = lambda f: fcntl.flock(f, fcntl.LOCK_UN)


def is_bot(p, exe):
    """Is psutil process p the bot's client? Not when somebody hosts a server (-D) with the same program."""
    return os.path.normcase(p.exe()) == os.path.normcase(str(exe)) and not any(a.startswith("-D") for a in p.cmdline()[1:])


def find_bots(exe):
    """The bot's clients as psutil processes. Found by their program, so a lost data/bot.pid does not matter."""
    for p in psutil.process_iter(["name"]):
        try:
            if p.info["name"] == exe.name and is_bot(p, exe):
                yield p
        except psutil.Error:
            pass


def find_bot(exe):
    return next(find_bots(exe), None)


class Busy(RuntimeError):
    pass


class Lock:
    """with Lock(path, wait=seconds): ...  Raises Busy when somebody else keeps it that long."""

    def __init__(self, path, wait=0.0):
        self.path, self.wait, self.f = path, wait, None

    def __enter__(self):
        end = time.monotonic() + self.wait
        self.f = open(self.path, "ab")
        while True:
            try:
                self.f.seek(0)
                take(self.f)
                return self
            except OSError:
                if time.monotonic() >= end:
                    self.f.close()
                    raise Busy(f"{self.path.name} is in use") from None
                time.sleep(0.2)

    def __exit__(self, *_):
        self.f.seek(0)
        drop(self.f)
        self.f.close()
