"""Intel adapter: i915 sysfs on Linux, identity-only on Windows.

Intel integrated GPUs share system memory and do not expose VRAM, so memory is
reported as unavailable instead of a guessed number. Utilization is only taken
from ``intel_gpu_top`` when the operator opts in with
``HFM_ENABLE_INTEL_GPU_TOP=1`` (it needs perf permissions and is therefore
never run behind the user's back).
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys
import threading
import time
from typing import Any

from ._common import parse_number, run_tool, terminate_pid, tool_path
from .base import GpuSample

CACHE_SECONDS = 2.0
IDENTITY_SECONDS = 300.0
DRM_GLOB = "/sys/class/drm/card[0-9]*"


def _read(path: str) -> str | None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def read_sysfs_card(card_path: str) -> dict[str, Any] | None:
    """Read one i915 card directory. Returns None for non-Intel cards."""
    device = os.path.join(card_path, "device")
    vendor = _read(os.path.join(device, "vendor")) or ""
    if vendor and vendor.lower() not in ("0x8086", "8086"):
        return None
    cur = parse_number(_read(os.path.join(device, "gt_cur_freq_mhz")) or "")
    max_freq = parse_number(_read(os.path.join(device, "gt_max_freq_mhz")) or "")
    uevent = _read(os.path.join(device, "uevent")) or ""
    driver = ""
    for line in uevent.splitlines():
        if line.startswith("DRIVER="):
            driver = line.split("=", 1)[1]
    if driver and driver not in ("i915", "xe"):
        return None
    temp_c = None
    for temp_path in sorted(glob.glob(os.path.join(device, "hwmon", "hwmon*",
                                                   "temp1_input"))):
        milli = parse_number(_read(temp_path) or "")
        if milli is not None:
            temp_c = round(milli / 1000.0, 1)
            break
    pci_name = os.path.basename(os.path.realpath(device))
    return {"card": os.path.basename(card_path), "pci": pci_name,
            "driver": driver or None, "clock_mhz": cur,
            "max_clock_mhz": max_freq, "temp_c": temp_c}


def parse_intel_gpu_top_json(text: str) -> dict[str, Any]:
    """Parse one ``intel_gpu_top -J -c 1`` sample."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return {}
    engines: list[float] = []
    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "busy" and isinstance(value, (int, float)):
                    engines.append(float(value))
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
    walk(data)
    if not engines:
        return {}
    return {"util_pct": round(sum(engines) / len(engines), 1)}


