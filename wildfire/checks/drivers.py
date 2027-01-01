"""Hardware driver inventory: devices with missing or unbound kernel drivers."""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path

from ..schema import CheckResult


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _hex_id(value: str | None) -> str:
    if not value:
        return "?"
    text = value.strip().lower()
    return text[2:] if text.startswith("0x") else text


def default_modules_alias() -> Path:
    return Path("/lib/modules") / os.uname().release / "modules.alias"


def _load_aliases(path: Path | None) -> list[tuple[str, str]] | None:
    """Read modules.alias as (pattern, module) pairs; None when unavailable."""
    if path is None or not path.is_file():
        return None
    patterns: list[tuple[str, str]] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) >= 3 and parts[0] == "alias":
                patterns.append((parts[1], parts[2]))
    except OSError:
        return None
    return patterns


def _driver_for(device: Path) -> str | None:
    link = device / "driver"
    if not link.exists():
        return None
    try:
        return link.resolve().name
    except OSError:
        return link.name


def _device_id(bus: str, dev: Path) -> tuple[str, str | None] | None:
    """Return (id, class) for a sysfs device, or None when it cannot be identified."""
    if bus == "usb":
        # Interface entries (1-1:1.0) duplicate their parent device.
        if ":" in dev.name:
            return None
        ids = (_hex_id(_read_text(dev / "idVendor")), _hex_id(_read_text(dev / "idProduct")))
        klass = _read_text(dev / "bDeviceClass")
    else:
        ids = (_hex_id(_read_text(dev / "vendor")), _hex_id(_read_text(dev / "device")))
        klass = _read_text(dev / "class")
    if ids == ("?", "?"):
        modalias = _read_text(dev / "modalias") or ""
        if not modalias:
            return None
        return dev.name, klass
    return f"{ids[0]}:{ids[1]}", klass


def _scan_sysfs(sys_root: Path) -> list[dict[str, object]]:
    """Collect every device exposed under /sys/bus/*/devices, once each."""
    buses_dir = sys_root / "bus"
    found: list[dict[str, object]] = []
    seen: set[tuple[int, int]] = set()
    if not buses_dir.is_dir():
        return found
    for bus_dir in sorted(buses_dir.iterdir(), key=lambda p: p.name):
        devices_dir = bus_dir / "devices"
        if not devices_dir.is_dir():
            continue
        bus = bus_dir.name
        for dev in sorted(devices_dir.iterdir(), key=lambda p: p.name):
            if not dev.is_dir():
                continue
            try:
                key = (dev.stat().st_dev, dev.stat().st_ino)
            except OSError:
                continue
            if key in seen:
                continue
            seen.add(key)
            ident = _device_id(bus, dev)
            if ident is None:
                continue
            found.append(
                {
                    "bus": bus,
                    "address": dev.name,
                    "id": ident[0],
                    "class": ident[1],
                    "modalias": _read_text(dev / "modalias"),
                    "driver": _driver_for(dev),
                }
            )
    return found


def _needed_driver(
    modalias: str | None, patterns: list[tuple[str, str]] | None
) -> tuple[bool | None, list[str]]:
    """Return (module_available, matching module names) for a modalias."""
    if patterns is None:
        return None, []
    if not modalias:
        return False, []
    modules: list[str] = []
    for pattern, module in patterns:
        if fnmatch.fnmatch(modalias, pattern) and module not in modules:
            modules.append(module)
    return bool(modules), modules


def check_drivers(
    sys_root: Path = Path("/sys"),
    modules_alias: Path | None = None,
) -> CheckResult:
    if modules_alias is None:
        modules_alias = default_modules_alias()
    patterns = _load_aliases(modules_alias)

    devices = _scan_sysfs(sys_root)

    unbound: list[dict[str, object]] = []
    missing: list[dict[str, object]] = []
    for device in devices:
        if device["driver"] is not None:
            continue
        available, modules = _needed_driver(device["modalias"], patterns)
        entry = {
            "bus": device["bus"],
            "address": device["address"],
            "id": device["id"],
            "modalias": device["modalias"],
            "module_available": available,
            "needed_driver": modules[0] if modules else None,
            "candidate_drivers": modules,
            "suggested_command": f"modprobe {modules[0]}" if modules else None,
        }
        if available is False:
            missing.append(entry)
        unbound.append(entry)

    if missing:
        status = "CRIT"
    elif unbound:
        status = "WARN"
    else:
        status = "OK"

    if missing:
        summary = f"{len(unbound)} unbound device(s), {len(missing)} with no kernel module"
    elif unbound:
        names = ", ".join(
            str(item["needed_driver"]) for item in unbound if item["needed_driver"]
        )
        summary = f"{len(unbound)} device(s) without a bound driver"
        if names:
            summary += f" (needed: {names})"
    else:
        summary = f"{len(devices)} device(s), all drivers bound"

    return CheckResult(
        name="drivers",
        status=status,
        summary=summary,
        metrics={
            "devices_checked": len(devices),
            "unbound": unbound,
            "missing": missing,
            "module_table_available": patterns is not None,
        },
    )
