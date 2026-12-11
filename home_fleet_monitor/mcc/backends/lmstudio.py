"""LM Studio adapter (OpenAI-compatible + local management API)."""

from __future__ import annotations

from typing import Any, ClassVar

from .ollama import http_json


class LMStudioBackend:
    NAME = "lmstudio"
    DEFAULT_PORT = 1234
    CAPABILITIES: ClassVar[dict[str, bool]] = {
        "load": True, "unload": True, "list": True,
        "restart_required": False}

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or f"http://127.0.0.1:{self.DEFAULT_PORT}").rstrip("/")

    def probe(self, base_url: str | None = None, timeout: float = 2.0) -> dict[str, Any]:
        url = (base_url or self.base_url).rstrip("/")
        result = http_json("GET", f"{url}/v1/models", timeout=timeout)
        if not result.get("ok"):
            return {"ok": False, "backend": self.NAME, "error": result.get("error")}
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        models = data.get("data")
        return {"ok": True, "backend": self.NAME,
                "models": len(models) if isinstance(models, list) else 0}

    def list_models(self, base_url: str | None = None) -> dict[str, Any]:
        url = (base_url or self.base_url).rstrip("/")
        result = http_json("GET", f"{url}/v1/models")
        if not result.get("ok"):
            return {"ok": False, "backend": self.NAME, "models": [],
                    "error": result.get("error")}
        payload = result.get("data") if isinstance(result.get("data"), dict) else {}
        raw = payload.get("data")
        models = [{"model": m.get("id"), "size_mib": None,
                   "modified_at": None}
                  for m in (raw if isinstance(raw, list) else [])
                  if isinstance(m, dict)]
        return {"ok": True, "backend": self.NAME, "models": models}

    def load(self, base_url: str | None = None, model: str | None = None) -> dict[str, Any]:
        if not model:
            return {"ok": False, "backend": self.NAME, "error": "model is required"}
        url = (base_url or self.base_url).rstrip("/")
        result = http_json("POST", f"{url}/api/v0/models/load", {"model": model},
                           timeout=120.0)
        return {"ok": bool(result.get("ok")), "backend": self.NAME, "model": model,
                "error": result.get("error")}

    def unload(self, base_url: str | None = None, model: str | None = None) -> dict[str, Any]:
        if not model:
            return {"ok": False, "backend": self.NAME, "error": "model is required"}
        url = (base_url or self.base_url).rstrip("/")
        result = http_json("POST", f"{url}/api/v0/models/unload", {"model": model},
                           timeout=30.0)
        return {"ok": bool(result.get("ok")), "backend": self.NAME, "model": model,
                "error": result.get("error")}
