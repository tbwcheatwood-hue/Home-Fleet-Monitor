"""AI Lab API: fleet model registry and a local-only chat proxy."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

MAX_BODY_BYTES = 256 * 1024


def _error(message: str, status: int = 503):
    return jsonify({"ok": False, "message": message}), status


def create_blueprint(state) -> Blueprint:
    bp = Blueprint("hfm_ai_lab", __name__, url_prefix="/api/v2")

    @bp.get("/ai-lab/health")
    def ai_lab_health():
        service = state.ai_lab
        if service is None:
            return _error("AI Lab is disabled in this mode")
        return jsonify(service.health())

    @bp.get("/ai-lab/registry")
    def ai_lab_registry():
        service = state.ai_lab
        if service is None:
            return _error("AI Lab is disabled in this mode")
        try:
            return jsonify(service.registry())
        except Exception as exc:
            return _error(f"registry failed: {type(exc).__name__}", 500)

    @bp.post("/ai-lab/chat")
    def ai_lab_chat():
        service = state.ai_lab
        if service is None:
            return _error("AI Lab is disabled in this mode")
        if request.content_length and request.content_length > MAX_BODY_BYTES:
            return _error("request body too large", 413)
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _error("a JSON object body is required", 400)
        body, status = service.chat(payload)
        return jsonify(body), status

    return bp
