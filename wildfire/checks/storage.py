"""Filesystem capacity, inode usage and read-only mount checks."""

from __future__ import annotations

import os
from pathlib import Path

from ..schema import CheckResult

USED_CRIT_PCT = 95.0
USED_WARN_PCT = 85.0
INODE_WARN_PCT = 85.0
INODE_CRIT_PCT = 95.0


def _statvfs(mount: Path) -> os.statvfs_result:
    return os.statvfs(mount)


def check_storage(
    mount: Path = Path("/"),
    statvfs_fn=_statvfs,
) -> CheckResult:
    try:
        st = statvfs_fn(mount)
    except FileNotFoundError:
        return CheckResult("storage", "CRIT", f"{mount} does not exist", {"mount": str(mount)}, 0.0)
    except OSError as exc:
        return CheckResult(
            "storage",
            "CRIT",
            f"cannot stat {mount}: {exc.strerror or exc}",
            {"mount": str(mount), "errno": exc.errno},
            0.0,
        )

    if st.f_blocks <= 0:
        return CheckResult("storage", "CRIT", f"{mount} reports zero capacity", {"mount": str(mount)}, 0.0)

    used_pct = round(((st.f_blocks - st.f_bfree) / st.f_blocks) * 100.0, 1)
    free_gib = round((st.f_bavail * st.f_frsize) / (1024**3), 2)

    inode_used_pct: float | None = None
    if st.f_files > 0:
        inode_used_pct = round(((st.f_files - st.f_ffree) / st.f_files) * 100.0, 1)

    read_only = bool(getattr(st, "f_flag", 0) & getattr(os, "ST_RDONLY", 1))

    status = "OK"
    reasons = [f"{mount} is {used_pct}% used"]
    if used_pct >= USED_CRIT_PCT:
        status = "CRIT"
    elif used_pct >= USED_WARN_PCT:
        status = "WARN"

    if inode_used_pct is not None:
        if inode_used_pct >= INODE_CRIT_PCT and status != "CRIT":
            status = "CRIT"
            reasons.append(f"inodes {inode_used_pct}% used")
        elif inode_used_pct >= INODE_WARN_PCT and status == "OK":
            status = "WARN"
            reasons.append(f"inodes {inode_used_pct}% used")

    if read_only and status == "OK":
        status = "WARN"
        reasons.append("mounted read-only")

    return CheckResult(
        name="storage",
        status=status,
        summary="; ".join(reasons),
        metrics={
            "mount": str(mount),
            "used_pct": used_pct,
            "free_gib": free_gib,
            "inode_used_pct": inode_used_pct,
            "read_only": read_only,
        },
        duration_ms=0.0,
    )
