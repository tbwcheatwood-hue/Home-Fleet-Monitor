"""llama.cpp server adapter.

``llama-server`` loads its model at process start, so runtime load/unload is
honestly reported as unsupported instead of faked.
"""

from __future__ import annotations

from typing import Any, ClassVar

from .ollama import http_json


class LlamaCppBackend:
    NAME = "llamacpp"
    DEFAULT_PORT = 8080
    CAPABILITIES: ClassVar[dict[str, bool]] = {
        "load": False, "unload": False, "list": True,
        "restart_required": True}

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or f"http://127.0.0.1:{self.DEFAULT_PORT}").rstrip("/")

    def probe(self, base_url: str | None = None, timeout: float = 2.0) -> dict[str, Any]:
        url = (base_url or self.base_url).rstrip("/")
        result = http_json("GET", f"{url}/health", timeout=timeout)
        if not result.get("ok"):
            return {"ok": False, "backend": self.NAME, "error": result.get("error")}
        return {"ok": True, "backend": self.NAME, "models": 1}

    def list_models(self, base_url: str | None = None) -> dict[str, Any]:
        url = (base_url or self.base_url).rstrip("/")
        result = http_json("GET", f"{url}/v1/models")
        if not result.get("ok"):
            return {"ok": False, "backend": self.NAME, "models": [],
                    "error": result.get("error")}
        payload = result.get("data") if isinstance(result.get("data"), dict) else {}
        raw = payload.get("data")
        models = [{"model": m.get("id"), "size_mib": None, "modified_at": None}
                  for m in (raw if isinstance(raw, list) else [])
                  if isinstance(m, dict)]
        return {"ok": True, "backend": self.NAME, "models": models}

    def load(self, base_url: str | None = None, model: str | None = None) -> dict[str, Any]:
        return {"ok": False, "backend": self.NAME, "model": model,
                "error": "llama.cpp loads its model when the server starts; "
                         "restart the server with a different -m path"}

    def unload(self, base_url: str | None = None, model: str | None = None) -> dict[str, Any]:
        return {"ok": False, "backend": self.NAME, "model": model,
                "error": "llama.cpp cannot unload without stopping the server"}
