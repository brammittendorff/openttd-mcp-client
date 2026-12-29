"""Read-only access to a running OpenTTD process (Windows x64)."""
import ctypes as C
import struct
from ctypes import wintypes as W

import psutil

k32 = C.WinDLL("kernel32", use_last_error=True)
psapi = C.WinDLL("psapi", use_last_error=True)
k32.OpenProcess.restype = W.HANDLE
k32.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
k32.ReadProcessMemory.argtypes = [W.HANDLE, C.c_void_p, C.c_void_p, C.c_size_t, C.POINTER(C.c_size_t)]
k32.CloseHandle.argtypes = [W.HANDLE]
psapi.EnumProcessModules.argtypes = [W.HANDLE, C.POINTER(W.HMODULE), W.DWORD, C.POINTER(W.DWORD)]

# PROCESS_QUERY_INFORMATION | PROCESS_VM_READ: no write rights are ever requested.
ACCESS = 0x0400 | 0x0010


class MemError(RuntimeError):
    pass


class Process:
    def __init__(self, name="openttd.exe"):
        procs = [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == name]
        if not procs:
            raise MemError("OpenTTD is not running")
        self.ps = procs[0]
        self.pid = self.ps.pid
        self.h = k32.OpenProcess(ACCESS, False, self.pid)
        if not self.h:
            raise MemError(f"OpenProcess failed: {C.get_last_error()}")
        mod, need = W.HMODULE(), W.DWORD()
        if not psapi.EnumProcessModules(self.h, C.byref(mod), C.sizeof(mod), C.byref(need)):
            raise MemError("EnumProcessModules failed")
        self.base = mod.value
        self.sections = self._sections()

    def alive(self):
        return self.ps.is_running()

    def close(self):
        if self.h:
            k32.CloseHandle(self.h)
            self.h = None

    def read(self, addr, n):
        buf, got = C.create_string_buffer(n), C.c_size_t()
        if not k32.ReadProcessMemory(self.h, addr, buf, n, C.byref(got)) or got.value != n:
            raise MemError(f"read of {n} bytes at {addr:#x} failed")
        return buf.raw

    def unpack(self, fmt, addr):
        return struct.unpack("<" + fmt, self.read(addr, struct.calcsize("<" + fmt)))

    def _sections(self):
        pe = self.unpack("I", self.base + 0x3C)[0]
        count, opt = self.unpack("H", self.base + pe + 6)[0], self.unpack("H", self.base + pe + 20)[0]
        out = {}
        for i in range(count):
            raw = self.read(self.base + pe + 24 + opt + 40 * i, 40)
            size, rva = struct.unpack_from("<II", raw, 8)
            out[raw[:8].rstrip(b"\0").decode()] = (self.base + rva, size)
        return out

    def std_string(self, raw, off):
        """Decode an MSVC std::string located at raw[off:off+32]."""
        size, cap = struct.unpack_from("<QQ", raw, off + 16)
        if size > cap or size > 65536:
            raise MemError("not a std::string")
        if cap < 16:
            return raw[off:off + size].decode("utf-8", "replace")
        return self.read(struct.unpack_from("<Q", raw, off)[0], size).decode("utf-8", "replace")


POOLS = ["Company", "Town", "Industry", "Station", "Vehicle", "Engine", "Group", "Depot", "Sign", "OrderList",
         "Subsidy", "Goal", "NetworkClientInfo", "CargoPacket", "LinkGraph"]


def find_pools(p):
    """Locate Pool globals by their name string_view: vtable, type, {ptr,len}, first_free, first_unused, items..."""
    addr, size = p.sections[".data"]
    data = p.read(addr, size & ~7)
    q = struct.unpack(f"<{len(data) // 8}Q", data)
    lo, hi = p.base, p.base + 0x1400000
    lens = {len(n) for n in POOLS}
    out = {}
    for i in range(2, len(q) - 12):
        if q[i + 1] in lens and lo < q[i] < hi and lo < q[i - 2] < hi:
            try:
                name = p.read(q[i], q[i + 1]).decode("ascii")
            except (MemError, UnicodeDecodeError):
                continue
            if name in POOLS:
                out[name] = (addr + (i - 2) * 8, q[i - 2:i + 14])
    return out


if __name__ == "__main__":
    p = Process()
    print(hex(p.base), {k: (hex(a), hex(s)) for k, (a, s) in p.sections.items()})
    for n, (a, w) in sorted(find_pools(p).items()):
        print(f"{n:18} rva={a - p.base:#x}", [hex(x) for x in w])
