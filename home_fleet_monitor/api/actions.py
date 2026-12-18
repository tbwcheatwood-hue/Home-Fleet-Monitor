"""Explicit local actions the cockpit can trigger.

Only two things live here: a model load on an explicitly named backend, and the
backend list. Both are local-first: the endpoint must be loopback or a private
LAN address, and nothing is guessed.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

from flask import Blueprint, jsonify, request

from ..utils import json_object

BACKEND_NAMES = ("ollama", "lmstudio", "llamacpp", "vllm")
_LOOPBACK = {"localhost", "127.0.0.1", "::1", ""}


def _load_backends() -> dict[str, type]:
    out: dict[str, type] = {}
    try:
        from ..mcc.backends.ollama import OllamaBackend
        out["ollama"] = OllamaBackend
    except Exception:  # noqa: BLE001
        pass
    try:
        from ..mcc.backends.lmstudio import LMStudioBackend
        out["lmstudio"] = LMStudioBackend
    except Exception:  # noqa: BLE001
        pass
    try:
        from ..mcc.backends.llamacpp import LlamaCppBackend
        out["llamacpp"] = LlamaCppBackend
    except Exception:  # noqa: BLE001
        pass
    try:
        from ..mcc.backends.vllm import VllmBackend
        out["vllm"] = VllmBackend
    except Exception:  # noqa: BLE001
        pass
    return out


def endpoint_is_local(endpoint: str) -> bool:
    """True for loopback and RFC1918 / link-local addresses only."""
    host = (urlparse(endpoint).hostname or "").strip()
    if host in _LOOPBACK:
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        # Hostnames are allowed only when they look like a local name.
        return host.endswith((".local", ".lan", ".home"))
    return bool(addr.is_private or addr.is_loopback or addr.is_link_local)


def create_blueprint(state) -> Blueprint:
    bp = Blueprint("hfm_actions", __name__, url_prefix="/api/v2")

    @bp.get("/mcc/backends")
    def mcc_backends():
        backends = _load_backends()
        return jsonify({"ok": True,
                        "backends": [{"name": name, "available": True}
                                     for name in BACKEND_NAMES if name in backends]})

    @bp.post("/mcc/load")
    def mcc_load():
        if state.mcc is None:
            return jsonify({"ok": False,
                            "message": "model control is disabled in this mode"}), 503
        payload = json_object(request.get_json(silent=True))
        model = str(payload.get("model") or "").strip()
        if not model or len(model) > 200:
            return jsonify({"ok": False, "message": "model is required"}), 400
        backend_name = str(payload.get("backend") or "ollama").strip().lower()
        backends = _load_backends()
        if backend_name not in backends:
            return jsonify({"ok": False,
                            "message": f"unknown backend '{backend_name}'"}), 400
        endpoint = str(payload.get("endpoint") or "").strip()
        if not endpoint:
            return jsonify({"ok": False,
                            "message": "an explicit local endpoint is required"}), 400
        if not endpoint_is_local(endpoint):
            return jsonify({"ok": False,
                            "message": "only localhost or private-LAN endpoints are allowed"}), 400
        adapter = backends[backend_name]()
        try:
            result = adapter.load(endpoint, model)
        except Exception as exc:  # noqa: BLE001 - report, never crash the request
            return jsonify({"ok": False, "message": f"{type(exc).__name__}: {exc}"}), 502
        ok = bool(result.get("ok"))
        return jsonify({
            "ok": ok,
            "message": result.get("error") or result.get("message")
                       or ("load requested" if ok else "load failed"),
            "backend": backend_name,
            "endpoint": endpoint,
            "node": payload.get("node") or "self",
            "model": model,
            "data": result,
        }), (200 if ok else 502)

    return bp
