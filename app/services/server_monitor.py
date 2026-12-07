"""Read-only Linux host metrics using procfs, sysfs and statvfs."""
from __future__ import annotations

import os
import re
import threading
import time

_SKIP_FS = {
    "autofs", "binfmt_misc", "bpf", "cgroup", "cgroup2", "configfs",
    "debugfs", "devpts", "devtmpfs", "fusectl", "hugetlbfs", "mqueue",
    "overlay", "proc", "pstore", "rpc_pipefs", "securityfs", "sysfs",
    "tracefs",
}
_DISK_LOCK = threading.Lock()
_DISK_PREVIOUS = None
_PUBLIC_METRICS_TTL_SECONDS = 15.0
_PUBLIC_METRICS_LOCK = threading.Lock()
_PUBLIC_METRICS_CACHE = None


def _read_text(path):
    try:
        with open(path, "r", encoding="ascii", errors="replace") as handle:
            return handle.read()
    except (OSError, UnicodeError):
        return None


def _cpu_counters():
    data = _read_text("/proc/stat")
    if not data:
        return None
    fields = data.splitlines()[0].split()
    if not fields or fields[0] != "cpu":
        return None
    try:
        values = [int(value) for value in fields[1:]]
    except ValueError:
        return None
    if len(values) < 4:
        return None
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values), idle


def _cpu_usage():
    before = _cpu_counters()
    if before is None:
        return None
    time.sleep(0.12)
    after = _cpu_counters()
    if after is None:
        return None
    total_delta = after[0] - before[0]
    idle_delta = after[1] - before[1]
    if total_delta <= 0:
        return None
    return round(max(0.0, min(100.0, 100.0 * (total_delta - idle_delta) / total_delta)), 1)


def _memory():
    raw = _read_text("/proc/meminfo")
    if not raw:
        return {"available": False}
    values = {}
    for line in raw.splitlines():
        match = re.match(r"^([A-Za-z_()]+):\s+(\d+)\s+kB", line)
        if match:
            values[match.group(1)] = int(match.group(2)) * 1024
    total, available = values.get("MemTotal"), values.get("MemAvailable")
    if not total or available is None:
        return {"available": False}
    used = max(0, total - available)
    return {
        "available": True, "total_bytes": total, "used_bytes": used,
        "available_bytes": available, "used_percent": round(used * 100 / total, 1),
        "swap_total_bytes": values.get("SwapTotal", 0),
        "swap_free_bytes": values.get("SwapFree", 0),
    }


def _mounts():
    raw = _read_text("/proc/self/mounts")
    if not raw:
        return []
    mounts, seen = [], set()
    # /proc mount tables encode spaces, tabs and backslashes as octal escapes.
    translations = (("\\040", " "), ("\\011", "\t"), ("\\134", "\\"))
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        device, mountpoint, filesystem = fields[:3]
        for encoded, decoded in translations:
            mountpoint = mountpoint.replace(encoded, decoded)
        if filesystem in _SKIP_FS or mountpoint in seen:
            continue
        seen.add(mountpoint)
        try:
            usage = os.statvfs(mountpoint)
            total = usage.f_blocks * usage.f_frsize
            free = usage.f_bavail * usage.f_frsize
            if total <= 0:
                continue
            used = max(0, total - free)
            mounts.append({
                "device": device, "mountpoint": mountpoint, "filesystem": filesystem,
                "total_bytes": total, "used_bytes": used, "free_bytes": free,
                "used_percent": round(used * 100 / total, 1),
            })
        except OSError:
            continue
    mounts.sort(key=lambda item: (item["mountpoint"] != "/", item["mountpoint"]))
    return mounts[:40]


def _disk_counters():
    raw = _read_text("/proc/diskstats")
    if not raw:
        return {}
    result = {}
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) < 14:
            continue
        major, minor, name = fields[:3]
        if os.path.exists(f"/sys/dev/block/{major}:{minor}/partition"):
            continue
        try:
            reads = int(fields[3])
            sectors_read = int(fields[5])
            writes = int(fields[7])
            sectors_written = int(fields[9])
        except (ValueError, IndexError):
            continue
        result[name] = (reads, sectors_read, writes, sectors_written)
    return result


def _disk_io():
    global _DISK_PREVIOUS
    now = time.monotonic()
    current = _disk_counters()
    with _DISK_LOCK:
        previous = _DISK_PREVIOUS
        _DISK_PREVIOUS = (now, current)
    if previous is None:
        return [{"device": name, "read_bytes_per_second": None,
                 "write_bytes_per_second": None} for name in sorted(current)]
    previous_time, previous_values = previous
    elapsed = now - previous_time
    if elapsed <= 0:
        return []
    output = []
    for name, counters in sorted(current.items()):
        old = previous_values.get(name)
        if old is None:
            read_rate = write_rate = None
        else:
            # Linux /proc/diskstats sectors are reported in 512-byte units.
            read_rate = max(0, counters[1] - old[1]) * 512 / elapsed
            write_rate = max(0, counters[3] - old[3]) * 512 / elapsed
        output.append({
            "device": name,
            "read_bytes_per_second": round(read_rate, 1) if read_rate is not None else None,
            "write_bytes_per_second": round(write_rate, 1) if write_rate is not None else None,
        })
    return output[:32]


