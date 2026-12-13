"""Runtime configuration for Home Fleet Monitor v4.

Everything is local: paths resolve inside the user's data directory, and every
knob has a safe default that works without a config file.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path
from typing import Any

APP_NAME = "Home Fleet Monitor"
APP_VERSION = "4.0.0"

#: History rollup buckets, in seconds.
FLUSH_SECONDS = 10
ROLLUP_SECONDS = 60
SAMPLE_SECONDS = 1

#: Retention window allowed by the UI (days).
MIN_RETENTION_DAYS = 7
MAX_RETENTION_DAYS = 30
DEFAULT_RETENTION_DAYS = 14

#: History windows exposed to the cockpit, in seconds.
HISTORY_RANGES: dict[str, int] = {
    "15m": 15 * 60,
    "1h": 60 * 60,
    "6h": 6 * 60 * 60,
    "24h": 24 * 60 * 60,
    "7d": 7 * 24 * 60 * 60,
}

THEMES = ("steel", "avionics", "carbon", "cic")
DEFAULT_THEME = "steel"

DATA_DIR_ENV = "HFM_DATA_DIR"


def default_data_dir() -> Path:
    """Local application data directory (no cloud, no roaming)."""
    override = os.environ.get(DATA_DIR_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "HomeFleetMonitor"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "HomeFleetMonitor"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "home-fleet-monitor"


@dataclasses.dataclass(slots=True)
class Config:
    """Resolved runtime configuration."""

    data_dir: Path = dataclasses.field(default_factory=default_data_dir)
    host: str = "127.0.0.1"
    port: int = 5000
    machine_label: str = ""
    refresh_seconds: float = 2.0
    retention_days: int = DEFAULT_RETENTION_DAYS
    theme: str = DEFAULT_THEME
    history_enabled: bool = True
    alerts_enabled: bool = True

    # ---- paths -------------------------------------------------------
    @property
    def history_db_path(self) -> Path:
        return self.data_dir / "history.sqlite3"

    @property
    def settings_path(self) -> Path:
        return self.data_dir / "settings.json"

    @property
    def fleet_path(self) -> Path:
        return self.data_dir / "fleet.json"

    @property
    def topology_db_path(self) -> Path:
        return self.data_dir / "topology.sqlite3"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)

    # ---- bounds ------------------------------------------------------
    def clamp(self) -> "Config":
        self.port = max(1, min(65535, int(self.port or 5000)))
        self.refresh_seconds = max(0.5, min(30.0, float(self.refresh_seconds)))
        self.retention_days = max(MIN_RETENTION_DAYS,
                                  min(MAX_RETENTION_DAYS, int(self.retention_days)))
        if self.theme not in THEMES:
            self.theme = DEFAULT_THEME
        return self

    def to_dict(self) -> dict[str, Any]:
        data = dataclasses.asdict(self)
        data["data_dir"] = str(self.data_dir)
        data["app_name"] = APP_NAME
        data["app_version"] = APP_VERSION
        data["history_ranges"] = dict(HISTORY_RANGES)
        data["themes"] = list(THEMES)
        return data


def load_config(path: str | os.PathLike[str] | None = None,
                **overrides: Any) -> Config:
    """Load ``settings.json`` (optional) and apply explicit overrides."""
    cfg = Config()
    target = Path(path) if path else cfg.settings_path
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for key, value in raw.items():
                if not hasattr(cfg, key) or value is None:
                    continue
                current = getattr(cfg, key)
                if isinstance(current, Path):
                    setattr(cfg, key, Path(str(value)).expanduser())
                elif isinstance(current, bool):
                    setattr(cfg, key, bool(value))
                elif isinstance(current, int) and not isinstance(current, bool):
                    setattr(cfg, key, int(value))
                elif isinstance(current, float):
                    setattr(cfg, key, float(value))
                else:
                    setattr(cfg, key, str(value))
    except (OSError, ValueError):
        pass
    for key, value in overrides.items():
        if value is not None and hasattr(cfg, key):
            setattr(cfg, key, value)
    return cfg.clamp()


def save_config(cfg: Config, path: str | os.PathLike[str] | None = None) -> bool:
    """Persist the user-editable subset. Best effort, never raises."""
    target = Path(path) if path else cfg.settings_path
    payload = {
        "host": cfg.host,
        "port": cfg.port,
        "machine_label": cfg.machine_label,
        "refresh_seconds": cfg.refresh_seconds,
        "retention_days": cfg.retention_days,
        "theme": cfg.theme,
        "history_enabled": cfg.history_enabled,
        "alerts_enabled": cfg.alerts_enabled,
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return True
    except OSError:
        return False
