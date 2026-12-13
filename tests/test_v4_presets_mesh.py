"""Presets, Tailscale edges and local AI probes. No sockets are opened."""

from __future__ import annotations

import json

from home_fleet_monitor.topology.logic import (
    classify_ts_edge,
    parse_tailscale,
    parse_tailscale_mesh,
)
from home_fleet_monitor.topology.mcp import tool_catalog
from home_fleet_monitor.topology.presets import BUILTIN_PRESETS
from home_fleet_monitor.topology.scanners import run_ai, run_tailscale
from home_fleet_monitor.topology.service import TopologyService


def _service(tmp_path, nodes=None):
    return TopologyService(
        tmp_path / "topology.sqlite3",
        nodes_provider=lambda: list(nodes or []),
        checks_provider=lambda: [],
    )


def test_eight_builtins_apply_without_touching_notes_or_metrics(tmp_path):
    assert len(BUILTIN_PRESETS) == 8
    svc = _service(tmp_path)
    try:
        detail, error = svc.create_manual({
            "name": "Shelf", "ip": "192.168.4.10", "hostname": "shelf",
        })
        assert error == ""
        device_id = detail["device"]["id"]
        svc.set_manual(device_id, "keep this note")
        svc.update_device(device_id, {"vlan": "4"})
        applied, error = svc.apply_preset_to(device_id, "local-ai-inference")
        assert error == ""
        device = applied["device"]
        assert device["name"] == "Shelf"
        assert device["ip"] == "192.168.4.10"
        assert device["vlan"] == "4"
        assert any(port["port"] == 11434 for port in device["ports"])
        assert device["meta"]["preset_id"] == "local-ai-inference"
        doc = applied["doc"]
        assert doc["manual"] == "keep this note"
        assert "keep this note" not in doc["auto"]
        again, _error = svc.apply_preset_to(device_id, "workstation")
        assert again["device"]["meta"]["preset_id"] == "local-ai-inference"
        assert again["device"]["name"] == "Shelf"
    finally:
        svc.close()


def test_preset_round_trip_does_not_replace_builtins(tmp_path):
    svc = _service(tmp_path)
    try:
        created, error = svc.create_from_preset({
            "preset_id": "docker-server", "name": "Apps", "ip": "10.1.1.8", "hostname": "apps",
        })
        assert error == ""
        assert created["device"]["kind"] == "docker"
        saved, error = svc.save_as_preset(created["device"]["id"], "Apps copy")
        assert error == ""
        exported = svc.export_presets()
        assert any(preset["name"] == "Apps copy" for preset in exported)
        assert all(not preset["builtin"] for preset in exported)
        imported, error = svc.import_presets({
            "presets": exported + [{"id": "local-ai-inference", "name": "Hijack", "builtin": True}],
        })
        assert error == ""
        assert imported["skipped"] >= 1
        names = [preset["name"] for preset in svc.list_presets() if preset["id"] == "local-ai-inference"]
        assert names == ["Local AI Inference Rig"]
        ok, message = svc.delete_preset("docker-server")
        assert ok is False
        assert "built-in" in message
    finally:
        svc.close()


