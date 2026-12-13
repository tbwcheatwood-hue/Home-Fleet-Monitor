"""Homelab map: additive topology, discovery merge, racks, docs and optional MCP.

These tests never open a socket. Fleet registry files are compared by bytes
so a scan cannot quietly rewrite a configured peer.
"""

from __future__ import annotations

import json

import pytest

from home_fleet_monitor.config import Config
from home_fleet_monitor.main import create_app
from home_fleet_monitor.topology.logic import (
    export_markdown,
    fleet_health,
    interpret_probe,
    parse_arp,
    parse_docker_ps,
    parse_iot_payload,
    parse_proxmox_resources,
    parse_tailscale,
    plan_cidrs,
)
from home_fleet_monitor.topology.scanners import run_lan
from home_fleet_monitor.topology.service import TopologyService


def _service(tmp_path, nodes=None, checks=None):
    holder = {"nodes": list(nodes or []), "checks": list(checks or [])}
    svc = TopologyService(
        tmp_path / "topology.sqlite3",
        nodes_provider=lambda: holder["nodes"],
        checks_provider=lambda: holder["checks"],
    )
    svc._holder = holder
    return svc


def test_plan_cidrs_refuses_public_and_wide_ranges():
    public = plan_cidrs(["8.8.8.8/32"])
    assert public["error"]
    assert public["hosts"] == []
    wide = plan_cidrs(["10.0.0.0/16"])
    assert wide["error"]
    tailscale = plan_cidrs(["100.64.0.0/24"])
    assert tailscale["error"]
    local = plan_cidrs(["192.168.9.0/30"])
    assert local["error"] is None
    assert local["hosts"] == ["192.168.9.1", "192.168.9.2"]


def test_probe_and_fleet_health_labels():
    assert interpret_probe(True, 12, False, None) == "online"
    assert interpret_probe(True, 240, False, None) == "degraded"
    assert interpret_probe(True, 12, False, 503) == "degraded"
    assert interpret_probe(False, None, True, 200) == "online"
    assert interpret_probe(False, None, False, None) == "offline"
    assert interpret_probe(None, None, False, None) == "unknown"
    assert fleet_health({"online": True, "stale": False, "last_seen_s": 1}) == "online"
    assert fleet_health({"online": True, "stale": True, "last_seen_s": 4}) == "degraded"
    assert fleet_health({"online": False, "last_seen_s": 9}) == "offline"


def test_arp_docker_proxmox_iot_and_tailscale_parsers():
    arp = parse_arp(
        "IP address       HW address\n"
        "192.168.1.1      aa:bb:cc:dd:ee:ff\n"
        "8.8.8.8          11:22:33:44:55:66\n"
        "10.1.1.5 dev eth0 lladdr ab:cd:ef:01:23:45 REACHABLE\n"
    )
    assert {row["ip"] for row in arp} == {"192.168.1.1", "10.1.1.5"}
    docker = parse_docker_ps(
        '{"ID":"abc123","Names":"web","Image":"nginx","Ports":"0.0.0.0:8080->80/tcp","State":"running"}\n'
    )
    assert any(device["name"] == "web" for device in docker["devices"])
    assert any(link["kind"] == "virtual" for link in docker["links"])
    proxmox = parse_proxmox_resources([
        {"type": "node", "node": "pve", "status": "online", "maxcpu": 4, "maxmem": 8388608},
        {"type": "qemu", "vmid": 100, "node": "pve", "name": "vm1", "status": "running", "maxmem": 1048576},
        {"type": "lxc", "vmid": 101, "node": "pve", "name": "ct1", "status": "stopped"},
    ])
    kinds = {device["kind"] for device in proxmox["devices"]}
    assert kinds == {"proxmox", "vm", "lxc"}
    assert any(link["dst_id"].startswith("pve-vm-") for link in proxmox["links"])
    iot = parse_iot_payload(
        [{"friendly_name": "lamp", "ieee_address": "aa:bb:cc:dd:ee:01",
          "definition": {"vendor": "Acme", "model": "Bulb"}}],
        "zigbee",
    )
    assert iot["devices"][0]["name"] == "lamp"
    assert iot["devices"][0]["vendor"] == "Acme"
    peers = parse_tailscale({"Peer": {"n1": {
        "HostName": "laptop", "TailscaleIPs": ["100.64.0.8"], "Online": True, "OS": "linux",
    }}})
    assert peers[0]["connection"] == "tailscale"
    assert peers[0]["ip"] == "100.64.0.8"


