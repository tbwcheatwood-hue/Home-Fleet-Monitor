# ruff: noqa: BLE001
"""One fleet registry for the hub, the cockpit and the AI Lab.

The registry owns the peer list, the poll loop and the last-known-good
snapshots. It is local-only: peers are machines the operator configured (or
found on the LAN), polled over plain HTTP, with no cloud service involved.
"""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from ..config import Config

POLL_INTERVAL = 10.0
POLL_TIMEOUT = 3.0
DISCOVERY_PORT = 51015
DISCOVERY_INTERVAL = 15.0
SNAPSHOT_KEYS = ("system", "gpus", "models", "instance", "ai_servers", "fleet")


def default_fetch(url: str, timeout: float = POLL_TIMEOUT) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read().decode("utf-8", errors="replace")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise TypeError("peer did not return a JSON object")
    return data


def node_url(host: str, port: int, path: str = "/api/v2/telemetry") -> str:
    return f"http://{host}:{int(port)}{path}"


def normalise_peer_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep only the UI-relevant parts of a peer payload."""
    out: dict[str, Any] = {"ok": bool(payload.get("ok", True))}
    for key in SNAPSHOT_KEYS:
        if key in payload:
            out[key] = payload[key]
    return out


class FleetRegistry:
    """Peer configuration + polling + last-known-good snapshots."""

    def __init__(self, config: Config, fetch: Callable[..., dict] | None = None,
                 poll_interval: float = POLL_INTERVAL,
                 poll_timeout: float = POLL_TIMEOUT,
                 discovery_enabled: bool = False,
                 discovery_port: int = DISCOVERY_PORT,
                 discovery_interval: float = DISCOVERY_INTERVAL,
                 clock: Callable[[], float] = time.monotonic,
                 sleeper: Callable[[float], None] = time.sleep):
        self.config = config
        self._fetch = fetch or default_fetch
        self._poll_interval = float(poll_interval)
        self._poll_timeout = float(poll_timeout)
        self._clock = clock
        self._sleeper = sleeper
        self._discovery_enabled = bool(discovery_enabled)
        self._discovery_port = int(discovery_port)
        self._discovery_interval = float(discovery_interval)
        self._instance_uuid = uuid.uuid4().hex

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._disco_thread: threading.Thread | None = None
        self._peers: list[dict[str, Any]] = []
        self._status: dict[str, dict[str, Any]] = {}
        self._discovered: dict[str, dict[str, Any]] = {}
        self._last_error: str | None = None
        self._last_poll: float | None = None
        self.local_snapshot: Callable[[], dict[str, Any]] | None = None
        self._load()

    # -- config ---------------------------------------------------------
    @property
    def config_path(self):
        return self.config.fleet_path

    def _load(self) -> None:
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = []
        entries = raw.get("machines") if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            entries = []
        self._peers = [self._normalise_peer(entry) for entry in entries
                       if isinstance(entry, dict) and entry.get("host")]

    def _save(self) -> bool:
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            self.config_path.write_text(json.dumps(self._peers, indent=2),
                                        encoding="utf-8")
            return True
        except OSError:
            return False

    @staticmethod
    def _normalise_peer(entry: dict[str, Any]) -> dict[str, Any]:
        host = str(entry.get("host") or "").strip()
        return {
            "id": str(entry.get("id") or uuid.uuid4().hex[:12]),
            "name": str(entry.get("name") or host or "peer"),
            "host": host,
            "port": int(entry.get("port") or 5000),
            "note": str(entry.get("note") or ""),
            "allow_control": bool(entry.get("allow_control", False)),
            "auto_discovered": bool(entry.get("auto_discovered", False)),
        }

    def add_peer(self, entry: dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(entry, dict):
            return False, "invalid peer entry"
        try:
            peer = self._normalise_peer(entry)
            if not peer["host"]:
                return False, "host is required"
            if not 1 <= peer["port"] <= 65535:
                return False, "port must be between 1 and 65535"
        except (TypeError, ValueError):
            return False, "invalid peer entry"
        with self._lock:
            for index, existing in enumerate(self._peers):
                if existing["id"] == peer["id"] or (
                        existing["host"] == peer["host"]
                        and existing["port"] == peer["port"]):
                    peer["id"] = existing["id"]
                    self._peers[index] = peer
                    self._save()
                    return True, "updated"
            self._peers.append(peer)
            self._save()
        return True, "added"

    def remove_peer(self, node_id: str) -> tuple[bool, str]:
        with self._lock:
            before = len(self._peers)
            self._peers = [p for p in self._peers if p["id"] != node_id]
            removed = len(self._peers) < before
            self._status.pop(node_id, None)
            if removed:
                self._save()
        return removed, ("removed" if removed else "unknown node id")

    # -- polling --------------------------------------------------------
    def _poll_one(self, peer: dict[str, Any]) -> dict[str, Any]:
        started = self._clock()
        try:
            payload = self._fetch(node_url(peer["host"], peer["port"]),
                                  self._poll_timeout)
            if not isinstance(payload, dict):
                raise TypeError("peer did not return a JSON object")
            snapshot = normalise_peer_snapshot(payload)
            return {"online": True, "snapshot": snapshot, "error": None,
                    "last_seen_s": 0.0, "poll_ms": round((self._clock() - started) * 1000, 1)}
        except (urllib.error.URLError, OSError, TypeError, ValueError) as exc:
            return {"online": False, "error": f"{type(exc).__name__}: {exc}",
                    "poll_ms": round((self._clock() - started) * 1000, 1)}

    def refresh(self) -> list[dict[str, Any]]:
        with self._lock:
            peers = [dict(peer) for peer in self._peers]
        results: dict[str, dict[str, Any]] = {}
        for peer in peers:
            result = self._poll_one(peer)
            with self._lock:
                previous = self._status.get(peer["id"], {})
                if not result["online"] and "snapshot" in previous:
                    result["snapshot"] = previous["snapshot"]  # last known good
                    result["stale"] = True
                else:
                    result["stale"] = False
                result["last_seen_s"] = 0.0 if result["online"] else \
                    previous.get("last_seen_s", 0.0) + self._poll_interval
                result["checked_at"] = time.time()
                self._status[peer["id"]] = result
                results[peer["id"]] = dict(result)
        with self._lock:
            self._last_poll = self._clock()
            self._last_error = None
        return self.nodes()

    def nodes(self) -> list[dict[str, Any]]:
        """This machine first, then every configured peer."""
        out: list[dict[str, Any]] = [self._self_node()]
        with self._lock:
            peers = [dict(peer) for peer in self._peers]
            status = {k: dict(v) for k, v in self._status.items()}
        for peer in peers:
            state = status.get(peer["id"], {})
            out.append({
                "id": peer["id"],
                "label": peer["name"],
                "host": peer["host"],
                "port": peer["port"],
                "online": bool(state.get("online", False)),
                "last_seen_s": state.get("last_seen_s"),
                "stale": bool(state.get("stale", False)),
                "error": state.get("error"),
                "snapshot": state.get("snapshot", {}),
                "auto_discovered": peer["auto_discovered"],
                "allow_control": peer["allow_control"],
            })
        return out

    def _self_node(self) -> dict[str, Any]:
        snapshot: dict[str, Any] = {}
        if self.local_snapshot is not None:
            try:
                snapshot = self.local_snapshot() or {}
            except Exception as exc:  # never let a provider break the list
                snapshot = {"error": f"{type(exc).__name__}: {exc}"}
        return {"id": "self",
                "label": self.config.machine_label or snapshot.get("instance", {}).get("label")
                or socket.gethostname(),
                "host": "127.0.0.1", "port": self.config.port, "online": True,
                "last_seen_s": 0.0, "stale": False, "error": None,
                "snapshot": snapshot, "auto_discovered": False,
                "allow_control": False}

    def discovered_peers(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._discovered.values()]

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        if self._poll_thread is not None:
            return
        self._poll_thread = threading.Thread(target=self._loop, name="fleet-poll",
                                             daemon=True)
        self._poll_thread.start()
        if self._discovery_enabled and self._disco_thread is None:
            self._disco_thread = threading.Thread(target=self._disco_loop,
                                                  name="fleet-discovery",
                                                  daemon=True)
            self._disco_thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def alive(self) -> bool:
        return bool(self._poll_thread and self._poll_thread.is_alive())

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception as exc:
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {exc}"
            self._stop.wait(self._poll_interval)

    # -- LAN discovery (optional, non-blocking, same wire format as v3) --
    def _disco_loop(self) -> None:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.settimeout(1.0)
            try:
                sock.bind(("", self._discovery_port))
            except OSError:
                sock.close()
                return
        except OSError:
            return
        payload = json.dumps({"kayock": "fleet-monitor", "uuid": self._instance_uuid,
                              "name": self.config.machine_label or socket.gethostname(),
                              "http_port": self.config.port}).encode()
        while not self._stop.is_set():
            try:
                sock.sendto(payload, ("255.255.255.255", self._discovery_port))
            except OSError:
                pass
            deadline = time.monotonic() + self._discovery_interval
            while not self._stop.is_set() and time.monotonic() < deadline:
                try:
                    data, addr = sock.recvfrom(4096)
                except (TimeoutError, OSError):
                    continue
                try:
                    info = json.loads(data.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if not isinstance(info, dict) or info.get("kayock") != "fleet-monitor":
                    continue
                if info.get("uuid") == self._instance_uuid:
                    continue
                port = int(info.get("http_port") or 0)
                host = addr[0]
                if not (1 <= port <= 65535):
                    continue
                with self._lock:
                    self._discovered[host] = {"host": host, "port": port,
                                              "name": str(info.get("name") or host),
                                              "uuid": str(info.get("uuid") or "")}
        try:
            sock.close()
        except OSError:
            pass


def is_loopback_host(host: str) -> bool:
    parsed = urlparse(f"http://{host}")
    return parsed.hostname in ("127.0.0.1", "localhost", "::1")


__all__ = [
    "FleetRegistry",
    "default_fetch",
    "is_loopback_host",
    "node_url",
    "normalise_peer_snapshot",
]
