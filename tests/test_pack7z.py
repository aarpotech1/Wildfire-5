#!/usr/bin/env python3
"""Tests for data7z as merged into Wildfire 5 (wildfire/pack7z).
Requires a 7z or 7zz binary on PATH."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
def run_script(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "wildfire.pack7z", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
        env=env,
        cwd=str(ROOT),
    )


def build_tree(base: Path) -> None:
    (base / "sub").mkdir()
    (base / "a.txt").write_text("hello\n", encoding="utf-8")
    (base / "sub" / "b.bin").write_bytes(bytes(range(256)) * 64)
    (base / "sub" / "caf\u00e9.txt").write_text("utf-8 name\n", encoding="utf-8")
    (base / "skip.tmp").write_text("tmp\n", encoding="utf-8")
    (base / "swap.swp").write_text("swp\n", encoding="utf-8")
    (base / "db.lock").write_text("lock\n", encoding="utf-8")
    (base / "__pycache__").mkdir()
    (base / "__pycache__" / "x.pyc").write_bytes(b"x")
    os.symlink("a.txt", base / "link.txt")


@unittest.skipUnless(shutil.which("7z") or shutil.which("7zz"), "needs a 7z or 7zz binary")
class Data7zTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="data7z_test_")
        self.tmp = Path(self._tmp.name)
        self.source = self.tmp / "source"
        self.source.mkdir()
        self.archive = self.tmp / "out" / "data.7z"
        self.receipt = self.archive.with_name("data.7z.sha256")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def pack(self, *extra: str) -> subprocess.CompletedProcess:
        return run_script("pack", str(self.source), "-o", str(self.archive), *extra)

    def test_pack_and_deep_verify(self) -> None:
        build_tree(self.source)
        res = self.pack()
        self.assertEqual(res.returncode, 0, res.stderr)
        summary = json.loads(res.stdout)
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["entries"], 4)
        self.assertTrue(self.archive.is_file())
        self.assertTrue(self.receipt.is_file())
        self.assertEqual(summary["sha256"], self.receipt.read_text(encoding="utf-8").split()[0])

        ver = run_script("verify", str(self.archive), "--deep")
        self.assertEqual(ver.returncode, 0, ver.stdout + ver.stderr)
        self.assertEqual(json.loads(ver.stdout)["status"], "ok")

    def test_pack_adds_7z_suffix(self) -> None:
        build_tree(self.source)
        target = self.tmp / "noext"
        res = run_script("pack", str(self.source), "-o", str(target))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(target.with_name("noext.7z").is_file())

    def test_empty_directory_round_trips(self) -> None:
        res = self.pack()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["entries"], 0)
        ver = run_script("verify", str(self.archive), "--deep")
        self.assertEqual(ver.returncode, 0, ver.stdout + ver.stderr)

    def test_extra_exclude_pattern(self) -> None:
        build_tree(self.source)
        res = self.pack("-x", "*.bin")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["entries"], 3)

    def test_no_solid_round_trips(self) -> None:
        build_tree(self.source)
        res = self.pack("--no-solid", "-l", "1")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(json.loads(res.stdout)["solid"])
        self.assertEqual(run_script("verify", str(self.archive), "--deep").returncode, 0)

    def test_member_level_problem_is_caught_by_deep_verify(self) -> None:
        build_tree(self.source)
        self.assertEqual(self.pack().returncode, 0)
        # A manifest from a different tree still passes 7z's CRC check but not --deep.
        other = self.tmp / "other"
        other.mkdir()
        (other / "a.txt").write_text("goodbye\n", encoding="utf-8")
        other_archive = self.tmp / "other.7z"
        self.assertEqual(run_script("pack", str(other), "-o", str(other_archive)).returncode, 0)
        # Replacing the archive without its receipt must be caught by deep verify.
        shutil.copyfile(other_archive, self.archive)
        ver = run_script("verify", str(self.archive), "--deep")
        self.assertEqual(ver.returncode, 1)
        self.assertIn(json.loads(ver.stdout)["reason"], {"receipt_mismatch", "member_mismatch"})

    def test_corrupt_archive_fails_7z_test(self) -> None:
        build_tree(self.source)
        self.assertEqual(self.pack().returncode, 0)
        self.receipt.unlink()
        data = bytearray(self.archive.read_bytes())
        mid = len(data) // 2
        data[mid] ^= 0xFF
        self.archive.write_bytes(bytes(data))
        ver = run_script("verify", str(self.archive))
        self.assertEqual(ver.returncode, 1)
        self.assertEqual(json.loads(ver.stdout)["reason"], "7z_test_failed")

    def test_tampered_receipt_fails(self) -> None:
        build_tree(self.source)
        self.assertEqual(self.pack().returncode, 0)
        self.receipt.write_text("0" * 64 + "  data.7z\n", encoding="utf-8")
        ver = run_script("verify", str(self.archive))
        self.assertEqual(ver.returncode, 1)
        self.assertEqual(json.loads(ver.stdout)["reason"], "receipt_mismatch")

    def test_custom_receipt_path(self) -> None:
        build_tree(self.source)
        self.assertEqual(self.pack().returncode, 0)
        moved = self.tmp / "elsewhere.sha256"
        shutil.move(str(self.receipt), moved)
        self.assertEqual(run_script("verify", str(self.archive)).returncode, 0)
        self.assertEqual(run_script("verify", str(self.archive), "-r", str(moved)).returncode, 0)

    def test_wildcard_characters_in_names_round_trip(self) -> None:
        build_tree(self.source)
        (self.source / "a[1].txt").write_text("bracket\n", encoding="utf-8")
        (self.source / "star*.txt").write_text("star\n", encoding="utf-8")
        res = self.pack()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["entries"], 6)
        ver = run_script("verify", str(self.archive), "--deep")
        self.assertEqual(ver.returncode, 0, ver.stdout + ver.stderr)

    def test_empty_receipt_fails_cleanly(self) -> None:
        build_tree(self.source)
        self.assertEqual(self.pack().returncode, 0)
        self.receipt.write_text("", encoding="utf-8")
        ver = run_script("verify", str(self.archive))
        self.assertEqual(ver.returncode, 1)
        self.assertEqual(json.loads(ver.stdout)["reason"], "bad_receipt")

    def test_missing_source_exits_2(self) -> None:
        res = run_script("pack", str(self.tmp / "nope"), "-o", str(self.archive))
        self.assertEqual(res.returncode, 2)
        self.assertIn("error:", res.stderr)

    def test_missing_archive_exits_2(self) -> None:
        res = run_script("verify", str(self.tmp / "nope.7z"))
        self.assertEqual(res.returncode, 2)
        self.assertIn("error:", res.stderr)

    def test_missing_7z_binary_exits_2(self) -> None:
        env = dict(os.environ)
        env["PATH"] = str(self.tmp / "empty_bin")
        (self.tmp / "empty_bin").mkdir()
        res = run_script("verify", str(self.tmp / "whatever.7z"), env=env)
        self.assertEqual(res.returncode, 2)
        self.assertIn("7z", res.stderr)


if __name__ == "__main__":
    unittest.main()
