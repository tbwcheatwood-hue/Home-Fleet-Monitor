"""Tests for the v4 SQLite history store and its HTTP API."""

from __future__ import annotations

import tempfile
import threading
import types
from pathlib import Path

import pytest
from flask import Flask

from home_fleet_monitor.api.history import create_blueprint
from home_fleet_monitor.storage.history_db import HistoryDB

START = 1_700_000_040  # divisible by 60, keeps every bucket aligned


class Clock:
    def __init__(self, start: int = START) -> None:
        self.value = float(start)

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def gpu(index: int = 0, temp: float = 50.0, power: float = 100.0,
        util: float = 20.0, used: float = 1000.0, total: float = 8000.0) -> dict:
    return {"index": index, "name": f"GPU {index}", "vendor": "test",
            "temp_c": temp, "power_w": power, "util_pct": util,
            "mem_used_mib": used, "mem_total_mib": total}


def snapshot(cpu: float = 10.0, ram: float = 40.0, gpus=None,
             models=None) -> dict:
    return {"ts_utc": "2026-01-01T00:00:00Z",
            "instance": {"label": "self"},
            "system": {"cpu_pct": cpu, "ram_pct": ram},
            "gpus": gpus if gpus is not None else [gpu()],
            "models": models or []}


def feed_seconds(db: HistoryDB, clock: Clock, seconds: int, **kwargs) -> None:
    for _ in range(seconds):
        db.feed(snapshot(**kwargs))
        clock.advance(1)


@pytest.fixture()
def db(tmp_path):
    clock = Clock()
    store = HistoryDB(tmp_path / "history.sqlite3", now=clock)
    yield store, clock
    store.close()


def test_ten_second_flush_writes_one_bucket(db):
    store, clock = db
    feed_seconds(store, clock, 10)
    assert store.stats()["rows_10s"] == 1
    result = store.query("15m")
    assert len(result["points"]) == 1
    point = result["points"][0]
    assert point["ts"] == START
    assert point["cpu_pct"] == pytest.approx(10.0)
    assert point["vram_used_mib"] == pytest.approx(1000.0)
    assert point["vram_total_mib"] == pytest.approx(8000.0)


def test_partial_flush_buffers_until_threshold(db):
    store, clock = db
    feed_seconds(store, clock, 9)
    assert store.stats()["rows_10s"] == 0
    assert store.stats()["pending_samples"] == 9
    store.flush()
    assert store.stats()["rows_10s"] == 1
    # Flushing again with an empty buffer is a no-op.
    assert store.flush() == 0


def test_sixty_second_rollup_is_written(db):
    store, clock = db
    feed_seconds(store, clock, 60)
    stats = store.stats()
    assert stats["rows_10s"] == 6
    assert stats["rows_60s"] == 1
    hour = store.query("1h")
    assert hour["bucket_seconds"] == 10
    six_hours = store.query("6h")
    assert six_hours["bucket_seconds"] == 60
    assert six_hours["points"][0]["ts"] == START


def test_range_plan_per_window(db):
    store, clock = db
    feed_seconds(store, clock, 60)
    expected = {"15m": 10, "1h": 10, "6h": 60, "24h": 60, "7d": 300}
    for range_key, bucket in expected.items():
        result = store.query(range_key)
        assert result["bucket_seconds"] == bucket, range_key
        assert result["range"] == range_key


def test_min_avg_max_stats(db):
    store, clock = db
    feed_seconds(store, clock, 10, cpu=0.0)
    feed_seconds(store, clock, 10, cpu=100.0)
    stats = store.query("15m")["stats"]["cpu_pct"]
    assert stats["min"] == pytest.approx(0.0)
    assert stats["max"] == pytest.approx(100.0)
    assert stats["avg"] == pytest.approx(50.0)


def test_retention_prune_removes_old_rows(db):
    store, clock = db
    feed_seconds(store, clock, 10)
    assert store.stats()["rows_10s"] == 1
    clock.advance(15 * 86400)
    removed = store.prune()
    assert removed >= 1
    assert store.query("15m")["points"] == []
    assert store.stats()["rows_10s"] == 0


def test_retention_bounds_and_persistence(tmp_path):
    clock = Clock()
    path = tmp_path / "history.sqlite3"
    store = HistoryDB(path, now=clock)
    store.retention_days = 2
    assert store.retention_days == 7
    store.retention_days = 99
    assert store.retention_days == 30
    store.retention_days = 21
    store.close()

    reopened = HistoryDB(path, now=clock)
    assert reopened.retention_days == 21
    reopened.close()


def test_reopen_keeps_rows(tmp_path):
    clock = Clock()
    path = tmp_path / "history.sqlite3"
    store = HistoryDB(path, now=clock)
    feed_seconds(store, clock, 10)
    store.close()

    reopened = HistoryDB(path, now=clock)
    assert reopened.query("15m")["points"], "rows must survive close/reopen"
    reopened.close()


