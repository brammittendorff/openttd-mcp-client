"""Decodes OpenTTD 16.0 (win64) game state. Offsets come from MSVC's class layout report on the 16.0 source."""
import ctypes
import datetime
import hashlib
import re
import struct
import time
from pathlib import Path

from ottd_mem import MemError, Process, find_pools

KNOWN_SHA256 = "90c82ddd0136088cd705c95cbe3e249dd9455a5a2fc142693286e23b118e0af7"
VTYPES = ["train", "road", "ship", "aircraft"]
TILE_TYPES = ["clear", "railway", "road", "house", "trees", "station", "water", "void", "industry",
              "tunnel/bridge", "object"]
ORDERS = ["nothing", "go to station", "go to depot", "loading", "leaving station", "dummy", "go to waypoint",
          "conditional", "implicit stop"]
FACILITIES = {0: "train", 1: "truck", 2: "bus", 3: "airport", 4: "dock", 7: "waypoint"}
EXPENSES = ["construction", "new_vehicles", "train_running", "road_running", "aircraft_running", "ship_running",
            "property", "train_income", "road_income", "aircraft_income", "ship_income", "loan_interest", "other"]
SPECIAL_OWNERS = {0x0F: "town", 0x10: "nobody", 0x11: "water", 0x12: "deity"}
ENGINE_NAMES = (Path(__file__).parent / "engine_names.txt").read_text(encoding="utf-8").splitlines()


def g(raw, fmt, off):
    return struct.unpack_from("<" + fmt, raw, off)[0]


def ymd(days):
    """OpenTTD date (days since year 0, proleptic Gregorian) to ISO text."""
    try:
        return (datetime.date(1, 1, 1) + datetime.timedelta(days=days - 366)).isoformat()
    except (OverflowError, ValueError):
        return None


def own_client_name():
    """Reads only the client_name line of the user's OpenTTD config."""
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf)
    for f in ("private.cfg", "openttd.cfg"):
        try:
            text = (Path(buf.value) / "OpenTTD" / f).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.search(r"^client_name\s*=\s*(.+)$", text, re.M)
        if m:
            return m[1].strip().strip('"')
    return None


# Surnames from strings.cpp (temperate/arctic/tropic); unnamed companies may show as "<surname> & Co."
SURNAMES = ("Adams Allan Baker Bigwig Black Bloggs Brown Campbell Gordon Hamilton Hawthorn Higgins Green Gribble Jones "
            "McAlpine MacDonald McIntosh Muir Murphy Nelson O'Donnell Parker Phillips Pilkington Quigley Sharkey Thomson Watkins").split()


def default_company_name(r):
    """Name the game generates for a company without a custom name; r is the raw Company struct."""
    seed, name = int.from_bytes(r[0:4], "little"), int.from_bytes(r[4:8], "little")
    return f"{SURNAMES[len(SURNAMES) * (seed >> 16 & 255) >> 8]} & Co." if name == 0x70E6 else f"Company {r[7864] + 1} (unnamed)"


