"""Turn discovered addresses into stable labels. Manual names are never replaced."""

from __future__ import annotations

import re
from typing import Any

from .logic import flag, norm_ip, norm_mac

_CLASSES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("bulb", "light", "lamp", "hue", "lifx", "govee"), "Lamp"),
    (("motion", "pir", "occupancy"), "Motion Sensor"),
    (("plug", "outlet"), "Smart Plug"),
    (("thermostat", "climate"), "Thermostat"),
    (("printer", "ipp", "cups"), "Printer"),
    (("nas", "synology", "qnap"), "NAS"),
    (("iphone", "phone", "android", "pixel"), "Phone"),
    (("tv", "roku", "chromecast", "bravia", "firetv"), "TV"),
    (("access point", "unifi", "uap"), "Access Point"),
    (("router", "gateway", "udm", "edgerouter"), "Router"),
    (("switch",), "WiFi Switch"),
)

_OUI: dict[str, tuple[str, str]] = {
    "00:17:88": ("Philips", "Lamp"),
    "B4:E6:2D": ("Espressif", "WiFi Switch"),
    "24:0A:C4": ("Espressif", "WiFi Switch"),
    "30:AE:A4": ("Espressif", "WiFi Switch"),
    "84:F3:EB": ("Espressif", "WiFi Switch"),
    "A4:CF:12": ("Espressif", "Smart Plug"),
    "C8:C9:A3": ("Espressif", "WiFi Switch"),
    "DC:4F:22": ("Espressif", "WiFi Switch"),
    "50:C7:BF": ("TP-Link", "WiFi Switch"),
    "98:DA:C4": ("TP-Link", "Smart Plug"),
    "B0:4E:26": ("TP-Link", "WiFi Switch"),
    "8C:CE:4E": ("Shelly", "WiFi Switch"),
    "00:CD:FE": ("Apple", "Computer"),
    "3C:22:FB": ("Apple", "Computer"),
    "A4:83:E7": ("Apple", "Computer"),
    "F0:18:98": ("Apple", "Computer"),
    "D4:BE:D9": ("Dell", "Computer"),
    "F8:B1:56": ("Dell", "Computer"),
    "00:1A:92": ("MSI", "Computer"),
    "04:D9:F5": ("ASUS", "Computer"),
    "24:A4:3C": ("Ubiquiti", "Access Point"),
    "74:83:C2": ("Ubiquiti", "Network Switch"),
    "B4:FB:E4": ("Ubiquiti", "Access Point"),
    "FC:EC:DA": ("Ubiquiti", "Network Switch"),
    "00:0C:42": ("MikroTik", "Router"),
    "48:8F:5A": ("MikroTik", "Router"),
    "6C:3B:6B": ("MikroTik", "Network Switch"),
    "00:09:5B": ("Netgear", "Network Switch"),
    "20:E5:2A": ("Netgear", "Access Point"),
    "C4:04:15": ("Netgear", "Router"),
}

_HINTS = {
    "Lamp": ("iot-device", "IoT", "physical"),
    "Motion Sensor": ("iot-device", "IoT", "physical"),
    "Smart Plug": ("iot-device", "IoT", "physical"),
    "Thermostat": ("iot-device", "IoT", "physical"),
    "WiFi Switch": ("iot-device", "IoT", "physical"),
    "Smart Device": ("iot-device", "IoT", "physical"),
    "TV": ("iot-device", "IoT", "physical"),
    "Printer": ("network-gear", "SW", "physical"),
    "Router": ("network-gear", "SW", "physical"),
    "Network Switch": ("network-gear", "SW", "physical"),
    "Access Point": ("network-gear", "SW", "physical"),
    "NAS": ("workstation", "WS", "physical"),
    "Computer": ("workstation", "WS", "physical"),
    "Phone": ("workstation", "WS", "physical"),
    "AI Rig": ("local-ai-inference", "AI", "ai"),
    "Hypervisor": ("proxmox-host", "PVE", "hypervisor"),
}

_MAC_RE = re.compile(r"^[0-9a-f]{2}([:-][0-9a-f]{2}){5}$", re.I)
_HEX_RE = re.compile(r"^[0-9a-f:-]{8,}$", re.I)
_CRYPTIC_RE = re.compile(r"^(esp|tuya|shelly)[-_ ]?[0-9a-f]+$", re.I)


def name_is_manual(device: dict | None) -> bool:
    if not device:
        return False
    if flag(device, "name_locked") or flag(device, "protected"):
        return True
    if device.get("source") == "fleet" or device.get("fleet_node_id"):
        return True
    return str(device.get("name_source") or "manual") == "manual"


def weak_name(name: Any, ip: Any = "") -> bool:
    text = str(name or "").strip()
    if not text:
        return True
    if norm_ip(text) or text == str(ip or "").strip():
        return True
    if _MAC_RE.match(text) or norm_mac(text) == text.lower():
        return True
    if _HEX_RE.match(text) or _CRYPTIC_RE.match(text):
        return True
    return not re.search(r"[A-Za-z]", text)


def classify_name(observed: dict) -> str:
    """Pick a readable label. The caller decides whether it may be stored."""
    blob = _blob(observed)
    if _iotish(observed):
        label = _from_keywords(blob)
        if label:
            return label
    service = _service_label(observed)
    if service:
        return service
    host = _friendly_host(observed.get("hostname"))
    if host and not weak_name(host):
        return host
    ports = _port_label(_ports(observed))
    if ports:
        return ports
    oui = _oui_label(observed.get("mac"), observed.get("vendor"))
    if oui:
        return oui
    kept = _canonical_label(observed.get("name"))
    if kept:
        return kept
    named = _friendly_host(observed.get("name"))
    if named and not weak_name(named):
        return named
    return "Device"


