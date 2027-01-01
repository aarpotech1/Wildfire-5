"""Failed service units and kernel module / DKMS state checks."""

from __future__ import annotations

import shutil
import subprocess

from ..schema import CheckResult


def _run(cmd: list[str], timeout: float = 5.0) -> tuple[int, str, str] | None:
    if shutil.which(cmd[0]) is None:
        return None
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.returncode, proc.stdout, proc.stderr


def _failed_units() -> list[str] | None:
    out = _run(["systemctl", "--failed", "--no-legend", "--plain"])
    if out is None:
        return None
    _, stdout, _ = out
    units = []
    for line in stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        name = parts[0]
        # Unit names always carry a known systemd suffix; skip summary lines.
        if name.rsplit(".", 1)[-1] in {
            "service",
            "socket",
            "device",
            "mount",
            "automount",
            "swap",
            "target",
            "path",
            "timer",
            "scope",
            "slice",
        }:
            units.append(name)
    return units


def _bad_modules() -> list[str] | None:
    out = _run(["dkms", "status"])
    if out is None:
        return None
    _, stdout, _ = out
    bad = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        if ": error" in line.lower() or ": broken" in line.lower():
            bad.append(line)
    return bad


def check_services(
    failed_units_fn=_failed_units,
    bad_modules_fn=_bad_modules,
) -> CheckResult:
    failed = failed_units_fn()
    bad = bad_modules_fn()

    metrics: dict[str, object] = {
        "failed_units": failed if failed is not None else [],
        "bad_modules": bad if bad is not None else [],
        "systemctl_available": failed is not None,
        "dkms_available": bad is not None,
    }

    reasons: list[str] = []
    status = "OK"

    if failed:
        status = "WARN"
        reasons.append(f"{len(failed)} failed unit(s)")
    if bad:
        status = "WARN"
        reasons.append(f"{len(bad)} broken module(s)")

    if reasons:
        summary = "; ".join(reasons)
    elif failed is None and bad is None:
        summary = "systemctl and dkms unavailable"
    elif failed is None:
        summary = "systemctl unavailable; dkms clean"
    elif bad is None:
        summary = "no failed units; dkms unavailable"
    else:
        summary = "no failed units"

    return CheckResult("services", status, summary, metrics, 0.0)
