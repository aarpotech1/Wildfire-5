"""Startup update check and rebuild helper for Wildfire.

The update manifest is a small JSON document served by app support:

    {"version": "1.1.0", "url": "https://.../wildfire-1.1.0.tar.gz", "notes": "..."}

The manifest address comes from ``WILDFIRE_UPDATE_URL`` (or the support link
printed by ``wildfire support``). Everything here is best-effort: a missing
network, a malformed manifest or a missing compiler never breaks a run.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import __version__

DEFAULT_UPDATE_URL = os.environ.get(
    "WILDFIRE_UPDATE_URL",
    "https://raw.githubusercontent.com/aarpotech1/Wildfire-5/main/update.json",
)
SUPPORT_URL = os.environ.get("WILDFIRE_SUPPORT_URL", "https://github.com/aarpotech1/Wildfire-5")
UPDATE_TIMEOUT = 2.0


@dataclass
class UpdateInfo:
    version: str
    url: str
    notes: str = ""
    manifest_url: str = ""


def parse_version(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in text.strip().lstrip("v").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def is_newer(candidate: str, current: str = __version__) -> bool:
    return parse_version(candidate) > parse_version(current)


def fetch_manifest(url: str = DEFAULT_UPDATE_URL, timeout: float = UPDATE_TIMEOUT) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - fixed https config
            raw = resp.read(65536)
        data = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001 - offline/malformed is not an error
        return None
    return data if isinstance(data, dict) else None


def check_for_update(url: str = DEFAULT_UPDATE_URL, timeout: float = UPDATE_TIMEOUT) -> UpdateInfo | None:
    data = fetch_manifest(url, timeout)
    if not data:
        return None
    version = str(data.get("version", ""))
    link = str(data.get("url", ""))
    if not version or not link or not is_newer(version):
        return None
    return UpdateInfo(version=version, url=link, notes=str(data.get("notes", "")), manifest_url=url)


def state_dir() -> Path:
    base = os.environ.get("WILDFIRE_STATE_DIR")
    if base:
        return Path(base)
    xdg = os.environ.get("XDG_CACHE_HOME")
    return (Path(xdg) if xdg else Path.home() / ".cache") / "wildfire"


def source_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _newest_source_mtime(root: Path) -> float:
    newest = 0.0
    candidates = [root / "pyproject.toml"]
    package_dir = root / "wildfire"
    if package_dir.is_dir():
        candidates += list(package_dir.rglob("*.py"))
        candidates += list(package_dir.rglob("*.c"))
    for path in candidates:
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            continue
    return newest


def needs_rebuild(root: Path | None = None) -> bool:
    root = root or source_root()
    if probe_source(root) is None:
        return False
    # Self-repair: a missing or non-executable compiled probe is always rebuilt.
    if probe_binary(root) is None:
        return True
    if not (root / "pyproject.toml").is_file():
        return False
    stamp = state_dir() / "build.stamp"
    try:
        built_at = stamp.stat().st_mtime
    except OSError:
        return True
    return _newest_source_mtime(root) > built_at


def probe_source(root: Path | None = None) -> Path | None:
    """Locate mem_probe.c in a source checkout or installed package."""
    root = root or source_root()
    for candidate in (
        root / "probes" / "mem_probe.c",
        root / "wildfire" / "probes" / "mem_probe.c",
        Path(__file__).resolve().parent / "probes" / "mem_probe.c",
    ):
        if candidate.is_file():
            return candidate
    return None


def probe_binary(root: Path | None = None) -> Path | None:
    """Locate an already compiled, executable mem_probe."""
    root = root or source_root()
    for candidate in (
        root / "build" / "mem_probe",
        root / "wildfire" / "probes" / "mem_probe",
        Path(__file__).resolve().parent / "probes" / "mem_probe",
        state_dir() / "build" / "mem_probe",
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def rebuild_probe(root: Path | None = None) -> Path | None:
    """Compile mem_probe.c if the source and a C compiler are available."""
    root = root or source_root()
    src = probe_source(root)
    if src is None:
        return None
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        return None
    out_dir = root / "build"
    if not os.access(out_dir if out_dir.exists() else root, os.W_OK):
        out_dir = state_dir() / "build"
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    binary = out_dir / "mem_probe"
    try:
        proc = subprocess.run(
            [cc, "-O2", "-o", str(binary), str(src)],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return binary if proc.returncode == 0 else None


def mark_built() -> None:
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "build.stamp").write_text(str(time.time()), encoding="utf-8")


def rebuild_on_startup(root: Path | None = None, force: bool = False) -> bool:
    """Rebuild stale, missing or freshly installed helpers; True when rebuilt."""
    root = root or source_root()
    if not force and not needs_rebuild(root):
        return False
    binary = rebuild_probe(root)
    if binary is not None or probe_source(root) is None:
        mark_built()
    return binary is not None


def install_update(url: str, timeout: float = 60.0) -> tuple[bool, str]:
    """Install a release link with pip (sdist/wheel URL or path), then rebuild."""
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:]
        return False, tail[0] if tail else f"pip exited {proc.returncode}"
    try:
        rebuilt = rebuild_on_startup(force=True)
    except Exception:  # noqa: BLE001 - install succeeded even if helper rebuild fails
        rebuilt = False
    suffix = " (helpers rebuilt)" if rebuilt else ""
    return True, f"installed {url}{suffix}"


def startup_notice(manifest_url: str | None = None) -> str | None:
    info = check_for_update(manifest_url or DEFAULT_UPDATE_URL)
    if info is None:
        return None
    notice = f"wildfire {info.version} is available (running {__version__}): {info.url}"
    if info.notes:
        notice += f" - {info.notes}"
    return notice
