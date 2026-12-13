"""Local discovery workers. Every probe refuses public addresses."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .logic import (
    classify_ports,
    guess_subnet,
    interpret_probe,
    is_probe_target,
    is_scan_host,
    networks_from_local,
    norm_ip,
    norm_mac,
    parse_arp,
    parse_docker_ps,
    parse_iot_payload,
    parse_proxmox_resources,
    parse_tailscale,
    slug,
)

_HTTP_PORTS = {80, 443, 5000, 8006, 8080, 8123, 8443, 8765}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ARG002
        return None


def is_local_http(url: str) -> bool:
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.lower().rstrip(".")
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith((".local", ".lan", ".home")):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(is_probe_target(addr))


def ping_host(ip: str) -> tuple[bool, float | None]:
    if not is_probe_target(ip):
        return False, None
    if os.name == "nt":
        command = ["ping", "-n", "1", "-w", "800", ip]
    else:
        command = ["ping", "-c", "1", "-W", "1", "-n", ip]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=1.8, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False, None
    match = re.search(r"time[=<]([0-9.]+)\s*ms", proc.stdout or "")
    latency = float(match.group(1)) if match else None
    return proc.returncode == 0, latency


def tcp_open(ip: str, port: int, timeout: float = 0.3) -> bool:
    if not is_probe_target(ip):
        return False
    try:
        port_i = int(port)
    except (TypeError, ValueError):
        return False
    if not 1 <= port_i <= 65535:
        return False
    try:
        with socket.create_connection((ip, port_i), timeout=timeout):
            return True
    except OSError:
        return False


def http_health(ip: str, port: int, timeout: float = 0.6) -> int | None:
    if not is_probe_target(ip):
        return None
    try:
        port_i = int(port)
    except (TypeError, ValueError):
        return None
    if port_i not in _HTTP_PORTS:
        return None
    url = f"http://{ip}:{port_i}/health"
    if not is_local_http(url):
        return None
    request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            response.read(2048)
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (OSError, urllib.error.URLError, ValueError):
        return None


def read_arp_text() -> str:
    proc_path = Path("/proc/net/arp")
    if proc_path.is_file():
        try:
            return proc_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    try:
        proc = subprocess.run(["ip", "neigh"], capture_output=True, text=True,
                              timeout=2.0, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout or ""


def local_address_pairs() -> list[tuple[str, int]]:
    try:
        import psutil
    except ImportError:
        return []
    pairs: list[tuple[str, int]] = []
    try:
        tables = psutil.net_if_addrs()
    except Exception:  # noqa: BLE001 - a NIC probe must not sink discovery
        return []
    for addresses in tables.values():
        for address in addresses:
            if getattr(address, "family", None) != socket.AF_INET:
                continue
            ip = norm_ip(getattr(address, "address", ""))
            mask = str(getattr(address, "netmask", "") or "")
            prefix = 24
            if mask:
                try:
                    prefix = ipaddress.IPv4Network(f"0.0.0.0/{mask}").prefixlen
                except ValueError:
                    prefix = 24
            if ip:
                pairs.append((ip, prefix))
    return pairs


def _pool_map(fn, items: list, workers: int) -> list:
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=min(workers, len(items))) as pool:
        return list(pool.map(fn, items))


def run_lan(plan: dict[str, Any] | None = None, *, ping=ping_host, tcp=tcp_open,
            arp=None, http=http_health, tailscale=None, workers: int = 24) -> dict[str, Any]:
    plan = dict(plan or {})
    if plan.get("error"):
        return {"available": False, "devices": [], "links": [], "message": str(plan["error"])}
    if not plan.get("hosts"):
        planned = networks_from_local(local_address_pairs())
        if planned.get("error"):
            return {"available": False, "devices": [], "links": [], "message": planned["error"]}
        plan = planned
    hosts = [ip for ip in plan.get("hosts") or [] if is_scan_host(ip)]
    ports = [int(port) for port in (plan.get("ports") or [])][:16]
    arp_rows = parse_arp(arp() if arp is not None else read_arp_text())
    arp_map = {row["ip"]: row["mac"] for row in arp_rows}
    for ip in arp_map:
        if ip not in hosts and is_scan_host(ip):
            hosts.append(ip)
    hosts = hosts[:1024]

    ping_rows = _pool_map(lambda ip: (ip, *ping(ip)), hosts, workers)
    ping_map = {ip: (ok, latency) for ip, ok, latency in ping_rows}

    def _probe(ip: str) -> dict[str, Any] | None:
        try:
            return _probe_one(ip)
        except Exception:  # noqa: BLE001 - one bad host must not abort the sweep
            return None

    def _probe_one(ip: str) -> dict[str, Any] | None:
        ok, latency = ping_map.get(ip, (False, None))
        mac = arp_map.get(ip, "")
        open_ports: list[int] = []
        interesting = ok or bool(mac)
        check_ports = ports if interesting else [port for port in ports if port in {22, 80, 443, 8006}]
        for port in check_ports:
            if tcp(ip, port):
                open_ports.append(port)
        if not ok and not mac and not open_ports:
            return None
        http_status = None
        for port in open_ports:
            if port in _HTTP_PORTS:
                http_status = http(ip, port)
                if http_status is not None:
                    break
        status = interpret_probe(ok, latency, bool(open_ports), http_status)
        ident = mac or ip
        return {
            "id": f"lan-{slug(norm_mac(mac) or ip)}",
            "name": ip,
            "kind": classify_ports(open_ports),
            "source": "lan",
            "connection": "lan",
            "ip": ip,
            "mac": mac,
            "subnet": guess_subnet(ip),
            "ports": [{"port": port, "proto": "tcp", "service": ""} for port in open_ports],
            "probe_status": status,
            "probe_latency_ms": latency,
            "probe_detail": f"ping={'ok' if ok else 'fail'} ports={','.join(map(str, open_ports)) or '-'}",
            "meta": {"discovery": ident[:40]},
        }

    devices = [row for row in _pool_map(_probe, hosts, workers) if row]
    if tailscale is None:
        extra = _tailscale_devices()
    else:
        extra = tailscale() or []
    known_ips = {row.get("ip") for row in devices}
    for row in extra:
        if row.get("ip") and row["ip"] in known_ips:
            continue
        devices.append(row)
    return {"available": True, "devices": devices, "links": [],
            "message": f"{len(devices)} devices responding or in the neighbour table"}


def _tailscale_devices() -> list[dict[str, Any]]:
    try:
        proc = subprocess.run(["tailscale", "status", "--json"], capture_output=True,
                              text=True, timeout=3.0, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0 or not proc.stdout:
        return []
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return []
    return parse_tailscale(payload)


def run_docker() -> dict[str, Any]:
    try:
        proc = subprocess.run(
            ["docker", "ps", "-a", "--format", "{{json .}}"],
            capture_output=True, text=True, timeout=8.0, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "devices": [], "links": [],
                "message": f"docker CLI unavailable ({type(exc).__name__})"}
    if proc.returncode != 0:
        detail = (proc.stderr or "docker ps failed").strip().splitlines()
        return {"available": False, "devices": [], "links": [],
                "message": (detail[0] if detail else "docker ps failed")[:180]}
    return parse_docker_ps(proc.stdout or "")


def _proxmox_host_ok(host: str) -> bool:
    if not host or any(mark in host for mark in ("/", " ", "@", "\\")):
        return False
    if host == "localhost" or host.endswith((".local", ".lan", ".home")):
        return True
    if is_probe_target(host):
        return True
    return re.fullmatch(r"[A-Za-z0-9-]{1,63}", host) is not None


def run_proxmox(options: dict[str, Any] | None = None) -> dict[str, Any]:
    options = options or {}
    host = str(options.get("host") or os.environ.get("HFM_PROXMOX_HOST") or "").strip()
    if not _proxmox_host_ok(host):
        if not host:
            return {"available": False, "devices": [], "links": [],
                    "message": "Proxmox host is not configured"}
        return {"available": False, "devices": [], "links": [],
                "message": "Proxmox host must be a private address or local name"}
    try:
        port = int(options.get("port") or os.environ.get("HFM_PROXMOX_PORT") or 8006)
    except (TypeError, ValueError):
        port = 8006
    if not 1 <= port <= 65535:
        port = 8006
    token_id = str(options.get("token_id") or os.environ.get("HFM_PROXMOX_TOKEN_ID") or "")
    token_secret = str(options.get("token_secret") or os.environ.get("HFM_PROXMOX_TOKEN_SECRET") or "")
    if not token_id or not token_secret:
        return {"available": False, "devices": [], "links": [],
                "message": "Proxmox API token is not configured"}
    verify = str(options.get("verify_tls") if options.get("verify_tls") is not None
                 else os.environ.get("HFM_PROXMOX_VERIFY_TLS") or "").lower() in {"1", "true", "yes"}
    url = f"https://{host}:{port}/api2/json/cluster/resources"
    request = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "Authorization": f"PVEAPIToken={token_id}={token_secret}",
    })
    context = ssl.create_default_context() if verify else ssl._create_unverified_context()
    try:
        with urllib.request.urlopen(request, timeout=8.0, context=context) as response:
            payload = json.loads(response.read(1_000_000).decode("utf-8", "replace"))
    except (OSError, urllib.error.URLError, ValueError, json.JSONDecodeError) as exc:
        return {"available": False, "devices": [], "links": [],
                "message": f"Proxmox request failed ({type(exc).__name__})"}
    rows = payload.get("data") if isinstance(payload, dict) else None
    parsed = parse_proxmox_resources(rows if isinstance(rows, list) else [])
    parsed["message"] = parsed.get("message") or "proxmox inventory imported"
    return parsed


def run_iot() -> dict[str, Any]:
    devices: list[dict[str, Any]] = []
    notes: list[str] = []
    configured = False
    for source, env_name in (("zigbee", "HFM_ZIGBEE_URL"), ("zwave", "HFM_ZWAVE_URL")):
        url = os.environ.get(env_name, "").strip()
        if not url:
            continue
        configured = True
        if not is_local_http(url):
            notes.append(f"{source} URL is not a local address")
            continue
        request = urllib.request.Request(url, headers={"Accept": "application/json"})
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=6.0) as response:
                payload = json.loads(response.read(1_000_000).decode("utf-8", "replace"))
        except (OSError, urllib.error.URLError, ValueError, json.JSONDecodeError) as exc:
            notes.append(f"{source} bridge unavailable ({type(exc).__name__})")
            continue
        parsed = parse_iot_payload(payload, source)
        devices.extend(parsed.get("devices") or [])
        notes.append(parsed.get("message") or source)
    if not configured:
        return {"available": False, "devices": [], "links": [],
                "message": "Zigbee and Z-Wave bridges are not configured"}
    return {"available": True, "devices": devices, "links": [],
            "message": "; ".join(notes) or "no bridge devices"}
