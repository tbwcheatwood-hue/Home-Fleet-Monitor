"""v4 app factory: hub routes, config API, MCC load guards, agent isolation.

Every test builds the app with ``start_threads=False`` so no sampler, poller or
SQLite writer runs in the test process, and the data directory is a tmp_path.
"""

from __future__ import annotations

import pytest

from home_fleet_monitor.config import Config
from home_fleet_monitor.main import create_app

CHROME_IDS = (
    "host-label", "clock", "conn-badge", "sum-online", "sum-vram", "sum-power",
    "alert-badge", "alert-count", "pause-switch", "theme-select",
    "alert-banner", "alert-text", "alert-dismiss", "alert-mute", "view-root",
)
VIEW_TABS = ("fleet", "node", "mcc", "diagnostics", "ailab")


def _config(tmp_path) -> Config:
    cfg = Config(data_dir=tmp_path, machine_label="Test Rig",
                 port=5099, history_enabled=True)
    cfg.ensure_dirs()
    return cfg.clamp()


@pytest.fixture
def hub(tmp_path):
    app = create_app(mode="hub", config=_config(tmp_path),
                     start_threads=False, self_port=5099)
    yield app
    state = app.extensions["hfm_state"]
    if state.history is not None:
        state.history.close()
    if getattr(state, "topology", None) is not None:
        state.topology.close()


@pytest.fixture
def agent(tmp_path):
    app = create_app(mode="agent", config=_config(tmp_path),
                     start_threads=False, self_port=5099)
    yield app
    state = app.extensions["hfm_state"]
    if state.history is not None:
        state.history.close()
    if getattr(state, "topology", None) is not None:
        state.topology.close()


# ---------------------------------------------------------------- hub
def test_hub_cockpit_shell_has_all_views(hub):
    resp = hub.test_client().get("/")
    assert resp.status_code == 200
    assert resp.mimetype == "text/html"
    html = resp.get_data(as_text=True)
    for view in VIEW_TABS:
        assert f'data-view="{view}"' in html
    for element_id in CHROME_IDS:
        assert f'id="{element_id}"' in html
    assert 'type="module"' in html
    assert "/static/js/main.js" in html
    assert "uPlot.iife.min.js" in html


def test_hub_telemetry_payload_shape(hub):
    resp = hub.test_client().get("/api/v2/telemetry")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True
    assert body["instance"]["label"] == "Test Rig"
    assert body["instance"]["mode"] == "hub"
    assert isinstance(body["gpus"], list)
    assert isinstance(body["system"], dict)
    assert "cpu_pct" in body["system"]
    assert isinstance(body["collectors"], list)
    for gpu in body["gpus"]:
        for key in ("index", "name", "vendor", "processes", "available"):
            assert key in gpu


def test_hub_healthz_is_json(hub):
    resp = hub.test_client().get("/healthz")
    assert resp.status_code in (200, 503)
    body = resp.get_json()
    assert body["app_name"] == "Home Fleet Monitor"
    assert body["mode"] == "hub"
    assert "nodes_online" in body


def test_config_api_reads_and_writes(hub):
    client = hub.test_client()
    body = client.get("/api/v2/config").get_json()
    assert body["ok"] is True
    assert set(body["config"]["themes"]) == {"steel", "avionics", "carbon", "cic"}
    assert "15m" in body["config"]["history_ranges"]

    assert client.post("/api/v2/config", json={"retention_days": 5}).status_code == 400
    assert client.post("/api/v2/config", json={"retention_days": 40}).status_code == 400
    assert client.post("/api/v2/config", json={"retention_days": 21}).status_code == 200

    ok = client.post("/api/v2/config", json={"theme": "carbon"})
    assert ok.status_code == 200 and ok.get_json()["changed"]["theme"] == "carbon"
    assert client.post("/api/v2/config", json={"theme": "neon"}).status_code == 400


def test_mcc_load_refuses_bad_requests(hub):
    client = hub.test_client()
    url = "/api/v2/mcc/load"
    assert client.post(url, json={}).status_code == 400
    assert client.post(url, json={"model": "llama3:8b", "backend": "bogus",
                                  "endpoint": "http://127.0.0.1:11434"}).status_code == 400
    assert client.post(url, json={"model": "llama3:8b", "backend": "ollama",
                                  "endpoint": "http://example.com:11434"}).status_code == 400
    assert client.post(url, json={"model": "llama3:8b", "backend": "ollama",
                                  "endpoint": ""}).status_code == 400


def test_mcc_load_reports_a_dead_local_backend(hub):
    body = hub.test_client().post("/api/v2/mcc/load", json={
        "model": "llama3:8b", "backend": "ollama",
        "endpoint": "http://127.0.0.1:9"}).get_json()
    assert body["ok"] is False
    assert body["message"]


# ---------------------------------------------------------------- agent
def test_agent_mode_serves_json_not_the_ui(agent):
    resp = agent.test_client().get("/")
    assert resp.status_code == 200
    assert resp.mimetype == "application/json"
    assert "view-root" not in resp.get_data(as_text=True)
    assert resp.get_json()["mode"] == "agent"


def test_agent_mode_keeps_collectors_and_nodes(agent):
    client = agent.test_client()
    telemetry = client.get("/api/v2/telemetry")
    assert telemetry.status_code == 200
    assert telemetry.get_json()["instance"]["mode"] == "agent"
    nodes = client.get("/api/v2/nodes")
    assert nodes.status_code == 200
    assert any(node["id"] == "self" for node in nodes.get_json()["nodes"])


@pytest.mark.parametrize("path", [
    "/api/v2/history?range=15m",
    "/api/v2/mcc/cards",
    "/api/v2/diagnostics/checks",
    "/api/v2/ai-lab/registry",
])
def test_agent_mode_disables_hub_only_features(agent, path):
    resp = agent.test_client().get(path)
    assert resp.status_code == 503
    assert resp.get_json()["ok"] is False


def test_agent_mode_refuses_model_load(agent):
    resp = agent.test_client().post("/api/v2/mcc/load", json={
        "model": "llama3:8b", "backend": "ollama",
        "endpoint": "http://127.0.0.1:11434"})
    assert resp.status_code == 503