def test_tailscale_edges_and_hostname_merge(tmp_path):
    payload = {
        "Self": {"HostName": "livingroom", "TailscaleIPs": ["100.64.0.1"], "Online": True, "OS": "linux"},
        "Peer": {
            "n1": {
                "HostName": "laptop", "DNSName": "laptop.tail.ts.net",
                "TailscaleIPs": ["100.64.0.8"], "Online": True, "Active": True,
                "CurAddr": "203.0.113.8:41641", "OS": "linux", "ExitNode": True,
            },
            "n2": {
                "HostName": "relay", "TailscaleIPs": ["100.70.0.2"], "Online": True,
                "Active": False, "Relay": "sea",
            },
            "n3": {
                "HostName": "phone", "TailscaleIPs": ["100.80.0.3"], "Online": False,
                "PeerRelay": "relay",
            },
        },
    }
    peers = parse_tailscale(payload)
    assert peers[0]["ip"] == "100.64.0.8"
    assert peers[0]["connection"] == "tailscale"
    mesh = parse_tailscale_mesh(payload)
    kinds = {link["dst_id"]: link["kind"] for link in mesh["links"]}
    assert kinds["ts-laptop"] == "ts-direct"
    assert kinds["ts-relay"] == "ts-derp"
    assert kinds["ts-phone"] == "ts-peer-relay"
    assert classify_ts_edge(payload["Peer"]["n2"]) == ("ts-derp", "sea")
    relay = next(device for device in mesh["devices"] if device["id"] == "ts-relay")
    assert "peer-relay" in relay["meta"]["tailscale"]["roles"]
    laptop = next(device for device in mesh["devices"] if device["id"] == "ts-laptop")
    assert "exit-node" in laptop["meta"]["tailscale"]["roles"]

    svc = _service(tmp_path, nodes=[{
        "id": "self", "label": "Preview", "host": "127.0.0.1", "port": 5000,
        "online": True, "stale": False, "last_seen_s": 1,
        "snapshot": {"instance": {"hostname": "livingroom"}, "system": {}, "gpus": [], "models": []},
    }])
    try:
        svc.sync_fleet()
        summary = svc.apply_inventory(mesh, "tailscale")
        assert summary["created"] >= 1
        graph = svc.graph()
        hub = next(device for device in graph["devices"] if device["fleet_node_id"] == "self")
        assert hub["name"] == "Preview"
        assert hub["meta"]["tailscale"]["ip"] == "100.64.0.1"
        assert any(link["kind"] == "ts-direct" for link in graph["links"])
        assert any(device["id"] == "ts-laptop" for device in graph["devices"])
    finally:
        svc.close()


def test_tailscale_and_ai_workers_fail_soft():
    quiet = run_tailscale(runner=lambda: None, api_fetch=lambda: [])
    assert quiet["available"] is False
    assert quiet["devices"] == []

    def fetch(ip, port, path):
        if port == 11434 and path == "/api/tags":
            return {"ok": True, "status": 200, "latency_ms": 4,
                    "body": {"models": [{"name": "llama3"}]}}
        if port == 11434 and path == "/api/ps":
            return {"ok": True, "status": 200, "latency_ms": 3,
                    "body": {"models": [{"name": "llama3"}]}}
        return None

    found = run_ai([{"id": "box", "ip": "10.0.0.5"}], fetch=fetch)
    assert found["available"] is True
    device = found["devices"][0]
    assert device["id"] == "box"
    assert device["meta"]["ai"]["ollama"]["models"] == ["llama3"]
    assert "name" not in device


def test_ai_snapshot_attaches_without_renaming(tmp_path):
    svc = _service(tmp_path)
    try:
        detail, _error = svc.create_manual({"name": "Rig", "ip": "10.0.0.9"})
        device_id = detail["device"]["id"]
        svc.set_manual(device_id, "do not wipe")

        def fetch(ip, port, path):
            if ip == "10.0.0.9" and port == 1234 and path == "/v1/models":
                return {"ok": True, "status": 200, "latency_ms": 6,
                        "body": {"data": [{"id": "local-model"}]}}
            return None

        svc.scanners["ai"] = lambda devices, endpoints="": run_ai(devices, endpoints, fetch=fetch)
        result = svc.run_scan("ai", {})
        assert result["ok"] is True
        saved = svc.get_device(device_id)
        assert saved["device"]["name"] == "Rig"
        assert saved["device"]["meta"]["ai"]["lmstudio"]["models"] == ["local-model"]
        assert saved["doc"]["manual"] == "do not wipe"
        assert "local-model" in saved["doc"]["auto"]
    finally:
        svc.close()


def test_mcp_catalog_keeps_original_tools():
    names = [tool["name"] for tool in tool_catalog()]
    for required in ("fleet_status", "topology_graph", "rack_map", "get_device_doc", "run_discovery"):
        assert required in names
    assert "list_presets" in names
    assert "apply_preset" in names
    discovery = next(tool for tool in tool_catalog() if tool["name"] == "run_discovery")
    assert "tailscale" in json.dumps(discovery)
    assert "ai" in json.dumps(discovery)
