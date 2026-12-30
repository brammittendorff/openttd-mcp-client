"""Client for the automation link in the custom OpenTTD build (client/autolink.cpp): JSON lines over loopback TCP."""
import json
import os
import socket
from pathlib import Path


class BridgeError(RuntimeError):
    """The link failed or refused a request. After a link failure the client is closed."""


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

    def call(self, op, **kw):
        """Send a query. Raises BridgeError when the game reports an error."""
        r = self._exchange({"op": op, **kw})
        if not r.get("ok"):
            raise BridgeError(f"{op}: {r.get('error', 'unknown error')}")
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
        return self._exchange({"op": "cmd", "name": name, "args": args, "test": test})
