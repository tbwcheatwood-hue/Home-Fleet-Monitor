"""Topology, rack, documentation and optional MCP routes.

Hub-only. Agent mode keeps the paths and answers 503, same as history and MCC.
Nothing here writes the fleet registry.
"""

from __future__ import annotations

import hmac
import os

from flask import Blueprint, Response, jsonify, request

from ..topology.mcp import response_for
from ..utils import json_object

_MAX_BODY = 262144


def _unavailable():
    return jsonify({"ok": False, "message": "topology is disabled in this mode"}), 503


def _service(state):
    return getattr(state, "topology", None)


def _loopback(addr: str) -> bool:
    host = (addr or "").split("%", 1)[0]
    if host.startswith("::ffff:"):
        host = host[7:]
    return host in {"127.0.0.1", "::1"}


def _mcp_allowed(addr: str) -> bool:
    raw = os.environ.get("HFM_MCP_ALLOW_LAN", "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    return _loopback(addr)


def _mcp_authorized() -> bool:
    expected = os.environ.get("HFM_MCP_API_KEY", "")
    if not expected:
        return True
    supplied = request.headers.get("X-API-Key", "")
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        supplied = supplied or auth[7:].strip()
    if not supplied:
        return False
    return hmac.compare_digest(supplied, expected)


def create_blueprint(state) -> Blueprint:
    bp = Blueprint("hfm_topology", __name__)

    @bp.get("/api/v2/topology/graph")
    def graph():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify(svc.graph(
            subnet=(request.args.get("subnet") or "").strip(),
            vlan=(request.args.get("vlan") or "").strip(),
            site=(request.args.get("site") or "").strip(),
            connection=(request.args.get("connection") or "").strip(),
            include_hidden=(request.args.get("include_hidden") or "") in {"1", "true"},
        ))

    @bp.get("/api/v2/topology/settings")
    def settings_view():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        allow_lan = os.environ.get("HFM_MCP_ALLOW_LAN", "").strip().lower() in {"1", "true", "yes", "on"}
        return jsonify({
            "ok": True,
            "settings": svc.settings(),
            "importers": svc.importer_status(),
            "mcp": {"enabled": svc.mcp_enabled(), "loopback_only": not allow_lan},
        })

    @bp.put("/api/v2/topology/settings")
    def settings_update():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        updated, error = svc.update_settings(json_object(request.get_json(silent=True)))
        if error:
            return jsonify({"ok": False, "message": error}), 400
        return jsonify({"ok": True, "settings": updated})

    @bp.get("/api/v2/topology/scans")
    def scans():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify({"ok": True, "jobs": svc.store.list_jobs()})

    @bp.post("/api/v2/topology/scans")
    def scan():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        payload = json_object(request.get_json(silent=True))
        kind = str(payload.get("kind") or "").strip()
        result = svc.run_scan(kind, payload)
        return jsonify(result), (200 if result.get("ok") else 400)

    @bp.post("/api/v2/topology/devices")
    def create_device():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        detail, error = svc.create_manual(json_object(request.get_json(silent=True)))
        if error:
            return jsonify({"ok": False, "message": error}), 400
        return jsonify(detail)

    @bp.get("/api/v2/topology/devices/by-fleet/<fleet_id>")
    def device_by_fleet(fleet_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        detail = svc.get_by_fleet(fleet_id)
        if detail is None:
            return jsonify({"ok": False, "message": "device not found"}), 404
        return jsonify(detail)

    @bp.get("/api/v2/topology/devices/<device_id>")
    def device_detail(device_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        detail = svc.get_device(device_id)
        if detail is None:
            return jsonify({"ok": False, "message": "device not found"}), 404
        return jsonify(detail)

    @bp.put("/api/v2/topology/devices/<device_id>")
    def device_update(device_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        detail, error = svc.update_device(device_id, json_object(request.get_json(silent=True)))
        if error:
            return jsonify({"ok": False, "message": error}), (404 if error == "device not found" else 400)
        return jsonify(detail)

    @bp.post("/api/v2/topology/devices/<device_id>/position")
    def device_position(device_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        payload = json_object(request.get_json(silent=True))
        detail, error = svc.set_position(
            device_id, payload.get("x"), payload.get("y"), bool(payload.get("locked", True)),
        )
        if error:
            return jsonify({"ok": False, "message": error}), (404 if error == "device not found" else 400)
        return jsonify({"ok": True, "device": detail})

    @bp.delete("/api/v2/topology/devices/<device_id>")
    def device_delete(device_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        ok, message = svc.delete_device(device_id)
        return jsonify({"ok": ok, "message": message}), (200 if ok else 400)

    @bp.get("/api/v2/topology/devices/<device_id>/doc")
    def device_doc(device_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        doc = svc.document(device_id)
        if doc is None:
            return jsonify({"ok": False, "message": "device not found"}), 404
        return jsonify({"ok": True, **doc})

    @bp.put("/api/v2/topology/devices/<device_id>/doc")
    def device_doc_update(device_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        payload = json_object(request.get_json(silent=True))
        doc = svc.set_manual(device_id, str(payload.get("manual") or ""))
        if doc is None:
            return jsonify({"ok": False, "message": "device not found"}), 404
        return jsonify({"ok": True, **doc})

    @bp.post("/api/v2/topology/devices/<device_id>/doc/regenerate")
    def device_doc_regenerate(device_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        before = svc.store.get_manual(device_id)
        doc = svc.document(device_id)
        if doc is None:
            return jsonify({"ok": False, "message": "device not found"}), 404
        if svc.store.get_manual(device_id) != before:
            return jsonify({"ok": False, "message": "notes changed unexpectedly"}), 500
        return jsonify({"ok": True, **doc})

    @bp.post("/api/v2/topology/links")
    def create_link():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        link, error = svc.add_link(json_object(request.get_json(silent=True)))
        if error:
            return jsonify({"ok": False, "message": error}), 400
        return jsonify({"ok": True, "link": link})

    @bp.delete("/api/v2/topology/links/<link_id>")
    def delete_link(link_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify({"ok": svc.store.delete_link(link_id)})

    @bp.get("/api/v2/topology/racks")
    def racks():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify(svc.racks())

    @bp.post("/api/v2/topology/racks")
    def create_rack():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        rack, error = svc.create_rack(json_object(request.get_json(silent=True)))
        if error:
            return jsonify({"ok": False, "message": error}), 400
        return jsonify({"ok": True, "rack": rack})

    @bp.post("/api/v2/topology/racks/import-links")
    def import_links():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify({"ok": True, **svc.import_patch_links()})

    @bp.post("/api/v2/topology/racks/<rack_id>/mounts")
    def create_mount(rack_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        mount, error = svc.create_mount(rack_id, json_object(request.get_json(silent=True)))
        if error:
            return jsonify({"ok": False, "message": error}), 400
        return jsonify({"ok": True, "mount": mount})

    @bp.delete("/api/v2/topology/mounts/<mount_id>")
    def delete_mount(mount_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify({"ok": svc.delete_mount(mount_id)})

    @bp.post("/api/v2/topology/cables")
    def create_cable():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        cable, error = svc.create_cable(json_object(request.get_json(silent=True)))
        if error:
            return jsonify({"ok": False, "message": error}), 400
        return jsonify({"ok": True, "cable": cable})

    @bp.delete("/api/v2/topology/cables/<cable_id>")
    def delete_cable(cable_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify({"ok": svc.delete_cable(cable_id)})

    @bp.get("/api/v2/topology/presets")
    def list_presets():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify({"ok": True, "presets": svc.list_presets()})

    @bp.get("/api/v2/topology/presets/export")
    def export_presets():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify({"ok": True, "presets": svc.export_presets()})

    @bp.post("/api/v2/topology/presets/import")
    def import_presets():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        result, error = svc.import_presets(json_object(request.get_json(silent=True)))
        if error:
            return jsonify({"ok": False, "message": error}), 400
        return jsonify({"ok": True, **(result or {})})

    @bp.post("/api/v2/topology/presets")
    def create_preset():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        payload = json_object(request.get_json(silent=True))
        device_id = str(payload.get("device_id") or "")
        if device_id:
            preset, error = svc.save_as_preset(device_id, str(payload.get("name") or ""))
        else:
            result, error = svc.import_presets({"presets": [payload]})
            preset = None if error else {"saved": (result or {}).get("saved", 0)}
            if not error and not (result or {}).get("saved"):
                error = "preset was skipped"
        if error:
            return jsonify({"ok": False, "message": error}), 400
        return jsonify({"ok": True, "preset": preset})

    @bp.delete("/api/v2/topology/presets/<preset_id>")
    def delete_preset(preset_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        ok, error = svc.delete_preset(preset_id)
        if not ok:
            status = 404 if error == "preset not found" else 400
            return jsonify({"ok": False, "message": error}), status
        return jsonify({"ok": True})

    @bp.post("/api/v2/topology/devices/from-preset")
    def create_from_preset():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        detail, error = svc.create_from_preset(json_object(request.get_json(silent=True)))
        if error:
            return jsonify({"ok": False, "message": error}), 400
        return jsonify(detail)

    @bp.post("/api/v2/topology/devices/<device_id>/apply-preset")
    def apply_preset(device_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        payload = json_object(request.get_json(silent=True))
        detail, error = svc.apply_preset_to(device_id, str(payload.get("preset_id") or ""))
        if error:
            status = 404 if error in {"device not found", "preset not found"} else 400
            return jsonify({"ok": False, "message": error}), status
        return jsonify(detail)

    @bp.post("/api/v2/topology/devices/<device_id>/save-preset")
    def save_preset(device_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        payload = json_object(request.get_json(silent=True))
        preset, error = svc.save_as_preset(device_id, str(payload.get("name") or ""))
        if error:
            status = 404 if error == "device not found" else 400
            return jsonify({"ok": False, "message": error}), status
        return jsonify({"ok": True, "preset": preset})

    @bp.get("/api/v2/topology/arrangements")
    def list_arrangements():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify({"ok": True, "arrangements": svc.list_arrangements()})

    @bp.get("/api/v2/topology/arrangements/export")
    def export_arrangements():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify({"ok": True, "arrangements": svc.export_arrangements()})

    @bp.post("/api/v2/topology/arrangements/import")
    def import_arrangements():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        result, error = svc.import_arrangements(json_object(request.get_json(silent=True)))
        if error:
            return jsonify({"ok": False, "message": error}), 400
        return jsonify({"ok": True, **(result or {})})

    @bp.post("/api/v2/topology/arrangements")
    def save_arrangement():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        saved, error = svc.save_arrangement(json_object(request.get_json(silent=True)))
        if error:
            return jsonify({"ok": False, "message": error}), 400
        return jsonify({"ok": True, "arrangement": saved})

    @bp.delete("/api/v2/topology/arrangements/<arrangement_id>")
    def delete_arrangement(arrangement_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        ok, error = svc.delete_arrangement(arrangement_id)
        if not ok:
            status = 404 if error == "arrangement not found" else 400
            return jsonify({"ok": False, "message": error}), status
        return jsonify({"ok": True})

    @bp.post("/api/v2/topology/arrangements/apply")
    def apply_arrangement():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        payload = json_object(request.get_json(silent=True))
        result, error = svc.apply_arrangement(
            str(payload.get("id") or ""), bool(payload.get("force"))
        )
        if error:
            status = 404 if error == "arrangement not found" else 400
            return jsonify({"ok": False, "message": error}), status
        return jsonify({"ok": True, **(result or {})})

    @bp.post("/api/v2/topology/devices/<device_id>/reset-name")
    def reset_name(device_id: str):
        svc = _service(state)
        if svc is None:
            return _unavailable()
        detail, error = svc.reset_auto_name(device_id)
        if error:
            status = 404 if error == "device not found" else 400
            return jsonify({"ok": False, "message": error}), status
        return jsonify(detail)

    @bp.post("/api/v2/topology/naming/rerun")
    def rerun_names():
        svc = _service(state)
        if svc is None:
            return _unavailable()
        return jsonify({"ok": True, **svc.rerun_names()})

    @bp.route("/mcp", methods=["GET", "POST"])
    def mcp_endpoint():
        svc = _service(state)
        if svc is None:
            return jsonify({"ok": False, "message": "MCP is disabled in agent mode"}), 503
        if not svc.mcp_enabled():
            return jsonify({"ok": False, "message": "MCP server is disabled"}), 404
        if not _mcp_authorized():
            return jsonify({"ok": False, "message": "MCP API key rejected"}), 401
        if not _mcp_allowed(request.remote_addr or ""):
            return jsonify({"ok": False, "message": "MCP is loopback-only"}), 403
        if request.method == "GET":
            allow_lan = os.environ.get("HFM_MCP_ALLOW_LAN", "").strip().lower() in {"1", "true", "yes", "on"}
            return jsonify({
                "ok": True, "enabled": True, "protocol": "mcp",
                "endpoint": "/mcp", "loopback_only": not allow_lan,
            })
        if request.content_length and request.content_length > _MAX_BODY:
            return jsonify({"ok": False, "message": "MCP body is too large"}), 413
        body = request.get_json(silent=True)
        message, status = response_for(body, svc)
        if message is None:
            return Response(status=status)
        return jsonify(message), status

    return bp
