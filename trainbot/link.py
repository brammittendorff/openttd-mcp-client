"""One bot command at a time. The client answers one connection, so every command takes data/link.lock before it connects.

Windows drops the lock when a process ends, also after a crash, so it can never stay behind."""
import msvcrt
import time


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
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                return self
            except OSError:
                if time.monotonic() >= end:
                    self.f.close()
                    raise Busy(f"{self.path.name} is in use") from None
                time.sleep(0.2)

    def __exit__(self, *_):
        self.f.seek(0)
        msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        self.f.close()
