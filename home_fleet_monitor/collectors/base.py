"""Frozen internal contracts shared by collectors, storage and the API.

Wave 1 and Wave 2 modules import these dataclasses only; the JSON shapes they
serialise to are documented in ``docs/ARCHITECTURE_V4.md`` and must not change
without a version bump.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

MIB = 1024.0 * 1024.0

#: Process types reported per GPU.
PROCESS_TYPES = ("compute", "graphics", "unknown")

#: VRAM-fit states returned by the MCC evaluator.
FIT_STATES = ("fits", "tight", "oom_risk")


def safe_float(value: Any) -> float | None:
    """Best-effort float; Malformed vendor output becomes ``None``, never 0."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if out != out or out in (float("inf"), float("-inf")):
        return None
    return out


def safe_int(value: Any) -> int | None:
    out = safe_float(value)
    return None if out is None else int(out)


def to_mib(value: Any, unit: str = "mib") -> float | None:
    """Normalise a vendor memory number to MiB."""
    num = safe_float(value)
    if num is None:
        return None
    unit = (unit or "mib").lower()
    if unit in ("mib", "mb", "m"):
        return num
    if unit in ("gib", "gb", "g"):
        return num * 1024.0
    if unit in ("kib", "kb", "k"):
        return num / 1024.0
    if unit in ("b", "bytes"):
        return num / MIB
    return num


@dataclass(slots=True)
class GpuProcess:
    """One process holding memory (or an engine) on a GPU."""

    pid: int
    name: str
    vram_mib: float | None = None
    type: str = "compute"

    def __post_init__(self) -> None:
        self.pid = int(self.pid)
        self.name = str(self.name or f"pid {self.pid}")
        if self.type not in PROCESS_TYPES:
            self.type = "unknown"

    def to_dict(self) -> dict[str, Any]:
        return {"pid": self.pid, "name": self.name,
                "vram_mib": self.vram_mib, "type": self.type}


@dataclass(slots=True)
class GpuSample:
    """Normalised per-GPU sample. ``None`` means "the vendor did not say"."""

    index: int
    name: str
    vendor: str
    util_pct: float | None = None
    mem_used_mib: float | None = None
    mem_total_mib: float | None = None
    temp_c: float | None = None
    power_w: float | None = None
    power_limit_w: float | None = None
    fan_pct: float | None = None
    clock_mhz: float | None = None
    processes: list[GpuProcess] = field(default_factory=list)
    available: bool = True
    reason: str | None = None

    @property
    def vram_free_mib(self) -> float | None:
        if self.mem_total_mib is None or self.mem_used_mib is None:
            return None
        return max(0.0, self.mem_total_mib - self.mem_used_mib)

    @property
    def vram_used_pct(self) -> float | None:
        if not self.mem_total_mib:
            return None
        return round(100.0 * (self.mem_used_mib or 0.0) / self.mem_total_mib, 1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "vendor": self.vendor,
            "util_pct": self.util_pct,
            "mem_used_mib": self.mem_used_mib,
            "mem_total_mib": self.mem_total_mib,
            "vram_free_mib": self.vram_free_mib,
            "vram_used_pct": self.vram_used_pct,
            "temp_c": self.temp_c,
            "power_w": self.power_w,
            "power_limit_w": self.power_limit_w,
            "fan_pct": self.fan_pct,
            "clock_mhz": self.clock_mhz,
            "processes": [p.to_dict() for p in self.processes],
            "available": self.available,
            "reason": self.reason,
        }


@dataclass(slots=True)
class SystemSample:
    """OS-level metrics, identical on Linux and Windows."""

    cpu_pct: float | None = None
    cpu_cores: int | None = None
    cpu_clock_mhz: float | None = None
    ram_pct: float | None = None
    ram_used_mib: float | None = None
    ram_total_mib: float | None = None
    swap_pct: float | None = None
    uptime_s: float | None = None
    load_1: float | None = None
    hostname: str = ""
    os_name: str = ""
    os_version: str = ""
    arch: str = ""
    net_down_bps: float | None = None
    net_up_bps: float | None = None
    disk_read_bps: float | None = None
    disk_write_bps: float | None = None
    disks: list[dict[str, Any]] = field(default_factory=list)
    nics: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass(slots=True)
class TelemetrySnapshot:
    """One cached, immutable telemetry payload served to the UI."""

    ts_utc: str
    instance: dict[str, Any]
    system: SystemSample
    gpus: list[GpuSample] = field(default_factory=list)
    models: list[dict[str, Any]] = field(default_factory=list)
    collectors: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts_utc": self.ts_utc,
            "instance": dict(self.instance),
            "system": self.system.to_dict(),
            "gpus": [g.to_dict() for g in self.gpus],
            "models": list(self.models),
            "collectors": list(self.collectors),
        }


@runtime_checkable
class GPUCollector(Protocol):
    """Vendor adapter contract (nvidia / amd / intel)."""

    vendor: str

    def available(self) -> bool:
        """True when this vendor has at least one usable adapter."""

    def collect(self) -> list[GpuSample]:
        """Return one sample per adapter. Never raises for a dead tool."""

    def kill_process(self, pid: int, gpu_index: int | None = None) -> tuple[bool, str]:
        """Terminate one process after the caller validated the PID."""
