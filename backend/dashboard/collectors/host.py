"""Host metrics from /proc and /sys. Read-only, no subprocesses, no privileges."""
from __future__ import annotations

import os
import time
from pathlib import Path


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def _num(path: str) -> float | None:
    v = _read(path)
    try:
        return float(v) if v is not None else None
    except ValueError:
        return None


def parse_meminfo(text: str) -> dict:
    kb = {}
    for line in text.splitlines():
        k, _, rest = line.partition(":")
        parts = rest.split()
        if parts:
            kb[k] = int(parts[0])
    total, avail = kb.get("MemTotal", 0), kb.get("MemAvailable", 0)
    swap_t, swap_f = kb.get("SwapTotal", 0), kb.get("SwapFree", 0)
    return {
        "total_mb": round(total / 1024),
        "available_mb": round(avail / 1024),
        "used_pct": round(100 * (total - avail) / total, 1) if total else None,
        "swap_used_mb": round((swap_t - swap_f) / 1024),
    }


def parse_cpu_times(text: str) -> tuple[int, int]:
    """Return (busy, total) jiffies from the first line of /proc/stat."""
    fields = [int(x) for x in text.splitlines()[0].split()[1:]]
    idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
    total = sum(fields[:8])
    return total - idle, total


class HostCollector:
    name = "host"
    interval = 15.0

    def __init__(self, net_iface: str | None = None):
        self._prev_cpu: tuple[int, int] | None = None
        self._prev_net: tuple[float, int, int] | None = None
        self._net_iface = net_iface

    def _default_iface(self) -> str | None:
        route = _read("/proc/net/route")
        for line in (route or "").splitlines()[1:]:
            f = line.split()
            if len(f) > 2 and f[1] == "00000000":
                return f[0]
        return None

    async def fetch(self) -> dict:
        stat = _read("/proc/stat")
        cpu_pct = None
        if stat:
            cur = parse_cpu_times(stat)
            if self._prev_cpu and cur[1] > self._prev_cpu[1]:
                cpu_pct = round(100 * (cur[0] - self._prev_cpu[0]) / (cur[1] - self._prev_cpu[1]), 1)
            self._prev_cpu = cur

        mem = parse_meminfo(_read("/proc/meminfo") or "")
        load = (_read("/proc/loadavg") or "").split()[:3]
        up_raw = _read("/proc/uptime")
        up = float(up_raw.split()[0]) if up_raw else None  # file holds "uptime idle"
        sv = os.statvfs("/")
        disk_total = sv.f_blocks * sv.f_frsize
        disk_free = sv.f_bavail * sv.f_frsize

        temp = None
        for z in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
            if _read(f"{z}/type") == "x86_pkg_temp":
                t = _num(f"{z}/temp")
                temp = round(t / 1000, 1) if t is not None else None
                break

        bat = None
        b = "/sys/class/power_supply/BAT0"
        if os.path.isdir(b):
            full, design = _num(f"{b}/energy_full"), _num(f"{b}/energy_full_design")
            bat = {
                "percent": _num(f"{b}/capacity"),
                "status": _read(f"{b}/status"),
                "health_pct": round(100 * full / design) if full and design else None,
                "cycles": _num(f"{b}/cycle_count"),
            }
        ac = None
        for p in Path("/sys/class/power_supply").glob("A*"):
            v = _num(f"{p}/online")
            if v is not None:
                ac = bool(v)
                break

        iface = self._net_iface or self._default_iface()
        net = None
        if iface:
            for line in (_read("/proc/net/dev") or "").splitlines():
                name, _, rest = line.partition(":")
                if name.strip() == iface:
                    f = rest.split()
                    rx, tx, now = int(f[0]), int(f[8]), time.monotonic()
                    if self._prev_net:
                        dt = now - self._prev_net[0]
                        if dt > 0:
                            net = {"iface": iface,
                                   "rx_kbps": round((rx - self._prev_net[1]) * 8 / 1000 / dt, 1),
                                   "tx_kbps": round((tx - self._prev_net[2]) * 8 / 1000 / dt, 1)}
                    self._prev_net = (now, rx, tx)
                    break

        return {
            "cpu_pct": cpu_pct,
            "load": [float(x) for x in load],
            "mem": mem,
            "disk": {"total_gb": round(disk_total / 1e9, 1), "free_gb": round(disk_free / 1e9, 1),
                     "used_pct": round(100 * (1 - disk_free / disk_total), 1) if disk_total else None},
            "cpu_temp_c": temp,
            "uptime_s": int(up) if up is not None else None,
            "battery": bat,
            "ac_online": ac,
            "net": net,
        }
