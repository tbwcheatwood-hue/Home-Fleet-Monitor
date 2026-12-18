"""Home Fleet Monitor v4 — application factory and CLI.

``create_app(mode="hub")`` builds the full cockpit (UI + telemetry + nodes +
history + MCC + diagnostics + AI Lab). ``create_app(mode="agent")`` builds the
headless node: collectors and the minimal telemetry/node routes only, with no
UI, no MCC, no history writes and no AI Lab.

Everything is local. There is no authentication layer on purpose: the server
binds to 127.0.0.1 unless the operator explicitly asks for a LAN bind.
"""

from __future__ import annotations

import argparse
import atexit
import logging
import socket
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request

from . import APP_NAME, __version__
from .api import actions as actions_api
from .api import ai_lab as ai_lab_api
from .api import diagnostics as diagnostics_api
from .api import fleet as fleet_api
from .api import history as history_api
from .api import mcc as mcc_api
from .api import telemetry as telemetry_api
from .api import topology as topology_api
from .collectors.gpu_manager import GPUManager
from .config import HISTORY_RANGES, THEMES, Config, load_config, save_config
from .state import AppState
from .utils import json_object, utc_now_iso

_WEB_DIR = Path(__file__).resolve().parent / "web"
_LOG = logging.getLogger("home_fleet_monitor")


def _instance_info(config: Config, mode: str, port: int) -> dict[str, Any]:
    label = config.machine_label or socket.gethostname()
    return {
        "label": label,
        "hostname": socket.gethostname(),
        "os": sys.platform,
        "port": port or config.port,
        "version": __version__,
        "mode": mode,
        "app_name": APP_NAME,
    }


def _start_history_feeder(state: AppState, stop: threading.Event) -> threading.Thread:
    """Feed the history store once per second (its flush expects 1 s feeds)."""

    def loop() -> None:
        while not stop.is_set():
            try:
                if state.history is not None and state.telemetry is not None:
                    payload = state.telemetry.snapshot()
                    if payload:
                        state.history.feed(payload)
            except Exception as exc:  # noqa: BLE001 - a bad sample must not kill the store
                _LOG.warning("history feed failed: %s", exc)
            stop.wait(1.0)

    thread = threading.Thread(target=loop, name="hfm-history", daemon=True)
    thread.start()
    return thread


def _start_pruner(state: AppState, stop: threading.Event) -> threading.Thread:
    def loop() -> None:
        while not stop.is_set():
            try:
                if state.history is not None:
                    state.history.prune()
            except Exception as exc:  # noqa: BLE001
                _LOG.warning("history prune failed: %s", exc)
            stop.wait(3600.0)

    thread = threading.Thread(target=loop, name="hfm-prune", daemon=True)
    thread.start()
    return thread


