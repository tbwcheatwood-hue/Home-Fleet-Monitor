"""Ollama adapter (native API). Local/LAN endpoints only."""

from __future__ import annotations

import ipaddress
import json
import urllib.error
import urllib.request
from typing import Any, ClassVar
from urllib.parse import urlparse


def is_local_url(url: str) -> bool:
    """True for loopback, private LAN or ``*.local`` HTTP(S) endpoints."""
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def http_json(method: str, url: str, payload: Any = None,
              timeout: float = 2.0) -> dict[str, Any]:
    """Small JSON helper. Never raises; never leaves the local network."""
    if not is_local_url(url):
        return {"ok": False, "error": "refusing non-local endpoint"}
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method,
                                     headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(262144).decode("utf-8", "replace")
            parsed: Any = {}
            if body:
                try:
                    parsed = json.loads(body)
                except ValueError:
                    parsed = {"raw": body[:500]}
            return {"ok": True, "status": getattr(response, "status", 200),
                    "data": parsed}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": exc.code, "error": f"HTTP {exc.code}"}
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


class OllamaBackend:
    NAME = "ollama"
    DEFAULT_PORT = 11434
    CAPABILITIES: ClassVar[dict[str, bool]] = {
        "load": True, "unload": True, "list": True,
        "restart_required": False}

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or f"http://127.0.0.1:{self.DEFAULT_PORT}").rstrip("/")

    def _url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    def probe(self, base_url: str | None = None, timeout: float = 2.0) -> dict[str, Any]:
        url = (base_url or self.base_url).rstrip("/")
        result = http_json("GET", f"{url}/api/tags", timeout=timeout)
        if not result.get("ok"):
            return {"ok": False, "backend": self.NAME, "error": result.get("error")}
        models = result["data"].get("models") if isinstance(result["data"], dict) else None
        return {"ok": True, "backend": self.NAME,
                "models": len(models) if isinstance(models, list) else 0}

    def list_models(self, base_url: str | None = None) -> dict[str, Any]:
        url = (base_url or self.base_url).rstrip("/")
        result = http_json("GET", f"{url}/api/tags")
        if not result.get("ok"):
            return {"ok": False, "backend": self.NAME,
                    "models": [], "error": result.get("error")}
        raw = result["data"].get("models") if isinstance(result["data"], dict) else []
        models = []
        for entry in raw if isinstance(raw, list) else []:
            if not isinstance(entry, dict):
                continue
            size = entry.get("size")
            models.append({
                "model": entry.get("name") or entry.get("model"),
                "size_mib": round(size / (1024 * 1024), 1) if isinstance(size, (int, float)) else None,
                "modified_at": entry.get("modified_at"),
            })
        return {"ok": True, "backend": self.NAME, "models": models}

    def load(self, base_url: str | None = None, model: str | None = None) -> dict[str, Any]:
        if not model:
            return {"ok": False, "backend": self.NAME, "error": "model is required"}
        url = (base_url or self.base_url).rstrip("/")
        result = http_json("POST", f"{url}/api/generate",
                           {"model": model, "prompt": "", "keep_alive": "5m"},
                           timeout=120.0)
        return {"ok": bool(result.get("ok")), "backend": self.NAME,
                "model": model, "error": result.get("error")}

    def unload(self, base_url: str | None = None, model: str | None = None) -> dict[str, Any]:
        if not model:
            return {"ok": False, "backend": self.NAME, "error": "model is required"}
        url = (base_url or self.base_url).rstrip("/")
        result = http_json("POST", f"{url}/api/generate",
                           {"model": model, "keep_alive": 0}, timeout=30.0)
        return {"ok": bool(result.get("ok")), "backend": self.NAME,
                "model": model, "error": result.get("error")}
