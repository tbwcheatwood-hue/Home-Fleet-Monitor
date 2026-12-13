"""Minimal Model Context Protocol endpoint (JSON-RPC 2.0, tools only)."""

from __future__ import annotations

import json
from typing import Any

from .. import __version__

_PROTOCOL = "2024-11-05"


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None,
          *, read_only: bool = False, destructive: bool = False, open_world: bool = False) -> dict:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required or [],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "openWorldHint": open_world,
        },
    }


def tool_catalog() -> list[dict[str, Any]]:
    device_id = {"type": "string", "description": "Topology device id"}
    return [
        _tool("fleet_status", "Live Home Fleet Monitor nodes, health and topology status.",
              {}, read_only=True),
        _tool("topology_graph", "Network topology devices and links.", {
            "subnet": {"type": "string"},
            "vlan": {"type": "string"},
            "site": {"type": "string"},
            "connection": {"type": "string", "enum": ["lan", "tailscale", "vpn", "virtual", ""]},
        }, read_only=True),
        _tool("rack_map", "Racks, mounted gear and patch cables.", {}, read_only=True),
        _tool("get_device_doc", "Generated markdown plus the operator's notes for one device.",
              {"device_id": device_id}, ["device_id"], read_only=True),
        _tool("update_device_notes", "Replace only the manual notes section. Generated text is kept.",
              {"device_id": device_id, "manual": {"type": "string"}}, ["device_id", "manual"]),
        _tool("update_device_metadata", "Update labels, VLAN, site, subnet or connection. Fleet addresses stay put.",
              {"device_id": device_id, "name": {"type": "string"}, "vlan": {"type": "string"},
               "site": {"type": "string"}, "subnet": {"type": "string"},
               "connection": {"type": "string"}}, ["device_id"]),
        _tool("run_discovery", "Run one local discovery worker.",
              {"kind": {"type": "string",
                        "enum": ["lan", "docker", "proxmox", "iot", "tailscale", "ai"]},
               "cidrs": {"type": "array", "items": {"type": "string"}}},
              ["kind"], open_world=True),
        _tool("list_presets", "Built-in and custom node presets.", {}, read_only=True),
        _tool("apply_preset", "Fill missing ports and labels on one device. Notes and metrics stay.",
              {"device_id": device_id, "preset_id": {"type": "string"}},
              ["device_id", "preset_id"]),
    ]


def dispatch(method: str, params: Any, service) -> tuple[Any | None, dict | None]:
    """Return ``(result, error)``. Notifications should be handled by the caller."""
    params = params if isinstance(params, dict) else {}
    if method == "initialize":
        version = params.get("protocolVersion")
        if not isinstance(version, str) or not version:
            version = _PROTOCOL
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "home-fleet-monitor", "version": __version__},
        }, None
    if method == "ping":
        return {}, None
    if method in {"tools/list"}:
        return {"tools": tool_catalog()}, None
    if method in {"prompts/list"}:
        return {"prompts": []}, None
    if method in {"resources/list"}:
        return {"resources": []}, None
    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            payload = _call(name, args, service)
        except ValueError as exc:
            return _text({"ok": False, "message": str(exc)}, error=True), None
        return _text(payload), None
    return None, {"code": -32601, "message": f"method not found: {method}"}


def _call(name: str, args: dict, service) -> Any:
    if name == "fleet_status":
        graph = service.graph()
        nodes = []
        try:
            nodes = service._fleet_nodes()
        except Exception:  # noqa: BLE001
            nodes = []
        return {"ok": True, "nodes": [_public_node(node) for node in nodes],
                "devices": graph["devices"]}
    if name == "topology_graph":
        return service.graph(
            subnet=str(args.get("subnet") or ""),
            vlan=str(args.get("vlan") or ""),
            site=str(args.get("site") or ""),
            connection=str(args.get("connection") or ""),
        )
    if name == "rack_map":
        return service.racks()
    if name == "get_device_doc":
        doc = service.document(str(args.get("device_id") or ""))
        if doc is None:
            raise ValueError("device not found")
        return {"ok": True, **doc}
    if name == "update_device_notes":
        doc = service.set_manual(str(args.get("device_id") or ""), str(args.get("manual") or ""))
        if doc is None:
            raise ValueError("device not found")
        return {"ok": True, **doc}
    if name == "update_device_metadata":
        fields = {key: args[key] for key in ("name", "vlan", "site", "subnet", "connection") if key in args}
        detail, error = service.update_device(str(args.get("device_id") or ""), fields)
        if error:
            raise ValueError(error)
        return detail
    if name == "run_discovery":
        kind = str(args.get("kind") or "")
        options: dict[str, Any] = {}
        if isinstance(args.get("cidrs"), list):
            options["cidrs"] = args["cidrs"]
        return service.run_scan(kind, options)
    if name == "list_presets":
        return {"ok": True, "presets": service.list_presets()}
    if name == "apply_preset":
        detail, error = service.apply_preset_to(
            str(args.get("device_id") or ""), str(args.get("preset_id") or ""))
        if error:
            raise ValueError(error)
        return detail
    raise ValueError(f"unknown tool {name}")


def _public_node(node: dict) -> dict[str, Any]:
    return {
        "id": node.get("id"),
        "label": node.get("label"),
        "host": node.get("host"),
        "port": node.get("port"),
        "online": node.get("online"),
        "stale": node.get("stale"),
        "last_seen_s": node.get("last_seen_s"),
    }


def _text(payload: Any, error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, default=str)}],
        "isError": error,
    }


def response_for(body: Any, service) -> tuple[dict | None, int]:
    if not isinstance(body, dict):
        return {"jsonrpc": "2.0", "id": None,
                "error": {"code": -32600, "message": "invalid request"}}, 400
    method = str(body.get("method") or "")
    if body.get("id", None) is None and method.startswith("notifications/"):
        return None, 204
    result, error = dispatch(method, body.get("params"), service)
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": body.get("id")}
    if error:
        message["error"] = error
    else:
        message["result"] = result
    return message, 200
