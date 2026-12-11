"""v4 diagnostics: thresholds, honest unknown states and the local summary."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from home_fleet_monitor.diagnostics import checks as diag
from home_fleet_monitor.diagnostics.ai_analyzer import summarize
from home_fleet_monitor.utils import utc_now_iso


def _payload(**overrides):
    payload = {
        "ts_utc": utc_now_iso(),
        "system": {"cpu_pct": 10.0, "ram_pct": 40.0, "disks": []},
        "gpus": [{"index": 0, "name": "GPU 0", "temp_c": 50.0,
                  "mem_used_mib": 1000.0, "mem_total_mib": 8000.0,
                  "available": True}],
        "collectors": [],
    }
    payload.update(overrides)
    return payload


def _ids(checks):
    return {check["id"] for check in checks}


def test_gpu_temperature_warn_and_crit_thresholds():
    warn = diag.gpu_checks([{"name": "GPU", "temp_c": 86.0}])
    crit = diag.gpu_checks([{"name": "GPU", "temp_c": 91.0}])
    assert warn[0]["severity"] == "warn"
    assert crit[0]["severity"] == "crit"
    assert "86" in warn[0]["detail"]


def test_gpu_vram_pressure_uses_used_of_total():
    checks = diag.gpu_checks([{"name": "GPU", "mem_used_mib": 7700.0,
                               "mem_total_mib": 8000.0}])
    assert checks[0]["id"] == "vram_pressure"
    assert checks[0]["severity"] == "crit"


def test_unavailable_gpu_is_a_warn_not_a_number():
    checks = diag.gpu_checks([{"name": "AMD", "available": False,
                               "reason": "rocm-smi missing"}])
    assert checks[0]["severity"] == "warn"
    assert "rocm-smi" in checks[0]["detail"]


def test_gpu_without_metrics_produces_no_check():
    assert diag.gpu_checks([{"name": "GPU", "available": True}]) == []


def test_system_pressure_and_disk_checks():
    checks = diag.system_checks({
        "ram_pct": 85.0, "cpu_pct": 96.0,
        "disks": [{"mountpoint": "/", "pct": 95.0},
                  {"mountpoint": "/data", "used_pct": 50.0}],
    })
    by_id = {(check["id"], check["title"]): check for check in checks}
    assert by_id[("ram_pressure", "Memory pressure")]["severity"] == "warn"
    assert by_id[("cpu_pressure", "CPU pressure")]["severity"] == "crit"
    assert by_id[("disk_pressure", "Disk /")]["severity"] == "crit"
    assert by_id[("disk_pressure", "Disk /data")]["severity"] == "ok"
    assert all(check["hint"] for check in checks)


def test_offline_node_is_crit_and_stale_node_is_warn():
    offline = diag.node_checks([{"id": "peer", "label": "Peer", "online": False}])
    assert offline[0]["severity"] == "crit"
    assert offline[0]["source"] == "fleet"

    stale = diag.node_checks([{"id": "peer", "label": "Peer", "online": True,
                               "last_seen_s": 45.0}])
    assert stale[0]["severity"] == "warn"
    assert "45" in stale[0]["detail"]


def test_collector_unavailable_is_reported():
    checks = diag.collector_checks({"collectors": [
        {"vendor": "intel", "available": False, "reason": "no i915 card"},
        {"vendor": "nvidia", "available": True},
    ]})
    assert len(checks) == 1
    assert checks[0]["severity"] == "warn"
    assert "no i915 card" in checks[0]["detail"]


def test_clock_check_thresholds_and_bad_timestamp():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    fresh = (now - timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    warn = (now - timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    crit = (now - timedelta(seconds=400)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert diag.clock_check(fresh, now=now) == []
    assert diag.clock_check(warn, now=now)[0]["severity"] == "warn"
    assert diag.clock_check(crit, now=now)[0]["severity"] == "crit"
    assert diag.clock_check("not-a-date", now=now)[0]["severity"] == "unknown"
    assert diag.clock_check(None, now=now) == []


def test_run_checks_without_telemetry_is_unknown():
    result = diag.run_checks(None)
    assert len(result) == 1
    assert result[0]["id"] == "no_telemetry"
    assert result[0]["severity"] == "unknown"


def test_run_checks_combines_every_source():
    checks = diag.run_checks(_payload(), [{"id": "self", "label": "Self",
                                          "online": True, "last_seen_s": 0.0}])
    assert {"gpu_safe_temp", "vram_pressure", "ram_pressure", "cpu_pressure"} <= _ids(checks)
    assert diag.worst_severity(checks) == "ok"


def test_worst_severity_ordering_and_empty():
    assert diag.worst_severity([]) == "ok"
    assert diag.worst_severity([{"severity": "ok"}, {"severity": "warn"}]) == "warn"
    assert diag.worst_severity([{"severity": "warn"}, {"severity": "crit"}]) == "crit"
    assert diag.worst_severity([{"severity": "weird"}]) == "unknown"


def test_summarize_counts_and_headline():
    checks = [
        {"id": "a", "severity": "crit", "title": "A", "detail": "hot"},
        {"id": "b", "severity": "warn", "title": "B", "detail": "warm",
         "hint": "cool it"},
        {"id": "c", "severity": "ok", "title": "C", "detail": "fine"},
    ]
    summary = summarize(checks)
    assert summary["severity"] == "crit"
    assert summary["counts"] == {"crit": 1, "warn": 1, "ok": 1, "unknown": 0}
    assert "critical" in summary["headline"].lower()
    assert any("cool it" in bullet for bullet in summary["bullets"])


def test_summarize_without_findings_is_explicit():
    summary = summarize([{"id": "a", "severity": "ok", "title": "A",
                          "detail": "fine"}])
    assert summary["severity"] == "ok"
    assert summary["bullets"] == ["No warning or critical checks were triggered."]


def test_diagnostics_service_report_uses_live_providers():
    payload = _payload(ts_utc=diag.datetime.now(timezone.utc)
                       .strftime("%Y-%m-%dT%H:%M:%SZ"))
    service = diag.DiagnosticsService(lambda: payload,
                                     lambda: [{"id": "self", "online": True,
                                               "last_seen_s": 0.0}])
    report = service.report({})
    assert report["severity"] == "ok"
    assert report["signal"]["has_telemetry"] is True
    assert report["signal"]["gpus"] == 1
    assert report["summary"]["headline"]
    assert report["checks"]


def test_diagnostics_service_survives_broken_providers():
    def boom():
        raise RuntimeError("provider down")

    service = diag.DiagnosticsService(boom, boom)
    checks = service.checks()
    assert checks[0]["id"] == "no_telemetry"
    report = service.report({})
    assert report["signal"]["has_telemetry"] is False
