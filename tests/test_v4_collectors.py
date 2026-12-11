"""v4 collectors: vendor parsing, GPU manager, fleet registry, telemetry API.

No GPU hardware, no network and no sleeps over 200 ms are required.
"""
from __future__ import annotations

import json
import os
import sys
import types

import pytest
from flask import Flask

from home_fleet_monitor.api.fleet import create_blueprint as fleet_blueprint
from home_fleet_monitor.api.telemetry import TelemetryService, create_blueprint
from home_fleet_monitor.collectors._common import (
    PsutilSystemCollector,
    classify_disk,
    counter_rate,
)
from home_fleet_monitor.collectors.amd import parse_rocm_json, read_amdgpu_sysfs
from home_fleet_monitor.collectors.base import GpuProcess, GpuSample, SystemSample
from home_fleet_monitor.collectors.gpu_manager import GPUManager
from home_fleet_monitor.collectors.intel import parse_intel_gpu_top_json
from home_fleet_monitor.collectors.nvidia import parse_compute_apps, parse_gpu_csv
from home_fleet_monitor.config import Config
from home_fleet_monitor.fleet.discovery import FleetRegistry
from home_fleet_monitor.state import AppState

# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------
NVIDIA_CSV = """0, GPU-aaaa, NVIDIA GeForce RTX 4090, 37, 1024, 24564, 52, 120.55, 450.00, 41, 1400
1, GPU-bbbb, NVIDIA Quadro P2000, [N/A], 512, 4096, 61.5, [N/A], 75.00, [N/A], 139
Bad line, 12
"""

NVIDIA_PROCS = """GPU-aaaa, 1111, python3, 900
GPU-bbbb, 2222, ollama, 3000
GPU-aaaa, 3333, [Not Supported], 100
"""


def test_parse_nvidia_csv_maps_fields_and_keeps_na_none():
    rows = parse_gpu_csv(NVIDIA_CSV)
    assert len(rows) == 2
    first, second = rows
    assert first["name"] == "NVIDIA GeForce RTX 4090"
    assert first["util_pct"] == 37.0
    assert first["mem_total_mib"] == 24564.0
    assert first["power_w"] == 120.55
    assert first["fan_pct"] == 41.0
    assert second["util_pct"] is None          # [N/A] is never 0
    assert second["temp_c"] == 61.5
    assert second["fan_pct"] is None


def test_parse_compute_apps_skips_bad_rows():
    rows = parse_compute_apps(NVIDIA_PROCS)
    assert [row["pid"] for row in rows] == [1111, 2222, 3333]
    assert rows[0]["vram_mib"] == 900.0
    assert rows[2]["name"] == "[Not Supported]"


def test_parse_rocm_json_is_tolerant():
    text = json.dumps({"card0": {
        "Card series": "Radeon RX 7900 XTX",
        "GPU use (%)": "12.5",
        "VRAM Total Memory (B)": "25753026560",
        "VRAM Total Used Memory (B)": "2147483648",
        "Temperature (Sensor edge) (C)": "45.0",
        "Average Graphics Package Power (W)": "88.0",
    }})
    cards = parse_rocm_json(text)
    assert len(cards) == 1
    assert cards[0]["util_pct"] == 12.5
    assert cards[0]["temp_c"] == 45.0
    assert cards[0]["power_w"] == 88.0


def test_parse_rocm_json_bad_input_is_empty():
    assert parse_rocm_json("not json") == []
    assert parse_rocm_json("{}") == []


def test_read_amdgpu_sysfs_gives_vram_and_busy(tmp_path):
    card = tmp_path / "card1"
    device = card / "device"
    (device / "hwmon" / "hwmon0").mkdir(parents=True)
    (device / "uevent").write_text("DRIVER=amdgpu\nPCI_SLOT_NAME=0000:0b:00.0\n")
    (device / "mem_info_vram_total").write_text(str(8 * 1024 ** 3))
    (device / "mem_info_vram_used").write_text(str(1024 ** 3))
    (device / "gpu_busy_percent").write_text("17")
    (device / "hwmon" / "hwmon0" / "temp1_input").write_text("45000")
    (device / "hwmon" / "hwmon0" / "power1_average").write_text("30000000")
    (device / "pp_dpm_sclk").write_text("0: 500Mhz\n1: 2400Mhz *\n")
    info = read_amdgpu_sysfs(str(card))
    assert info["util_pct"] == 17.0
    assert info["mem_total_mib"] == 8192.0
    assert info["mem_used_mib"] == 1024.0
    assert info["temp_c"] == 45.0
    assert info["power_w"] == 30.0
    assert info["clock_mhz"] == 2400.0
    assert "0b:00.0" in info["name"]


