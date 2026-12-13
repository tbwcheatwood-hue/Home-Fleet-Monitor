"""Application state container shared by every v4 blueprint.

``main.create_app`` builds one ``AppState`` and passes it to each
``api.*.create_blueprint(state)``. Blueprints only use the attributes below, so
waves can be developed and tested independently.

Frozen service surface (duck-typed, see docs/ARCHITECTURE_V4.md):

``config``      : home_fleet_monitor.config.Config
``telemetry``   : TelemetryService
                  .snapshot() -> dict          full /api/v2/telemetry payload
                  .processes(int) -> list | None
                  .kill(int, int) -> tuple[bool, str]
                  .start() / .stop() / .alive
``discovery``   : FleetRegistry
                  .nodes() -> list[dict]
                  .refresh() -> list[dict]
                  .start() / .stop()
``history``     : HistoryDB | None  (None in --agent mode)
``mcc``         : MccManager
                  .evaluate(request: dict) -> dict
                  .cards() -> list[dict]
``diagnostics`` : DiagnosticsService
                  .checks() -> list[dict]
                  .report(dict) -> dict
``ai_lab``      : AiLabService
                  .registry() -> dict
                  .chat(payload: dict) -> tuple[dict, int]
``topology``    : TopologyService | None
                  hub-only homelab map (canvas, racks, docs, optional MCP).
                  None in agent mode, which makes those routes answer 503.
                  It never writes fleet.json or the history database.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .config import Config


@dataclass
class AppState:
    """Everything a blueprint may need, injected once at startup."""

    config: Config
    mode: str = "hub"  # "hub" | "agent"
    telemetry: Any = None
    discovery: Any = None
    history: Any = None
    mcc: Any = None
    diagnostics: Any = None
    ai_lab: Any = None
    topology: Any = None
    started_at: float = field(default_factory=time.time)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def is_agent(self) -> bool:
        return self.mode == "agent"

    def uptime_s(self) -> float:
        return max(0.0, time.time() - self.started_at)
