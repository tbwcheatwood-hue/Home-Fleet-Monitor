"""Built-in and custom node presets. Applying one never rewrites notes or metrics."""

from __future__ import annotations

from typing import Any

from .logic import CONNECTIONS, KINDS, clean_id, merge_ports

_PORT = {"proto": "tcp"}


def _ports(*pairs: tuple[int, str]) -> list[dict[str, Any]]:
    return [{**_PORT, "port": port, "service": service} for port, service in pairs]


BUILTIN_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "local-ai-inference",
        "name": "Local AI Inference Rig",
        "category": "ai",
        "badge": "AI",
        "kind": "server",
        "connection": "lan",
        "layer": "ai",
        "u_height": 4,
        "faceplate": "server",
        "ports": _ports((1234, "lmstudio"), (11434, "ollama"), (8188, "comfyui")),
        "probes": ["ping", "tcp", "http"],
        "pollers": ["tailscale", "ai"],
        "doc_sections": ["Identity", "AI runtimes", "Network", "Tailscale"],
        "meta": {"role": "inference"},
    },
    {
        "id": "ai-orchestrator",
        "name": "AI Orchestrator / MCP Bridge",
        "category": "ai",
        "badge": "MCP",
        "kind": "server",
        "connection": "lan",
        "layer": "ai",
        "u_height": 1,
        "faceplate": "server",
        "ports": _ports((8080, "coordinator"), (80, "http")),
        "probes": ["ping", "tcp", "http"],
        "pollers": ["ai"],
        "doc_sections": ["Identity", "AI runtimes", "Links"],
        "meta": {"role": "orchestrator"},
    },
    {
        "id": "proxmox-host",
        "name": "Hypervisor / Proxmox Host",
        "category": "hypervisor",
        "badge": "PVE",
        "kind": "proxmox",
        "connection": "lan",
        "layer": "hypervisor",
        "u_height": 2,
        "faceplate": "server",
        "ports": _ports((8006, "proxmox"), (22, "ssh")),
        "probes": ["ping", "tcp", "http"],
        "pollers": ["proxmox"],
        "doc_sections": ["Identity", "Network", "Links"],
        "meta": {"role": "hypervisor"},
    },
    {
        "id": "docker-server",
        "name": "Docker / App Server",
        "category": "hypervisor",
        "badge": "DK",
        "kind": "docker",
        "connection": "lan",
        "layer": "hypervisor",
        "u_height": 2,
        "faceplate": "server",
        "ports": _ports((80, "http"), (443, "https")),
        "probes": ["ping", "tcp", "http"],
        "pollers": ["docker"],
        "doc_sections": ["Identity", "Network", "Links"],
        "meta": {"role": "containers"},
    },
    {
        "id": "tailscale-router",
        "name": "Tailscale Router / Relay",
        "category": "network",
        "badge": "TS",
        "kind": "router",
        "connection": "tailscale",
        "layer": "tailscale",
        "u_height": 1,
        "faceplate": "router",
        "ports": _ports((22, "ssh")),
        "probes": ["ping", "tcp"],
        "pollers": ["tailscale"],
        "doc_sections": ["Identity", "Tailscale", "Network"],
        "meta": {"role": "tailscale-router"},
    },
    {
        "id": "network-gear",
        "name": "Network Gear (Router / Switch / AP)",
        "category": "network",
        "badge": "SW",
        "kind": "switch",
        "connection": "lan",
        "layer": "physical",
        "u_height": 1,
        "faceplate": "switch",
        "ports": _ports((80, "web"), (443, "web"), (161, "snmp")),
        "probes": ["ping", "tcp", "http"],
        "pollers": [],
        "doc_sections": ["Identity", "Network", "Rack"],
        "meta": {"role": "network-gear"},
    },
    {
        "id": "workstation",
        "name": "Workstation / Gaming Rig",
        "category": "compute",
        "badge": "WS",
        "kind": "host",
        "connection": "lan",
        "layer": "physical",
        "u_height": 4,
        "faceplate": "blank",
        "ports": _ports((22, "ssh")),
        "probes": ["ping", "tcp"],
        "pollers": ["tailscale"],
        "doc_sections": ["Identity", "Network", "Tailscale"],
        "meta": {"role": "workstation"},
    },
    {
        "id": "iot-device",
        "name": "Generic / IoT Device",
        "category": "iot",
        "badge": "IoT",
        "kind": "iot",
        "connection": "lan",
        "layer": "physical",
        "u_height": 1,
        "faceplate": "blank",
        "ports": [],
        "probes": ["ping"],
        "pollers": ["iot"],
        "doc_sections": ["Identity", "Network"],
        "meta": {"role": "iot"},
    },
)

