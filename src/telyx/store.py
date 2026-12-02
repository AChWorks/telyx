# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Durable observations, verified identities and operation recovery."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .config import TelyxError, private_stat
from .models import MESSAGE_MUTATIONS
from .bot_api import redact_json
from .values import encode, digest


def now():
    return datetime.now(timezone.utc).isoformat()


def binding_scope(network, account, kind):
    return encode([network, account, kind])


def historical_message(payload):
    # Old unscoped button keys remain in the original stored payload, but are
    # never presented as usable scoped keys.
    for row in payload.get("buttons", []):
        for button in row:
            key = button.get("callback_key")
            if isinstance(key, str) and not key.startswith("v2:"):
                button["legacy_callback_key"] = button.pop("callback_key")
    return redact_json(payload)


class Journal:
    def __init__(self, path: Path):
        if path.exists() or path.is_symlink():
            private_stat(path)
        self.db = sqlite3.connect(path)
        try:
            private_stat(path)
            if self.db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
                raise TelyxError("unsupported_journal_version")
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
            self._migrate()
            self._initialize_message_peers()
            with self.db:
                for op_id, response in self.db.execute(
                        "SELECT id,response FROM operations WHERE outcome='pending'").fetchall():
                    value = json.loads(response)
                    value.update(ok=False, outcome="outcome_unknown",
                                 error={"kind": "interrupted_operation"})
                    self.db.execute("UPDATE operations SET outcome=?,response=?,updated_at=? WHERE id=?",
                                    (value["outcome"], encode(value), now(), op_id))
        except BaseException:
            self.db.close()
            raise

    def _migrate(self):
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == 1:
            return
        if version != 0:
            raise TelyxError("unsupported_journal_version")
        # v0 had immutable remote bindings but no recorded configuration
        # association or complete intent. Preserve the existing data; never
        # infer an old submission time from a terminal update timestamp.
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            for sql in (
                "ALTER TABLE identities ADD COLUMN config_key TEXT",
                "ALTER TABLE identities ADD COLUMN invalid INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE operations ADD COLUMN identity TEXT",
                "ALTER TABLE operations ADD COLUMN intent TEXT",
                "ALTER TABLE operations ADD COLUMN submitted_at TEXT",
                "ALTER TABLE events ADD COLUMN identity TEXT",
            ):
                self.db.execute(sql)
            for table in ("operations", "events"):
                scopes = self.db.execute(f"SELECT DISTINCT scope FROM {table}").fetchall()
                for (scope,) in scopes:
                    identity = self.recorded_identity(scope)
                    if identity is not None:
                        self.db.execute(f"UPDATE {table} SET identity=? WHERE scope=?",
                                        (encode(identity), scope))
            self.db.execute("UPDATE operations SET submitted_at=updated_at WHERE outcome='pending'")
            self.db.execute("PRAGMA user_version=1")

    def _initialize_message_peers(self):
        # Private/small-group message IDs are unique per actual user/network,
        # not per chat. Persist only the previously observed peer association;
        # never guess a peer from a bare deletion update. Account aliases
        # stay isolated. Channel IDs live in a different namespace.
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                           "AND name='message_peers'").fetchone():
            return
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            self.db.execute("""
                CREATE TABLE message_peers (
                    network TEXT NOT NULL, account TEXT NOT NULL,
                    user_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                    bot_id INTEGER NOT NULL,
                    PRIMARY KEY(network,account,user_id,message_id,bot_id)
                )
            """)
            # Additive index: derive from evidence already carrying an
            # explicit historical identity. Original rows are untouched.
            for scope, payload, identity in self.db.execute(
                    "SELECT scope,payload,identity FROM events WHERE identity IS NOT NULL"):
                value = json.loads(payload)
                if value.get("kind") in ("message", "edit"):
                    self._remember_message(scope, json.loads(identity), value.get("message_id"))
            for scope, response, identity, intent in self.db.execute(
                    "SELECT scope,response,identity,intent FROM operations "
                    "WHERE outcome='confirmed' AND identity IS NOT NULL AND intent IS NOT NULL"):
                if json.loads(intent).get("action") in MESSAGE_MUTATIONS:
                    result = json.loads(response).get("result")
                    self._remember_mutation_messages(scope, json.loads(identity), json.loads(intent)["action"], result)

    def _remember_message(self, scope, identity, message_id):
        if (not isinstance(identity, dict) or type(message_id) is not int or message_id <= 0
                or [identity.get(k) for k in ("network", "account", "target")] != json.loads(scope)
                or any(type(identity.get(k)) is not int or identity[k] <= 0
                       for k in ("user_id", "bot_id"))):
            return
        self.db.execute("INSERT OR IGNORE INTO message_peers VALUES (?,?,?,?,?)",
                        (identity["network"], identity["account"], identity["user_id"],
                         message_id, identity["bot_id"]))

    def _remember_mutation_messages(self, scope, identity, action, result):
        if not isinstance(result, dict):
            return
        if action == "send_album":
            for message in result.get("messages", []):
                if isinstance(message, dict):
                    self._remember_message(scope, identity, message.get("message_id"))
        else:
            self._remember_message(scope, identity, result.get("message_id"))

    def remember_history(self, scope, messages):
        identity = self.recorded_identity(scope, verified=True)
        with self.db:
            for message in messages:
                self._remember_message(scope, identity, message.get("message_id"))

    def observe_deletions(self, network, account, user_id, targets, message_ids):
        # The caller passes only currently verified/resolved target peers.
        # Conflicting prior associations (including inactive targets) make
        # that message ID unassignable, not a reason to pick a likely chat.
        scopes = {}
        for alias, bot_id in targets.items():
            scope = encode([network, account, alias])
            identity = self.recorded_identity(scope, verified=True)
            if identity["user_id"] == user_id and identity["bot_id"] == bot_id:
                scopes.setdefault(bot_id, []).append((scope, encode(identity)))
        with self.db:
            for message_id in dict.fromkeys(message_ids):
                if type(message_id) is not int or message_id <= 0:
                    continue
                peers = self.db.execute(
                    "SELECT bot_id FROM message_peers WHERE network=? AND account=? "
                    "AND user_id=? AND message_id=?", (network, account, user_id, message_id)).fetchall()
                if len(peers) != 1:
                    continue
                for scope, identity in scopes.get(peers[0][0], ()):
                    payload = {"kind": "delete", "message_id": message_id,
                               "correlation_basis": "prior_message_identity"}
                    self.db.execute("INSERT INTO events(scope,payload,observed_at,identity) VALUES (?,?,?,?)",
                                    (scope, encode(payload), now(), identity))

    def binding(self, scope):
        return self.db.execute("SELECT remote_id,config_key,invalid FROM identities WHERE scope=?",
                               (scope,)).fetchone()

    def bind_identity(self, scope, remote_id, config_key=None):
        row = self.binding(scope)
        if row is not None and row[0] != remote_id:
            self.invalidate(scope)
            raise TelyxError("identity_changed")
        with self.db:
            if row is None:
                self.db.execute("INSERT INTO identities(scope,remote_id,config_key) VALUES (?,?,?)",
                                (scope, remote_id, config_key))
            else:
                self.db.execute("UPDATE identities SET config_key=?,invalid=0 WHERE scope=?",
                                (config_key, scope))

    def invalidate(self, scope):
        with self.db:
            self.db.execute("UPDATE identities SET invalid=1 WHERE scope=?", (scope,))

    def recorded_identity(self, scope, *, verified=False, account_only=False):
        network, account, target = json.loads(scope)
        user = self.binding(binding_scope(network, account, "user"))
        bot = self.binding(binding_scope(network, account, ("target", target)))
        if (user is None or (not account_only and bot is None)
                or (verified and (user[2] or (not account_only and bot[2])))):
            if verified:
                raise TelyxError("identity_verification_required")
            return None
        return {"network": network, "account": account, "target": target,
                "user_id": user[0], "bot_id": None if account_only else bot[0]}

    @staticmethod
    def _metadata(identity, intent, submitted_at):
        return {
            "identity": json.loads(identity) if identity is not None else None,
            "identity_basis": "historical" if identity is not None else "unavailable",
            "intent": json.loads(intent) if intent is not None else None,
            "submitted_at": submitted_at,
        }

    def lookup(self, op_id, scope, fingerprint=None, *, equivalent_fingerprint=None):
        row = self.db.execute(
            "SELECT scope,fingerprint,response,identity,intent,submitted_at FROM operations WHERE id=?",
            (op_id,)).fetchone()
        if not row:
            return None
        if row[0] != scope or (fingerprint is not None and row[1] not in (fingerprint, equivalent_fingerprint)):
            raise TelyxError("operation_identity_conflict")
        value = json.loads(row[2])
        if isinstance(value.get("result"), dict):
            value["result"] = historical_message(value["result"])
        return {**value, **self._metadata(*row[3:])}

    def begin(self, op_id, scope, fingerprint, intent, *, account_only=False,
              equivalent_fingerprint=None):
        """Return (created, record); reserve before the remote effect."""
        existing = self.lookup(op_id, scope, fingerprint, equivalent_fingerprint=equivalent_fingerprint)
        if existing is not None:
            return False, existing
        identity = encode(self.recorded_identity(scope, verified=True, account_only=account_only))
        intent = encode(intent)
        stamp = now()
        pending = {"ok": False, "operation_id": op_id, "outcome": "pending"}
        with self.db:
            self.db.execute(
                "INSERT INTO operations(id,scope,fingerprint,outcome,response,updated_at,"
                "identity,intent,submitted_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (op_id, scope, fingerprint, "pending", encode(pending), stamp,
                 identity, intent, stamp))
        return True, {**pending, **self._metadata(identity, intent, stamp)}

    def progress(self, op_id, stage):
        """Persist the next lifecycle effect or local milestone, without secrets."""
        with self.db:
            row = self.db.execute("SELECT response FROM operations WHERE id=? AND outcome='pending'",
                                  (op_id,)).fetchone()
            if row is None:
                raise TelyxError("operation_record_missing")
            value = json.loads(row[0])
            value["progress"] = stage
            self.db.execute("UPDATE operations SET response=?,updated_at=? WHERE id=?",
                            (encode(value), now(), op_id))

    def finish(self, op_id, value):
        with self.db:
            row = self.db.execute("SELECT response,scope,identity,intent FROM operations WHERE id=?",
                                  (op_id,)).fetchone()
            if row is None:
                raise TelyxError("operation_record_missing")
            progress = json.loads(row[0]).get("progress")
            if progress is not None:
                value = {**value, "progress": progress}
            cursor = self.db.execute("UPDATE operations SET outcome=?,response=?,updated_at=? WHERE id=?",
                                     (value["outcome"], encode(value), now(), op_id))
            if cursor.rowcount != 1:
                raise TelyxError("operation_record_missing")
            if (value["outcome"] == "confirmed" and row[2] is not None and row[3] is not None
                    and json.loads(row[3]).get("action") in MESSAGE_MUTATIONS):
                result = value.get("result")
                self._remember_mutation_messages(row[1], json.loads(row[2]), json.loads(row[3])["action"], result)
        return value

    def observe(self, scope, payload):
        identity = self.recorded_identity(scope, verified=True)
        with self.db:
            self.db.execute("INSERT INTO events(scope,payload,observed_at,identity) VALUES (?,?,?,?)",
                            (scope, encode(payload), now(), encode(identity)))
            if payload.get("kind") in ("message", "edit"):
                self._remember_message(scope, identity, payload.get("message_id"))

    def event_cursor(self, scope):
        return self.db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE scope=?",
                               (scope,)).fetchone()[0]

    def events(self, scope, after, limit):
        rows = self.db.execute(
            "SELECT seq,payload,observed_at,identity FROM events WHERE scope=? AND seq>? ORDER BY seq LIMIT ?",
            (scope, after, limit)).fetchall()
        return [{"seq": seq, "observed_at": stamp, **historical_message(json.loads(value)),
                 "identity": json.loads(identity) if identity is not None else None,
                 "identity_basis": "historical" if identity is not None else "unavailable"}
                for seq, value, stamp, identity in rows]

    def close(self):
        self.db.close()
