"""Durable observation and operation results; never replay pending effects."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .config import TelyxError, private_stat


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


class Journal:
    def __init__(self, path: Path):
        if path.exists() or path.is_symlink():
            private_stat(path)
        self.db = sqlite3.connect(path)
        try:
            private_stat(path)
            self.db.executescript("""
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=FULL;
                CREATE TABLE IF NOT EXISTS identities (
                    scope TEXT PRIMARY KEY, remote_id INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS operations (
                    id TEXT PRIMARY KEY, scope TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    outcome TEXT NOT NULL, response TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL,
                    payload TEXT NOT NULL, observed_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_scope_seq ON events(scope, seq);
            """)
            with self.db:
                for op_id, response in self.db.execute("SELECT id,response FROM operations WHERE outcome='pending'").fetchall():
                    value = json.loads(response)
                    if value["outcome"] == "pending":
                        value.update(ok=False, outcome="outcome_unknown",
                                     error={"kind": "interrupted_operation"})
                        self.db.execute("UPDATE operations SET outcome=?,response=?,updated_at=? WHERE id=?",
                                        (value["outcome"], encode(value), now(), op_id))
        except BaseException:
            self.db.close()
            raise

    def bind_identity(self, scope, remote_id):
        with self.db:
            row = self.db.execute("SELECT remote_id FROM identities WHERE scope=?", (scope,)).fetchone()
            if row and row[0] != remote_id:
                raise TelyxError("identity_changed")
            if not row:
                self.db.execute("INSERT INTO identities VALUES (?,?)", (scope, remote_id))

    def lookup(self, op_id, scope, fingerprint=None):
        row = self.db.execute("SELECT scope,fingerprint,response FROM operations WHERE id=?", (op_id,)).fetchone()
        if not row:
            return None
        if row[0] != scope or (fingerprint is not None and row[1] != fingerprint):
            raise TelyxError("operation_identity_conflict")
        return json.loads(row[2])

    def begin(self, op_id, scope, fingerprint):
        existing = self.lookup(op_id, scope, fingerprint)
        if existing is not None:
            return existing
        pending = {"ok": False, "operation_id": op_id, "outcome": "pending"}
        with self.db:
            self.db.execute("INSERT INTO operations VALUES (?,?,?,?,?,?)",
                            (op_id, scope, fingerprint, "pending", encode(pending), now()))
        return None

    def finish(self, op_id, value):
        with self.db:
            self.db.execute("UPDATE operations SET outcome=?,response=?,updated_at=? WHERE id=?",
                            (value["outcome"], encode(value), now(), op_id))
        return value

    def observe(self, scope, payload):
        with self.db:
            self.db.execute("INSERT INTO events(scope,payload,observed_at) VALUES (?,?,?)",
                            (scope, encode(payload), now()))

    def events(self, scope, after, limit):
        rows = self.db.execute(
            "SELECT seq,payload,observed_at FROM events WHERE scope=? AND seq>? ORDER BY seq LIMIT ?",
            (scope, after, limit)).fetchall()
        return [{"seq": seq, "observed_at": stamp, **json.loads(value)}
                for seq, value, stamp in rows]

    def close(self):
        self.db.close()
