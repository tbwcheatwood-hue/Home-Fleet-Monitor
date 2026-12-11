"""Local, deterministic analysis of diagnostic checks.

No model, no network, no external service: the same input always produces the
same explanation. It is a plain-language summary of facts the collectors
already measured.
"""

from __future__ import annotations

from typing import Any

from .checks import worst_severity

MAX_BULLETS = 8


def _count(checks: list[dict[str, Any]], severity: str) -> int:
    return sum(1 for c in checks if c.get("severity") == severity)


def summarize(checks: list[dict[str, Any]] | None = None,
              history: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return ``{"headline", "bullets", "severity", "counts"}``."""
    checks = [c for c in (checks or []) if isinstance(c, dict)]
    severity = worst_severity(checks)
    counts = {name: _count(checks, name)
              for name in ("crit", "warn", "ok", "unknown")}

    if severity == "crit":
        headline = "Action needed: a critical condition is present."
    elif severity == "warn":
        headline = "Watch this: a warning condition is present."
    elif severity == "unknown":
        headline = "Not enough data yet to judge the machine."
    else:
        headline = "All measured systems look normal."

    ordered = sorted(
        checks,
        key=lambda c: {"crit": 0, "warn": 1, "unknown": 2, "ok": 3}.get(
            str(c.get("severity")), 4))
    bullets: list[str] = []
    for check in ordered[:MAX_BULLETS]:
        if check.get("severity") == "ok":
            continue
        text = f"{check.get('title', 'check')}: {check.get('detail', '')}".strip()
        if check.get("hint"):
            text = f"{text} — {check['hint']}"
        bullets.append(text)

    if history:
        cpu = (history.get("cpu_pct") or {}) if isinstance(history, dict) else {}
        gpu_temp = (history.get("gpu_temp_c") or {})
        if isinstance(cpu, dict) and cpu.get("avg") is not None:
            bullets.append(
                f"Last hour CPU averaged {cpu['avg']:.0f} % "
                f"(peak {cpu.get('max', 0):.0f} %).")
        if isinstance(gpu_temp, dict) and gpu_temp.get("max") is not None:
            bullets.append(
                f"Last hour GPU temperature peaked at {gpu_temp['max']:.0f} °C.")

    if not bullets:
        bullets.append("No warning or critical checks were triggered.")

    return {
        "headline": headline,
        "bullets": bullets[:MAX_BULLETS + 2],
        "severity": severity,
        "counts": counts,
    }
