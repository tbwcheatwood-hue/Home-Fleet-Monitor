# ruff: noqa: BLE001
"""Cached telemetry: one sampler thread, immutable payload, local only."""

from __future__ import annotations

import socket
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from flask import Blueprint, jsonify

from ..collectors.base import SystemSample
from ..collectors.gpu_manager import GPUManager
from ..config import APP_VERSION, Config


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _platform_collect() -> Callable[..., tuple[SystemSample, dict[str, Any]]]:
    if sys.platform == "win32":
        from ..collectors.system_windows import collect
        return collect
    from ..collectors.system_linux import collect
    return collect


class TelemetryService:
    """Samples system + GPUs on a background thread and caches one payload."""

    def __init__(self, config: Config, gpu_manager: GPUManager | None = None,
                 system_collect: Callable[..., Any] | None = None,
                 instance: dict[str, Any] | None = None,
                 model_provider: Callable[[], list[dict[str, Any]]] | None = None,
                 mode: str = "hub",
                 clock: Callable[[], float] = time.monotonic,
                 sleeper: Callable[[float], None] = time.sleep):
        self.config = config
        self.gpu_manager = gpu_manager or GPUManager()
        self.mode = mode
        self._system_collect = system_collect or _platform_collect()
        self._instance_extra = dict(instance or {})
        self._model_provider = model_provider
        self._clock = clock
        self._sleeper = sleeper

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._snapshot: dict[str, Any] | None = None
        self._counters: dict[str, Any] = {}
        self._samples = 0
        self._last_sample: float | None = None
        self._last_error: str | None = None

        #: Set by main.py so the history database can subscribe.
        self.history_feeder: Callable[[dict[str, Any]], None] | None = None

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None:
            return
        try:
            self.sample_once()  # prime psutil counters for real first rates
            self._counters = self._counters or {}
        except Exception as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
        self._thread = threading.Thread(target=self._loop, name="telemetry",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        while not self._stop.is_set():
            started = self._clock()
            try:
                self.sample_once()
                self._last_error = None
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
            delay = self.config.refresh_seconds - (self._clock() - started)
            self._stop.wait(max(0.05, delay))

    # -- sampling -------------------------------------------------------
    def sample_once(self) -> dict[str, Any]:
        previous = dict(self._counters or {})
        system: SystemSample
        system, counters = self._system_collect(previous)
        self._counters = counters or {}
        # Refresh every tick. ``gpus()`` alone only collects once per process.
        gpus = self.gpu_manager.refresh()
        models: list[dict[str, Any]] = []
        if self._model_provider is not None:
            try:
                models = list(self._model_provider() or [])
            except Exception:
                models = []
        payload = {
            "ok": True,
            "ts_utc": _utc_now(),
            "instance": self.instance(),
            "system": system.to_dict(),
            "gpus": [gpu.to_dict() for gpu in gpus],
            "models": models,
            "collectors": self.gpu_manager.collectors(),
        }
        with self._lock:
            self._snapshot = payload
            self._samples += 1
            self._last_sample = self._clock()
        feeder = self.history_feeder
        if feeder is not None:
            try:
                feeder(payload)
            except Exception as exc:  # history must never break telemetry
                self._last_error = f"history feeder: {type(exc).__name__}: {exc}"
        return payload

    def instance(self) -> dict[str, Any]:
        try:
            hostname = socket.gethostname()
        except OSError:
            hostname = "localhost"
        data = {"label": self.config.machine_label or hostname,
                "hostname": hostname,
                "os": sys.platform,
                "port": self.config.port,
                "version": APP_VERSION,
                "mode": self.mode}
        data.update(self._instance_extra)
        return data

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            payload = self._snapshot
        if payload is None:
            payload = self.sample_once()
        return payload

    def health(self) -> dict[str, Any]:
        if self._samples == 0:
            try:
                self.sample_once()
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
        with self._lock:
            samples = self._samples
            last = self._last_sample
        age = None if last is None else max(0.0, self._clock() - last)
        return {"ok": bool(samples), "mode": self.mode, "samples": samples,
                "last_sample_age_seconds": age, "last_error": self._last_error,
                "thread_alive": self.alive, "ts_utc": _utc_now()}

    # -- process control ------------------------------------------------
    def processes(self, gpu_index: int) -> list[dict[str, Any]] | None:
        return self.gpu_manager.processes(gpu_index)

    def kill(self, gpu_index: int, pid: int) -> tuple[bool, str]:
        return self.gpu_manager.kill(gpu_index, pid)


def create_blueprint(state: Any) -> Blueprint:
    """Mount the telemetry routes on the v4 app."""
    bp = Blueprint("telemetry_v2", __name__, url_prefix="/api/v2")

    def service() -> TelemetryService | None:
        return getattr(state, "telemetry", None)

    @bp.get("/telemetry")
    def telemetry():
        svc = service()
        if svc is None:
            return jsonify({"ok": False, "message": "telemetry service not running"}), 503
        response = jsonify(svc.snapshot())
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    @bp.get("/telemetry/gpus/<int:index>/processes")
    def gpu_processes(index: int):
        svc = service()
        if svc is None:
            return jsonify({"ok": False, "message": "telemetry service not running"}), 503
        processes = svc.processes(index)
        if processes is None:
            return jsonify({"ok": False, "message": f"GPU {index} not present"}), 404
        return jsonify({"ok": True, "gpu": index, "processes": processes})

    @bp.post("/telemetry/gpus/<int:index>/processes/<int:pid>/kill")
    def kill_process(index: int, pid: int):
        svc = service()
        if svc is None:
            return jsonify({"ok": False, "message": "telemetry service not running"}), 503
        ok, message = svc.kill(index, pid)
        return jsonify({"ok": ok, "message": message}), (200 if ok else 400)

    @bp.get("/health")
    def health():
        svc = service()
        if svc is None:
            return jsonify({"ok": False, "message": "telemetry service not running"}), 503
        info = svc.health()
        info["app_name"] = "Home Fleet Monitor"
        return jsonify(info), (200 if info["ok"] else 503)

    return bp


__all__ = ["TelemetryService", "create_blueprint"]
