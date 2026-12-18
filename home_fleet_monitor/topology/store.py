"""SQLite store for the homelab map. Separate from history.sqlite3."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

_DEVICE_COLUMNS = (
    "id", "name", "name_source", "kind", "source", "protected", "hidden", "name_locked", "pos_locked",
    "fleet_node_id", "hostname", "ip", "mac", "vlan", "site", "subnet", "connection",
    "parent_id", "vendor", "model", "os_name", "cpu", "ram_mib", "disk",
    "ports_json", "meta_json", "pos_x", "pos_y",
    "probe_status", "probe_latency_ms", "probe_detail", "probe_ts",
    "created_ts", "updated_ts",
)


def _dumps(value: Any) -> str:
    return json.dumps(value if value is not None else {}, separators=(",", ":"))


class TopologyStore:
    """One connection, guarded by a lock. Callers may nest via the same thread."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def _migrate(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS devices (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                name_source TEXT NOT NULL DEFAULT 'manual',
                kind TEXT NOT NULL DEFAULT 'unknown',
                source TEXT NOT NULL DEFAULT 'manual',
                protected INTEGER NOT NULL DEFAULT 0,
                hidden INTEGER NOT NULL DEFAULT 0,
                name_locked INTEGER NOT NULL DEFAULT 0,
                pos_locked INTEGER NOT NULL DEFAULT 0,
                fleet_node_id TEXT NOT NULL DEFAULT '',
                hostname TEXT NOT NULL DEFAULT '',
                ip TEXT NOT NULL DEFAULT '',
                mac TEXT NOT NULL DEFAULT '',
                vlan TEXT NOT NULL DEFAULT '',
                site TEXT NOT NULL DEFAULT '',
                subnet TEXT NOT NULL DEFAULT '',
                connection TEXT NOT NULL DEFAULT 'lan',
                parent_id TEXT NOT NULL DEFAULT '',
                vendor TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                os_name TEXT NOT NULL DEFAULT '',
                cpu TEXT NOT NULL DEFAULT '',
                ram_mib REAL,
                disk TEXT NOT NULL DEFAULT '',
                ports_json TEXT NOT NULL DEFAULT '[]',
                meta_json TEXT NOT NULL DEFAULT '{}',
                pos_x REAL,
                pos_y REAL,
                probe_status TEXT NOT NULL DEFAULT '',
                probe_latency_ms REAL,
                probe_detail TEXT NOT NULL DEFAULT '',
                probe_ts REAL,
                created_ts REAL NOT NULL,
                updated_ts REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_devices_mac ON devices(mac);
            CREATE INDEX IF NOT EXISTS idx_devices_ip ON devices(ip);
            CREATE INDEX IF NOT EXISTS idx_devices_fleet ON devices(fleet_node_id);
            CREATE TABLE IF NOT EXISTS links (
                id TEXT PRIMARY KEY,
                src_id TEXT NOT NULL,
                dst_id TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'lan',
                vlan TEXT NOT NULL DEFAULT '',
                label TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'manual',
                created_ts REAL NOT NULL,
                UNIQUE(src_id, dst_id, kind)
            );
            CREATE TABLE IF NOT EXISTS racks (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                units INTEGER NOT NULL DEFAULT 42,
                width TEXT NOT NULL DEFAULT '19in',
                numbering TEXT NOT NULL DEFAULT 'bottom-up',
                site TEXT NOT NULL DEFAULT '',
                created_ts REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mounts (
                id TEXT PRIMARY KEY,
                rack_id TEXT NOT NULL,
                device_id TEXT NOT NULL DEFAULT '',
                face TEXT NOT NULL DEFAULT 'front',
                u_start INTEGER NOT NULL,
                u_height INTEGER NOT NULL,
                col INTEGER NOT NULL DEFAULT 0,
                col_span INTEGER NOT NULL DEFAULT 12,
                faceplate TEXT NOT NULL DEFAULT 'server',
                label TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS cables (
                id TEXT PRIMARY KEY,
                a_mount_id TEXT NOT NULL,
                a_port TEXT NOT NULL,
                b_mount_id TEXT NOT NULL,
                b_port TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'copper',
                vlan TEXT NOT NULL DEFAULT '',
                color TEXT NOT NULL DEFAULT '',
                created_ts REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS docs (
                device_id TEXT PRIMARY KEY,
                manual_markdown TEXT NOT NULL DEFAULT '',
                updated_ts REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT NOT NULL DEFAULT '',
                found INTEGER NOT NULL DEFAULT 0,
                started_ts REAL NOT NULL,
                finished_ts REAL
            );
            CREATE TABLE IF NOT EXISTS presets (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                body_json TEXT NOT NULL,
                created_ts REAL NOT NULL,
                updated_ts REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS arrangements (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                body_json TEXT NOT NULL,
                created_ts REAL NOT NULL,
                updated_ts REAL NOT NULL
            );
            """
        )
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(devices)")}
        if "name_source" not in columns:
            self._conn.execute(
                "ALTER TABLE devices ADD COLUMN name_source TEXT NOT NULL DEFAULT 'manual'"
            )
        self._conn.commit()

    def _device_from_row(self, row: sqlite3.Row) -> dict[str, Any]:
        data = {key: row[key] for key in row.keys()}
        try:
            data["ports"] = json.loads(data.pop("ports_json") or "[]")
        except ValueError:
            data["ports"] = []
        try:
            data["meta"] = json.loads(data.pop("meta_json") or "{}")
        except ValueError:
            data["meta"] = {}
        if not isinstance(data["ports"], list):
            data["ports"] = []
        if not isinstance(data["meta"], dict):
            data["meta"] = {}
        return data

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM devices ORDER BY name, id").fetchall()
        return [self._device_from_row(row) for row in rows]

    def get_device(self, device_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
        return self._device_from_row(row) if row else None

    def find_by_fleet(self, fleet_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM devices WHERE fleet_node_id = ? ORDER BY protected DESC LIMIT 1",
                (fleet_id,),
            ).fetchone()
        return self._device_from_row(row) if row else None

    def save_device(self, device: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            previous = self._conn.execute(
                "SELECT created_ts FROM devices WHERE id = ?", (device["id"],)
            ).fetchone()
            created = float(previous["created_ts"]) if previous else float(device.get("created_ts") or now)
            payload = {
                "id": device["id"],
                "name": device.get("name") or "",
                "name_source": "auto" if device.get("name_source") == "auto" else "manual",
                "kind": device.get("kind") or "unknown",
                "source": device.get("source") or "manual",
                "protected": 1 if int(device.get("protected") or 0) else 0,
                "hidden": 1 if int(device.get("hidden") or 0) else 0,
                "name_locked": 1 if int(device.get("name_locked") or 0) else 0,
                "pos_locked": 1 if int(device.get("pos_locked") or 0) else 0,
                "fleet_node_id": device.get("fleet_node_id") or "",
                "hostname": device.get("hostname") or "",
                "ip": device.get("ip") or "",
                "mac": device.get("mac") or "",
                "vlan": device.get("vlan") or "",
                "site": device.get("site") or "",
                "subnet": device.get("subnet") or "",
                "connection": device.get("connection") or "lan",
                "parent_id": device.get("parent_id") or "",
                "vendor": device.get("vendor") or "",
                "model": device.get("model") or "",
                "os_name": device.get("os_name") or "",
                "cpu": device.get("cpu") or "",
                "ram_mib": device.get("ram_mib"),
                "disk": device.get("disk") or "",
                "ports_json": _dumps(device.get("ports") or []),
                "meta_json": _dumps(device.get("meta") or {}),
                "pos_x": device.get("pos_x"),
                "pos_y": device.get("pos_y"),
                "probe_status": device.get("probe_status") or "",
                "probe_latency_ms": device.get("probe_latency_ms"),
                "probe_detail": device.get("probe_detail") or "",
                "probe_ts": device.get("probe_ts"),
                "created_ts": created,
                "updated_ts": now,
            }
            columns = ", ".join(_DEVICE_COLUMNS)
            marks = ", ".join("?" for _ in _DEVICE_COLUMNS)
            self._conn.execute(
                f"INSERT OR REPLACE INTO devices ({columns}) VALUES ({marks})",
                tuple(payload[column] for column in _DEVICE_COLUMNS),
            )
            self._conn.commit()
        return self.get_device(device["id"]) or device

    def delete_device(self, device_id: str) -> bool:
        with self._lock:
            mounts = [row["id"] for row in self._conn.execute(
                "SELECT id FROM mounts WHERE device_id = ?", (device_id,)
            ).fetchall()]
            for mount_id in mounts:
                self._conn.execute(
                    "DELETE FROM cables WHERE a_mount_id = ? OR b_mount_id = ?",
                    (mount_id, mount_id),
                )
            self._conn.execute("DELETE FROM mounts WHERE device_id = ?", (device_id,))
            self._conn.execute(
                "DELETE FROM links WHERE src_id = ? OR dst_id = ?", (device_id, device_id)
            )
            self._conn.execute("DELETE FROM docs WHERE device_id = ?", (device_id,))
            cur = self._conn.execute("DELETE FROM devices WHERE id = ?", (device_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def list_links(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM links ORDER BY created_ts, id").fetchall()
        return [dict(row) for row in rows]

    def ensure_link(self, src_id: str, dst_id: str, kind: str, source: str,
                    vlan: str = "", label: str = "") -> bool:
        kind = kind or "lan"
        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM links WHERE src_id = ? AND dst_id = ? AND kind = ?",
                (src_id, dst_id, kind),
            ).fetchone()
            if existing:
                return False
            self._conn.execute(
                """INSERT INTO links (id, src_id, dst_id, kind, vlan, label, source, created_ts)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (uuid.uuid4().hex[:12], src_id, dst_id, kind, vlan or "", label or "",
                 source or "manual", time.time()),
            )
            self._conn.commit()
            return True

    def add_link(self, src_id: str, dst_id: str, kind: str, vlan: str = "",
                 label: str = "") -> dict[str, Any] | None:
        if not self.ensure_link(src_id, dst_id, kind, "manual", vlan, label):
            with self._lock:
                row = self._conn.execute(
                    "SELECT * FROM links WHERE src_id = ? AND dst_id = ? AND kind = ?",
                    (src_id, dst_id, kind or "lan"),
                ).fetchone()
            return dict(row) if row else None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM links WHERE src_id = ? AND dst_id = ? AND kind = ?",
                (src_id, dst_id, kind or "lan"),
            ).fetchone()
        return dict(row) if row else None

    def delete_link(self, link_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM links WHERE id = ?", (link_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def list_racks(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM racks ORDER BY name, id").fetchall()
        return [dict(row) for row in rows]

    def get_rack(self, rack_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM racks WHERE id = ?", (rack_id,)).fetchone()
        return dict(row) if row else None

    def save_rack(self, rack: dict[str, Any]) -> dict[str, Any]:
        rack_id = rack.get("id") or uuid.uuid4().hex[:12]
        with self._lock:
            previous = self._conn.execute(
                "SELECT created_ts FROM racks WHERE id = ?", (rack_id,)
            ).fetchone()
            created = float(previous["created_ts"]) if previous else time.time()
            self._conn.execute(
                """INSERT OR REPLACE INTO racks
                   (id, name, units, width, numbering, site, created_ts)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (rack_id, str(rack.get("name") or "Rack")[:60], int(rack["units"]),
                 str(rack.get("width") or "19in"), str(rack.get("numbering") or "bottom-up"),
                 str(rack.get("site") or "")[:40], created),
            )
            self._conn.commit()
        found = self.get_rack(rack_id)
        return found or rack

    def list_mounts(self, rack_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if rack_id:
                rows = self._conn.execute(
                    "SELECT * FROM mounts WHERE rack_id = ? ORDER BY face, u_start, col",
                    (rack_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM mounts ORDER BY rack_id, face, u_start, col"
                ).fetchall()
        return [dict(row) for row in rows]

    def save_mount(self, mount: dict[str, Any]) -> dict[str, Any]:
        mount_id = mount.get("id") or uuid.uuid4().hex[:12]
        with self._lock:
            self._conn.execute(
                """INSERT OR REPLACE INTO mounts
                   (id, rack_id, device_id, face, u_start, u_height, col, col_span, faceplate, label)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (mount_id, mount["rack_id"], mount.get("device_id") or "", mount["face"],
                 int(mount["u_start"]), int(mount["u_height"]), int(mount["col"]),
                 int(mount["col_span"]), mount.get("faceplate") or "server",
                 str(mount.get("label") or "")[:60]),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM mounts WHERE id = ?", (mount_id,)).fetchone()
        return dict(row) if row else mount

    def delete_mount(self, mount_id: str) -> bool:
        with self._lock:
            self._conn.execute(
                "DELETE FROM cables WHERE a_mount_id = ? OR b_mount_id = ?",
                (mount_id, mount_id),
            )
            cur = self._conn.execute("DELETE FROM mounts WHERE id = ?", (mount_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def list_cables(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM cables ORDER BY created_ts, id").fetchall()
        return [dict(row) for row in rows]

    def find_cable(self, a_mount: str, a_port: str, b_mount: str, b_port: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT * FROM cables WHERE
                   (a_mount_id = ? AND a_port = ? AND b_mount_id = ? AND b_port = ?)
                   OR (a_mount_id = ? AND a_port = ? AND b_mount_id = ? AND b_port = ?)""",
                (a_mount, a_port, b_mount, b_port, b_mount, b_port, a_mount, a_port),
            ).fetchone()
        return dict(row) if row else None

    def save_cable(self, cable: dict[str, Any]) -> dict[str, Any]:
        cable_id = cable.get("id") or uuid.uuid4().hex[:12]
        with self._lock:
            self._conn.execute(
                """INSERT INTO cables
                   (id, a_mount_id, a_port, b_mount_id, b_port, kind, vlan, color, created_ts)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (cable_id, cable["a_mount_id"], cable["a_port"], cable["b_mount_id"],
                 cable["b_port"], cable.get("kind") or "copper", cable.get("vlan") or "",
                 cable.get("color") or "", time.time()),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM cables WHERE id = ?", (cable_id,)).fetchone()
        return dict(row) if row else cable

    def delete_cable(self, cable_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM cables WHERE id = ?", (cable_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def get_manual(self, device_id: str) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT manual_markdown FROM docs WHERE device_id = ?", (device_id,)
            ).fetchone()
        return str(row["manual_markdown"]) if row else ""

    def set_manual(self, device_id: str, manual: str) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO docs (device_id, manual_markdown, updated_ts) VALUES (?, ?, ?)
                   ON CONFLICT(device_id) DO UPDATE SET
                     manual_markdown = excluded.manual_markdown,
                     updated_ts = excluded.updated_ts""",
                (device_id, manual, time.time()),
            )
            self._conn.commit()

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            self._conn.commit()

    def settings_map(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def add_job(self, kind: str, status: str, message: str, found: int) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        now = time.time()
        with self._lock:
            self._conn.execute(
                """INSERT INTO jobs (id, kind, status, message, found, started_ts, finished_ts)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (job_id, kind, status, message[:500], int(found), now, now),
            )
            self._conn.execute(
                "DELETE FROM jobs WHERE id NOT IN (SELECT id FROM jobs ORDER BY started_ts DESC LIMIT 40)"
            )
            self._conn.commit()
        return {"id": job_id, "kind": kind, "status": status, "message": message[:500],
                "found": int(found), "started_ts": now, "finished_ts": now}

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs ORDER BY started_ts DESC LIMIT 20"
            ).fetchall()
        return [dict(row) for row in rows]

    def list_presets(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM presets ORDER BY name, id").fetchall()
        return [self._preset_from_row(row) for row in rows]

    def get_preset(self, preset_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM presets WHERE id = ?", (preset_id,)).fetchone()
        return self._preset_from_row(row) if row else None

    def save_preset(self, preset: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        preset_id = str(preset.get("id") or "")
        with self._lock:
            existing = self._conn.execute(
                "SELECT created_ts FROM presets WHERE id = ?", (preset_id,)
            ).fetchone()
            created = float(existing["created_ts"]) if existing else now
            self._conn.execute(
                """INSERT INTO presets (id, name, body_json, created_ts, updated_ts)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     name = excluded.name,
                     body_json = excluded.body_json,
                     updated_ts = excluded.updated_ts""",
                (preset_id, str(preset.get("name") or "")[:80], _dumps(preset), created, now),
            )
            self._conn.commit()
        return self.get_preset(preset_id) or preset

    def delete_preset(self, preset_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM presets WHERE id = ?", (preset_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def list_arrangements(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM arrangements ORDER BY name, id").fetchall()
        return [self._json_body(row) for row in rows]

    def get_arrangement(self, arrangement_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM arrangements WHERE id = ?", (arrangement_id,)
            ).fetchone()
        return self._json_body(row) if row else None

    def save_arrangement(self, body: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        arrangement_id = str(body.get("id") or "")
        with self._lock:
            existing = self._conn.execute(
                "SELECT created_ts FROM arrangements WHERE id = ?", (arrangement_id,)
            ).fetchone()
            created = float(existing["created_ts"]) if existing else now
            self._conn.execute(
                """INSERT INTO arrangements (id, name, body_json, created_ts, updated_ts)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     name = excluded.name,
                     body_json = excluded.body_json,
                     updated_ts = excluded.updated_ts""",
                (arrangement_id, str(body.get("name") or "")[:80], _dumps(body), created, now),
            )
            self._conn.commit()
        return self.get_arrangement(arrangement_id) or body

    def delete_arrangement(self, arrangement_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM arrangements WHERE id = ?", (arrangement_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def _json_body(self, row: sqlite3.Row) -> dict[str, Any]:
        try:
            body = json.loads(row["body_json"] or "{}")
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        body["id"] = row["id"]
        body["name"] = row["name"]
        body["builtin"] = False
        return body

    def _preset_from_row(self, row: sqlite3.Row) -> dict[str, Any]:
        try:
            body = json.loads(row["body_json"] or "{}")
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        body["id"] = row["id"]
        body["name"] = row["name"]
        body["builtin"] = False
        return body
