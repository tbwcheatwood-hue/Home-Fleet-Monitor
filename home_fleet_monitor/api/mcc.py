"""Model Control Center API: live VRAM cards, fit checks and the fit strip."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from ..utils import json_object


def _error(message: str, status: int = 503):
    return jsonify({"ok": False, "message": message}), status


def create_blueprint(state) -> Blueprint:
    bp = Blueprint("hfm_mcc", __name__, url_prefix="/api/v2")

    @bp.get("/mcc/cards")
    def mcc_cards():
        manager = state.mcc
        if manager is None:
            return _error("model control is disabled in this mode")
        try:
            cards = manager.cards()
        except Exception as exc:
            return _error(f"cards failed: {type(exc).__name__}", 500)
        return jsonify({"ok": True, "cards": cards})

    @bp.get("/mcc/fit/strip")
    def mcc_fit_strip():
        manager = state.mcc
        if manager is None:
            return _error("model control is disabled in this mode")
        try:
            strip = manager.strip()
        except Exception as exc:
            return _error(f"fit strip failed: {type(exc).__name__}", 500)
        return jsonify(strip)

    @bp.post("/mcc/fit")
    def mcc_fit():
        manager = state.mcc
        if manager is None:
            return _error("model control is disabled in this mode")
        payload = json_object(request.get_json(silent=True))
        try:
            result = manager.evaluate(payload)
        except ValueError as exc:
            return _error(str(exc), 400)
        except Exception as exc:
            return _error(f"fit check failed: {type(exc).__name__}", 500)
        return jsonify(result)

    return bp
