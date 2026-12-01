"""SQLite storage: the transmission log, presets, memory backups, programming runs, and the
frequency lists and trunked systems to program.

One small file in the data directory. Every call is short, so it runs on the event loop
behind a lock rather than in a thread pool.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS transmissions (
    id INTEGER PRIMARY KEY,
    uid TEXT NOT NULL UNIQUE,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    duration_s REAL,
    frequency_hz INTEGER,
    modulation TEXT,
    system TEXT,
    group_name TEXT,
    channel TEXT,
    talkgroup TEXT,
    rssi INTEGER
);
CREATE INDEX IF NOT EXISTS transmissions_started ON transmissions (started_at);

CREATE TABLE IF NOT EXISTS presets (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    frequency_hz INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS backups (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'reading',
    error TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    firmware TEXT NOT NULL DEFAULT '',
    seconds REAL,
    counts TEXT NOT NULL DEFAULT '{}',
    data BLOB
);

CREATE TABLE IF NOT EXISTS programs (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'backing_up',
    error TEXT NOT NULL DEFAULT '',
    backup_id INTEGER REFERENCES backups (id) ON DELETE SET NULL,
    plan TEXT NOT NULL,
    counts TEXT NOT NULL DEFAULT '{}',
    scanner_index INTEGER,
    seconds REAL,
    raw TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS freq_lists (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS freq_channels (
    id INTEGER PRIMARY KEY,
    list_id INTEGER NOT NULL REFERENCES freq_lists (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    group_name TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    hz INTEGER NOT NULL,
    modulation TEXT NOT NULL DEFAULT 'AUTO',
    lockout INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS freq_channels_list ON freq_channels (list_id, position);

CREATE TABLE IF NOT EXISTS systems (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    system_type TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sites (
    id INTEGER PRIMARY KEY,
    system_id INTEGER NOT NULL REFERENCES systems (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    county TEXT NOT NULL DEFAULT '',
    lat REAL,
    lon REAL,
    range_mi REAL,
    frequencies TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS talkgroups (
    id INTEGER PRIMARY KEY,
    system_id INTEGER NOT NULL REFERENCES systems (id) ON DELETE CASCADE,
    tgid INTEGER NOT NULL,
    alpha_tag TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    tag TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    UNIQUE (system_id, tgid)
);
"""

CHANNEL_FIELDS = ("group_name", "name", "hz", "modulation", "lockout", "priority", "notes")
SITE_FIELDS = ("name", "county", "lat", "lon", "range_mi", "frequencies")
TG_FIELDS = ("tgid", "alpha_tag", "mode", "description", "tag", "category")


def now() -> str:
    return datetime.now(UTC).isoformat()


def pack(data: Any) -> bytes:
    return zlib.compress(json.dumps(data, separators=(",", ":")).encode(), 6)


def unpack(blob: bytes | None) -> Any:
    return json.loads(zlib.decompress(blob)) if blob else {}


class NotFound(LookupError):
    pass


class Conflict(ValueError):
    pass


