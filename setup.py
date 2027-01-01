"""Setuptools hooks for Wildfire.

Builds the C memory probe during wheel/sdist installation so an installed
copy has its helper compiled without waiting for the first startup pass.
The probe is optional: with no C compiler on the build machine the install
still succeeds and the CLI compiles it on startup when a compiler appears.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py as _build_py

ROOT = Path(__file__).resolve().parent
PROBE_SOURCE = ROOT / "wildfire" / "probes" / "mem_probe.c"
PROBE_TARGET = Path("wildfire") / "probes" / "mem_probe"


class BuildPy(_build_py):
    def run(self) -> None:
        super().run()
        self._build_probe()

    def _build_probe(self) -> None:
        if not PROBE_SOURCE.is_file():
            return
        cc = shutil.which("cc") or shutil.which("gcc")
        if not cc:
            return
        out_dir = Path(self.build_lib) / "wildfire" / "probes"
        out_dir.mkdir(parents=True, exist_ok=True)
        binary = Path(self.build_lib) / PROBE_TARGET
        try:
            proc = subprocess.run(
                [cc, "-O2", "-Wall", "-Wextra", "-o", str(binary), str(PROBE_SOURCE)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return
        if proc.returncode != 0 and binary.exists():
            binary.unlink()


setup(cmdclass={"build_py": BuildPy})
