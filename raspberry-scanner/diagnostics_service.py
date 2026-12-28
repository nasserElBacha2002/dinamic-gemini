"""Host telemetry for the scanner diagnostics panel (no simulated values)."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import time
from pathlib import Path


def _read_meminfo() -> tuple[int | None, int | None]:
    try:
        total_kb = None
        avail_kb = None
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                avail_kb = int(line.split()[1])
        if total_kb is None:
            return None, None
        used_kb = total_kb - (avail_kb or 0)
        return used_kb * 1024, total_kb * 1024
    except OSError:
        return None, None


def _cpu_load_percent() -> float | None:
    try:
        one, five, _fifteen = os.getloadavg()
        cores = os.cpu_count() or 1
        return round(min(100.0, (one / cores) * 100.0), 1)
    except (OSError, ValueError):
        return None


def _temperature_celsius() -> float | None:
    for cmd in (
        ["vcgencmd", "measure_temp"],
        ["cat", "/sys/class/thermal/thermal_zone0/temp"],
    ):
        try:
            if cmd[0] == "vcgencmd":
                completed = subprocess.run(
                    cmd, check=False, capture_output=True, text=True, timeout=2
                )
                if completed.returncode != 0:
                    continue
                text = completed.stdout.strip()
                if text.startswith("temp="):
                    return float(text.split("=")[1].rstrip("C"))
                continue
            raw = Path(cmd[1]).read_text(encoding="utf-8").strip()
            value = int(raw)
            if value > 200:
                return round(value / 1000.0, 1)
            return float(value)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            continue
    return None


def _uptime_seconds() -> float | None:
    try:
        return float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return None


def collect_diagnostics(
    *,
    storage_path: Path,
    started_at_monotonic: float,
) -> dict[str, object]:
    disk = shutil.disk_usage(storage_path)
    mem_used, mem_total = _read_meminfo()
    uptime = _uptime_seconds()
    return {
        "collected_at_unix": time.time(),
        "platform": platform.platform(),
        "cpu_load_percent": _cpu_load_percent(),
        "memory_used_bytes": mem_used,
        "memory_total_bytes": mem_total,
        "temperature_celsius": _temperature_celsius(),
        "storage_total_bytes": disk.total,
        "storage_free_bytes": disk.free,
        "storage_used_bytes": disk.used,
        "uptime_seconds": uptime,
        "process_uptime_seconds": max(0.0, time.monotonic() - started_at_monotonic),
    }