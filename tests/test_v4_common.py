"""v4 collector helpers: counter math, maps, disk classes, unit conversion."""

from __future__ import annotations

import math
import types

from home_fleet_monitor.collectors._common import (
    classify_disk,
    counter_rate,
    disk_counters_map,
    is_loopback_name,
    net_counters_map,
    parse_number,
)
from home_fleet_monitor.collectors.base import safe_float, safe_int, to_mib


def test_counter_rate_uses_elapsed_seconds():
    assert counter_rate(100, 1100, 2.0) == 500.0


def test_counter_rate_first_sample_is_none_not_zero():
    assert counter_rate(None, 1000, 2.0) is None
    assert counter_rate(1000, 2000, None) is None
    assert counter_rate(1000, 2000, 0.0) is None


def test_counter_rate_clamps_negative_delta_to_zero():
    assert counter_rate(20_000, 5_000, 1.0) == 0.0


def test_counter_rate_rejects_missing_values():
    assert counter_rate("not a number", 10, 1.0) is None


def test_net_counters_map_normalises_order_and_missing_fields():
    counters = {
        "eth0": types.SimpleNamespace(bytes_recv=2000, bytes_sent=1000),
        "weird": types.SimpleNamespace(),
    }
    assert net_counters_map(counters) == {"eth0": [2000, 1000], "weird": [0, 0]}
    assert net_counters_map(None) == {}


def test_disk_counters_map_reads_and_writes():
    counters = {"sda": types.SimpleNamespace(read_bytes=4096, write_bytes=2048)}
    assert disk_counters_map(counters) == {"sda": [4096, 2048]}
    assert disk_counters_map({}) == {}


def test_is_loopback_name_excludes_linux_and_windows_names():
    assert is_loopback_name("lo")
    assert is_loopback_name("Loopback Pseudo-Interface 1")
    assert not is_loopback_name("eth0")
    assert not is_loopback_name("Wi-Fi")


def test_classify_disk_marks_removable_and_virtual():
    assert classify_disk("ext4", "rw") == "fixed"
    assert classify_disk("iso9660", "ro") == "removable"
    assert classify_disk("tmpfs", "rw") == "virtual"
    assert classify_disk("squashfs", "ro") == "virtual"


def test_parse_number_never_invents_a_value():
    assert parse_number("37") == 37.0
    assert parse_number("[N/A]") is None
    assert parse_number("N/A") is None
    assert parse_number("41%") == 41.0
    assert parse_number("120.5 W") == 120.5


def test_safe_float_rejects_nan_inf_and_bool():
    assert safe_float("12.5") == 12.5
    assert safe_float(True) is None
    assert safe_float(float("nan")) is None
    assert safe_float(float("inf")) is None
    assert safe_int("7") == 7


def test_to_mib_normalises_units():
    assert to_mib(1024, "mib") == 1024
    assert to_mib(1, "gib") == 1024
    assert to_mib(1024 * 1024, "bytes") == 1
    assert to_mib(None) is None
    assert not math.isnan(to_mib(1, "gib") or 0.0)


def test_system_collector_totals_exclude_loopback():
    from home_fleet_monitor.collectors._common import PsutilSystemCollector

    class Fake:
        net = {"eth0": [1200, 600], "lo": [9000, 9000]}
        disk = {"sda": [400, 200]}

        def cpu_percent(self, interval=None):
            return 5.0

        def cpu_count(self, logical=True):
            return 4

        def cpu_freq(self):
            return None

        def virtual_memory(self):
            return types.SimpleNamespace(total=1, used=1, percent=10.0)

        def swap_memory(self):
            return types.SimpleNamespace(percent=0.0)

        def boot_time(self):
            return 0.0

        def net_io_counters(self, pernic=True):
            return {name: types.SimpleNamespace(bytes_recv=values[0],
                                                bytes_sent=values[1])
                    for name, values in self.net.items()}

        def disk_io_counters(self, perdisk=True):
            return {name: types.SimpleNamespace(read_bytes=values[0],
                                                write_bytes=values[1])
                    for name, values in self.disk.items()}

        def disk_partitions(self, all=False):
            return []

    clock = iter([100.0, 102.0])
    fake = Fake()
    collector = PsutilSystemCollector(psutil_module=fake, clock=lambda: next(clock))
    sample, counters = collector.collect()
    assert sample.net_down_bps is None and sample.net_up_bps is None
    fake.net["eth0"] = [1800, 900]
    fake.disk["sda"] = [800, 400]
    sample2, _ = collector.collect(counters)
    assert sample2.net_down_bps == 300.0
    assert sample2.net_up_bps == 150.0
    assert sample2.disk_read_bps == 200.0
    assert sample2.disk_write_bps == 100.0
    assert [nic["is_loopback"] for nic in sample2.nics] == [False, True]
