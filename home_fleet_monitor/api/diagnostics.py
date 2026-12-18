"""Diagnostics API: deterministic checks and a local report."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from ..utils import json_object


def _error(message: str, status: int = 503):
    return jsonify({"ok": False, "message": message}), status


def create_blueprint(state) -> Blueprint:
    bp = Blueprint("hfm_diagnostics", __name__, url_prefix="/api/v2")

    @bp.get("/diagnostics/checks")
    def diagnostics_checks():
        service = state.diagnostics
        if service is None:
            return _error("diagnostics are disabled in this mode")
        try:
            checks = service.checks()
        except Exception as exc:
            return _error(f"checks failed: {type(exc).__name__}", 500)
        return jsonify({"ok": True, "checks": checks})

    @bp.post("/diagnostics/report")
    def diagnostics_report():
        service = state.diagnostics
        if service is None:
            return _error("diagnostics are disabled in this mode")
        payload = json_object(request.get_json(silent=True))
        include_history = bool(payload.get("include_history"))
        try:
            report = service.report({"include_history": include_history})
        except Exception as exc:
            return _error(f"report failed: {type(exc).__name__}", 500)
        return jsonify({"ok": True, "report": report})

    return bp
