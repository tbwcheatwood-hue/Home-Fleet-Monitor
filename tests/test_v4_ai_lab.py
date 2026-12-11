"""v4 AI Lab: registry dedupe, model normalisation and local-only chat guards."""

from __future__ import annotations

from home_fleet_monitor.ai_lab import chat_proxy
from home_fleet_monitor.ai_lab.chat_proxy import AiLabService
from home_fleet_monitor.mcc.backends.ollama import is_local_url


def test_is_local_url_accepts_loopback_private_and_mdns_only():
    assert is_local_url("http://127.0.0.1:11434")
    assert is_local_url("http://localhost:8080")
    assert is_local_url("http://192.168.1.20:8000")
    assert is_local_url("http://rig.local:1234")
    assert not is_local_url("http://example.com:11434")
    assert not is_local_url("ftp://127.0.0.1:11434")
    assert not is_local_url("")


def test_normalise_model_accepts_strings_and_dicts():
    service_entry = chat_proxy._normalise_model("self", "ollama", "llama3:8b")
    assert service_entry == {"node": "self", "server": "ollama",
                             "model": "llama3:8b", "state": "unknown",
                             "vram_mib": None}

    row = chat_proxy._normalise_model("self", "lmstudio", {
        "id": "qwen2.5", "state": "loaded", "size": 4 * 1024 * 1024,
    })
    assert row["model"] == "qwen2.5"
    assert row["state"] == "loaded"
    assert row["vram_mib"] == 4.0


def test_normalise_model_rejects_empty_rows():
    assert chat_proxy._normalise_model("self", "x", None) is None
    assert chat_proxy._normalise_model("self", "x", {}) is None


def test_chat_url_appends_the_standard_path():
    assert chat_proxy._chat_url("http://127.0.0.1:8080") == \
        "http://127.0.0.1:8080/v1/chat/completions"
    assert chat_proxy._chat_url("http://127.0.0.1:8080/v1/chat/completions") == \
        "http://127.0.0.1:8080/v1/chat/completions"


def test_registry_dedupes_by_node_and_model(monkeypatch):
    monkeypatch.setattr(chat_proxy, "probe_local_models", lambda: [
        {"node": "self", "server": "probe", "model": "probed", "state": "available",
         "vram_mib": None},
    ])
    nodes = [{
        "id": "self", "label": "Self", "online": True,
        "snapshot": {
            "ai_servers": {"servers": [{"id": "srv", "models": ["m1"]}]},
            "models": [{"model": "m1"}, {"model": "m2"}],
        },
    }]
    registry = AiLabService(lambda: nodes).registry()
    keys = {(row["node"], row["model"]) for row in registry["models"]}
    assert keys == {("self", "m1"), ("self", "m2"), ("self", "probed")}
    first = next(row for row in registry["models"] if row["model"] == "m1")
    assert first["server"] == "srv"       # concrete server label beats "reported"
    assert registry["sources"][0]["servers"] == 1


def test_registry_survives_a_broken_provider(monkeypatch):
    monkeypatch.setattr(chat_proxy, "probe_local_models", lambda: [])

    def boom():
        raise RuntimeError("registry down")

    registry = AiLabService(boom).registry()
    assert registry["models"] == []
    assert registry["sources"] == []


def test_chat_rejects_streaming_and_incomplete_requests():
    service = AiLabService(lambda: [])
    body, status = service.chat({"stream": True})
    assert status == 400 and "streaming" in body["message"]
    body, status = service.chat({})
    assert status == 400 and "required" in body["message"]


def test_chat_rejects_non_local_and_unlisted_endpoints():
    service = AiLabService(lambda: [])
    body, status = service.chat({
        "endpoint": "http://example.com:11434", "model": "m",
        "messages": [{"role": "user", "content": "hi"}],
    })
    assert status == 400 and "local" in body["message"]

    listed = AiLabService(lambda: [], endpoints=["http://127.0.0.1:11434"])
    body, status = listed.chat({
        "endpoint": "http://127.0.0.1:8080", "model": "m",
        "messages": [{"role": "user", "content": "hi"}],
    })
    assert status == 400 and "configured" in body["message"]


def test_health_counts_registry_models(monkeypatch):
    monkeypatch.setattr(chat_proxy, "probe_local_models", lambda: [
        {"node": "self", "server": "probe", "model": "m", "state": "available",
         "vram_mib": None},
    ])
    health = AiLabService(lambda: []).health()
    assert health["ok"] is True
    assert health["models"] == 1
    assert health["streaming"] is False
