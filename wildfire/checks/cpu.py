"""CPU load and thermal checks (passive reads of procfs/sysfs only)."""

from __future__ import annotations

import os
from pathlib import Path

from ..schema import CheckResult

LOAD_WARN = 1.0  # per core, 1 minute average
LOAD_CRIT = 2.0
TEMP_WARN_C = 80.0
TEMP_CRIT_C = 90.0


def _cpu_count(sys_root: Path) -> int:
    cpu_dir = sys_root / "devices" / "system" / "cpu"
    if cpu_dir.is_dir():
        cores = 0
        for p in cpu_dir.glob("cpu[0-9]*"):
            if not p.name[3:].isdigit():
                continue
            online = p / "online"
            if online.is_file():
                try:
                    if online.read_text(encoding="utf-8").strip() == "0":
                        continue
                except OSError:
                    pass
            cores += 1
        if cores > 0:
            return cores
    return os.cpu_count() or 1


def _read_loadavg(proc_root: Path) -> tuple[float, float, float] | None:
    try:
        raw = (proc_root / "loadavg").read_text(encoding="utf-8").split()
    except OSError:
        return None
    if len(raw) < 3:
        return None
    try:
        return float(raw[0]), float(raw[1]), float(raw[2])
    except ValueError:
        return None


def read_thermal_zones(sys_root: Path) -> dict[str, float]:
    temps_c: dict[str, float] = {}
    thermal_dir = sys_root / "class" / "thermal"
    if not thermal_dir.is_dir():
        return temps_c
    for zone in sorted(thermal_dir.glob("thermal_zone*")):
        temp_file = zone / "temp"
        if not temp_file.is_file():
            continue
        try:
            raw_millic = int(temp_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        temps_c[zone.name] = round(raw_millic / 1000.0, 1)
    return temps_c


def check_cpu(proc_root: Path = Path("/proc"), sys_root: Path = Path("/sys")) -> CheckResult:
    cores = _cpu_count(sys_root)
    zones_c = read_thermal_zones(sys_root)
    peak_c = max(zones_c.values()) if zones_c else None
    load = _read_loadavg(proc_root)

    metrics: dict[str, object] = {"cores": cores, "peak_c": peak_c, "zones_c": zones_c}
    reasons: list[str] = []
    status = "OK"

    if load is not None:
        load1, load5, load15 = load
        per_core = round(load1 / cores, 2)
        metrics.update(
            {
                "load1": load1,
                "load5": load5,
                "load15": load15,
                "load1_per_core": per_core,
            }
        )
        if per_core >= LOAD_CRIT:
            status = "CRIT"
            reasons.append(f"load {per_core}/core")
        elif per_core >= LOAD_WARN:
            status = "WARN"
            reasons.append(f"load {per_core}/core")
    else:
        metrics["load1"] = None

    if peak_c is not None:
        if peak_c >= TEMP_CRIT_C:
            status = "CRIT"
            reasons.append(f"sensor {peak_c} C")
        elif peak_c >= TEMP_WARN_C and status != "CRIT":
            status = "WARN"
            reasons.append(f"sensor {peak_c} C")

    if reasons:
        summary = "; ".join(reasons)
    elif load is None:
        summary = "load average unavailable"
    else:
        summary = f"load {metrics['load1_per_core']}/core"

    return CheckResult("cpu", status, summary, metrics, 0.0)