def _temperature_value(raw):
    try:
        value = float(raw.strip())
    except (AttributeError, ValueError):
        return None
    if abs(value) > 1000:
        value /= 1000.0
    return round(value, 1) if -20 <= value <= 150 else None


def _temperatures():
    readings = []
    root = "/sys/class/thermal"
    try:
        zones = sorted(name for name in os.listdir(root) if re.fullmatch(r"thermal_zone\d+", name))
    except OSError:
        zones = []
    for zone in zones:
        base = os.path.join(root, zone)
        value = _temperature_value(_read_text(os.path.join(base, "temp")))
        if value is None:
            continue
        label = (_read_text(os.path.join(base, "type")) or zone).strip()
        readings.append({"sensor": label or zone, "celsius": value, "source": "thermal"})

    root = "/sys/class/hwmon"
    try:
        devices = sorted(os.listdir(root))
    except OSError:
        devices = []
    for device in devices:
        base = os.path.join(root, device)
        name = (_read_text(os.path.join(base, "name")) or device).strip()
        try:
            inputs = sorted(entry for entry in os.listdir(base)
                            if re.fullmatch(r"temp\d+_input", entry))
        except OSError:
            continue
        for entry in inputs:
            value = _temperature_value(_read_text(os.path.join(base, entry)))
            if value is None:
                continue
            number = entry.split("_", 1)[0].replace("temp", "")
            label = (_read_text(os.path.join(base, f"temp{number}_label")) or f"Sensor {number}").strip()
            readings.append({"sensor": f"{name} — {label}", "celsius": value, "source": "hwmon"})

    unique = {}
    for item in readings:
        unique[(item["sensor"], item["celsius"])] = item
    return list(unique.values())[:32]


def get_system_metrics():
    """Best-effort snapshot; inaccessible or missing kernel interfaces are optional."""
    try:
        values = (_read_text("/proc/uptime") or "").split()
        uptime = float(values[0]) if values else None
    except (ValueError, IndexError):
        uptime = None
    try:
        load = list(os.getloadavg())
    except (AttributeError, OSError):
        load = None
    return {
        "timestamp": time.time(),
        "hostname": os.uname().nodename if hasattr(os, "uname") else "Linux",
        "uptime_seconds": round(uptime, 1) if uptime is not None else None,
        "load_average": [round(item, 2) for item in load] if load else None,
        "cpu_percent": _cpu_usage(),
        "memory": _memory(),
        "filesystems": _mounts(),
        "disk_io": _disk_io(),
        "temperatures": _temperatures(),
    }


def _aggregate_disk_percent(filesystems):
    """Coarse disk figure without leaking mountpoints or device names."""
    for item in filesystems:
        if item["mountpoint"] == "/":
            return item["used_percent"]
    percents = [item["used_percent"] for item in filesystems
                if item.get("used_percent") is not None]
    return max(percents) if percents else None


def get_public_system_metrics():
    """Sanitized snapshot for unauthenticated visitors.

    Only coarse health numbers leave this module: no hostnames, addresses,
    mountpoints, device or filesystem names, sensor labels, paths, process
    names or OS build details. Results are cached because sampling costs a
    short sleep and this endpoint is reachable without authentication.
    """
    global _PUBLIC_METRICS_CACHE
    now = time.monotonic()
    with _PUBLIC_METRICS_LOCK:
        cached = _PUBLIC_METRICS_CACHE
        if cached is not None and now - cached[0] < _PUBLIC_METRICS_TTL_SECONDS:
            return cached[1]

    memory = _memory()
    try:
        load = list(os.getloadavg())
    except (AttributeError, OSError):
        load = None
    try:
        values = (_read_text("/proc/uptime") or "").split()
        uptime = float(values[0]) if values else None
    except (ValueError, IndexError):
        uptime = None

    payload = {
        "cpu_percent": _cpu_usage(),
        "memory_percent": memory.get("used_percent") if memory.get("available") else None,
        "disk_percent": _aggregate_disk_percent(_mounts()),
        "load_average": [round(item, 2) for item in load] if load else None,
        "uptime_seconds": round(uptime, 1) if uptime is not None else None,
    }
    with _PUBLIC_METRICS_LOCK:
        _PUBLIC_METRICS_CACHE = (now, payload)
    return payload
