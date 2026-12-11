"""Tests for the MCC smart VRAM-fit evaluator, manager and HTTP API."""

from __future__ import annotations

import types

import pytest
from flask import Flask

from home_fleet_monitor.api.mcc import create_blueprint
from home_fleet_monitor.mcc.fit import (
    DEFAULT_KV_MIB_PER_1K_TOKENS,
    RUNTIME_OVERHEAD_MIB,
    estimate_required_mib,
    evaluate_fit,
)
from home_fleet_monitor.mcc.manager import MccManager

MODEL_MIB = 4000


def node(node_id: str, total: float | None = 14000.0,
         used: float | None = 7000.0, online: bool = True,
         gpu_name: str = "Test GPU") -> dict:
    gpu = {"index": 0, "name": gpu_name, "vendor": "test",
           "mem_total_mib": total, "mem_used_mib": used}
    return {"id": node_id, "label": node_id, "online": online,
            "snapshot": {"gpus": [gpu]}}


def fit_request(**overrides) -> dict:
    payload = {"model_size_mib": MODEL_MIB, "context_tokens": 8192,
               "kv_mib_per_1k_tokens": DEFAULT_KV_MIB_PER_1K_TOKENS}
    payload.update(overrides)
    return payload


def with_free(free_mib: float) -> dict:
    total = 10_000.0
    return node("rig", total=total, used=total - free_mib)


def test_required_estimate_includes_kv_and_overhead():
    required = estimate_required_mib(MODEL_MIB, 8192, 120)
    assert required == pytest.approx(MODEL_MIB + 8192 / 1000 * 120
                                     + RUNTIME_OVERHEAD_MIB)


def test_fits_tight_and_oom_risk_boundaries():
    required = estimate_required_mib(MODEL_MIB)

    fits = evaluate_fit(fit_request(), [with_free(required + 2000)])
    assert fits["status"] == "fits"
    assert fits["per_node"][0]["status"] == "fits"
    assert fits["headroom_mib"] == pytest.approx(2000, abs=0.2)
    assert fits["recommended_node"] == "rig"

    tight = evaluate_fit(fit_request(), [with_free(required + 100)])
    assert tight["status"] == "tight"
    assert tight["per_node"][0]["status"] == "tight"

    oom = evaluate_fit(fit_request(), [with_free(required - 500)])
    assert oom["status"] == "oom_risk"
    assert oom["headroom_mib"] == pytest.approx(-500, abs=0.2)
    assert oom["recommended_node"] is None


def test_kv_cache_scales_with_context():
    small = evaluate_fit(fit_request(context_tokens=8192), [with_free(40000)])
    large = evaluate_fit(fit_request(context_tokens=32768), [with_free(40000)])
    delta = 32768 / 1000 * DEFAULT_KV_MIB_PER_1K_TOKENS - 8192 / 1000 * DEFAULT_KV_MIB_PER_1K_TOKENS
    assert large["required_mib"] - small["required_mib"] == pytest.approx(delta, abs=0.2)
    assert large["context_tokens"] == 32768


def test_offline_and_unknown_memory_nodes_are_honest():
    offline = evaluate_fit(fit_request(), [node("down", online=False)])
    assert offline["status"] == "offline"
    assert offline["per_node"][0]["headroom_mib"] is None

    unknown = evaluate_fit(fit_request(),
                          [node("blind", total=None, used=None)])
    assert unknown["status"] == "unknown"
    assert unknown["per_node"][0]["free_mib"] is None

    empty = evaluate_fit(fit_request(), [])
    assert empty["status"] == "unknown"
    assert empty["per_node"] == []


def test_recommended_node_prefers_largest_headroom():
    nodes = [
        node("small", total=10_000.0, used=6000.0),
        node("big", total=24_000.0, used=4000.0),
    ]
    result = evaluate_fit(fit_request(), nodes)
    assert result["recommended_node"] == "big"
    assert result["status"] == "fits"
    assert result["per_node"][0]["node"] == "small"


def test_node_filter_and_multi_gpu():
    many = {"id": "multi", "online": True, "snapshot": {"gpus": [
        {"index": 0, "name": "A", "mem_total_mib": 8000.0,
         "mem_used_mib": 7000.0},
        {"index": 1, "name": "B", "mem_total_mib": 16000.0,
         "mem_used_mib": 1000.0},
    ]}}
    result = evaluate_fit(fit_request(nodes=["multi"]), [many, node("other")])
    assert len(result["per_node"]) == 2
    assert result["recommended_node"] == "multi"
    assert {entry["gpu"] for entry in result["per_node"]} == {"A", "B"}


def test_missing_model_size_is_rejected():
    with pytest.raises(ValueError):
        evaluate_fit({}, [node("rig")])


def test_manager_cards_and_strip():
    manager = MccManager(lambda: [node("rig", total=8000.0, used=1000.0),
                                  node("off", online=False)])
    cards = manager.cards()
    assert cards[0]["node"] == "rig"
    assert cards[0]["usable"] is True
    strip = manager.strip()
    assert strip["ok"] is True
    assert strip["usable_count"] == 1
    assert any(not item["usable"] for item in strip["nodes"])


def test_manager_survives_broken_provider():
    def boom():
        raise RuntimeError("registry down")

    manager = MccManager(boom)
    assert manager.cards() == []
    assert manager.strip()["nodes"] == []


def test_mcc_api_roundtrip():
    manager = MccManager(lambda: [node("rig", total=24_000.0, used=4000.0)])
    state = types.SimpleNamespace(mcc=manager, history=None,
                                  diagnostics=None, ai_lab=None, config=None)
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(state))
    client = app.test_client()

    cards = client.get("/api/v2/mcc/cards")
    assert cards.status_code == 200
    assert cards.get_json()["cards"][0]["node"] == "rig"

    strip = client.get("/api/v2/mcc/fit/strip").get_json()
    assert strip["usable_count"] == 1

    response = client.post("/api/v2/mcc/fit", json=fit_request())
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["status"] == "fits"
    assert body["recommended_node"] == "rig"

    bad = client.post("/api/v2/mcc/fit", json={"model_size_mib": "big"})
    assert bad.status_code == 400
    assert bad.get_json()["ok"] is False

    agent_state = types.SimpleNamespace(mcc=None)
    agent_app = Flask(__name__)
    agent_app.register_blueprint(create_blueprint(agent_state))
    assert agent_app.test_client().get("/api/v2/mcc/cards").status_code == 503
