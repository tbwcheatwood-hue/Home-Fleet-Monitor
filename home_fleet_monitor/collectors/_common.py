# ruff: noqa: BLE001, S112
"""Shared helpers for the v4 collectors: subprocess, parsing, psutil rates.

Broad ``except Exception`` blocks are deliberate: a vendor tool, psutil field
or permission failure must degrade to an honest ``None`` instead of stopping a
sample tick.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from typing import Any

import psutil

from .base import MIB, SystemSample, safe_float

#: Subprocess timeout for vendor tools. A hung driver must never stall a tick.
TOOL_TIMEOUT = 2.0


# ---------------------------------------------------------------------------
# subprocess
# ---------------------------------------------------------------------------
def run_tool(cmd: list[str], timeout: float = TOOL_TIMEOUT
             ) -> tuple[int | None, str, str]:
    """Run a local vendor tool. Returns ``(rc, stdout, error)``, never raises."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=timeout, check=False)
    except FileNotFoundError:
        return None, "", f"{cmd[0]} not found"
    except subprocess.TimeoutExpired:
        return None, "", f"{cmd[0]} timed out after {timeout:.1f}s"
    except OSError as exc:
        return None, "", f"{cmd[0]} failed: {exc}"
    err = (proc.stderr or "").strip()
    if proc.returncode != 0:
        return proc.returncode, proc.stdout or "", (err or f"exit {proc.returncode}")[:200]
    return 0, proc.stdout or "", ""


def tool_path(name: str) -> str | None:
    try:
        return shutil_which(name)
    except OSError:
        return None


def shutil_which(name: str) -> str | None:
    import shutil
    return shutil.which(name)


def terminate_pid(pid: int, timeout: float = 3.0) -> tuple[bool, str]:
    """Stop one process. Caller has already validated the PID."""
    if sys.platform == "win32":
        rc, _out, err = run_tool(["taskkill", "/PID", str(pid), "/F"], timeout=5.0)
        return (rc == 0), ("process terminated" if rc == 0 else err)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False, "process is not running"
    except PermissionError:
        return False, "permission denied (owner of that process is another user)"
    except OSError as exc:
        return False, f"kill failed: {exc}"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True, "process terminated"
        except PermissionError:
            break
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError as exc:
        return False, f"process did not exit and SIGKILL failed: {exc}"
    return True, "process terminated (forced)"


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------
def csv_fields(line: str) -> list[str]:
    return [field.strip() for field in (line or "").split(",")]


def parse_number(text: Any) -> float | None:
    """Vendor numbers, including NVIDIA's ``[N/A]`` and ``N/A``."""
    if text is None:
        return None
    cleaned = str(text).strip().strip("[]")
    if cleaned.lower() in ("n/a", "na", "none", "-", ""):
        return None
    cleaned = cleaned.replace("%", "").replace("MiB", "").replace("W", "").strip()
    return safe_float(cleaned)


def mib_from(value: Any, unit: str = "mib") -> float | None:
    from .base import to_mib
    return to_mib(value, unit)


def bytes_to_mib(value: Any) -> float | None:
    number = safe_float(value)
    return None if number is None else number / MIB


def pct(part: Any, total: Any) -> float | None:
    p, t = safe_float(part), safe_float(total)
    if p is None or not t:
        return None
    return round(100.0 * p / t, 1)


