"""Auto-naming and arrangement presets. Manual names and locked nodes stay put."""

from __future__ import annotations

import math
import sqlite3

from home_fleet_monitor.topology.arrangements import LAYOUTS, arrange
from home_fleet_monitor.topology.logic import blank_device
from home_fleet_monitor.topology.naming import classify_name, unique_name
from home_fleet_monitor.topology.scanners import parse_avahi, parse_ssdp
from home_fleet_monitor.topology.service import TopologyService
from home_fleet_monitor.topology.store import TopologyStore


def _service(tmp_path):
    return TopologyService(tmp_path / "topology.sqlite3")


def test_classify_samples_and_dedupe():
    assert classify_name({"name": "WiFi Switch"}) == "WiFi Switch"
    assert classify_name({"name": "AI Rig"}) == "AI Rig"
    assert classify_name({"name": "Nas"}) == "NAS"
    assert classify_name({
        "kind": "iot", "source": "zigbee", "name": "0x00158d",
        "meta": {"device_class": "light"},
    }) == "Lamp"
    assert classify_name({"name": "HP1234", "meta": {"service": "_ipp._tcp"}}) == "Printer"
    assert classify_name({"name": "10.0.0.8", "ip": "10.0.0.8", "mac": "00:cd:fe:11:22:33"}) == "Computer"
    assert classify_name({"name": "10.0.0.9", "ports": [{"port": 11434, "proto": "tcp"}]}) == "AI Rig"
    assert classify_name({"name": "esp_a1b2", "mac": "b4:e6:2d:00:11:22"}) == "WiFi Switch"
    assert unique_name("Lamp", ["Lamp"]) == "Lamp 2"
    assert unique_name("WiFi Switch", ["WiFi Switch", "WiFi Switch 2"]) == "WiFi Switch 3"


def test_avahi_and_ssdp_parse():
    rows = parse_avahi(
        "=;eth0;IPv4;Office Printer;_ipp._tcp;local;hp.local;10.0.0.11;631;\n"
        "+;eth0;IPv4;ignored\n"
    )
    assert rows == [{"ip": "10.0.0.11", "hostname": "Office Printer", "service": "_ipp._tcp"}]
    ssdp = parse_ssdp("ST: urn:schemas-upnp-org:device:MediaRenderer:1\nLOCATION: http://10.0.0.40:8008/\n")
    assert ssdp[0]["ip"] == "10.0.0.40"
    assert "mediarenderer" in ssdp[0]["service"].lower()


