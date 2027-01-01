"""Wildfire 1.0 unified command line entry point."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from . import __version__, agent, bundles, fleet, pack7z, stress, update
from .checks.cpu import check_cpu
from .checks.drivers import check_drivers
from .checks.memory import check_memory
from .checks.storage import check_storage
from .config import (
    CpuThresholds,
    StorageThresholds,
    load_config,
)
from .desktop_checks import (
    check_cpu_desktop,
    check_memory_psi,
    check_storage_desktop,
    run_mem_probe,
)
from .runner import (
    DEFAULT_CHECKS,
    DEFAULT_LOCK_WAIT,
    DEFAULT_TIMEOUT,
    REGISTRY,
    LockError,
    RunLock,
    run_checks,
)
from .schema import EXIT_CODES, result_to_dict, worst_status
from .store import DataStore
from .stress import DEFAULT_RAM_MIB, stress_ram

EXIT_LOCKED = 3
EXIT_UPDATE_FAILED = 4
STRESS_CHOICES = ["ram"]
SUBCOMMANDS = {
    "check",
    "stress",
    "agent",
    "fleet",
    "data",
    "data7z",
    "update",
    "support",
    "selftest",
}


def _default_db_path() -> Path:
    env = os.environ.get("WILDFIRE_DB")
    if env:
        return Path(env)
    return Path.home() / ".local" / "share" / "wildfire" / "data.db"


def _startup_update(no_update_check: bool) -> None:
    if no_update_check or os.environ.get("WILDFIRE_NO_UPDATE_CHECK"):
        return
    try:
        if update.rebuild_on_startup():
            print("wildfire: source tree changed; rebuilt local helpers", file=sys.stderr)
        notice = update.startup_notice()
        if notice:
            print(f"wildfire: update available: {notice} (run 'wildfire update')", file=sys.stderr)
    except Exception:  # noqa: BLE001 - startup checks are best-effort
        pass


def _selftest() -> int:
    checks = ["system", "desktop", "agent", "bundles", "data"]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            sysdir = root / "sys"
            zone0 = sysdir / "class" / "thermal" / "thermal_zone0"
            proc.mkdir(parents=True)
            zone0.mkdir(parents=True)
            (sysdir / "devices" / "system" / "cpu" / "cpu0").mkdir(parents=True)
            (proc / "meminfo").write_text(
                "MemTotal: 1000000 kB\nMemAvailable: 100000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n",
                encoding="utf-8",
            )
            (proc / "loadavg").write_text("1.00 0.50 0.25 1/100 1234\n", encoding="utf-8")
            (zone0 / "temp").write_text("82500\n", encoding="utf-8")
            assert check_memory(proc).status == "WARN"
            assert check_cpu(proc, sysdir).status == "WARN"
            assert check_storage(root).status in {"OK", "WARN", "CRIT"}

            bus = root / "fakesys" / "bus" / "pci" / "devices"
            bound = bus / "0000:00:00.0"
            bound.mkdir(parents=True)
            (bound / "vendor").write_text("0x8086\n", encoding="utf-8")
            (bound / "device").write_text("0x1234\n", encoding="utf-8")
            driver = root / "fakedrv" / "e1000e"
            driver.mkdir(parents=True)
            (bound / "driver").symlink_to(driver)
            unbound = bus / "0000:00:01.0"
            unbound.mkdir()
            (unbound / "vendor").write_text("0x10de\n", encoding="utf-8")
            (unbound / "device").write_text("0x5678\n", encoding="utf-8")
            (unbound / "modalias").write_text("pci:v000010DEd00005678sv*sd*bc*sc*i*\n", encoding="utf-8")
            aliases = root / "modules.alias"
            aliases.write_text(
                "alias pci:v00008086d00001234sv*sd*bc*sc*i* e1000e\n"
                "alias pci:v000010DEd00005678sv*sd*bc*sc*i* nouveau\n",
                encoding="utf-8",
            )
            assert check_drivers(root / "fakesys", aliases).status == "WARN"

            proc2 = root / "proc2"
            (proc2 / "pressure").mkdir(parents=True)
            (proc2 / "loadavg").write_text("0.50 0.40 0.35 1/400 1234\n", encoding="utf-8")
            (proc2 / "meminfo").write_text(
                "MemTotal: 32000000 kB\nMemAvailable: 2000000 kB\nSwapTotal: 8000000 kB\nSwapFree: 7500000 kB\n",
                encoding="utf-8",
            )
            (proc2 / "pressure" / "memory").write_text(
                "some avg10=8.20 avg60=2.10 avg300=0.50 total=100\n", encoding="utf-8"
            )
            hwmon = root / "sys2" / "class" / "hwmon" / "hwmon0"
            hwmon.mkdir(parents=True)
            (hwmon / "name").write_text("k10temp\n", encoding="utf-8")
            (hwmon / "temp1_label").write_text("Tctl\n", encoding="utf-8")
            (hwmon / "temp1_input").write_text("64500\n", encoding="utf-8")
            assert check_cpu_desktop(root / "sys2", proc2).status == "OK"
            assert check_cpu_desktop(
                root / "sys2", proc2, limits=CpuThresholds(temp_warn_c=60.0, temp_crit_c=70.0)
            ).status == "WARN"
            assert check_memory_psi(proc2).status == "WARN"
            storage = check_storage_desktop(StorageThresholds(mounts=(str(root),)))
            assert storage.status in {"OK", "WARN", "CRIT"}

            cfg_path = root / "desktop.toml"
            cfg_path.write_text("[cpu]\ntemp_warn_c = 60.0\ntemp_crit_c = 70.0\n", encoding="utf-8")
            cfg = load_config(cfg_path)
            assert cfg.cpu.temp_warn_c == 60.0 and cfg.storage.mounts == ("/", "/home")

            bad_path = root / "bad.toml"
            bad_path.write_text("[cpu]\ntemp_warn_c = 95.0\n", encoding="utf-8")
            try:
                load_config(bad_path)
            except ValueError:
                pass
            else:
                raise AssertionError("expected config validation error")

            assert agent.run_selftest()["selftest"] == "PASS"
            assert bundles.run_selftest()["selftest"] == "PASS"

            store = DataStore(root / "records.db")
            try:
                digest = store.append("selftest", "ch0", {"bits": "10110010", "rate_hz": 100000})
                rows = store.recent(1)
                assert rows and rows[0][-1] == digest
            finally:
                store.close()
    except Exception as exc:  # noqa: BLE001 - report selftest failure as JSON
        print(json.dumps({"selftest": "failed", "error": str(exc)}))
        return 1
    print(json.dumps({"selftest": "passed", "components": checks}))
    return EXIT_CODES["OK"]


def format_text(report: dict[str, Any]) -> str:
    lines = [f"host: {report.get('host', '')}", f"overall: {report.get('overall', '')}"]
    checks = report.get("checks", [])
    if isinstance(checks, dict):
        items = [
            (name, data.get("status", "?"), data.get("summary") or data.get("error") or "", 0)
            for name, data in checks.items()
        ]
    else:
        items = [
            (
                entry.get("name", "?"),
                entry.get("status", "?"),
                entry.get("summary", ""),
                entry.get("duration_ms", 0),
            )
            for entry in checks
        ]
    for name, status, summary, duration in items:
        lines.append(f"  [{status:<5}] {name:<16} {summary} ({duration} ms)")
    return "\n".join(lines)


def _run_check(args: argparse.Namespace) -> int:
    if args.list_checks:
        print("\n".join(DEFAULT_CHECKS))
        return EXIT_CODES["OK"]
    try:
        load_config(args.config)
    except Exception as exc:  # noqa: BLE001 - config errors are reported as CRIT
        print(json.dumps({"overall": "CRIT", "summary": f"config error: {exc}"}))
        return EXIT_CODES["CRIT"]

    names = args.check or DEFAULT_CHECKS
    try:
        with RunLock(wait=args.lock_wait):
            report = run_checks(
                names,
                timeout=args.timeout,
                isolate=not args.no_isolation,
                config_path=str(args.config) if args.config else None,
            )
    except LockError as exc:
        print(f"wildfire: {exc}", file=sys.stderr)
        return EXIT_LOCKED

    if args.mem_probe is not None:
        start = time.monotonic()
        result = run_mem_probe(args.mem_probe, args.probe_mib)
        result.duration_ms = round((time.monotonic() - start) * 1000.0, 2)
        report["checks"].append(result_to_dict(result))
        report["overall"] = worst_status([item["status"] for item in report["checks"]])

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_text(report))
    return EXIT_CODES[report["overall"]]


def _run_stress(args: argparse.Namespace) -> int:
    kinds = args.kinds or ["ram"]
    results = []
    for kind in kinds:
        if kind == "ram":
            results.append(stress_ram(size_mib=args.stress_size, duration_s=args.stress_duration))
    report = {
        "overall": worst_status([r.status for r in results]),
        "host": os.uname().nodename,
        "checks": [result_to_dict(r) for r in results],
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_text(report))
    return EXIT_CODES[report["overall"]]


def _open_agent_lock():
    candidates = [
        Path(os.environ.get("WILDFIRE_AGENT_LOCK", "/run/wildfire-agent.lock")),
        Path(tempfile.gettempdir()) / "wildfire-agent.lock",
    ]
    last_error: OSError | None = None
    for path in candidates:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            return open(path, "w")
        except OSError as exc:
            last_error = exc
    assert last_error is not None
    raise last_error


def _run_agent(args: argparse.Namespace) -> int:
    kill_switch = Path(os.environ.get("WILDFIRE_KILL_SWITCH", agent.KILL_SWITCH_PATH))
    if kill_switch.exists():
        print(json.dumps({"overall_status": "DISABLED", "reason": str(kill_switch)}))
        return EXIT_CODES["DISABLED"]

    lock_fd = _open_agent_lock()
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"overall_status": "WARN", "reason": "agent already running"}))
            return EXIT_CODES["WARN"]

        report = agent.collect_report()
        if not args.no_bundle:
            report["bundle"] = bundles.maybe_collect_crit_bundle(
                report,
                bundle_dir=args.bundle_dir,
                cooldown_sec=args.cooldown,
                keep_count=args.keep,
                min_free_bytes=args.min_free_bytes,
            )
        print(json.dumps(report, indent=2))
        return EXIT_CODES[report["overall_status"]]
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()


def _run_fleet(args: argparse.Namespace) -> int:
    report = fleet.poll_fleet(args.node or None)
    print(json.dumps(report, indent=2))
    return 1 if report["unhealthy_nodes"] else EXIT_CODES["OK"]


def _run_data(args: argparse.Namespace) -> int:
    db_path = args.db or _default_db_path()
    store = DataStore(db_path)
    appended_digest: str | None = None
    try:
        if args.selftest:
            store.append("selftest", "ch0", {"bits": "10110010", "rate_hz": 100000})
        if args.append:
            source, channel, payload_text = args.append
            try:
                payload = json.loads(payload_text)
            except json.JSONDecodeError as exc:
                print(json.dumps({"ok": False, "error": f"invalid payload JSON: {exc}"}))
                return 1
            if not isinstance(payload, dict):
                print(json.dumps({"ok": False, "error": "payload must be a JSON object"}))
                return 1
            appended_digest = store.append(source, channel, payload)
        rows = [
            {
                "id": r[0],
                "ts_ns": r[1],
                "source": r[2],
                "channel": r[3],
                "payload": json.loads(r[4]),
                "sha256": r[5],
            }
            for r in store.recent(args.tail)
        ]
    finally:
        store.close()
    result: dict[str, Any] = {"ok": True, "records": rows}
    if appended_digest is not None:
        result["sha256"] = appended_digest
    print(json.dumps(result, indent=2))
    return EXIT_CODES["OK"]


def _run_update(args: argparse.Namespace) -> int:
    info = update.check_for_update()
    if info is None:
        print(f"wildfire {__version__} is up to date")
        return EXIT_CODES["OK"]
    print(f"wildfire {info.version} is available: {info.url}")
    if info.notes:
        print(f"notes: {info.notes}")
    if args.check:
        return EXIT_CODES["OK"]
    ok, message = update.install_update(info.url)
    print(message, file=sys.stdout if ok else sys.stderr)
    return EXIT_CODES["OK"] if ok else EXIT_UPDATE_FAILED


def _run_support() -> int:
    print(f"support: {update.SUPPORT_URL}")
    print(f"updates: {update.DEFAULT_UPDATE_URL}")
    return EXIT_CODES["OK"]


def _build_parser() -> argparse.ArgumentParser:
    update_opts = argparse.ArgumentParser(add_help=False)
    update_opts.add_argument("--no-update-check", action="store_true", help="skip startup update/rebuild pass")
    json_opts = argparse.ArgumentParser(add_help=False)
    json_opts.add_argument("--json", action="store_true", help="emit the report as JSON")

    parser = argparse.ArgumentParser(
        prog="wildfire",
        description="Wildfire 5: unified diagnostics, digitiser data store, fleet agent and 7-Zip data packing.",
    )
    parser.add_argument("--version", action="version", version=f"wildfire {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", parents=[update_opts, json_opts], help="run diagnostic checks")
    check.add_argument("--check", action="append", choices=sorted(REGISTRY), help="run only this check (repeatable)")
    check.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help=f"per-check timeout in seconds (default {DEFAULT_TIMEOUT})")
    check.add_argument("--lock-wait", type=float, default=DEFAULT_LOCK_WAIT, help=f"seconds to wait for the run lock (default {DEFAULT_LOCK_WAIT})")
    check.add_argument("--no-isolation", action="store_true", help="run checks in-process")
    check.add_argument("--config", type=Path, default=None, help="path to workstation TOML config")
    check.add_argument("--mem-probe", type=Path, default=None, help="path to compiled mem_probe binary")
    check.add_argument("--probe-mib", type=int, default=64, help="buffer size in MiB for mem_probe")
    check.add_argument("--list-checks", action="store_true", help="list available checks and exit")

    stress_parser = sub.add_parser("stress", parents=[update_opts, json_opts], help="run active stress tests")
    stress_parser.add_argument("kinds", nargs="*", choices=STRESS_CHOICES, default=["ram"], help="stress test kind (default ram)")
    stress_parser.add_argument("--stress-size", type=int, default=DEFAULT_RAM_MIB, help=f"RAM stress buffer size in MiB (default {DEFAULT_RAM_MIB})")
    stress_parser.add_argument("--stress-duration", type=float, default=1.0, help="seconds of RAM stress to run (default 1.0)")

    agent_parser = sub.add_parser("agent", parents=[update_opts, json_opts], help="run the host diagnostics agent")
    agent_parser.add_argument("--no-bundle", action="store_true", help="do not collect a CRIT bundle")
    agent_parser.add_argument("--bundle-dir", default=bundles.DEFAULT_BUNDLE_DIR, help="directory for CRIT bundles")
    agent_parser.add_argument("--cooldown", type=int, default=bundles.DEFAULT_COOLDOWN_SEC, help="seconds between CRIT bundles")
    agent_parser.add_argument("--keep", type=int, default=bundles.DEFAULT_KEEP_COUNT, help="bundles to keep")
    agent_parser.add_argument("--min-free-bytes", type=int, default=bundles.MIN_FREE_BYTES, help="minimum free space to collect a bundle")

    fleet_parser = sub.add_parser("fleet", parents=[update_opts, json_opts], help="poll remote fleet nodes")
    fleet_parser.add_argument("--node", action="append", help="SSH target (repeatable; defaults to WILDFIRE_NODES or built-in list)")

    data_parser = sub.add_parser("data", parents=[update_opts, json_opts], help="inspect or capture digitiser records")
    data_parser.add_argument("--db", type=Path, default=None, help="SQLite database path")
    data_parser.add_argument("--tail", type=int, default=5, help="number of recent records to print")
    data_parser.add_argument("--selftest", action="store_true", help="append a selftest record first")
    data_parser.add_argument("--append", nargs=3, metavar=("SOURCE", "CHANNEL", "PAYLOAD_JSON"), help="append one record")

    data7z_parser = sub.add_parser("data7z", help="pack or verify a data directory with 7-Zip (data7z, merged in)")
    data7z_parser.add_argument("rest", nargs=argparse.REMAINDER, help="data7z arguments: pack|verify ...")

    update_parser = sub.add_parser("update", help="check for or install the latest Wildfire release")
    update_parser.add_argument("--check", action="store_true", help="only check for an update, do not install")

    sub.add_parser("support", help="print the support and update links")
    sub.add_parser("selftest", help="run built-in self-tests")
    return parser


def _normalize(argv: list[str]) -> list[str]:
    if not argv:
        return ["check"]
    if argv[0] in SUBCOMMANDS:
        return argv
    if argv[0] in ("-h", "--help", "--version"):
        return argv
    if argv[0] == "--selftest":
        return ["selftest", *argv[1:]]
    if argv[0] == "--update":
        return ["update", *argv[1:]]
    if argv[0] == "--support":
        return ["support", *argv[1:]]
    if argv[0] == "--list-checks":
        return ["check", "--list-checks", *argv[1:]]
    if argv[0] == "--stress":
        kinds: list[str] = []
        rest: list[str] = []
        index = 0
        while index < len(argv):
            if argv[index] == "--stress" and index + 1 < len(argv):
                kinds.append(argv[index + 1])
                index += 2
            else:
                rest.append(argv[index])
                index += 1
        return ["stress", *(kinds or ["ram"]), *rest]
    return ["check", *argv]


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    args = _build_parser().parse_args(_normalize(raw))
    if (
        args.command not in ("update", "selftest")
        and "--no-update-check" not in raw
        and "--list-checks" not in raw
    ):
        _startup_update(False)
    if args.command == "check":
        return _run_check(args)
    if args.command == "stress":
        return _run_stress(args)
    if args.command == "agent":
        return _run_agent(args)
    if args.command == "fleet":
        return _run_fleet(args)
    if args.command == "data":
        return _run_data(args)
    if args.command == "data7z":
        return pack7z.main(args.rest)
    if args.command == "update":
        return _run_update(args)
    if args.command == "support":
        return _run_support()
    if args.command == "selftest":
        return _selftest()
    return EXIT_CODES["OK"]


if __name__ == "__main__":
    raise SystemExit(main())
