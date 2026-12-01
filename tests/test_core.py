import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

from telethon import errors, types

from telyx.config import TelyxError
from telyx.core import Core
from telyx.store import digest, encode
from telyx.telegram import callback_key
from telyx.models import Send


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
    def __init__(self, account, bind, observe):
        self.account = account
        self.bind, self.observe = bind, observe
        self.sent = []
        self.release = asyncio.Event()
        self.release.set()
        self.entered = asyncio.Event()
        self.failure = None
        self.closed = False

    async def identity(self, target):
        self.bind("user", 101)
        self.bind(("target", target), 202)
        return {"user_id": 101, "bot_id": 202}

    async def history(self, target, limit, before_id):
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
        await asyncio.gather(*list(self.core.mutations))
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
        self.core.journal.begin("one", scope, digest(["send", req.model_dump()]))
        await self.core.close()
        self.core = Core(self.state, adapter=FakeSession)
        recovered = await self.core.dispatch("send", send())
        self.assertEqual(recovered["outcome"], "outcome_unknown")
        self.assertEqual(recovered["error"]["kind"], "interrupted_operation")
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_confirmed_persists_restart(self):
        original = await self.core.dispatch("send", send())
        await self.core.close()
        self.core = Core(self.state, adapter=FakeSession)
        self.assertEqual(await self.core.dispatch("send", send()), original)
        self.assertEqual(self.core.sessions["alice"].sent, [])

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


class KeyboardTests(unittest.TestCase):
    def test_button_identity_changes_with_label_position_and_data(self):
        def button(text, data):
            return types.KeyboardInlineButton(text=text, type=types.InlineButtonTypeCallback(data=data))
        original = callback_key(1, 0, 0, button("Confirm", b"yes"))
        self.assertEqual(original, callback_key(1, 0, 0, button("Confirm", b"yes")))
        for value in (callback_key(2, 0, 0, button("Confirm", b"yes")),
                      callback_key(1, 1, 0, button("Confirm", b"yes")),
                      callback_key(1, 0, 1, button("Confirm", b"yes")),
                      callback_key(1, 0, 0, button("Different", b"yes")),
                      callback_key(1, 0, 0, button("Confirm", b"no"))):
            self.assertNotEqual(original, value)


if __name__ == "__main__":
    unittest.main()
