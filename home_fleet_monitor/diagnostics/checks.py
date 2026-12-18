"""Deterministic hardware/system checks (no AI, no network).

Every check returns ``{"id", "severity", "title", "detail", "source"}`` where
severity is one of ``ok``, ``warn``, ``crit``, ``unknown``. Missing data is
``unknown``; a number is never invented.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

SEVERITIES = ("ok", "unknown", "warn", "crit")
_SEV_RANK = {name: index for index, name in enumerate(SEVERITIES)}

GPU_TEMP_WARN = 85.0
GPU_TEMP_CRIT = 90.0
VRAM_WARN = 85.0
VRAM_CRIT = 95.0
RAM_WARN = 80.0
RAM_CRIT = 90.0
CPU_WARN = 85.0
CPU_CRIT = 95.0
DISK_WARN = 80.0
DISK_CRIT = 90.0
NODE_STALE_S = 30.0
NODE_CRIT_S = 120.0
CLOCK_WARN_S = 60.0
CLOCK_CRIT_S = 300.0

_REMEDIATION = {
    "gpu_safe_temp": "Improve airflow, lower the power limit, or stop a heavy load.",
    "vram_pressure": "Unload an idle model or choose a smaller quantization.",
    "ram_pressure": "Close unused programs and check for a memory leak.",
    "cpu_pressure": "Find the busy process and stagger model loads.",
    "disk_pressure": "Free space: remove old models or lower history retention.",
    "node_offline": "Check the peer's power, network cable and monitor port.",
    "clock_skew": "Turn on NTP time sync on this machine.",
    "collector_unavailable": "Install the vendor tool (nvidia-smi, rocm-smi).",
    "no_telemetry": "Wait for the first sample or check the sampler thread.",
}


def _check(check_id: str, severity: str, title: str, detail: str,
           source: str) -> dict[str, str]:
    return {"id": check_id, "severity": severity, "title": title,
            "detail": detail, "source": source,
            "hint": _REMEDIATION.get(check_id, "")}


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(out) or math.isinf(out):
        return None
    return out


def _grade(value: float, warn: float, crit: float) -> str:
    if value >= crit:
        return "crit"
    if value >= warn:
        return "warn"
    return "ok"


def gpu_checks(gpus: list[dict[str, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for gpu in gpus:
        if not isinstance(gpu, dict):
            continue
        name = str(gpu.get("name") or f"GPU {gpu.get('index', 0)}")
        temp = _num(gpu.get("temp_c"))
        if temp is not None:
            severity = _grade(temp, GPU_TEMP_WARN, GPU_TEMP_CRIT)
            out.append(_check("gpu_safe_temp", severity, f"{name} temperature",
                              f"{temp:.0f} °C (warn {GPU_TEMP_WARN:.0f} °C, "
                              f"critical {GPU_TEMP_CRIT:.0f} °C)", "gpu"))
        used = _num(gpu.get("mem_used_mib"))
        total = _num(gpu.get("mem_total_mib"))
        if used is not None and total:
            pct = 100.0 * used / total
            severity = _grade(pct, VRAM_WARN, VRAM_CRIT)
            out.append(_check("vram_pressure", severity, f"{name} VRAM",
                              f"{used:.0f} / {total:.0f} MiB ({pct:.0f} %)",
                              "gpu"))
        if gpu.get("available") is False:
            out.append(_check(
                "collector_unavailable", "warn", f"{name} metrics unavailable",
                str(gpu.get("reason") or "the driver did not report metrics"),
                "gpu"))
    return out


def system_checks(system: dict[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    ram = _num(system.get("ram_pct"))
    if ram is not None:
        out.append(_check("ram_pressure", _grade(ram, RAM_WARN, RAM_CRIT),
                          "Memory pressure", f"{ram:.0f} % in use", "system"))
    cpu = _num(system.get("cpu_pct"))
    if cpu is not None:
        out.append(_check("cpu_pressure", _grade(cpu, CPU_WARN, CPU_CRIT),
                          "CPU pressure", f"{cpu:.0f} % busy", "system"))
    disks = system.get("disks")
    for disk in disks if isinstance(disks, list) else []:
        if not isinstance(disk, dict):
            continue
        pct = _num(disk.get("percent"))
        if pct is None:
            pct = _num(disk.get("used_pct"))
        if pct is None:
            pct = _num(disk.get("pct"))
        if pct is None:
            continue
        mount = str(disk.get("mountpoint") or disk.get("device") or "disk")
        out.append(_check("disk_pressure", _grade(pct, DISK_WARN, DISK_CRIT),
                          f"Disk {mount}", f"{pct:.0f} % used", "system"))
    return out


def node_checks(nodes: list[dict[str, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, dict):
            continue
        label = str(node.get("label") or node.get("id") or "node")
        online = node.get("online", True)
        stale = _num(node.get("last_seen_s"))
        if online is False or (stale is not None and stale > NODE_STALE_S):
            severity = "crit" if (stale or 0) > NODE_CRIT_S or online is False \
                else "warn"
            detail = (f"offline, last seen {stale:.0f} s ago" if stale is not None
                      else "offline")
            out.append(_check("node_offline", severity, f"{label} offline",
                              detail, "fleet"))
    return out


def collector_checks(payload: dict[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for entry in payload.get("collectors") or []:
        if not isinstance(entry, dict) or entry.get("available", True):
            continue
        vendor = str(entry.get("vendor") or "gpu")
        out.append(_check("collector_unavailable", "warn",
                          f"{vendor} collector unavailable",
                          str(entry.get("reason") or "vendor tool not found"),
                          "collector"))
    return out


def clock_check(ts_utc: Any, now: datetime | None = None) -> list[dict[str, str]]:
    if not isinstance(ts_utc, str) or not ts_utc:
        return []
    text = ts_utc.strip().replace("Z", "+00:00")
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return [_check("clock_skew", "unknown", "Sample timestamp",
                       f"unreadable timestamp {ts_utc!r}", "clock")]
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    skew = abs((current - stamp).total_seconds())
    if skew < CLOCK_WARN_S:
        return []
    return [_check("clock_skew", "crit" if skew >= CLOCK_CRIT_S else "warn",
                   "Clock skew", f"{skew:.0f} s between sample and local clock",
                   "clock")]


def run_checks(payload: dict[str, Any] | None,
               nodes: list[dict[str, Any]] | None = None,
               now: datetime | None = None) -> list[dict[str, str]]:
    """All deterministic checks for one telemetry payload."""
    if not isinstance(payload, dict):
        return [_check("no_telemetry", "unknown", "No telemetry yet",
                       "the collector has not produced a sample", "collector")]
    system = payload.get("system") if isinstance(payload.get("system"), dict) else {}
    gpus = payload.get("gpus") if isinstance(payload.get("gpus"), list) else []
    checks: list[dict[str, str]] = []
    checks.extend(gpu_checks(gpus))
    checks.extend(system_checks(system))
    checks.extend(collector_checks(payload))
    checks.extend(node_checks(nodes or []))
    checks.extend(clock_check(payload.get("ts_utc"), now=now))
    return checks


def worst_severity(checks: list[dict[str, Any]]) -> str:
    worst = "ok"
    for check in checks:
        severity = str(check.get("severity") or "unknown")
        if severity not in _SEV_RANK:
            severity = "unknown"
        if _SEV_RANK[severity] > _SEV_RANK[worst]:
            worst = severity
    return worst


class DiagnosticsService:
    """Wraps live providers so the API stays a thin shell."""

    def __init__(self, telemetry_provider: Callable[[], dict | None],
                 nodes_provider: Callable[[], list[dict]] | None = None,
                 history: Any = None) -> None:
        self._telemetry = telemetry_provider
        self._nodes = nodes_provider
        self.history = history

    def _payload(self) -> dict | None:
        try:
            payload = self._telemetry()
        except Exception:
            return None
        return payload if isinstance(payload, dict) else None

    def _node_list(self) -> list[dict]:
        if self._nodes is None:
            return []
        try:
            nodes = self._nodes() or []
        except Exception:
            return []
        return [n for n in nodes if isinstance(n, dict)]

    def checks(self) -> list[dict[str, str]]:
        return run_checks(self._payload(), self._node_list())

    def report(self, request: dict[str, Any] | None = None) -> dict[str, Any]:
        from .ai_analyzer import summarize

        request = request if isinstance(request, dict) else {}
        payload = self._payload()
        checks = run_checks(payload, self._node_list())
        history_stats = None
        if request.get("include_history") and self.history is not None:
            try:
                history_stats = self.history.query("1h", node="self")["stats"]
            except Exception:
                history_stats = None
        summary = summarize(checks, history_stats)
        generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "generated_at": generated_at,
            "severity": summary["severity"],
            "summary": summary,
            "checks": checks,
            "history": history_stats,
            "signal": {
                "gpus": len(payload.get("gpus") or []) if payload else 0,
                "nodes": len(self._node_list()),
                "has_telemetry": payload is not None,
            },
        }