class IntelAdapter:
    """GPUCollector for Intel adapters."""

    vendor = "intel"

    def __init__(self, clock=time.monotonic, cache_seconds: float = CACHE_SECONDS,
                 enable_gpu_top: bool | None = None):
        self._clock = clock
        self._cache_seconds = cache_seconds
        self._lock = threading.Lock()
        self._cached: list[GpuSample] | None = None
        self._cached_at = 0.0
        self._identity: list[dict[str, Any]] | None = None
        self._identity_at = 0.0
        if enable_gpu_top is None:
            enable_gpu_top = os.environ.get("HFM_ENABLE_INTEL_GPU_TOP", "") == "1"
        self.enable_gpu_top = enable_gpu_top
        self._util_cache: dict[str, Any] = {}
        self._util_at = 0.0

    # -- Linux ----------------------------------------------------------
    def _cards(self) -> list[dict[str, Any]]:
        if sys.platform != "linux":
            return []
        cards: list[dict[str, Any]] = []
        card_re = re.compile(r"card\d+")
        for card_path in sorted(glob.glob(DRM_GLOB)):
            # /sys/class/drm also contains connector dirs (card0-DP-1, card0-HDMI-A-1).
            if not card_re.fullmatch(os.path.basename(card_path)):
                continue
            info = read_sysfs_card(card_path)
            if info:
                cards.append(info)
        return cards

    def _gpu_top_util(self) -> float | None:
        if not self.enable_gpu_top:
            return None
        now = self._clock()
        if now - self._util_at < 1.0:
            return self._util_cache.get("util_pct")
        path = tool_path("intel_gpu_top")
        if not path:
            return None
        rc, out, _err = run_tool([path, "-J", "-s", "100", "-c", "1"], timeout=3.0)
        parsed = parse_intel_gpu_top_json(out) if rc == 0 else {}
        with self._lock:
            self._util_cache = parsed
            self._util_at = now
        return parsed.get("util_pct")

    # -- Windows --------------------------------------------------------
    def _windows_identity(self) -> list[dict[str, Any]]:
        now = self._clock()
        with self._lock:
            if self._identity is not None and now - self._identity_at < IDENTITY_SECONDS:
                return self._identity
            script = ("Get-CimInstance Win32_VideoController | "
                      "Select-Object -Property Name,AdapterRAM,DriverVersion | "
                      "ConvertTo-Json -Compress")
            rc, out, err = run_tool(["powershell", "-NoProfile", "-NonInteractive",
                                     "-Command", script], timeout=6.0)
            rows: list[dict[str, Any]] = []
            if rc == 0 and out.strip():
                try:
                    data = json.loads(out)
                except ValueError:
                    data = []
                if isinstance(data, dict):
                    data = [data]
                for item in data if isinstance(data, list) else []:
                    name = str(item.get("Name") or "")
                    if "intel" not in name.lower():
                        continue
                    ram = parse_number(item.get("AdapterRAM"))
                    rows.append({
                        "name": name,
                        "mem_total_mib": (None if ram is None
                                          else round(ram / (1024 * 1024), 1)),
                        "driver": item.get("DriverVersion"),
                        "capped": bool(ram is not None and ram >= 4294967295 - 1024),
                    })
            self._identity = rows
            self._identity_at = now
            self._identity_note = None if rows else (err or "no Intel adapter reported")
            return rows

    # -- GPUCollector ---------------------------------------------------
    def available(self) -> bool:
        if sys.platform == "win32":
            return bool(self._windows_identity())
        cards = self._cards()
        return bool(cards) or bool(tool_path("intel_gpu_top"))

    def collect(self) -> list[GpuSample]:
        now = self._clock()
        with self._lock:
            if self._cached is not None and now - self._cached_at < self._cache_seconds:
                return self._cached

        if sys.platform == "win32":
            rows = self._windows_identity()
            if not rows:
                note = getattr(self, "_identity_note", None) or \
                    "Intel adapter identity unavailable"
                return [GpuSample(index=0, name="Intel GPU", vendor=self.vendor,
                                  available=False,
                                  reason=f"{note}; utilization and VRAM are not "
                                         f"collected on Windows")]
            samples = [GpuSample(index=i, name=row["name"], vendor=self.vendor,
                                 mem_total_mib=row["mem_total_mib"], available=True,
                                 reason=("AdapterRAM is a 32-bit field capped near "
                                         "4 GiB") if row["capped"] else None)
                       for i, row in enumerate(rows)]
            with self._lock:
                self._cached, self._cached_at = samples, now
            return samples

        cards = self._cards()
        if not cards:
            reason = "no i915 card found"
            if not tool_path("intel_gpu_top"):
                reason += " and intel_gpu_top is not installed"
            return [GpuSample(index=0, name="Intel GPU", vendor=self.vendor,
                              available=False, reason=reason)]
        util = self._gpu_top_util()
        samples = [GpuSample(index=i, name=f"Intel Graphics ({card['driver'] or 'i915'})",
                             vendor=self.vendor, util_pct=util,
                             mem_used_mib=None, mem_total_mib=None,
                             temp_c=card["temp_c"], clock_mhz=card["clock_mhz"],
                             available=True,
                             reason=None if util is not None else
                             "utilization needs intel_gpu_top (perf permissions)")
                   for i, card in enumerate(cards)]
        with self._lock:
            self._cached, self._cached_at = samples, now
        return samples

    def kill_process(self, pid: int, gpu_index: int | None = None) -> tuple[bool, str]:
        return terminate_pid(pid)


__all__ = ["IntelAdapter", "parse_intel_gpu_top_json", "read_sysfs_card"]