class Store:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)
        self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def close(self) -> None:
        self.db.close()

    # ---- helpers -------------------------------------------------------------------------
    def _all(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _one(self, sql: str, *args: Any) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def _run(self, sql: str, *args: Any) -> int:
        with self.lock:
            cur = self.db.execute(sql, args)
            return (
                int(cur.lastrowid or 0)
                if sql.lstrip().upper().startswith("INSERT")
                else cur.rowcount
            )

    # ---- transmissions -------------------------------------------------------------------
    def transmission_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Record a transmission_start/_end event from the scanner; return the row."""
        meta = event.get("meta") or {}
        values = [meta.get(k) for k in ("frequency_hz", "modulation", "system", "group_name",
                                         "channel", "talkgroup", "rssi")]  # fmt: skip
        with self.lock:
            if event["kind"] == "transmission_start":
                self.db.execute(
                    "INSERT OR IGNORE INTO transmissions (uid, started_at, frequency_hz, "
                    "modulation, system, group_name, channel, talkgroup, rssi) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (event["uid"], event["started_at"], *values),
                )
            elif event["kind"] == "transmission_end":
                started = datetime.fromisoformat(event["started_at"])
                ended = datetime.fromisoformat(event["ended_at"])
                self.db.execute(
                    "INSERT INTO transmissions (uid, started_at, frequency_hz, modulation, "
                    "system, group_name, channel, talkgroup, rssi) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (uid) DO UPDATE SET rssi = excluded.rssi",
                    (event["uid"], event["started_at"], *values),
                )
                self.db.execute(
                    "UPDATE transmissions SET ended_at = ?, duration_s = ? WHERE uid = ?",
                    (event["ended_at"], round((ended - started).total_seconds(), 1), event["uid"]),
                )
            else:
                return None
        return self._one("SELECT * FROM transmissions WHERE uid = ?", event["uid"])

    def transmissions(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM transmissions ORDER BY id DESC LIMIT ?", limit)

    def prune_transmissions(self, keep_days: int) -> int:
        if keep_days <= 0:
            return 0
        cutoff = (datetime.now(UTC) - timedelta(days=keep_days)).isoformat()
        return self._run("DELETE FROM transmissions WHERE started_at < ?", cutoff)

    # ---- presets -------------------------------------------------------------------------
    def presets(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM presets ORDER BY frequency_hz")

    def add_preset(self, name: str, frequency_hz: int) -> int:
        return self._run(
            "INSERT INTO presets (name, frequency_hz) VALUES (?, ?)", name, frequency_hz
        )

    def delete_preset(self, preset_id: int) -> None:
        if not self._run("DELETE FROM presets WHERE id = ?", preset_id):
            raise NotFound("No such preset")

    # ---- backups -------------------------------------------------------------------------
    @staticmethod
    def _backup_out(row: dict[str, Any]) -> dict[str, Any]:
        row.pop("data", None)
        row["counts"] = json.loads(row["counts"])
        return row

    def backups(self) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT id, created_at, status, error, model, firmware, seconds, counts "
            "FROM backups ORDER BY id DESC LIMIT 200"
        )
        return [self._backup_out(r) for r in rows]

    def backup(self, backup_id: int, with_data: bool = False) -> dict[str, Any]:
        row = self._one("SELECT * FROM backups WHERE id = ?", backup_id)
        if row is None:
            raise NotFound("No such backup")
        data = unpack(row["data"]) if with_data else None
        out = self._backup_out(row)
        if with_data:
            out.update(data or {})
        return out

    def start_backup(self) -> int:
        return self._run("INSERT INTO backups (created_at) VALUES (?)", now())

    def finish_backup(self, backup_id: int, result: dict[str, Any]) -> None:
        self._run(
            "UPDATE backups SET status = 'done', model = ?, firmware = ?, seconds = ?, "
            "counts = ?, data = ? WHERE id = ?",
            result.get("model") or "",
            result.get("firmware") or "",
            result.get("seconds"),
            json.dumps(result.get("counts") or {}),
            pack({"memory": result.get("memory"), "raw": result.get("raw")}),
            backup_id,
        )

    def fail_backup(self, backup_id: int, error: str) -> None:
        self._run("UPDATE backups SET status = 'failed', error = ? WHERE id = ?", error, backup_id)

    def delete_backup(self, backup_id: int) -> None:
        if not self._run("DELETE FROM backups WHERE id = ? AND status != 'reading'", backup_id):
            raise NotFound("No such backup, or it is still being read")

    # ---- programming runs ----------------------------------------------------------------
    @staticmethod
    def _program_out(row: dict[str, Any], detail: bool) -> dict[str, Any]:
        row["counts"] = json.loads(row["counts"])
        if detail:
            row["plan"] = json.loads(row["plan"])
        else:
            row.pop("plan", None)
            row.pop("raw", None)
        return row

    def programs(self) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM programs ORDER BY id DESC LIMIT 100")
        return [self._program_out(r, False) for r in rows]

    def program(self, program_id: int) -> dict[str, Any]:
        row = self._one("SELECT * FROM programs WHERE id = ?", program_id)
        if row is None:
            raise NotFound("No such programming run")
        return self._program_out(row, True)

    def start_program(
        self, source: str, plan: dict[str, Any], counts: dict[str, int], backup_id: int
    ) -> int:
        return self._run(
            "INSERT INTO programs (created_at, source, name, backup_id, plan, counts) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            now(),
            source,
            str(plan["name"])[:64],
            backup_id,
            json.dumps(plan),
            json.dumps(counts),
        )

    def update_program(self, program_id: int, **values: Any) -> None:
        if "counts" in values:
            values["counts"] = json.dumps(values["counts"])
        cols = ", ".join(f"{k} = ?" for k in values)
        self._run(f"UPDATE programs SET {cols} WHERE id = ?", *values.values(), program_id)  # noqa: S608

    def memory_busy(self) -> bool:
        return bool(
            self._one("SELECT 1 FROM backups WHERE status = 'reading'")
            or self._one("SELECT 1 FROM programs WHERE status IN ('backing_up', 'writing')")
        )

    def fail_interrupted(self) -> None:
        """Runs that were going when the service stopped will never finish."""
        self._run(
            "UPDATE backups SET status = 'failed', error = 'The service restarted during the "
            "read.' WHERE status = 'reading'"
        )
        self._run(
            "UPDATE programs SET status = 'failed', error = 'The service restarted during the "
            "run. If it was writing, check the scanner for a partly written system.' "
            "WHERE status IN ('backing_up', 'writing')"
        )

    # ---- frequency lists -----------------------------------------------------------------
    def lists(self) -> list[dict[str, Any]]:
        return self._all(
            "SELECT l.*, (SELECT count(*) FROM freq_channels c WHERE c.list_id = l.id) "
            "AS channels FROM freq_lists l ORDER BY l.name"
        )

    def channels(self, list_id: int) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT * FROM freq_channels WHERE list_id = ? ORDER BY position, id", list_id
        )
        for r in rows:
            r["lockout"], r["priority"] = bool(r["lockout"]), bool(r["priority"])
            del r["list_id"], r["position"]
        return rows

    def get_list(self, list_id: int) -> dict[str, Any]:
        row = self._one("SELECT * FROM freq_lists WHERE id = ?", list_id)
        if row is None:
            raise NotFound("No such frequency list")
        row["channel_list"] = self.channels(list_id)
        return row

    def _unique(self, table: str, name: str, row_id: int | None) -> None:
        other = self._one(f"SELECT id FROM {table} WHERE name = ? COLLATE NOCASE", name.strip())  # noqa: S608
        if other and other["id"] != row_id:
            raise Conflict("That name is already in use")

    def create_list(self, name: str, notes: str = "") -> int:
        self._unique("freq_lists", name, None)
        return self._run(
            "INSERT INTO freq_lists (name, notes, updated_at) VALUES (?, ?, ?)",
            name.strip(),
            notes,
            now(),
        )

    def save_list(
        self, list_id: int, name: str, notes: str, channels: list[dict[str, Any]]
    ) -> None:
        self.get_list(list_id)
        self._unique("freq_lists", name, list_id)
        with self.lock:
            self.db.execute("BEGIN")
            try:
                self.db.execute(
                    "UPDATE freq_lists SET name = ?, notes = ?, updated_at = ? WHERE id = ?",
                    (name.strip(), notes, now(), list_id),
                )
                self.db.execute("DELETE FROM freq_channels WHERE list_id = ?", (list_id,))
                self._insert_channels(list_id, 0, channels)
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def _insert_channels(self, list_id: int, start: int, channels: list[dict[str, Any]]) -> None:
        self.db.executemany(
            "INSERT INTO freq_channels (list_id, position, group_name, name, hz, modulation, "
            "lockout, priority, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(list_id, start + i, *(c[f] for f in CHANNEL_FIELDS)) for i, c in enumerate(channels)],
        )

    def add_channels(self, list_id: int, channels: list[dict[str, Any]], replace: bool) -> None:
        with self.lock:
            self.db.execute("BEGIN")
            try:
                if replace:
                    self.db.execute("DELETE FROM freq_channels WHERE list_id = ?", (list_id,))
                start = self.db.execute(
                    "SELECT coalesce(max(position), -1) + 1 FROM freq_channels WHERE list_id = ?",
                    (list_id,),
                ).fetchone()[0]
                self._insert_channels(list_id, start, channels)
                self.db.execute(
                    "UPDATE freq_lists SET updated_at = ? WHERE id = ?", (now(), list_id)
                )
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def delete_list(self, list_id: int) -> None:
        if not self._run("DELETE FROM freq_lists WHERE id = ?", list_id):
            raise NotFound("No such frequency list")

    # ---- trunked systems -----------------------------------------------------------------
    def systems(self) -> list[dict[str, Any]]:
        return self._all(
            "SELECT s.*, "
            "(SELECT count(*) FROM sites x WHERE x.system_id = s.id) AS sites, "
            "(SELECT count(*) FROM talkgroups t WHERE t.system_id = s.id) AS talkgroups "
            "FROM systems s ORDER BY s.name"
        )

    def get_system(self, system_id: int) -> dict[str, Any]:
        row = self._one("SELECT * FROM systems WHERE id = ?", system_id)
        if row is None:
            raise NotFound("No such system")
        sites = self._all(
            "SELECT * FROM sites WHERE system_id = ? ORDER BY position, id", system_id
        )
        for s in sites:
            s["frequencies"] = json.loads(s["frequencies"])
            del s["system_id"], s["position"]
        row["site_list"] = sites
        row["talkgroup_list"] = [
            {k: t[k] for k in ("id", *TG_FIELDS)}
            for t in self._all(
                "SELECT * FROM talkgroups WHERE system_id = ? ORDER BY category, tgid", system_id
            )
        ]
        return row

    def create_system(self, name: str, system_type: str, notes: str = "") -> int:
        self._unique("systems", name, None)
        return self._run(
            "INSERT INTO systems (name, system_type, notes, updated_at) VALUES (?, ?, ?, ?)",
            name.strip(),
            system_type,
            notes,
            now(),
        )

    def save_system(
        self,
        system_id: int,
        name: str,
        system_type: str,
        notes: str,
        sites: list[dict[str, Any]] | None = None,
        talkgroups: list[dict[str, Any]] | None = None,
        replace_talkgroups: bool = True,
    ) -> None:
        """Update the system; replace its sites and/or talkgroups when given."""
        self.get_system(system_id)
        self._unique("systems", name, system_id)
        with self.lock:
            self.db.execute("BEGIN")
            try:
                self.db.execute(
                    "UPDATE systems SET name = ?, system_type = ?, notes = ?, updated_at = ? "
                    "WHERE id = ?",
                    (name.strip(), system_type, notes, now(), system_id),
                )
                if sites is not None:
                    self.db.execute("DELETE FROM sites WHERE system_id = ?", (system_id,))
                    self.db.executemany(
                        "INSERT INTO sites (system_id, position, name, county, lat, lon, "
                        "range_mi, frequencies) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        [
                            (system_id, i, s["name"], s.get("county") or "", s.get("lat"),
                             s.get("lon"), s.get("range_mi"), json.dumps(s["frequencies"]))
                            for i, s in enumerate(sites)
                        ],
                    )  # fmt: skip
                if talkgroups is not None:
                    if replace_talkgroups:
                        self.db.execute("DELETE FROM talkgroups WHERE system_id = ?", (system_id,))
                    self.db.executemany(
                        "INSERT INTO talkgroups (system_id, tgid, alpha_tag, mode, description, "
                        "tag, category) VALUES (?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT (system_id, tgid) DO UPDATE SET alpha_tag = "
                        "excluded.alpha_tag, mode = excluded.mode, description = "
                        "excluded.description, tag = excluded.tag, category = excluded.category",
                        [(system_id, *(t.get(f) or "" for f in TG_FIELDS)) for t in talkgroups],
                    )
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def delete_system(self, system_id: int) -> None:
        if not self._run("DELETE FROM systems WHERE id = ?", system_id):
            raise NotFound("No such system")
