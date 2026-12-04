"""SQLite storage for packets, nodes, observers, fleet history and alerts."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .decoder import valid_position

SCHEMA_VERSION = 4

# SQL conditions that leave out nodes on the ignore list. A packet without a node key
# (anything but an advert) can't be tied to one node, so it always stays.
PKT_NOT_IGNORED = "(node_key IS NULL OR node_key NOT IN (SELECT public_key FROM ignored_nodes))"
NODE_NOT_IGNORED = "public_key NOT IN (SELECT public_key FROM ignored_nodes)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS packets (
  id INTEGER PRIMARY KEY,
  hash TEXT NOT NULL,
  received_at REAL NOT NULL,
  observer TEXT NOT NULL,
  source TEXT NOT NULL,
  route TEXT NOT NULL,
  ptype TEXT NOT NULL,
  hops INTEGER NOT NULL,
  hash_size INTEGER NOT NULL,
  path TEXT NOT NULL,
  snr REAL,
  rssi REAL,
  raw TEXT NOT NULL,
  channel_hash TEXT,
  src_hash TEXT,
  dest_hash TEXT,
  node_key TEXT,
  summary TEXT
);
CREATE INDEX IF NOT EXISTS packets_time ON packets(received_at);
CREATE INDEX IF NOT EXISTS packets_hash ON packets(hash);
CREATE INDEX IF NOT EXISTS packets_node ON packets(node_key);

CREATE TABLE IF NOT EXISTS nodes (
  public_key TEXT PRIMARY KEY,
  prefix TEXT NOT NULL,
  name TEXT,
  node_type TEXT,
  lat REAL,
  lon REAL,
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  advert_ts INTEGER,
  last_advert REAL,
  adverts INTEGER NOT NULL DEFAULT 0,
  best_snr REAL,
  direct_observers TEXT NOT NULL DEFAULT '[]',
  clock_offset_s REAL
);
CREATE INDEX IF NOT EXISTS nodes_prefix ON nodes(prefix);

CREATE TABLE IF NOT EXISTS observers (
  name TEXT PRIMARY KEY,
  source TEXT NOT NULL,
  public_key TEXT,
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  packets INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,
  packet_hash TEXT UNIQUE NOT NULL,
  received_at REAL NOT NULL,
  channel TEXT NOT NULL,
  sender TEXT,
  text TEXT NOT NULL,
  sent_ts INTEGER,
  hops INTEGER
);
CREATE INDEX IF NOT EXISTS messages_time ON messages(received_at);

CREATE TABLE IF NOT EXISTS repeaters (
  id INTEGER PRIMARY KEY,
  public_key TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL,
  password TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  watch_only INTEGER NOT NULL DEFAULT 0,
  added_at REAL NOT NULL,
  battery_type TEXT NOT NULL DEFAULT 'liion'
);

CREATE TABLE IF NOT EXISTS repeater_status (
  id INTEGER PRIMARY KEY,
  repeater_id INTEGER NOT NULL REFERENCES repeaters(id) ON DELETE CASCADE,
  polled_at REAL NOT NULL,
  ok INTEGER NOT NULL,
  error TEXT,
  battery_mv INTEGER,
  noise_floor INTEGER,
  last_rssi INTEGER,
  last_snr REAL,
  uptime_s INTEGER,
  airtime_s INTEGER,
  rx_airtime_s INTEGER,
  tx_queue INTEGER,
  recv INTEGER,
  sent INTEGER,
  flood_dups INTEGER,
  direct_dups INTEGER,
  recv_errors INTEGER,
  firmware TEXT,
  neighbours TEXT
);
CREATE INDEX IF NOT EXISTS status_repeater ON repeater_status(repeater_id, polled_at);

CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY,
  created_at REAL NOT NULL,
  kind TEXT NOT NULL,
  subject TEXT NOT NULL,
  severity TEXT NOT NULL,
  message TEXT NOT NULL,
  resolved_at REAL,
  delivered INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS alerts_open ON alerts(kind, subject, resolved_at);

-- Since schema 2: nodes hidden from the map, lists, analytics and alerts. Their packets are still stored.
CREATE TABLE IF NOT EXISTS ignored_nodes (
  public_key TEXT PRIMARY KEY,
  name TEXT,
  added_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY,
  at REAL NOT NULL,
  action TEXT NOT NULL,
  detail TEXT NOT NULL
);

-- Since schema 3: latest server-pushed sensor telemetry per node (LPP format, keyed by 6-byte key prefix).
CREATE TABLE IF NOT EXISTS node_telemetry (
  pubkey_pre TEXT PRIMARY KEY,
  lpp TEXT NOT NULL,
  received_at REAL NOT NULL
);
"""


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        new = self.path == ":memory:" or not os.path.exists(self.path)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        # WAL makes NORMAL safe against corruption; it only skips a disk flush per write, which matters on a Pi.
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA temp_store=MEMORY")
        self.db.execute("PRAGMA cache_size=-16000")  # 16 MB page cache
        self.db.execute("PRAGMA busy_timeout=5000")
        self.maintained_at = 0.0
        self._add_missing_columns()
        self.db.executescript(SCHEMA)
        self._migrate()
        self._ignored = {r["public_key"] for r in self.q("SELECT public_key FROM ignored_nodes")}
        if new and self.path != ":memory:":
            os.chmod(self.path, 0o600)

    def _add_missing_columns(self) -> None:
        """Bring an older database up to date before the schema script runs."""
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "nodes" in tables:
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(nodes)")}
            if "last_advert" not in cols:
                self.db.execute("ALTER TABLE nodes ADD COLUMN last_advert REAL")
                self.db.execute("UPDATE nodes SET last_advert = last_seen")
            if "clock_offset_s" not in cols:
                self.db.execute("ALTER TABLE nodes ADD COLUMN clock_offset_s REAL")
        if "repeaters" in tables:
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(repeaters)")}
            if "watch_only" not in cols:
                self.db.execute("ALTER TABLE repeaters ADD COLUMN watch_only INTEGER NOT NULL DEFAULT 0")
            if "battery_type" not in cols:
                self.db.execute("ALTER TABLE repeaters ADD COLUMN battery_type TEXT NOT NULL DEFAULT 'liion'")

    def _migrate(self) -> None:
        """Record the schema version. Each step brings a database up from the version before it.

        1 -> 2: the ignored_nodes table, which the schema script above already created.
        2 -> 3: the node_telemetry table, which the schema script above already created.
        3 -> 4: nodes.clock_offset_s and repeaters.battery_type, added by _add_missing_columns.
        """
        row = self.db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        have = int(row[0]) if row else 0
        if have < SCHEMA_VERSION:
            self.db.execute(
                "INSERT INTO meta(key, value) VALUES ('schema_version', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(SCHEMA_VERSION),)
            )
        # Positions off the globe came from damaged adverts stored before they were rejected.
        # They broke the map, so clear them on every start (cheap, and idempotent).
        self.db.execute(
            "UPDATE nodes SET lat = NULL, lon = NULL"
            " WHERE lat IS NOT NULL AND (lat NOT BETWEEN -90 AND 90 OR lon IS NULL OR lon NOT BETWEEN -180 AND 180)"
        )

    def schema_version(self) -> int:
        r = self.one("SELECT value FROM meta WHERE key = 'schema_version'")
        return int(r["value"]) if r else 0

    # ---- helpers -------------------------------------------------------
    def q(self, sql: str, args: tuple | list = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple | list = ()) -> dict[str, Any] | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args: tuple | list = ()) -> int:
        """Run a statement and return the number of rows it changed."""
        with self._lock:
            return self.db.execute(sql, args).rowcount

    def ins(self, sql: str, args: tuple | list = ()) -> int:
        """Run an INSERT and return the new row id."""
        with self._lock:
            return self.db.execute(sql, args).lastrowid

    def audit(self, action: str, detail: dict[str, Any]) -> None:
        self.x("INSERT INTO audit(at, action, detail) VALUES (?,?,?)", (time.time(), action, json.dumps(detail)))

    # ---- packets -------------------------------------------------------
    def add_packet(self, row: dict[str, Any]) -> int:
        cols = list(row)
        return self.ins(
            f"INSERT INTO packets({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
            [json.dumps(row[c]) if c == "path" else row[c] for c in cols],
        )

    def seen_hash(self, h: str) -> int:
        r = self.one("SELECT COUNT(*) AS n FROM packets WHERE hash = ?", (h,))
        return r["n"] if r else 0

    def recent_packets(self, limit=200, before: float | None = None, ptype: str | None = None,
                       observer: str | None = None, since: float | None = None,
                       hide_ignored: bool = True) -> list[dict[str, Any]]:
        where, args = [], []
        if hide_ignored:
            where.append(PKT_NOT_IGNORED)
        if before:
            where.append("received_at < ?")
            args.append(before)
        if since:
            where.append("received_at >= ?")
            args.append(since)
        if ptype:
            where.append("ptype = ?")
            args.append(ptype)
        if observer:
            where.append("observer = ?")
            args.append(observer)
        sql = "SELECT * FROM packets"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY received_at DESC LIMIT ?"
        args.append(min(int(limit), 5000))
        rows = self.q(sql, args)
        for r in rows:
            r["path"] = json.loads(r["path"])
        return rows

    def prune(self, packet_days: int, history_days: int, batch: int = 5000) -> int:
        """Drop rows older than the retention settings, a batch at a time so pages never wait long.

        Returns how many rows went."""
        now = time.time()
        jobs = [
            ("packets", "received_at < ?", now - packet_days * 86400),
            ("messages", "received_at < ?", now - packet_days * 86400),
            ("repeater_status", "polled_at < ?", now - history_days * 86400),
            ("alerts", "resolved_at IS NOT NULL AND resolved_at < ?", now - history_days * 86400),
        ]
        gone = 0
        for table, where, cutoff in jobs:
            while True:
                n = self.x(f"DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table} WHERE {where} LIMIT ?)",
                           (cutoff, batch))
                gone += n
                if n < batch:
                    break
        return gone

    def storage(self) -> dict[str, Any]:
        """How much room the history takes and how much of it is reusable free space."""
        def size(p: str) -> int:
            try:
                return os.path.getsize(p)
            except OSError:
                return 0

        with self._lock:
            page = self.db.execute("PRAGMA page_size").fetchone()[0]
            free = self.db.execute("PRAGMA freelist_count").fetchone()[0] * page
        oldest = self.one("SELECT MIN(received_at) t FROM packets")
        return {
            "path": self.path,
            "db_bytes": size(self.path) if self.path != ":memory:" else 0,
            "wal_bytes": size(self.path + "-wal") if self.path != ":memory:" else 0,
            "free_bytes": free,
            "packets": self.one("SELECT COUNT(*) n FROM packets")["n"],
            "messages": self.one("SELECT COUNT(*) n FROM messages")["n"],
            "nodes": self.one("SELECT COUNT(*) n FROM nodes")["n"],
            "oldest_packet": oldest["t"] if oldest else None,
            "maintained_at": self.maintained_at or None,
        }

    def maintain(self, force: bool = False) -> dict[str, Any]:
        """Tidy the database: fold the write log back in, refresh query plans, and give free space back to the
        disk when a lot of it piled up. Cheap unless it compacts; runs at most once a day unless forced."""
        now = time.time()
        if not force and now - self.maintained_at < 86400:
            return {"ran": False}
        info = self.storage()
        compacted = False
        with self._lock:
            self.db.execute("PRAGMA optimize")
            if self.path != ":memory:" and (force or (info["free_bytes"] > 50 << 20
                                                       and info["free_bytes"] > info["db_bytes"] * 0.25)):
                self.db.execute("VACUUM")
                compacted = True
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.maintained_at = now
        after = self.storage()
        return {"ran": True, "compacted": compacted, "freed_bytes": max(0, info["db_bytes"] + info["wal_bytes"]
                                                                       - after["db_bytes"] - after["wal_bytes"])}

    # ---- nodes ---------------------------------------------------------
    def upsert_node(self, key: str, name, node_type, lat, lon, advert_ts, now, snr, direct_observer=None,
                    clock_offset=None):
        """clock_offset is the advert's own timestamp minus the time it was heard, for adverts heard live."""
        if not valid_position(lat, lon):
            lat = lon = None
        cur = self.one("SELECT * FROM nodes WHERE public_key = ?", (key,))
        if cur is None:
            obs = [direct_observer] if direct_observer else []
            self.x(
                "INSERT INTO nodes(public_key, prefix, name, node_type, lat, lon, first_seen, last_seen,"
                " advert_ts, last_advert, adverts, best_snr, direct_observers, clock_offset_s)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,1,?,?,?)",
                (key, key[:2], name, node_type, lat, lon, now, now, advert_ts, now, snr, json.dumps(obs), clock_offset),
            )
            return
        obs = json.loads(cur["direct_observers"])
        if direct_observer and direct_observer not in obs:
            obs.append(direct_observer)
        best = cur["best_snr"]
        if snr is not None and (best is None or snr > best):
            best = snr
        self.x(
            "UPDATE nodes SET name = COALESCE(?, name), node_type = COALESCE(?, node_type),"
            " lat = COALESCE(?, lat), lon = COALESCE(?, lon), last_seen = MAX(last_seen, ?),"
            " last_advert = MAX(COALESCE(last_advert, 0), ?), advert_ts = MAX(COALESCE(advert_ts,0), ?),"
            " adverts = adverts + 1, best_snr = ?, direct_observers = ?,"
            " clock_offset_s = COALESCE(?, clock_offset_s) WHERE public_key = ?",
            (name, node_type, lat, lon, now, now, advert_ts or 0, best, json.dumps(obs), clock_offset, key),
        )

    def touch_prefix(self, prefix: str, now: float) -> None:
        """Mark a node as probably heard when only its hash shows up (as a sender or a hop).

        One byte can belong to several nodes, so this only feeds the map's "last heard",
        never the fleet's quiet check, which uses full-key adverts and status polls.
        """
        rows = self.q("SELECT public_key FROM nodes WHERE prefix = ?", (prefix[:2],))
        if len(rows) == 1:
            self.x("UPDATE nodes SET last_seen = MAX(last_seen, ?) WHERE public_key = ?", (now, rows[0]["public_key"]))

    def nodes(self, include_ignored: bool = False) -> list[dict[str, Any]]:
        where = "" if include_ignored else f" WHERE {NODE_NOT_IGNORED}"
        rows = self.q(f"SELECT * FROM nodes{where} ORDER BY last_seen DESC")
        for r in rows:
            r["direct_observers"] = json.loads(r["direct_observers"])
        return rows

    # ---- ignore list ---------------------------------------------------
    def ignored(self) -> list[dict[str, Any]]:
        """Ignored nodes, with the latest name heard for each (or the one saved when it was ignored)."""
        return self.q(
            "SELECT i.public_key, COALESCE(n.name, i.name) AS name, n.node_type, n.last_seen, i.added_at"
            " FROM ignored_nodes i LEFT JOIN nodes n ON n.public_key = i.public_key ORDER BY i.added_at DESC"
        )

    def ignored_keys(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._ignored)

    def is_ignored(self, public_key: str | None) -> bool:
        return bool(public_key) and public_key in self._ignored

    def ignore(self, public_key: str, name: str | None = None) -> bool:
        """Add a node to the ignore list. Returns False when it was already there."""
        key = public_key.lower()
        if name is None:
            n = self.one("SELECT name FROM nodes WHERE public_key = ?", (key,))
            name = (n or {}).get("name")
        with self._lock:
            added = self.db.execute(
                "INSERT OR IGNORE INTO ignored_nodes(public_key, name, added_at) VALUES (?,?,?)",
                (key, name, time.time()),
            ).rowcount > 0
            self._ignored.add(key)
        return added

    def unignore(self, public_key: str) -> bool:
        key = public_key.lower()
        with self._lock:
            gone = self.db.execute("DELETE FROM ignored_nodes WHERE public_key = ?", (key,)).rowcount > 0
            self._ignored.discard(key)
        return gone

    # ---- observers -----------------------------------------------------
    def touch_observer(self, name: str, source: str, now: float, public_key: str | None = None) -> None:
        self.x(
            "INSERT INTO observers(name, source, public_key, first_seen, last_seen, packets) VALUES (?,?,?,?,?,1)"
            " ON CONFLICT(name) DO UPDATE SET last_seen = excluded.last_seen, packets = packets + 1,"
            " public_key = COALESCE(excluded.public_key, public_key)",
            (name, source, public_key, now, now),
        )

    # ---- messages ------------------------------------------------------
    def add_message(self, packet_hash, now, channel, sender, text, sent_ts, hops) -> bool:
        with self._lock:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO messages(packet_hash, received_at, channel, sender, text, sent_ts, hops)"
                " VALUES (?,?,?,?,?,?,?)",
                (packet_hash, now, channel, sender, text, sent_ts, hops),
            )
            return cur.rowcount > 0

    # ---- fleet ---------------------------------------------------------
    def repeaters(self, include_password=False) -> list[dict[str, Any]]:
        rows = self.q("SELECT * FROM repeaters ORDER BY name COLLATE NOCASE")
        for r in rows:
            r["has_password"] = bool(r["password"])
            if not include_password:
                r.pop("password")
        return rows

    def add_status(self, repeater_id: int, row: dict[str, Any]) -> None:
        row = {**row, "repeater_id": repeater_id}
        if isinstance(row.get("neighbours"), list):
            row["neighbours"] = json.dumps(row["neighbours"])
        cols = list(row)
        self.x(
            f"INSERT INTO repeater_status({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
            [row[c] for c in cols],
        )

    def status_history(self, repeater_id: int, since: float) -> list[dict[str, Any]]:
        rows = self.q(
            "SELECT * FROM repeater_status WHERE repeater_id = ? AND polled_at >= ? ORDER BY polled_at",
            (repeater_id, since),
        )
        for r in rows:
            r["neighbours"] = json.loads(r["neighbours"]) if r["neighbours"] else None
        return rows

    def latest_status(self, repeater_id: int, ok_only=False) -> dict[str, Any] | None:
        sql = "SELECT * FROM repeater_status WHERE repeater_id = ?"
        if ok_only:
            sql += " AND ok = 1"
        r = self.one(sql + " ORDER BY polled_at DESC LIMIT 1", (repeater_id,))
        if r and r["neighbours"]:
            r["neighbours"] = json.loads(r["neighbours"])
        return r

    # ---- alerts --------------------------------------------------------
    def open_alert(self, kind: str, subject: str) -> dict[str, Any] | None:
        return self.one(
            "SELECT * FROM alerts WHERE kind = ? AND subject = ? AND resolved_at IS NULL", (kind, subject)
        )

    def raise_alert(self, kind, subject, severity, message) -> int | None:
        if self.open_alert(kind, subject):
            return None
        return self.ins(
            "INSERT INTO alerts(created_at, kind, subject, severity, message) VALUES (?,?,?,?,?)",
            (time.time(), kind, subject, severity, message),
        )

    def resolve_alert(self, kind, subject) -> bool:
        return bool(self.x(
            "UPDATE alerts SET resolved_at = ? WHERE kind = ? AND subject = ? AND resolved_at IS NULL",
            (time.time(), kind, subject),
        ))

    # ---- telemetry --------------------------------------------------------
    def upsert_telemetry(self, pubkey_pre: str, lpp: list, now: float) -> None:
        self.x(
            "INSERT INTO node_telemetry(pubkey_pre, lpp, received_at) VALUES (?,?,?)"
            " ON CONFLICT(pubkey_pre) DO UPDATE SET lpp = excluded.lpp, received_at = excluded.received_at",
            (pubkey_pre.lower(), json.dumps(lpp), now),
        )

    def get_telemetry(self, public_key: str) -> dict[str, Any] | None:
        """Latest telemetry for a node matched by its 6-byte (12 hex char) key prefix."""
        pre = public_key[:12].lower()
        r = self.one("SELECT * FROM node_telemetry WHERE pubkey_pre = ?", (pre,))
        if r:
            r["lpp"] = json.loads(r["lpp"])
        return r

    def all_telemetry(self) -> dict[str, dict[str, Any]]:
        """Map of pubkey_pre -> {lpp, received_at} for all cached telemetry."""
        rows = self.q("SELECT * FROM node_telemetry")
        out = {}
        for r in rows:
            r["lpp"] = json.loads(r["lpp"])
            out[r["pubkey_pre"]] = r
        return out
