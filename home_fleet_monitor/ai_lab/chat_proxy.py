"""AI Lab: one fleet registry plus a local-only chat proxy.

The proxy talks only to loopback or private-LAN endpoints that the operator
configured. It adds no authentication layer and sends nothing to the internet.
Non-streaming requests only; a stream request is rejected with a plain message.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from ..mcc.backends.ollama import is_local_url

DEFAULT_TIMEOUT = 60.0
_CHAT_PATH = "/v1/chat/completions"

#: Common local inference ports. Probing is loopback-only and cached.
LOCAL_PROBES: tuple[tuple[str, str, str, str, str], ...] = (
    ("ollama", "http://127.0.0.1:11434", "/api/tags", "models", "name"),
    ("lmstudio", "http://127.0.0.1:1234", "/v1/models", "data", "id"),
    ("llamacpp", "http://127.0.0.1:8080", "/v1/models", "data", "id"),
    ("vllm", "http://127.0.0.1:8000", "/v1/models", "data", "id"),
)
PROBE_TIMEOUT = 0.35
PROBE_CACHE_SECONDS = 30.0
_probe_lock = threading.Lock()
_probe_cache: dict[str, Any] = {"at": 0.0, "models": []}


def _get_json(url: str, timeout: float = PROBE_TIMEOUT) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:  # noqa: S310 - loopback only
            if int(getattr(resp, "status", 200) or 200) != 200:
                return None
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 - an absent server is the normal case
        return None


def probe_local_models(now: float | None = None) -> list[dict[str, Any]]:
    """List models on the common local ports. Cached, never raises."""
    clock = time.monotonic() if now is None else now
    with _probe_lock:
        fresh = clock - float(_probe_cache.get("at") or 0.0)
        if fresh < PROBE_CACHE_SECONDS:
            return list(_probe_cache.get("models") or [])
        found: list[dict[str, Any]] = []
        for engine, base, path, key, name_key in LOCAL_PROBES:
            payload = _get_json(base + path)
            entries = payload.get(key) if isinstance(payload, dict) else None
            for entry in entries or []:
                name = entry.get(name_key) if isinstance(entry, dict) else entry
                if not name:
                    continue
                found.append({"node": "self", "server": engine,
                              "model": str(name), "state": "available",
                              "vram_mib": None})
        _probe_cache["at"] = clock
        _probe_cache["models"] = found
        return list(found)


def _endpoint_base(url: str) -> str:
    return str(url or "").rstrip("/")


def _port_of(parsed: Any) -> int | None:
    try:
        return parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None


def _chat_url(endpoint: str) -> str:
    base = _endpoint_base(endpoint)
    if base.endswith("/v1/chat/completions"):
        return base
    return base + _CHAT_PATH


def _normalise_model(node_id: str, server: str, entry: Any) -> dict[str, Any] | None:
    if isinstance(entry, str):
        return {"node": node_id, "server": server, "model": entry,
                "state": "unknown", "vram_mib": None}
    if not isinstance(entry, dict):
        return None
    name = entry.get("model") or entry.get("name") or entry.get("id")
    if not name:
        return None
    size = entry.get("vram_mib")
    if size is None:
        size_bytes = entry.get("size")
        if isinstance(size_bytes, (int, float)):
            size = round(size_bytes / (1024 * 1024), 1)
    return {
        "node": node_id,
        "server": server,
        "model": str(name),
        "state": str(entry.get("state") or entry.get("status") or "unknown"),
        "vram_mib": size,
    }


class AiLabService:
    def __init__(self, nodes_provider: Callable[[], list[dict]],
                 endpoints: list[str] | None = None,
                 timeout: float = DEFAULT_TIMEOUT) -> None:
        self._nodes = nodes_provider
        self.endpoints = [_endpoint_base(e) for e in (endpoints or []) if e]
        self.timeout = timeout

    # -- registry ------------------------------------------------------
    def registry(self) -> dict[str, Any]:
        try:
            nodes = self._nodes() or []
        except Exception:
            nodes = []
        models: list[dict[str, Any]] = []
        sources: list[dict[str, Any]] = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            node_id = str(node.get("id") or "unknown")
            snapshot = node.get("snapshot") if isinstance(node.get("snapshot"),
                                                          dict) else {}
            servers = snapshot.get("ai_servers") if isinstance(
                snapshot.get("ai_servers"), dict) else {}
            entries = servers.get("servers") if isinstance(
                servers.get("servers"), list) else []
            sources.append({"node": node_id, "online": bool(node.get("online", True)),
                            "servers": len(entries)})
            for server in entries:
                if not isinstance(server, dict):
                    continue
                server_id = str(server.get("id") or server.get("engine") or "server")
                for model in server.get("models") or []:
                    item = _normalise_model(node_id, server_id, model)
                    if item is not None:
                        models.append(item)
            for model in snapshot.get("models") or []:
                item = _normalise_model(node_id, "reported", model)
                if item is not None:
                    models.append(item)
        seen = {(m["server"], m["model"]) for m in models}
        for item in probe_local_models():
            key = (item["server"], item["model"])
            if key not in seen:
                seen.add(key)
                models.append(item)
        # One row per model per node: a concrete backend label beats the
        # generic "reported" label when the same model is seen twice.
        models.sort(key=lambda m: (str(m.get("server")) == "reported", str(m.get("model"))))
        unique: list[dict[str, Any]] = []
        keys: set[tuple[str, str]] = set()
        for item in models:
            key = (str(item.get("node")), str(item.get("model")))
            if key in keys:
                continue
            keys.add(key)
            unique.append(item)
        return {"ok": True, "models": unique, "sources": sources,
                "endpoints": list(self.endpoints)}

    # -- chat ----------------------------------------------------------
    def health(self) -> dict[str, Any]:
        registry = self.registry()
        return {"ok": True, "models": len(registry["models"]),
                "nodes": len(registry["sources"]),
                "endpoints": len(self.endpoints),
                "streaming": False}

    def _endpoint_allowed(self, endpoint: str) -> bool:
        if not is_local_url(endpoint):
            return False
        if not self.endpoints:
            return True
        target = urlparse(endpoint)
        for item in self.endpoints:
            allowed = urlparse(item)
            if allowed.hostname == target.hostname and \
                    _port_of(allowed) == _port_of(target):
                return True
        return False

    def chat(self, payload: dict[str, Any] | None) -> tuple[dict[str, Any], int]:
        payload = payload or {}
        if payload.get("stream"):
            return ({"ok": False, "message": "streaming is not supported by this "
                     "proxy; send stream=false"}, 400)
        endpoint = str(payload.get("endpoint") or "").strip()
        model = str(payload.get("model") or "").strip()
        messages = payload.get("messages")
        if not endpoint or not model or not isinstance(messages, list) or not messages:
            return ({"ok": False, "message": "endpoint, model and messages are "
                     "required"}, 400)
        if not self._endpoint_allowed(endpoint):
            return ({"ok": False, "message": "endpoint must be a configured local "
                     "or LAN address"}, 400)

        body = {"model": model, "messages": messages, "stream": False}
        if isinstance(payload.get("temperature"), (int, float)):
            body["temperature"] = payload["temperature"]
        data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            _chat_url(endpoint), data=data, method="POST",
            headers={"Content-Type": "application/json",
                     "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                text = response.read(1_000_000).decode("utf-8", "replace")
                try:
                    parsed = json.loads(text)
                except ValueError:
                    return ({"ok": False, "message": "endpoint returned no JSON",
                             "raw": text[:500]}, 502)
                return ({"ok": True, "data": parsed}, 200)
        except urllib.error.HTTPError as exc:
            return ({"ok": False, "message": f"endpoint returned HTTP {exc.code}"},
                    502)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            return ({"ok": False,
                     "message": f"{type(exc).__name__}: {exc}"}, 504)