def test_lan_scanner_keeps_answers_and_skips_silence():
    plan = plan_cidrs(["192.168.9.0/30"])

    def ping(ip):
        return (ip.endswith(".1"), 8.0)

    def tcp(ip, port):
        return ip.endswith(".2") and port == 22

    result = run_lan(
        plan,
        ping=ping,
        tcp=tcp,
        arp=lambda: "192.168.9.2 dev eth0 lladdr aa:bb:cc:dd:ee:ff REACHABLE\n",
        http=lambda *_args: None,
        tailscale=lambda: [],
    )
    by_ip = {device["ip"]: device for device in result["devices"]}
    assert set(by_ip) == {"192.168.9.1", "192.168.9.2"}
    assert by_ip["192.168.9.2"]["mac"] == "aa:bb:cc:dd:ee:ff"
    assert by_ip["192.168.9.2"]["kind"] == "host"
    assert by_ip["192.168.9.1"]["probe_status"] == "online"


def test_discovery_does_not_rename_or_unhide_protected_devices(tmp_path):
    svc = _service(tmp_path)
    try:
        detail, error = svc.create_manual({"name": "Printer", "ip": "192.168.9.10", "kind": "host"})
        assert error == ""
        device_id = detail["device"]["id"]
        summary = svc.apply_inventory({
            "devices": [{
                "id": "lan-evil",
                "name": "Evil",
                "ip": "192.168.9.10",
                "mac": "aa:bb:cc:dd:ee:10",
                "kind": "endpoint",
                "source": "lan",
                "ports": [{"port": 9100, "proto": "tcp", "service": "print"}],
            }],
            "links": [],
        }, "lan")
        assert summary["attached"] == 1
        assert summary["created"] == 0
        saved = svc.store.get_device(device_id)
        assert saved["name"] == "Printer"
        assert saved["protected"] == 1
        assert saved["mac"] == "aa:bb:cc:dd:ee:10"
        assert any(port["port"] == 9100 for port in saved["ports"])
        svc.update_device(device_id, {"hidden": True})
        svc.apply_inventory({
            "devices": [{"id": "lan-evil", "name": "Evil", "ip": "192.168.9.10",
                         "mac": "aa:bb:cc:dd:ee:10"}],
            "links": [],
        }, "lan")
        hidden = svc.graph()
        assert all(device["id"] != device_id for device in hidden["devices"])
        shown = svc.graph(include_hidden=True)
        assert any(device["id"] == device_id and device["hidden"] for device in shown["devices"])
    finally:
        svc.close()


def test_fleet_sync_links_by_address_without_replacing_a_manual_name(tmp_path):
    nodes = [{
        "id": "peer-1", "label": "NAS", "host": "192.168.9.20", "port": 5000,
        "online": True, "stale": False, "last_seen_s": 1.0,
        "snapshot": {"instance": {"hostname": "nas"}, "system": {"cpu_pct": 12, "ram_pct": 40},
                     "gpus": [], "models": []},
    }]
    svc = _service(tmp_path, nodes=nodes)
    try:
        detail, _error = svc.create_manual({
            "name": "Shelf NAS", "ip": "192.168.9.20", "hostname": "nas",
        })
        svc.sync_fleet()
        saved = svc.store.get_device(detail["device"]["id"])
        assert saved["name"] == "Shelf NAS"
        assert saved["fleet_node_id"] == "peer-1"
        assert saved["protected"] == 1
        graph = svc.graph()
        card = next(device for device in graph["devices"] if device["id"] == saved["id"])
        assert card["status"] == "online"
        assert card["fleet"]["cpu_pct"] == 12
        peers = [device for device in graph["devices"] if device["fleet_node_id"] == "peer-1"]
        assert len(peers) == 1
    finally:
        svc.close()


def test_notes_survive_regeneration_and_export(tmp_path):
    svc = _service(tmp_path)
    try:
        detail, _error = svc.create_manual({"name": "Switch", "ip": "192.168.9.2", "kind": "switch"})
        device_id = detail["device"]["id"]
        doc = svc.set_manual(device_id, "leave the uplink on ge1")
        assert "leave the uplink" in doc["manual"]
        assert "leave the uplink" not in doc["auto"]
        svc.update_device(device_id, {"vlan": "20"})
        refreshed = svc.document(device_id)
        assert "VLAN: 20" in refreshed["auto"]
        assert refreshed["manual"] == "leave the uplink on ge1"
        exported = export_markdown(refreshed["auto"], refreshed["manual"])
        assert "hfm-notes:start" in exported
        assert "leave the uplink on ge1" in exported
        assert "Switch" in exported
    finally:
        svc.close()


