"""Windows system collector (psutil), normalised to the shared SystemSample."""

from __future__ import annotations

import os
import time
from typing import Any

from ._common import PsutilSystemCollector
from .base import SystemSample


class WindowsSystemCollector(PsutilSystemCollector):
    os_kind = "win32"

    def load_1(self) -> float | None:
        # Windows has no load average; it is reported as unavailable.
        return None

    def hostname(self) -> str:
        return os.environ.get("COMPUTERNAME", "") or super().hostname()


def collect(previous: dict[str, Any] | None = None,
            psutil_module: Any = None,
            clock=time.monotonic) -> tuple[SystemSample, dict[str, Any]]:
    return WindowsSystemCollector(psutil_module=psutil_module, clock=clock).collect(previous)


def collect_system(previous: dict[str, Any] | None = None) -> tuple[SystemSample, dict[str, Any]]:
    return collect(previous)


def os_name() -> str:
    return "Windows"


__all__ = ["WindowsSystemCollector", "collect", "collect_system", "os_name"]