def create_app(mode: str = "hub", config: Config | None = None,
               start_threads: bool = True, self_port: int | None = None,
               machine_label: str | None = None) -> Flask:
    """Build the v4 Flask app. ``start_threads=False`` is for tests."""
    if mode not in ("hub", "agent"):
        raise ValueError("mode must be 'hub' or 'agent'")
    cfg = (config or load_config()).clamp()
    if machine_label:
        cfg.machine_label = machine_label
    port = self_port or cfg.port

    app = Flask(APP_NAME, static_folder=str(_WEB_DIR / "static"),
                template_folder=str(_WEB_DIR / "templates"))
    app.config["JSON_SORT_KEYS"] = False
    app.config["HFM_MODE"] = mode
    # The cockpit ships unversioned ES modules; revalidate them on every load so
    # a code change is never served stale from a browser cache.
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

    state = AppState(config=cfg, mode=mode)
    info = _instance_info(cfg, mode, port)

    # ---------------- services (all local) ----------------
    gpu_manager = GPUManager()
    discovery = None
    try:
        from .fleet.discovery import FleetRegistry
        discovery = FleetRegistry(cfg)
    except Exception as exc:  # noqa: BLE001 - a broken registry degrades to local-only
        _LOG.warning("fleet registry unavailable: %s", exc)
    state.discovery = discovery

    def model_provider() -> list[dict[str, Any]]:
        """Models visible on this machine (cached local probe).

        The registry must not feed itself: telemetry publishes these rows, and
        the AI Lab registry merges them with peer snapshots.
        """
        try:
            from .ai_lab.chat_proxy import probe_local_models
            return probe_local_models()
        except Exception:  # noqa: BLE001
            return []

    telemetry = telemetry_api.TelemetryService(
        cfg, gpu_manager=gpu_manager, instance=info,
        model_provider=model_provider, mode=mode)
    state.telemetry = telemetry
    if discovery is not None:
        # Let the registry publish this node's live snapshot to peers and to
        # the MCC / diagnostics services without a second sampling loop.
        discovery.local_snapshot = telemetry.snapshot

    if mode == "hub":
        if cfg.history_enabled:
            try:
                from .storage.history_db import HistoryDB
                state.history = HistoryDB(cfg.history_db_path,
                                          retention_days=cfg.retention_days)
            except Exception as exc:  # noqa: BLE001
                _LOG.warning("history store unavailable: %s", exc)
        try:
            from .mcc.manager import MccManager
            state.mcc = MccManager(
                nodes_provider=(lambda: state.discovery.nodes()) if state.discovery else (lambda: []),
                history=state.history)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("MCC unavailable: %s", exc)
        try:
            from .diagnostics.checks import DiagnosticsService
            state.diagnostics = DiagnosticsService(
                lambda: state.telemetry.snapshot() if state.telemetry else None,
                (lambda: state.discovery.nodes()) if state.discovery else (lambda: []),
                history=state.history)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("diagnostics unavailable: %s", exc)
        try:
            from .ai_lab.chat_proxy import AiLabService
            state.ai_lab = AiLabService(
                (lambda: state.discovery.nodes()) if state.discovery else (lambda: []))
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("AI Lab unavailable: %s", exc)
        try:
            from .topology.service import TopologyService
            state.topology = TopologyService(
                cfg.topology_db_path,
                nodes_provider=(lambda: state.discovery.nodes()) if state.discovery else (lambda: []),
                checks_provider=(lambda: state.diagnostics.checks()) if state.diagnostics else (lambda: []),
            )
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("topology map unavailable: %s", exc)

    # ---------------- routes ----------------
    @app.get("/")
    def index():
        if mode == "agent":
            return jsonify({"ok": True, "app": APP_NAME, "mode": mode,
                            "version": __version__, "ts_utc": utc_now_iso()})
        resp = app.make_response(render_template(
            "cockpit.html",
            machine_label=cfg.machine_label or socket.gethostname(),
            app_version=__version__,
            refresh_ms=int(round(cfg.refresh_seconds * 1000)),
            history_len=90,
            theme=cfg.theme,
            alerts_enabled=cfg.alerts_enabled,
            mode=mode,
        ))
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp

    @app.get("/healthz")
    def healthz():
        telem = state.telemetry
        nodes = []
        if state.discovery is not None:
            try:
                nodes = state.discovery.nodes()
            except Exception:  # noqa: BLE001
                nodes = []
        info_out = {
            "ok": bool(telem and telem.alive),
            "app_name": APP_NAME,
            "version": __version__,
            "mode": mode,
            "uptime_s": round(state.uptime_s(), 1),
            "telemetry_alive": bool(telem and telem.alive),
            "nodes_online": sum(1 for n in nodes if n.get("online")),
            "history": bool(state.history),
            "ts_utc": utc_now_iso(),
        }
        return jsonify(info_out), (200 if info_out["ok"] else 503)

    @app.get("/api/v2/config")
    def config_view():
        data = cfg.to_dict()
        data["history_ranges"] = dict(HISTORY_RANGES)
        data["themes"] = list(THEMES)
        data["mode"] = mode
        return jsonify({"ok": True, "config": data})

    @app.post("/api/v2/config")
    def config_update():
        payload = json_object(request.get_json(silent=True))
        changed: dict[str, Any] = {}
        if "theme" in payload:
            theme = str(payload.get("theme") or "")
            if theme not in THEMES:
                return jsonify({"ok": False,
                                "message": f"unknown theme '{theme}'"}), 400
            cfg.theme = theme
            changed["theme"] = theme
        if "retention_days" in payload:
            try:
                days = int(payload["retention_days"])
            except (TypeError, ValueError):
                return jsonify({"ok": False, "message": "retention_days must be 7..30"}), 400
            if not 7 <= days <= 30:
                return jsonify({"ok": False, "message": "retention_days must be 7..30"}), 400
            cfg.retention_days = days
            if state.history is not None:
                state.history.retention_days = days
            changed["retention_days"] = days
        if "alerts_enabled" in payload:
            cfg.alerts_enabled = bool(payload["alerts_enabled"])
            changed["alerts_enabled"] = cfg.alerts_enabled
        if changed:
            save_config(cfg)
        return jsonify({"ok": True, "changed": changed})

    for module in (telemetry_api, fleet_api, history_api, mcc_api,
                   diagnostics_api, ai_lab_api, actions_api, topology_api):
        try:
            app.register_blueprint(module.create_blueprint(state))
        except Exception as exc:  # noqa: BLE001 - one broken feature must not sink the hub
            _LOG.warning("blueprint %s failed to register: %s", module.__name__, exc)

    # ---------------- lifecycle ----------------
    stop = threading.Event()
    state.extra["stop"] = stop

    if start_threads:
        telemetry.start()
        if state.discovery is not None:
            try:
                state.discovery.start()
            except Exception:  # noqa: BLE001
                pass
        if state.history is not None:
            _start_history_feeder(state, stop)
            _start_pruner(state, stop)
        if state.topology is not None:
            try:
                state.topology.start(stop)
            except Exception:  # noqa: BLE001
                pass

    def _shutdown() -> None:
        stop.set()
        for service in (state.telemetry, state.discovery, state.history, state.topology):
            stopper = getattr(service, "stop", None) or getattr(service, "close", None)
            if callable(stopper):
                try:
                    stopper()
                except Exception:  # noqa: BLE001
                    pass

    if start_threads:
        atexit.register(_shutdown)
    app.extensions["hfm_state"] = state
    return app