def test_read_amdgpu_sysfs_ignores_non_amdgpu(tmp_path):
    device = tmp_path / "card0" / "device"
    device.mkdir(parents=True)
    (device / "uevent").write_text("DRIVER=i915\n")
    assert read_amdgpu_sysfs(str(tmp_path / "card0")) is None


def test_parse_intel_gpu_top_json_averages_engines():
    text = json.dumps({"engines": {"Render/3D": {"busy": 20.0},
                                   "Blitter": {"busy": 40.0}}})
    assert parse_intel_gpu_top_json(text)["util_pct"] == 30.0
    assert parse_intel_gpu_top_json("{}") == {}


# ---------------------------------------------------------------------------
# GPU manager
# ---------------------------------------------------------------------------
class FakeCollector:
    def __init__(self, vendor, samples, kill_result=(True, "terminated")):
        self.vendor = vendor
        self._samples = samples
        self.kill_result = kill_result
        self.killed = []

    def collect(self):
        return self._samples

    def kill_process(self, pid, gpu_index=None):
        self.killed.append(pid)
        return self.kill_result


def _sample(index, name, pids=()):
    return GpuSample(index=index, name=name, vendor="fake", util_pct=5.0,
                     mem_used_mib=1024.0, mem_total_mib=8192.0,
                     processes=[GpuProcess(pid=pid, name=f"proc{pid}",
                                           vram_mib=256.0) for pid in pids])


def test_gpu_manager_merges_with_stable_global_indices():
    a = FakeCollector("nvidia", [_sample(0, "RTX 4090", pids=(1111,))])
    b = FakeCollector("intel", [_sample(0, "Intel UHD 770")])
    manager = GPUManager([a, b])
    gpus = manager.gpus()
    assert [gpu.index for gpu in gpus] == [0, 1]
    assert [gpu.name for gpu in gpus] == ["RTX 4090", "Intel UHD 770"]
    assert manager.collectors() == [
        {"vendor": "nvidia", "available": True, "count": 1, "reason": None},
        {"vendor": "intel", "available": True, "count": 1, "reason": None},
    ]
    assert manager.processes(0)[0]["pid"] == 1111
    assert manager.processes(9) is None


def test_gpu_manager_reports_unavailable_collector_without_phantom_card():
    good = FakeCollector("nvidia", [_sample(0, "RTX 4090")])
    dead = FakeCollector("amd", [GpuSample(index=0, name="AMD", vendor="amd",
                                           available=False, reason="rocm-smi missing")])
    manager = GPUManager([good, dead])
    assert len(manager.gpus()) == 1
    status = {item["vendor"]: item for item in manager.collectors()}
    assert status["amd"]["available"] is False
    assert "rocm-smi" in status["amd"]["reason"]


@pytest.mark.parametrize("pid,reason_part", [
    (1, "PID 1"),
    (0, "PID 1"),
    (os.getpid(), "own process"),
])
def test_gpu_manager_refuses_dangerous_kill_targets(pid, reason_part):
    collector = FakeCollector("nvidia", [_sample(0, "RTX 4090")])
    manager = GPUManager([collector])
    ok, message = manager.kill(0, pid)
    assert ok is False
    assert reason_part in message
    assert collector.killed == []


def test_gpu_manager_refuses_unknown_gpu_and_pid():
    collector = FakeCollector("nvidia", [_sample(0, "RTX 4090", pids=(1111,))])
    manager = GPUManager([collector])
    ok, message = manager.kill(5, 1111)
    assert ok is False and "not present" in message
    ok, message = manager.kill(0, 424242)
    assert ok is False and "not using GPU" in message
    assert collector.killed == []


def test_gpu_manager_kill_success_delegates_to_adapter():
    collector = FakeCollector("nvidia", [_sample(0, "RTX 4090", pids=(1111,))])
    manager = GPUManager([collector])
    ok, message = manager.kill(0, 1111)
    assert ok is True and message == "terminated"
    assert collector.killed == [1111]


