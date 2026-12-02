# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import json
import hashlib
import sqlite3
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from telethon import errors, types

from telyx.config import TelyxError
from telyx.core import Core, operation_intent
from telyx.store import Journal, digest, encode, binding_scope
from telyx.telegram import TelegramAccount, callback_key, serialize_message
from telyx.models import Send, Click


def private_write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o600)


def config(state):
    accounts = {}
    for alias, network in (("alice", "main"), ("bob", "test")):
        session = state / (alias + ".session")
        session.touch(mode=0o600)
        api = state / (alias + ".json")
        private_write(api, {"api_id": 1, "api_hash": "synthetic"})
        accounts[alias] = {
            "network": network, "api_file": api.name, "session_file": session.name,
            "targets": {"probe": {"username": "synthetic_bot"},
                        "other": {"username": "other_bot"}},
        }
    private_write(state / "config.json", {"accounts": accounts})


class FakeSession:
    def __init__(self, account, bind, observe, deleted):
        self.account = account
        self.bind, self.observe, self.deleted = bind, observe, deleted
        self.sent = []
        self.release = asyncio.Event()
        self.release.set()
        self.entered = asyncio.Event()
        self.failure = None
        self.closed = False
        self.user_id = 101
        self.bot_id = 202
        self.identity_calls = 0

    async def identity(self, target):
        self.identity_calls += 1
        self.bind("user", self.user_id)
        self.bind(("target", target), self.bot_id)
        return {"user_id": self.user_id, "bot_id": self.bot_id}

    def local_status(self, target):
        return {"transport_connected": False, "account_cached": False,
                "target_cached": False, "last_observation_failure": None}

    async def history(self, target, limit, before_id):
        await self.identity(target)
        return [{"text": target, "limit": limit, "before_id": before_id}]

    async def prepare(self, action, req):
        await self.identity(req.target)
        async def invoke():
            self.sent.append(req.operation_id)
            self.entered.set()
            await self.release.wait()
            if self.failure is not None:
                raise self.failure
            self.observe(req.target, {"kind": "message", "message_id": 12})
            return {"message_id": 12, "text": getattr(req, "text", "")}
        return invoke

    async def close(self):
        self.closed = True


SCOPE = {"network": "main", "account": "alice", "target": "probe"}


def send(op="one", text="test", **scope):
    return {**SCOPE, **scope, "operation_id": op, "text": text}


class CoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        self.core = Core(self.state, adapter=FakeSession)

    async def asyncTearDown(self):
        if self.core is not None:
            await self.core.close()
        self.temp.cleanup()

    async def test_confirm_and_exact_replay(self):
        original = await self.core.dispatch("send", send())
        self.assertTrue(original["ok"])
        self.assertEqual(original["outcome"], "confirmed")
        self.assertEqual(await self.core.dispatch("send", send()), original)
        self.assertEqual(await self.core.dispatch("operation", {**SCOPE, "operation_id": "one"}), original)
        self.assertEqual(self.core.sessions["alice"].sent, ["one"])

    async def test_same_id_different_request_rejected(self):
        await self.core.dispatch("send", send())
        changed = await self.core.dispatch("send", send(text="changed"))
        self.assertEqual(changed["error"]["kind"], "operation_identity_conflict")
        changed = await self.core.dispatch("send", send(target="other"))
        self.assertEqual(changed["error"]["kind"], "operation_identity_conflict")
        self.assertEqual(self.core.sessions["alice"].sent, ["one"])

    async def test_pending_concurrency_and_cancellation(self):
        fake = self.core.sessions["alice"]
        fake.release.clear()
        first = asyncio.create_task(self.core.dispatch("send", send()))
        await fake.entered.wait()
        duplicate = await self.core.dispatch("send", send())
        self.assertEqual(duplicate["outcome"], "pending")
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        fake.release.set()
        await asyncio.gather(*list(self.core.mutations.values()))
        saved = await self.core.dispatch("operation", {**SCOPE, "operation_id": "one"})
        self.assertEqual(saved["outcome"], "confirmed")
        self.assertEqual(fake.sent, ["one"])

    async def test_unknown_not_retried(self):
        self.core.sessions["alice"].failure = TimeoutError()
        result = await self.core.dispatch("send", send())
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(await self.core.dispatch("send", send()), result)
        self.assertEqual(self.core.sessions["alice"].sent, ["one"])

    async def test_provider_rejection_and_wait(self):
        self.core.sessions["alice"].failure = errors.FloodWaitError(request=None, capture=7)
        result = await self.core.dispatch("send", send())
        self.assertEqual(result["outcome"], "provider_rejected")
        self.assertEqual(result["error"]["retry_after"], 7)

    async def test_recover_pending_after_restart(self):
        req = Send.model_validate(send())
        scope = encode(["main", "alice", "probe"])
        await self.core.sessions["alice"].identity("probe")
        self.core.journal.begin("one", scope, digest(["send", req.model_dump()]),
                                operation_intent("send", req))
        await self.core.close()
        self.core = Core(self.state, adapter=FakeSession)
        recovered = await self.core.dispatch("send", send())
        self.assertEqual(recovered["outcome"], "outcome_unknown")
        self.assertEqual(recovered["error"]["kind"], "interrupted_operation")
        self.assertEqual(self.core.sessions["alice"].sent, [])
        self.assertEqual(self.core.sessions["alice"].identity_calls, 0)

    async def test_confirmed_persists_restart(self):
        original = await self.core.dispatch("send", send())
        await self.core.close()
        self.core = Core(self.state, adapter=FakeSession)
        self.assertEqual(await self.core.dispatch("send", send()), original)
        self.assertEqual(self.core.sessions["alice"].sent, [])
        self.assertEqual(self.core.sessions["alice"].identity_calls, 0)
        self.assertEqual(original["identity_basis"], "historical")
        self.assertEqual(original["identity"], {**SCOPE, "user_id": 101, "bot_id": 202})

    async def test_scope_and_event_isolation(self):
        wrong = await self.core.dispatch("send", send(network="test"))
        self.assertEqual(wrong["error"]["kind"], "account_network_mismatch")
        await self.core.dispatch("send", send())
        await self.core.dispatch("send", send("two", network="test", account="bob"))
        await self.core.dispatch("send", send("three", target="other"))
        first = await self.core.dispatch("events", {**SCOPE})
        second = await self.core.dispatch("events", {**SCOPE, "network": "test", "account": "bob"})
        other = await self.core.dispatch("events", {**SCOPE, "target": "other"})
        self.assertEqual([len(x["result"]) for x in (first, second, other)], [1, 1, 1])
        cursor = first["result"][0]["seq"]
        self.assertEqual((await self.core.dispatch("events", {**SCOPE, "after": cursor}))["result"], [])

    async def test_bad_request_and_unknown_target(self):
        bad = await self.core.dispatch("send", {**send(), "extraneous": True})
        self.assertEqual(bad["error"]["kind"], "invalid_request")
        unknown = await self.core.dispatch("history", {**SCOPE, "target": "missing"})
        self.assertEqual(unknown["error"]["kind"], "unknown_target")

    async def test_history_parameters(self):
        result = await self.core.dispatch("history", {**SCOPE, "limit": 8, "before_id": 10})
        self.assertEqual(result["result"], [{"text": "probe", "limit": 8, "before_id": 10}])

    async def test_owner_lock(self):
        with self.assertRaisesRegex(TelyxError, "session_owner_active"):
            Core(self.state, adapter=FakeSession)

    async def test_identity_change_detected(self):
        self.core.journal.bind_identity("scope", 10)
        with self.assertRaisesRegex(TelyxError, "identity_changed"):
            self.core.journal.bind_identity("scope", 11)

    async def test_private_permissions_and_duplicate_session(self):
        await self.core.close()
        self.core = None
        path = self.state / "config.json"
        path.chmod(0o644)
        with self.assertRaisesRegex(TelyxError, "private_state_permissions"):
            Core(self.state, adapter=FakeSession)
        path.chmod(0o600)
        data = json.loads(path.read_text())
        data["accounts"]["bob"]["session_file"] = "alice.session"
        private_write(path, data)
        with self.assertRaisesRegex(TelyxError, "duplicate_session"):
            Core(self.state, adapter=FakeSession)

    async def test_same_session_different_state_lock(self):
        with tempfile.TemporaryDirectory() as second:
            state = Path(second)
            data = json.loads((self.state / "config.json").read_text())
            entry = data["accounts"]["alice"]
            for field in ("session_file", "api_file"):
                entry[field] = str(self.state / entry[field])
            private_write(state / "config.json", {"accounts": {"other": entry}})
            with self.assertRaisesRegex(TelyxError, "session_owner_active"):
                Core(state, adapter=FakeSession)


    async def assert_evidence_rejected(self, expected):
        for method, payload in (
            ("events", SCOPE), ("operation", {**SCOPE, "operation_id": "one"}),
            ("send", send()),
        ):
            result = await self.core.dispatch(method, payload)
            self.assertFalse(result["ok"], method)
            self.assertEqual(result["error"]["kind"], expected, method)
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_reconfigured_session_and_target_require_verification(self):
        original = await self.core.dispatch("send", send())
        await self.core.close()
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        (self.state / "replacement.session").touch(mode=0o600)
        data["accounts"]["alice"]["session_file"] = "replacement.session"
        private_write(path, data)
        self.core = Core(self.state, adapter=FakeSession)
        await self.assert_evidence_rejected("identity_configuration_changed")
        # Relocating a session for the same user is permitted after live verification.
        await self.core.dispatch("identity", SCOPE)
        self.assertEqual(await self.core.dispatch("send", send()), original)
        await self.core.close()
        data["accounts"]["alice"]["targets"]["probe"]["username"] = "renamed_bot"
        private_write(path, data)
        self.core = Core(self.state, adapter=FakeSession)
        await self.assert_evidence_rejected("identity_configuration_changed")
        await self.core.dispatch("identity", SCOPE)
        self.assertEqual(await self.core.dispatch("send", send()), original)

    async def test_replaced_session_inode_detected(self):
        await self.core.dispatch("send", send())
        await self.core.close()
        path = self.state / "alice.session"
        path.rename(self.state / "old.session")
        path.touch(mode=0o600)
        self.core = Core(self.state, adapter=FakeSession)
        await self.assert_evidence_rejected("identity_configuration_changed")

    async def test_running_session_path_replacement_is_not_reused(self):
        await self.core.dispatch("send", send())
        self.core.sessions["alice"].sent.clear()
        path = self.state / "alice.session"
        path.rename(self.state / "old.session")
        path.touch(mode=0o600)
        await self.assert_evidence_rejected("identity_configuration_changed")
        new = await self.core.dispatch("send", send("new"))
        self.assertEqual(new["error"]["kind"], "identity_configuration_changed")

    async def test_changed_pins_cannot_relabel_evidence(self):
        await self.core.dispatch("send", send())
        await self.core.close()
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        alice = data["accounts"]["alice"]
        alice["user_id"] = 999
        private_write(path, data)
        self.core = Core(self.state, adapter=FakeSession)
        await self.assert_evidence_rejected("identity_verification_required")
        await self.core.close()
        del alice["user_id"]
        alice["targets"]["probe"]["bot_id"] = 999
        private_write(path, data)
        self.core = Core(self.state, adapter=FakeSession)
        await self.assert_evidence_rejected("identity_verification_required")

    async def test_detected_remote_mismatch_persists_until_verified(self):
        original = await self.core.dispatch("send", send())
        await self.core.close()
        self.core = Core(self.state, adapter=FakeSession)
        self.core.sessions["alice"].user_id = 999
        result = await self.core.dispatch("identity", SCOPE)
        self.assertEqual(result["error"]["kind"], "identity_changed")
        await self.assert_evidence_rejected("identity_verification_required")
        await self.core.close()
        self.core = Core(self.state, adapter=FakeSession)
        await self.assert_evidence_rejected("identity_verification_required")
        self.assertEqual(self.core.sessions["alice"].identity_calls, 0)
        self.assertTrue((await self.core.dispatch("identity", SCOPE))["ok"])
        self.assertEqual(await self.core.dispatch("send", send()), original)
        self.core.sessions["alice"].bot_id = 999
        self.assertEqual((await self.core.dispatch("identity", SCOPE))["error"]["kind"], "identity_changed")
        await self.assert_evidence_rejected("identity_verification_required")

    async def test_prebinding_identity_failure_invalidates_evidence(self):
        await self.core.dispatch("send", send())
        self.core.sessions["alice"].sent.clear()
        with patch.object(self.core.sessions["alice"], "identity",
                          side_effect=TelyxError("bot_username_mismatch")):
            result = await self.core.dispatch("identity", SCOPE)
            self.assertEqual(result["error"]["kind"], "bot_username_mismatch")
        await self.assert_evidence_rejected("identity_verification_required")

    async def test_interrupted_intents_recover_without_caller_payload(self):
        await self.core.sessions["alice"].identity("probe")
        scope = encode(["main", "alice", "probe"])
        payloads = {
            "send": Send.model_validate(send(text="synthetic private text")),
            "click": Click.model_validate({**SCOPE, "operation_id": "two", "message_id": 51,
                                          "row": 2, "column": 1, "callback_key": "v2:synthetic"}),
        }
        expected = {}
        for action, req in payloads.items():
            created, record = self.core.journal.begin(
                req.operation_id, scope, digest([action, req.model_dump()]), operation_intent(action, req))
            self.assertTrue(created)
            expected[req.operation_id] = record
        await self.core.close()
        self.core = Core(self.state, adapter=FakeSession)
        for op_id, record in expected.items():
            actual = await self.core.dispatch("operation", {**SCOPE, "operation_id": op_id})
            self.assertEqual(actual["outcome"], "outcome_unknown")
            self.assertEqual(actual["submitted_at"], record["submitted_at"])
            self.assertEqual(actual["intent"], record["intent"])
            self.assertEqual(actual["identity"], record["identity"])
        self.assertEqual(expected["one"]["intent"], {"action": "send",
            "text_sha256": hashlib.sha256(b"synthetic private text").hexdigest()})
        self.assertEqual(expected["two"]["intent"]["message_id"], 51)
        self.assertEqual(expected["two"]["intent"]["callback_key"], "v2:synthetic")
        self.assertEqual(self.core.sessions["alice"].identity_calls, 0)
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_finalization_failure_reconciles_without_repeating_provider(self):
        with patch.object(self.core.journal, "finish", side_effect=sqlite3.OperationalError("disk full")):
            result = await self.core.dispatch("send", send())
            self.assertEqual(result["outcome"], "outcome_unknown")
            self.assertEqual(result["error"]["kind"], "journal_write_failed")
            self.assertEqual(await self.core.dispatch("operation", {**SCOPE, "operation_id": "one"}), result)
            self.assertEqual(await self.core.dispatch("send", send()), result)
            self.assertEqual(self.core.sessions["alice"].sent, ["one"])
        self.assertEqual(await self.core.dispatch("send", send()), result)
        self.assertEqual(self.core.journal.lookup("one", encode(["main", "alice", "probe"])), result)
        self.assertEqual(self.core.sessions["alice"].sent, ["one"])
        self.assertEqual(self.core.unfinalized, {})
        await self.core.close()
        self.core = Core(self.state, adapter=FakeSession)
        self.assertEqual(await self.core.dispatch("send", send()), result)
        self.assertEqual(self.core.sessions["alice"].identity_calls, 0)

    async def test_finalization_failure_survives_restart_without_repair(self):
        with patch.object(self.core.journal, "finish", side_effect=sqlite3.OperationalError("disk full")):
            result = await self.core.dispatch("send", send())
            self.assertEqual(result["outcome"], "outcome_unknown")
            self.assertEqual(self.core.sessions["alice"].sent, ["one"])
            await self.core.close()
        self.core = Core(self.state, adapter=FakeSession)
        recovered = await self.core.dispatch("operation", {**SCOPE, "operation_id": "one"})
        self.assertEqual(recovered["outcome"], "outcome_unknown")
        self.assertEqual(recovered["error"]["kind"], "interrupted_operation")
        self.assertEqual(recovered["intent"], result["intent"])
        self.assertEqual(recovered["submitted_at"], result["submitted_at"])
        self.assertEqual(await self.core.dispatch("send", send()), recovered)
        self.assertEqual(self.core.sessions["alice"].sent, [])
        self.assertEqual(self.core.sessions["alice"].identity_calls, 0)

    async def test_finalization_error_after_commit_is_conservative(self):
        finish = self.core.journal.finish
        def committed_then_failed(op_id, value):
            finish(op_id, value)
            raise sqlite3.OperationalError("commit result lost")
        with patch.object(self.core.journal, "finish", side_effect=committed_then_failed):
            result = await self.core.dispatch("send", send())
            self.assertEqual(result["outcome"], "outcome_unknown")
            self.assertEqual(await self.core.dispatch("send", send()), result)
            self.assertNotIn("result", result)
        self.assertEqual(await self.core.dispatch("send", send()), result)
        self.assertEqual(self.core.sessions["alice"].sent, ["one"])