# ---------------------------------------------------------------- CLI
def pick_free_port(host: str, start: int, tries: int = 20) -> int:
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    return start


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="home-fleet-monitor",
        description=f"{APP_NAME} v{__version__} (local system, GPU and fleet dashboard)")
    parser.add_argument("--host", default=None,
                        help="bind address (default 127.0.0.1; 0.0.0.0 for LAN)")
    parser.add_argument("--port", type=int, default=None,
                        help="dashboard port (default 5000, first free port if busy)")
    parser.add_argument("--name", default=None,
                        help="friendly machine label shown in the fleet")
    parser.add_argument("--agent", action="store_true",
                        help="headless secondary node: collectors + telemetry routes only")
    parser.add_argument("--no-browser", action="store_true",
                        help="do not open the cockpit in a browser")
    parser.add_argument("--data-dir", default=None,
                        help="override the local data directory (history, settings)")
    parser.add_argument("--retention-days", type=int, default=None,
                        help="history retention in days (7..30, default 14)")
    parser.add_argument("--version", action="version",
                        version=f"{APP_NAME} {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    overrides: dict[str, Any] = {}
    if args.data_dir:
        overrides["data_dir"] = Path(args.data_dir).expanduser()
    if args.retention_days is not None:
        overrides["retention_days"] = args.retention_days
    cfg = load_config(**overrides) if overrides else load_config()
    if args.name:
        cfg.machine_label = args.name
    if args.host:
        cfg.host = args.host
    cfg.ensure_dirs()
    save_config(cfg)

    host = cfg.host or "127.0.0.1"
    port = args.port if args.port else cfg.port
    if not args.port:
        port = pick_free_port(host, cfg.port or 5000)
    mode = "agent" if args.agent else "hub"

    app = create_app(mode=mode, config=cfg, self_port=port,
                     machine_label=cfg.machine_label or None)
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}/"
    print("=" * 66)
    print(f"  {APP_NAME} v{__version__} — {mode} mode")
    print(f"  Dashboard : {url}" if mode == "hub" else f"  Telemetry : {url}api/v2/telemetry")
    print(f"  Machine   : {cfg.machine_label or socket.gethostname()}")
    print(f"  Data      : {cfg.data_dir}")
    print("  Stop      : press Ctrl+C")
    print("=" * 66)

    if mode == "hub" and not args.no_browser:
        threading.Timer(1.5, webbrowser.open, [url]).start()

    try:
        app.run(host=host, port=port, threaded=True, debug=False, use_reloader=False)
    except KeyboardInterrupt:
        print("\nMonitor stopped.")
    except OSError as exc:
        print(f"\n[ERROR] could not bind {host}:{port}: {exc}")
        return 1
    finally:
        state = app.extensions.get("hfm_state")
        stop = getattr(state, "extra", {}).get("stop") if state else None
        if stop is not None:
            stop.set()
    return 0


def agent_main(argv: list[str] | None = None) -> int:
    """Console entry for secondary rigs (``home-fleet-agent``)."""
    args = list(sys.argv[1:] if argv is None else argv)
    return main(["--agent", *args])


if __name__ == "__main__":
    sys.exit(main())
