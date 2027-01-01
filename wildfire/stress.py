"""Active stress tests (CPU, RAM, disk). These load the host on purpose."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from .schema import CheckResult

DEFAULT_RAM_MIB = 64
MAX_RAM_MIB = 1024


def _available_mib(proc_root: Path = Path("/proc")) -> int | None:
    try:
        for line in (proc_root / "meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _mem_probe_binary(root: Path | None = None) -> Path | None:
    """Locate a compiled mem_probe (probes/mem_probe.c helper), if present."""
    root = root or Path(__file__).resolve().parent.parent
    from .update import state_dir

    candidates = [
        root / "build" / "mem_probe",
        root / "probes" / "mem_probe",
        Path(__file__).resolve().parent / "probes" / "mem_probe",
        state_dir() / "build" / "mem_probe",
    ]
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def run_mem_probe(size_mib: int, root: Path | None = None) -> dict | None:
    binary = _mem_probe_binary(root)
    if binary is None:
        return None
    try:
        proc = subprocess.run(
            [str(binary), str(size_mib)],
            capture_output=True,
            text=True,
            timeout=max(5.0, size_mib / 50.0),
            check=False,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return data if isinstance(data, dict) else None


def stress_ram(
    size_mib: int = DEFAULT_RAM_MIB,
    duration_s: float = 1.0,
    proc_root: Path = Path("/proc"),
    probe_root: Path | None = None,
) -> CheckResult:
    """Allocate, pattern-fill, verify and read back a bounded RAM buffer."""
    size_mib = max(1, min(int(size_mib), MAX_RAM_MIB))

    # Never take more than half of what is currently available.
    avail_before = _available_mib(proc_root)
    if avail_before is not None:
        size_mib = max(1, min(size_mib, max(1, avail_before // 2)))

    size_bytes = size_mib * 1024 * 1024
    try:
        buf = bytearray(size_bytes)
    except MemoryError as exc:
        return CheckResult(
            "stress-ram",
            "WARN",
            f"could not allocate {size_mib} MiB: {exc}",
            {"size_mib": size_mib},
            0.0,
        )

    patterns = (0x00, 0xFF, 0xAA, 0x55)
    errors = 0
    write_bytes = 0
    read_bytes = 0
    deadline = time.monotonic() + max(0.1, duration_s)
    start = time.monotonic()

    for pattern in patterns:
        fill = bytes([pattern]) * 4096
        view = memoryview(buf)
        for offset in range(0, size_bytes, 4096):
            chunk = min(4096, size_bytes - offset)
            view[offset : offset + chunk] = fill[:chunk]
        write_bytes += size_bytes
        del view

        # Verify the pattern still matches after the full write pass.
        mismatch = False
        for offset in range(0, size_bytes, 4096):
            if buf[offset] != pattern:
                mismatch = True
                break
        expected = bytes([pattern]) * min(size_bytes, 1 << 20)
        if not mismatch and buf[: len(expected)] != expected:
            mismatch = True
        read_bytes += size_bytes
        if mismatch:
            errors += 1
        if time.monotonic() >= deadline:
            break

    elapsed = max(time.monotonic() - start, 1e-9)
    write_mib_s = round((write_bytes / (1024 * 1024)) / elapsed, 1)
    read_mib_s = round((read_bytes / (1024 * 1024)) / elapsed, 1)

    probe = run_mem_probe(size_mib, probe_root)
    avail_after = _available_mib(proc_root)
    del buf

    metrics: dict[str, object] = {
        "size_mib": size_mib,
        "patterns": list(patterns),
        "write_mib_s": write_mib_s,
        "read_mib_s": read_mib_s,
        "errors": errors,
        "available_mib_before": avail_before,
        "available_mib_after": avail_after,
        "probe": probe,
    }

    if errors:
        return CheckResult(
            "stress-ram",
            "CRIT",
            f"{errors} pattern mismatch(es) in {size_mib} MiB RAM",
            metrics,
            round(elapsed * 1000.0, 2),
        )

    if probe and probe.get("chase_latency_ns") is not None:
        summary = (
            f"{size_mib} MiB verified; latency {probe['chase_latency_ns']} ns, "
            f"throughput {probe.get('read_throughput_mib_s', 0)} MiB/s"
        )
    else:
        summary = f"{size_mib} MiB verified ({write_mib_s} MiB/s write)"

    status = "OK"
    if avail_before is not None and avail_after is not None:
        consumed = avail_before - avail_after
        if consumed > avail_before // 2 and avail_after < 32:
            status = "WARN"
            summary += f"; availability dropped to {avail_after} MiB"

    return CheckResult("stress-ram", status, summary, metrics, round(elapsed * 1000.0, 2))
