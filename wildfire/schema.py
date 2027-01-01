"""Normalized check result types shared by all probes."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

SEVERITY = {
    "OK": 0,
    "SKIP": 0,
    "DISABLED": 0,
    "WARN": 1,
    "CRIT": 2,
    "ERROR": 2,
}
EXIT_CODES = {
    "OK": 0,
    "SKIP": 0,
    "DISABLED": 0,
    "WARN": 1,
    "CRIT": 2,
    "ERROR": 2,
}


@dataclass
class CheckResult:
    name: str
    status: str
    summary: str
    metrics: dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0

    def __post_init__(self) -> None:
        if self.status not in SEVERITY:
            raise ValueError(f"unknown status {self.status!r} for check {self.name!r}")


def worst_status(statuses: list[str]) -> str:
    overall = "OK"
    for status in statuses:
        if SEVERITY[status] > SEVERITY[overall]:
            overall = status
    return overall


def result_to_dict(result: CheckResult) -> dict[str, Any]:
    data = asdict(result)
    data["duration_ms"] = round(float(data["duration_ms"]), 2)
    return data


def error_result(name: str, exc: BaseException, duration_ms: float = 0.0) -> CheckResult:
    return CheckResult(
        name=name,
        status="CRIT",
        summary=f"probe error: {exc}",
        metrics={},
        duration_ms=duration_ms,
    )
