# ruff: noqa: BLE001
"""One GPU surface over the vendor adapters, with safe per-GPU process control."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterable
from typing import Any

from .amd import AMDAdapter
from .base import GpuProcess, GpuSample
from .intel import IntelAdapter
from .nvidia import NVIDIAAdapter


def default_collectors() -> list[Any]:
    return [NVIDIAAdapter(), AMDAdapter(), IntelAdapter()]


class GPUManager:
    """Merge vendor samples into one stable list and own process control."""

    def __init__(self, collectors: Iterable[Any] | None = None):
        self._collectors = list(collectors) if collectors is not None else default_collectors()
        self._lock = threading.Lock()
        self._samples: list[GpuSample] = []
        self._owners: list[Any] = []
        self._status: list[dict[str, Any]] = []
        self._refreshed = False

    # -- collection -----------------------------------------------------
    def _collect_one(self, collector: Any) -> list[GpuSample]:
        try:
            return list(collector.collect() or [])
        except Exception as exc:  # a broken vendor tool must not stop the tick
            vendor = getattr(collector, "vendor", "unknown")
            return [GpuSample(index=0, name=f"{vendor} adapter", vendor=vendor,
                              available=False,
                              reason=f"{type(exc).__name__}: {exc}")]

    def refresh(self) -> list[GpuSample]:
        merged: list[GpuSample] = []
        owners: list[Any] = []
        status: list[dict[str, Any]] = []
        for collector in self._collectors:
            vendor = getattr(collector, "vendor", "unknown")
            samples = self._collect_one(collector)
            usable = [s for s in samples if s.available]
            status.append({"vendor": vendor, "available": bool(usable),
                           "count": len(usable),
                           "reason": (None if usable else
                                      (samples[0].reason if samples else "no adapter"))})
            for sample in samples:
                # Only adapters that answered contribute to the index space;
                # an unavailable vendor shows up in `collectors`, not as a
                # phantom GPU card.
                if not sample.available and len(samples) == 1:
                    continue
                merged.append(sample)
                owners.append(collector)
        for index, sample in enumerate(merged):
            sample.index = index
        with self._lock:
            self._samples = merged
            self._owners = owners
            self._status = status
            self._refreshed = True
        return merged

    def gpus(self) -> list[GpuSample]:
        with self._lock:
            ready = self._refreshed
            samples = list(self._samples)
        if not ready:
            samples = self.refresh()
        return samples

    def snapshot(self) -> list[dict[str, Any]]:
        return [sample.to_dict() for sample in self.gpus()]

    def collectors(self) -> list[dict[str, Any]]:
        with self._lock:
            ready = self._refreshed
            status = [dict(item) for item in self._status]
        if not ready:
            self.refresh()
            with self._lock:
                status = [dict(item) for item in self._status]
        return status

    # -- processes ------------------------------------------------------
    def processes(self, gpu_index: int) -> list[dict[str, Any]] | None:
        for sample in self.gpus():
            if sample.index == gpu_index:
                return [p.to_dict() for p in sample.processes]
        return None

    def _owner_for(self, gpu_index: int) -> tuple[Any, GpuSample] | None:
        self.gpus()  # refresh once if nothing has been collected yet
        with self._lock:
            samples = list(self._samples)
            owners = list(self._owners)
        for sample, owner in zip(samples, owners, strict=False):
            if sample.index == gpu_index:
                return owner, sample
        return None

    def kill(self, gpu_index: int, pid: int) -> tuple[bool, str]:
        """Stop one process after strict validation. Every refusal is explicit."""
        try:
            gpu_index = int(gpu_index)
            pid = int(pid)
        except (TypeError, ValueError):
            return False, "invalid GPU index or PID"
        if pid <= 1:
            return False, "refusing to stop PID 1 or a non-positive PID"
        if pid == os.getpid():
            return False, "refusing to stop the monitor's own process"
        match = self._owner_for(gpu_index)
        if match is None:
            return False, f"GPU {gpu_index} is not present on this machine"
        owner, sample = match
        pids = {p.pid for p in sample.processes}
        if pid not in pids:
            return False, f"PID {pid} is not using GPU {gpu_index}"
        killer = getattr(owner, "kill_process", None)
        if killer is None:
            return False, "this adapter cannot stop processes"
        try:
            return killer(pid, gpu_index)
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"


__all__ = ["GPUManager", "GpuProcess", "default_collectors"]