class LegacyJournalTests(unittest.TestCase):
    def test_migration_preserves_records_and_marks_missing_intent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "journal.sqlite3"
            db = sqlite3.connect(path)
            path.chmod(0o600)
            db.executescript("""
                CREATE TABLE identities(scope TEXT PRIMARY KEY,remote_id INTEGER NOT NULL);
                CREATE TABLE operations(id TEXT PRIMARY KEY,scope TEXT NOT NULL,fingerprint TEXT NOT NULL,
                    outcome TEXT NOT NULL,response TEXT NOT NULL,updated_at TEXT NOT NULL);
                CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT,scope TEXT NOT NULL,
                    payload TEXT NOT NULL,observed_at TEXT NOT NULL);
            """)
            scope = encode(["main", "alice", "probe"])
            db.executemany("INSERT INTO identities VALUES (?,?)", [
                (binding_scope("main", "alice", "user"), 101),
                (binding_scope("main", "alice", ("target", "probe")), 202)])
            stamp = "2026-01-01T00:00:00+00:00"
            pending = {"ok": False, "operation_id": "pending", "outcome": "pending"}
            confirmed = {"ok": True, "operation_id": "confirmed", "outcome": "confirmed",
                         "result": {"message_id": 10}}
            db.executemany("INSERT INTO operations VALUES (?,?,?,?,?,?)", [
                ("pending", scope, "p", "pending", encode(pending), stamp),
                ("confirmed", scope, "c", "confirmed", encode(confirmed), stamp)])
            payload = {"kind": "message", "message_id": 10,
                       "buttons": [[{"callback_key": "legacy-hash", "text": "Confirm"}]]}
            db.execute("INSERT INTO events(scope,payload,observed_at) VALUES (?,?,?)",
                       (scope, encode(payload), stamp))
            db.commit()
            db.close()
            for _ in range(2):
                journal = Journal(path)
                record = journal.lookup("confirmed", scope, "c")
                self.assertEqual(record["identity"], {**SCOPE, "user_id": 101, "bot_id": 202})
                self.assertEqual(record["identity_basis"], "historical")
                self.assertIsNone(record["intent"])
                self.assertIsNone(record["submitted_at"])
                self.assertEqual(record["result"], confirmed["result"])
                interrupted = journal.lookup("pending", scope, "p")
                self.assertEqual(interrupted["outcome"], "outcome_unknown")
                self.assertEqual(interrupted["submitted_at"], stamp)
                self.assertIsNone(interrupted["intent"])
                events = journal.events(scope, 0, 10)
                self.assertEqual(events[0]["identity"], record["identity"])
                button = events[0]["buttons"][0][0]
                self.assertNotIn("callback_key", button)
                self.assertEqual(button["legacy_callback_key"], "legacy-hash")
                self.assertEqual(journal.db.execute("SELECT payload FROM events").fetchone()[0], encode(payload))
                self.assertEqual(journal.db.execute("SELECT count(*) FROM operations").fetchone()[0], 2)
                journal.close()


class KeyboardTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def button(text="Confirm", data=b"yes", requires_password=False):
        return types.KeyboardInlineButton(text=text, type=types.InlineButtonTypeCallback(
            data=data, requires_password=requires_password))

    async def test_button_identity_changes_with_scope_label_position_and_data(self):
        base = ("main", 101, 202, 1, 0, 0)
        original = callback_key(*base, self.button())
        self.assertEqual(original, callback_key(*base, self.button()))
        for index, different in enumerate(("test", 102, 203, 2, 1, 1)):
            args = list(base)
            args[index] = different
            self.assertNotEqual(original, callback_key(*args, self.button()))
        for button in (self.button("Different"), self.button(data=b"no"),
                       self.button(requires_password=True)):
            self.assertNotEqual(original, callback_key(*base, button))

    async def test_cross_scope_key_cannot_prepare_remote_callback(self):
        # Real Telethon message and keyboard contract, synthetic peer/client.
        from telyx.config import Account, APIConfig, TargetConfig
        account = Account("main", APIConfig(api_id=1, api_hash="synthetic"),
                          Path("unused.session"), None, {"probe": TargetConfig(username="probe_bot")})
        session = TelegramAccount(account, MagicMock(), MagicMock(), MagicMock())
        session.user_id = 101
        bot = MagicMock(spec=types.User)
        bot.id = 202
        message = MagicMock(spec=types.Message)
        message.id, message.chat_id, message.sender_id, message.out = 12, 202, 202, False
        message.reply_markup = types.ReplyInlineMarkup(rows=[
            types.KeyboardInlineButtonRow(buttons=[self.button()])])
        message.raw_text, message.reply_to_msg_id = "Ready", 10
        message.date, message.edit_date, message.media = None, None, None
        client = AsyncMock()
        client.get_messages.return_value = message
        client.return_value = types.messages.BotCallbackAnswer(cache_time=0)
        session.resolve = AsyncMock(return_value=(client, bot))
        valid = serialize_message(message, "main", 101, 202)["buttons"][0][0]["callback_key"]
        for key in (callback_key("test", 101, 202, 12, 0, 0, self.button()),
                    callback_key("main", 102, 202, 12, 0, 0, self.button()),
                    callback_key("main", 101, 203, 12, 0, 0, self.button()), "legacy-key"):
            req = Click.model_validate({**SCOPE, "operation_id": "click", "message_id": 12,
                                        "row": 0, "column": 0, "callback_key": key})
            with self.assertRaisesRegex(TelyxError, "button_identity_changed"):
                await session.prepare("click", req)
        client.assert_not_awaited()
        client.get_input_entity.assert_not_awaited()
        req = Click.model_validate({**SCOPE, "operation_id": "valid", "message_id": 12,
                                    "row": 0, "column": 0, "callback_key": valid})
        invoke = await session.prepare("click", req)
        self.assertTrue((await invoke())["callback_acknowledged"])
        client.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
