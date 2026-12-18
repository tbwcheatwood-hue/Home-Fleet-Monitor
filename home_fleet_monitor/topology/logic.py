"""Pure helpers for the homelab map. No sockets, no subprocesses, no Flask."""

from __future__ import annotations

import ipaddress
import json
import re
from typing import Any

SCAN_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
)
PROBE_NETS = SCAN_NETS + (ipaddress.ip_network("100.64.0.0/10"),)
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")

CONNECTIONS = ("lan", "tailscale", "vpn", "virtual")
LINK_KINDS = CONNECTIONS + ("ts-direct", "ts-peer-relay", "ts-derp", "ai")
KINDS = (
    "unknown", "endpoint", "host", "server", "iot", "docker", "proxmox",
    "vm", "lxc", "switch", "router", "patch_panel", "ups", "pdu", "modem", "nas",
)
KIND_RANK = {
    "unknown": 0, "endpoint": 1, "iot": 2, "host": 3, "nas": 3, "server": 4,
    "docker": 5, "lxc": 6, "vm": 6, "proxmox": 7, "switch": 7, "router": 7,
    "patch_panel": 7, "ups": 7, "pdu": 7, "modem": 7,
}
DEFAULT_PORTS = (22, 80, 443, 445, 1883, 2375, 5000, 8006, 8080, 8123, 8443)
MAX_SCAN_HOSTS = 1024
MAX_SCAN_NETS = 8

FACEPLATES: dict[str, dict[str, Any]] = {
    "server": {"u": 2, "ports": ("idrac", "eth0", "eth1")},
    "switch": {"u": 1, "ports": tuple(f"ge{i}" for i in range(1, 13))},
    "router": {"u": 1, "ports": ("wan", "lan1", "lan2", "lan3")},
    "patch_panel": {"u": 1, "ports": tuple(f"p{i}" for i in range(1, 13))},
    "ups": {"u": 2, "ports": ("in", "out1", "out2")},
    "pdu": {"u": 1, "ports": ("out1", "out2", "out3", "out4")},
    "modem": {"u": 1, "ports": ("line", "lan")},
    "nas": {"u": 2, "ports": ("eth0", "eth1")},
    "blank": {"u": 1, "ports": ()},
    "shelf": {"u": 1, "ports": ()},
}
CABLE_KINDS = ("copper", "fiber", "dac", "power")
CABLE_COLORS = {
    "copper": "#6cb4ee", "fiber": "#e0a458", "dac": "#4cc9b0", "power": "#e05a6d",
}
VLAN_COLORS = ("#6cb4ee", "#4cc9b0", "#e0a458", "#e05a6d", "#9db4cc", "#d8c39e")
NOTES_START = "<!-- hfm-notes:start -->"
NOTES_END = "<!-- hfm-notes:end -->"
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_SECRET_PARTS = ("token", "secret", "password", "authorization", "api_key")


def slug(value: Any) -> str:
    text = _SLUG_RE.sub("-", str(value or "").lower()).strip("-")
    return (text[:48] or "x")


def clean_id(value: Any, fallback: str) -> str:
    text = str(value or "").strip().lower()
    if _ID_RE.match(text):
        return text
    cooked = slug(text)
    if text and _ID_RE.match(cooked):
        return cooked
    cooked_fb = fallback if _ID_RE.match(fallback) else slug(fallback)
    return cooked_fb if _ID_RE.match(cooked_fb) else "device"


def flag(row: dict | None, key: str) -> bool:
    if not row:
        return False
    try:
        return int(row.get(key) or 0) == 1
    except (TypeError, ValueError):
        return bool(row.get(key))


def norm_mac(value: Any) -> str:
    raw = re.sub(r"[^0-9a-fA-F]", "", str(value or ""))
    if len(raw) != 12 or raw.lower() == "0" * 12:
        return ""
    return ":".join(raw[i:i + 2] for i in range(0, 12, 2)).lower()


