"""Merged Wildfire 1.0 unit tests."""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from wildfire import agent, bundles, cli, fleet, update
from wildfire.checks.cpu import check_cpu
from wildfire.checks.drivers import check_drivers
from wildfire.checks.memory import check_memory
from wildfire.checks.services import check_services
from wildfire.checks.storage import check_storage
from wildfire.config import CpuThresholds, StorageThresholds, load_config
from wildfire.desktop_checks import (
    check_cpu_desktop,
    check_gpu_drm,
    check_memory_psi,
    check_storage_desktop,
    run_mem_probe,
)
from wildfire.runner import LockError, RunLock, run_checks, run_single
from wildfire.schema import CheckResult, worst_status
from wildfire.store import DataStore
from wildfire.stress import run_mem_probe as stress_run_mem_probe
from wildfire.stress import stress_ram


class _Fixture(unittest.TestCase):
    def tmpdir(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)


class SchemaAndConfigTests(_Fixture):
    def test_invalid_status_raises(self) -> None:
        with self.assertRaises(ValueError):
            CheckResult("x", "BAD", "summary")

    def test_worst_status(self) -> None:
        self.assertEqual(worst_status(["OK", "WARN", "OK"]), "WARN")
        self.assertEqual(worst_status(["OK", "CRIT", "WARN"]), "CRIT")
        self.assertEqual(worst_status([]), "OK")

    def test_config_merges_defaults_and_validates(self) -> None:
        path = self.tmpdir() / "desktop.toml"
        path.write_text("[cpu]\ntemp_warn_c = 60.0\n[storage]\nmounts = [\"/srv\"]\n", encoding="utf-8")
        cfg = load_config(path)
        self.assertEqual(cfg.cpu.temp_warn_c, 60.0)
        self.assertEqual(cfg.cpu.temp_crit_c, 92.0)
        self.assertEqual(cfg.storage.mounts, ("/srv",))

        bad = self.tmpdir() / "bad.toml"
        bad.write_text("[cpu]\ntemp_warn_c = 95.0\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            load_config(bad)


class SystemChecksTests(_Fixture):
    def test_memory_thresholds_and_oom(self) -> None:
        proc = self.tmpdir()
        (proc / "meminfo").write_text("MemTotal: 1000 kB\nMemAvailable: 500 kB\n", encoding="utf-8")
        (proc / "vmstat").write_text("nr_free_pages 100\noom_kill 3\n", encoding="utf-8")
        res = check_memory(proc)
        self.assertEqual(res.status, "WARN")
        self.assertEqual(res.metrics["oom_kills"], 3)

    def test_cpu_load_and_thermal(self) -> None:
        root = self.tmpdir()
        proc, sysdir = root / "proc", root / "sys"
        proc.mkdir()
        cpu_dir = sysdir / "devices" / "system" / "cpu"
        cpu_dir.mkdir(parents=True)
        for i in range(4):
            (cpu_dir / f"cpu{i}").mkdir()
        (proc / "loadavg").write_text("0.50 0.10 0.10 1/1 1\n", encoding="utf-8")
        zone = sysdir / "class" / "thermal" / "thermal_zone0"
        zone.mkdir(parents=True)
        (zone / "temp").write_text("85000\n", encoding="utf-8")
        res = check_cpu(proc, sysdir)
        self.assertEqual(res.status, "WARN")
        self.assertEqual(res.metrics["peak_c"], 85.0)

    def test_storage_and_services(self) -> None:
        self.assertIn(check_storage(Path("/")).status, {"OK", "WARN", "CRIT"})
        res = check_services(failed_units_fn=lambda: ["nginx.service"], bad_modules_fn=lambda: [])
        self.assertEqual(res.status, "WARN")

    def test_drivers_unbound_missing_and_ok(self) -> None:
        root = self.tmpdir()
        sys_root = root / "sys"
        bus = sys_root / "bus" / "pci" / "devices"
        bound = bus / "0000:00:00.0"
        bound.mkdir(parents=True)
        (bound / "vendor").write_text("0x8086\n", encoding="utf-8")
        (bound / "device").write_text("0x1234\n", encoding="utf-8")
        (bound / "modalias").write_text("pci:v00008086d00001234sv00001028sd0000bc*sc00i00\n", encoding="utf-8")
        driver = root / "drivers" / "e1000e"
        driver.mkdir(parents=True)
        (bound / "driver").symlink_to(driver)
        aliases = root / "modules.alias"
        aliases.write_text(
            "alias pci:v00008086d00001234sv*sd*bc*sc*i* e1000e\n"
            "alias pci:v000010DEd00005678sv*sd*bc*sc*i* nouveau\n",
            encoding="utf-8",
        )
        self.assertEqual(check_drivers(sys_root, aliases).status, "OK")

        unbound = bus / "0000:00:01.0"
        unbound.mkdir()
        (unbound / "vendor").write_text("0x10de\n", encoding="utf-8")
        (unbound / "device").write_text("0x5678\n", encoding="utf-8")
        (unbound / "modalias").write_text("pci:v000010DEd00005678sv00001028sd00001234bc03sc00i00\n", encoding="utf-8")
        res = check_drivers(sys_root, aliases)
        self.assertEqual(res.status, "WARN")
        self.assertEqual(res.metrics["unbound"][0]["needed_driver"], "nouveau")
        self.assertEqual(res.metrics["unbound"][0]["suggested_command"], "modprobe nouveau")

        missing = bus / "0000:00:02.0"
        missing.mkdir()
        (missing / "vendor").write_text("0xabcd\n", encoding="utf-8")
        (missing / "device").write_text("0x0001\n", encoding="utf-8")
        (missing / "modalias").write_text("pci:v0000ABCDd00000001sv00000000sd00000000bc00sc00i00\n", encoding="utf-8")
        res = check_drivers(sys_root, aliases)
        self.assertEqual(res.status, "CRIT")
        self.assertEqual([item["address"] for item in res.metrics["missing"]], ["0000:00:02.0"])

    def test_drivers_scans_every_bus_in_sys(self) -> None:
        root = self.tmpdir()
        sys_root = root / "sys"
        platform_dev = sys_root / "bus" / "platform" / "devices" / "my-sensor"
        platform_dev.mkdir(parents=True)
        (platform_dev / "modalias").write_text("platform:my-sensor\n", encoding="utf-8")
        aliases = root / "modules.alias"
        aliases.write_text("alias platform:my-sensor my_sensor\n", encoding="utf-8")
        res = check_drivers(sys_root, aliases)
        self.assertEqual(res.status, "WARN")
        unbound = res.metrics["unbound"][0]
        self.assertEqual(unbound["bus"], "platform")
        self.assertEqual(unbound["id"], "my-sensor")
        self.assertEqual(unbound["needed_driver"], "my_sensor")
        self.assertEqual(unbound["suggested_command"], "modprobe my_sensor")

    def test_desktop_checks(self) -> None:
        root = self.tmpdir()
        proc = root / "proc"
        proc.mkdir()
        (proc / "loadavg").write_text("0.50 0.40 0.35 1/400 1234\n", encoding="utf-8")
        (proc / "meminfo").write_text(
            "MemTotal: 32000000 kB\nMemAvailable: 2000000 kB\nSwapTotal: 8000000 kB\nSwapFree: 7500000 kB\n",
            encoding="utf-8",
        )
        (proc / "pressure").mkdir()
        (proc / "pressure" / "memory").write_text("some avg10=8.20 avg60=2.10 avg300=0.50 total=100\n", encoding="utf-8")
        hwmon = root / "sys" / "class" / "hwmon" / "hwmon0"
        hwmon.mkdir(parents=True)
        (hwmon / "name").write_text("k10temp\n", encoding="utf-8")
        (hwmon / "temp1_label").write_text("Tctl\n", encoding="utf-8")
        (hwmon / "temp1_input").write_text("64500\n", encoding="utf-8")
        self.assertEqual(check_cpu_desktop(root / "sys", proc).status, "OK")
        self.assertEqual(check_memory_psi(proc).status, "WARN")
        self.assertEqual(check_gpu_drm(root / "sys").status, "OK")
        self.assertEqual(check_storage_desktop(StorageThresholds(mounts=(str(root),))).status in {"OK", "WARN", "CRIT"}, True)

    def test_runner_and_lock(self) -> None:
        self.assertEqual(run_single("nope").status, "CRIT")
        report = run_checks(["memory"], isolate=False)
        self.assertEqual(len(report["checks"]), 1)
        lock_path = self.tmpdir() / "wildfire.lock"
        with RunLock(lock_path, wait=0.1):
            with self.assertRaises(LockError):
                with RunLock(lock_path, wait=0.1):
                    pass

    def test_stress_and_probe(self) -> None:
        res = stress_ram(size_mib=2, duration_s=0.05)
        self.assertEqual(res.status, "OK")
        self.assertEqual(res.metrics["errors"], 0)

        probe_root = self.tmpdir()
        build = probe_root / "build"
        build.mkdir()
        binary = build / "mem_probe"
        binary.write_text(
            "#!/bin/sh\nprintf '{\"size_mib\": 16, \"throughput_gib_s\": 2.5, "
            "\"mismatches\": 0, \"chase_latency_ns\": 42.5, \"read_throughput_mib_s\": 1200.0}\\n'\n",
            encoding="utf-8",
        )
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        self.assertEqual(run_mem_probe(binary, 16).status, "OK")
        self.assertIsNotNone(stress_run_mem_probe(16, probe_root))


class DataAgentAndUpdateTests(_Fixture):
    def test_store_roundtrip(self) -> None:
        store = DataStore(self.tmpdir() / "data.db")
        try:
            digest = store.append("selftest", "ch0", {"bits": "10110010", "rate_hz": 100000})
            rows = store.recent(1)
        finally:
            store.close()
        self.assertEqual(rows[0][-1], digest)
        self.assertEqual(json.loads(rows[0][4])["bits"], "10110010")

    def test_agent_and_bundle_selftests(self) -> None:
        self.assertEqual(agent.run_selftest()["selftest"], "PASS")
        self.assertEqual(bundles.run_selftest()["selftest"], "PASS")

    def test_update_version_and_install_rebuilds(self) -> None:
        self.assertEqual(update.parse_version("v1.0.0"), (1, 0, 0))
        self.assertTrue(update.is_newer("1.1.0", "1.0.0"))
        self.assertFalse(update.is_newer("1.0.0", "1.0.0"))
        done = mock.Mock(returncode=0, stdout="ok", stderr="")
        with mock.patch("wildfire.update.subprocess.run", return_value=done), mock.patch(
            "wildfire.update.rebuild_on_startup", return_value=True
        ) as rebuild:
            ok, msg = update.install_update("https://example.invalid/wildfire.tar.gz")
        self.assertTrue(ok)
        self.assertIn("installed", msg)
        rebuild.assert_called_once_with(force=True)

    def test_fleet_poll_parses_ssh_output(self) -> None:
        done = mock.Mock(returncode=0, stdout='{"overall_status": "OK"}', stderr="")
        with mock.patch("wildfire.fleet.subprocess.run", return_value=done):
            result = fleet.poll_fleet(["diag@example.invalid"])
        self.assertEqual(result["unhealthy_nodes"], [])
        self.assertEqual(len(result["nodes"]), 1)

    def test_self_repair_rebuilds_missing_probe(self) -> None:
        root = self.tmpdir()
        (root / "pyproject.toml").write_text("[project]\nname = \"wildfire\"\n", encoding="utf-8")
        src = root / "probes" / "mem_probe.c"
        src.parent.mkdir()
        src.write_text("int main(void) { return 0; }\n", encoding="utf-8")
        state = self.tmpdir()

        def fake_run(cmd, **kwargs):
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"probe")
            Path(cmd[cmd.index("-o") + 1]).chmod(0o755)
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.dict(os.environ, {"WILDFIRE_STATE_DIR": str(state)}), mock.patch(
            "wildfire.update.shutil.which", return_value="/usr/bin/cc"
        ), mock.patch("wildfire.update.subprocess.run", side_effect=fake_run):
            self.assertTrue(update.needs_rebuild(root))
            self.assertTrue(update.rebuild_on_startup(root))
            self.assertIsNotNone(update.probe_binary(root))
            self.assertFalse(update.needs_rebuild(root))

    def test_self_repair_failure_is_retried(self) -> None:
        root = self.tmpdir()
        (root / "pyproject.toml").write_text("[project]\nname = \"wildfire\"\n", encoding="utf-8")
        src = root / "probes" / "mem_probe.c"
        src.parent.mkdir()
        src.write_text("int main(void) { return 0; }\n", encoding="utf-8")
        state = self.tmpdir()
        with mock.patch.dict(os.environ, {"WILDFIRE_STATE_DIR": str(state)}), mock.patch(
            "wildfire.update.shutil.which", return_value=None
        ):
            self.assertFalse(update.rebuild_on_startup(root))
            self.assertTrue(update.needs_rebuild(root))


