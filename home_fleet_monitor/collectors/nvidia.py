"""NVIDIA adapter: `nvidia-smi` only, read-only, never fabricates numbers."""

from __future__ import annotations

import threading
import time
from typing import Any

from ._common import csv_fields, parse_number, run_tool, terminate_pid, tool_path
from .base import GpuProcess, GpuSample, to_mib

GPU_FIELDS = ("index,uuid,name,utilization.gpu,memory.used,memory.total,"
              "temperature.gpu,power.draw,power.limit,fan.speed,clocks.sm")
PROC_FIELDS = "gpu_uuid,pid,process_name,used_memory"
CACHE_SECONDS = 1.0


def parse_gpu_csv(text: str) -> list[dict[str, Any]]:
    """Parse ``--query-gpu`` CSV rows. A bad row is skipped, never guessed."""
    rows: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        fields = csv_fields(line)
        if len(fields) < 6:
            continue
        index = parse_number(fields[0])
        if index is None:
            continue
        rows.append({
            "index": int(index),
            "uuid": fields[1] or None,
            "name": fields[2] or "NVIDIA GPU",
            "util_pct": parse_number(fields[3]),
            "mem_used_mib": to_mib(fields[4], "mib"),
            "mem_total_mib": to_mib(fields[5], "mib"),
            "temp_c": parse_number(fields[6]) if len(fields) > 6 else None,
            "power_w": parse_number(fields[7]) if len(fields) > 7 else None,
            "power_limit_w": parse_number(fields[8]) if len(fields) > 8 else None,
            "fan_pct": parse_number(fields[9]) if len(fields) > 9 else None,
            "clock_mhz": parse_number(fields[10]) if len(fields) > 10 else None,
        })
    return rows


def parse_compute_apps(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        fields = csv_fields(line)
        if len(fields) < 2:
            continue
        pid = parse_number(fields[1])
        if pid is None or int(pid) <= 0:
            continue
        rows.append({
            "uuid": fields[0] or None,
            "pid": int(pid),
            "name": (fields[2] if len(fields) > 2 else "") or f"pid {int(pid)}",
            "vram_mib": to_mib(fields[3], "mib") if len(fields) > 3 else None,
        })
    return rows


class NVIDIAAdapter:
    """GPUCollector for NVIDIA adapters behind ``nvidia-smi``."""

    vendor = "nvidia"

    def __init__(self, smi_path: str | None = None,
                 cache_seconds: float = CACHE_SECONDS,
                 clock=time.monotonic):
        self._path = smi_path
        self._clock = clock
        self._cache_seconds = cache_seconds
        self._lock = threading.Lock()
        self._cached: list[GpuSample] | None = None
        self._cached_at = 0.0
        self._reason: str | None = None

    def smi(self) -> str | None:
        if self._path:
            return self._path
        self._path = tool_path("nvidia-smi")
        return self._path

    def available(self) -> bool:
        return bool(self.smi()) and bool(self.collect(allow_empty=True))

    # -- pure-ish query -------------------------------------------------
    def _query(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
        smi = self.smi()
        if not smi:
            return [], [], "nvidia-smi not found"
        rc, out, err = run_tool([smi, f"--query-gpu={GPU_FIELDS}",
                                 "--format=csv,noheader,nounits"])
        if rc != 0:
            return [], [], f"nvidia-smi failed: {err or rc}"
        gpus = parse_gpu_csv(out)
        if not gpus:
            return [], [], "nvidia-smi output unparsable"
        rc2, procs_out, _err2 = run_tool(
            [smi, f"--query-compute-apps={PROC_FIELDS}",
             "--format=csv,noheader,nounits"])
        procs = parse_compute_apps(procs_out) if rc2 == 0 else []
        return gpus, procs, None

    def collect(self, allow_empty: bool = False) -> list[GpuSample]:
        now = self._clock()
        with self._lock:
            if (self._cached is not None
                    and now - self._cached_at < self._cache_seconds):
                return [self._clone(sample) for sample in self._cached]
        gpus, procs, reason = self._query()
        samples: list[GpuSample] = []
        by_uuid: dict[str, list[GpuProcess]] = {}
        for proc in procs:
            key = proc.get("uuid") or ""
            by_uuid.setdefault(key, []).append(GpuProcess(
                pid=proc["pid"], name=proc["name"],
                vram_mib=proc.get("vram_mib"), type="compute"))
        for row in gpus:
            procs_here = list(by_uuid.get(row.get("uuid") or "", []))
            if not procs_here and not by_uuid:
                # Older drivers omit the UUID column; fall back to GPU order.
                procs_here = list(by_uuid.get("", [])) if len(gpus) == 1 else []
            samples.append(GpuSample(
                index=row["index"], name=row["name"], vendor=self.vendor,
                util_pct=row["util_pct"], mem_used_mib=row["mem_used_mib"],
                mem_total_mib=row["mem_total_mib"], temp_c=row["temp_c"],
                power_w=row["power_w"], power_limit_w=row["power_limit_w"],
                fan_pct=row["fan_pct"], clock_mhz=row["clock_mhz"],
                processes=procs_here, available=True, reason=None))
        if not samples and reason:
            self._reason = reason
            if allow_empty:
                return []
            return [GpuSample(index=0, name="NVIDIA adapter",
                              vendor=self.vendor, available=False, reason=reason)]
        with self._lock:
            self._cached = [self._clone(s) for s in samples]
            self._cached_at = now
            self._reason = None
        return samples

    @staticmethod
    def _clone(sample: GpuSample) -> GpuSample:
        return GpuSample(index=sample.index, name=sample.name,
                         vendor=sample.vendor, util_pct=sample.util_pct,
                         mem_used_mib=sample.mem_used_mib,
                         mem_total_mib=sample.mem_total_mib,
                         temp_c=sample.temp_c, power_w=sample.power_w,
                         power_limit_w=sample.power_limit_w,
                         fan_pct=sample.fan_pct, clock_mhz=sample.clock_mhz,
                         processes=[GpuProcess(pid=p.pid, name=p.name,
                                               vram_mib=p.vram_mib, type=p.type)
                                    for p in sample.processes],
                         available=sample.available, reason=sample.reason)

    def kill_process(self, pid: int, gpu_index: int | None = None) -> tuple[bool, str]:
        return terminate_pid(pid)