def test_discovery_names_new_nodes_and_keeps_manual_ones(tmp_path):
    svc = _service(tmp_path)
    try:
        detail, error = svc.create_manual({
            "name": "Bench", "ip": "10.0.0.4", "mac": "00:cd:fe:aa:bb:cc",
        })
        assert error == ""
        svc.apply_inventory({
            "devices": [
                {"id": "lan-bench", "name": "10.0.0.4", "ip": "10.0.0.4",
                 "mac": "00:cd:fe:aa:bb:cc", "source": "lan"},
                {"id": "lan-a", "name": "10.0.0.8", "ip": "10.0.0.8",
                 "mac": "00:cd:fe:11:22:33", "source": "lan"},
                {"id": "lan-b", "name": "10.0.0.9", "ip": "10.0.0.9",
                 "mac": "00:cd:fe:11:22:44", "source": "lan"},
                {"id": "iot-1", "name": "zigbee_aabb", "ip": "10.0.0.10", "source": "zigbee",
                 "kind": "iot", "meta": {"device_class": "light"}},
                {"id": "lan-p", "name": "HP1234", "ip": "10.0.0.11", "hostname": "HP1234",
                 "meta": {"service": "_ipp._tcp"}, "source": "lan"},
                {"id": "lan-ai", "name": "10.0.0.12", "ip": "10.0.0.12", "source": "lan",
                 "ports": [{"port": 11434, "proto": "tcp"}]},
                {"id": "lan-w", "name": "10.0.0.3", "ip": "10.0.0.3",
                 "mac": "b4:e6:2d:02:3f:85", "source": "lan"},
            ],
        }, "lan")
        bench = svc.store.get_device(detail["device"]["id"])
        assert bench["name"] == "Bench"
        assert bench["name_source"] == "manual"
        named = {row["id"]: row for row in svc.store.list_devices()}
        assert named["lan-a"]["name"] == "Computer"
        assert named["lan-b"]["name"] == "Computer 2"
        assert named["lan-a"]["name_source"] == "auto"
        assert named["iot-1"]["name"] == "Lamp"
        assert named["lan-p"]["name"] == "Printer"
        assert named["lan-ai"]["name"] == "AI Rig"
        assert named["lan-ai"]["meta"]["suggested_preset"] == "local-ai-inference"
        svc.apply_inventory({
            "devices": [{"id": "lan-a", "name": "10.0.0.8", "ip": "10.0.0.8",
                         "mac": "00:cd:fe:11:22:33", "source": "lan"}],
        }, "lan")
        assert svc.store.get_device("lan-a")["name"] == "Computer"
        assert svc.store.get_device("lan-w")["name"] == "WiFi Switch"
        svc.apply_inventory({
            "devices": [{"id": "lan-w", "name": "10.0.0.3", "ip": "10.0.0.3",
                         "mac": "b4:e6:2d:02:3f:85", "source": "lan"}],
        }, "lan")
        assert svc.store.get_device("lan-w")["name"] == "WiFi Switch"
        again = svc.rerun_names()
        assert svc.store.get_device(bench["id"])["name"] == "Bench"
        assert again["renamed"] >= 0
        svc.store.save_device(blank_device(
            id="lan-weak", name="10.0.0.20", ip="10.0.0.20", mac="b4:e6:2d:10:10:10",
            source="lan", name_source="auto", protected=0, name_locked=0,
        ))
        rerun = svc.rerun_names()
        assert rerun["renamed"] >= 1
        assert svc.store.get_device("lan-weak")["name"] == "WiFi Switch 2"
        assert svc.store.get_device(bench["id"])["name"] == "Bench"
    finally:
        svc.close()


