"""The same Game() as in game.py, but asked from the bot's own client over its link instead of read from memory. Works on every system.
The connection is opened for looking only: the client refuses every command on it, and it works while the bot is building."""
import re
import time

import numpy as np

import config
from bridge_client import BridgeClient, BridgeError
from gamedata import EXPENSES, FACILITIES, ORDERS, SPECIAL_OWNERS, TILE_TYPES, VTYPES, MemError

ROWS = 1 << 18                                       # most tiles in one answer, see ViewMap in client/linkview.cpp


def plain(text):
    """Without the game's own symbols, such as the little train in a station name."""
    return re.sub(r"[\ue000-\uf8ff]", "", text).strip() if text else text


class Game:
    def __init__(self):
        self.p, self.c, self._names, self._names_at = self, None, {}, 0
        try:
            self.c = BridgeClient(port=config.PORT, token_file=config.TOKEN_FILE, timeout=10, view=True)
        except BridgeError as e:
            raise MemError(f"The bot's game client does not answer. Start the bot first. ({e})") from e
        try:
            if not self.status().get("in_game"):
                raise MemError("The bot is not in a game yet")
            self._cargos = {c["id"]: c["label"] for c in self.ask("cargos")["cargos"]}
        except MemError:
            self.close()
            raise

    # -- primitives -------------------------------------------------------
    def alive(self):
        return self.c is not None and self.c._sock is not None

    def close(self):
        if self.c:
            self.c.close()

    def ask(self, op, **args):
        try:
            return self.c.call(op, **args)
        except (BridgeError, ValueError) as e:
            raise MemError(str(e)) from e

    def view(self, what, **args):
        return self.ask("view_" + what, **args)["data"]

    def status(self):
        return self.ask("status")

    def pointers(self, pool):
        """Only good for counting, as in game_status."""
        return self.view({"Town": "towns", "Industry": "industries", "Station": "stations"}[pool])

    def map_size(self):
        return tuple(self.status()["map"])

    def date(self):
        s = self.status()
        return f"{s['year']:04}-{s['month']:02}-{s['day']:02}"

    def cargos(self):
        return self._cargos

    def label(self, cargo):
        return self._cargos.get(cargo, cargo)

    # -- objects ----------------------------------------------------------
    def clients(self):
        return self.view("clients")

    def company_names(self):
        if time.monotonic() - self._names_at > 5:
            self._names = SPECIAL_OWNERS | {c["id"]: plain(c["name"]) for c in self.view("companies")}
            self._names_at = time.monotonic()
        return self._names

    def companies(self):
        clients, out = self.clients(), []
        for c in self.view("companies"):
            this_year, last_year = ({n: v for n, v in zip(EXPENSES, y) if v} for y in c.pop("years"))
            for q in (c["this_quarter"], c["last_quarter"]):
                if q:
                    q["delivered"] = {self.label(k): n for k, n in q["delivered"]}
            inside = [x for x in clients if x["company"] == c["id"]]
            out.append(c | {"name": plain(c["name"]), "president": plain(c["president"]), "players": [x["name"] for x in inside],
                            "is_you": any(x["is_you"] for x in inside), "vehicles": dict(zip(VTYPES, c["vehicles"])),
                            "this_year": this_year, "last_year": last_year})
        return out

    def towns(self):
        names, out = self.company_names(), []
        for t in self.view("towns"):
            supplied, ratings = t.pop("supplied"), t.pop("ratings")
            out.append(t | {"name": plain(t["name"]), "ratings": {names.get(c, c): r for c, r in ratings},
                            "last_month": {self.label(c): {"produced": made, "transported": moved} for c, made, moved in supplied}})
        return out

    def industries(self):
        return [i | {"name": plain(i["name"]), "town": plain(i["town"]), "accepts": [self.label(c) for c in i["accepts"]],
                     "produces": [{"cargo": self.label(c), "last_month": made, "transported": moved, "transported_pct": round(100 * moved / made) if made else 0}
                                  for c, made, moved in i["produces"]]} for i in self.view("industries")]

    def stations(self):
        names = self.company_names()
        return [s | {"name": plain(s["name"]), "owner": names.get(s["owner_id"], s["owner_id"]), "facilities": [n for b, n in FACILITIES.items() if s["facilities"] >> b & 1],
                     "cargo": {self.label(c): {"waiting": n, "rating_pct": r} for c, n, r in s["cargo"]}} for s in self.view("stations")]

    def vehicles(self, owner=None, vtype=None):
        names, out = self.company_names(), []
        want = ({} if owner is None else {"owner": owner}) | ({} if vtype is None else {"type": VTYPES.index(vtype)})
        for v in self.view("vehicles", **want):
            kind = v["order"]
            order = {"type": ORDERS[kind] if kind < len(ORDERS) else kind} | ({"station": plain(v["station"])} if kind in (1, 3, 6, 8) else {})
            out.append({
                "id": v["id"], "type": VTYPES[v["type"]], "number": v["number"], "name": v["name"], "owner": names.get(v["owner_id"], v["owner_id"]),
                "owner_id": v["owner_id"], "engine": plain(v["engine"]), "parts": v["parts"], "location": v["location"],
                "speed_kmh": v["speed"] // 2 if v["type"] in (1, 2) else v["speed"], "stopped": v["stopped"], "crashed": v["crashed"], "lost": v["lost"],
                "hidden_in_depot_or_tunnel": v["hidden"], "profit_this_year": v["profit"], "profit_last_year": v["profit_last"], "value": v["value"],
                "age_years": round(v["age"] / 365.25, 1), "max_age_years": round(v["max_age"] / 365.25, 1), "reliability_pct": round(v["reliability"] * 100 / 65536),
                "breakdowns_since_service": v["breakdowns"], "order": order, "cargo": {self.label(c): {"loaded": n, "capacity": room} for c, n, room in v["cargo"]}})
        return out

    def orders(self, vehicle_id):
        return [{"type": ORDERS[k] if k < len(ORDERS) else k, "current": now} | ({"station": plain(st)} if k in (1, 6, 8) else {})
                for k, now, st in self.view("orders", vehicle=vehicle_id)]

    def subsidies(self):
        names = self.company_names()
        return [s | {"cargo": self.label(s["cargo"]), "from": plain(s["from"]), "to": plain(s["to"]), "awarded_to": names.get(s["awarded_to"])} for s in self.view("subsidies")]

    def signs(self):
        names = self.company_names()
        return [{"text": s["text"], "owner": names.get(s["owner_id"], s["owner_id"]), "location": s["location"]} for s in self.view("signs")]

    def raw_map(self):
        """As in game.py, with only the bytes the map uses: 0 type, 1 height, 4 owner and 7 bridge or signal."""
        sx, sy = self.map_size()
        out, step = np.zeros((sy, sx, 8), np.uint8), max(1, ROWS // sx)
        for y in range(0, sy, step):
            h = min(step, sy - y)
            out[y:y + h, :, [0, 1, 4, 7]] = np.frombuffer(bytes.fromhex(self.view("map", y=y, h=h)), np.uint8).reshape(h, sx, 4)
        return out

    def tile(self, x, y):
        sx, sy = self.map_size()
        if not (0 <= x < sx and 0 <= y < sy):
            raise MemError(f"Outside the {sx}x{sy} map")
        kind, height, m2, m1 = self.ask("tiles", x=x, y=y, w=1, h=1)["tiles"][0][:4]
        t = kind >> 4
        out = {"x": x, "y": y, "type": TILE_TYPES[t] if t < len(TILE_TYPES) else t, "height": height}
        if t == 5:
            out["station"] = next((s["name"] for s in self.stations() if s["id"] == m2), None)
        elif t == 8:
            out["industry_id"] = m2
        elif t == 3:
            out["town_id"] = m2
        if t not in (3, 7, 8):
            out["owner"] = self.company_names().get(m1 & 0x1F)
        return out
