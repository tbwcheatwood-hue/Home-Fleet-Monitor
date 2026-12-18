"""Fleet registry routes: node list, peer management and LAN refresh."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, jsonify, request

from ..utils import json_object


def create_blueprint(state: Any) -> Blueprint:
    bp = Blueprint("fleet_v2", __name__, url_prefix="/api/v2")

    def registry():
        return getattr(state, "discovery", None)

    @bp.get("/nodes")
    def nodes():
        reg = registry()
        if reg is None:
            return jsonify({"ok": False, "message": "fleet registry not running",
                            "nodes": []}), 503
        return jsonify({"ok": True, "nodes": reg.nodes()})

    @bp.post("/nodes/discover")
    def discover():
        reg = registry()
        if reg is None:
            return jsonify({"ok": False, "message": "fleet registry not running"}), 503
        nodes = reg.refresh()
        return jsonify({"ok": True, "nodes": nodes,
                        "discovered": getattr(reg, "discovered_peers", list)()})

    @bp.post("/nodes")
    def add_node():
        reg = registry()
        if reg is None:
            return jsonify({"ok": False, "message": "fleet registry not running"}), 400
        payload = json_object(request.get_json(silent=True))
        ok, message = reg.add_peer(payload)
        return jsonify({"ok": ok, "message": message}), (200 if ok else 400)

    @bp.delete("/nodes/<node_id>")
    def remove_node(node_id: str):
        reg = registry()
        if reg is None:
            return jsonify({"ok": False, "message": "fleet registry not running"}), 400
        if node_id == "self":
            return jsonify({"ok": False, "message": "this machine cannot be removed"}), 400
        ok, message = reg.remove_peer(node_id)
        return jsonify({"ok": ok, "message": message}), (200 if ok else 404)

    return bp


__all__ = ["create_blueprint"]
