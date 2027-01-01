"""Workstation threshold config loaded from ~/.config/wildfire/desktop.toml."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CpuThresholds:
    temp_warn_c: float = 82.0
    temp_crit_c: float = 92.0
    load_per_core_warn: float = 1.25
    load_per_core_crit: float = 2.0


@dataclass(frozen=True)
class MemoryThresholds:
    avail_warn_pct: float = 12.0
    avail_crit_pct: float = 5.0
    swap_used_warn_pct: float = 75.0
    psi_some_avg10_warn: float = 5.0
    psi_some_avg10_crit: float = 25.0


@dataclass(frozen=True)
class GpuThresholds:
    vram_used_warn_pct: float = 90.0
    vram_used_crit_pct: float = 97.0


@dataclass(frozen=True)
class StorageThresholds:
    used_warn_pct: float = 85.0
    used_crit_pct: float = 95.0
    mounts: tuple[str, ...] = ("/", "/home")


@dataclass(frozen=True)
class DesktopConfig:
    cpu: CpuThresholds = field(default_factory=CpuThresholds)
    memory: MemoryThresholds = field(default_factory=MemoryThresholds)
    gpu: GpuThresholds = field(default_factory=GpuThresholds)
    storage: StorageThresholds = field(default_factory=StorageThresholds)
    source: str = "defaults"


def default_config_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "wildfire" / "desktop.toml"


def _merge_section(defaults: Any, raw: dict[str, Any], section: str) -> Any:
    unknown = set(raw) - set(defaults.__dataclass_fields__)
    if unknown:
        raise ValueError(f"[{section}] has unknown key(s): {', '.join(sorted(unknown))}")
    values: dict[str, Any] = {}
    for key, default_val in defaults.__dict__.items():
        if key not in raw:
            values[key] = default_val
            continue
        val = raw[key]
        if isinstance(default_val, tuple):
            if not isinstance(val, (list, tuple)) or not all(isinstance(x, str) for x in val):
                raise ValueError(f"[{section}].{key} must be a list of strings")
            values[key] = tuple(val)
        elif isinstance(default_val, float):
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ValueError(f"[{section}].{key} must be a number")
            values[key] = float(val)
        else:
            values[key] = val
    return type(defaults)(**values)


def _validate(cfg: DesktopConfig) -> None:
    if cfg.cpu.temp_warn_c >= cfg.cpu.temp_crit_c:
        raise ValueError("[cpu] temp_warn_c must be less than temp_crit_c")
    if cfg.cpu.load_per_core_warn >= cfg.cpu.load_per_core_crit:
        raise ValueError("[cpu] load_per_core_warn must be less than load_per_core_crit")
    if cfg.memory.avail_crit_pct >= cfg.memory.avail_warn_pct:
        raise ValueError("[memory] avail_crit_pct must be less than avail_warn_pct")
    if cfg.memory.psi_some_avg10_warn >= cfg.memory.psi_some_avg10_crit:
        raise ValueError("[memory] psi_some_avg10_warn must be less than psi_some_avg10_crit")
    if cfg.gpu.vram_used_warn_pct >= cfg.gpu.vram_used_crit_pct:
        raise ValueError("[gpu] vram_used_warn_pct must be less than vram_used_crit_pct")
    if cfg.storage.used_warn_pct >= cfg.storage.used_crit_pct:
        raise ValueError("[storage] used_warn_pct must be less than used_crit_pct")


def load_config(path: Path | None = None) -> DesktopConfig:
    target = path if path is not None else default_config_path()
    if not target.exists():
        if path is not None:
            raise FileNotFoundError(f"config file not found: {target}")
        return DesktopConfig()

    data = tomllib.loads(target.read_text(encoding="utf-8"))
    allowed = {"cpu", "memory", "gpu", "storage"}
    extra = set(data) - allowed
    if extra:
        raise ValueError(f"unknown TOML section(s): {', '.join(sorted(extra))}")

    cfg = DesktopConfig(
        cpu=_merge_section(CpuThresholds(), data.get("cpu", {}), "cpu"),
        memory=_merge_section(MemoryThresholds(), data.get("memory", {}), "memory"),
        gpu=_merge_section(GpuThresholds(), data.get("gpu", {}), "gpu"),
        storage=_merge_section(StorageThresholds(), data.get("storage", {}), "storage"),
        source=str(target),
    )
    _validate(cfg)
    return cfg