# ---------------------------------------------------------------------------
# system collector
# ---------------------------------------------------------------------------
class FakePsutil:
    def __init__(self):
        self.net = {0: types.SimpleNamespace(bytes_recv=1000, bytes_sent=500)}
        self.disk = {0: types.SimpleNamespace(read_bytes=10, write_bytes=20)}

    def cpu_percent(self, interval=None):
        return 12.5

    def cpu_count(self, logical=True):
        return 8

    def cpu_freq(self):
        return types.SimpleNamespace(current=3200.0)

    def virtual_memory(self):
        return types.SimpleNamespace(total=16 * 1024 ** 3, used=8 * 1024 ** 3,
                                     percent=50.0)

    def swap_memory(self):
        return types.SimpleNamespace(percent=2.0)

    def boot_time(self):
        return 1000.0

    def net_io_counters(self, pernic=True):
        return {"eth0": types.SimpleNamespace(bytes_recv=self.net[0].bytes_recv,
                                              bytes_sent=self.net[0].bytes_sent),
                "lo": types.SimpleNamespace(bytes_recv=9, bytes_sent=9)}

    def disk_io_counters(self, perdisk=True):
        return {"sda": types.SimpleNamespace(read_bytes=self.disk[0].read_bytes,
                                             write_bytes=self.disk[0].write_bytes)}

    def disk_partitions(self, all=False):
        return [types.SimpleNamespace(device="/dev/sda1", mountpoint="/",
                                      fstype="ext4", opts="rw")]

    def disk_usage(self, mount):
        return types.SimpleNamespace(total=500 * 1024 ** 3, used=250 * 1024 ** 3)


def test_system_collector_first_tick_has_no_rates_then_real_rates():
    clock = iter([100.0, 102.0])
    collector = PsutilSystemCollector(psutil_module=FakePsutil(),
                                      clock=lambda: next(clock))
    sample, counters = collector.collect()
    assert isinstance(sample, SystemSample)
    assert sample.cpu_pct == 12.5
    assert sample.ram_pct == 50.0
    assert sample.net_down_bps is None          # first tick: measuring
    assert sample.disk_read_bps is None
    assert sample.disks[0]["kind"] == "fixed"
    assert sample.errors == []

    fake = collector.psutil
    fake.net[0].bytes_recv += 2048
    fake.net[0].bytes_sent += 1024
    fake.disk[0].read_bytes += 512
    sample2, _ = collector.collect(counters)
    assert sample2.net_down_bps == 1024.0
    assert sample2.net_up_bps == 512.0
    assert sample2.disk_read_bps == 256.0
    assert sample2.net_up_bps > 0


def test_system_collector_degrades_when_psutil_raises():
    class Broken:
        def cpu_percent(self, interval=None):
            raise RuntimeError("cpu gone")
        def cpu_count(self, logical=True):
            return 4
        def cpu_freq(self):
            raise RuntimeError("freq gone")
        def virtual_memory(self):
            raise RuntimeError("mem gone")
        def swap_memory(self):
            raise RuntimeError("swap gone")
        def boot_time(self):
            raise RuntimeError("boot gone")
        def net_io_counters(self, pernic=True):
            raise RuntimeError("net gone")
        def disk_io_counters(self, perdisk=True):
            raise RuntimeError("io gone")
        def disk_partitions(self, all=False):
            raise RuntimeError("parts gone")

    sample, _ = PsutilSystemCollector(psutil_module=Broken()).collect()
    assert sample.cpu_pct is None
    assert sample.ram_pct is None
    assert sample.net_down_bps is None
    assert len(sample.errors) >= 6
    assert sample.os_name            # identity still filled


def test_counter_rate_handles_reset_and_missing_baseline():
    assert counter_rate(None, 10, 1.0) is None
    assert counter_rate(10, 20, 0) is None
    assert counter_rate(100, 20, 2.0) == 0.0
    assert counter_rate(0, 100, 2.0) == 50.0
    assert classify_disk("iso9660", "ro") == "removable"


# ---------------------------------------------------------------------------
# fleet registry
# ---------------------------------------------------------------------------
def _registry(tmp_path, fetch):
    config = Config(data_dir=tmp_path)
    reg = FleetRegistry(config, fetch=fetch, poll_interval=0.01, poll_timeout=0.05)
    reg.local_snapshot = lambda: {"instance": {"label": "hub"}, "system": {"cpu_pct": 3.0}}
    return reg


