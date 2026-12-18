"""Orchestrates the homelab map. Fleet registry files are never written."""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import scanners
from .arrangements import LAYOUT_IDS, arrange, builtin_layouts
from .logic import (
    CABLE_KINDS,
    CONNECTIONS,
    FACEPLATES,
    KINDS,
    LINK_KINDS,
    apply_fleet,
    blank_device,
    cable_color,
    clean_id,
    compact_metrics,
    export_markdown,
    faceplate_ports,
    flag,
    fleet_health,
    generate_auto,
    grid_position,
    interpret_probe,
    is_probe_target,
    match_device,
    match_fleet,
    matching_alerts,
    merge_row,
    norm_ip,
    norm_mac,
    normalise_manual,
    plan_cidrs,
    resolve_id,
    scrub_meta,
    scrub_text,
    validate_mount,
)
from .naming import decorate_observation, name_is_manual
from .presets import (
    BUILTIN_IDS,
    apply_preset_fields,
    builtin_by_id,
    builtin_presets,
    normalise_custom,
    preset_from_device,
)
from .store import TopologyStore

_LOG = logging.getLogger("home_fleet_monitor.topology")

_BOOL_SETTINGS = (
    "lan", "docker", "proxmox", "iot", "tailscale", "ai", "probes", "mcp_enabled",
)
_DEFAULTS = {
    "lan": False, "docker": False, "proxmox": False, "iot": False,
    "tailscale": False, "ai": False,
    "probes": True, "mcp_enabled": False, "lan_cidrs": "", "ai_endpoints": "",
}


