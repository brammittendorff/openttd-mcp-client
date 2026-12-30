"""Game() for the live map and the MCP server. On Windows it reads the memory of the player's own official client; the bot runs a second
openttd.exe, which must not be picked. Elsewhere, or with OTTD_VIEW=bot, it asks the bot's client."""
import config
import psutil
from gamedata import MemError  # noqa: F401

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


if config.VIEW == "bot":
    from link_game import Game  # noqa: F401
else:
    import ottd_mem
    ottd_mem.psutil = _Filtered()
    from game import Game  # noqa: E402,F401  (after the filter is in place)
