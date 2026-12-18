"""Local discovery workers. Every probe refuses public addresses."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .logic import (
    classify_ports,
    guess_connection,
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
    parse_tailscale_api,
    parse_tailscale_mesh,
    slug,
)

_LOG = logging.getLogger("home_fleet_monitor.topology")
_WARNED: set[str] = set()


def _warn_once(key: str, message: str) -> None:
    if key in _WARNED:
        return
    _WARNED.add(key)
    _LOG.warning(message)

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


def run_tailscale(runner=None, api_fetch=None) -> dict[str, Any]:
    """Read local `tailscale status --json`, optionally supplemented by the admin API."""
    runner = runner or _read_tailscale_status
    try:
        payload = runner()
    except Exception as exc:  # noqa: BLE001 - a missing CLI is a disabled module
        _warn_once("tailscale-status", f"tailscale status failed: {type(exc).__name__}")
        payload = None
    devices: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        mesh = parse_tailscale_mesh(payload)
        devices = list(mesh.get("devices") or [])
        links = list(mesh.get("links") or [])
    try:
        api_rows = api_fetch() if api_fetch else _tailscale_api_devices()
    except Exception as exc:  # noqa: BLE001
        _warn_once("tailscale-api", f"tailscale API failed: {type(exc).__name__}")
        api_rows = []
    known = {str(device.get("hostname") or "").lower() for device in devices if device.get("hostname")}
    for row in api_rows or []:
        host = str(row.get("hostname") or "").lower()
        if host and host in known:
            continue
        devices.append(row)
        if host:
            known.add(host)
    api_on = bool(os.environ.get("HFM_TAILSCALE_API_KEY", "").strip()
                  and os.environ.get("HFM_TAILSCALE_TAILNET", "").strip())
    if not isinstance(payload, dict) and not api_rows:
        message = "tailscale API unavailable" if api_on else "tailscale CLI not installed"
        return {"available": False, "devices": [], "links": [], "message": message}
    count = max(0, len(devices) - (1 if any(device.get("id") == "ts-self" for device in devices) else 0))
    return {"available": True, "devices": devices, "links": links,
            "message": f"{count} tailscale peers"}


def _read_tailscale_status() -> dict | None:
    try:
        proc = subprocess.run(["tailscale", "status", "--json"], capture_output=True,
                              text=True, timeout=3.0, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        _warn_once("tailscale-cli", f"tailscale CLI unavailable: {type(exc).__name__}")
        return None
    if proc.returncode != 0 or not proc.stdout:
        _warn_once("tailscale-exit", f"tailscale status exited {proc.returncode}")
        return None
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        _warn_once("tailscale-json", "tailscale status was not JSON")
        return None
    return payload if isinstance(payload, dict) else None


def _tailscale_api_devices() -> list[dict[str, Any]]:
    key = os.environ.get("HFM_TAILSCALE_API_KEY", "").strip()
    tailnet = os.environ.get("HFM_TAILSCALE_TAILNET", "").strip()
    if not key or not tailnet:
        return []
    if not re.fullmatch(r"[A-Za-z0-9._@:-]{1,80}", tailnet):
        _warn_once("tailscale-tailnet", "tailscale tailnet name was rejected")
        return []
    url = f"https://api.tailscale.com/api/v2/tailnet/{tailnet}/devices"
    request = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "Authorization": f"Bearer {key}",
    })
    try:
        with urllib.request.urlopen(request, timeout=4.0) as response:
            payload = json.loads(response.read(1_000_000).decode("utf-8", "replace"))
    except (OSError, urllib.error.URLError, ValueError, json.JSONDecodeError) as exc:
        _warn_once("tailscale-http", f"tailscale API request failed: {type(exc).__name__}")
        return []
    return parse_tailscale_api(payload)


_AI_PATHS = {
    "lmstudio": (1234, ("/api/v1/models", "/v1/models")),
    "ollama_tags": (11434, ("/api/tags",)),
    "ollama_ps": (11434, ("/api/ps",)),
    "comfy_stats": (8188, ("/system_stats",)),
    "comfy_queue": (8188, ("/queue",)),
}


def run_ai(devices: list[dict] | None = None, endpoints: str = "", fetch=None) -> dict[str, Any]:
    """Ask known private addresses about LM Studio, Ollama, ComfyUI and custom endpoints."""
    fetch = fetch or ai_get
    observations: dict[str, dict[str, Any]] = {}
    hosts = _ai_hosts(devices or [])
    asked = len(hosts)
    if hosts:
        pool = ThreadPoolExecutor(max_workers=min(8, len(hosts)))
        futures = [pool.submit(_ai_one, device_id, ip, fetch) for device_id, ip in hosts]
        deadline = time.monotonic() + 12.0
        try:
            for future in futures:
                left = deadline - time.monotonic()
                if left <= 0:
                    _warn_once("ai-budget", "AI probe stopped after the time budget")
                    break
                try:
                    device_id, snapshot = future.result(timeout=left)
                except Exception as exc:  # noqa: BLE001 - one host must not abort the sweep
                    _warn_once(f"ai-{type(exc).__name__}", f"AI probe failed: {type(exc).__name__}")
                    continue
                if not snapshot:
                    continue
                current = observations.setdefault(
                    device_id, {"id": device_id, "source": "ai", "meta": {"ai": {}}}
                )
                current["meta"]["ai"].update(snapshot)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    for url in _custom_urls(endpoints):
        result = _custom_probe(url, fetch)
        if result is None:
            continue
        host = urlparse(url).hostname or ""
        ip = norm_ip(host)
        device_id = _host_device_id(devices or [], ip) or f"ai-{slug(ip or host)}"
        current = observations.setdefault(device_id, {
            "id": device_id,
            "name": host or device_id,
            "ip": ip,
            "kind": "server",
            "source": "ai",
            "connection": guess_connection(ip),
            "meta": {"ai": {}},
        })
        current["meta"]["ai"].setdefault("custom", [])
        current["meta"]["ai"]["custom"].append(result)
        if len(current["meta"]["ai"]["custom"]) > 8:
            current["meta"]["ai"]["custom"] = current["meta"]["ai"]["custom"][:8]
    found = [row for row in observations.values() if row.get("meta", {}).get("ai")]
    if asked == 0 and not _custom_urls(endpoints):
        return {"available": True, "devices": [], "links": [], "message": "no private hosts to ask"}
    return {"available": True, "devices": found, "links": [],
            "message": f"{len(found)} hosts answered an AI probe"}


def _ai_hosts(devices: list[dict]) -> list[tuple[str, str]]:
    hosts: list[tuple[str, str]] = []
    seen: set[str] = set()
    for device in devices:
        if not isinstance(device, dict) or not device.get("id"):
            continue
        candidates = [device.get("ip")]
        meta = device.get("meta") if isinstance(device.get("meta"), dict) else {}
        tailscale = meta.get("tailscale") if isinstance(meta.get("tailscale"), dict) else {}
        if tailscale.get("ip"):
            candidates.append(tailscale.get("ip"))
        for candidate in candidates:
            ip = norm_ip(candidate)
            if not ip or ip in seen or not is_probe_target(ip):
                continue
            seen.add(ip)
            hosts.append((str(device["id"]), ip))
            if len(hosts) >= 64:
                return hosts
    return hosts


def _host_device_id(devices: list[dict], ip: str) -> str:
    if not ip:
        return ""
    for device in devices:
        if not isinstance(device, dict):
            continue
        if device.get("ip") == ip:
            return str(device.get("id") or "")
    return ""


def _custom_urls(endpoints: str) -> list[str]:
    urls = []
    for part in str(endpoints or "").split(","):
        url = part.strip()
        if url and is_local_http(url):
            urls.append(url)
        if len(urls) >= 8:
            break
    return urls


def _ai_one(device_id: str, ip: str, fetch) -> tuple[str, dict[str, Any]]:
    try:
        return device_id, _ai_snapshot(ip, fetch)
    except Exception as exc:  # noqa: BLE001
        _warn_once(f"ai-{type(exc).__name__}", f"AI probe failed: {type(exc).__name__}")
        return device_id, {}


def _ai_snapshot(ip: str, fetch) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    lm = _runtime_models(ip, 1234, ("/api/v1/models", "/v1/models"), fetch)
    if lm is not None:
        snapshot["lmstudio"] = lm
    tags = _runtime_models(ip, 11434, ("/api/tags",), fetch)
    running = _runtime_models(ip, 11434, ("/api/ps",), fetch)
    if tags is not None or running is not None:
        snapshot["ollama"] = {
            "ok": bool((tags or {}).get("ok") or (running or {}).get("ok")),
            "models": (tags or {}).get("models") or [],
            "running": (running or {}).get("models") or [],
            "latency_ms": (tags or running or {}).get("latency_ms"),
        }
    stats = _one_json(ip, 8188, "/system_stats", fetch)
    queue = _one_json(ip, 8188, "/queue", fetch)
    if stats is not None or queue is not None:
        block = {"ok": bool((stats or {}).get("ok") or (queue or {}).get("ok")),
                 "latency_ms": (stats or queue or {}).get("latency_ms"),
                 "queue": _queue_depth((queue or {}).get("body"))}
        if isinstance((stats or {}).get("body"), dict):
            block.update(_comfy_gpu(stats["body"]))
        snapshot["comfyui"] = block
    return snapshot


def _runtime_models(ip: str, port: int, paths: tuple[str, ...], fetch) -> dict[str, Any] | None:
    seen = False
    models: list[str] = []
    latency = None
    ok = False
    for path in paths:
        hit = _one_json(ip, port, path, fetch)
        if hit is None:
            continue
        seen = True
        latency = hit.get("latency_ms")
        if hit.get("ok"):
            ok = True
            models = _model_names(hit.get("body")) or models
            if models:
                break
    if not seen:
        return None
    return {"ok": ok, "models": models[:12], "latency_ms": latency}


def _one_json(ip: str, port: int, path: str, fetch) -> dict[str, Any] | None:
    try:
        hit = fetch(ip, port, path)
    except Exception as exc:  # noqa: BLE001 - one closed port must not stop the sweep
        _warn_once(f"ai-{type(exc).__name__}", f"AI probe failed: {type(exc).__name__}")
        return None
    return hit if isinstance(hit, dict) else None


def _model_names(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []
    rows = payload.get("data")
    if not isinstance(rows, list):
        rows = payload.get("models")
    if not isinstance(rows, list):
        return []
    names = []
    for row in rows:
        if isinstance(row, dict):
            name = row.get("id") or row.get("name") or row.get("model")
        else:
            name = row
        if name:
            names.append(str(name)[:80])
        if len(names) >= 12:
            break
    return names


def _queue_depth(payload: Any) -> int:
    if not isinstance(payload, dict):
        return 0
    running = payload.get("queue_running")
    pending = payload.get("queue_pending")
    depth = 0
    if isinstance(running, list):
        depth += len(running)
    if isinstance(pending, list):
        depth += len(pending)
    return depth


def _comfy_gpu(payload: dict) -> dict[str, Any]:
    devices = payload.get("devices")
    if not isinstance(devices, list) or not devices or not isinstance(devices[0], dict):
        return {}
    row = devices[0]
    out: dict[str, Any] = {}
    if row.get("name"):
        out["gpu"] = str(row["name"])[:40]
    try:
        total = float(row.get("vram_total"))
        free = float(row.get("vram_free"))
    except (TypeError, ValueError):
        return out
    if total > 0:
        out["vram_used_pct"] = round(100 * (1 - (free / total)), 1)
    return out


def _custom_probe(url: str, fetch) -> dict[str, Any] | None:
    parsed = urlparse(url)
    host = parsed.hostname or ""
    ip = norm_ip(host) or host
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None
    path = parsed.path or "/"
    hit = _one_json(str(ip), int(port), path, fetch)
    if hit is None:
        return None
    name = (parsed.hostname or "endpoint")[:40]
    return {"name": name, "ok": bool(hit.get("ok")), "latency_ms": hit.get("latency_ms")}


def ai_get(ip: str, port: int, path: str, timeout: float = 0.45) -> dict[str, Any] | None:
    if not str(path).startswith("/") or ".." in path:
        return None
    url = f"http://{ip}:{int(port)}{path}"
    if not is_local_http(url):
        return None
    request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    opener = urllib.request.build_opener(_NoRedirect)
    started = time.monotonic()
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(16000)
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        try:
            body = exc.read(16000)
        except OSError:
            body = b""
    except (OSError, urllib.error.URLError, ValueError):
        return None
    latency = round((time.monotonic() - started) * 1000, 1)
    text = body.decode("utf-8", "replace")
    try:
        parsed = json.loads(text) if text else {}
    except ValueError:
        parsed = {}
    return {"ok": status < 500, "status": status, "body": parsed, "latency_ms": latency}


def browse_service_names(timeout: float = 1.0) -> list[dict[str, str]]:
    """Optional mDNS and SSDP hints. A missing tool disables only this lookup."""
    rows: list[dict[str, str]] = []
    try:
        rows.extend(_browse_mdns(timeout))
    except Exception:  # noqa: BLE001
        _warn_once("mdns", "mDNS browse unavailable")
    try:
        rows.extend(_browse_ssdp(min(timeout, 0.6)))
    except Exception:  # noqa: BLE001
        _warn_once("ssdp", "SSDP browse unavailable")
    return rows


def annotate_names(raw: dict[str, Any], hints: list[dict]) -> dict[str, Any]:
    by_ip: dict[str, dict] = {}
    for hint in hints or []:
        if not isinstance(hint, dict):
            continue
        ip = norm_ip(hint.get("ip"))
        if ip and ip not in by_ip:
            by_ip[ip] = hint
    for device in raw.get("devices") or []:
        if not isinstance(device, dict):
            continue
        hint = by_ip.get(norm_ip(device.get("ip")))
        if not hint:
            continue
        meta = dict(device.get("meta") or {})
        service = str(hint.get("service") or "")[:80]
        if service and not meta.get("service"):
            meta["service"] = service
            device["meta"] = meta
        hostname = str(hint.get("hostname") or "")[:80]
        if hostname and not device.get("hostname"):
            device["hostname"] = hostname
    return raw


def parse_avahi(text: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    for line in str(text or "").splitlines():
        if not line.startswith("="):
            continue
        parts = line.split(";")
        if len(parts) < 8:
            continue
        ip = norm_ip(parts[7])
        if not ip:
            continue
        host = parts[6].split(".", 1)[0] if len(parts) > 6 else ""
        found.append({
            "ip": ip,
            "hostname": str(parts[3] or host)[:80],
            "service": str(parts[4] or "")[:80],
        })
    return found


def parse_ssdp(text: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    for block in re.split(r"\n\s*\n", str(text or "")):
        ip = ""
        service = ""
        for line in block.splitlines():
            head, _, value = line.partition(":")
            key = head.strip().lower()
            value = value.strip()
            if key == "st":
                service = value[:80]
            elif key in {"location", "al"}:
                host = urlparse(value).hostname or ""
                ip = norm_ip(host) or ip
        if ip:
            found.append({"ip": ip, "hostname": "", "service": service})
    return found


def _browse_mdns(timeout: float) -> list[dict[str, str]]:
    if shutil.which("avahi-browse") is None:
        _warn_once("mdns-missing", "mDNS browse skipped: avahi-browse is not installed")
        return []
    try:
        proc = subprocess.run(
            ["avahi-browse", "-artpk"],
            capture_output=True,
            text=True,
            timeout=max(0.2, timeout),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        _warn_once("mdns-failed", "mDNS browse failed")
        return []
    return parse_avahi(proc.stdout or "")


def _browse_ssdp(timeout: float) -> list[dict[str, str]]:
    payload = (
        "M-SEARCH * HTTP/1.1\r\n"
        "HOST: 239.255.255.250:1900\r\n"
        "MAN: \"ssdp:discover\"\r\n"
        "MX: 1\r\n"
        "ST: ssdp:all\r\n\r\n"
    ).encode("ascii")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(max(0.2, min(timeout, 1.0)))
        sock.sendto(payload, ("239.255.255.250", 1900))
        chunks: list[str] = []
        while len(chunks) < 12:
            try:
                data, _addr = sock.recvfrom(2048)
            except (TimeoutError, socket.timeout):
                break
            chunks.append(data.decode("utf-8", "replace"))
    except OSError:
        _warn_once("ssdp-unavailable", "SSDP browse unavailable")
        return []
    finally:
        sock.close()
    return parse_ssdp("\n\n".join(chunks))