def test_fleet_registry_polls_peers_and_keeps_last_known_good(tmp_path):
    calls = {"n": 0}

    def fetch(url, timeout):
        calls["n"] += 1
        return {"ok": True, "system": {"cpu_pct": 42.0}, "gpus": [],
                "instance": {"label": "lab"}}

    reg = _registry(tmp_path, fetch)
    assert reg.add_peer({"name": "Lab", "host": "10.0.0.9", "port": 5000})[0]
    nodes = reg.refresh()
    assert nodes[0]["id"] == "self" and nodes[0]["online"] is True
    peer = nodes[1]
    assert peer["online"] is True
    assert peer["snapshot"]["system"]["cpu_pct"] == 42.0
    assert calls["n"] == 1

    def dead(url, timeout):
        raise OSError("connection refused")

    reg._fetch = dead
    nodes = reg.refresh()
    peer = nodes[1]
    assert peer["online"] is False
    assert peer["snapshot"]["system"]["cpu_pct"] == 42.0   # last known good
    assert "connection refused" in peer["error"]
    assert json.loads((tmp_path / "fleet.json").read_text())[0]["host"] == "10.0.0.9"


def test_fleet_registry_validates_peers_and_removal(tmp_path):
    reg = _registry(tmp_path, lambda url, timeout: {})
    ok, message = reg.add_peer({"name": "NoHost"})
    assert ok is False and "host is required" in message
    ok, _ = reg.add_peer({"name": "A", "host": "10.0.0.5", "port": 5000})
    assert ok
    node_id = reg.nodes()[1]["id"]
    assert reg.remove_peer(node_id)[0] is True
    assert len(reg.nodes()) == 1


# ---------------------------------------------------------------------------
# telemetry API
# ---------------------------------------------------------------------------
class StubModelProvider:
    def __call__(self):
        return [{"node": "self", "model": "llama3:8b", "state": "loaded"}]


def _app(tmp_path):
    config = Config(data_dir=tmp_path)
    gpu_manager = GPUManager([FakeCollector("nvidia", [
        _sample(0, "RTX 4090", pids=(1111,))])])
    service = TelemetryService(
        config, gpu_manager=gpu_manager,
        system_collect=lambda previous: (SystemSample(cpu_pct=7.5, ram_pct=33.0,
                                                      hostname="host"), {}),
        model_provider=StubModelProvider())
    state = AppState(config=config, telemetry=service)
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(state))
    return app, state


def test_telemetry_route_shape(tmp_path):
    app, _ = _app(tmp_path)
    client = app.test_client()
    payload = client.get("/api/v2/telemetry").get_json()
    assert payload["ok"] is True
    assert payload["instance"]["mode"] == "hub"
    assert payload["system"]["cpu_pct"] == 7.5
    assert payload["gpus"][0]["name"] == "RTX 4090"
    assert payload["gpus"][0]["processes"][0]["pid"] == 1111
    assert payload["gpus"][0]["vram_free_mib"] == 7168.0
    assert payload["models"][0]["model"] == "llama3:8b"
    assert payload["collectors"][0]["vendor"] == "nvidia"
    assert client.get("/api/v2/telemetry").headers["Cache-Control"].startswith("no-store")


def test_telemetry_process_routes_validate_pid(tmp_path):
    app, _ = _app(tmp_path)
    client = app.test_client()
    procs = client.get("/api/v2/telemetry/gpus/0/processes").get_json()
    assert procs["ok"] is True and procs["processes"][0]["pid"] == 1111
    assert client.get("/api/v2/telemetry/gpus/4/processes").status_code == 404

    refused = client.post("/api/v2/telemetry/gpus/0/processes/1/kill")
    assert refused.status_code == 400
    assert refused.get_json()["ok"] is False
    unknown = client.post("/api/v2/telemetry/gpus/0/processes/999/kill")
    assert unknown.status_code == 400


def test_telemetry_health_reports_samples(tmp_path):
    app, _ = _app(tmp_path)
    data = app.test_client().get("/api/v2/health").get_json()
    assert data["ok"] is True
    assert data["samples"] >= 1
    assert data["app_name"] == "Home Fleet Monitor"


def test_fleet_blueprint_without_registry_is_graceful():
    app = Flask(__name__)
    app.register_blueprint(fleet_blueprint(AppState(config=Config())))
    client = app.test_client()
    response = client.get("/api/v2/nodes")
    assert response.status_code == 503
    assert response.get_json()["ok"] is False


def test_fleet_blueprint_lists_self(tmp_path):
    reg = _registry(tmp_path, lambda url, timeout: {})
    state = AppState(config=Config(data_dir=tmp_path), discovery=reg)
    app = Flask(__name__)
    app.register_blueprint(fleet_blueprint(state))
    data = app.test_client().get("/api/v2/nodes").get_json()
    assert data["ok"] is True
    assert data["nodes"][0]["id"] == "self"
    assert data["nodes"][0]["online"] is True
    assert sys.platform  # deterministic on every OS
