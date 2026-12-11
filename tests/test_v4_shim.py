"""The compatibility launcher must stay a thin shim."""

from __future__ import annotations

from pathlib import Path

import run_monitor


def test_shim_forwards_known_flags_and_drops_ignored_ones(monkeypatch):
    seen = {}

    def fake_main(argv):
        seen["argv"] = argv
        return 0

    monkeypatch.setattr(run_monitor, "monitor_main", fake_main)
    assert run_monitor.cli_main(
        ["--host", "0.0.0.0", "--no-discovery", "--debug", "--agent"]
    ) == 0
    assert seen["argv"] == ["--host", "0.0.0.0", "--agent"]


def test_shim_source_stays_small():
    path = Path(__file__).resolve().parents[1] / "run_monitor.py"
    assert path.stat().st_size < 1500, "run_monitor.py must stay a thin shim"
