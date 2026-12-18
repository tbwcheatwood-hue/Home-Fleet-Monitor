"""History API: slices, stats and retention control (local SQLite only)."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from ..config import HISTORY_RANGES, MAX_RETENTION_DAYS, MIN_RETENTION_DAYS
from ..utils import json_object


def _error(message: str, status: int = 503):
    return jsonify({"ok": False, "message": message}), status


def _config_payload(db) -> dict:
    return {
        "retention_days": db.retention_days,
        "ranges": list(HISTORY_RANGES),
        "min_retention_days": MIN_RETENTION_DAYS,
        "max_retention_days": MAX_RETENTION_DAYS,
    }


def create_blueprint(state) -> Blueprint:
    bp = Blueprint("hfm_history", __name__, url_prefix="/api/v2")

    @bp.get("/history")
    def history_slice():
        db = state.history
        if db is None:
            return _error("history is disabled in this mode")
        range_key = (request.args.get("range") or "15m").strip()
        node = (request.args.get("node") or "self").strip()[:64] or "self"
        if range_key not in HISTORY_RANGES:
            return _error(f"unknown range {range_key!r}; use one of "
                          f"{', '.join(HISTORY_RANGES)}", 400)
        try:
            result = db.query(range_key, node=node)
        except ValueError as exc:
            return _error(str(exc), 400)
        except Exception as exc:  # poisoned DB / disk error
            return _error(f"history query failed: {type(exc).__name__}", 500)
        return jsonify({"ok": True, **result})

    @bp.get("/history/config")
    def history_config():
        db = state.history
        if db is None:
            return _error("history is disabled in this mode")
        return jsonify({"ok": True, "config": _config_payload(db)})

    @bp.post("/history/config")
    def history_config_update():
        db = state.history
        if db is None:
            return _error("history is disabled in this mode")
        payload = json_object(request.get_json(silent=True))
        raw = payload.get("retention_days")
        try:
            days = int(raw)
        except (TypeError, ValueError):
            return _error("retention_days must be a whole number", 400)
        if not MIN_RETENTION_DAYS <= days <= MAX_RETENTION_DAYS:
            return _error(f"retention_days must be {MIN_RETENTION_DAYS}–"
                          f"{MAX_RETENTION_DAYS}", 400)
        db.retention_days = days
        return jsonify({"ok": True, "config": _config_payload(db)})

    @bp.get("/history/stats")
    def history_stats():
        db = state.history
        if db is None:
            return _error("history is disabled in this mode")
        try:
            stats = db.stats()
        except Exception as exc:
            return _error(f"history stats failed: {type(exc).__name__}", 500)
        return jsonify({"ok": True, "stats": stats})

    return bp
