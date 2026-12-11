"""Local SQLite "black box" history for Home Fleet Monitor v4.

Local only: rows live in ``Config.history_db_path`` (the user's data directory),
never leave the machine, and no external database is used.

Flow: one 1-second sample per ``feed()`` call is buffered in memory, aggregated
into 10-second buckets on flush, and re-aggregated into 60-second rollups.
Queries read the smallest table that covers the requested window and cap the
response at 900 points.
"""

from __future__ import annotations

import contextlib
import math
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..config import (
    DEFAULT_RETENTION_DAYS,
    FLUSH_SECONDS,
    HISTORY_RANGES,
    MAX_RETENTION_DAYS,
    MIN_RETENTION_DAYS,
    ROLLUP_SECONDS,
)

METRIC_KEYS = ("cpu_pct", "ram_pct", "gpu_temp_c", "gpu_power_w",
               "gpu_util_pct", "vram_used_mib")
STAT_KEYS = ("cpu_pct", "ram_pct", "gpu_temp_c", "gpu_power_w",
             "gpu_util_pct", "vram_used_mib")
MAX_POINTS = 900
PRUNE_INTERVAL_S = 3600

#: Per-metric sample counts let a later flush merge a bucket without bias.
_COUNT_COLUMNS = {
    "cpu_pct": "n_cpu",
    "ram_pct": "n_ram",
    "gpu_temp_c": "n_temp",
    "gpu_power_w": "n_power",
    "gpu_util_pct": "n_util",
    "vram_used_mib": "n_vram",
}
_COUNT_KEYS = tuple(_COUNT_COLUMNS[key] for key in METRIC_KEYS)

_COLUMNS = ("node, ts, gpu_index, cpu_pct, ram_pct, gpu_temp_c, gpu_power_w, "
            "gpu_util_pct, vram_used_mib, vram_total_mib, model")
