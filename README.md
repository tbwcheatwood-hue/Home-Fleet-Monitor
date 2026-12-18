# Home Fleet Monitor

A local dashboard for **system health, GPU use and a small home fleet**. Each
machine runs the same Python app. One machine is the hub and shows the cockpit;
the other machines can run as headless agents.

No cloud, no external API, no account and no login. The charts (uPlot) and the
stylesheet are bundled in the repository, so the dashboard works offline.

## Quick start

```bash
git clone https://github.com/tbwcheatwood-hue/Home-Fleet-Monitor.git
cd Home-Fleet-Monitor

./setup_linux.sh                 # one time: local .venv with Flask + psutil
./start_linux.sh                 # cockpit at http://127.0.0.1:5000
```

Windows: run `setup_windows.bat` once, then `start_monitor.bat`.

LAN access (so other machines can open this dashboard):

```bash
./start_linux.sh --host 0.0.0.0 --name "Ubuntu Station"
```

The launcher picks the first free port from 5000. The console prints the exact
URL. `run_monitor.py` is a thin compatibility shim for old shortcuts and starts
the same cockpit.

## Two modes

| Mode | Command | What it serves |
| --- | --- | --- |
| Hub | `./start_linux.sh` or `home-fleet-monitor` | Cockpit UI, telemetry, nodes, history, Model Control, Diagnostics, AI Lab |
| Agent | `./start_linux.sh --agent` or `home-fleet-agent` | Collectors and the telemetry/node API only (no UI, history, MCC or AI Lab) |

The hub binds to `127.0.0.1` unless you pass `--host 0.0.0.0`. The app has no
authentication layer by design: use it only on a trusted network.

## What the cockpit shows

| View | Contents |
| --- | --- |
| Fleet Matrix | One card per node: CPU, RAM, uptime, per-GPU temperature, power, utilisation, VRAM and the loaded model |
| Node Detail | History charts for GPU temperature, power, utilisation and VRAM; window min/avg/max; per-GPU process list with a two-click stop on this machine |
| Model Control | Free VRAM per node and a VRAM-fit estimate (`fits`, `tight`, `oom_risk`) before you load a model |
| Diagnostics | Deterministic checks for temperature, VRAM, RAM, CPU, disk, offline nodes and clock skew, plus a local plain-language summary |
| AI Lab | Local model registry (Ollama 11434, LM Studio 1234, llama.cpp 8080, vLLM 8000) and a local chat request |
| Topology | Zoomable map of fleet nodes, Tailscale edges and local AI runtimes, with layout presets, auto-naming, live health and a docs drawer |
| Presets | Eight built-in node templates plus custom presets, applied without overwriting notes or metrics |
| Rack | Physical rack elevation, front and rear, with port-to-port patch cables |

The UI has four dark themes (`steel`, `avionics`, `carbon`, `cic`) and threshold
alerts in the browser. Charts use vendored uPlot; there is no Plotly bundle.

## Collectors

| Vendor | Source | Notes |
| --- | --- | --- |
| NVIDIA | `nvidia-smi` | Utilisation, VRAM, temperature, power, fan, clock, per-process VRAM |
| AMD | `rocm-smi` JSON, or amdgpu sysfs | VRAM, busy %, temperature, power, clock when the driver reports them |
| Intel | i915 sysfs; optional `intel_gpu_top` | Frequency and temperature from sysfs; utilisation only when `HFM_ENABLE_INTEL_GPU_TOP=1` |
| System | `psutil` | CPU, RAM, swap, disks, network rates, uptime |

A missing tool or a driver field that is not exposed becomes an explicit
`unavailable` state or `—`. No value is invented.

## Local data

Settings and history live in the user data directory:

- Linux: `~/.local/share/home-fleet-monitor/`
- Windows: `%LOCALAPPDATA%\HomeFleetMonitor\`
- Override: `HFM_DATA_DIR=/some/path`

Files: `settings.json`, `history.sqlite3` (WAL, 10 s and 60 s rollups,
7–30 day retention), `fleet.json` (peer list) and `topology.sqlite3`
(canvas positions, racks, cables and device notes). Discovery never rewrites
`fleet.json`. Nothing is uploaded.

History slices: `15m`, `1h`, `6h`, `24h`, `7d`. The API returns one merged
node series plus one series per GPU index.

## Fleet peers

Add peers with `POST /api/v2/nodes` or use **Scan LAN** in the Fleet Matrix.
Discovery uses UDP broadcast on port 51015. A discovered peer is monitor-only
by default; remote model actions need `allow_control` on that peer.

## API (local)

| Method and path | Purpose |
| --- | --- |
| `GET /api/v2/telemetry` | Cached system, GPU and model snapshot |
| `GET /api/v2/nodes` | This node plus peers |
| `POST /api/v2/nodes` | Add or update a peer |
| `GET /api/v2/history?range=15m` | History points, per-GPU series and stats |
| `GET /api/v2/mcc/cards` | Free VRAM per GPU |
| `POST /api/v2/mcc/fit` | VRAM-fit estimate |
| `POST /api/v2/mcc/load` | Load a model on a local or private-LAN endpoint |
| `GET /api/v2/diagnostics/checks` | Deterministic checks |
| `POST /api/v2/diagnostics/report` | Local analysis summary |
| `GET /api/v2/ai-lab/registry` | Fleet model registry |
| `POST /api/v2/ai-lab/chat` | One non-streaming chat request to a local endpoint |
| `GET /healthz` | Process health and node count |

## Tests and lint

```bash
./.venv/bin/python -m pytest -q
./.venv/bin/python -m ruff check .
```

The suite uses fakes and temporary databases. It needs no GPU hardware, no AI
server and no network. The CI workflow runs lint and tests on Linux and Windows.

## Layout

```
home_fleet_monitor/
  main.py               app factory, hub/agent CLI
  config.py             data paths, retention, themes
  state.py              AppState for every blueprint
  collectors/           nvidia, amd, intel, gpu_manager, system_linux/windows
  fleet/discovery.py    peer list, polling, UDP LAN discovery
  storage/history_db.py SQLite WAL rollups and queries
  mcc/                  VRAM-fit manager and local backends
  diagnostics/          deterministic checks and local analyzer
  ai_lab/chat_proxy.py  local model registry and chat proxy
  api/                  telemetry, fleet, history, mcc, diagnostics, ai_lab, actions
  web/                  cockpit.html, ES modules, CSS, vendored uPlot
run_monitor.py          compatibility shim
start_linux.sh          Linux launcher
start_monitor.bat       Windows launcher
deploy/                 systemd unit example
tests/                  pytest suite
docs/                   architecture and install notes
```

## Security

Bind to the LAN only on a trusted network. The app has no login, no tokens and
no read-only mode. Do not expose it to the internet or forward its port.

## License

MIT — see [LICENSE](LICENSE). Vendored uPlot keeps its own MIT license in
`home_fleet_monitor/web/static/vendor/uplot/LICENSE.txt`.
