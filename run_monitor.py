#!/usr/bin/env python3
"""Backwards-compatible launcher for Home Fleet Monitor.

All work happens in ``home_fleet_monitor``. This file only exists so that
``python run_monitor.py`` keeps working for existing shortcuts and scripts.

Two old flags are accepted and ignored:

* ``--no-discovery`` — LAN discovery is already off unless you enable it.
* ``--debug`` — the cockpit never runs Flask in debug mode.
"""

from __future__ import annotations

import sys

from home_fleet_monitor.main import main as monitor_main

IGNORED_FLAGS = ("--no-discovery", "--debug")


def cli_main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    return monitor_main([arg for arg in args if arg not in IGNORED_FLAGS])


if __name__ == "__main__":
    sys.exit(cli_main())
