# Home Fleet Monitor — Installation Guide

Local system, GPU and fleet dashboard for Windows 11 and Ubuntu Linux. No AI
model, cloud service or external telemetry is required.

## System requirements

| Item | Requirement |
| --- | --- |
| OS | Windows 11, or Ubuntu 22.04+ (other modern Linux likely works) |
| Python | 3.10+ (3.11 and 3.13 run in CI) |
| Disk | About 2 MB of source plus a virtual environment |
| Network | Optional LAN binding for fleet peers on a trusted network |

Optional tools (monitoring degrades honestly without them):

- **NVIDIA:** `nvidia-smi` on PATH
- **AMD:** `rocm-smi` on PATH, or readable amdgpu sysfs
- **Intel (Linux):** `intel-gpu-tools`; utilisation also needs
  `HFM_ENABLE_INTEL_GPU_TOP=1` and perf permissions — see
  [INTEL_GPU.md](INTEL_GPU.md)

## Install from GitHub

```bash
git clone https://github.com/tbwcheatwood-hue/Home-Fleet-Monitor.git
cd Home-Fleet-Monitor
```

### Linux

```bash
./setup_linux.sh
./start_linux.sh                          # http://127.0.0.1:5000
./start_linux.sh --host 0.0.0.0 --port 5000 --no-browser
./start_linux.sh --agent --port 5001      # headless secondary node
```

For a systemd unit, copy `deploy/home-fleet-monitor.service`, adjust
`WorkingDirectory`, then enable it. The example starts the hub with
`home-fleet-monitor`; use `home-fleet-agent` for an agent node.

### Windows

1. Install Python and enable **Add python.exe to PATH**.
2. Extract or clone the repository.
3. Double-click `setup_windows.bat` once.
4. Double-click `start_monitor.bat` → `http://127.0.0.1:5000`.
5. Optional LAN: start with `--host 0.0.0.0`. Allow inbound TCP to the monitor
   port from your trusted LAN only.

`start_windows_silent.vbs` starts an agent node with no console window and logs
to `%LOCALAPPDATA%\HomeFleetMonitor\agent.log`.

## Configuration and data

Everything lives in the user data directory:

- Linux: `~/.local/share/home-fleet-monitor/`
- Windows: `%LOCALAPPDATA%\HomeFleetMonitor\`
- Override: `HFM_DATA_DIR=/some/path`

| File | Purpose |
| --- | --- |
| `settings.json` | host, port, label, refresh interval, theme, retention, alerts |
| `history.sqlite3` | local metric history (WAL, 10 s and 60 s rollups) |
| `fleet.json` | peer monitors and `allow_control` |

All runtime files are gitignored. Do not copy another install's `fleet.json`
with private addresses into a new checkout.

## Fleet peers

Open the **Fleet Matrix** and press **Scan LAN**, or add peers through
`POST /api/v2/nodes` with `{"name": "...", "host": "...", "port": 5000}`.
Discovery uses UDP broadcast on port 51015. Peers are monitor-only until you
enable `allow_control` for that peer.

## Updating an existing install

1. Stop the running monitor (Ctrl+C or stop the service).
2. Back up `settings.json` and `fleet.json` from the data directory.
3. `git pull` (or copy the updated source, keeping `.venv` and the data dir).
4. Re-run `setup_*` only if dependencies changed.
5. Start again and open `/healthz`; confirm the version and a rising sample
   count.

## Uninstall

1. Stop or disable the systemd unit or scheduled task.
2. Delete the application directory and `.venv`.
3. Optionally delete the data directory.
4. Remove any firewall rule you added for the monitor port.

## Troubleshooting

See the main [README.md](../README.md). Common items:

- The first seconds show `—` until the first sample tick completes.
- A peer is offline when its monitor is not running or not reachable on its
  monitor port.
- Intel GPU utilisation needs `intel_gpu_top` and perf permissions — see
  [INTEL_GPU.md](INTEL_GPU.md).