class Game:
    def __init__(self):
        self.p = Process()
        try:
            self._attach()
        except BaseException:
            self.p.close()
            raise

    def _attach(self):
        exe = Path(self.p.ps.exe()).read_bytes()
        if hashlib.sha256(exe).hexdigest() != KNOWN_SHA256:
            raise MemError("This OpenTTD build is not the official 16.0 win64 one; the offsets would be wrong")
        self.pools = {k: v[0] for k, v in find_pools(self.p).items()}
        missing = {"Company", "Town", "Industry", "Station", "Vehicle", "Engine"} - self.pools.keys()
        if missing:
            raise MemError(f"Pools not found: {missing}")
        self._scan_globals()

    def _scan_globals(self):
        addr, size = self.p.sections[".data"]
        d = self.p.read(addr, size & ~7)
        u = struct.unpack(f"<{len(d) // 4}I", d)
        self.map_addr = self.date_addr = self.cargo_addr = self.tiles_addr = None
        for i in range(len(u) - 5):
            lx = u[i]
            if 6 <= lx <= 12 and u[i + 2] == 1 << lx and 6 <= u[i + 1] <= 12 and u[i + 3] == 1 << u[i + 1] \
                    and u[i + 4] == u[i + 2] * u[i + 3] and u[i + 5] == u[i + 4] - 1:
                self.map_addr = addr + i * 4
                break
        # {year, month, date} triples; calendar and economy clocks both have this shape.
        for i in range(len(u) - 2):
            y, m, days = u[i:i + 3]
            if 0 < y < 9999 and m < 12 and y * 365 <= days <= y * 366 + 366 and (ymd(days) or "")[:7] == f"{y:04}-{m + 1:02}":
                self.date_addr = addr + i * 4
                break
        for lab in (b"PASS", b"SSAP"):
            i = d.find(lab)
            while i >= 0 and self.cargo_addr is None:
                labels = [d[i + 80 * k:i + 80 * k + 4] for k in range(3)]
                if all(len(x) == 4 and re.fullmatch(rb"[A-Z0-9_]{4}", x) for x in labels):
                    self.cargo_addr, self.cargo_rev = addr + i, lab == b"SSAP"
                i = d.find(lab, i + 1)
        if self.map_addr:
            sample = [(g(r, "H", 0), g(r, "I", 4)) for r in self.items("Industry", 12)][:40]
            q0 = (self.map_addr - addr) // 8
            q = struct.unpack(f"<{len(d) // 8}Q", d)
            for i in range(max(0, q0 - 32), q0 + 32):
                if not 0x10000 < q[i] < 0x7FF000000000 or not sample:
                    continue
                try:
                    hits = sum(t[0] >> 4 == 8 and g(t, "H", 2) == n
                               for n, t in ((n, self.p.read(q[i] + 8 * x, 8)) for n, x in sample))
                except MemError:
                    continue
                if hits > len(sample) // 2:
                    self.tiles_addr = addr + i * 8
                    break

    # -- primitives -------------------------------------------------------
    def pointers(self, pool):
        first_unused, = self.p.unpack("Q", self.pools[pool] + 40)
        data, = self.p.unpack("Q", self.pools[pool] + 64)
        if not first_unused:
            return []
        if first_unused > 2_000_000:
            raise MemError(f"{pool} pool looks corrupt")
        return [x for x in self.p.unpack(f"{first_unused}Q", data) if x]

    def items(self, pool, size):
        """Raw bytes of every object. The game runs on while we read, so vanished objects are skipped."""
        out = []
        for a in self.pointers(pool):
            try:
                out.append(self.p.read(a, size))
            except MemError:
                pass
        return out

    def text(self, raw, *offsets):
        for off in offsets:
            try:
                s = self.p.std_string(raw, off)
            except MemError:
                continue
            if s:
                return re.sub(r"[\ue000-\uf8ff]", "", s)
        return None

    def vector(self, raw, off, size):
        a, b = struct.unpack_from("<QQ", raw, off)
        n = (b - a) // size if a and b > a else 0
        if n > 10000:
            raise MemError("vector too large")
        data = self.p.read(a, n * size) if n else b""
        return [data[i * size:(i + 1) * size] for i in range(n)]

    def map_size(self):
        return self.p.unpack("II", self.map_addr + 8) if self.map_addr else (None, None)

    def xy(self, tile):
        sx, _ = self.map_size()
        return None if tile == 0xFFFFFFFF or not sx else {"x": tile % sx, "y": tile // sx}

    def date(self):
        return ymd(self.p.unpack("I", self.date_addr + 8)[0]) if self.date_addr else None

    def cargos(self):
        if self.cargo_addr is None:
            return {}
        raw = self.p.read(self.cargo_addr, 80 * 64)
        out = {}
        for i in range(64):
            if raw[80 * i + 4] != 0xFF:
                lab = raw[80 * i:80 * i + 4]
                out[i] = (lab[::-1] if self.cargo_rev else lab).decode("latin1")
        return out

    # -- objects ----------------------------------------------------------
    def clients(self):
        me = own_client_name()
        out = []
        for r in self.items("NetworkClientInfo", 80) if "NetworkClientInfo" in self.pools else []:
            name = self.text(r, 8)
            out.append({"name": name, "company": None if r[72] > 14 else r[72], "is_you": name == me})
        return out

    def company_names(self):
        out = dict(SPECIAL_OWNERS)
        for r in self.items("Company", 7865):
            out[r[7864]] = self.text(r, 8) or default_company_name(r)
        return out

    def companies(self):
        clients, out = self.clients(), []
        cargos = self.cargos()

        def econ(r, o):
            return {"income": g(r, "q", o), "expenses": -g(r, "q", o + 8), "performance": g(r, "i", o + 272),
                    "company_value": g(r, "q", o + 280),
                    "delivered": {cargos.get(c, c): n for c in range(64) if (n := g(r, "I", o + 16 + 4 * c))}}

        for r in self.items("Company", 8880):
            cid = r[7864]
            out.append({
                "id": cid, "name": self.text(r, 8) or default_company_name(r), "president": self.text(r, 48),
                "players": [c["name"] for c in clients if c["company"] == cid],
                "is_you": any(c["is_you"] and c["company"] == cid for c in clients), "is_ai": bool(r[240]),
                "money": g(r, "q", 152), "loan": g(r, "q", 168), "founded": g(r, "i", 196),
                "months_of_bankruptcy": r[205], "headquarters": self.xy(g(r, "I", 188)),
                # counted by the game itself, in GroupStatistics
                "vehicles": {t: g(r, "H", 7912 + 40 * i + 32) for i, t in enumerate(VTYPES)},
                # the game stores costs positive and income negative; flip so income is positive
                "this_year": {n: -v for i, n in enumerate(EXPENSES) if (v := g(r, "q", 248 + 8 * i))},
                "last_year": {n: -v for i, n in enumerate(EXPENSES) if (v := g(r, "q", 352 + 8 * i))},
                "this_quarter": econ(r, 560), "last_quarter": econ(r, 848) if r[7760] else None})
        return out

    def towns(self):
        names, out = self.company_names(), []
        cargos = self.cargos()
        for r in self.items("Town", 456):
            have, rate = g(r, "H", 190), g(r, "H", 420)
            supplied = {}
            try:
                for s in self.vector(r, 240, 492):
                    made, moved = struct.unpack_from("<II", s, 12)
                    supplied[cargos.get(s[0], s[0])] = {"produced": made, "transported": moved}
            except MemError:
                pass
            out.append({"id": g(r, "H", 0), "name": self.text(r, 120, 152), "population": g(r, "I", 12),
                        "houses": g(r, "I", 8), "is_city": bool(r[424]), "location": self.xy(g(r, "I", 4)),
                        "growing": bool(r[184] & 1), "growth_rate": None if rate == 0xFFFF else rate,
                        "ratings": {names.get(c, c): g(r, "h", 210 + 2 * c) for c in range(15) if have >> c & 1},
                        "last_month": supplied})
        return out

    def industries(self):
        cargos, out = self.cargos(), []
        for r in self.items("Industry", 216):
            produced, accepted = [], []
            try:
                for s in self.vector(r, 40, 250):
                    if s[0] < 64:
                        made, moved = struct.unpack_from("<HH", s, 10)
                        produced.append({"cargo": cargos.get(s[0], s[0]), "last_month": made, "transported": moved,
                                         "transported_pct": round(100 * moved / made) if made else 0})
                town = self.text(self.p.read(g(r, "Q", 16), 184), 120, 152)
                a, b = struct.unpack_from("<QQ", r, 64)
                accepted = [cargos.get(s[0], s[0]) for s in self.vector(r, 64, 24) if s[0] < 64] if b > a else []
            except MemError:
                town = None
            out.append({"id": g(r, "H", 0), "name": self.text(r, 120), "type": r[92], "town": town,
                        "location": self.xy(g(r, "I", 4)), "produces": produced, "accepts": accepted})
        return out

    def stations(self):
        names, cargos, out = self.company_names(), self.cargos(), []
        for a in self.pointers("Station"):
            try:
                r = self.p.read(a, 122)
                if r[121] & 0x80:
                    continue  # waypoints are a smaller class without goods
                goods = self.p.read(a + 464, 24 * 64)
            except MemError:
                continue
            cargo = {}
            for c in range(64):
                e = goods[24 * c:24 * c + 24]
                if e[8] & 2:
                    waiting, ptr = 0, g(e, "Q", 16)
                    if ptr:
                        try:
                            count, reserved = (self.p.unpack("I", ptr + o)[0] for o in (0, 32))
                            waiting = count + reserved
                        except MemError:
                            waiting = None
                    cargo[cargos.get(c, c)] = {"waiting": waiting, "rating_pct": round(e[10] * 100 / 255)}
            out.append({"id": g(r, "H", 8), "name": self.text(r, 40, 80), "owner": names.get(r[120], r[120]),
                        "owner_id": r[120], "location": self.xy(g(r, "I", 12)),
                        "facilities": [n for b, n in FACILITIES.items() if r[121] >> b & 1], "cargo": cargo})
        return out

    def station_names(self):
        return {g(r, "H", 8): self.text(r, 40, 80) for r in self.items("Station", 122)}

    def engine_name(self, r):
        custom = self.text(r, 8)
        idx = g(r, "I", 72 + 40) - self._engine_base
        return custom or (ENGINE_NAMES[idx] if 0 <= idx < len(ENGINE_NAMES) else f"engine {g(r, 'H', 0)}")

    def engines(self):
        raws = self.items("Engine", 272)
        self._engine_base = g(raws[0], "I", 112) if raws else 0
        return {g(r, "H", 0): self.engine_name(r) for r in raws}

    def vehicles(self, owner=None, vtype=None):
        names, cargos, engines = self.company_names(), self.cargos(), self.engines()
        stations, out = self.station_names(), []
        raw = {}
        for a in self.pointers("Vehicle"):
            try:
                raw[a] = self.p.read(a, 464)
            except MemError:
                pass
        for r in raw.values():
            t, sub = r[92], r[407]
            if t > 3 or (t < 2 and not sub & 1) or (t == 3 and sub > 2):
                continue  # effects, wagons / articulated parts, aircraft shadows
            if (owner is not None and r[289] != owner) or (vtype and VTYPES[t] != vtype):
                continue
            load, parts, w, seen = {}, 0, r, set()
            while w is not None:
                parts += 1
                if g(w, "H", 394):
                    e = load.setdefault(cargos.get(w[392], w[392]), [0, 0])
                    e[0] += g(w, "I", 336)
                    e[1] += g(w, "H", 394)
                nxt = g(w, "Q", 96)
                if nxt in seen:
                    break
                seen.add(nxt)
                w = raw.get(nxt)
            kind, dest, flags = r[408] & 15, g(r, "H", 410), g(r, "H", 80)
            order = {"type": ORDERS[kind] if kind < len(ORDERS) else kind}
            if kind in (1, 3, 6, 8):
                order["station"] = stations.get(dest)
            speed = g(r, "H", 306)
            out.append({
                "id": g(r, "I", 88), "type": VTYPES[t], "number": g(r, "H", 304), "name": self.text(r, 8),
                "owner": names.get(r[289], r[289]), "owner_id": r[289], "engine": engines.get(g(r, "H", 300)),
                "parts": parts,
                # world position / 16; the tile field is 0 for aircraft in flight
                "location": {"x": g(r, "i", 276) // 16, "y": g(r, "i", 280) // 16},
                "speed_kmh": speed // 2 if t in (1, 2) else speed,
                "stopped": bool(r[406] & 2), "crashed": bool(r[406] & 128), "lost": bool(flags & 128),
                "hidden_in_depot_or_tunnel": bool(r[406] & 1),
                "profit_this_year": g(r, "q", 152) >> 8, "profit_last_year": g(r, "q", 160) >> 8,
                "value": g(r, "q", 168), "age_years": round(g(r, "i", 248) / 365.25, 1),
                "max_age_years": round(g(r, "i", 256) / 365.25, 1),
                "reliability_pct": round(g(r, "H", 268) * 100 / 65536),
                "breakdowns_since_service": r[274], "order": order,
                "cargo": {k: {"loaded": v[0], "capacity": v[1]} for k, v in load.items()}})
        return out

    def orders(self, vehicle_id):
        stations = self.station_names()
        for a in self.pointers("Vehicle"):
            r = self.p.read(a, 464)
            if g(r, "I", 88) == vehicle_id:
                ptr = g(r, "Q", 424)
                if r[92] > 3 or not ptr:
                    return []
                out = []
                for o in self.vector(self.p.read(ptr, 56), 16, 12):
                    kind, dest = o[0] & 15, g(o, "H", 2)
                    e = {"type": ORDERS[kind] if kind < len(ORDERS) else kind, "current": len(out) == r[78]}
                    if kind in (1, 6, 8):
                        e["station"] = stations.get(dest)
                    out.append(e)
                return out
        raise MemError(f"No vehicle with id {vehicle_id}")

    def subsidies(self):
        cargos, names = self.cargos(), self.company_names()
        towns = {g(r, "H", 0): self.text(r, 120, 152) for r in self.items("Town", 184)}
        inds = {g(r, "H", 0): self.text(r, 120) for r in self.items("Industry", 152)}

        def src(r, o):
            i, t = g(r, "H", o), r[o + 2]
            return {0: inds, 1: towns}.get(t, {}).get(i) or f"{['industry', 'town', 'headquarters'][min(t, 2)]} {i}"

        return [{"cargo": cargos.get(r[2], r[2]), "from": src(r, 8), "to": src(r, 12), "months_left": g(r, "H", 4),
                 "awarded_to": names.get(r[6]) if r[6] != 0xFF else None} for r in self.items("Subsidy", 16)]

    def signs(self):
        names = self.company_names()
        return [{"text": self.text(r, 8), "owner": names.get(r[68], r[68]),
                 "location": {"x": g(r, "i", 56) // 16, "y": g(r, "i", 60) // 16}} for r in self.items("Sign", 72)]

    def tile(self, x, y):
        sx, sy = self.map_size()
        if not self.tiles_addr:
            raise MemError("Tile array not located")
        if not (0 <= x < sx and 0 <= y < sy):
            raise MemError(f"Outside the {sx}x{sy} map")
        base, = self.p.unpack("Q", self.tiles_addr)
        r = self.p.read(base + 8 * (y * sx + x), 8)
        t = r[0] >> 4
        out = {"x": x, "y": y, "type": TILE_TYPES[t] if t < len(TILE_TYPES) else t, "height": r[1]}
        if t == 5:
            out["station"] = self.station_names().get(g(r, "H", 2))
        elif t == 8:
            out["industry_id"] = g(r, "H", 2)
        elif t == 3:
            out["town_id"] = g(r, "H", 2)
        if t not in (3, 7, 8):
            out["owner"] = self.company_names().get(r[4] & 0x1F)
        return out


if __name__ == "__main__":
    t0 = time.time()
    game = Game()
    print(f"attached in {time.time() - t0:.1f}s", game.date(), game.map_size(), bool(game.tiles_addr), game.cargos())