def norm_ip(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return ""


def _addr(value: Any) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    text = norm_ip(value)
    if not text:
        return None
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def is_loopback(value: Any) -> bool:
    addr = _addr(value)
    return bool(addr and addr.is_loopback)


def is_probe_target(value: Any) -> bool:
    """True for loopback, RFC1918, link-local and Tailscale CGNAT addresses."""
    addr = _addr(value)
    if addr is None or addr.version != 4:
        return False
    if addr.is_multicast or addr.is_unspecified or addr.is_reserved:
        return False
    if addr.is_loopback:
        return True
    return any(addr in net for net in PROBE_NETS)


def is_scan_host(value: Any) -> bool:
    """Addresses a subnet sweep is allowed to touch. No public IPs, no CGNAT."""
    addr = _addr(value)
    if addr is None or addr.version != 4 or addr.is_loopback:
        return False
    if addr.is_multicast or addr.is_unspecified or addr.is_reserved:
        return False
    return any(addr in net for net in SCAN_NETS)


def is_tailscale_ip(value: Any) -> bool:
    addr = _addr(value)
    return bool(addr is not None and addr in TAILSCALE_NET)


def guess_connection(value: Any) -> str:
    addr = _addr(value)
    if addr is not None and addr in TAILSCALE_NET:
        return "tailscale"
    return "lan"


def guess_subnet(value: Any) -> str:
    addr = _addr(value)
    if addr is None or addr.version != 4 or addr.is_loopback:
        return ""
    if not any(addr in net for net in PROBE_NETS):
        return ""
    return str(ipaddress.ip_network(f"{addr}/24", strict=False))


def grid_position(index: int) -> tuple[float, float]:
    col = index % 5
    row = index // 5
    return float(48 + col * 200), float(48 + row * 130)


def plan_cidrs(cidrs: list[Any], ports: list[Any] | None = None) -> dict[str, Any]:
    """Expand private /24–/32 ranges. One public or oversized range rejects the lot."""
    if not isinstance(cidrs, list) or not cidrs:
        return {"networks": [], "hosts": [], "ports": _clean_ports(ports),
                "error": "at least one CIDR is required"}
    if len(cidrs) > MAX_SCAN_NETS:
        return {"networks": [], "hosts": [], "ports": [],
                "error": f"at most {MAX_SCAN_NETS} ranges per scan"}
    networks: list[str] = []
    hosts: list[str] = []
    for raw in cidrs:
        try:
            net = ipaddress.ip_network(str(raw).strip(), strict=False)
        except (ValueError, TypeError):
            return {"networks": [], "hosts": [], "ports": [],
                    "error": f"invalid range {raw!r}"}
        if net.version != 4 or net.prefixlen < 24:
            return {"networks": [], "hosts": [], "ports": [],
                    "error": f"refusing {net}: scans stay inside a private /24 or smaller"}
        sample = net.network_address
        if not is_scan_host(sample) and not (
            net.prefixlen == 32 and is_scan_host(sample)
        ):
            # The network address of a private /24 is itself private; public is not.
            if not any(sample in allowed for allowed in SCAN_NETS):
                return {"networks": [], "hosts": [], "ports": [],
                        "error": f"refusing {net}: public and Tailscale sweeps are disabled"}
        if net.prefixlen == 32:
            chosen = [str(sample)]
        else:
            chosen = [str(ip) for ip in net.hosts()]
        if len(hosts) + len(chosen) > MAX_SCAN_HOSTS:
            return {"networks": [], "hosts": [], "ports": [],
                    "error": f"scan is capped at {MAX_SCAN_HOSTS} hosts"}
        networks.append(str(net))
        hosts.extend(chosen)
    return {"networks": networks, "hosts": hosts, "ports": _clean_ports(ports), "error": None}


def networks_from_local(pairs: list[tuple[str, int]]) -> dict[str, Any]:
    """Turn local interface addresses into /24-or-smaller scan ranges."""
    cidrs: list[str] = []
    seen: set[str] = set()
    for addr, prefix in pairs:
        if not is_scan_host(addr):
            continue
        try:
            prefix_i = int(prefix)
        except (TypeError, ValueError):
            prefix_i = 24
        prefix_i = prefix_i if prefix_i >= 24 else 24
        try:
            net = ipaddress.ip_network(f"{addr}/{prefix_i}", strict=False)
        except ValueError:
            continue
        if net.prefixlen < 24 or str(net) in seen:
            continue
        if not any(net.network_address in allowed for allowed in SCAN_NETS):
            continue
        seen.add(str(net))
        cidrs.append(str(net))
        if len(cidrs) >= 4:
            break
    if not cidrs:
        return {"networks": [], "hosts": [], "ports": list(DEFAULT_PORTS),
                "error": "no private local subnet to scan"}
    return plan_cidrs(cidrs, list(DEFAULT_PORTS))


def _clean_ports(ports: list[Any] | None) -> list[int]:
    if not ports:
        return list(DEFAULT_PORTS)
    out: list[int] = []
    for raw in ports:
        try:
            port = int(raw)
        except (TypeError, ValueError):
            continue
        if 1 <= port <= 65535 and port not in out:
            out.append(port)
        if len(out) >= 16:
            break
    return out or list(DEFAULT_PORTS)


def classify_ports(ports: list[int]) -> str:
    found = set(ports)
    if 8006 in found:
        return "proxmox"
    if 2375 in found or 2376 in found:
        return "docker"
    if 8123 in found or 1883 in found:
        return "iot"
    if 22 in found or 445 in found or 3389 in found:
        return "host"
    if 80 in found or 443 in found or 8080 in found:
        return "endpoint"
    return "unknown"


def interpret_probe(ping_ok: bool | None, latency_ms: float | None,
                    tcp_open: bool, http_status: int | None) -> str:
    http_up = isinstance(http_status, int) and 0 < http_status < 500
    reachable = bool(ping_ok) or bool(tcp_open) or http_up
    if isinstance(http_status, int) and http_status >= 500 and reachable:
        return "degraded"
    if reachable and isinstance(latency_ms, (int, float)) and not isinstance(latency_ms, bool):
        if latency_ms > 200:
            return "degraded"
    if reachable:
        return "online"
    if ping_ok is False and not tcp_open and http_status is None:
        return "offline"
    return "unknown"


def fleet_health(node: dict | None) -> str:
    if not isinstance(node, dict):
        return "unknown"
    online = node.get("online")
    stale = bool(node.get("stale"))
    last = node.get("last_seen_s")
    age = last if isinstance(last, (int, float)) and not isinstance(last, bool) else None
    if online and stale:
        return "degraded"
    if online is False:
        return "offline"
    if age is not None and age > 120:
        return "offline"
    if age is not None and age > 30:
        return "degraded"
    if online:
        return "online"
    return "unknown"


def normalise_ports(value: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not isinstance(value, list):
        return rows
    seen: set[int] = set()
    for item in value:
        if isinstance(item, int):
            port, proto, service = item, "tcp", ""
        elif isinstance(item, dict):
            try:
                port = int(item.get("port"))
            except (TypeError, ValueError):
                continue
            proto = str(item.get("proto") or "tcp")[:8]
            service = str(item.get("service") or "")[:40]
        else:
            continue
        if not 1 <= port <= 65535 or port in seen:
            continue
        seen.add(port)
        rows.append({"port": port, "proto": proto or "tcp", "service": service})
        if len(rows) >= 32:
            break
    return rows


def merge_ports(left: Any, right: Any) -> list[dict[str, Any]]:
    merged = normalise_ports(left)
    seen = {row["port"] for row in merged}
    for row in normalise_ports(right):
        if row["port"] not in seen:
            merged.append(row)
            seen.add(row["port"])
    return merged[:32]


def _snapshot_hostname(node: dict) -> str:
    snap = node.get("snapshot") if isinstance(node.get("snapshot"), dict) else {}
    instance = snap.get("instance") if isinstance(snap.get("instance"), dict) else {}
    return str(instance.get("hostname") or "").strip()


def blank_device(**fields: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": "device",
        "name": "device",
        "kind": "unknown",
        "source": "manual",
        "protected": 0,
        "hidden": 0,
        "name_locked": 0,
        "name_source": "manual",
        "pos_locked": 0,
        "fleet_node_id": "",
        "hostname": "",
        "ip": "",
        "mac": "",
        "vlan": "",
        "site": "",
        "subnet": "",
        "connection": "lan",
        "parent_id": "",
        "vendor": "",
        "model": "",
        "os_name": "",
        "cpu": "",
        "ram_mib": None,
        "disk": "",
        "ports": [],
        "meta": {},
        "pos_x": None,
        "pos_y": None,
        "probe_status": "",
        "probe_latency_ms": None,
        "probe_detail": "",
        "probe_ts": None,
    }
    row.update(fields)
    row["id"] = clean_id(row.get("id"), "device")
    row["name"] = str(row.get("name") or row["id"])[:80]
    row["mac"] = norm_mac(row.get("mac"))
    row["ip"] = norm_ip(row.get("ip"))
    row["ports"] = normalise_ports(row.get("ports"))
    row["meta"] = scrub_meta(row.get("meta") or {})
    if row.get("kind") not in KINDS:
        row["kind"] = "unknown"
    if row.get("connection") not in CONNECTIONS:
        row["connection"] = "lan"
    row["protected"] = 1 if flag(row, "protected") else 0
    row["hidden"] = 1 if flag(row, "hidden") else 0
    row["name_locked"] = 1 if flag(row, "name_locked") else 0
    row["name_source"] = "auto" if row.get("name_source") == "auto" else "manual"
    row["pos_locked"] = 1 if flag(row, "pos_locked") else 0
    return row


_NESTED_META = {"tailscale", "ai"}


def scrub_meta(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, Any] = {}
    for key, item in value.items():
        name = str(key)[:40]
        if any(part in name.lower() for part in _SECRET_PARTS):
            continue
        if isinstance(item, (str, int, float)) and not isinstance(item, bool):
            text = str(item)[:200]
            if any(part in text.lower() for part in ("token=", "bearer ")):
                continue
            out[name] = item if not isinstance(item, str) else text
        elif isinstance(item, bool):
            out[name] = item
        elif isinstance(item, dict) and name in _NESTED_META:
            out[name] = _scrub_nested(item, depth=0)
        if len(out) >= 24:
            break
    return out


def _scrub_nested(value: Any, depth: int) -> Any:
    if depth > 3:
        return None
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value[:200]
        if any(part in text.lower() for part in ("token=", "bearer ")):
            return ""
        return text
    if isinstance(value, list):
        items = []
        for item in value[:16]:
            cleaned = _scrub_nested(item, depth + 1)
            if cleaned not in (None, ""):
                items.append(cleaned)
        return items
    if isinstance(value, dict):
        out = {}
        for key, item in list(value.items())[:24]:
            name = str(key)[:40]
            if any(part in name.lower() for part in _SECRET_PARTS):
                continue
            cleaned = _scrub_nested(item, depth + 1)
            if cleaned is not None:
                out[name] = cleaned
        return out
    return None


def scrub_text(text: str, secret: str) -> str:
    cleaned = str(text or "")
    if secret and secret in cleaned:
        cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned[:500]


def match_device(devices: list[dict], observed: dict) -> dict | None:
    wanted = str(observed.get("id") or "")
    mac = norm_mac(observed.get("mac"))
    ip = norm_ip(observed.get("ip"))
    hostname = str(observed.get("hostname") or "").strip().lower()
    if wanted:
        for device in devices:
            if device.get("id") == wanted:
                return device
    if mac:
        for device in devices:
            if norm_mac(device.get("mac")) == mac:
                return device
    if ip and not is_loopback(ip):
        hits = [device for device in devices if device.get("ip") == ip]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            protected = [device for device in hits if flag(device, "protected")]
            return (protected or hits)[0]
    ts_ip = ip if is_tailscale_ip(ip) else _tailscale_ip(observed)
    if ts_ip:
        for device in devices:
            if device.get("ip") == ts_ip or _tailscale_ip(device) == ts_ip:
                return device
    if hostname and hostname not in {"localhost", "localhost.localdomain"}:
        hits = [device for device in devices
                if str(device.get("hostname") or "").lower() == hostname
                and not is_loopback(device.get("ip"))]
        if len(hits) == 1:
            return hits[0]
        tailscale = str(observed.get("source") or "") == "tailscale"
        if tailscale:
            named = [device for device in devices
                     if str(device.get("hostname") or "").lower() == hostname]
            if len(named) == 1:
                return named[0]
    return None


def _tailscale_ip(device: dict) -> str:
    meta = device.get("meta") if isinstance(device.get("meta"), dict) else {}
    block = meta.get("tailscale") if isinstance(meta.get("tailscale"), dict) else {}
    return norm_ip(block.get("ip")) if block else ""


def match_fleet(devices: list[dict], node: dict) -> dict | None:
    fid = str(node.get("id") or "")
    wanted = f"fleet-{slug(fid)}" if fid else ""
    host = norm_ip(node.get("host")) or str(node.get("host") or "").strip()
    hostname = _snapshot_hostname(node).lower()
    if fid:
        for device in devices:
            if device.get("fleet_node_id") == fid:
                return device
    if wanted:
        for device in devices:
            if device.get("id") == wanted:
                return device
    if hostname and hostname not in {"localhost", "localhost.localdomain"}:
        hits = [device for device in devices
                if str(device.get("hostname") or "").lower() == hostname
                and not device.get("fleet_node_id")]
        if len(hits) == 1:
            return hits[0]
    ip = norm_ip(host)
    if ip and not is_loopback(ip):
        hits = [device for device in devices
                if device.get("ip") == ip and not device.get("fleet_node_id")]
        if len(hits) == 1:
            return hits[0]
    return None


def _fill_empty(row: dict, observed: dict, keys: tuple[str, ...]) -> None:
    for key in keys:
        if row.get(key) in (None, "") and observed.get(key) not in (None, ""):
            row[key] = observed[key]


def _name_editable(row: dict) -> bool:
    if flag(row, "name_locked") or flag(row, "protected"):
        return False
    if row.get("source") == "fleet" or row.get("fleet_node_id"):
        return False
    return str(row.get("name_source") or "manual") != "manual"


def _keep_ping(row: dict, observed: dict) -> bool:
    meta = observed.get("meta") if isinstance(observed.get("meta"), dict) else {}
    if not isinstance(meta.get("tailscale"), dict) and not isinstance(meta.get("ai"), dict):
        return False
    return str(row.get("probe_detail") or "").startswith("ping=")


def _apply_probe_fields(row: dict, observed: dict) -> None:
    if observed.get("probe_status"):
        row["probe_status"] = str(observed["probe_status"])[:16]
    if isinstance(observed.get("probe_latency_ms"), (int, float)) and not isinstance(
            observed.get("probe_latency_ms"), bool):
        row["probe_latency_ms"] = float(observed["probe_latency_ms"])
    if observed.get("probe_detail"):
        row["probe_detail"] = str(observed["probe_detail"])[:180]


def merge_row(existing: dict | None, observed: dict) -> tuple[dict, str]:
    """Attach discovered facts. Protected rows keep name, kind and address."""
    obs = dict(observed)
    obs["mac"] = norm_mac(obs.get("mac"))
    obs["ip"] = norm_ip(obs.get("ip"))
    obs["ports"] = normalise_ports(obs.get("ports"))
    if existing is None:
        kind = obs.get("kind") if obs.get("kind") in KINDS else classify_ports(
            [row["port"] for row in obs["ports"]])
        source = obs.get("source") or "lan"
        name_source = obs.get("name_source")
        if name_source not in {"auto", "manual"}:
            name_source = "manual" if source in {"manual", "fleet"} else "auto"
        row = blank_device(
            id=obs.get("id") or slug(obs.get("mac") or obs.get("ip") or obs.get("name")),
            name=obs.get("name") or obs.get("hostname") or obs.get("ip") or "device",
            kind=kind,
            source=source,
            name_source=name_source,
            protected=0,
            hidden=0,
            ip=obs.get("ip") or "",
            mac=obs.get("mac") or "",
            hostname=str(obs.get("hostname") or "")[:80],
            connection=obs.get("connection") or guess_connection(obs.get("ip")),
            subnet=obs.get("subnet") or guess_subnet(obs.get("ip")),
            vlan=str(obs.get("vlan") or "")[:32],
            site=str(obs.get("site") or "")[:40],
            parent_id="",
            vendor=str(obs.get("vendor") or "")[:40],
            model=str(obs.get("model") or "")[:40],
            os_name=str(obs.get("os_name") or "")[:40],
            cpu=str(obs.get("cpu") or "")[:40],
            ram_mib=obs.get("ram_mib") if isinstance(obs.get("ram_mib"), (int, float)) else None,
            disk=str(obs.get("disk") or "")[:40],
            ports=obs["ports"],
            meta=obs.get("meta") or {},
            fleet_node_id=str(obs.get("fleet_node_id") or ""),
        )
        _apply_probe_fields(row, obs)
        return row, "created"

    row = dict(existing)
    row["ports"] = list(existing.get("ports") or [])
    row["meta"] = dict(existing.get("meta") or {})
    if flag(existing, "hidden"):
        _fill_empty(row, obs, ("mac", "vendor", "model"))
        row["ports"] = merge_ports(row.get("ports"), obs.get("ports"))
        extra = scrub_meta(obs.get("meta") or {})
        for key in ("tailscale", "ai"):
            if isinstance(extra.get(key), dict):
                row["meta"][key] = extra[key]
        row["hidden"] = 1
        if not _keep_ping(row, obs):
            _apply_probe_fields(row, obs)
        return row, "kept"

    if flag(existing, "protected"):
        _fill_empty(row, obs, (
            "mac", "vendor", "model", "os_name", "cpu", "disk", "vlan", "site",
            "subnet", "connection", "hostname",
        ))
        if not row.get("ip") and obs.get("ip") and not is_loopback(obs.get("ip")):
            row["ip"] = obs["ip"]
        if (not row.get("kind") or row.get("kind") == "unknown") and obs.get("kind") in KINDS:
            row["kind"] = obs["kind"]
        if not row.get("fleet_node_id") and obs.get("fleet_node_id"):
            row["fleet_node_id"] = str(obs["fleet_node_id"])
        row["ports"] = merge_ports(row.get("ports"), obs.get("ports"))
        extra = scrub_meta(obs.get("meta") or {})
        for key, value in extra.items():
            if key in {"tailscale", "ai"} and isinstance(value, dict):
                row["meta"][key] = value
            else:
                row["meta"].setdefault(key, value)
        if not _keep_ping(row, obs):
            _apply_probe_fields(row, obs)
        row["protected"] = 1
        row["hidden"] = 1 if flag(existing, "hidden") else 0
        return row, "attached"

    if _name_editable(row) and obs.get("name"):
        row["name"] = str(obs["name"])[:80]
        if obs.get("name_source") in {"auto", "manual"}:
            row["name_source"] = obs["name_source"]
    observed_kind = obs.get("kind") if obs.get("kind") in KINDS else ""
    if observed_kind and KIND_RANK.get(observed_kind, 0) >= KIND_RANK.get(str(row.get("kind")), 0):
        row["kind"] = observed_kind
    for key in ("ip", "mac", "hostname", "vendor", "model", "os_name", "cpu", "disk",
                "vlan", "site", "subnet", "connection"):
        if obs.get(key) not in (None, ""):
            row[key] = obs[key]
    if isinstance(obs.get("ram_mib"), (int, float)) and not isinstance(obs.get("ram_mib"), bool):
        row["ram_mib"] = float(obs["ram_mib"])
    row["ports"] = merge_ports(row.get("ports"), obs.get("ports"))
    row["meta"].update(scrub_meta(obs.get("meta") or {}))
    if not row.get("source"):
        row["source"] = obs.get("source") or row.get("source") or "lan"
    if not _keep_ping(row, obs):
        _apply_probe_fields(row, obs)
    if row.get("pos_x") is None and obs.get("pos_x") is not None:
        row["pos_x"] = obs.get("pos_x")
        row["pos_y"] = obs.get("pos_y")
    return row, "updated"


def apply_fleet(existing: dict | None, node: dict, *, index: int) -> dict:
    """Mirror a fleet-registry node onto the canvas without renaming foreign rows."""
    fid = str(node.get("id") or "")
    label = str(node.get("label") or fid or "node")[:80]
    host = str(node.get("host") or "").strip()
    ip = norm_ip(host)
    hostname = _snapshot_hostname(node)[:80]
    if existing is None:
        row = blank_device(
            id=f"fleet-{slug(fid)}",
            name=label,
            kind="host",
            source="fleet",
            protected=1,
            fleet_node_id=fid,
            ip=ip,
            hostname=hostname,
            connection=guess_connection(ip or host),
            subnet=guess_subnet(ip),
        )
        row["pos_x"], row["pos_y"] = grid_position(index)
        return row
    row = dict(existing)
    row["ports"] = list(existing.get("ports") or [])
    row["meta"] = dict(existing.get("meta") or {})
    row["fleet_node_id"] = fid or row.get("fleet_node_id") or ""
    row["protected"] = 1
    if (
        not flag(row, "name_locked")
        and row.get("name_source") != "auto"
        and (row.get("source") == "fleet" or not row.get("name"))
    ):
        row["name"] = label
    if row.get("source") == "fleet":
        if ip:
            row["ip"] = ip
        if hostname:
            row["hostname"] = hostname
        if not row.get("connection"):
            row["connection"] = guess_connection(ip)
        if not row.get("subnet"):
            row["subnet"] = guess_subnet(ip)
        if not row.get("kind") or row.get("kind") == "unknown":
            row["kind"] = "host"
    else:
        if not row.get("ip") and ip and not is_loopback(ip):
            row["ip"] = ip
        if not row.get("hostname") and hostname:
            row["hostname"] = hostname
        if not row.get("connection"):
            row["connection"] = guess_connection(row.get("ip") or ip)
        if not row.get("subnet"):
            row["subnet"] = guess_subnet(row.get("ip") or "")
    return row


def resolve_id(token: str, id_map: dict[str, str], devices: list[dict]) -> str:
    if not token:
        return ""
    if token in id_map:
        return id_map[token]
    if token.startswith("fleet-"):
        fid = token[len("fleet-"):]
        for device in devices:
            if device.get("fleet_node_id") == fid or device.get("id") == token:
                return str(device["id"])
    for device in devices:
        if device.get("id") == token:
            return str(device["id"])
    return ""


def compact_metrics(node: dict | None) -> dict[str, Any] | None:
    if not isinstance(node, dict):
        return None
    snap = node.get("snapshot") if isinstance(node.get("snapshot"), dict) else {}
    system = snap.get("system") if isinstance(snap.get("system"), dict) else {}
    gpus = snap.get("gpus") if isinstance(snap.get("gpus"), list) else []
    temps = [gpu.get("temp_c") for gpu in gpus
             if isinstance(gpu, dict) and isinstance(gpu.get("temp_c"), (int, float))]
    models = snap.get("models") if isinstance(snap.get("models"), list) else []
    return {
        "online": bool(node.get("online")),
        "stale": bool(node.get("stale")),
        "last_seen_s": node.get("last_seen_s"),
        "cpu_pct": system.get("cpu_pct"),
        "ram_pct": system.get("ram_pct"),
        "uptime_s": system.get("uptime_s"),
        "gpu_count": len([gpu for gpu in gpus if isinstance(gpu, dict)]),
        "temp_c": max(temps) if temps else None,
        "models": [str(item.get("model") or item)[:80] if isinstance(item, dict) else str(item)[:80]
                   for item in models[:6]],
    }


def matching_alerts(device: dict, node: dict | None,
                    checks: list[dict] | None) -> list[dict[str, str]]:
    label = str((node or {}).get("label") or device.get("name") or "")
    fid = str(device.get("fleet_node_id") or "")
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for check in checks or []:
        if not isinstance(check, dict):
            continue
        severity = str(check.get("severity") or "")
        if severity not in {"warn", "crit"}:
            continue
        title = str(check.get("title") or "")
        source = str(check.get("source") or "")
        hit = False
        if fid == "self" and source in {"gpu", "system", "collector", "clock"}:
            hit = True
        elif label and label.lower() in title.lower():
            hit = True
        if not hit or title in seen:
            continue
        seen.add(title)
        found.append({
            "severity": severity,
            "title": title[:120],
            "detail": str(check.get("detail") or "")[:180],
            "source": source[:32],
        })
        if len(found) >= 6:
            break
    rank = {"crit": 2, "warn": 1}
    found.sort(key=lambda item: rank.get(item["severity"], 0), reverse=True)
    return found


def faceplate_ports(faceplate: str) -> list[str]:
    plate = FACEPLATES.get(faceplate) or FACEPLATES["server"]
    return list(plate["ports"])


def validate_mount(mount: dict, rack: dict, others: list[dict]) -> str:
    face = str(mount.get("face") or "")
    if face not in {"front", "rear"}:
        return "face must be front or rear"
    plate = str(mount.get("faceplate") or "server")
    if plate not in FACEPLATES:
        return "unknown faceplate"
    try:
        units = int(rack.get("units") or 0)
        u_start = int(mount.get("u_start") or 0)
        height = int(mount.get("u_height") or FACEPLATES[plate]["u"])
        col = int(mount.get("col") if mount.get("col") is not None else 0)
        span = int(mount.get("col_span") or 12)
    except (TypeError, ValueError):
        return "rack position must be a whole number of U and columns"
    if units < 1 or units > 58:
        return "rack height is out of range"
    if height < 1 or u_start < 1 or u_start + height - 1 > units:
        return "that U range does not fit this rack"
    if col < 0 or span < 1 or col + span > 12:
        return "column span must fit the 12-column grid"
    candidate = {
        "id": mount.get("id") or "",
        "face": face,
        "u_start": u_start,
        "u_height": height,
        "col": col,
        "col_span": span,
    }
    for other in others:
        if other.get("id") == candidate["id"]:
            continue
        if str(other.get("face") or "") != face:
            continue
        u_hit = _overlap(u_start, u_start + height, int(other["u_start"]),
                         int(other["u_start"]) + int(other["u_height"]))
        c_hit = _overlap(col, col + span, int(other["col"]),
                         int(other["col"]) + int(other["col_span"]))
        if u_hit and c_hit:
            return "that slot is already occupied"
    return ""


def _overlap(a0: int, a1: int, b0: int, b1: int) -> bool:
    return a0 < b1 and b0 < a1


def cable_color(kind: str, vlan: str, explicit: str = "") -> str:
    text = str(explicit or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        return text.lower()
    if vlan:
        return VLAN_COLORS[sum(ord(ch) for ch in vlan) % len(VLAN_COLORS)]
    return CABLE_COLORS.get(kind, CABLE_COLORS["copper"])


def parse_arp(text: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for line in str(text or "").splitlines():
        if "IP address" in line or not line.strip():
            continue
        ip_match = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
        mac_match = re.search(r"([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})", line)
        if not ip_match or not mac_match:
            continue
        ip = norm_ip(ip_match.group(1))
        mac = norm_mac(mac_match.group(1))
        if not ip or not mac or ip in seen or not is_scan_host(ip):
            continue
        seen.add(ip)
        found.append({"ip": ip, "mac": mac})
    return found


def parse_docker_ps(text: str) -> dict[str, Any]:
    devices: list[dict[str, Any]] = [{
        "id": "docker-host",
        "name": "Docker",
        "kind": "docker",
        "source": "docker",
        "connection": "lan",
    }]
    links: list[dict[str, str]] = [{
        "src_id": "fleet-self", "dst_id": "docker-host", "kind": "virtual", "label": "docker",
    }]
    count = 0
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        cid = str(row.get("ID") or row.get("Id") or "")[:12]
        if not cid:
            continue
        name = str(row.get("Names") or row.get("Name") or cid).split(",")[0][:80]
        ports = _ports_from_docker(str(row.get("Ports") or ""))
        devices.append({
            "id": f"docker-{slug(cid)}",
            "name": name.lstrip("/"),
            "kind": "docker",
            "source": "docker",
            "connection": "virtual",
            "parent_id": "docker-host",
            "ports": [{"port": port, "proto": "tcp", "service": ""} for port in ports],
            "meta": {"image": str(row.get("Image") or "")[:80],
                     "state": str(row.get("State") or "")[:24]},
        })
        links.append({
            "src_id": "docker-host", "dst_id": f"docker-{slug(cid)}",
            "kind": "virtual", "label": "container",
        })
        count += 1
    return {"available": True, "devices": devices, "links": links,
            "message": f"{count} container{'s' if count != 1 else ''}"}


def _ports_from_docker(text: str) -> list[int]:
    found: list[int] = []
    for match in re.finditer(r":(\d+)->(\d+)/(tcp|udp)", text):
        try:
            port = int(match.group(1))
        except ValueError:
            continue
        if 1 <= port <= 65535 and port not in found:
            found.append(port)
    return found[:16]


def parse_proxmox_resources(rows: list[Any]) -> dict[str, Any]:
    devices: list[dict[str, Any]] = []
    links: list[dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = str(row.get("type") or "")
        if kind not in {"node", "qemu", "lxc"}:
            continue
        node = str(row.get("node") or "")
        if kind == "node":
            device_id = f"pve-node-{slug(node or row.get('id') or 'host')}"
            devices.append({
                "id": device_id,
                "name": node or device_id,
                "kind": "proxmox",
                "source": "proxmox",
                "connection": "lan",
                "cpu": str(row.get("maxcpu") or ""),
                "ram_mib": _bytes_to_mib(row.get("maxmem")),
                "meta": {"proxmox_status": str(row.get("status") or "")[:24]},
            })
            continue
        vmid = row.get("vmid")
        guest_kind = "vm" if kind == "qemu" else "lxc"
        device_id = f"pve-{guest_kind}-{slug(vmid if vmid is not None else row.get('name'))}"
        parent = f"pve-node-{slug(node)}" if node else ""
        devices.append({
            "id": device_id,
            "name": str(row.get("name") or device_id)[:80],
            "kind": guest_kind,
            "source": "proxmox",
            "connection": "virtual",
            "parent_id": parent,
            "cpu": str(row.get("maxcpu") or ""),
            "ram_mib": _bytes_to_mib(row.get("maxmem")),
            "meta": {"proxmox_status": str(row.get("status") or "")[:24],
                     "vmid": vmid if isinstance(vmid, int) else str(vmid or "")[:12],
                     "node": node[:40]},
        })
        if parent:
            links.append({"src_id": parent, "dst_id": device_id, "kind": "virtual",
                          "label": guest_kind})
    return {"available": True, "devices": devices, "links": links,
            "message": f"{len(devices)} proxmox objects"}


def _bytes_to_mib(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number < 0:
        return None
    return round(number / (1024 * 1024), 1)


def _iot_attr(row: dict, key: str, nested: str) -> str:
    if row.get(key):
        return str(row[key])[:40]
    definition = row.get("definition")
    if isinstance(definition, dict) and definition.get(nested):
        return str(definition[nested])[:40]
    return ""


def parse_iot_payload(payload: Any, source: str) -> dict[str, Any]:
    rows = payload
    if isinstance(payload, dict):
        for key in ("devices", "result", "data", "value"):
            if isinstance(payload.get(key), list):
                rows = payload[key]
                break
        else:
            rows = []
    devices: list[dict[str, Any]] = []
    if not isinstance(rows, list):
        return {"available": False, "devices": [], "links": [],
                "message": "bridge did not return a device list"}
    origin = "zigbee" if source == "zigbee" else "zwave"
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("friendly_name") or row.get("name") or row.get("label") or "")
        ieee = str(row.get("ieee_address") or row.get("ieee") or row.get("id") or "")
        if not name and not ieee:
            continue
        devices.append({
            "id": f"iot-{slug(origin + '-' + (ieee or name))}",
            "name": (name or ieee)[:80],
            "kind": "iot",
            "source": origin,
            "connection": "lan",
            "mac": norm_mac(ieee) if ":" in ieee or len(re.sub(r"[^0-9a-fA-F]", "", ieee)) == 12 else "",
            "vendor": _iot_attr(row, "manufacturer", "vendor"),
            "model": _iot_attr(row, "model", "model"),
            "meta": {"bridge": origin},
        })
        if len(devices) >= 400:
            break
    return {"available": True, "devices": devices, "links": [],
            "message": f"{len(devices)} {origin} devices"}


def _usable_ts(device: dict[str, Any]) -> bool:
    return bool(device.get("ip") or device.get("hostname") or device.get("id") == "ts-self")


def parse_tailscale(payload: Any) -> list[dict[str, Any]]:
    """Peer list only. ``parse_tailscale_mesh`` adds this node and the edge kinds."""
    rows = _ts_rows(payload, include_self=False)
    names = _relay_names(rows)
    devices = [_ts_device(row, names) for row in rows]
    return [device for device in devices if device.get("ip") or device.get("hostname")]


def parse_tailscale_mesh(payload: Any) -> dict[str, Any]:
    peers = _ts_rows(payload, include_self=False)
    self_row = _ts_self(payload)
    names = _relay_names(peers)
    devices: list[dict[str, Any]] = []
    if self_row:
        devices.append(_ts_device(self_row, names, self_node=True))
    peer_devices = []
    for row in peers:
        device = _ts_device(row, names)
        if not device.get("ip") and not device.get("hostname"):
            continue
        kind, label = classify_ts_edge(row)
        block = device["meta"]["tailscale"]
        block["edge"] = kind.removeprefix("ts-")
        if label and kind == "ts-derp":
            block["derp"] = label
        if label and kind == "ts-peer-relay":
            block["relay"] = label
        device["_edge"] = (kind, label)
        peer_devices.append(device)
    devices.extend(peer_devices)
    self_id = devices[0]["id"] if self_row and devices else "ts-self"
    links = []
    for device in peer_devices:
        kind, label = device.pop("_edge")
        links.append({
            "src_id": self_id,
            "dst_id": device["id"],
            "kind": kind,
            "label": label,
        })
    return {"devices": [device for device in devices if _usable_ts(device)], "links": links}


def parse_tailscale_api(payload: Any) -> list[dict[str, Any]]:
    """Devices from the Tailscale admin API. Edge type stays blank without status JSON."""
    rows = payload.get("devices") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    devices = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        routes = row.get("advertisedRoutes") or row.get("enabledRoutes") or []
        if not isinstance(routes, list):
            routes = []
        exit_node = any(str(item).startswith(("0.0.0.0/0", "::/0")) for item in routes)
        cooked = {
            "HostName": row.get("hostname") or row.get("name"),
            "DNSName": row.get("name") or "",
            "OS": row.get("os") or "",
            "TailscaleIPs": row.get("addresses") or [],
            "Tags": row.get("tags") or [],
            "Online": row.get("connectedToControl") if "connectedToControl" in row else row.get("online"),
            "PrimaryRoutes": [item for item in routes if not str(item).startswith(("0.0.0.0/0", "::/0"))],
            "ExitNode": exit_node or bool(row.get("exitNode")),
        }
        device = _ts_device(cooked, set())
        if device.get("ip") or device.get("hostname"):
            device["meta"]["tailscale"]["edge"] = ""
            devices.append(device)
    return devices


def classify_ts_edge(row: dict) -> tuple[str, str]:
    """Map one peer to a direct, peer-relay, or DERP edge."""
    cur = str(row.get("CurAddr") or row.get("cur_addr") or "").strip()
    active = row.get("Active")
    if active is None:
        active = row.get("active")
    peer_relay = str(row.get("PeerRelay") or row.get("peer_relay") or "").strip()
    relay = str(row.get("Relay") or row.get("relay") or "").strip()
    if cur and active is not False:
        return "ts-direct", ""
    if peer_relay:
        return "ts-peer-relay", peer_relay.split(".")[0][:24]
    if relay:
        return "ts-derp", relay[:24]
    if cur:
        return "ts-direct", ""
    return "ts-derp", relay[:24]


def _ts_rows(payload: Any, *, include_self: bool) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    peers = payload.get("Peer") or payload.get("peers") or {}
    if isinstance(peers, dict):
        rows = [row for row in peers.values() if isinstance(row, dict)]
    elif isinstance(peers, list):
        rows = [row for row in peers if isinstance(row, dict)]
    else:
        rows = []
    if include_self:
        self_row = _ts_self(payload)
        if self_row:
            return [self_row, *rows]
    return rows


def _ts_self(payload: Any) -> dict | None:
    if not isinstance(payload, dict):
        return None
    row = payload.get("Self") or payload.get("self")
    return row if isinstance(row, dict) else None


def _relay_names(rows: list[dict]) -> set[str]:
    names: set[str] = set()
    for row in rows:
        relay = str(row.get("PeerRelay") or row.get("peer_relay") or "").strip().lower()
        if not relay:
            continue
        names.add(relay)
        names.add(relay.split(".")[0])
    return names


def _ts_state(row: dict) -> str:
    online = row.get("Online")
    if online is None:
        online = row.get("online")
    active = row.get("Active")
    if active is None:
        active = row.get("active")
    if online is False:
        return "offline"
    if online is True and active is False:
        return "idle"
    if online is True:
        return "online"
    return "unknown"


def _ts_roles(row: dict, relay_names: set[str]) -> list[str]:
    roles: list[str] = []
    if row.get("ExitNode") or row.get("exit_node"):
        roles.append("exit-node")
    routes = row.get("PrimaryRoutes") or row.get("primary_routes") or []
    if isinstance(routes, list) and any(str(item).strip() for item in routes):
        roles.append("subnet-router")
    host = str(row.get("HostName") or row.get("hostname") or "").split(".")[0].lower()
    dns = str(row.get("DNSName") or row.get("dns_name") or "").lower().rstrip(".")
    if host and (host in relay_names or dns in relay_names):
        roles.append("peer-relay")
    return roles


def _ts_ip(row: dict) -> str:
    ips = row.get("TailscaleIPs") or row.get("tailscale_ips") or row.get("addresses") or []
    if isinstance(ips, str):
        ips = [ips]
    if not isinstance(ips, list):
        return ""
    for candidate in ips:
        text = str(candidate).split("/")[0]
        if norm_ip(text) and ":" not in text and is_tailscale_ip(text):
            return norm_ip(text)
    return ""


def _ts_device(row: dict, relay_names: set[str], *, self_node: bool = False) -> dict[str, Any]:
    ip = _ts_ip(row)
    dns = str(row.get("DNSName") or row.get("dns_name") or "").strip().rstrip(".")
    hostname = str(row.get("HostName") or row.get("hostname") or dns or "")
    hostname = hostname.split(".")[0]
    state = _ts_state(row)
    kind, _label = classify_ts_edge(row)
    tags = row.get("Tags") or row.get("tags") or []
    if not isinstance(tags, list):
        tags = []
    routes = row.get("PrimaryRoutes") or row.get("primary_routes") or []
    if not isinstance(routes, list):
        routes = []
    probe = {"online": "online", "idle": "degraded", "offline": "offline"}.get(state, "")
    device_id = "ts-self" if self_node else f"ts-{slug(hostname or ip)}"
    return {
        "id": device_id,
        "name": (hostname or ip or "this node")[:80],
        "kind": "host",
        "source": "tailscale",
        "connection": "tailscale",
        "ip": ip,
        "hostname": hostname[:80],
        "os_name": str(row.get("OS") or row.get("os") or "")[:40],
        "subnet": guess_subnet(ip),
        "probe_status": probe,
        "meta": {
            "tailscale": {
                "ip": ip,
                "dns": dns[:120],
                "os": str(row.get("OS") or row.get("os") or "")[:40],
                "tags": [str(tag)[:40] for tag in tags[:8]],
                "state": state,
                "online": state == "online",
                "roles": _ts_roles(row, relay_names),
                "routes": [str(item)[:48] for item in routes[:8]],
                "edge": "" if self_node else kind.removeprefix("ts-"),
                "derp": "",
                "relay": str(row.get("Relay") or row.get("relay") or "")[:24],
            },
        },
    }


def _name_map(devices: list[dict]) -> dict[str, str]:
    return {str(device.get("id")): str(device.get("name") or device.get("id")) for device in devices}


def generate_auto(device: dict, links: list[dict], mounts: list[dict],
                  cables: list[dict], devices: list[dict]) -> str:
    names = _name_map(devices)
    title = str(device.get("name") or device.get("id") or "Device")
    lines = [f"# {title}", "", "## Identity", ""]
    lines.append(f"- Kind: {device.get('kind') or 'unknown'}")
    lines.append(f"- Source: {device.get('source') or 'manual'}")
    if device.get("fleet_node_id"):
        lines.append(f"- Fleet node: {device['fleet_node_id']}")
    if device.get("hostname"):
        lines.append(f"- Hostname: {device['hostname']}")
    if device.get("vendor") or device.get("model"):
        lines.append(f"- Hardware: {device.get('vendor') or ''} {device.get('model') or ''}".rstrip())
    if device.get("os_name"):
        lines.append(f"- OS: {device['os_name']}")
    if device.get("cpu"):
        lines.append(f"- CPU: {device['cpu']}")
    if device.get("ram_mib"):
        lines.append(f"- RAM: {device['ram_mib']} MiB")
    if device.get("disk"):
        lines.append(f"- Disk: {device['disk']}")
    lines += ["", "## Network", ""]
    lines.append(f"- IPv4: {device.get('ip') or '—'}")
    lines.append(f"- MAC: {device.get('mac') or '—'}")
    lines.append(f"- Subnet: {device.get('subnet') or '—'}")
    lines.append(f"- VLAN: {device.get('vlan') or '—'}")
    lines.append(f"- Site: {device.get('site') or '—'}")
    lines.append(f"- Connection: {device.get('connection') or 'lan'}")
    meta = device.get("meta") if isinstance(device.get("meta"), dict) else {}
    tailscale = meta.get("tailscale") if isinstance(meta.get("tailscale"), dict) else None
    if tailscale:
        lines += ["", "## Tailscale", ""]
        lines.append(f"- IPv4: {tailscale.get('ip') or '—'}")
        lines.append(f"- MagicDNS: {tailscale.get('dns') or '—'}")
        lines.append(f"- State: {tailscale.get('state') or '—'}")
        lines.append(f"- Edge: {tailscale.get('edge') or '—'}")
        if tailscale.get("derp"):
            lines.append(f"- DERP: {tailscale.get('derp')}")
        if tailscale.get("relay"):
            lines.append(f"- Relay: {tailscale.get('relay')}")
        roles = tailscale.get("roles") or []
        if roles:
            lines.append("- Roles: " + ", ".join(str(role) for role in roles))
        routes = tailscale.get("routes") or []
        if routes:
            lines.append("- Routes: " + ", ".join(str(route) for route in routes))
    ai = meta.get("ai") if isinstance(meta.get("ai"), dict) else None
    if ai:
        lines += ["", "## AI runtimes", ""]
        for runtime in ("lmstudio", "ollama", "comfyui"):
            block = ai.get(runtime) if isinstance(ai.get(runtime), dict) else None
            if not block:
                continue
            models = ", ".join(str(name) for name in (block.get("models") or [])[:8]) or "none"
            extra = ""
            if runtime == "ollama" and block.get("running"):
                extra = "; running " + ", ".join(str(name) for name in block["running"][:4])
            if runtime == "comfyui" and block.get("queue") is not None:
                extra = f"; queue {block.get('queue')}"
            flag_text = "up" if block.get("ok") else "down"
            lines.append(f"- {runtime}: {flag_text} ({models}){extra}")
        for custom in ai.get("custom") or []:
            if isinstance(custom, dict):
                lines.append(f"- custom {custom.get('name') or 'endpoint'}: "
                             f"{'up' if custom.get('ok') else 'down'}")
    ports = device.get("ports") or []
    if ports:
        lines += ["", "## Open ports", ""]
        for port in ports:
            service = f" {port.get('service')}" if port.get("service") else ""
            lines.append(f"- {port.get('proto', 'tcp')}/{port.get('port')}{service}")
    lines += ["", "## Links", ""]
    related = [link for link in links
               if link.get("src_id") == device.get("id") or link.get("dst_id") == device.get("id")]
    if device.get("parent_id"):
        lines.append(f"- Parent: {names.get(device['parent_id'], device['parent_id'])}")
    children = [item for item in devices if item.get("parent_id") == device.get("id")]
    for child in children:
        lines.append(f"- Child: {child.get('name') or child.get('id')}")
    if not related and not device.get("parent_id") and not children:
        lines.append("- None recorded")
    for link in related:
        other = link.get("dst_id") if link.get("src_id") == device.get("id") else link.get("src_id")
        vlan = f" vlan {link['vlan']}" if link.get("vlan") else ""
        lines.append(f"- {link.get('kind') or 'lan'} to {names.get(other, other)}{vlan}")
    lines += ["", "## Rack", ""]
    if not mounts:
        lines.append("- Not mounted")
    for mount in mounts:
        lines.append(
            f"- {mount.get('rack_name') or 'Rack'} {mount.get('face') or 'front'} "
            f"U{mount.get('u_start')}–{int(mount.get('u_start') or 1) + int(mount.get('u_height') or 1) - 1} "
            f"({mount.get('faceplate') or 'server'})"
        )
    lines += ["", "## Cables", ""]
    if not cables:
        lines.append("- No patch cables")
    for cable in cables:
        lines.append(
            f"- {cable.get('color') or ''} {cable.get('kind') or 'copper'} "
            f"{cable.get('a_name') or cable.get('a_mount_id')}:{cable.get('a_port')} — "
            f"{cable.get('b_name') or cable.get('b_mount_id')}:{cable.get('b_port')}"
            f"{(' vlan ' + cable['vlan']) if cable.get('vlan') else ''}"
        )
    lines.append("")
    return "\n".join(lines)


def normalise_manual(text: str) -> str:
    raw = str(text or "").replace("\r\n", "\n")
    if NOTES_START in raw and NOTES_END in raw:
        inner = raw.split(NOTES_START, 1)[1].split(NOTES_END, 1)[0]
        raw = inner.strip("\n")
    return raw[:20000]


def export_markdown(auto: str, manual: str) -> str:
    body = str(auto or "").rstrip() + "\n"
    notes = normalise_manual(manual)
    if not notes.strip():
        return body
    return body + "\n## Notes\n\n" + NOTES_START + "\n" + notes.rstrip() + "\n" + NOTES_END + "\n"
