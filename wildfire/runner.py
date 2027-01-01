"""Per-check subprocess/timeout isolation and a run lockfile."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .checks.cpu import check_cpu
from .checks.drivers import check_drivers
from .checks.memory import check_memory
from .checks.services import check_services
from .checks.storage import check_storage
from .config import load_config
from .desktop_checks import (
    check_cpu_desktop,
    check_desktop_audio,
    check_gpu_drm,
    check_memory_psi,
    check_storage_desktop,
)
from .schema import CheckResult, error_result, result_to_dict, worst_status

DEFAULT_TIMEOUT = 10.0
DEFAULT_LOCK_WAIT = 5.0

REGISTRY: dict[str, Callable[..., CheckResult]] = {
    "cpu": check_cpu,
    "memory": check_memory,
    "storage": check_storage,
    "services": check_services,
    "drivers": check_drivers,
    "cpu_desktop": check_cpu_desktop,
    "memory_psi": check_memory_psi,
    "gpu_drm": check_gpu_drm,
    "storage_desktop": check_storage_desktop,
    "desktop_audio": check_desktop_audio,
}
DEFAULT_CHECKS = [
    "cpu",
    "memory",
    "storage",
    "services",
    "drivers",
    "cpu_desktop",
    "memory_psi",
    "gpu_drm",
    "storage_desktop",
    "desktop_audio",
]
DESKTOP_CHECKS = {
    "cpu_desktop",
    "memory_psi",
    "gpu_drm",
    "storage_desktop",
    "desktop_audio",
}


class LockError(RuntimeError):
    """Raised when another Wildfire run holds the lockfile."""


def default_lock_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(runtime) if runtime else Path("/tmp")
    return base / "wildfire.lock"


class RunLock:
    """Advisory flock guarding against overlapping diagnostic runs."""

    def __init__(self, path: Path | None = None, wait: float = DEFAULT_LOCK_WAIT) -> None:
        self.path = path or default_lock_path()
        self.wait = wait
        self._fd: int | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise LockError(f"another wildfire run holds {self.path}") from None
                time.sleep(0.05)
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        finally:
            os.close(self._fd)
            self._fd = None

    def __enter__(self) -> "RunLock":
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def _run_desktop(name: str, config_path: str | None = None) -> CheckResult:
    cfg = load_config(Path(config_path) if config_path else None)
    if name == "cpu_desktop":
        return check_cpu_desktop(limits=cfg.cpu)
    if name == "memory_psi":
        return check_memory_psi(limits=cfg.memory)
    if name == "gpu_drm":
        return check_gpu_drm(limits=cfg.gpu)
    if name == "storage_desktop":
        return check_storage_desktop(limits=cfg.storage)
    return check_desktop_audio()


def run_single(name: str, config_path: str | None = None) -> CheckResult:
    """Run one check in-process, capturing probe errors as CRIT results."""
    fn = REGISTRY.get(name)
    if fn is None:
        return CheckResult(name, "CRIT", f"unknown check: {name}", {}, 0.0)
    start = time.monotonic()
    try:
        if name in DESKTOP_CHECKS:
            result = _run_desktop(name, config_path)
        else:
            result = fn()
    except Exception as exc:  # noqa: BLE001 - probe errors must not abort the run
        result = error_result(name, exc)
    result.duration_ms = round((time.monotonic() - start) * 1000.0, 2)
    return result


def _worker_env() -> dict[str, str]:
    env = dict(os.environ)
    project_root = str(Path(__file__).resolve().parent.parent)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = project_root + (os.pathsep + existing if existing else "")
    return env


def run_isolated(
    name: str,
    timeout: float = DEFAULT_TIMEOUT,
    config_path: str | None = None,
) -> CheckResult:
    """Run one check in a child process, enforcing a hard timeout."""
    start = time.monotonic()
    cmd = [sys.executable, "-m", "wildfire.runner", "--worker", name]
    if config_path is not None:
        cmd += ["--config", str(config_path)]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_worker_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        elapsed = round((time.monotonic() - start) * 1000.0, 2)
        return CheckResult(name, "CRIT", f"timed out after {timeout}s", {}, elapsed)
    except OSError as exc:
        return error_result(name, exc, round((time.monotonic() - start) * 1000.0, 2))

    elapsed = round((time.monotonic() - start) * 1000.0, 2)
    try:
        payload = json.loads(proc.stdout)
        return CheckResult(
            name=payload["name"],
            status=payload["status"],
            summary=payload["summary"],
            metrics=payload.get("metrics", {}),
            duration_ms=elapsed,
        )
    except (ValueError, KeyError, TypeError) as exc:
        detail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or [str(exc)]
        return CheckResult(name, "CRIT", f"worker failed: {detail[0]}", {}, elapsed)


def run_checks(
    names: list[str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    isolate: bool = True,
    config_path: str | None = None,
) -> dict[str, Any]:
    names = names or list(DEFAULT_CHECKS)
    runner = (
        (lambda n: run_isolated(n, timeout, config_path))
        if isolate
        else (lambda n: run_single(n, config_path))
    )
    results = [runner(name) for name in names]
    overall = worst_status([r.status for r in results])
    return {
        "overall": overall,
        "host": os.uname().nodename,
        "checks": [result_to_dict(r) for r in results],
    }


def _worker_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="wildfire.runner")
    parser.add_argument("--worker", required=True)
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)
    result = run_single(args.worker, args.config)
    print(json.dumps(result_to_dict(result)))
    return 0


if __name__ == "__main__":
    raise SystemExit(_worker_main(sys.argv[1:]))
