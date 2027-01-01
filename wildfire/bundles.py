"""CRIT diagnostic bundle collector (merged from Diag Agent)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

DEFAULT_BUNDLE_DIR = "/var/lib/wildfire/bundles"
DEFAULT_COOLDOWN_SEC = 900
DEFAULT_KEEP_COUNT = 5
MIN_FREE_BYTES = 512 * 1024 * 1024

LOG_COMMANDS = {
    "journal_recent.txt": ["journalctl", "-n", "400", "--no-pager"],
    "journal_errors.txt": ["journalctl", "-p", "err", "-n", "200", "--no-pager"],
    "dmesg_errors.txt": ["dmesg", "-T", "--level=err,crit,alert,emerg"],
    "failed_units.txt": ["systemctl", "--failed", "--no-pager"],
    "dkms_status.txt": ["dkms", "status"],
    "wg_show.txt": ["wg", "show", "all", "latest-handshakes"],
    "sockets.txt": ["ss", "-tulnp"],
}

PROC_SNAPSHOTS = {
    "proc_meminfo.txt": "/proc/meminfo",
    "proc_loadavg.txt": "/proc/loadavg",
    "proc_mounts.txt": "/proc/mounts",
    "proc_net_dev.txt": "/proc/net/dev",
}


def _add_bytes(tf, arcname, raw_bytes):
    info = tarfile.TarInfo(name=arcname)
    info.size = len(raw_bytes)
    info.mtime = int(time.time())
    info.mode = 0o640
    tf.addfile(info, io.BytesIO(raw_bytes))


def _capture_command(cmd, timeout=5):
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        body = res.stdout
        if res.stderr:
            body += f"\n--- stderr ---\n{res.stderr}"
        return f"# cmd: {' '.join(cmd)} (rc={res.returncode})\n{body}".encode("utf-8", "replace")
    except FileNotFoundError:
        return f"# skipped: {cmd[0]} not installed\n".encode("utf-8")
    except subprocess.TimeoutExpired:
        return f"# error: timed out after {timeout}s\n".encode("utf-8")
    except Exception as exc:
        return f"# error: {exc}\n".encode("utf-8")


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _prune_old_bundles(bundle_dir, keep_count):
    archives = sorted(
        bundle_dir.glob("crit_*.tar.gz"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in archives[keep_count:]:
        try:
            old.unlink()
        except OSError:
            pass


def maybe_collect_crit_bundle(
    report,
    bundle_dir=DEFAULT_BUNDLE_DIR,
    cooldown_sec=DEFAULT_COOLDOWN_SEC,
    keep_count=DEFAULT_KEEP_COUNT,
    min_free_bytes=MIN_FREE_BYTES,
    commands=None,
    proc_files=None,
):
    if report.get("overall_status") != "CRIT":
        return {"created": False, "reason": "status_not_crit"}

    out_dir = Path(bundle_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"created": False, "reason": "bundle_error", "error": str(exc)}

    stamp_file = out_dir / ".last_crit_bundle"
    now = time.time()
    if stamp_file.exists():
        try:
            last_ts = float(stamp_file.read_text().strip())
            remaining = int(cooldown_sec - (now - last_ts))
            if remaining > 0:
                return {
                    "created": False,
                    "reason": "cooldown_active",
                    "retry_after_sec": remaining,
                }
        except ValueError:
            pass

    free_bytes = shutil.disk_usage(out_dir).free
    if free_bytes < min_free_bytes:
        return {
            "created": False,
            "reason": "insufficient_free_space",
            "free_bytes": free_bytes,
        }

    host = report.get("host") or socket.gethostname()
    safe_host = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in host)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    final_path = out_dir / f"crit_{safe_host}_{stamp}.tar.gz"
    tmp_path = out_dir / f".{final_path.name}.tmp"

    active_cmds = LOG_COMMANDS if commands is None else commands
    active_procs = PROC_SNAPSHOTS if proc_files is None else proc_files

    try:
        with tarfile.open(tmp_path, "w:gz") as tf:
            _add_bytes(tf, "report.json", json.dumps(report, indent=2).encode("utf-8"))
            for name, src in active_procs.items():
                p = Path(src)
                if p.exists():
                    try:
                        _add_bytes(tf, f"proc/{name}", p.read_bytes())
                    except OSError as exc:
                        _add_bytes(tf, f"proc/{name}", f"# read error: {exc}\n".encode("utf-8"))
            for name, cmd in active_cmds.items():
                _add_bytes(tf, f"logs/{name}", _capture_command(cmd))

        os.replace(tmp_path, final_path)
        stamp_file.write_text(f"{now:.3f}\n")
        _prune_old_bundles(out_dir, keep_count)

        return {
            "created": True,
            "path": str(final_path),
            "size_bytes": final_path.stat().st_size,
            "sha256": _sha256_file(final_path),
        }
    except Exception as exc:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        return {"created": False, "reason": "bundle_error", "error": str(exc)}


def run_selftest():
    with tempfile.TemporaryDirectory() as tmp:
        fake_proc = Path(tmp) / "meminfo"
        fake_proc.write_text("MemTotal: 1000 kB\nMemAvailable: 10 kB\n")

        skipped = maybe_collect_crit_bundle(
            {"host": "node-1", "overall_status": "WARN"},
            bundle_dir=tmp,
            min_free_bytes=0,
        )
        assert skipped["created"] is False and skipped["reason"] == "status_not_crit"

        created = maybe_collect_crit_bundle(
            {"host": "node-1", "overall_status": "CRIT"},
            bundle_dir=tmp,
            cooldown_sec=300,
            min_free_bytes=0,
            commands={"echo.txt": [sys.executable, "-c", "print('ok')"]},
            proc_files={"meminfo.txt": str(fake_proc)},
        )
        assert created["created"] is True
        assert Path(created["path"]).exists()
        assert len(created["sha256"]) == 64

        cooled = maybe_collect_crit_bundle(
            {"host": "node-1", "overall_status": "CRIT"},
            bundle_dir=tmp,
            cooldown_sec=300,
            min_free_bytes=0,
        )
        assert cooled["created"] is False and cooled["reason"] == "cooldown_active"
    return {"selftest": "PASS"}