BUILTIN_IDS = {preset["id"] for preset in BUILTIN_PRESETS}


def builtin_presets() -> list[dict[str, Any]]:
    return [_public(preset, builtin=True) for preset in BUILTIN_PRESETS]


def builtin_by_id(preset_id: str) -> dict[str, Any] | None:
    for preset in BUILTIN_PRESETS:
        if preset["id"] == preset_id:
            return _public(preset, builtin=True)
    return None


def _public(preset: dict[str, Any], *, builtin: bool) -> dict[str, Any]:
    meta = dict(preset.get("meta") or {})
    return {
        "id": str(preset.get("id") or ""),
        "name": preset.get("name") or preset.get("id") or "preset",
        "builtin": builtin,
        "category": preset.get("category") or ("builtin" if builtin else "custom"),
        "badge": str(preset.get("badge") or "")[:8],
        "kind": preset.get("kind") if preset.get("kind") in KINDS else "host",
        "connection": preset.get("connection") if preset.get("connection") in CONNECTIONS else "lan",
        "layer": str(preset.get("layer") or "physical")[:24],
        "u_height": _u(preset.get("u_height")),
        "faceplate": str(preset.get("faceplate") or "server")[:24],
        "ports": merge_ports([], preset.get("ports")),
        "probes": _strings(preset.get("probes")),
        "pollers": _strings(preset.get("pollers")),
        "doc_sections": _strings(preset.get("doc_sections")),
        "meta": {key: value for key, value in meta.items() if key in {"role"}},
    }


def normalise_custom(payload: dict[str, Any], preset_id: str, name: str) -> dict[str, Any]:
    cooked = _public(payload, builtin=False)
    cooked["id"] = clean_id(preset_id, "custom-preset")
    cooked["name"] = name[:80]
    cooked["builtin"] = False
    cooked["category"] = str(payload.get("category") or "custom")[:24]
    return cooked


def preset_from_device(device: dict[str, Any], name: str, preset_id: str) -> dict[str, Any]:
    meta = device.get("meta") if isinstance(device.get("meta"), dict) else {}
    return normalise_custom({
        "kind": device.get("kind") or "host",
        "connection": device.get("connection") or "lan",
        "layer": meta.get("layer") or "physical",
        "badge": meta.get("badge") or "",
        "u_height": meta.get("u_height") or 1,
        "faceplate": meta.get("faceplate") or "server",
        "ports": device.get("ports") or [],
        "probes": ["ping", "tcp"],
        "pollers": [],
        "doc_sections": ["Identity", "Network"],
        "meta": {"role": meta.get("role") or "custom"},
        "category": "custom",
    }, preset_id, name)


def apply_preset_fields(device: dict[str, Any], preset: dict[str, Any]) -> dict[str, Any]:
    """Fill missing labels and ports. Leave name, addresses, notes and probe facts alone."""
    row = dict(device)
    row["ports"] = merge_ports(device.get("ports"), preset.get("ports"))
    row["meta"] = dict(device.get("meta") or {})
    if row.get("kind") in (None, "", "unknown") and preset.get("kind") in KINDS:
        row["kind"] = preset["kind"]
    if not row.get("connection") and preset.get("connection") in CONNECTIONS:
        row["connection"] = preset["connection"]
    meta = row["meta"]
    if not meta.get("preset_id"):
        meta["preset_id"] = preset.get("id") or ""
    for key in ("badge", "layer", "faceplate"):
        if not meta.get(key) and preset.get(key):
            meta[key] = preset[key]
    if not meta.get("u_height") and preset.get("u_height"):
        meta["u_height"] = _u(preset.get("u_height"))
    role = (preset.get("meta") or {}).get("role")
    if role and not meta.get("role"):
        meta["role"] = role
    return row


def _u(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 1
    return min(58, max(1, number))


def _strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        text = str(item or "").strip()
        if text:
            out.append(text[:40])
        if len(out) >= 8:
            break
    return out
