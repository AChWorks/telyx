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
from .models import MESSAGE_MUTATIONS, LIFECYCLE_MUTATIONS
from .peers import identity_peer, peer_fields, peer_namespace
from .bot_api import redact_json
from .values import encode, digest


# Confirmed native send families whose returned ordinary messages can
# establish ownership. Retention uses the same families as live lookup.
OUTGOING_SINGLE_ACTIONS = (
    "send", "send_media", "send_payload", "poll_create", "scheduled_send",
    "inline_result_send", "bot_start",
)
OUTGOING_MULTI_ACTIONS = ("send_album", "forward_messages", "quick_reply_send")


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
            if self.db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1, 2, 3, 4):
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
                CREATE INDEX IF NOT EXISTS operations_scope_updated ON operations(scope, updated_at, id);
            """)
            self._migrate()
            # Continuous capture must not scan all retained events per item.
            self.db.execute("""CREATE INDEX IF NOT EXISTS events_bot_update_key
                ON events(scope,identity,json_extract(payload,'$.update_key'))
                WHERE json_extract(payload,'$.kind')='bot_update'""")
            self._initialize_retention()
            self._initialize_message_peers()
            with self.db:
                self.db.execute("""
                    INSERT OR IGNORE INTO message_peer_activity
                    SELECT DISTINCT network,account,user_id,message_id,? FROM message_peers
                """, (now(),))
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
        if version in (3, 4):
            if version==4 and not self.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='restored_session_anchors'").fetchone():
                raise TelyxError("restored_journal_anchor_missing")
            return
        if version in (1, 2):
            self.db.execute("BEGIN IMMEDIATE")
            with self.db:
                self.db.execute("ALTER TABLE identities ADD COLUMN peer_kind TEXT")
                self.db.execute("PRAGMA user_version=3")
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
                "ALTER TABLE identities ADD COLUMN peer_kind TEXT",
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
            self.db.execute("PRAGMA user_version=3")

    def _initialize_retention(self):
        self.db.executescript("""
            CREATE INDEX IF NOT EXISTS events_bot_update_key
            ON events(scope,identity,json_extract(payload,'$.update_key'))
            WHERE json_extract(payload,'$.kind')='bot_update';
            CREATE TABLE IF NOT EXISTS retention_epoch (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), prefix TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS event_floors (
                scope TEXT PRIMARY KEY, seq INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS message_peer_activity (
                network TEXT NOT NULL, account TEXT NOT NULL, user_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL, seen_at TEXT NOT NULL,
                PRIMARY KEY(network,account,user_id,message_id)
            );
            CREATE TABLE IF NOT EXISTS owned_messages (
                scope TEXT NOT NULL, identity TEXT NOT NULL, message_id INTEGER NOT NULL,
                PRIMARY KEY(scope,identity,message_id)
            );
            CREATE TABLE IF NOT EXISTS restored_session_anchors (
                scope TEXT PRIMARY KEY, file_key TEXT NOT NULL, namespace_key TEXT NOT NULL
            );
        """)

    def session_artifact_key(self, scope, file_key):
        # An exact restored file can retain its old artifact namespace. A
        # subsequently adopted/replaced session must never inherit that key.
        row = self.db.execute(
            "SELECT namespace_key FROM restored_session_anchors WHERE scope=? AND file_key=?",
            (scope,file_key)).fetchone()
        return row[0] if row else file_key

    def restore_session_binding(self, scope, old_key, new_key):
        anchor = self.session_artifact_key(scope, old_key)
        self.db.execute("INSERT OR REPLACE INTO restored_session_anchors VALUES (?,?,?)",
                        (scope,new_key,anchor))
        # Preserve invalidation and mismatched historical associations.
        # Only the exact file association captured in the backup is rebased.
        self.db.execute("UPDATE identities SET config_key=? WHERE scope=? AND config_key=?",
                        (new_key,scope,old_key))

    def replay_policy(self):
        row = self.db.execute("SELECT prefix FROM retention_epoch WHERE singleton=1").fetchone()
        return {"new_id_prefix": row[0] if row else "",
                "missing_old_id": "history_unavailable" if row else "unknown"}

    def require_new_id(self, value):
        prefix = self.replay_policy()["new_id_prefix"]
        if prefix and (not value.startswith(prefix) or len(value) == len(prefix)):
            raise TelyxError("history_unavailable", new_id_prefix=prefix)

    def event_floor(self, scope):
        row = self.db.execute("SELECT seq FROM event_floors WHERE scope=?", (scope,)).fetchone()
        return row[0] if row else 0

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
                or type(identity.get("user_id")) is not int or identity["user_id"] <= 0):
            return
        peer = identity_peer(identity)
        # The historical index column is named bot_id. It stores signed
        # native peer IDs for both private and basic-group message IDs.
        # Channel-local message IDs must never enter this namespace.
        if type(peer) is not int or peer == 0 or peer_namespace(peer) == "channel":
            return
        self.db.execute("INSERT OR IGNORE INTO message_peers VALUES (?,?,?,?,?)",
                        (identity["network"], identity["account"], identity["user_id"],
                         message_id, peer))
        self.db.execute("""
            INSERT INTO message_peer_activity VALUES (?,?,?,?,?)
            ON CONFLICT(network,account,user_id,message_id) DO UPDATE SET seen_at=excluded.seen_at
        """, (identity["network"], identity["account"], identity["user_id"], message_id, now()))

    def _remember_mutation_messages(self, scope, identity, action, result):
        if not isinstance(result, dict):
            return
        if action in ("send_album", "forward_messages", "quick_reply_send"):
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
            if identity["user_id"] == user_id and identity_peer(identity) == bot_id:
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
                    self.db.execute("DELETE FROM owned_messages WHERE scope=? AND identity=? AND message_id=?",
                                    (scope, identity, message_id))

    def binding(self, scope):
        return self.db.execute("SELECT remote_id,config_key,invalid FROM identities WHERE scope=?",
                               (scope,)).fetchone()

    def bind_identity(self, scope, remote_id, config_key=None, peer_kind=None):
        row = self.binding(scope)
        if row is not None:
            previous_kind = self.db.execute("SELECT peer_kind FROM identities WHERE scope=?",
                                            (scope,)).fetchone()[0]
            if row[0] != remote_id or previous_kind != peer_kind:
                self.invalidate(scope)
                raise TelyxError("identity_changed")
        with self.db:
            if row is None:
                self.db.execute("INSERT INTO identities(scope,remote_id,config_key,peer_kind) VALUES (?,?,?,?)",
                                (scope, remote_id, config_key, peer_kind))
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
        kind = None if account_only else self.db.execute(
            "SELECT peer_kind FROM identities WHERE scope=?",
            (binding_scope(network, account, ("target", target)),)).fetchone()[0]
        return {"network": network, "account": account, "target": target,
                "user_id": user[0], **peer_fields(None if account_only else bot[0], kind)}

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

    def creation_records(self, network, user_id, username, *, operation_id=None):
        """Find historical creation intents by actual provider identity.

        The local alias and credential destination are evidence, not the
        remote intent key. Only callers that have verified the acting
        account and selected username may use this lookup.
        """
        where = ["json_extract(intent,'$.action')='bot_create'",
                 "json_extract(identity,'$.network')=?",
                 "json_extract(identity,'$.user_id')=?",
                 "json_extract(intent,'$.username')=?"]
        params = [network, user_id, username]
        if operation_id is None:
            where.append("outcome IN ('pending','outcome_unknown')")
        else:
            where.append("id=?")
            params.append(operation_id)
        return [(scope, self.lookup(op, scope)) for op, scope in self.db.execute(
            "SELECT id,scope FROM operations WHERE " + " AND ".join(where)
            + " ORDER BY submitted_at,id", params).fetchall()]

    def has_confirmed_send(self, scope, message_id):
        # Channel/anonymous-admin posts can be attributed to the chat itself.
        # Only a prior confirmed send by this exact user/peer proves that
        # such a message is owned by the acting test account.
        identity = self.recorded_identity(scope)
        if identity is None:
            return False
        if self.db.execute("SELECT 1 FROM owned_messages WHERE scope=? AND identity=? AND message_id=?",
                           (scope, encode(identity), message_id)).fetchone():
            return True
        single = ",".join("?" for _ in OUTGOING_SINGLE_ACTIONS)
        multi = ",".join("?" for _ in OUTGOING_MULTI_ACTIONS)
        row = self.db.execute(f"""
            SELECT 1 FROM operations
            WHERE scope=? AND outcome='confirmed' AND identity=?
              AND (
                (json_extract(intent,'$.action') IN ({single})
                 OR (json_extract(intent,'$.action')='click'
                     AND json_extract(response,'$.result.button_action')='reply_text'))
                AND json_extract(response,'$.result.message_id')=?
                AND json_type(response,'$.result.outgoing')='true'
                OR (json_extract(intent,'$.action') IN ({multi})
                    AND EXISTS (SELECT 1 FROM json_each(response,'$.result.messages') m
                        WHERE json_extract(m.value,'$.message_id')=?
                          AND json_type(m.value,'$.outgoing')='true'))
              )
            LIMIT 1
        """,(scope,encode(identity),*OUTGOING_SINGLE_ACTIONS,message_id,
              *OUTGOING_MULTI_ACTIONS,message_id)).fetchone()
        return row is not None

    def list_operations(self, scope, req, username, *, visible_intent=None, visible_record=None,
                        excluded_actions=()):
        # Scope association is guarded by Core. Keep summaries lightweight;
        # the exact operation method retrieves complete historical evidence.
        filters, parameters = ["scope=?"], [scope]
        # Private owner records are outside delegated selection, not merely
        # unavailable rows: they must not affect counts or pagination.
        if excluded_actions:
            excluded = sorted(excluded_actions)
            placeholders = ",".join("?" for _ in excluded)
            filters.append("COALESCE(json_extract(intent,'$.action'),'') NOT IN (" + placeholders + ")")
            parameters.extend(excluded)
        if req.outcome is not None:
            filters.append("outcome=?")
            parameters.append(req.outcome)
        if req.action is not None:
            filters.append("json_extract(intent,'$.action')=?")
            parameters.append(req.action)
        if req.updated_before is not None:
            filters.append("julianday(updated_at)<julianday(?)")
            parameters.append(req.updated_before)
        query = ("SELECT id,outcome,submitted_at,updated_at,intent,"
                 + ("response" if visible_record is not None else "NULL") + " FROM operations WHERE "
                 + " AND ".join(filters) + " ORDER BY updated_at,id LIMIT ? OFFSET ?")
        rows = self.db.execute(query, (*parameters, req.limit, req.offset)).fetchall()
        results, skipped = [], 0
        for op_id, outcome, submitted, updated, raw, response in rows:
            intent = json.loads(raw) if raw else {}
            if intent.get("action") in LIFECYCLE_MUTATIONS and intent.get("username") != username:
                skipped += 1
                continue
            if visible_intent is not None and not visible_intent(intent):
                skipped += 1
                continue
            if visible_record is not None and not visible_record(intent, json.loads(response)):
                skipped += 1
                continue
            results.append({"operation_id": op_id, "outcome": outcome, "submitted_at": submitted,
                            "updated_at": updated, "action": intent.get("action")})
        return redact_json({"operations": results,
            "next_offset": req.offset + len(rows) if len(rows) == req.limit else None,
            "skipped_unavailable": skipped, "basis": "local_journal"})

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

    def progress(self, op_id, stage, *, reconciliation=False):
        """Persist the next lifecycle effect or local milestone, without secrets."""
        with self.db:
            row = self.db.execute(
                "SELECT response FROM operations WHERE id=? AND (outcome='pending' OR (? AND outcome IN ('confirmed','outcome_unknown')))",
                (op_id, reconciliation)).fetchone()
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
                action = json.loads(row[3])["action"]
                self._remember_mutation_messages(row[1], json.loads(row[2]), action, result)
                if action == "delete_message" and isinstance(result, dict):
                    self.db.execute("DELETE FROM owned_messages WHERE scope=? AND identity=? AND message_id=?",
                                    (row[1], row[2], json.loads(row[3]).get("message_id")))
        return value

    def observe(self, scope, payload, *, account_only=False):
        identity = self.recorded_identity(scope, verified=True,account_only=account_only)
        with self.db:
            self.db.execute("INSERT INTO events(scope,payload,observed_at,identity) VALUES (?,?,?,?)",
                            (scope, encode(payload), now(), encode(identity)))
            if payload.get("kind") in ("message", "edit"):
                self._remember_message(scope, identity, payload.get("message_id"))
            elif payload.get("kind") == "delete":
                self.db.execute("DELETE FROM owned_messages WHERE scope=? AND identity=? AND message_id=?",
                                (scope, encode(identity), payload.get("message_id")))

    def inline_query(self,scope,reference):
        identity=encode(self.recorded_identity(scope,verified=True))
        row=self.db.execute("""
            SELECT payload FROM events
            WHERE scope=? AND identity=? AND json_extract(payload,'$.kind')='inline_query_results'
              AND json_extract(payload,'$.query_ref')=?
            ORDER BY seq DESC LIMIT 1
        """,(scope,identity,reference)).fetchone()
        # Keep the native opaque result ID exact for the selected send.
        # Public reads use the ordinary redacted evidence projection.
        return json.loads(row[0]) if row is not None else None

    def bot_update(self,scope,key):
        identity=encode(self.recorded_identity(scope,verified=True))
        row=self.db.execute("""
            SELECT seq,payload FROM events
            WHERE scope=? AND identity=? AND json_extract(payload,'$.kind')='bot_update'
              AND json_extract(payload,'$.update_key')=?
            ORDER BY seq LIMIT 1
        """,(scope,identity,key)).fetchone()
        if row is None:
            return None
        return {"seq":row[0],**historical_message(json.loads(row[1]))}

    def bot_ack_plan(self, scope, bot_id, keys):
        """Choose a replay-safe automatic ack ID for the captured prefix."""
        identity=encode(self.recorded_identity(scope,verified=True))
        exact=None
        for op_id,outcome,raw in self.db.execute("""
            SELECT id,outcome,intent FROM operations
            WHERE scope=? AND identity=?
              AND json_extract(intent,'$.action')='bot_actor_updates_ack'
              AND (outcome IN ('pending','confirmed') OR
                   (outcome IN ('outcome_unknown','local_effect_unknown') AND
                    json_extract(response,'$.error.effect_dispatched') IS NOT 0))
              AND EXISTS (SELECT 1 FROM json_each(intent,'$.update_keys') a
                          JOIN json_each(?) b ON a.value=b.value)
            ORDER BY submitted_at DESC,id DESC
        """,(scope,identity,encode(keys))):
            prior=json.loads(raw).get("update_keys",[])
            if outcome in ("pending","outcome_unknown","local_effect_unknown"):
                if prior!=keys or exact is not None:
                    return {"ack_recovery_required":True}
                exact=op_id
            elif outcome=="confirmed":
                return {"ack_recovery_required":True}
        if exact is not None:
            return {"ack_operation_id":exact}
        prefix=self.replay_policy()["new_id_prefix"]
        base=prefix+"bot-poll-"+digest([scope,bot_id,keys])
        # The unresolved/confirmed overlap check above must win before
        # allocating any fresh intent. A definite failed preparation (or
        # legacy explicit no-dispatch record) may already own the original
        # deterministic ID. A fresh captured page must not replay that
        # failure forever. Keep the next unused ID stable until reserved.
        candidate=base
        attempt=1
        while self.db.execute("SELECT 1 FROM operations WHERE id=?",(candidate,)).fetchone():
            attempt+=1
            candidate=f"{base}-{attempt}"
        return {"ack_operation_id":candidate}

    def bot_poll_context(self,scope,poll_id):
        identity=encode(self.recorded_identity(scope,verified=True))
        rows=self.db.execute("""
            SELECT json_extract(response,'$.result.chat_id'),
                   json_extract(response,'$.result.affected_peer_ids')
              FROM operations WHERE scope=? AND identity=? AND outcome='confirmed'
                AND json_extract(intent,'$.action')='bot_actor_poll_send'
                AND json_extract(response,'$.result.poll.poll_id')=?
            UNION ALL
            SELECT json_extract(payload,'$.update.message.chat_id'),
                   json_extract(payload,'$.related_peer_ids')
              FROM events WHERE scope=? AND identity=?
                AND json_extract(payload,'$.kind')='bot_update'
                AND json_extract(payload,'$.update.message.poll.poll_id')=?
        """,(scope,identity,poll_id,scope,identity,poll_id)).fetchall()
        chats={row[0] for row in rows if type(row[0]) is int}
        if len(chats)!=1:
            return None
        related=set(chats)
        for _,value in rows:
            if value:
                related.update(mid for mid in json.loads(value) if type(mid) is int)
        return sorted(related)

    def capture_bot_updates(self,scope,rows):
        identity=encode(self.recorded_identity(scope,verified=True))
        results=[]
        with self.db:
            for row in rows:
                stored=self.bot_update(scope,row["update_key"])
                if stored is None:
                    payload={"kind":"bot_update","update_kind":row["kind"],"update_key":row["update_key"],
                             "related_peer_ids":row["related_peer_ids"],"update":row}
                    cursor=self.db.execute(
                        "INSERT INTO events(scope,payload,observed_at,identity) VALUES (?,?,?,?)",
                        (scope,encode(payload),now(),identity))
                    stored={"seq":cursor.lastrowid,**payload}
                results.append(stored)
        return results

    def event_cursor(self, scope):
        return max(self.event_floor(scope), self.db.execute(
            "SELECT COALESCE(MAX(seq),0) FROM events WHERE scope=?", (scope,)).fetchone()[0])

    def events(self, scope, after, limit):
        floor = self.event_floor(scope)
        if after < floor:
            raise TelyxError("event_cursor_expired", retained_after=floor,
                             current_cursor=self.event_cursor(scope))
        rows = self.db.execute(
            "SELECT seq,payload,observed_at,identity FROM events WHERE scope=? AND seq>? ORDER BY seq LIMIT ?",
            (scope, after, limit)).fetchall()
        return [{"seq": seq, "observed_at": stamp, **historical_message(json.loads(value)),
                 "identity": json.loads(identity) if identity is not None else None,
                 "identity_basis": "historical" if identity is not None else "unavailable"}
                for seq, value, stamp, identity in rows]

    def close(self):
        self.db.close()
