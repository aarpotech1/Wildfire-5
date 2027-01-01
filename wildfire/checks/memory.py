"""Memory and swap pressure checks (passive reads of procfs only)."""

from __future__ import annotations

from pathlib import Path

from ..schema import CheckResult

AVAIL_CRIT_PCT = 5.0
AVAIL_WARN_PCT = 15.0
SWAP_WARN_PCT = 90.0


def _parse_meminfo(proc_root: Path) -> dict[str, int]:
    values: dict[str, int] = {}
    for line in (proc_root / "meminfo").read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].isdigit():
            values[parts[0].rstrip(":")] = int(parts[1])
    return values


def _read_oom_kills(proc_root: Path) -> int | None:
    vmstat = proc_root / "vmstat"
    try:
        lines = vmstat.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        parts = line.split()
        if len(parts) == 2 and parts[0] == "oom_kill" and parts[1].isdigit():
            return int(parts[1])
    return None


def check_memory(proc_root: Path = Path("/proc")) -> CheckResult:
    values = _parse_meminfo(proc_root)
    total_kb = values.get("MemTotal", 0)
    avail_kb = values.get("MemAvailable", 0)
    if total_kb <= 0:
        return CheckResult("memory", "CRIT", "MemTotal missing or zero", {}, 0.0)

    avail_pct = round((avail_kb / total_kb) * 100.0, 1)
    if avail_pct < AVAIL_CRIT_PCT:
        status = "CRIT"
    elif avail_pct < AVAIL_WARN_PCT:
        status = "WARN"
    else:
        status = "OK"

    swap_total_kb = values.get("SwapTotal", 0)
    swap_free_kb = values.get("SwapFree", 0)
    swap_used_pct = 0.0
    if swap_total_kb > 0:
        swap_used_pct = round(((swap_total_kb - swap_free_kb) / swap_total_kb) * 100.0, 1)
    oom_kills = _read_oom_kills(proc_root)

    reasons = [f"{avail_pct}% memory available"]
    if swap_total_kb > 0 and swap_used_pct >= SWAP_WARN_PCT and status != "CRIT":
        status = "WARN"
        reasons.append(f"swap {swap_used_pct}% used")
    if oom_kills:
        if status == "OK":
            status = "WARN"
        reasons.append(f"{oom_kills} oom kill(s)")

    return CheckResult(
        name="memory",
        status=status,
        summary="; ".join(reasons),
        metrics={
            "total_mib": round(total_kb / 1024, 1),
            "available_mib": round(avail_kb / 1024, 1),
            "available_pct": avail_pct,
            "swap_total_mib": round(swap_total_kb / 1024, 1),
            "swap_used_pct": swap_used_pct,
            "oom_kills": oom_kills,
        },
        duration_ms=0.0,
    )
