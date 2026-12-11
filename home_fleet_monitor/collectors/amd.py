"""AMD adapter: `rocm-smi` JSON when present, honest unavailable otherwise."""

from __future__ import annotations

import glob
import json
import os
import sys
import threading
import time
from typing import Any

from ._common import parse_number, run_tool, terminate_pid, tool_path
from .base import GpuProcess, GpuSample

CACHE_SECONDS = 2.0
ROCM_ARGS = ["--showmeminfo", "vram", "--showtemp", "--showuse",
             "--showpower", "--showfan", "--json"]


def _walk(value: Any, keys: tuple[str, ...]) -> Any:
    """Find the first value in ``value`` whose key contains one of ``keys``."""
    if isinstance(value, dict):
        for key, item in value.items():
            low = str(key).lower()
            if any(marker in low for marker in keys) and not isinstance(item, (dict, list)):
                return item
        for item in value.values():
            found = _walk(item, keys)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _walk(item, keys)
            if found is not None:
                return found
    return None


def parse_rocm_json(text: str) -> list[dict[str, Any]]:
    """Tolerant parser for the rocm-smi ``--json`` card dictionary."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    cards: list[dict[str, Any]] = []
    for key in sorted(data):
        low = str(key).lower()
        if not low.startswith(("card", "gpu")):
            continue
        block = data[key]
        if not isinstance(block, dict):
            continue
        cards.append({
            "index": len(cards),
            "name": str(_walk(block, ("card series", "series", "card model", "name"))
                        or key),
            "util_pct": parse_number(_walk(block, ("gpu use", "utilization", "busy"))),
            "mem_used_mib": parse_number(_walk(block, ("vram used", "vram total used"))),
            "mem_total_mib": parse_number(_walk(block, ("vram total", "vram size"))),
            "temp_c": parse_number(_walk(block, ("temperature", "temp"))),
            "power_w": parse_number(_walk(block, ("average graphics package power",
                                                 "power"))),
            "fan_pct": parse_number(_walk(block, ("fan",))),
            "clock_mhz": parse_number(_walk(block, ("sclk", "clock"))),
        })
    return cards


def _read(path: str) -> str | None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def read_amdgpu_sysfs(card_path: str) -> dict[str, Any] | None:
    """Read one amdgpu card from sysfs when rocm-smi is not installed."""
    device = os.path.join(card_path, "device")
    uevent = _read(os.path.join(device, "uevent")) or ""
    driver = ""
    slot = ""
    for line in uevent.splitlines():
        if line.startswith("DRIVER="):
            driver = line.split("=", 1)[1]
        elif line.startswith("PCI_SLOT_NAME="):
            slot = line.split("=", 1)[1]
    if driver != "amdgpu":
        return None
    total = parse_number(_read(os.path.join(device, "mem_info_vram_total")) or "")
    used = parse_number(_read(os.path.join(device, "mem_info_vram_used")) or "")
    busy = parse_number(_read(os.path.join(device, "gpu_busy_percent")) or "")
    temp_c = None
    for temp_path in sorted(glob.glob(os.path.join(device, "hwmon", "hwmon*",
                                                   "temp1_input"))):
        milli = parse_number(_read(temp_path) or "")
        if milli is not None:
            temp_c = round(milli / 1000.0, 1)
            break
    power_uw = parse_number(_read(os.path.join(device, "hwmon", "hwmon0",
                                               "power1_average")) or "")
    clock_mhz = None
    dpm = _read(os.path.join(device, "pp_dpm_sclk")) or ""
    for line in dpm.splitlines():
        if "*" in line:
            for token in line.replace("*", " ").split():
                if token.lower().endswith("mhz"):
                    clock_mhz = parse_number(token[:-3])
                    break
    return {
        "index": 0,
        "name": f"AMD GPU (amdgpu{', ' + slot if slot else ''})",
        "util_pct": busy,
        "mem_used_mib": None if used is None else round(used / (1024 * 1024), 1),
        "mem_total_mib": None if total is None else round(total / (1024 * 1024), 1),
        "temp_c": temp_c,
        "power_w": None if power_uw is None else round(power_uw / 1_000_000, 1),
        "fan_pct": None,
        "clock_mhz": clock_mhz,
    }


def read_amdgpu_cards() -> list[dict[str, Any]]:
    if sys.platform != "linux":
        return []
    cards: list[dict[str, Any]] = []
    for card_path in sorted(glob.glob("/sys/class/drm/card[0-9]*")):
        base = os.path.basename(card_path)
        if not base.startswith("card") or not base[4:].isdigit():
            continue
        info = read_amdgpu_sysfs(card_path)
        if info:
            info["index"] = len(cards)
            cards.append(info)
    return cards


class AMDAdapter:
    """GPUCollector for ROCm-capable AMD adapters (Linux)."""

    vendor = "amd"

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
        if sys.platform == "win32":
            return None
        if self._path:
            return self._path
        self._path = tool_path("rocm-smi")
        return self._path

    def available(self) -> bool:
        return bool(self.smi())

    def collect(self) -> list[GpuSample]:
        if sys.platform == "win32":
            return []
        smi = self.smi()
        if not smi:
            # No rocm-smi: sysfs still exposes amdgpu VRAM, busy % and power.
            cards = read_amdgpu_cards()
            if not cards:
                self._reason = "rocm-smi not found and no amdgpu card in sysfs"
                return []
            return [GpuSample(index=card["index"], name=card["name"],
                              vendor=self.vendor, util_pct=card["util_pct"],
                              mem_used_mib=card["mem_used_mib"],
                              mem_total_mib=card["mem_total_mib"],
                              temp_c=card["temp_c"], power_w=card["power_w"],
                              fan_pct=card["fan_pct"],
                              clock_mhz=card["clock_mhz"], available=True)
                    for card in cards]
        now = self._clock()
        with self._lock:
            if self._cached is not None and now - self._cached_at < self._cache_seconds:
                return self._cached
        rc, out, err = run_tool([smi, *ROCM_ARGS], timeout=2.5)
        if rc != 0:
            self._reason = f"rocm-smi failed: {err or rc}"
            return [GpuSample(index=0, name="AMD adapter", vendor=self.vendor,
                              available=False, reason=self._reason)]
        cards = parse_rocm_json(out)
        if not cards:
            self._reason = "rocm-smi output unparsable"
            return [GpuSample(index=0, name="AMD adapter", vendor=self.vendor,
                              available=False, reason=self._reason)]
        samples = [GpuSample(index=card["index"], name=card["name"],
                             vendor=self.vendor, util_pct=card["util_pct"],
                             mem_used_mib=card["mem_used_mib"],
                             mem_total_mib=card["mem_total_mib"],
                             temp_c=card["temp_c"], power_w=card["power_w"],
                             fan_pct=card["fan_pct"], clock_mhz=card["clock_mhz"],
                             processes=[], available=True)
                   for card in cards]
        with self._lock:
            self._cached = samples
            self._cached_at = now
            self._reason = None
        return samples

    def kill_process(self, pid: int, gpu_index: int | None = None) -> tuple[bool, str]:
        return terminate_pid(pid)


__all__ = ["AMDAdapter", "GpuProcess", "parse_rocm_json", "read_amdgpu_cards",
           "read_amdgpu_sysfs"]
