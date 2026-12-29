"""Game() for the player's own official client. The bot runs a second openttd.exe, which must not be picked."""
import config
import ottd_mem
import psutil

_all = psutil.process_iter


def _official(p):
    try:
        if config.get("OTTD_GAME_PID"):              # choose one game yourself, for example a local test server
            return p.pid == int(config.get("OTTD_GAME_PID"))
        return p.info.get("name") == "openttd.exe" and "program files" in p.exe().lower() and "-D" not in p.cmdline()
    except psutil.Error:
        return False


class _Filtered:
    def __getattr__(self, name):
        return getattr(psutil, name)

    def process_iter(self, attrs=None):
        return [p for p in _all(attrs) if _official(p)]


ottd_mem.psutil = _Filtered()
from game import Game  # noqa: E402,F401  (after the filter is in place)