def test_query_returns_one_series_per_gpu(db):
    store, clock = db
    for _ in range(10):
        store.feed(snapshot(gpus=[
            gpu(0, temp=50.0, power=100.0, util=20.0, used=1000.0),
            gpu(1, temp=70.0, power=150.0, util=60.0, used=2000.0),
        ]))
        clock.advance(1)
    result = store.query("15m")
    assert result["points"][0]["gpu_temp_c"] == 70.0   # merged = hottest
    assert result["points"][0]["gpu_power_w"] == 250.0  # merged = sum
    series = {item["gpu_index"]: item for item in result["series"]}
    assert set(series) == {0, 1}
    assert series[0]["points"][0]["gpu_temp_c"] == 50.0
    assert series[1]["points"][0]["vram_used_mib"] == 2000.0
    assert series[1]["stats"]["gpu_util_pct"]["avg"] == 60.0
    assert series[0]["points"][0]["ts"] == START


def test_multi_gpu_bucket_uses_every_second(db):
    store, clock = db
    three_gpus = [gpu(0), gpu(1), gpu(2)]
    for cpu in range(10):
        store.feed(snapshot(cpu=float(cpu), gpus=three_gpus))
        clock.advance(1)

    assert store.stats()["rows_10s"] == 3
    assert store.stats()["pending_samples"] == 0
    point = store.query("15m")["points"][0]
    assert point["cpu_pct"] == pytest.approx(4.5)
    assert len(store.query("15m")["series"]) == 3


def test_partial_flush_merges_into_the_same_bucket(db):
    store, clock = db
    three_gpus = [gpu(0), gpu(1), gpu(2)]
    for cpu in range(5):
        store.feed(snapshot(cpu=float(cpu), gpus=three_gpus))
        clock.advance(1)
    store.flush()
    assert store.query("15m")["points"][0]["cpu_pct"] == pytest.approx(2.0)

    for cpu in range(5, 10):
        store.feed(snapshot(cpu=float(cpu), gpus=three_gpus))
        clock.advance(1)
    store.flush()

    assert store.stats()["rows_10s"] == 3
    assert store.query("15m")["points"][0]["cpu_pct"] == pytest.approx(4.5)


def test_gpu_less_node_has_no_per_gpu_series(db):
    store, clock = db
    feed_seconds(store, clock, 10, gpus=[])
    assert store.query("15m")["series"] == []


def test_gpu_less_node_still_writes_a_row(db):
    store, clock = db
    feed_seconds(store, clock, 10, gpus=[])
    point = store.query("15m")["points"][0]
    assert point["cpu_pct"] == pytest.approx(10.0)
    assert point["gpu_temp_c"] is None


def test_active_model_is_kept(db):
    store, clock = db
    models = [{"model": "llama3:8b", "state": "loaded"}]
    feed_seconds(store, clock, 10, models=models)
    assert store.query("15m")["points"][0]["model"] == "llama3:8b"


def test_unknown_range_raises(db):
    store, _clock = db
    with pytest.raises(ValueError):
        store.query("2h")


def test_concurrent_feed_and_query(db):
    store, _clock = db
    errors: list[BaseException] = []

    def worker(offset: int) -> None:
        try:
            for i in range(40):
                store.feed(snapshot(cpu=float(offset + i)))
                store.query("15m")
        except BaseException as exc:  # noqa: BLE001 - test captures anything
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n * 10,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert errors == []
    assert store.query("15m")["points"]


def test_history_api_roundtrip():
    clock = Clock()
    with tempfile.TemporaryDirectory() as tmp:
        store = HistoryDB(Path(tmp) / "h.sqlite3", now=clock)
        feed_seconds(store, clock, 20)
        state = types.SimpleNamespace(history=store, mcc=None,
                                      diagnostics=None, ai_lab=None,
                                      config=None)
        app = Flask(__name__)
        app.register_blueprint(create_blueprint(state))
        client = app.test_client()

        ok = client.get("/api/v2/history?range=15m")
        assert ok.status_code == 200
        body = ok.get_json()
        assert body["ok"] is True
        assert body["points"]

        bad = client.get("/api/v2/history?range=2h")
        assert bad.status_code == 400
        assert bad.get_json()["ok"] is False

        config = client.get("/api/v2/history/config").get_json()
        assert config["config"]["retention_days"] == 14

        changed = client.post("/api/v2/history/config",
                              json={"retention_days": 7})
        assert changed.status_code == 200
        assert changed.get_json()["config"]["retention_days"] == 7

        too_short = client.post("/api/v2/history/config",
                                json={"retention_days": 3})
        assert too_short.status_code == 400

        stats = client.get("/api/v2/history/stats").get_json()
        assert stats["ok"] is True
        store.close()

        # Agent mode: no history service at all.
        agent_state = types.SimpleNamespace(history=None)
        agent_app = Flask(__name__)
        agent_app.register_blueprint(create_blueprint(agent_state))
        assert agent_app.test_client().get("/api/v2/history").status_code == 503
