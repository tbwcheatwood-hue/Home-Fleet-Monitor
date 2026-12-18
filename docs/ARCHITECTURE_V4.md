# Home Fleet Monitor v4 — architecture and frozen contracts

Everything here is local: no external API, no cloud, no telemetry upload, no
authentication layer. ``home_fleet_monitor`` is the only implementation;
``run_monitor.py`` is a thin shim that forwards to this package.

## Runtime layout

```
home_fleet_monitor/
  config.py            paths, retention bounds, themes, refresh
  state.py             AppState passed to every blueprint
  main.py              create_app(mode="hub"|"agent"), CLI
  collectors/          base.py (contracts), nvidia, amd, intel, gpu_manager,
                       system_linux, system_windows
  fleet/discovery.py   one registry for hub + AI Lab
  storage/history_db.py SQLite WAL rollups (10 s / 60 s)
  mcc/                 manager.py, fit.py (VRAM fit), backends/*
  diagnostics/         checks.py (deterministic), ai_analyzer.py (local summary)
  ai_lab/chat_proxy.py chat proxy mounted as a blueprint
  api/                 telemetry, fleet, history, mcc, diagnostics, ai_lab
  web/templates/       cockpit.html (new UI), served at /
  web/static/          js modules, css, vendor/uplot
```

## Payload contracts

### `GET /api/v2/telemetry`

```json
{
  "ok": true,
  "ts_utc": "2026-01-01T00:00:00Z",
  "instance": {"label": "...", "hostname": "...", "os": "linux",
               "port": 5000, "version": "4.0.0", "mode": "hub"},
  "system": {...SystemSample.to_dict()...},
  "gpus": [{"index": 0, "name": "...", "vendor": "nvidia",
            "util_pct": 12.0, "mem_used_mib": 1024.0,
            "mem_total_mib": 8192.0, "vram_free_mib": 7168.0,
            "vram_used_pct": 12.5, "temp_c": 51.0, "power_w": 42.0,
            "power_limit_w": 250.0, "fan_pct": 34.0, "clock_mhz": 1400.0,
            "processes": [{"pid": 1234, "name": "ollama", "vram_mib": 900.0,
                            "type": "compute"}],
            "available": true, "reason": null}],
  "models": [{"node": "self", "server": "ollama", "model": "llama3:8b",
              "state": "loaded", "vram_mib": 5200.0}],
  "collectors": [{"vendor": "nvidia", "available": true, "reason": null}]
}
```

### `GET /api/v2/nodes`

```json
{"ok": true, "nodes": [{"id": "...", "label": "...", "host": "10.0.0.5",
  "port": 5000, "online": true, "last_seen_s": 2.1,
  "snapshot": {...telemetry subset...}}]}
```

### `GET /api/v2/history?range=15m&node=self`

```json
{"ok": true, "range": "15m", "node": "self", "bucket_seconds": 10,
 "points": [{"ts": 1767225600, "cpu_pct": 12.0, "ram_pct": 41.0,
             "gpu_temp_c": 51.0, "gpu_power_w": 42.0, "gpu_util_pct": 12.0,
             "vram_used_mib": 1024.0, "vram_total_mib": 8192.0,
             "model": "llama3:8b"}],
 "series": [{"gpu_index": 0, "points": [{"ts": 1767225600, "vram_used_mib": 1024.0}],
             "stats": {"vram_used_mib": {"min": 1000.0, "avg": 1024.0, "max": 1100.0}}}],
 "stats": {"cpu_pct": {"min": 1.0, "avg": 9.5, "max": 44.0}, "...": {}}}
```

Ranges: `15m`, `1h`, `6h`, `24h`, `7d`. `points` merges all GPUs into one
node-level series (max temperature, summed power and VRAM, mean utilisation).
`series` keeps one series per GPU index so the Node Detail view can plot a single
GPU. A node without GPUs writes index `-1`, which does not appear in `series`.

### `POST /api/v2/mcc/fit`

Request: `{"model_size_mib": 5200, "context_tokens": 8192,
"kv_mib_per_1k_tokens": 120, "nodes": ["node-a", "node-b"]}`

```json
{"ok": true, "status": "fits", "headroom_mib": 2048.0,
 "required_mib": 6180.0, "recommended_node": "node-a",
 "per_node": [{"node": "node-a", "gpu": "RTX 3060", "free_mib": 7168.0,
               "required_mib": 6180.0, "headroom_mib": 988.0,
               "status": "fits"}]}
```

Status thresholds: `fits` = headroom ≥ 15 % of free VRAM after the estimate,
`tight` = 0 … 15 %, `oom_risk` = headroom < 0.

### `GET /api/v2/diagnostics/checks`

`{"ok": true, "checks": [{"id": "...", "severity": "ok|warn|crit",
"title": "...", "detail": "...", "source": "..."}]}`

### UI contract (CSS/JS handshake)

Top bar ids: `sum-online`, `sum-vram`, `sum-power`, `alert-badge`,
`alert-count`, `pause-switch`, `theme-select`, `conn-badge`, `host-label`,
`clock`. Alert banner: `alert-banner`, `alert-text`, `alert-dismiss`,
`alert-mute`. View tabs: `button.view-tab[data-view]` with values `fleet`,
`node`, `mcc`, `diagnostics`, `ailab`. Views render into `#view-root`.

Themes: `<html data-theme="steel|avionics|carbon|cic">`; switching dispatches
`new CustomEvent("hfm:theme", {detail: {theme}})` on `document`.

## Lab map (additive)

Topology, racks, device docs and the optional MCP endpoint live in
`topology.sqlite3` inside the data directory. They do not change the telemetry
payload, the history schema or `fleet.json`. Agent mode registers the routes
and answers 503.

`GET /api/v2/topology/graph` returns fleet nodes (status taken from the fleet
registry and diagnostics) plus discovered devices. `POST /api/v2/topology/scans`
runs one of `lan`, `docker`, `proxmox`, `iot`, `tailscale`, `ai`. A LAN scan
may only target private `/24` or smaller ranges. Manual and fleet devices are
protected: discovery can fill an empty MAC, an open port, a Tailscale block or
an AI snapshot, and it cannot rename, move or delete them. Presets
(`GET /api/v2/topology/presets`) add ports and labels the same way. Tailscale
uses the local CLI (`tailscale status --json`). `HFM_TAILSCALE_API_KEY` and
`HFM_TAILSCALE_TAILNET` add the admin API when both are set. Custom AI URLs
come from the topology setting `ai_endpoints` or `HFM_AI_ENDPOINTS`. Only
private and loopback URLs are accepted. Discovered devices with a blank,
address-like, or still-automatic name get a readable label (`name_source=auto`).
Rows already stored, fleet peers, and any name marked `manual` are left as
written. `POST /api/v2/topology/arrangements/apply` moves unlocked nodes into
one of six built-in layouts or a saved snapshot. mDNS (`avahi-browse`) and a
short SSDP query add hostname hints during a LAN scan and are skipped with a
log line when they are unavailable.

`/mcp` is off unless `HFM_MCP_ENABLED=1` or the topology setting `mcp_enabled`
is on. It accepts loopback clients unless `HFM_MCP_ALLOW_LAN=1`.
`HFM_MCP_API_KEY` requires `X-API-Key`. Proxmox tokens and bridge URLs come
from the environment (`HFM_PROXMOX_*`, `HFM_ZIGBEE_URL`, `HFM_ZWAVE_URL`) and
are not written into the database.
