#!/usr/bin/env bash
# Home Fleet Monitor — start on Linux (Ubuntu Station / Ubuntu Portable).
#
# Starts the cockpit at http://127.0.0.1:5000.
#
# LAN access (so the other machines can open THIS monitor):
#   ./start_linux.sh --host 0.0.0.0
# Friendly fleet name:
#   ./start_linux.sh --name "Ubuntu Station"
# Headless secondary node (no UI, telemetry API only):
#   ./start_linux.sh --agent
# Extra flags pass through to the launcher (--port, --no-browser, …).
set -e
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  echo "[start] no .venv yet — running setup first…"
  ./setup_linux.sh
fi

echo "[start] Home Fleet Monitor cockpit"
exec ./.venv/bin/python -m home_fleet_monitor.main "$@"