_10S_COLUMNS = f"{_COLUMNS}, {', '.join(_COUNT_KEYS)}"
_10S_PLACEHOLDERS = ", ".join("?" for _ in range(11 + len(_COUNT_KEYS)))
_MERGE_METRICS = ", ".join(
    f"{metric} = CASE "
    f"WHEN excluded.{_COUNT_COLUMNS[metric]} = 0 THEN {metric} "
    f"WHEN {_COUNT_COLUMNS[metric]} = 0 THEN excluded.{metric} "
    f"ELSE ({metric} * {_COUNT_COLUMNS[metric]} "
    f"+ excluded.{metric} * excluded.{_COUNT_COLUMNS[metric]}) "
    f"/ ({_COUNT_COLUMNS[metric]} + excluded.{_COUNT_COLUMNS[metric]}) END"
    for metric in METRIC_KEYS
)
_MERGE_COUNTS = ", ".join(
    f"{count} = {count} + excluded.{count}" for count in _COUNT_KEYS
)
_INSERT_10S_SQL = (
    f"INSERT INTO samples_10s ({_10S_COLUMNS}) VALUES ({_10S_PLACEHOLDERS}) "
    "ON CONFLICT(node, ts, gpu_index) DO UPDATE SET "
    f"{_MERGE_METRICS}, "
    "vram_total_mib = CASE "
    "WHEN excluded.vram_total_mib IS NULL THEN vram_total_mib "
    "WHEN vram_total_mib IS NULL THEN excluded.vram_total_mib "
    "WHEN excluded.vram_total_mib > vram_total_mib THEN excluded.vram_total_mib "
    "ELSE vram_total_mib END, "
    "model = COALESCE(excluded.model, model), "
    f"{_MERGE_COUNTS}"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS samples_10s (
    node TEXT NOT NULL,
    ts INTEGER NOT NULL,
    gpu_index INTEGER NOT NULL,
    cpu_pct REAL,
    ram_pct REAL,
    gpu_temp_c REAL,
    gpu_power_w REAL,
    gpu_util_pct REAL,
    vram_used_mib REAL,
    vram_total_mib REAL,
    model TEXT,
    n_cpu INTEGER NOT NULL DEFAULT 0,
    n_ram INTEGER NOT NULL DEFAULT 0,
    n_temp INTEGER NOT NULL DEFAULT 0,
    n_power INTEGER NOT NULL DEFAULT 0,
    n_util INTEGER NOT NULL DEFAULT 0,
    n_vram INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (node, ts, gpu_index)
);
CREATE INDEX IF NOT EXISTS idx_10s_ts ON samples_10s(ts);
CREATE TABLE IF NOT EXISTS samples_60s (
    node TEXT NOT NULL,
    ts INTEGER NOT NULL,
    gpu_index INTEGER NOT NULL,
    cpu_pct REAL,
    ram_pct REAL,
    gpu_temp_c REAL,
    gpu_power_w REAL,
    gpu_util_pct REAL,
    vram_used_mib REAL,
    vram_total_mib REAL,
    model TEXT,
    PRIMARY KEY (node, ts, gpu_index)
);
CREATE INDEX IF NOT EXISTS idx_60s_ts ON samples_60s(ts);
"""

#: Which table / bucket a range reads from.
_RANGE_PLAN = {
    "15m": ("samples_10s", 10, None),
    "1h": ("samples_10s", 10, None),
    "6h": ("samples_60s", 60, None),
    "24h": ("samples_60s", 60, None),
    "7d": ("samples_60s", 60, 300),
}


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(out) or math.isinf(out):
        return None
    return out


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def _active_model(models: Any) -> str | None:
    if not isinstance(models, (list, tuple)):
        return None
    for entry in models:
        if not isinstance(entry, dict):
            continue
        state = str(entry.get("state") or "").lower()
        name = entry.get("model") or entry.get("name")
        if name and state in ("loaded", "ready", "running"):
            return str(name)
    for entry in models:
        if isinstance(entry, dict) and entry.get("model"):
            return str(entry["model"])
    return None


class HistoryDB:
    """Thread-safe buffered rollup store. One writer, many readers."""

    def __init__(self, path: str | Path,
                 retention_days: int = DEFAULT_RETENTION_DAYS,
                 flush_seconds: int = FLUSH_SECONDS,
                 rollup_seconds: int = ROLLUP_SECONDS,
                 now: Callable[[], float] | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._now = now or time.time
        self._lock = threading.RLock()
        self._flush_seconds = max(1, int(flush_seconds))
        self._rollup_seconds = max(self._flush_seconds, int(rollup_seconds))
        self._pending: list[dict[str, Any]] = []
        self._last_prune = 0.0
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False,
                                     timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(_SCHEMA)
            self._migrate_10s_counts_locked()
            self._retention_days = DEFAULT_RETENTION_DAYS
            stored = None
            try:
                stored = self._conn.execute(
                    "SELECT value FROM meta WHERE key = 'retention_days'"
                ).fetchone()
            except sqlite3.Error:
                stored = None
            if stored is not None:
                try:
                    self.retention_days = int(stored[0])
                except (TypeError, ValueError, IndexError):
                    self.retention_days = retention_days
            else:
                self.retention_days = retention_days
            self._conn.commit()

    # ------------------------------------------------------------------
    # configuration
    # ------------------------------------------------------------------
    @property
    def retention_days(self) -> int:
        return self._retention_days

    @retention_days.setter
    def retention_days(self, value: Any) -> None:
        days = _num(value)
        if days is None:
            return
        days_i = int(days)
        if days_i < MIN_RETENTION_DAYS:
            days_i = MIN_RETENTION_DAYS
        elif days_i > MAX_RETENTION_DAYS:
            days_i = MAX_RETENTION_DAYS
        with self._lock:
            self._retention_days = days_i
            try:
                self._conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                    ("retention_days", str(days_i)))
                self._conn.commit()
            except sqlite3.Error:
                pass

    # ------------------------------------------------------------------
    # ingest
    # ------------------------------------------------------------------
    def _migrate_10s_counts_locked(self) -> None:
        """Add metric counts to a database created before the merge fix."""
        columns = {row["name"] for row in self._conn.execute(
            "PRAGMA table_info(samples_10s)")}
        for metric, count in _COUNT_COLUMNS.items():
            if count in columns:
                continue
            self._conn.execute(
                f"ALTER TABLE samples_10s ADD COLUMN {count} "
                "INTEGER NOT NULL DEFAULT 1")
            self._conn.execute(
                f"UPDATE samples_10s SET {count} = "
                f"CASE WHEN {metric} IS NULL THEN 0 ELSE 1 END")

    def feed(self, snapshot: dict[str, Any]) -> int:
        """Buffer one 1-second sample. Returns rows written on flush."""
        rows = self._rows_from_snapshot(snapshot)
        if not rows:
            return 0
        with self._lock:
            self._pending.extend(rows)
            buckets = {int(row["ts"]) - (int(row["ts"]) % self._flush_seconds)
                       for row in self._pending}
            gpus_per_second: dict[int, set[int]] = {}
            for row in self._pending:
                ts = int(row["ts"])
                gpus_per_second.setdefault(ts, set()).add(int(row["gpu_index"]))
            # A full bucket has one sample per second for every GPU. A raw row
            # threshold would flush a 3-GPU machine after only four seconds.
            max_gpus = max((len(indices) for indices in gpus_per_second.values()),
                           default=1)
            expected_rows = self._flush_seconds * max_gpus
            if len(buckets) > 1 or len(self._pending) >= expected_rows:
                return self._flush_locked()
            return 0

    def flush(self) -> int:
        """Force a flush (used by tests and on shutdown)."""
        with self._lock:
            return self._flush_locked() if self._pending else 0

    def _rows_from_snapshot(self, snapshot: Any) -> list[dict[str, Any]]:
        if not isinstance(snapshot, dict):
            return []
        try:
            ts = int(self._now())
        except (TypeError, ValueError, OverflowError):
            return []
        system = snapshot.get("system") if isinstance(snapshot.get("system"),
                                                      dict) else {}
        cpu = _num(system.get("cpu_pct"))
        ram = _num(system.get("ram_pct"))
        model = _active_model(snapshot.get("models"))
        gpus = snapshot.get("gpus") if isinstance(snapshot.get("gpus"),
                                                   list) else []
        out: list[dict[str, Any]] = []
        for gpu in gpus:
            if not isinstance(gpu, dict):
                continue
            try:
                index = int(gpu.get("index"))
            except (TypeError, ValueError):
                index = 0
            out.append({
                "node": "self", "ts": ts, "gpu_index": index,
                "cpu_pct": cpu, "ram_pct": ram,
                "gpu_temp_c": _num(gpu.get("temp_c")),
                "gpu_power_w": _num(gpu.get("power_w")),
                "gpu_util_pct": _num(gpu.get("util_pct")),
                "vram_used_mib": _num(gpu.get("mem_used_mib")),
                "vram_total_mib": _num(gpu.get("mem_total_mib")),
                "model": model,
            })
        if not out:
            out.append({
                "node": "self", "ts": ts, "gpu_index": -1,
                "cpu_pct": cpu, "ram_pct": ram,
                "gpu_temp_c": None, "gpu_power_w": None,
                "gpu_util_pct": None, "vram_used_mib": None,
                "vram_total_mib": None, "model": model,
            })
        return out

    def _flush_locked(self) -> int:
        pending, self._pending = self._pending, []
        if not pending:
            return 0
        buckets: dict[tuple[str, int, int], dict[str, Any]] = {}
        width = self._flush_seconds
        for row in pending:
            try:
                ts = int(row["ts"])
                bucket = ts - (ts % width)
                key = (str(row["node"]), bucket, int(row["gpu_index"]))
            except (KeyError, TypeError, ValueError):
                continue
            acc = buckets.get(key)
            if acc is None:
                acc = {"values": {k: [] for k in METRIC_KEYS},
                       "counts": {k: 0 for k in METRIC_KEYS},
                       "vram_total_mib": [], "model": None}
                buckets[key] = acc
            for key_metric in METRIC_KEYS:
                val = row.get(key_metric)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    acc["values"][key_metric].append(float(val))
                    acc["counts"][key_metric] += 1
            total = row.get("vram_total_mib")
            if isinstance(total, (int, float)) and not isinstance(total, bool):
                acc["vram_total_mib"].append(float(total))
            if row.get("model"):
                acc["model"] = row["model"]

        payload = []
        minutes: set[tuple[str, int]] = set()
        for (node, bucket, gpu_index), acc in buckets.items():
            payload.append((
                node, bucket, gpu_index,
                _mean(acc["values"]["cpu_pct"]),
                _mean(acc["values"]["ram_pct"]),
                _mean(acc["values"]["gpu_temp_c"]),
                _mean(acc["values"]["gpu_power_w"]),
                _mean(acc["values"]["gpu_util_pct"]),
                _mean(acc["values"]["vram_used_mib"]),
                _mean(acc["vram_total_mib"]),
                acc["model"],
                *[acc["counts"][key] for key in METRIC_KEYS],
            ))
            minutes.add((node, bucket - (bucket % self._rollup_seconds)))
        if not payload:
            return 0
        try:
            with self._conn:
                self._conn.executemany(_INSERT_10S_SQL, payload)
                for node, minute in minutes:
                    self._write_rollup_locked(node, minute)
            self._maybe_prune_locked()
        except sqlite3.Error:
            return 0
        return len(payload)

    def _write_rollup_locked(self, node: str, minute: int) -> None:
        start, end = minute, minute + self._rollup_seconds
        rows = self._conn.execute(
            "SELECT gpu_index, AVG(cpu_pct) AS cpu_pct, AVG(ram_pct) AS ram_pct, "
            "AVG(gpu_temp_c) AS gpu_temp_c, AVG(gpu_power_w) AS gpu_power_w, "
            "AVG(gpu_util_pct) AS gpu_util_pct, "
            "AVG(vram_used_mib) AS vram_used_mib, "
            "MAX(vram_total_mib) AS vram_total_mib, "
            "(SELECT s2.model FROM samples_10s s2 "
            " WHERE s2.node = s.node AND s2.gpu_index = s.gpu_index "
            " AND s2.ts >= ? AND s2.ts < ? AND s2.model IS NOT NULL "
            " ORDER BY s2.ts DESC LIMIT 1) AS model "
            "FROM samples_10s s WHERE node = ? AND ts >= ? AND ts < ? "
            "GROUP BY gpu_index", (start, end, node, start, end)).fetchall()
        payload = []
        for row in rows:
            payload.append((node, minute, int(row["gpu_index"]),
                            row["cpu_pct"], row["ram_pct"], row["gpu_temp_c"],
                            row["gpu_power_w"], row["gpu_util_pct"],
                            row["vram_used_mib"], row["vram_total_mib"],
                            row["model"]))
        if payload:
            self._conn.executemany(
                f"INSERT OR REPLACE INTO samples_60s ({_COLUMNS}) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)", payload)

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------
    def query(self, range_key: str = "15m", node: str = "self") -> dict[str, Any]:
        if range_key not in HISTORY_RANGES:
            raise ValueError(f"unknown range: {range_key!r}")
        table, bucket, downsample = _RANGE_PLAN[range_key]
        seconds = HISTORY_RANGES[range_key]
        end = int(self._now())
        start = end - seconds
        with self._lock:
            rows = self._conn.execute(
                f"SELECT ts, gpu_index, cpu_pct, ram_pct, gpu_temp_c, "
                f"gpu_power_w, gpu_util_pct, vram_used_mib, vram_total_mib, model "
                f"FROM {table} WHERE node = ? AND ts >= ? AND ts <= ? "
                f"ORDER BY ts, gpu_index", (node, start, end)).fetchall()
        points = self._merge_gpus(rows)
        if downsample:
            points = self._resample(points, downsample, start)
            bucket = downsample
        if len(points) > MAX_POINTS:
            factor = -(-len(points) // MAX_POINTS)
            points = self._resample(points, bucket * factor, start)
            bucket = bucket * factor
        points = [{**point, "ts": int(point["ts"])} for point in points]
        return {
            "range": range_key,
            "node": node,
            "bucket_seconds": int(bucket),
            "from_ts": start,
            "to_ts": end,
            "points": points,
            "series": self._gpu_series(rows, _RANGE_PLAN[range_key][1],
                                         bucket, start),
            "stats": self._stats(points),
        }

    @staticmethod
    def _gpu_series(rows: Any, source_bucket: int, width: int,
                    origin: int) -> list[dict[str, Any]]:
        """One time series per physical GPU (gpu_index >= 0).

        ``rows`` are already aggregated by (ts, gpu_index); ``width`` is the
        final bucket used by ``query``. A GPU-less node writes index -1, which
        is not a series of its own.
        """
        grouped: dict[int, list[dict[str, Any]]] = {}
        for row in rows:
            try:
                index = int(row["gpu_index"])
                ts = int(row["ts"])
            except (TypeError, ValueError, IndexError):
                continue
            if index < 0:
                continue
            point = {key: _num(row[key]) for key in METRIC_KEYS}
            point["ts"] = ts
            point["vram_total_mib"] = _num(row["vram_total_mib"])
            point["model"] = row["model"]
            grouped.setdefault(index, []).append(point)
        out: list[dict[str, Any]] = []
        for index in sorted(grouped):
            points = grouped[index]
            if width > source_bucket:
                points = HistoryDB._resample(points, width, origin)
            points = [{**point, "ts": int(point["ts"])} for point in points]
            out.append({"gpu_index": index, "points": points,
                        "stats": HistoryDB._stats(points)})
        return out

    @staticmethod
    def _merge_gpus(rows: Any) -> list[dict[str, Any]]:
        """Collapse per-GPU rows into one node-level point per timestamp."""
        by_ts: dict[int, dict[str, Any]] = {}
        for row in rows:
            try:
                ts = int(row["ts"])
            except (TypeError, ValueError, IndexError):
                continue
            point = by_ts.get(ts)
            if point is None:
                point = {"ts": ts, "cpu_pct": None, "ram_pct": None,
                         "gpu_temp_c": None, "gpu_power_w": None,
                         "gpu_util_pct": None, "vram_used_mib": None,
                         "vram_total_mib": None, "model": None,
                         "_util": [], "_power": 0.0}
                by_ts[ts] = point
            cpu = _num(row["cpu_pct"])
            if cpu is not None:
                point["cpu_pct"] = cpu
            ram = _num(row["ram_pct"])
            if ram is not None:
                point["ram_pct"] = ram
            temp = _num(row["gpu_temp_c"])
            if temp is not None:
                point["gpu_temp_c"] = temp if point["gpu_temp_c"] is None \
                    else max(point["gpu_temp_c"], temp)
            power = _num(row["gpu_power_w"])
            if power is not None:
                point["_power"] += power
                point["gpu_power_w"] = round(point["_power"], 2)
            util = _num(row["gpu_util_pct"])
            if util is not None:
                point["_util"].append(util)
                point["gpu_util_pct"] = _mean(point["_util"])
            used = _num(row["vram_used_mib"])
            total = _num(row["vram_total_mib"])
            if used is not None:
                point["vram_used_mib"] = round(
                    (point["vram_used_mib"] or 0.0) + used, 2)
            if total is not None:
                point["vram_total_mib"] = round(
                    (point["vram_total_mib"] or 0.0) + total, 2)
            if row["model"]:
                point["model"] = row["model"]
        points = []
        for key in sorted(by_ts):
            point = by_ts[key]
            point.pop("_util", None)
            point.pop("_power", None)
            points.append(point)
        return points

    @staticmethod
    def _resample(points: list[dict[str, Any]], width: int,
                  origin: int) -> list[dict[str, Any]]:
        if not points:
            return []
        groups: dict[int, list[dict[str, Any]]] = {}
        for point in points:
            bucket = int(point["ts"]) - ((int(point["ts"]) - origin) % width)
            groups.setdefault(bucket, []).append(point)
        out = []
        for bucket in sorted(groups):
            members = groups[bucket]
            merged: dict[str, Any] = {"ts": bucket}
            for key in METRIC_KEYS:
                merged[key] = _mean([m[key] for m in members
                                     if isinstance(m.get(key), (int, float))])
            merged["vram_total_mib"] = max(
                (m["vram_total_mib"] for m in members
                 if isinstance(m.get("vram_total_mib"), (int, float))),
                default=None)
            merged["model"] = next(
                (m["model"] for m in reversed(members) if m.get("model")), None)
            out.append(merged)
        return out

    @staticmethod
    def _stats(points: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
        stats: dict[str, dict[str, float]] = {}
        for key in STAT_KEYS:
            values = [float(p[key]) for p in points
                      if isinstance(p.get(key), (int, float))]
            if not values:
                stats[key] = {"min": None, "avg": None, "max": None}
                continue
            stats[key] = {"min": round(min(values), 2),
                          "avg": round(sum(values) / len(values), 2),
                          "max": round(max(values), 2)}
        return stats

    # ------------------------------------------------------------------
    # maintenance
    # ------------------------------------------------------------------
    def prune(self) -> int:
        cutoff = int(self._now() - self._retention_days * 86400)
        try:
            with self._lock, self._conn:
                removed = self._conn.execute(
                    "DELETE FROM samples_10s WHERE ts < ?", (cutoff,)).rowcount
                removed += self._conn.execute(
                    "DELETE FROM samples_60s WHERE ts < ?", (cutoff,)).rowcount
            return max(0, int(removed))
        except sqlite3.Error:
            return 0

    def _maybe_prune_locked(self) -> None:
        now = self._now()
        if now - self._last_prune < PRUNE_INTERVAL_S:
            return
        self._last_prune = now
        cutoff = int(now - self._retention_days * 86400)
        try:
            self._conn.execute("DELETE FROM samples_10s WHERE ts < ?", (cutoff,))
            self._conn.execute("DELETE FROM samples_60s WHERE ts < ?", (cutoff,))
        except sqlite3.Error:
            pass

    def stats(self) -> dict[str, Any]:
        with self._lock:
            counts = {}
            for table in ("samples_10s", "samples_60s"):
                try:
                    counts[table] = int(self._conn.execute(
                        f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                except sqlite3.Error:
                    counts[table] = 0
        size = 0
        for suffix in ("", "-wal", "-shm"):
            try:
                size += (self.path.parent / (self.path.name + suffix)).stat().st_size
            except OSError:
                continue
        pending_seconds = len(self._pending)
        return {
            "rows_10s": counts["samples_10s"],
            "rows_60s": counts["samples_60s"],
            "size_bytes": size,
            "retention_days": self._retention_days,
            "flush_seconds": self._flush_seconds,
            "rollup_seconds": self._rollup_seconds,
            "pending_samples": pending_seconds,
        }

    def close(self) -> None:
        try:
            self.flush()
        except Exception:
            pass
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def __enter__(self) -> HistoryDB:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __del__(self) -> None:  # pragma: no cover - best effort
        with contextlib.suppress(Exception):
            self.close()
