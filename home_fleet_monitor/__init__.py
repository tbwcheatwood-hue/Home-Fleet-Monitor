"""Home Fleet Monitor — local-only system, GPU and fleet dashboard.

This package is the only implementation. Nothing external is used: no cloud
service, no external API, no telemetry upload, no authentication layer.

Entry points:

* ``home_fleet_monitor.main:create_app`` — hub (cockpit UI + full API) or
  ``mode="agent"`` (collectors + minimal telemetry routes only).
* ``home_fleet_monitor.main:main`` — CLI for ``home-fleet-monitor`` /
  ``home-fleet-agent``.
"""

from __future__ import annotations

__version__ = "4.0.0"
APP_NAME = "Home Fleet Monitor"

__all__ = ["APP_NAME", "__version__"]
