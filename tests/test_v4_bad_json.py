"""Malformed JSON bodies must answer 400, never 500.

Every mutating route reads named fields out of the request body. A body that is
valid JSON but not an object (a string, number, boolean or array) used to reach
``payload.get(...)`` and raise ``AttributeError``/``TypeError``, which Flask
turned into an HTML HTTP 500 plus a logged traceback. These tests pin the body
coercion at the API boundary and the matching service guards.
"""

from __future__ import annotations

import pytest

from home_fleet_monitor.config import Config
from home_fleet_monitor.main import create_app

#: Valid JSON that is not a JSON object.
NON_OBJECT_BODIES = ('"text"', "1", "[1]", "true", "null")

#: Every route that takes a JSON body. ``{dev}`` and ``{rack}`` are filled in by
#: the fixture so the request reaches the body handling, not a 404.
MUTATING_ROUTES = (
    ("post", "/api/v2/config"),
    ("post", "/api/v2/mcc/load"),
    ("post", "/api/v2/mcc/fit"),
    ("post", "/api/v2/nodes"),
    ("post", "/api/v2/history/config"),
    ("post", "/api/v2/diagnostics/report"),
    ("post", "/api/v2/ai-lab/chat"),
    ("put", "/api/v2/topology/settings"),
    ("post", "/api/v2/topology/scans"),
    ("post", "/api/v2/topology/devices"),
    ("put", "/api/v2/topology/devices/{dev}"),
    ("post", "/api/v2/topology/devices/{dev}/position"),
    ("put", "/api/v2/topology/devices/{dev}/doc"),
    ("post", "/api/v2/topology/devices/{dev}/doc/regenerate"),
    ("post", "/api/v2/topology/devices/{dev}/save-preset"),
    ("post", "/api/v2/topology/devices/{dev}/apply-preset"),
    ("post", "/api/v2/topology/devices/{dev}/reset-name"),
    ("post", "/api/v2/topology/devices/from-preset"),
    ("post", "/api/v2/topology/links"),
    ("post", "/api/v2/topology/racks"),
    ("post", "/api/v2/topology/racks/{rack}/mounts"),
    ("post", "/api/v2/topology/racks/import-links"),
    ("post", "/api/v2/topology/cables"),
    ("post", "/api/v2/topology/presets"),
    ("post", "/api/v2/topology/presets/import"),
    ("post", "/api/v2/topology/arrangements"),
    ("post", "/api/v2/topology/arrangements/import"),
    ("post", "/api/v2/topology/arrangements/apply"),
    ("post", "/api/v2/topology/naming/rerun"),
    ("post", "/mcp"),
)


@pytest.fixture(scope="module")
def app_client(tmp_path_factory):
    root = tmp_path_factory.mktemp("bad_json")
    cfg = Config(data_dir=root, machine_label="Bad JSON Rig",
                 port=5096, history_enabled=True)
    cfg.ensure_dirs()
    app = create_app(mode="hub", config=cfg, start_threads=False, self_port=5096)
    client = app.test_client()
    device = client.post("/api/v2/topology/devices",
                         json={"name": "Bad JSON Device"}).get_json()["device"]["id"]
    rack = client.post("/api/v2/topology/racks",
                       json={"name": "Bad JSON Rack", "units": 42}).get_json()["rack"]["id"]
    yield client, device, rack
    state = app.extensions["hfm_state"]
    if state.history is not None:
        state.history.close()
    if getattr(state, "topology", None) is not None:
        state.topology.close()


@pytest.mark.parametrize("body", NON_OBJECT_BODIES)
def test_mutating_routes_never_500_on_non_object_json(app_client, body):
    client, device, rack = app_client
    for method, template in MUTATING_ROUTES:
        path = template.format(dev=device, rack=rack)
        resp = getattr(client, method)(path, data=body,
                                       content_type="application/json")
        assert resp.status_code < 500, (
            f"{method.upper()} {path} with body {body} returned "
            f"{resp.status_code}"
        )


def test_mcc_evaluate_rejects_non_object():
    from home_fleet_monitor.mcc.manager import MccManager

    with pytest.raises(ValueError):
        MccManager(lambda: []).evaluate("text")  # type: ignore[arg-type]


def test_diagnostics_report_accepts_non_object():
    from home_fleet_monitor.diagnostics.checks import DiagnosticsService

    report = DiagnosticsService(lambda: None).report("text")  # type: ignore[arg-type]
    assert report["signal"]["has_telemetry"] is False


def test_topology_service_rejects_non_object_payloads(tmp_path):
    from home_fleet_monitor.topology.service import TopologyService

    service = TopologyService(tmp_path / "topology.sqlite3")
    try:
        assert service.create_manual("text") == (None, "device must be an object")  # type: ignore[arg-type]
        assert service.create_rack(1)[0] is None  # type: ignore[arg-type]
        assert service.create_cable("nope")[0] is None  # type: ignore[arg-type]
        assert service.add_link([1])[0] is None  # type: ignore[arg-type]
        assert service.create_from_preset("x")[0] is None  # type: ignore[arg-type]
    finally:
        service.close()


def test_fleet_registry_rejects_non_object_peer(tmp_path):
    from home_fleet_monitor.fleet.discovery import FleetRegistry

    cfg = Config(data_dir=tmp_path)
    cfg.ensure_dirs()
    registry = FleetRegistry(cfg)
    ok, message = registry.add_peer("peer")  # type: ignore[arg-type]
    assert ok is False
    assert message == "invalid peer entry"
