"""Canvas arrangement presets. Locked nodes are left where the caller parked them."""

from __future__ import annotations

import math
from typing import Any

LAYOUTS: tuple[dict[str, str], ...] = (
    {"id": "physical-hierarchy", "name": "Physical Hierarchy"},
    {"id": "ai-pipeline", "name": "Local AI Pipeline"},
    {"id": "tailscale-mesh", "name": "Tailscale Mesh"},
    {"id": "subnet-swimlanes", "name": "Subnet / VLAN Swimlanes"},
    {"id": "room-groups", "name": "Room / Rack Groups"},
    {"id": "force-directed", "name": "Force-Directed (Organic)"},
)
LAYOUT_IDS = {item["id"] for item in LAYOUTS}

_ROW = {
    "modem": 0, "router": 1, "switch": 2, "patch_panel": 2, "ups": 2, "pdu": 2,
    "host": 3, "server": 3, "nas": 3, "proxmox": 3, "docker": 3,
    "vm": 4, "lxc": 4, "iot": 5, "endpoint": 5, "unknown": 5,
}


def builtin_layouts() -> list[dict[str, Any]]:
    return [{"id": item["id"], "name": item["name"], "builtin": True} for item in LAYOUTS]


def arrange(layout_id: str, devices: list[dict], links: list[dict] | None = None,
            locked: set[str] | None = None) -> dict[str, dict[str, float]]:
    if layout_id == "physical-hierarchy":
        return _rows(devices, lambda device: _ROW.get(str(device.get("kind") or ""), 5))
    if layout_id == "ai-pipeline":
        return _rows(devices, _ai_column, x_gap=240)
    if layout_id == "tailscale-mesh":
        return _rings(devices)
    if layout_id == "subnet-swimlanes":
        return _columns(devices, _lane)
    if layout_id == "room-groups":
        return _columns(devices, _room, x_gap=280, y_gap=120)
    if layout_id == "force-directed":
        return _force(devices, links or [], locked or set())
    return {}


def _rows(devices: list[dict], key, x_gap: int = 200, y_gap: int = 150) -> dict[str, dict[str, float]]:
    buckets: dict[int, list[dict]] = {}
    for device in devices:
        buckets.setdefault(int(key(device)), []).append(device)
    placed = {}
    for row, group in sorted(buckets.items()):
        group.sort(key=lambda item: str(item.get("name") or ""))
        for index, device in enumerate(group):
            placed[device["id"]] = {"x": 48 + index * x_gap, "y": 48 + row * y_gap}
    return placed


def _columns(devices: list[dict], key, x_gap: int = 230, y_gap: int = 130) -> dict[str, dict[str, float]]:
    buckets: dict[str, list[dict]] = {}
    for device in devices:
        buckets.setdefault(str(key(device) or "Other"), []).append(device)
    placed = {}
    for column, label in enumerate(sorted(buckets)):
        group = sorted(buckets[label], key=lambda item: str(item.get("name") or ""))
        for index, device in enumerate(group):
            placed[device["id"]] = {"x": 48 + column * x_gap, "y": 48 + index * y_gap}
    return placed


def _ai_column(device: dict) -> int:
    meta = device.get("meta") if isinstance(device.get("meta"), dict) else {}
    role = str(meta.get("role") or "")
    preset = str(meta.get("preset_id") or meta.get("suggested_preset") or "")
    if role == "orchestrator" or preset == "ai-orchestrator":
        return 1
    ai = meta.get("ai") if isinstance(meta.get("ai"), dict) else {}
    live = any(isinstance(ai.get(name), dict) and ai[name].get("ok") for name in ("lmstudio", "ollama", "comfyui"))
    if role == "inference" or preset == "local-ai-inference" or live:
        return 2
    return 0


def _lane(device: dict) -> str:
    if device.get("connection") == "tailscale":
        return "Tailscale"
    subnet = str(device.get("subnet") or "")
    if subnet:
        return subnet
    vlan = str(device.get("vlan") or "")
    return f"VLAN {vlan}" if vlan else "LAN"