class CliTests(_Fixture):
    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_selftest_and_list_checks(self) -> None:
        code, out, _ = self._run_cli(["--selftest"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["selftest"], "passed")
        self.assertIn("system", payload["components"])

        code, out, _ = self._run_cli(["--list-checks"])
        self.assertEqual(code, 0)
        self.assertIn("services", out)
        self.assertIn("gpu_drm", out)

    def test_check_json_and_config_error(self) -> None:
        root = self.tmpdir()
        env = {"XDG_CONFIG_HOME": str(root)}
        lock = root / "wildfire.lock"
        with mock.patch.dict(os.environ, env), mock.patch.object(cli, "RunLock", lambda **kw: RunLock(lock, **kw)):
            code, out, _ = self._run_cli(
                ["--json", "--check", "memory", "--no-isolation", "--no-update-check"]
            )
        report = json.loads(out)
        self.assertEqual(code, {"OK": 0, "WARN": 1, "CRIT": 2, "ERROR": 2}[report["overall"]])

        bad = root / "bad.toml"
        bad.write_text("[cpu]\ntemp_warn_c = 95.0\n", encoding="utf-8")
        code, out, _ = self._run_cli(["check", "--config", str(bad), "--no-update-check"])
        self.assertEqual(code, 2)
        self.assertIn("config error", json.loads(out)["summary"])

    def test_stress_legacy_and_data(self) -> None:
        code, out, _ = self._run_cli(
            ["--stress", "ram", "--stress-size", "1", "--stress-duration", "0.02", "--json", "--no-update-check"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["checks"][0]["name"], "stress-ram")

        db = self.tmpdir() / "records.db"
        code, out, _ = self._run_cli(
            ["data", "--db", str(db), "--selftest", "--append", "ch1", "ch9", '{"v": 1}', "--tail", "2", "--no-update-check"]
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["records"]), 2)
        self.assertIn("sha256", payload)

    def test_update_command(self) -> None:
        info = update.UpdateInfo(version="1.1.0", url="https://example.invalid/w.tar.gz")
        with mock.patch.object(update, "check_for_update", return_value=info), mock.patch.object(
            update, "install_update", return_value=(True, "installed x")
        ):
            code, out, _ = self._run_cli(["--update"])
        self.assertEqual(code, 0)
        self.assertIn("installed x", out)
        self.assertEqual(cli.EXIT_UPDATE_FAILED, 4)


if __name__ == "__main__":
    unittest.main()
