"""Host diagnostics agent (merged from Diag Agent)."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

KILL_SWITCH_PATH = os.environ.get("WILDFIRE_KILL_SWITCH", "/etc/wildfire.disable")

THRESHOLDS = {
    "mem_avail_pct_warn": 15.0,
    "mem_avail_pct_crit": 5.0,
    "disk_used_pct_warn": 85.0,
    "disk_used_pct_crit": 95.0,
    "inode_used_pct_warn": 85.0,
    "inode_used_pct_crit": 95.0,
    "wg_handshake_max_sec": 180,
}

EXIT_CODES = {"OK": 0, "WARN": 1, "CRIT": 2, "ERROR": 2, "DISABLED": 0}


def run_cmd(cmd, timeout=5):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def check_memory(meminfo_path="/proc/meminfo"):
    meminfo = {}
    try:
        for line in Path(meminfo_path).read_text().splitlines():
            parts = line.split()
            if len(parts) >= 2:
                meminfo[parts[0].rstrip(":")] = int(parts[1])
        total_kb = meminfo.get("MemTotal", 0)
        avail_kb = meminfo.get("MemAvailable", 0)
        if total_kb <= 0:
            return {"status": "ERROR", "error": "MemTotal missing or zero"}
        avail_pct = round((avail_kb / total_kb) * 100, 1)
        status = (
            "CRIT" if avail_pct <= THRESHOLDS["mem_avail_pct_crit"]
            else "WARN" if avail_pct <= THRESHOLDS["mem_avail_pct_warn"]
            else "OK"
        )
        return {
            "status": status,
            "total_mb": round(total_kb / 1024, 1),
            "available_mb": round(avail_kb / 1024, 1),
            "available_pct": avail_pct,
        }
    except Exception as exc:
        return {"status": "ERROR", "error": str(exc)}


def check_storage(mount="/", mounts_path="/proc/mounts"):
    try:
        usage = shutil.disk_usage(mount)
        used_pct = round((usage.used / usage.total) * 100, 1)
        st = os.statvfs(mount)
        inode_total = st.f_files
        inode_used_pct = (
            round(((inode_total - st.f_ffree) / inode_total) * 100, 1)
            if inode_total > 0 else 0.0
        )

        read_only = False
        for line in Path(mounts_path).read_text().splitlines():
            cols = line.split()
            if len(cols) >= 4 and cols[1] == mount:
                read_only = "ro" in cols[3].split(",")
                break

        if (
            read_only
            or used_pct >= THRESHOLDS["disk_used_pct_crit"]
            or inode_used_pct >= THRESHOLDS["inode_used_pct_crit"]
        ):
            status = "CRIT"
        elif (
            used_pct >= THRESHOLDS["disk_used_pct_warn"]
            or inode_used_pct >= THRESHOLDS["inode_used_pct_warn"]
        ):
            status = "WARN"
        else:
            status = "OK"

        return {
            "status": status,
            "mount": mount,
            "used_pct": used_pct,
            "inode_used_pct": inode_used_pct,
            "read_only": read_only,
        }
    except Exception as exc:
        return {"status": "ERROR", "error": str(exc)}


def check_wireguard():
    try:
        res = run_cmd(["wg", "show", "all", "latest-handshakes"], timeout=4)
        if res.returncode != 0:
            return {"status": "WARN", "error": res.stderr.strip() or "wg failed"}
        now = int(time.time())
        stale_peers = []
        peer_count = 0
        for line in res.stdout.strip().splitlines():
            cols = line.split()
            if len(cols) < 3:
                continue
            peer_count += 1
            iface, pubkey, ts_str = cols[0], cols[1], cols[2]
            age = now - int(ts_str) if int(ts_str) > 0 else None
            if age is None or age > THRESHOLDS["wg_handshake_max_sec"]:
                stale_peers.append({"iface": iface, "peer": pubkey[:12], "age_sec": age})
        status = "WARN" if stale_peers else "OK"
        return {
            "status": status,
            "peer_count": peer_count,
            "stale_peers": stale_peers,
        }
    except FileNotFoundError:
        return {"status": "SKIP", "reason": "wg not installed"}
    except Exception as exc:
        return {"status": "ERROR", "error": str(exc)}


def check_dkms():
    try:
        res = run_cmd(["dkms", "status"], timeout=6)
        if res.returncode != 0:
            return {"status": "WARN", "error": res.stderr.strip() or "dkms failed"}
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        broken = [ln for ln in lines if "installed" not in ln]
        return {
            "status": "CRIT" if broken else "OK",
            "modules": lines,
            "broken": broken,
        }
    except FileNotFoundError:
        return {"status": "SKIP", "reason": "dkms not installed"}
    except Exception as exc:
        return {"status": "ERROR", "error": str(exc)}


def check_failed_units():
    try:
        res = run_cmd(["systemctl", "--failed", "--no-legend", "--plain"], timeout=5)
        failed = [ln.split()[0] for ln in res.stdout.splitlines() if ln.strip()]
        return {
            "status": "CRIT" if failed else "OK",
            "failed_units": failed,
        }
    except FileNotFoundError:
        return {"status": "SKIP", "reason": "systemd not present"}
    except Exception as exc:
        return {"status": "ERROR", "error": str(exc)}


def run_selftest():
    with tempfile.TemporaryDirectory() as tmp:
        mem_file = Path(tmp) / "meminfo"
        mem_file.write_text("MemTotal: 1000000 kB\nMemAvailable: 40000 kB\n")
        mem_res = check_memory(str(mem_file))
        assert mem_res["status"] == "CRIT", f"Expected CRIT, got {mem_res}"

        mounts_file = Path(tmp) / "mounts"
        mounts_file.write_text("/dev/vda1 / ext4 ro,relatime 0 0\n")
        st_res = check_storage("/", str(mounts_file))
        assert st_res["status"] == "CRIT" and st_res["read_only"] is True
    return {"selftest": "PASS"}


def collect_report():
    checks = {
        "memory": check_memory(),
        "storage_root": check_storage("/"),
        "wireguard": check_wireguard(),
        "dkms": check_dkms(),
        "systemd": check_failed_units(),
    }
    statuses = [c["status"] for c in checks.values()]
    if "CRIT" in statuses or "ERROR" in statuses:
        overall = "CRIT"
    elif "WARN" in statuses:
        overall = "WARN"
    else:
        overall = "OK"

    return {
        "schema_version": 1,
        "host": socket.gethostname(),
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "overall_status": overall,
        "checks": checks,
    }