# ---------------------------------------------------------------------------
# psutil counter normalisation and rates
# ---------------------------------------------------------------------------
def _attr(obj: Any, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def net_counters_map(pernic: dict[str, Any] | None) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for name, counters in (pernic or {}).items():
        recv = safe_float(_attr(counters, "bytes_recv"))
        sent = safe_float(_attr(counters, "bytes_sent"))
        out[str(name)] = [int(recv or 0), int(sent or 0)]
    return out


def disk_counters_map(perdisk: dict[str, Any] | None) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for name, counters in (perdisk or {}).items():
        read = safe_float(_attr(counters, "read_bytes"))
        write = safe_float(_attr(counters, "write_bytes"))
        out[str(name)] = [int(read or 0), int(write or 0)]
    return out


def counter_rate(prev: Any, cur: Any, elapsed: float | None) -> float | None:
    """Bytes/second. ``None`` without a baseline; 0.0 on a counter reset."""
    if elapsed is None or elapsed <= 0:
        return None
    before, after = safe_float(prev), safe_float(cur)
    if before is None or after is None:
        return None
    if after < before:
        return 0.0
    return (after - before) / elapsed


def is_loopback_name(name: str) -> bool:
    low = (name or "").strip().lower()
    return low == "lo" or low.startswith("loopback") or low == "lo0"


def classify_disk(fstype: str | None, opts: str | None) -> str:
    opts_low = (opts or "").lower()
    fstype_low = (fstype or "").lower()
    if "removable" in opts_low or "cdrom" in fstype_low or "iso9660" in fstype_low:
        return "removable"
    if fstype_low in ("squashfs", "tmpfs", "devtmpfs", "snap"):
        return "virtual"
    return "fixed"


# ---------------------------------------------------------------------------
# shared psutil system collector
# ---------------------------------------------------------------------------
class PsutilSystemCollector:
    """OS-agnostic psutil sampling; ``os_kind`` selects platform details."""

    os_kind = "generic"

    def __init__(self, psutil_module: Any = None, clock=time.monotonic):
        self.psutil = psutil_module if psutil_module is not None else psutil
        self._clock = clock

    # -- platform hooks -------------------------------------------------
    def os_name(self) -> str:
        return {"linux": "Linux", "win32": "Windows", "darwin": "macOS"}.get(
            self.os_kind, self.os_kind or "Unknown")

    def os_version(self) -> str:
        import platform
        if self.os_kind == "win32":
            try:
                ver = platform.win32_ver()
                return " ".join(part for part in ver[:2] if part) or platform.release()
            except Exception:
                return platform.release()
        if self.os_kind == "linux":
            try:
                info: dict[str, str] = {}
                with open("/etc/os-release", "r", encoding="utf-8") as fh:
                    for line in fh:
                        if "=" in line:
                            key, value = line.rstrip().split("=", 1)
                            info[key] = value.strip('"')
                return info.get("PRETTY_NAME") or info.get("NAME") or platform.release()
            except OSError:
                return platform.release()
        return platform.release()

    def arch(self) -> str:
        import platform
        return platform.machine()

    def hostname(self) -> str:
        try:
            return os.uname().nodename  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass
        try:
            import socket
            return socket.gethostname()
        except OSError:
            return os.environ.get("COMPUTERNAME", "") or "localhost"

    def load_1(self) -> float | None:
        if not hasattr(os, "getloadavg"):
            return None
        try:
            return round(float(os.getloadavg()[0]), 2)
        except (OSError, ValueError):
            return None

    # -- sampling -------------------------------------------------------
    def collect(self, previous: dict[str, Any] | None = None
                ) -> tuple[SystemSample, dict[str, Any]]:
        previous = previous or {}
        sample = SystemSample(os_name=self.os_name(),
                              os_version=self.os_version(),
                              arch=self.arch(),
                              hostname=self._hostname_safe(),
                              load_1=self.load_1())
        errors: list[str] = []

        def note(area: str, exc: Exception) -> None:
            errors.append(f"{area}: {type(exc).__name__}: {exc}")

        try:
            sample.cpu_pct = safe_float(self.psutil.cpu_percent(interval=None))
            sample.cpu_cores = int(self.psutil.cpu_count(logical=True) or 0) or None
        except Exception as exc:
            note("cpu", exc)
        try:
            freq = self.psutil.cpu_freq()
            if freq is not None:
                sample.cpu_clock_mhz = safe_float(getattr(freq, "current", None))
        except Exception as exc:
            note("cpu_freq", exc)
        try:
            mem = self.psutil.virtual_memory()
            total = safe_float(getattr(mem, "total", None))
            used = safe_float(getattr(mem, "used", None))
            sample.ram_pct = safe_float(getattr(mem, "percent", None))
            sample.ram_total_mib = None if total is None else round(total / MIB, 1)
            sample.ram_used_mib = None if used is None else round(used / MIB, 1)
        except Exception as exc:
            note("memory", exc)
        try:
            swap = self.psutil.swap_memory()
            sample.swap_pct = safe_float(getattr(swap, "percent", None))
        except Exception as exc:
            note("swap", exc)
        try:
            boot = safe_float(self.psutil.boot_time())
            if boot:
                sample.uptime_s = max(0.0, time.time() - boot)
        except Exception as exc:
            note("boot_time", exc)

        now = self._clock()
        prev_ts = safe_float(previous.get("ts"))
        elapsed = None if prev_ts is None else max(0.0, now - prev_ts)

        try:
            net = net_counters_map(self.psutil.net_io_counters(pernic=True))
        except Exception as exc:
            note("net", exc)
            net = dict(previous.get("net") or {})
        prev_net = previous.get("net") or {}
        down_total = up_total = 0.0
        for name, (recv, sent) in net.items():
            before = prev_net.get(name) or [None, None]
            down = counter_rate(before[0], recv, elapsed)
            up = counter_rate(before[1], sent, elapsed)
            loop = is_loopback_name(name)
            sample.nics.append({"name": name,
                                "down_bps": down,
                                "up_bps": up,
                                "is_loopback": loop})
            if not loop:
                down_total += down or 0.0
                up_total += up or 0.0
        sample.net_down_bps = round(down_total, 1) if elapsed else None
        sample.net_up_bps = round(up_total, 1) if elapsed else None

        try:
            disk_io = disk_counters_map(self.psutil.disk_io_counters(perdisk=True))
        except Exception as exc:
            note("disk_io", exc)
            disk_io = dict(previous.get("disk") or {})
        prev_disk = previous.get("disk") or {}
        read_total = write_total = 0.0
        for name, (read, write) in disk_io.items():
            before = prev_disk.get(name) or [None, None]
            read_total += counter_rate(before[0], read, elapsed) or 0.0
            write_total += counter_rate(before[1], write, elapsed) or 0.0
        sample.disk_read_bps = round(read_total, 1) if elapsed else None
        sample.disk_write_bps = round(write_total, 1) if elapsed else None

        try:
            for part in self.psutil.disk_partitions(all=False):
                mount = getattr(part, "mountpoint", "") or ""
                try:
                    usage = self.psutil.disk_usage(mount)
                except Exception:
                    continue
                total = safe_float(getattr(usage, "total", None))
                used = safe_float(getattr(usage, "used", None))
                sample.disks.append({
                    "device": getattr(part, "device", "") or mount,
                    "mountpoint": mount,
                    "total_mib": None if total is None else round(total / MIB, 1),
                    "used_mib": None if used is None else round(used / MIB, 1),
                    "pct": pct(used, total),
                    "kind": classify_disk(getattr(part, "fstype", None),
                                          getattr(part, "opts", None)),
                })
        except Exception as exc:
            note("disks", exc)

        sample.errors = errors
        counters = {"ts": now, "net": net, "disk": disk_io}
        return sample, counters

    def _hostname_safe(self) -> str:
        try:
            return self.hostname() or "localhost"
        except Exception:
            return "localhost"
