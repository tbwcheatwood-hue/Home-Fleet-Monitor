"""Linux system collector (psutil), normalised to the shared SystemSample."""

from __future__ import annotations

import time
from typing import Any

from ._common import PsutilSystemCollector
from .base import SystemSample


class LinuxSystemCollector(PsutilSystemCollector):
    os_kind = "linux"

    def load_1(self) -> float | None:
        try:
            return round(float(__import__("os").getloadavg()[0]), 2)
        except (OSError, ValueError, AttributeError):
            return None


def collect(previous: dict[str, Any] | None = None,
            psutil_module: Any = None,
            clock=time.monotonic) -> tuple[SystemSample, dict[str, Any]]:
    return LinuxSystemCollector(psutil_module=psutil_module, clock=clock).collect(previous)


def collect_system(previous: dict[str, Any] | None = None) -> tuple[SystemSample, dict[str, Any]]:
    return collect(previous)


def os_name() -> str:
    return "Linux"


__all__ = ["LinuxSystemCollector", "collect", "collect_system", "os_name"]
