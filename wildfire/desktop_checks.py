"""Desktop Linux probes: CPU, memory/PSI, DRM GPU, storage, audio, mem_probe."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import CpuThresholds, GpuThresholds, MemoryThresholds, StorageThresholds
from .schema import CheckResult


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def check_cpu_desktop(
    sys_root: Path = Path("/sys"),
    proc_root: Path = Path("/proc"),
    limits: CpuThresholds | None = None,
) -> CheckResult:
    limits = limits or CpuThresholds()
    load_raw = _read_text(proc_root / "loadavg") or ""
    load_1m = float(load_raw.split()[0]) if load_raw.split() else 0.0
    cpus = os.cpu_count() or 1

    freqs_mhz: list[float] = []
    cpu_dir = sys_root / "devices" / "system" / "cpu"
    if cpu_dir.is_dir():
        for freq_file in sorted(cpu_dir.glob("cpu[0-9]*/cpufreq/scaling_cur_freq")):
            khz = _read_int(freq_file)
            if khz is not None:
                freqs_mhz.append(round(khz / 1000.0, 1))

    temps_c: dict[str, float] = {}
    hwmon_dir = sys_root / "class" / "hwmon"
    if hwmon_dir.is_dir():
        for dev in sorted(hwmon_dir.glob("hwmon*")):
            chip = _read_text(dev / "name") or dev.name
            for temp_in in sorted(dev.glob("temp*_input")):
                millic = _read_int(temp_in)
                if millic is not None and 0 < millic < 150000:
                    label = _read_text(dev / temp_in.name.replace("_input", "_label")) or temp_in.stem
                    temps_c[f"{chip}:{label}"] = round(millic / 1000.0, 1)

    peak_c = max(temps_c.values()) if temps_c else None
    load_ratio = round(load_1m / cpus, 2)
    if (peak_c is not None and peak_c >= limits.temp_crit_c) or load_ratio >= limits.load_per_core_crit:
        status = "CRIT"
    elif (peak_c is not None and peak_c >= limits.temp_warn_c) or load_ratio >= limits.load_per_core_warn:
        status = "WARN"
    else:
        status = "OK"

    return CheckResult(
        name="cpu_desktop",
        status=status,
        summary=f"load/core {load_ratio}, peak {peak_c if peak_c is not None else 'n/a'} C",
        metrics={
            "cores": cpus,
            "load_1m": load_1m,
            "load_per_core": load_ratio,
            "avg_freq_mhz": round(sum(freqs_mhz) / len(freqs_mhz), 1) if freqs_mhz else None,
            "peak_temp_c": peak_c,
            "sensors_c": temps_c,
        },
    )


def check_memory_psi(
    proc_root: Path = Path("/proc"),
    limits: MemoryThresholds | None = None,
) -> CheckResult:
    limits = limits or MemoryThresholds()
    values: dict[str, int] = {}
    meminfo = _read_text(proc_root / "meminfo") or ""
    for line in meminfo.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].isdigit():
            values[parts[0].rstrip(":")] = int(parts[1])

    total_kb = values.get("MemTotal", 0)
    avail_kb = values.get("MemAvailable", 0)
    swap_total = values.get("SwapTotal", 0)
    swap_free = values.get("SwapFree", 0)
    if total_kb <= 0:
        return CheckResult("memory_psi", "CRIT", "MemTotal missing or zero", {})

    avail_pct = round((avail_kb / total_kb) * 100.0, 1)
    swap_used_pct = round(((swap_total - swap_free) / swap_total) * 100.0, 1) if swap_total > 0 else 0.0

    psi_some_avg10 = 0.0
    psi_text = _read_text(proc_root / "pressure" / "memory") or ""
    for line in psi_text.splitlines():
        if line.startswith("some "):
            for token in line.split()[1:]:
                if token.startswith("avg10="):
                    psi_some_avg10 = float(token.split("=", 1)[1])

    if avail_pct < limits.avail_crit_pct or psi_some_avg10 >= limits.psi_some_avg10_crit:
        status = "CRIT"
    elif (
        avail_pct < limits.avail_warn_pct
        or psi_some_avg10 >= limits.psi_some_avg10_warn
        or swap_used_pct >= limits.swap_used_warn_pct
    ):
        status = "WARN"
    else:
        status = "OK"

    return CheckResult(
        name="memory_psi",
        status=status,
        summary=f"{avail_pct}% RAM free, PSI avg10 {psi_some_avg10}",
        metrics={
            "total_gib": round(total_kb / (1024**2), 2),
            "available_gib": round(avail_kb / (1024**2), 2),
            "available_pct": avail_pct,
            "swap_used_pct": swap_used_pct,
            "psi_some_avg10": psi_some_avg10,
        },
    )


def check_gpu_drm(
    sys_root: Path = Path("/sys"),
    limits: GpuThresholds | None = None,
) -> CheckResult:
    limits = limits or GpuThresholds()
    drm_dir = sys_root / "class" / "drm"
    cards: list[dict[str, Any]] = []
    worst = "OK"

    if drm_dir.is_dir():
        for card in sorted(drm_dir.glob("card[0-9]*")):
            if "-" in card.name:
                continue
            dev = card / "device"
            vram_total = _read_int(dev / "mem_info_vram_total")
            vram_used = _read_int(dev / "mem_info_vram_used")
            busy_pct = _read_int(dev / "gpu_busy_percent")
            entry: dict[str, Any] = {
                "card": card.name,
                "vendor": _read_text(dev / "vendor"),
                "busy_pct": busy_pct,
            }
            if vram_total and vram_total > 0 and vram_used is not None:
                used_pct = round((vram_used / vram_total) * 100.0, 1)
                entry["vram_total_mib"] = round(vram_total / (1024**2), 1)
                entry["vram_used_pct"] = used_pct
                if used_pct >= limits.vram_used_crit_pct:
                    worst = "CRIT"
                elif used_pct >= limits.vram_used_warn_pct and worst != "CRIT":
                    worst = "WARN"
            cards.append(entry)

    summary = f"{len(cards)} DRM adapter(s) detected" if cards else "no DRM GPU cards exposed"
    return CheckResult("gpu_drm", worst, summary, {"cards": cards})


def check_storage_desktop(
    limits: StorageThresholds | None = None,
    mounts: tuple[Path, ...] | None = None,
) -> CheckResult:
    limits = limits or StorageThresholds()
    targets = mounts if mounts is not None else tuple(Path(m) for m in limits.mounts)
    seen: set[int] = set()
    items: list[dict[str, Any]] = []
    status = "OK"

    for mount in targets:
        if not mount.exists():
            continue
        dev_id = os.stat(mount).st_dev
        if dev_id in seen:
            continue
        seen.add(dev_id)
        usage = shutil.disk_usage(mount)
        used_pct = round(((usage.total - usage.free) / usage.total) * 100.0, 1)
        if used_pct >= limits.used_crit_pct:
            status = "CRIT"
        elif used_pct >= limits.used_warn_pct and status != "CRIT":
            status = "WARN"
        items.append(
            {
                "mount": str(mount),
                "used_pct": used_pct,
                "free_gib": round(usage.free / (1024**3), 2),
            }
        )

    return CheckResult("storage_desktop", status, f"checked {len(items)} filesystem(s)", {"filesystems": items})


def check_desktop_audio() -> CheckResult:
    if shutil.which("systemctl") is None:
        return CheckResult("desktop_audio", "OK", "systemctl not installed", {})

    states: dict[str, str] = {}
    for unit in ("pipewire.service", "wireplumber.service"):
        proc = subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        states[unit] = proc.stdout.strip() or "unknown"

    active = [u for u, st in states.items() if st == "active"]
    status = "OK" if len(active) == len(states) else "WARN"
    return CheckResult(
        name="desktop_audio",
        status=status,
        summary=f"{len(active)}/{len(states)} audio units active",
        metrics={"units": states},
    )


def run_mem_probe(binary: Path, size_mib: int = 64) -> CheckResult:
    if not binary.is_file():
        return CheckResult("mem_probe", "OK", "compiled C probe not present", {"binary": str(binary)})

    proc = subprocess.run(
        [str(binary), str(size_mib)],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode != 0:
        return CheckResult("mem_probe", "CRIT", proc.stderr.strip() or "mem_probe failed", {})

    payload = json.loads(proc.stdout)
    status = "OK" if payload["mismatches"] == 0 else "CRIT"
    return CheckResult(
        name="mem_probe",
        status=status,
        summary=f"{payload['throughput_gib_s']} GiB/s, {payload['mismatches']} mismatches",
        metrics=payload,
    )