def unique_name(base: str, taken: list[str], current: str = "") -> str:
    label = str(base or "Device").strip() or "Device"
    used = {item.lower() for item in taken if item}
    if current.lower() == label.lower() or label.lower() not in used:
        return label[:80]
    number = 2
    while f"{label} {number}".lower() in used:
        number += 1
    return f"{label} {number}"[:80]


def decorate_observation(observed: dict, devices: list[dict], match: dict | None,
                         *, force: bool = False, explicit: bool = False) -> dict:
    """Attach an auto name only when the current label is still unlocked."""
    if match is not None and name_is_manual(match) and not explicit:
        return observed
    if match is None and str(observed.get("source") or "") in {"manual", "fleet"} and not explicit:
        return observed
    current = str((match or {}).get("name") or observed.get("name") or "")
    ip = observed.get("ip") or (match or {}).get("ip")
    view = dict(match or {})
    view.update({key: value for key, value in observed.items() if value not in (None, "", [], {})})
    view["ports"] = observed.get("ports") or view.get("ports") or []
    base = classify_name(view)
    auto_match = match is not None and str(match.get("name_source") or "") == "auto"
    replace = force or explicit or match is None or auto_match or weak_name(current, ip)
    cloned = dict(observed)
    if replace:
        own = (match or {}).get("id")
        taken = [str(device.get("name") or "") for device in devices if device.get("id") != own]
        cloned["name"] = unique_name(base, taken, "")
        cloned["name_source"] = "auto"
    elif match is None:
        cloned["name_source"] = "auto"
    else:
        cloned.pop("name", None)
    meta = dict(cloned.get("meta") or {})
    existing = (match or {}).get("meta") if isinstance((match or {}).get("meta"), dict) else {}
    hint = _HINTS.get(base)
    if hint:
        preset, badge, layer = hint
        if not existing.get("suggested_preset") and not meta.get("suggested_preset"):
            meta["suggested_preset"] = preset
        if not existing.get("badge") and not meta.get("badge"):
            meta["badge"] = badge
        if not existing.get("layer") and not meta.get("layer"):
            meta["layer"] = layer
    cloned["meta"] = meta
    return cloned


def _iotish(observed: dict) -> bool:
    meta = observed.get("meta") if isinstance(observed.get("meta"), dict) else {}
    return observed.get("kind") == "iot" or observed.get("source") in {"zigbee", "zwave"} or bool(
        meta.get("bridge") or meta.get("device_class"))


def _blob(observed: dict) -> str:
    meta = observed.get("meta") if isinstance(observed.get("meta"), dict) else {}
    parts = [
        observed.get("name"), observed.get("hostname"), observed.get("vendor"),
        observed.get("model"), meta.get("device_class"), meta.get("service"),
        meta.get("bridge"),
    ]
    return " ".join(str(part or "") for part in parts).lower()


def _from_keywords(blob: str) -> str:
    for words, label in _CLASSES:
        if any(word in blob for word in words):
            return label
    return ""


def _service_label(observed: dict) -> str:
    meta = observed.get("meta") if isinstance(observed.get("meta"), dict) else {}
    service = str(meta.get("service") or meta.get("mdns") or "").lower()
    if "_ipp." in service or "_printer." in service or "printer" in service:
        return "Printer"
    if "_smb." in service or "_afpovertcp." in service:
        return "NAS"
    if "_googlecast." in service or "_airplay." in service or "mediarenderer" in service:
        return "TV"
    if "internetgateway" in service:
        return "Router"
    return ""


def _canonical_label(value: Any) -> str:
    """Keep a label a previous pass already assigned, including its capitalisation."""
    text = str(value or "").strip()
    base = re.sub(r"\s+\d+$", "", text)
    for label in (*_HINTS, "Device"):
        if base.lower() == label.lower():
            return label
    return ""


def _friendly_host(value: Any) -> str:
    text = str(value or "").strip()
    if weak_name(text):
        return ""
    cleaned = re.sub(r"[-_]+", " ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned or weak_name(cleaned):
        return ""
    return " ".join(part.capitalize() for part in cleaned.split())


def _ports(observed: dict) -> set[int]:
    found = set()
    for row in observed.get("ports") or []:
        if isinstance(row, dict):
            try:
                found.add(int(row.get("port")))
            except (TypeError, ValueError):
                continue
        else:
            try:
                found.add(int(row))
            except (TypeError, ValueError):
                continue
    return found


def _port_label(ports: set[int]) -> str:
    if ports & {1234, 11434, 8188}:
        return "AI Rig"
    if 8006 in ports:
        return "Hypervisor"
    if ports & {515, 631, 9100}:
        return "Printer"
    if 3389 in ports or (22 in ports and ports & {139, 445, 3389}):
        return "Computer"
    if ports & {1883, 8883}:
        return "WiFi Switch"
    if ports and ports <= {80, 443, 8080, 8443}:
        return "Smart Device"
    return ""


def _oui_label(mac: Any, vendor: Any) -> str:
    text = norm_mac(mac)
    prefix = text[:8].upper() if text else ""
    if prefix in _OUI:
        return _OUI[prefix][1]
    vendor_text = str(vendor or "").lower()
    for words, label in (
        (("espressif", "tuya", "shelly"), "WiFi Switch"),
        (("philips", "lifx", "govee"), "Lamp"),
        (("apple", "dell", "msi", "asus"), "Computer"),
        (("ubiquiti", "unifi"), "Access Point"),
        (("mikrotik",), "Router"),
        (("netgear", "tp-link"), "Network Switch"),
    ):
        if any(word in vendor_text for word in words):
            return label
    return ""