def _room(device: dict) -> str:
    meta = device.get("meta") if isinstance(device.get("meta"), dict) else {}
    return str(device.get("site") or meta.get("room") or meta.get("rack") or "Unassigned")


def _rings(devices: list[dict]) -> dict[str, dict[str, float]]:
    buckets: dict[int, list[dict]] = {}
    for device in devices:
        buckets.setdefault(_ring(device), []).append(device)
    placed = {}
    for ring, group in buckets.items():
        group.sort(key=lambda item: str(item.get("name") or ""))
        if ring == 0 and len(group) == 1:
            placed[group[0]["id"]] = {"x": 520.0, "y": 360.0}
            continue
        needed = (len(group) * 200) / (2 * math.pi)
        radius = max(70 + ring * 170, needed)
        for index, device in enumerate(group):
            angle = (2 * math.pi * index / max(1, len(group))) - math.pi / 2
            placed[device["id"]] = {
                "x": round(520 + radius * math.cos(angle), 1),
                "y": round(360 + radius * math.sin(angle), 1),
            }
    return placed


def _ring(device: dict) -> int:
    meta = device.get("meta") if isinstance(device.get("meta"), dict) else {}
    tailscale = meta.get("tailscale") if isinstance(meta.get("tailscale"), dict) else {}
    roles = tailscale.get("roles") or []
    if "exit-node" in roles or device.get("id") == "ts-self":
        return 0
    edge = str(tailscale.get("edge") or "")
    if edge == "direct":
        return 1
    if edge == "peer-relay":
        return 2
    if edge == "derp" or device.get("connection") == "tailscale":
        return 3
    return 4


def _finite_point(device: dict, index: int) -> list[float]:
    x, y = device.get("pos_x"), device.get("pos_y")
    if (
        isinstance(x, (int, float)) and isinstance(y, (int, float))
        and not isinstance(x, bool) and not isinstance(y, bool)
        and math.isfinite(float(x)) and math.isfinite(float(y))
    ):
        return [float(x), float(y)]
    return [48.0 + (index % 6) * 180, 48.0 + (index // 6) * 140]


def _force(devices: list[dict], links: list[dict], locked: set[str]) -> dict[str, dict[str, float]]:
    points = {}
    for index, device in enumerate(devices):
        points[device["id"]] = _finite_point(device, index)
    ids = list(points)
    active = ids[:80]
    edges = []
    for link in links:
        src, dst = link.get("src_id"), link.get("dst_id")
        if src in points and dst in points and src != dst and src in active and dst in active:
            edges.append((src, dst))
    steps = 16 if len(active) > 40 else 28
    for _step in range(steps):
        delta = {item: [0.0, 0.0] for item in active}
        for left in range(len(active)):
            for right in range(left + 1, len(active)):
                a, b = active[left], active[right]
                dx = points[a][0] - points[b][0]
                dy = points[a][1] - points[b][1]
                dist = math.hypot(dx, dy) or 1.0
                push = 9000.0 / (dist * dist)
                delta[a][0] += push * dx / dist
                delta[a][1] += push * dy / dist
                delta[b][0] -= push * dx / dist
                delta[b][1] -= push * dy / dist
        for src, dst in edges:
            dx = points[dst][0] - points[src][0]
            dy = points[dst][1] - points[src][1]
            delta[src][0] += dx * 0.02
            delta[src][1] += dy * 0.02
            delta[dst][0] -= dx * 0.02
            delta[dst][1] -= dy * 0.02
        for item in active:
            if item in locked:
                continue
            points[item][0] = min(4200.0, max(-400.0, points[item][0] + max(-40.0, min(40.0, delta[item][0]))))
            points[item][1] = min(3200.0, max(-400.0, points[item][1] + max(-40.0, min(40.0, delta[item][1]))))
    for index, item in enumerate(ids[80:]):
        if item in locked:
            continue
        points[item] = [48.0 + (index % 8) * 200, 1500.0 + (index // 8) * 140]
    return {
        item: {"x": round(points[item][0], 1), "y": round(points[item][1], 1)}
        for item in ids
        if math.isfinite(points[item][0]) and math.isfinite(points[item][1])
    }