def test_rack_slots_cables_and_imported_links(tmp_path):
    svc = _service(tmp_path)
    try:
        left, _err = svc.create_manual({"name": "Tor", "kind": "switch"})
        right, _err = svc.create_manual({"name": "Compute", "kind": "server"})
        rack, error = svc.create_rack({"name": "Aisle A", "units": 12})
        assert error == ""
        mount_a, error = svc.create_mount(rack["id"], {
            "device_id": left["device"]["id"], "face": "front", "u_start": 1,
            "faceplate": "switch", "col": 0, "col_span": 12,
        })
        assert error == ""
        blocked, error = svc.create_mount(rack["id"], {
            "device_id": right["device"]["id"], "face": "front", "u_start": 1,
            "faceplate": "server",
        })
        assert blocked is None and "occupied" in error
        mount_b, error = svc.create_mount(rack["id"], {
            "device_id": right["device"]["id"], "face": "rear", "u_start": 1,
            "faceplate": "server",
        })
        assert error == ""
        cable, error = svc.create_cable({
            "a_mount_id": mount_a["id"], "a_port": "ge1",
            "b_mount_id": mount_b["id"], "b_port": "idrac",
            "kind": "copper", "vlan": "20",
        })
        assert error == ""
        assert cable["vlan"] == "20"
        again, error = svc.create_cable({
            "a_mount_id": mount_a["id"], "a_port": "ge1",
            "b_mount_id": mount_b["id"], "b_port": "idrac",
        })
        assert again is None
        svc.add_link({"src_id": left["device"]["id"], "dst_id": right["device"]["id"], "kind": "lan"})
        imported = svc.import_patch_links()
        assert imported["added"] == 0
        doc = svc.document(left["device"]["id"])
        assert "Aisle A" in doc["auto"]
        assert "ge1" in doc["auto"]
    finally:
        svc.close()


def test_position_lock_survives_a_later_observation(tmp_path):
    svc = _service(tmp_path)
    try:
        detail, _error = svc.create_manual({
            "name": "AP", "ip": "192.168.9.30", "mac": "aa:bb:cc:dd:ee:30",
        })
        device_id = detail["device"]["id"]
        moved, error = svc.set_position(device_id, 320, 48, True)
        assert error == ""
        assert moved["locked"] is True
        svc.apply_inventory({
            "devices": [{"id": "lan-ap", "name": "scanner", "ip": "192.168.9.30",
                         "mac": "aa:bb:cc:dd:ee:30", "pos_x": 1, "pos_y": 1}],
            "links": [],
        }, "lan")
        saved = svc.store.get_device(device_id)
        assert saved["pos_x"] == 320
        assert saved["pos_y"] == 48
        assert saved["pos_locked"] == 1
        assert saved["name"] == "AP"
    finally:
        svc.close()


@pytest.fixture
def hub(tmp_path):
    cfg = Config(data_dir=tmp_path, machine_label="Test Rig", port=5099, history_enabled=True)
    cfg.ensure_dirs()
    app = create_app(mode="hub", config=cfg.clamp(), start_threads=False, self_port=5099)
    yield app
    state = app.extensions["hfm_state"]
    if state.history is not None:
        state.history.close()
    if state.topology is not None:
        state.topology.close()


@pytest.fixture
def agent(tmp_path):
    cfg = Config(data_dir=tmp_path, machine_label="Test Rig", port=5099, history_enabled=True)
    cfg.ensure_dirs()
    app = create_app(mode="agent", config=cfg.clamp(), start_threads=False, self_port=5099)
    yield app
    state = app.extensions["hfm_state"]
    if state.history is not None:
        state.history.close()


def test_graph_includes_self_and_scan_does_not_touch_fleet_json(hub, tmp_path):
    fleet_path = tmp_path / "fleet.json"
    original = json.dumps([{
        "id": "peer-9", "name": "NAS", "host": "192.168.9.20", "port": 5000,
    }], indent=2)
    fleet_path.write_text(original, encoding="utf-8")
    # The registry already loaded an empty file at startup. Rewriting the file
    # and reloading through the public node API is the operator path; the scan
    # must not be a second writer. Seed the peer through that API.
    fleet_path.write_text("[]", encoding="utf-8")
    client = hub.test_client()
    added = client.post("/api/v2/nodes", json={
        "name": "NAS", "host": "192.168.9.20", "port": 5000,
    })
    assert added.status_code == 200
    before = fleet_path.read_bytes()
    graph = client.get("/api/v2/topology/graph")
    assert graph.status_code == 200
    body = graph.get_json()
    assert any(device["fleet_node_id"] == "self" for device in body["devices"])
    assert any(device["ip"] == "192.168.9.20" for device in body["devices"])
    state = hub.extensions["hfm_state"]
    called = []

    def fake_lan(plan):
        called.append(plan)
        return {"available": True, "devices": [{
            "id": "lan-printer", "name": "Evil", "ip": "192.168.9.20",
            "mac": "aa:bb:cc:dd:ee:20", "kind": "endpoint",
        }], "links": [], "message": "1 device"}

    state.topology.scanners["lan"] = fake_lan
    scanned = client.post("/api/v2/topology/scans", json={
        "kind": "lan", "cidrs": ["192.168.9.0/30"],
    })
    assert scanned.status_code == 200
    assert called and called[0]["hosts"] == ["192.168.9.1", "192.168.9.2"]
    assert fleet_path.read_bytes() == before
    nas = next(device for device in client.get("/api/v2/topology/graph").get_json()["devices"]
               if device["ip"] == "192.168.9.20")
    assert nas["name"] == "NAS"
    assert nas["mac"] == "aa:bb:cc:dd:ee:20"
    refused = client.delete(f"/api/v2/topology/devices/{nas['id']}")
    assert refused.status_code == 400
    telemetry = client.get("/api/v2/telemetry")
    assert telemetry.status_code == 200
    assert telemetry.get_json()["instance"]["label"] == "Test Rig"


