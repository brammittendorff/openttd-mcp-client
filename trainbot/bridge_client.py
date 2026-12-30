"""Client for the automation link in the custom OpenTTD build (client/autolink.cpp): JSON lines over loopback TCP.

A server throws a player out who has more than 16 commands waiting, and it carries out two of them per frame. So every real command is counted
here, whoever sends it: never more than LIMIT wait for an answer, plus one marker. The commands of one player are carried out in order. So
whoever sees the effect of the last one calls seen(); otherwise settle() sends a marker behind them and waits until that comes back.
"""
import json
import os
import socket
import time
from pathlib import Path


class BridgeError(RuntimeError):
    """The link failed or refused a request. After a link failure the client is closed."""


class Slow(BridgeError):
    """The server has not carried out the earlier commands yet. Nothing was sent, the link is fine: go on at the next look."""


class Out(BridgeError):
    """The client runs but is not in a game any more."""


LIMIT = 12                   # commands that may wait at the server
PATIENCE = 20                # seconds to wait for them
MOST = 2_000_000             # the game cuts engine_renew_money off here (company_settings.ini)
OLD = 2000                   # ticks after which a marker counts as passed: somebody else may have changed that setting since


class Queue:
    """What waits at the server. It belongs to the game client, not to one connection to it, so the next connection knows it too."""

    def __init__(self):
        self.waiting, self.mark, self.money = 0, None, None
        self.late = False     # somebody gave up waiting: what he sent may still come, so look at the map only after settle()


_queues = {}


def forget(port):
    """The client was started again or joined again: nothing of what was sent before still waits."""
    _queues.pop(int(port), None)


def seen(c):
    """The effect of the last command is on the map, so everything before it was carried out as well."""
    if q := getattr(c, "queue", None):
        q.waiting, q.mark, q.money, q.late = 0, None, None, False


def settle(c):
    """Wait until everything that was sent is carried out. Raises Slow."""
    if hasattr(c, "settle"):
        c.settle()


