"""v4 telemetry service: cached payload, honest health and process control."""

from __future__ import annotations

from home_fleet_monitor.api.telemetry import TelemetryService
from home_fleet_monitor.collectors.base import GpuProcess, GpuSample, SystemSample
from home_fleet_monitor.collectors.gpu_manager import GPUManager
from home_fleet_monitor.config import Config


class FakeGpuManager:
    def __init__(self):
        self.killed = []

    def refresh(self):
        return self.gpus()

    def gpus(self):
        return [GpuSample(index=0, name="RTX 3050", vendor="nvidia",
                          mem_used_mib=1024.0, mem_total_mib=6144.0,
                          processes=[GpuProcess(pid=77, name="llama")])]

    def collectors(self):
        return [{"vendor": "nvidia", "available": True, "count": 1,
                 "reason": None}]

    def processes(self, index):
        if index != 0:
            return None
        return [{"pid": 77, "name": "llama", "vram_mib": 1024.0,
                 "type": "compute"}]

    def kill(self, index, pid):
        self.killed.append((index, pid))
        return True, "process terminated"


def _service(tmp_path, calls, gpu_manager=None):
    def collect(_previous):
        calls.append(1)
        return (SystemSample(cpu_pct=12.5, ram_pct=40.0, hostname="rig"),
                {"ts": 1.0})

    return TelemetryService(
        Config(data_dir=tmp_path, machine_label="Test Rig"),
        gpu_manager=gpu_manager or FakeGpuManager(),
        system_collect=collect,
        model_provider=lambda: [{"node": "self", "model": "llama3:8b"}],
    )


def test_snapshot_is_cached_and_never_resamples(tmp_path):
    calls = []
    service = _service(tmp_path, calls)
    first = service.snapshot()
    second = service.snapshot()
    assert first is second
    assert len(calls) == 1
    assert first["system"]["cpu_pct"] == 12.5
    assert first["gpus"][0]["name"] == "RTX 3050"
    assert first["models"][0]["model"] == "llama3:8b"
    assert first["instance"]["label"] == "Test Rig"


def test_health_reports_samples_after_first_tick(tmp_path):
    service = _service(tmp_path, [])
    health = service.health()
    assert health["ok"] is True
    assert health["samples"] == 1
    assert health["mode"] == "hub"
    assert health["last_sample_age_seconds"] is not None


def test_process_control_is_delegated(tmp_path):
    manager = FakeGpuManager()
    service = _service(tmp_path, [], gpu_manager=manager)
    assert service.processes(0)[0]["pid"] == 77
    assert service.processes(9) is None
    assert service.kill(0, 77) == (True, "process terminated")
    assert manager.killed == [(0, 77)]


def test_telemetry_refreshes_gpu_collectors_every_tick(tmp_path):
    class CountingCollector:
        vendor = "fake"

        def __init__(self):
            self.calls = 0

        def collect(self):
            self.calls += 1
            return [GpuSample(index=0, name="Fake GPU", vendor="fake",
                              util_pct=float(self.calls) * 10.0,
                              mem_used_mib=100.0, mem_total_mib=1000.0)]

    collector = CountingCollector()
    service = _service(tmp_path, [], gpu_manager=GPUManager([collector]))
    first = service.sample_once()
    second = service.sample_once()

    assert collector.calls == 2
    assert first["gpus"][0]["util_pct"] == 10.0
    assert second["gpus"][0]["util_pct"] == 20.0


def test_gpu_manager_reports_a_broken_collector_without_a_phantom_gpu():
    class Broken:
        vendor = "amd"

        def collect(self):
            raise RuntimeError("rocm exploded")

    manager = GPUManager([Broken()])
    assert manager.gpus() == []       # no invented adapter
    status = manager.collectors()
    assert status[0]["available"] is False
    assert "rocm exploded" in status[0]["reason"]