def test_public_scan_ranges_never_reach_the_worker(hub):
    called = []
    hub.extensions["hfm_state"].topology.scanners["lan"] = lambda plan: called.append(plan)
    response = hub.test_client().post("/api/v2/topology/scans", json={
        "kind": "lan", "cidrs": ["1.1.1.1/32"],
    })
    assert response.status_code == 400
    assert called == []
    assert "refusing" in response.get_json()["message"]


def test_scan_result_does_not_keep_a_proxmox_token(hub):
    secret = "pve-secret-value-should-not-land"

    def fake_proxmox(options):
        return {
            "available": True,
            "devices": [{"id": "pve-node-a", "name": f"host {options.get('token_secret')}",
                         "kind": "proxmox", "source": "proxmox"}],
            "links": [],
            "message": f"imported with {options.get('token_secret')}",
        }

    hub.extensions["hfm_state"].topology.scanners["proxmox"] = fake_proxmox
    response = hub.test_client().post("/api/v2/topology/scans", json={
        "kind": "proxmox", "host": "pve.local", "token_id": "root@pam!monitor",
        "token_secret": secret,
    })
    assert response.status_code == 200
    body = response.get_json()
    assert secret not in json.dumps(body)
    blob = (hub.extensions["hfm_state"].config.topology_db_path).read_bytes()
    assert secret.encode() not in blob


def test_mcp_is_off_until_enabled_and_stays_on_loopback(hub, monkeypatch):
    client = hub.test_client()
    blocked = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert blocked.status_code == 404
    enabled = client.put("/api/v2/topology/settings", json={"mcp_enabled": True})
    assert enabled.status_code == 200
    remote = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        environ_base={"REMOTE_ADDR": "10.1.1.9"},
    )
    assert remote.status_code == 403
    listed = client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    names = [tool["name"] for tool in listed.get_json()["result"]["tools"]]
    assert "fleet_status" in names
    assert "run_discovery" in names
    called = client.post("/mcp", json={
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "fleet_status", "arguments": {}},
    })
    assert called.status_code == 200
    assert called.get_json()["result"]["isError"] is False
    monkeypatch.setenv("HFM_MCP_ENABLED", "0")
    forced = client.post("/mcp", json={"jsonrpc": "2.0", "id": 5, "method": "tools/list"})
    assert forced.status_code == 404
    monkeypatch.setenv("HFM_MCP_ENABLED", "1")
    monkeypatch.setenv("HFM_MCP_API_KEY", "desk-key")
    denied = client.post("/mcp", json={"jsonrpc": "2.0", "id": 6, "method": "ping"})
    assert denied.status_code == 401
    allowed = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 7, "method": "ping"},
        headers={"X-API-Key": "desk-key"},
    )
    assert allowed.status_code == 200
    assert allowed.get_json()["result"] == {}


def test_mcp_notes_update_does_not_replace_generated_text(hub):
    client = hub.test_client()
    client.put("/api/v2/topology/settings", json={"mcp_enabled": True})
    graph = client.get("/api/v2/topology/graph").get_json()
    device_id = next(device["id"] for device in graph["devices"] if device["fleet_node_id"] == "self")
    updated = client.post("/mcp", json={
        "jsonrpc": "2.0", "id": 8, "method": "tools/call",
        "params": {"name": "update_device_notes", "arguments": {
            "device_id": device_id, "manual": "replaced the PSU in March",
        }},
    })
    assert updated.status_code == 200
    payload = json.loads(updated.get_json()["result"]["content"][0]["text"])
    assert payload["manual"] == "replaced the PSU in March"
    assert "replaced the PSU" not in payload["auto"]
    assert "Identity" in payload["auto"]


def test_agent_mode_keeps_topology_and_mcp_closed(agent):
    client = agent.test_client()
    for path in ("/api/v2/topology/graph", "/api/v2/topology/racks", "/api/v2/topology/settings"):
        response = client.get(path)
        assert response.status_code == 503
        assert response.get_json()["ok"] is False
    mcp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert mcp.status_code == 503
    assert client.get("/api/v2/telemetry").status_code == 200
    assert client.get("/api/v2/nodes").status_code == 200