def test_existing_database_rows_stay_manual(tmp_path):
    path = tmp_path / "topology.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE devices (
            id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'unknown',
            source TEXT NOT NULL DEFAULT 'manual', protected INTEGER NOT NULL DEFAULT 0,
            hidden INTEGER NOT NULL DEFAULT 0, name_locked INTEGER NOT NULL DEFAULT 0,
            pos_locked INTEGER NOT NULL DEFAULT 0, fleet_node_id TEXT NOT NULL DEFAULT '',
            hostname TEXT NOT NULL DEFAULT '', ip TEXT NOT NULL DEFAULT '', mac TEXT NOT NULL DEFAULT '',
            vlan TEXT NOT NULL DEFAULT '', site TEXT NOT NULL DEFAULT '', subnet TEXT NOT NULL DEFAULT '',
            connection TEXT NOT NULL DEFAULT 'lan', parent_id TEXT NOT NULL DEFAULT '',
            vendor TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
            os_name TEXT NOT NULL DEFAULT '', cpu TEXT NOT NULL DEFAULT '', ram_mib REAL,
            disk TEXT NOT NULL DEFAULT '', ports_json TEXT NOT NULL DEFAULT '[]',
            meta_json TEXT NOT NULL DEFAULT '{}', pos_x REAL, pos_y REAL,
            probe_status TEXT NOT NULL DEFAULT '', probe_latency_ms REAL,
            probe_detail TEXT NOT NULL DEFAULT '', probe_ts REAL,
            created_ts REAL NOT NULL, updated_ts REAL NOT NULL)"""
    )
    conn.execute(
        "INSERT INTO devices (id, name, source, protected, created_ts, updated_ts) "
        "VALUES ('fleet-a', 'Bench', 'fleet', 1, 1, 1)"
    )
    conn.commit()
    conn.close()
    store = TopologyStore(path)
    try:
        row = store.get_device("fleet-a")
        assert row["name"] == "Bench"
        assert row["name_source"] == "manual"
    finally:
        store.close()


def test_layouts_skip_locked_nodes_and_round_trip(tmp_path):
    svc = _service(tmp_path)
    try:
        assert [item["id"] for item in LAYOUTS] == [item["id"] for item in svc.list_arrangements()]
        svc.apply_inventory({
            "devices": [
                {"id": "alpha", "name": "Alpha", "ip": "10.1.0.2", "source": "lan", "kind": "switch"},
                {"id": "beta", "name": "Beta", "ip": "10.1.0.3", "source": "lan", "kind": "host"},
            ],
        }, "lan")
        svc.set_position("alpha", 10, 20, True)
        svc.set_position("beta", 1, 1, False)
        moved, error = svc.apply_arrangement("physical-hierarchy", False)
        assert error == ""
        assert svc.store.get_device("alpha")["pos_x"] == 10
        assert svc.store.get_device("alpha")["pos_y"] == 20
        assert moved["skipped"] == 1
        assert svc.store.get_device("beta")["pos_locked"] == 0
        assert (svc.store.get_device("beta")["pos_x"], svc.store.get_device("beta")["pos_y"]) != (1, 1)
        forced, error = svc.apply_arrangement("physical-hierarchy", True)
        assert error == ""
        assert "alpha" in forced["positions"]
        for layout_id, _name in ((item["id"], item["name"]) for item in LAYOUTS):
            placed = arrange(layout_id, svc.store.list_devices(), [])
            assert set(placed) == {"alpha", "beta"}
        saved, error = svc.save_arrangement({
            "name": "Evening",
            "layers": {"physical": True, "tailscale": False, "ai": True, "hypervisor": False},
            "view": {"x": 12, "y": 8, "k": 1.2},
        })
        assert error == ""
        exported = svc.export_arrangements()
        assert exported[0]["name"] == "Evening"
        assert exported[0]["view"]["k"] == 1.2
        assert exported[0]["layers"]["tailscale"] is False
        svc.delete_arrangement(saved["id"])
        imported, error = svc.import_arrangements({"arrangements": exported})
        assert error == ""
        assert imported["saved"] == 1
        applied, error = svc.apply_arrangement(exported[0]["id"], False)
        assert error == ""
        assert applied["view"]["x"] == 12
        assert applied["layers"]["ai"] is True
        skipped, error = svc.import_arrangements({
            "arrangements": [{"id": "physical-hierarchy", "name": "Nope", "builtin": True}],
        })
        assert error == ""
        assert skipped["saved"] == 0
        missing, error = svc.apply_arrangement("missing-layout", False)
        assert missing is None
        assert error == "arrangement not found"
        mesh = [
            {"id": f"n{index}", "name": f"n{index}", "connection": "tailscale",
             "meta": {"tailscale": {"edge": "direct"}}}
            for index in range(40)
        ]
        placed = arrange("tailscale-mesh", mesh, [])
        xs = [spot["x"] for spot in placed.values()]
        assert max(xs) - min(xs) > 800
        assert all(math.isfinite(spot["x"]) and math.isfinite(spot["y"]) for spot in placed.values())
        organic = arrange("force-directed", [{"id": "nan", "name": "Nan", "pos_x": float("nan"), "pos_y": 3}], [])
        assert math.isfinite(organic["nan"]["x"])
        doc = svc.document("alpha")
        assert doc["filename"].endswith(".md")
        assert "/" not in doc["filename"]
        busy = svc._begin_scan("ai")
        assert busy is True
        overlap = svc.run_scan("ai", {})
        assert overlap["message"] == "ai scan already running"
        svc._end_scan("ai")
    finally:
        svc.close()