class BridgeClient:
    """port / token_file default to OTTD_BRIDGE_PORT and OTTD_BRIDGE_TOKEN_FILE (or OTTD_BRIDGE_TOKEN).
    view: only look, also while another program gives the commands."""

    def __init__(self, port=None, token_file=None, timeout=20.0, view=False):
        port = port or os.environ.get("OTTD_BRIDGE_PORT")
        if not port:
            raise BridgeError("No bridge port: pass port or set OTTD_BRIDGE_PORT")
        token_file = token_file or os.environ.get("OTTD_BRIDGE_TOKEN_FILE")
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip() if token_file else os.environ.get("OTTD_BRIDGE_TOKEN")
        except OSError as e:
            raise BridgeError(f"Cannot read the token file: {e}") from e
        if not token:
            raise BridgeError("No bridge token: pass token_file or set OTTD_BRIDGE_TOKEN_FILE")
        self._buf = b""
        self.queue = _queues.setdefault(int(port), Queue())
        self.patience = PATIENCE
        self.stop = Path(token_file).parent / "STOP" if token_file else None  # data/STOP also ends a wait
        try:
            self._sock = socket.create_connection(("127.0.0.1", int(port)), timeout)
        except OSError as e:
            raise BridgeError(f"Cannot connect to the bridge on port {port}: {e}") from e
        try:
            self._exchange({"token": token, "view": True} if view else {"token": token})
        except BridgeError as e:
            raise BridgeError(f"Bridge login failed (wrong token, or another client is connected): {e}") from e

    def close(self):
        if self._sock:
            self._sock.close()
            self._sock = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _exchange(self, req):
        if self._sock is None:
            raise BridgeError("The bridge connection is closed")
        data = json.dumps(req, separators=(",", ":")).encode() + b"\n"
        if len(data) > 1 << 20:
            raise ValueError("request larger than the bridge accepts")
        try:
            self._sock.sendall(data)
            while b"\n" not in self._buf:
                part = self._sock.recv(1 << 18)
                if not part:
                    raise BridgeError("The game closed the bridge connection")
                self._buf += part
        except (OSError, BridgeError) as e:
            # A late reply would be mistaken for the answer to the next request, so never reuse the socket.
            self.close()
            raise e if isinstance(e, BridgeError) else BridgeError(f"Bridge connection failed: {e or type(e).__name__}") from e
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line)

    def _room(self, n):
        if self.queue.mark or self.queue.waiting + n > LIMIT:
            self.settle()

    def _count(self, send, n):
        """Count the commands before they go: when the reply is lost they may still be on their way."""
        self.queue.waiting += n
        r = send()
        done = r.get("results", [r])
        self.queue.waiting -= n - sum(bool(x.get("ok") and x.get("posted")) for x in done)
        return r

    def settle(self):
        """Wait until the server has carried out everything that was sent. Raises Slow when that takes too long, and never sends a second marker."""
        try:
            self._settle()
        except Slow:
            self.queue.late = True
            raise

    def _settle(self):
        q, end = self.queue, time.monotonic() + self.patience
        while q.waiting:
            s = self.status()
            if not s.get("in_game") or not s.get("networking") or s.get("server"):
                return seen(self)                    # no server, so nothing waits there
            if q.mark and (s["tick"] < q.mark["tick"] or s["tick"] - q.mark["tick"] > OLD and time.monotonic() - q.mark["at"] > 60):
                return seen(self)                    # another game, or long ago
            if not s.get("paused"):                  # while paused some commands overtake others
                if q.mark is None:
                    self._mark(s)
                    continue
                if (s.get("renew") or {}).get("engine_renew_money") == q.mark["value"] or q.mark["value"] is None and s["tick"] - q.mark["tick"] > 50:
                    return seen(self)
            if self.stop and self.stop.exists():
                raise Slow("data/STOP exists")
            if time.monotonic() > end:
                raise Slow("the game is paused" if s.get("paused") else f"the server is slow: {q.waiting} commands are not carried out yet")
            time.sleep(0.01)

    def _mark(self, s):
        """The marker: the amount of money that the automatic renewal of the game leaves alone, changed by one pound, back and forth."""
        q = self.queue
        now = q.money if q.money is not None else (s.get("renew") or {}).get("engine_renew_money")
        q.mark = {"tick": s["tick"], "at": time.monotonic(), "value": None}
        if now is not None:
            value = now ^ 1 if now < MOST else MOST - 1       # one pound more than the highest amount would never arrive
            r = self._exchange({"op": "cmd", "name": "renew", "args": {"what": "engine_renew_money", "value": value}, "test": False})
            if r.get("ok") and r.get("posted"):
                q.mark["value"] = value            # else: a client without this command, or no company; then only the time tells

    def call(self, op, **kw):
        """Send a query. Raises BridgeError when the game reports an error."""
        if op == "post_many" and len(kw["cmds"]) > LIMIT:
            return {"ok": True, "results": [r for i in range(0, len(kw["cmds"]), LIMIT) for r in self.call(op, cmds=kw["cmds"][i:i + LIMIT])["results"]]}
        if op == "post_many":
            self._room(len(kw["cmds"]))
            r = self._count(lambda: self._exchange({"op": op, **kw}), len(kw["cmds"]))
            if not r.get("ok"):
                raise BridgeError(f"{op}: {r.get('error', 'unknown error')}")
            return r
        r = self._exchange({"op": op, **kw})
        if not r.get("ok"):
            raise (Out if r.get("error") == "not in a game" else BridgeError)(f"{op}: {r.get('error', 'unknown error')}")
        return r

    def status(self):
        return self.call("status")

    def tiles(self, x, y, w=1, h=1):
        """Rows of [type, height, m2, m1, m3, m4, m5, slope, z], x running fastest."""
        return self.call("tiles", x=x, y=y, w=w, h=h)["tiles"]

    def vehicles(self):
        return self.call("vehicles")["vehicles"]

    def stations(self):
        return self.call("stations")["stations"]

    def engines(self):
        return self.call("engines")["engines"]

    def test_many(self, cmds):
        return self.call("test_many", cmds=cmds)["results"]

    def cmd(self, name, args, test=True):
        """One command. A game-side refusal is returned as {'ok': False, 'error': ...}, not raised."""
        req = {"op": "cmd", "name": name, "args": args, "test": test}
        if test:
            return self._exchange(req)
        self._room(1)
        r = self._count(lambda: self._exchange(req), 1)
        if name == "renew" and args.get("what") == "engine_renew_money" and r.get("posted"):
            self.queue.money = min(args["value"], MOST)
        return r