class TopologyService:
    def __init__(self, db_path: str | Path,
                 nodes_provider: Callable[[], list[dict]] | None = None,
                 checks_provider: Callable[[], list[dict]] | None = None):
        self.store = TopologyStore(Path(db_path))
        self._nodes = nodes_provider or (lambda: [])
        self._checks = checks_provider or (lambda: [])
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._busy: set[str] = set()
        self._busy_lock = threading.Lock()
        self.scanners = {
            "lan": scanners.run_lan,
            "docker": scanners.run_docker,
            "proxmox": scanners.run_proxmox,
            "iot": scanners.run_iot,
            "tailscale": scanners.run_tailscale,
            "ai": scanners.run_ai,
            "names": scanners.browse_service_names,
        }

    def close(self) -> None:
        self._stop.set()
        for thread in list(self._threads):
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=1.5)
        self._threads = []
        self.store.close()

    def start(self, stop: threading.Event | None = None) -> None:
        if stop is not None:
            self._stop = stop
        if self._threads:
            return
        self._threads = [
            threading.Thread(target=self._probe_loop, name="hfm-topo-probe", daemon=True),
            threading.Thread(target=self._import_loop, name="hfm-topo-import", daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def settings(self) -> dict[str, Any]:
        raw = self.store.settings_map()
        data = dict(_DEFAULTS)
        for key in _BOOL_SETTINGS:
            if key in raw:
                data[key] = raw[key].lower() in {"1", "true", "yes", "on"}
        if "lan_cidrs" in raw:
            data["lan_cidrs"] = raw["lan_cidrs"][:200]
        if "ai_endpoints" in raw:
            data["ai_endpoints"] = raw["ai_endpoints"][:500]
        return data

    def update_settings(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if not isinstance(payload, dict):
            return None, "settings must be an object"
        current = self.settings()
        for key in _BOOL_SETTINGS:
            if key in payload:
                current[key] = bool(payload[key])
                self.store.set_setting(key, "1" if current[key] else "0")
        if "lan_cidrs" in payload:
            text = str(payload.get("lan_cidrs") or "").strip()
            if text:
                parts = [part.strip() for part in text.split(",") if part.strip()]
                plan = plan_cidrs(parts)
                if plan.get("error"):
                    return None, str(plan["error"])
                text = ",".join(plan["networks"])
            current["lan_cidrs"] = text
            self.store.set_setting("lan_cidrs", text)
        if "ai_endpoints" in payload:
            urls = [part.strip() for part in str(payload.get("ai_endpoints") or "").split(",") if part.strip()]
            if len(urls) > 8:
                return None, "at most 8 AI endpoints"
            for url in urls:
                if not scanners.is_local_http(url):
                    return None, "AI endpoints must be private or loopback URLs"
            current["ai_endpoints"] = ",".join(urls)[:500]
            self.store.set_setting("ai_endpoints", current["ai_endpoints"])
        return current, ""

    def importer_status(self) -> dict[str, bool]:
        return {
            "docker_cli": shutil.which("docker") is not None,
            "proxmox_configured": bool(os.environ.get("HFM_PROXMOX_HOST")),
            "zigbee_configured": bool(os.environ.get("HFM_ZIGBEE_URL")),
            "zwave_configured": bool(os.environ.get("HFM_ZWAVE_URL")),
            "tailscale_cli": shutil.which("tailscale") is not None,
        }

    def mcp_enabled(self) -> bool:
        raw = os.environ.get("HFM_MCP_ENABLED", "").strip().lower()
        if raw in {"0", "false", "no", "off"}:
            return False
        if raw in {"1", "true", "yes", "on"}:
            return True
        return bool(self.settings().get("mcp_enabled"))

    def sync_fleet(self) -> int:
        nodes = self._fleet_nodes()
        written = 0
        with self._lock:
            devices = self.store.list_devices()
            for node in nodes:
                if not isinstance(node, dict) or not node.get("id"):
                    continue
                match = match_fleet(devices, node)
                row = apply_fleet(match, node, index=len(devices))
                saved = self.store.save_device(row)
                devices = [item for item in devices if item["id"] != saved["id"]]
                devices.append(saved)
                written += 1
        return written

    def graph(self, *, subnet: str = "", vlan: str = "", site: str = "",
              connection: str = "", include_hidden: bool = False) -> dict[str, Any]:
        self.sync_fleet()
        devices = self.store.list_devices()
        links = self.store.list_links()
        nodes = {str(node.get("id")): node for node in self._fleet_nodes() if node.get("id")}
        checks = self._check_list()
        visible = [device for device in devices if include_hidden or not flag(device, "hidden")]
        facets = {
            "subnets": sorted({device.get("subnet") or "" for device in visible if device.get("subnet")}),
            "vlans": sorted({device.get("vlan") or "" for device in visible if device.get("vlan")}),
            "sites": sorted({device.get("site") or "" for device in visible if device.get("site")}),
            "connections": sorted({device.get("connection") or "lan" for device in visible}),
        }

        def _keep(device: dict) -> bool:
            if subnet and device.get("subnet") != subnet:
                return False
            if vlan and device.get("vlan") != vlan:
                return False
            if site and device.get("site") != site:
                return False
            if connection and device.get("connection") != connection:
                return False
            return True

        shown = [device for device in visible if _keep(device)]
        shown_ids = {device["id"] for device in shown}
        public = [self._public_device(device, nodes, checks) for device in shown]
        public_links = [
            self._public_link(link) for link in links
            if link.get("src_id") in shown_ids and link.get("dst_id") in shown_ids
        ]
        hidden_count = sum(1 for device in devices if flag(device, "hidden"))
        return {"ok": True, "devices": public, "links": public_links, "facets": facets,
                "hidden": hidden_count}

    def get_device(self, device_id: str) -> dict[str, Any] | None:
        self.sync_fleet()
        device = self.store.get_device(device_id)
        if device is None:
            return None
        return self._detail(device)

    def get_by_fleet(self, fleet_id: str) -> dict[str, Any] | None:
        self.sync_fleet()
        device = self.store.find_by_fleet(fleet_id)
        if device is None:
            return None
        return self._detail(device)

    def create_manual(self, payload: dict[str, Any]) -> tuple[dict | None, str]:
        if not isinstance(payload, dict):
            return None, "device must be an object"
        name = str(payload.get("name") or "").strip()
        if not name:
            return None, "name is required"
        ip = norm_ip(payload.get("ip"))
        if payload.get("ip") and not ip:
            return None, "ip is not a valid address"
        observed = blank_device(
            id=payload.get("id") or f"manual-{name}",
            name=name,
            kind=payload.get("kind") or "host",
            source="manual",
            protected=1,
            name_locked=1,
            ip=ip,
            mac=payload.get("mac") or "",
            hostname=str(payload.get("hostname") or "")[:80],
            vlan=str(payload.get("vlan") or "")[:32],
            site=str(payload.get("site") or "")[:40],
            subnet=str(payload.get("subnet") or "")[:40],
            connection=payload.get("connection") or "lan",
        )
        with self._lock:
            devices = self.store.list_devices()
            match = match_device(devices, observed)
            if match is None:
                observed["pos_x"], observed["pos_y"] = grid_position(len(devices))
                saved = self.store.save_device(observed)
            else:
                match["protected"] = 1
                match["name"] = name
                match["name_locked"] = 1
                match["name_source"] = "manual"
                if observed.get("kind") in KINDS:
                    match["kind"] = observed["kind"]
                if ip:
                    match["ip"] = ip
                if observed.get("mac"):
                    match["mac"] = observed["mac"]
                for key in ("vlan", "site", "subnet", "connection", "hostname"):
                    if observed.get(key):
                        match[key] = observed[key]
                if match.get("source") != "fleet":
                    match["source"] = "manual"
                saved = self.store.save_device(match)
        detail = self._detail(saved)
        return detail, ""

    def update_device(self, device_id: str, payload: dict[str, Any]) -> tuple[dict | None, str]:
        device = self.store.get_device(device_id)
        if device is None:
            return None, "device not found"
        if not isinstance(payload, dict):
            return None, "device must be an object"
        fleet_owned = device.get("source") == "fleet" or bool(device.get("fleet_node_id"))
        if "name" in payload:
            name = str(payload.get("name") or "").strip()
            if not name:
                return None, "name cannot be empty"
            device["name"] = name[:80]
            device["name_locked"] = 1
            device["name_source"] = "manual"
        if "kind" in payload:
            if payload["kind"] not in KINDS:
                return None, "unknown kind"
            device["kind"] = payload["kind"]
        if "connection" in payload:
            if payload["connection"] not in CONNECTIONS:
                return None, "unknown connection"
            device["connection"] = payload["connection"]
        if "ip" in payload and not fleet_owned:
            ip = norm_ip(payload.get("ip"))
            if payload.get("ip") and not ip:
                return None, "ip is not a valid address"
            device["ip"] = ip
            if not device.get("subnet"):
                device["subnet"] = ""
        for key in ("vlan", "site", "subnet", "vendor", "model", "os_name", "cpu", "disk"):
            if key in payload:
                device[key] = str(payload.get(key) or "")[:80]
        if "hostname" in payload and device.get("source") != "fleet":
            device["hostname"] = str(payload.get("hostname") or "")[:80]
        if "mac" in payload:
            device["mac"] = norm_mac(payload.get("mac"))
        if "hidden" in payload:
            device["hidden"] = 1 if payload.get("hidden") else 0
        if "locked" in payload or "pos_locked" in payload:
            device["pos_locked"] = 1 if payload.get("pos_locked", payload.get("locked")) else 0
        if "x" in payload or "y" in payload:
            try:
                device["pos_x"] = _coord(payload.get("x", device.get("pos_x")))
                device["pos_y"] = _coord(payload.get("y", device.get("pos_y")))
            except ValueError as exc:
                return None, str(exc)
            if "locked" not in payload and "pos_locked" not in payload:
                device["pos_locked"] = 1
        device["meta"] = scrub_meta(device.get("meta") or {})
        saved = self.store.save_device(device)
        return self._detail(saved), ""

    def set_position(self, device_id: str, x: Any, y: Any, locked: bool = True) -> tuple[dict | None, str]:
        device = self.store.get_device(device_id)
        if device is None:
            return None, "device not found"
        try:
            device["pos_x"] = _coord(x)
            device["pos_y"] = _coord(y)
        except ValueError as exc:
            return None, str(exc)
        device["pos_locked"] = 1 if locked else 0
        saved = self.store.save_device(device)
        return self._public_device(saved, self._node_index(), self._check_list()), ""

    def list_presets(self) -> list[dict[str, Any]]:
        custom = []
        for row in self.store.list_presets():
            if row.get("id") in BUILTIN_IDS:
                continue
            custom.append(normalise_custom(row, str(row.get("id") or ""), str(row.get("name") or "custom")))
        return builtin_presets() + custom

    def export_presets(self) -> list[dict[str, Any]]:
        return [preset for preset in self.list_presets() if not preset.get("builtin")]

    def import_presets(self, payload: dict[str, Any]) -> tuple[dict | None, str]:
        rows = payload.get("presets") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return None, "presets must be a list"
        saved = skipped = 0
        for row in rows[:40]:
            if not isinstance(row, dict) or row.get("builtin"):
                skipped += 1
                continue
            name = str(row.get("name") or "").strip()
            preset_id = clean_id(row.get("id") or f"custom-{name}", "custom-preset")
            if not name or preset_id in BUILTIN_IDS:
                skipped += 1
                continue
            self.store.save_preset(normalise_custom(row, preset_id, name))
            saved += 1
        return {"saved": saved, "skipped": skipped}, ""

    def delete_preset(self, preset_id: str) -> tuple[bool, str]:
        if preset_id in BUILTIN_IDS:
            return False, "built-in presets stay"
        if self.store.get_preset(preset_id) is None:
            return False, "preset not found"
        self.store.delete_preset(preset_id)
        return True, ""

    def apply_preset_to(self, device_id: str, preset_id: str) -> tuple[dict | None, str]:
        preset = self._find_preset(preset_id)
        if preset is None:
            return None, "preset not found"
        device = self.store.get_device(device_id)
        if device is None:
            return None, "device not found"
        saved = self.store.save_device(apply_preset_fields(device, preset))
        return self._detail(saved), ""

    def create_from_preset(self, payload: dict[str, Any]) -> tuple[dict | None, str]:
        if not isinstance(payload, dict):
            return None, "device must be an object"
        name = str(payload.get("name") or "").strip()
        if not name:
            return None, "name is required"
        preset = self._find_preset(str(payload.get("preset_id") or ""))
        if preset is None:
            return None, "preset not found"
        ip = norm_ip(payload.get("ip"))
        if payload.get("ip") and not ip:
            return None, "ip is not a valid address"
        hostname = str(payload.get("hostname") or "")[:80]
        observed = blank_device(
            id=f"manual-{clean_id(name, 'node')}",
            name=name,
            kind=preset.get("kind") or "host",
            source="manual",
            protected=1,
            name_locked=1,
            ip=ip,
            hostname=hostname,
            connection=preset.get("connection") or "lan",
        )
        with self._lock:
            devices = self.store.list_devices()
            match = match_device(devices, observed)
            if match is None:
                observed["pos_x"], observed["pos_y"] = grid_position(len(devices))
                saved = self.store.save_device(observed)
            else:
                if ip and not match.get("ip"):
                    match["ip"] = ip
                if hostname and not match.get("hostname"):
                    match["hostname"] = hostname
                saved = self.store.save_device(match)
        return self.apply_preset_to(saved["id"], str(preset.get("id") or ""))

    def save_as_preset(self, device_id: str, name: str) -> tuple[dict | None, str]:
        device = self.store.get_device(device_id)
        if device is None:
            return None, "device not found"
        label = str(name or "").strip()
        if not label:
            return None, "name is required"
        preset_id = clean_id(f"custom-{label}", "custom-preset")
        if preset_id in BUILTIN_IDS:
            return None, "that name is reserved"
        body = preset_from_device(device, label, preset_id)
        self.store.save_preset(body)
        return body, ""

    def list_arrangements(self) -> list[dict[str, Any]]:
        custom = [
            {"id": row.get("id"), "name": row.get("name") or row.get("id"), "builtin": False}
            for row in self.store.list_arrangements()
            if row.get("id") not in LAYOUT_IDS
        ]
        return builtin_layouts() + custom

    def export_arrangements(self) -> list[dict[str, Any]]:
        return [row for row in self.store.list_arrangements() if row.get("id") not in LAYOUT_IDS]

    def save_arrangement(self, payload: dict[str, Any]) -> tuple[dict | None, str]:
        if not isinstance(payload, dict):
            return None, "arrangement must be an object"
        name = str(payload.get("name") or "").strip()
        if not name:
            return None, "name is required"
        arrangement_id = clean_id(payload.get("id") or f"layout-{name}", "layout")
        if arrangement_id in LAYOUT_IDS:
            return None, "that name is reserved"
        body = _arrangement_body(payload, arrangement_id, name, self.store.list_devices())
        saved = self.store.save_arrangement(body)
        return {"id": saved.get("id"), "name": saved.get("name"), "builtin": False}, ""

    def import_arrangements(self, payload: dict[str, Any]) -> tuple[dict | None, str]:
        rows = payload.get("arrangements") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return None, "arrangements must be a list"
        saved = skipped = 0
        devices = self.store.list_devices()
        for row in rows[:40]:
            if not isinstance(row, dict) or row.get("builtin"):
                skipped += 1
                continue
            name = str(row.get("name") or "").strip()
            arrangement_id = clean_id(row.get("id") or f"layout-{name}", "layout")
            if not name or arrangement_id in LAYOUT_IDS:
                skipped += 1
                continue
            self.store.save_arrangement(_arrangement_body(row, arrangement_id, name, devices))
            saved += 1
        return {"saved": saved, "skipped": skipped}, ""

    def delete_arrangement(self, arrangement_id: str) -> tuple[bool, str]:
        if arrangement_id in LAYOUT_IDS:
            return False, "built-in layouts stay"
        if self.store.get_arrangement(arrangement_id) is None:
            return False, "arrangement not found"
        self.store.delete_arrangement(arrangement_id)
        return True, ""

    def apply_arrangement(self, arrangement_id: str, force: bool = False) -> tuple[dict | None, str]:
        devices = self.store.list_devices()
        layers = None
        view = None
        if arrangement_id in LAYOUT_IDS:
            locked = set() if force else {row["id"] for row in devices if flag(row, "pos_locked")}
            targets = arrange(arrangement_id, devices, self.store.list_links(), locked)
        else:
            custom = self.store.get_arrangement(arrangement_id)
            if custom is None:
                return None, "arrangement not found"
            targets = custom.get("positions") if isinstance(custom.get("positions"), dict) else {}
            layers = custom.get("layers") if isinstance(custom.get("layers"), dict) else None
            view = custom.get("view") if isinstance(custom.get("view"), dict) else None
        moved: dict[str, dict[str, float]] = {}
        skipped = 0
        for device in devices:
            spot = targets.get(device["id"]) if isinstance(targets, dict) else None
            if not isinstance(spot, dict):
                continue
            if flag(device, "pos_locked") and not force:
                skipped += 1
                continue
            try:
                device["pos_x"] = _coord(spot.get("x"))
                device["pos_y"] = _coord(spot.get("y"))
            except ValueError:
                continue
            self.store.save_device(device)
            moved[device["id"]] = {"x": device["pos_x"], "y": device["pos_y"]}
        return {"positions": moved, "skipped": skipped, "layers": layers, "view": view}, ""

    def reset_auto_name(self, device_id: str) -> tuple[dict | None, str]:
        device = self.store.get_device(device_id)
        if device is None:
            return None, "device not found"
        devices = self.store.list_devices()
        device["name_locked"] = 0
        device["name_source"] = "auto"
        decorated = decorate_observation(device, devices, device, force=True, explicit=True)
        device["name"] = str(decorated.get("name") or device.get("name") or device_id)[:80]
        device["name_source"] = "auto"
        device["name_locked"] = 0
        device["meta"] = _merge_name_meta(device.get("meta"), decorated.get("meta"))
        return self._detail(self.store.save_device(device)), ""

    def rerun_names(self) -> dict[str, int]:
        devices = self.store.list_devices()
        renamed = 0
        for device in list(devices):
            if name_is_manual(device) or device.get("name_source") != "auto":
                continue
            decorated = decorate_observation(device, devices, device, force=True)
            new_name = str(decorated.get("name") or "")
            meta = _merge_name_meta(device.get("meta"), decorated.get("meta"))
            if new_name == device.get("name") and meta == (device.get("meta") or {}):
                continue
            if new_name:
                device["name"] = new_name[:80]
            device["name_source"] = "auto"
            device["name_locked"] = 0
            device["meta"] = meta
            self.store.save_device(device)
            for item in devices:
                if item.get("id") == device["id"]:
                    item["name"] = device["name"]
            renamed += 1
        return {"renamed": renamed}

    def _find_preset(self, preset_id: str) -> dict[str, Any] | None:
        found = builtin_by_id(preset_id)
        if found:
            return found
        row = self.store.get_preset(preset_id)
        if row is None or row.get("id") in BUILTIN_IDS:
            return None
        return normalise_custom(row, str(row.get("id") or ""), str(row.get("name") or "custom"))

    def delete_device(self, device_id: str) -> tuple[bool, str]:
        device = self.store.get_device(device_id)
        if device is None:
            return False, "device not found"
        if flag(device, "protected") or device.get("source") == "fleet" or device.get("fleet_node_id"):
            return False, "fleet and manual devices stay; hide the card instead of deleting it"
        self.store.delete_device(device_id)
        return True, "removed"

    def add_link(self, payload: dict[str, Any]) -> tuple[dict | None, str]:
        if not isinstance(payload, dict):
            return None, "link must be an object"
        src = str(payload.get("src_id") or "")
        dst = str(payload.get("dst_id") or "")
        kind = str(payload.get("kind") or "lan")
        if kind not in LINK_KINDS:
            return None, "unknown link kind"
        if not self.store.get_device(src) or not self.store.get_device(dst) or src == dst:
            return None, "link needs two existing devices"
        link = self.store.add_link(src, dst, kind, str(payload.get("vlan") or "")[:32],
                                   str(payload.get("label") or "")[:40])
        return self._public_link(link or {}), ""

    def run_scan(self, kind: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        options = dict(options or {})
        secret = str(options.get("token_secret") or "")
        if kind not in {"lan", "docker", "proxmox", "iot", "tailscale", "ai"}:
            return {"ok": False, "available": False, "message": "unknown scan kind"}
        if not self._begin_scan(kind):
            return {"ok": True, "available": True, "kind": kind,
                    "message": f"{kind} scan already running",
                    "created": 0, "updated": 0, "attached": 0, "kept": 0, "linked": 0}
        try:
            plan_error = self._prepare_lan(kind, options)
            if plan_error:
                self.store.add_job(kind, "error", plan_error, 0)
                return {"ok": False, "available": False, "message": plan_error}
            try:
                if kind == "lan":
                    raw = self.scanners["lan"](options.get("_plan") or {})
                    raw = self._attach_names(raw)
                elif kind == "proxmox":
                    raw = self.scanners["proxmox"](options)
                elif kind == "ai":
                    endpoints = self.settings().get("ai_endpoints") or os.environ.get("HFM_AI_ENDPOINTS", "")
                    raw = self.scanners["ai"](self.store.list_devices(), endpoints)
                else:
                    raw = self.scanners[kind]()
            except Exception as exc:  # noqa: BLE001 - a worker failure is a job result
                _LOG.warning("%s scan failed: %s", kind, type(exc).__name__)
                message = f"{kind} scan failed ({type(exc).__name__})"
                self.store.add_job(kind, "error", message, 0)
                return {"ok": False, "available": False, "message": message}
            if not isinstance(raw, dict):
                raw = {"devices": [], "links": [], "message": "empty result"}
            summary = self.apply_inventory(raw, kind, secret=secret)
            message = scrub_text(str(raw.get("message") or summary["message"]), secret)
            available = raw.get("available", True)
            status = "ok" if available else "unavailable"
            found = summary["created"] + summary["updated"] + summary["attached"]
            self.store.add_job(kind, status, message, found)
            return {"ok": True, "available": bool(available), "kind": kind, "message": message,
                    **summary}
        finally:
            self._end_scan(kind)

    def _prepare_lan(self, kind: str, options: dict[str, Any]) -> str:
        if kind != "lan":
            return ""
        cidrs = options.get("cidrs")
        if not cidrs:
            stored = self.settings().get("lan_cidrs") or ""
            cidrs = [part.strip() for part in str(stored).split(",") if part.strip()]
        if cidrs:
            plan = plan_cidrs(list(cidrs), options.get("ports"))
            if plan.get("error"):
                return str(plan["error"])
            options["_plan"] = plan
            return ""
        options["_plan"] = {"local": True, "hosts": [], "ports": options.get("ports") or [],
                            "networks": [], "error": None}
        return ""

    def _begin_scan(self, kind: str) -> bool:
        with self._busy_lock:
            if kind in self._busy:
                return False
            self._busy.add(kind)
            return True

    def _end_scan(self, kind: str) -> None:
        with self._busy_lock:
            self._busy.discard(kind)

    def _attach_names(self, raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            return {"devices": [], "links": []}
        browser = self.scanners.get("names")
        if browser is None:
            return raw
        try:
            hints = browser() or []
        except Exception:  # noqa: BLE001 - name lookup is optional
            _LOG.warning("name browse failed")
            return raw
        try:
            return scanners.annotate_names(raw, hints)
        except Exception:  # noqa: BLE001
            _LOG.warning("name browse failed")
            return raw

    def apply_inventory(self, inventory: dict[str, Any], source: str,
                        secret: str = "") -> dict[str, int | str]:
        created = updated = attached = kept = linked = 0
        id_map: dict[str, str] = {}
        parents: list[tuple[str, str]] = []
        with self._lock:
            current = self.store.list_devices()
            for observed in inventory.get("devices") or []:
                if not isinstance(observed, dict):
                    continue
                obs = dict(observed)
                obs["meta"] = scrub_meta(obs.get("meta") or {})
                obs["source"] = obs.get("source") or source
                parent = str(obs.pop("parent_id", "") or "")
                for key, value in list(obs.items()):
                    if isinstance(value, str):
                        obs[key] = scrub_text(value, secret)
                match = match_device(current, obs)
                obs = decorate_observation(obs, current, match)
                row, action = merge_row(match, obs)
                if secret:
                    for key, value in list(row.items()):
                        if isinstance(value, str):
                            row[key] = scrub_text(value, secret)
                if row.get("pos_x") is None:
                    row["pos_x"], row["pos_y"] = grid_position(len(current))
                saved = self.store.save_device(row)
                token = str(obs.get("id") or saved["id"])
                id_map[token] = saved["id"]
                if parent:
                    parents.append((saved["id"], parent))
                current = [item for item in current if item["id"] != saved["id"]]
                current.append(saved)
                if action == "created":
                    created += 1
                elif action == "updated":
                    updated += 1
                elif action == "attached":
                    attached += 1
                else:
                    kept += 1
            for child_id, parent_token in parents:
                parent_id = resolve_id(parent_token, id_map, current)
                if not parent_id or parent_id == child_id:
                    continue
                row = next((item for item in current if item["id"] == child_id), None)
                if row is None:
                    continue
                if row.get("parent_id") and flag(row, "protected"):
                    continue
                if row.get("parent_id") == parent_id:
                    continue
                row["parent_id"] = parent_id
                saved = self.store.save_device(row)
                current = [item for item in current if item["id"] != saved["id"]]
                current.append(saved)
            for link in inventory.get("links") or []:
                if not isinstance(link, dict):
                    continue
                src = resolve_id(str(link.get("src_id") or ""), id_map, current)
                dst = resolve_id(str(link.get("dst_id") or ""), id_map, current)
                kind = str(link.get("kind") or "lan")
                if not src or not dst or src == dst:
                    continue
                if self.store.ensure_link(src, dst, kind, source,
                                           str(link.get("vlan") or "")[:32],
                                           str(link.get("label") or "")[:40]):
                    linked += 1
        message = f"created {created}, updated {updated}, attached {attached}, kept {kept}"
        return {"created": created, "updated": updated, "attached": attached,
                "kept": kept, "linked": linked, "message": message}

    def document(self, device_id: str) -> dict[str, Any] | None:
        device = self.store.get_device(device_id)
        if device is None:
            return None
        manual = self.store.get_manual(device_id)
        auto = self._auto_markdown(device)
        return {
            "device_id": device_id,
            "auto": auto,
            "manual": manual,
            "markdown": export_markdown(auto, manual),
            "filename": _download_name(device.get("name") or device_id),
        }

    def set_manual(self, device_id: str, manual: str) -> dict[str, Any] | None:
        if self.store.get_device(device_id) is None:
            return None
        self.store.set_manual(device_id, normalise_manual(manual))
        return self.document(device_id)

    def racks(self) -> dict[str, Any]:
        self.sync_fleet()
        devices = {device["id"]: device for device in self.store.list_devices()}
        racks = []
        for rack in self.store.list_racks():
            mounts = []
            for mount in self.store.list_mounts(rack["id"]):
                item = dict(mount)
                item["ports"] = faceplate_ports(str(mount.get("faceplate") or "server"))
                device = devices.get(mount.get("device_id") or "")
                item["device_name"] = device.get("name") if device else item.get("label") or ""
                item["status"] = self._mount_status(device)
                mounts.append(item)
            mount_ids = {mount["id"] for mount in mounts}
            cables = [cable for cable in self.store.list_cables()
                      if cable.get("a_mount_id") in mount_ids or cable.get("b_mount_id") in mount_ids]
            racks.append({**rack, "mounts": mounts, "cables": cables})
        return {"ok": True, "racks": racks, "faceplates": {
            name: {"u": spec["u"], "ports": list(spec["ports"])} for name, spec in FACEPLATES.items()
        }}

    def create_rack(self, payload: dict[str, Any]) -> tuple[dict | None, str]:
        if not isinstance(payload, dict):
            return None, "rack must be an object"
        try:
            units = int(payload.get("units") or 42)
        except (TypeError, ValueError):
            return None, "units must be a number"
        if not 4 <= units <= 58:
            return None, "units must be between 4 and 58"
        width = str(payload.get("width") or "19in")
        if width not in {"19in", "10in"}:
            return None, "width must be 19in or 10in"
        numbering = str(payload.get("numbering") or "bottom-up")
        if numbering not in {"bottom-up", "top-down"}:
            return None, "numbering must be bottom-up or top-down"
        rack = self.store.save_rack({
            "name": str(payload.get("name") or "Rack")[:60],
            "units": units,
            "width": width,
            "numbering": numbering,
            "site": str(payload.get("site") or "")[:40],
        })
        return rack, ""

    def create_mount(self, rack_id: str, payload: dict[str, Any]) -> tuple[dict | None, str]:
        if not isinstance(payload, dict):
            return None, "mount must be an object"
        rack = self.store.get_rack(rack_id)
        if rack is None:
            return None, "rack not found"
        plate = str(payload.get("faceplate") or "server")
        if plate not in FACEPLATES:
            return None, "unknown faceplate"
        mount = {
            "rack_id": rack_id,
            "device_id": str(payload.get("device_id") or ""),
            "face": str(payload.get("face") or "front"),
            "u_start": payload.get("u_start") or 1,
            "u_height": payload.get("u_height") or FACEPLATES[plate]["u"],
            "col": payload.get("col") if payload.get("col") is not None else 0,
            "col_span": payload.get("col_span") or 12,
            "faceplate": plate,
            "label": str(payload.get("label") or "")[:60],
        }
        if mount["device_id"] and self.store.get_device(mount["device_id"]) is None:
            return None, "device not found"
        error = validate_mount(mount, rack, self.store.list_mounts(rack_id))
        if error:
            return None, error
        return self.store.save_mount(mount), ""

    def delete_mount(self, mount_id: str) -> bool:
        return self.store.delete_mount(mount_id)

    def create_cable(self, payload: dict[str, Any]) -> tuple[dict | None, str]:
        if not isinstance(payload, dict):
            return None, "cable must be an object"
        kind = str(payload.get("kind") or "copper")
        if kind not in CABLE_KINDS:
            return None, "unknown cable kind"
        a_mount = str(payload.get("a_mount_id") or "")
        b_mount = str(payload.get("b_mount_id") or "")
        a_port = str(payload.get("a_port") or "")[:16]
        b_port = str(payload.get("b_port") or "")[:16]
        mounts = {mount["id"]: mount for mount in self.store.list_mounts()}
        if a_mount not in mounts or b_mount not in mounts:
            return None, "both ends must be mounted gear"
        if not a_port or not b_port:
            return None, "both ports are required"
        if a_port not in faceplate_ports(mounts[a_mount]["faceplate"]):
            return None, "port is not on that faceplate"
        if b_port not in faceplate_ports(mounts[b_mount]["faceplate"]):
            return None, "port is not on that faceplate"
        if self.store.find_cable(a_mount, a_port, b_mount, b_port):
            return None, "that pair is already patched"
        vlan = str(payload.get("vlan") or "")[:32]
        cable = self.store.save_cable({
            "a_mount_id": a_mount, "a_port": a_port,
            "b_mount_id": b_mount, "b_port": b_port,
            "kind": kind, "vlan": vlan,
            "color": cable_color(kind, vlan, str(payload.get("color") or "")),
        })
        return cable, ""

    def delete_cable(self, cable_id: str) -> bool:
        return self.store.delete_cable(cable_id)

    def import_patch_links(self) -> dict[str, int]:
        """Derive patch cables from logical links whose ends are both mounted."""
        mounts = self.store.list_mounts()
        by_device: dict[str, list[dict]] = {}
        for mount in mounts:
            if mount.get("device_id"):
                by_device.setdefault(mount["device_id"], []).append(mount)
        added = 0
        for link in self.store.list_links():
            if link.get("kind") == "virtual":
                continue
            left = by_device.get(link.get("src_id") or "") or []
            right = by_device.get(link.get("dst_id") or "") or []
            if not left or not right:
                continue
            a = left[0]
            b = right[0]
            a_ports = faceplate_ports(a["faceplate"])
            b_ports = faceplate_ports(b["faceplate"])
            if not a_ports or not b_ports:
                continue
            if self.store.find_cable(a["id"], a_ports[0], b["id"], b_ports[0]):
                continue
            kind = "fiber" if link.get("kind") == "wan" else "copper"
            vlan = str(link.get("vlan") or "")
            self.store.save_cable({
                "a_mount_id": a["id"], "a_port": a_ports[0],
                "b_mount_id": b["id"], "b_port": b_ports[0],
                "kind": kind, "vlan": vlan, "color": cable_color(kind, vlan),
            })
            added += 1
        return {"added": added}

    def run_probes(self, *, ping=None, tcp=None, http=None) -> int:
        ping = ping or scanners.ping_host
        tcp = tcp or scanners.tcp_open
        http = http or scanners.http_health
        devices = [device for device in self.store.list_devices()
                   if device.get("ip") and is_probe_target(device["ip"]) and not flag(device, "hidden")]
        devices.sort(key=lambda device: float(device.get("probe_ts") or 0))
        touched = 0
        for device in devices[:40]:
            ports = [int(port["port"]) for port in (device.get("ports") or []) if isinstance(port, dict)]
            ports = ports[:6] or [22, 80, 443]
            ok, latency = ping(device["ip"])
            opened: list[int] = []
            for port in ports:
                if tcp(device["ip"], port):
                    opened.append(port)
            http_status = None
            for port in opened:
                if port in {80, 443, 5000, 8006, 8080, 8123, 8443, 8765}:
                    http_status = http(device["ip"], port)
                    if http_status is not None:
                        break
            device["probe_status"] = interpret_probe(ok, latency, bool(opened), http_status)
            device["probe_latency_ms"] = latency
            device["probe_detail"] = (
                f"ping={'ok' if ok else 'fail'} "
                f"tcp={','.join(str(port) for port in opened) or '-'} "
                f"http={http_status if http_status is not None else '-'}"
            )
            device["probe_ts"] = time.time()
            self.store.save_device(device)
            touched += 1
        return touched

    def _probe_loop(self) -> None:
        while not self._stop.is_set():
            if self._stop.wait(10):
                return
            if not self.settings().get("probes", True):
                self._stop.wait(30)
                continue
            try:
                self.run_probes()
            except Exception as exc:  # noqa: BLE001
                _LOG.warning("topology probe failed: %s", exc)
            self._stop.wait(30)

    def _import_loop(self) -> None:
        if self._stop.wait(60):
            return
        while not self._stop.is_set():
            settings = self.settings()
            for kind in ("lan", "docker", "proxmox", "iot", "tailscale", "ai"):
                if not settings.get(kind):
                    continue
                try:
                    self.run_scan(kind, {})
                except Exception as exc:  # noqa: BLE001
                    _LOG.warning("topology %s import failed: %s", kind, exc)
            if self._stop.wait(900):
                return

    def _auto_markdown(self, device: dict) -> str:
        links = [link for link in self.store.list_links()
                 if link.get("src_id") == device["id"] or link.get("dst_id") == device["id"]]
        devices = self.store.list_devices()
        mounts = []
        rack_names = {rack["id"]: rack["name"] for rack in self.store.list_racks()}
        device_mounts = [mount for mount in self.store.list_mounts()
                         if mount.get("device_id") == device["id"]]
        for mount in device_mounts:
            item = dict(mount)
            item["rack_name"] = rack_names.get(mount["rack_id"], "Rack")
            mounts.append(item)
        mount_ids = {mount["id"] for mount in device_mounts}
        mount_names = {}
        for mount in self.store.list_mounts():
            owner = next((item for item in devices if item["id"] == mount.get("device_id")), None)
            mount_names[mount["id"]] = (owner or {}).get("name") or mount.get("label") or mount["id"]
        cables = []
        for cable in self.store.list_cables():
            if cable.get("a_mount_id") in mount_ids or cable.get("b_mount_id") in mount_ids:
                item = dict(cable)
                item["a_name"] = mount_names.get(cable.get("a_mount_id"), "")
                item["b_name"] = mount_names.get(cable.get("b_mount_id"), "")
                cables.append(item)
        return generate_auto(device, links, mounts, cables, devices)

    def _detail(self, device: dict) -> dict[str, Any]:
        nodes = self._node_index()
        checks = self._check_list()
        public = self._public_device(device, nodes, checks)
        doc = self.document(device["id"]) or {}
        mounts = [mount for mount in self.store.list_mounts() if mount.get("device_id") == device["id"]]
        return {"ok": True, "device": public, "doc": doc, "mounts": mounts}

    def _public_device(self, device: dict, nodes: dict[str, dict],
                       checks: list[dict]) -> dict[str, Any]:
        node = nodes.get(str(device.get("fleet_node_id") or ""))
        alerts = matching_alerts(device, node, checks)
        if node is not None:
            status = fleet_health(node)
        else:
            status = device.get("probe_status") or "unknown"
        alert = alerts[0]["title"] if alerts else ""
        if status == "offline" and not alert:
            alert = "offline"
        return {
            "id": device["id"],
            "name": device.get("name") or device["id"],
            "name_source": "auto" if device.get("name_source") == "auto" else "manual",
            "kind": device.get("kind") or "unknown",
            "source": device.get("source") or "",
            "protected": bool(flag(device, "protected")),
            "hidden": bool(flag(device, "hidden")),
            "name_locked": bool(flag(device, "name_locked")),
            "fleet_node_id": device.get("fleet_node_id") or "",
            "hostname": device.get("hostname") or "",
            "ip": device.get("ip") or "",
            "mac": device.get("mac") or "",
            "vlan": device.get("vlan") or "",
            "site": device.get("site") or "",
            "subnet": device.get("subnet") or "",
            "connection": device.get("connection") or "lan",
            "parent_id": device.get("parent_id") or "",
            "vendor": device.get("vendor") or "",
            "model": device.get("model") or "",
            "os_name": device.get("os_name") or "",
            "cpu": device.get("cpu") or "",
            "ram_mib": device.get("ram_mib"),
            "disk": device.get("disk") or "",
            "ports": device.get("ports") or [],
            "x": device.get("pos_x"),
            "y": device.get("pos_y"),
            "locked": bool(flag(device, "pos_locked")),
            "status": status,
            "latency_ms": device.get("probe_latency_ms"),
            "alert": alert,
            "alerts": alerts,
            "probe": {
                "status": device.get("probe_status") or "unknown",
                "latency_ms": device.get("probe_latency_ms"),
                "detail": device.get("probe_detail") or "",
            },
            "fleet": compact_metrics(node),
            "meta": _public_meta(device.get("meta")),
        }

    def _public_link(self, link: dict) -> dict[str, Any]:
        return {
            "id": link.get("id"),
            "src_id": link.get("src_id"),
            "dst_id": link.get("dst_id"),
            "kind": link.get("kind") or "lan",
            "vlan": link.get("vlan") or "",
            "label": link.get("label") or "",
            "source": link.get("source") or "",
        }

    def _mount_status(self, device: dict | None) -> str:
        if not device:
            return "unknown"
        node = self._node_index().get(str(device.get("fleet_node_id") or ""))
        if node is not None:
            return fleet_health(node)
        return device.get("probe_status") or "unknown"

    def _fleet_nodes(self) -> list[dict]:
        try:
            nodes = self._nodes() or []
        except Exception:  # noqa: BLE001
            return []
        return [node for node in nodes if isinstance(node, dict)]

    def _check_list(self) -> list[dict]:
        try:
            checks = self._checks() or []
        except Exception:  # noqa: BLE001
            return []
        return [check for check in checks if isinstance(check, dict)]

    def _node_index(self) -> dict[str, dict]:
        return {str(node.get("id")): node for node in self._fleet_nodes() if node.get("id")}


def _public_meta(meta: Any) -> dict[str, Any]:
    if not isinstance(meta, dict):
        return {}
    out: dict[str, Any] = {}
    tailscale = meta.get("tailscale")
    if isinstance(tailscale, dict):
        out["tailscale"] = {
            key: tailscale.get(key)
            for key in (
                "ip", "dns", "os", "tags", "state", "online", "roles",
                "routes", "edge", "derp", "relay",
            )
            if key in tailscale
        }
    ai = meta.get("ai")
    if isinstance(ai, dict):
        out["ai"] = ai
    for key in ("preset_id", "badge", "layer", "role", "u_height", "faceplate", "suggested_preset"):
        if meta.get(key) not in (None, ""):
            out[key] = meta.get(key)
    return out


def _coord(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("position must be a number") from exc
    if number != number or number in {float("inf"), float("-inf")}:
        raise ValueError("position must be a finite number")
    if not -20000 <= number <= 20000:
        raise ValueError("position is out of range")
    return number


def _download_name(name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in str(name or "device"))
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    cleaned = cleaned.strip(".-")[:60]
    return f"{cleaned or 'device'}.md"


def _soft_coord(value: Any, default: float) -> float:
    try:
        return _coord(value)
    except ValueError:
        return float(default)


def _soft_zoom(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if number != number or number in {float("inf"), float("-inf")}:
        return float(default)
    return max(0.35, min(2.6, number))


def _merge_name_meta(current: Any, extra: Any) -> dict[str, Any]:
    meta = dict(current or {}) if isinstance(current, dict) else {}
    incoming = extra if isinstance(extra, dict) else {}
    for key in ("badge", "suggested_preset", "layer"):
        if incoming.get(key) and not meta.get(key):
            meta[key] = incoming[key]
    return scrub_meta(meta)


def _arrangement_body(payload: dict[str, Any], arrangement_id: str, name: str,
                      devices: list[dict]) -> dict[str, Any]:
    supplied = payload.get("positions") if isinstance(payload.get("positions"), dict) else None
    source: dict[str, Any] = {}
    if supplied is None:
        for device in devices:
            if isinstance(device.get("pos_x"), (int, float)) and isinstance(device.get("pos_y"), (int, float)):
                source[str(device["id"])] = {"x": device["pos_x"], "y": device["pos_y"]}
    else:
        source = supplied
    positions: dict[str, dict[str, float]] = {}
    for key, spot in list(source.items())[:500]:
        if not isinstance(spot, dict):
            continue
        try:
            positions[str(key)[:80]] = {"x": _coord(spot.get("x")), "y": _coord(spot.get("y"))}
        except ValueError:
            continue
    layers_in = payload.get("layers") if isinstance(payload.get("layers"), dict) else {}
    view_in = payload.get("view") if isinstance(payload.get("view"), dict) else {}
    return {
        "id": arrangement_id,
        "name": name[:80],
        "positions": positions,
        "layers": {
            key: bool(layers_in.get(key, True))
            for key in ("physical", "tailscale", "ai", "hypervisor")
        },
        "view": {
            "x": _soft_coord(view_in.get("x"), 24),
            "y": _soft_coord(view_in.get("y"), 16),
            "k": _soft_zoom(view_in.get("k"), 1),
        },
    }
