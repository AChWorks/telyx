# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Interactive observation, diagnostic and read-side shutdown regression tests."""
import asyncio
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx2
from telethon import events, types

from telyx.config import TelyxError
from telyx.core import Core
from telyx.models import Scope, WaitArgs
from telyx.store import binding_scope, encode, now
from telyx.telegram import TelegramAccount
from fixture_core import SCOPE, config
from fixture_media import message
from fixture_scenarios import JourneySession, step


class InteractiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        self.core = Core(self.state, adapter=JourneySession)

    async def asyncTearDown(self):
        if self.core is not None:
            await self.core.close()
        self.temp.cleanup()

    async def call(self, method, **payload):
        return await self.core.dispatch(method, {**SCOPE, **payload})

    async def test_interactive_checkpoint_send_wait_click_edit(self):
        before = await self.call("checkpoint")
        self.assertTrue(before["ok"], before)
        self.assertEqual(before["result"]["cursor"], 0)
        sent = await self.call("send", operation_id="direct-send", text="test")
        reply = await self.call("wait_event", after=before["result"]["cursor"],
                                match={"kind": "message", "reply_to": sent["result"]["message_id"],
                                       "text": "ready", "outgoing": False}, timeout_seconds=1)
        self.assertTrue(reply["ok"], reply)
        button = reply["result"]["buttons"][0][0]
        clicked = await self.call("click", operation_id="direct-click",
                                  message_id=reply["result"]["message_id"], row=0, column=0,
                                  callback_key=button["callback_key"])
        self.assertTrue(clicked["ok"], clicked)
        edited = await self.call("wait_event", after=reply["result"]["seq"],
                                 match={"kind": "edit", "text": "confirmed"}, timeout_seconds=1)
        self.assertTrue(edited["ok"], edited)
        self.assertEqual(edited["result"]["message_id"], reply["result"]["message_id"])
        self.assertEqual(self.core.sessions["alice"].sent, ["direct-send", "direct-click"])
        self.assertEqual(await self.call("send", operation_id="direct-send", text="test"), sent)

    async def test_local_diagnostics_does_not_connect_or_relabel_identity(self):
        session = self.core.sessions["alice"]
        initial = await self.call("diagnostics")
        self.assertEqual(initial["result"]["association"], "unbound")
        self.assertNotIn("event_cursor", initial["result"])
        self.assertEqual(session.identity_calls, 0)
        await self.call("checkpoint")
        session.observe("probe", {"kind": "message", "message_id": 1})
        observed = await self.call("diagnostics")
        self.assertEqual(observed["result"]["basis"], "local_runtime")
        self.assertEqual(observed["result"]["association"], "historical")
        self.assertEqual(observed["result"]["event_cursor"], 1)
        self.assertEqual(session.identity_calls, 1)
        self.core.journal.invalidate(binding_scope("main", "alice", ("target", "probe")))
        invalid = await self.call("diagnostics")
        self.assertEqual(invalid["result"]["association"], "verification_required")
        self.assertEqual(invalid["result"]["association_error"]["kind"], "identity_verification_required")
        self.assertNotIn("event_cursor", invalid["result"])
        self.assertNotIn("last_observation_failure", invalid["result"]["connection"])
        self.assertEqual(session.identity_calls, 1)

    async def test_timeout_explains_nonmatching_invalid_and_late_observations(self):
        await self.call("checkpoint")
        session = self.core.sessions["alice"]
        session.observe("probe", {"kind": "other", "message_id": 1})
        key = encode(["main", "alice", "probe"])
        identity = self.core.journal.recorded_identity(key)
        with self.core.journal.db:
            self.core.journal.db.execute(
                "INSERT INTO events(scope,payload,observed_at,identity) VALUES (?,?,?,NULL)",
                (key, encode({"kind": "wanted"}), now()))
            self.core.journal.db.execute(
                "INSERT INTO events(scope,payload,observed_at,identity) VALUES (?,?,?,?)",
                (key, encode({"kind": "wanted"}), (datetime.now(timezone.utc) + timedelta(seconds=10)).isoformat(),
                 encode(identity)))
        result = await self.call("wait_event", after=0, match={"kind": "wanted"}, timeout_seconds=0)
        self.assertEqual(result["error"]["kind"], "event_timeout")
        self.assertEqual(result["error"]["stage"], "wait_event")
        info = result["result"]["diagnostics"]
        self.assertEqual(info["identity_probe"], "not_attempted")
        self.assertEqual([info[k] for k in ("scanned", "identity_mismatch", "after_deadline", "nonmatching")],
                         [3, 1, 1, 1])
        self.assertEqual(result["result"]["last_cursor"], 3)
        self.assertEqual(info["local"]["event_cursor"], 3)

    async def test_identity_probe_timeout_is_distinct_from_no_matching_event(self):
        async def blocked(target):
            await asyncio.Event().wait()
        with patch.object(self.core.sessions["alice"], "identity", side_effect=blocked):
            result = await asyncio.wait_for(self.call("wait_event", after=0, match={"kind": "wanted"},
                                                      timeout_seconds=.025), 1)
        self.assertEqual(result["result"]["diagnostics"]["identity_probe"], "identity_timeout")
        result = await self.call("wait_event", after=0, match={"kind": "wanted"}, timeout_seconds=.025)
        self.assertEqual(result["result"]["diagnostics"]["identity_probe"], "established")
        self.assertEqual(result["result"]["diagnostics"]["scanned"], 0)

    async def test_active_wait_budget_uses_monotonic_clock(self):
        stamp = now()
        base = datetime.fromisoformat(stamp).timestamp()
        wall = Mock(side_effect=[base, base - 100000, base + 100000])
        start = time.monotonic()
        with patch("telyx.observations.time", SimpleNamespace(time=wall)):
            result = await asyncio.wait_for(self.core.observations.wait(
                Scope.model_validate(SCOPE), WaitArgs(after=0, match={"kind": "none"}, timeout_seconds=.03),
                stamp=stamp), 1)
        self.assertEqual(result["error"]["kind"], "event_timeout")
        self.assertEqual(wall.call_count, 1)
        self.assertGreaterEqual(time.monotonic() - start, .025)

    async def test_wait_cancel_and_core_shutdown_do_not_hang_or_dispatch_effects(self):
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        async def blocked(target):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        session = self.core.sessions["alice"]
        with patch.object(session, "identity", side_effect=blocked):
            caller = asyncio.create_task(self.call("wait_event", after=0,
                                                   match={"kind": "wanted"}, timeout_seconds=3600))
            await entered.wait()
            caller.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await caller
            self.assertTrue(cancelled.is_set())
            self.assertFalse(self.core.observations.active)
            entered.clear()
            cancelled.clear()
            caller = asyncio.create_task(self.call("wait_event", after=0,
                                                   match={"kind": "wanted"}, timeout_seconds=3600))
            await entered.wait()
            await asyncio.wait_for(self.core.close(), 1)
            self.core = None
            self.assertTrue(cancelled.is_set())
            self.assertEqual((await caller)["error"]["kind"], "core_stopping")
        self.assertEqual(session.sent, [])

    async def test_waiting_scenario_is_interrupted_not_failed_by_shutdown(self):
        entered = asyncio.Event()
        async def blocked(target):
            entered.set()
            await asyncio.Event().wait()
        plan = {"run_id": "stop-wait", "steps": [
            step("wait", "wait_event", {"after": 0, "match": {"kind": "wanted"}, "timeout_seconds": 60}),
            step("later", "send", {"text": "must not send"})]}
        with patch.object(self.core.sessions["alice"], "identity", side_effect=blocked):
            task = asyncio.create_task(self.core.dispatch("scenario_run", plan))
            await entered.wait()
            self.core.begin_shutdown()
            result = await asyncio.wait_for(task, 1)
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["error"]["kind"], "core_stopping")
        self.assertIsNone(result["steps"][0]["response"])
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_shutdown_preserves_already_dispatched_mutation(self):
        session = self.core.sessions["alice"]
        session.release.clear()
        caller = asyncio.create_task(self.call("send", operation_id="active", text="synthetic"))
        await session.entered.wait()
        self.core.begin_shutdown()
        blocked = await self.call("send", operation_id="new", text="must not send")
        self.assertEqual(blocked["error"]["kind"], "core_stopping")
        draining = asyncio.Event()
        close_observations = self.core.observations.close

        async def mark_draining():
            await close_observations()
            draining.set()

        try:
            with patch.object(self.core.observations, "close", side_effect=mark_draining):
                shutdown = asyncio.create_task(self.core.close())
                await asyncio.wait_for(draining.wait(), 2)
                shutdown.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await shutdown
            self.assertFalse(caller.done())
            self.assertIn("active", self.core.mutations)
        finally:
            session.release.set()
        confirmed = await caller
        self.assertEqual(confirmed["outcome"], "confirmed")
        self.assertEqual(session.sent, ["active"])
        self.assertEqual(self.core.journal.lookup("active", encode(["main", "alice", "probe"])), confirmed)
        await self.core.close()
        self.core = Core(self.state, adapter=JourneySession)
        self.assertEqual(await self.call("send", operation_id="active", text="synthetic"), confirmed)
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_zero_timeout_matches_existing_evidence_without_provider_read(self):
        await self.call("checkpoint")
        session = self.core.sessions["alice"]
        session.observe("probe", {"kind": "message", "message_id": 23})
        await self.core.close()
        self.core = Core(self.state, adapter=JourneySession)
        result = await self.call("wait_event", after=0,
                                 match={"kind": "message", "message_id": 23}, timeout_seconds=0)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["message_id"], 23)
        self.assertEqual(self.core.sessions["alice"].identity_calls, 0)

    async def test_validation_and_execution_diagnostics_do_not_echo_secrets(self):
        secret = "private-unknown-field-or-value"
        invalid = await self.call("wait_event", after="wrong", match={"kind": "message"},
                                  timeout_seconds=1, **{secret: secret})
        self.assertEqual(invalid["error"]["kind"], "invalid_request")
        self.assertEqual(invalid["error"]["stage"], "validation")
        self.assertIn({"type": "int_type", "field": "after"}, invalid["error"]["issues"])
        self.assertIn({"type": "extra_forbidden"}, invalid["error"]["issues"])
        self.assertNotIn(secret, json.dumps(invalid))
        invalid = await self.call("wait_event", after=0, match={"kind": float("nan")}, timeout_seconds=1)
        self.assertEqual(invalid["error"]["kind"], "invalid_request")
        wrong = await self.call("wait_event", network="test", after=0, match={"kind": "message"}, timeout_seconds=1)
        self.assertEqual(wrong["error"]["stage"], "scope_selection")
        plan = {"run_id": "bad-plan", "steps": [
            step("first", "send", {"text": "must not send"}),
            step("second", "wait_event", {"after": -1, "match": {"kind": "message"}, "timeout_seconds": 1})]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertEqual(result["error"]["stage"], "scenario_preflight")
        self.assertEqual(result["error"]["step_index"], 1)
        self.assertEqual(result["error"]["action"], "wait_event")
        self.assertEqual(self.core.sessions["alice"].sent, [])
        with patch.object(self.core.journal, "events", side_effect=sqlite3.OperationalError(secret)):
            value = await self.call("events")
        self.assertEqual(value["error"]["kind"], "journal_unavailable")
        self.assertEqual(value["error"]["stage"], "events")
        self.assertEqual(value["error"]["error_type"], "OperationalError")
        self.assertEqual(value["error"]["origin"]["module"], "telyx.observations")
        self.assertNotIn(secret, json.dumps(value))

    async def test_scenario_new_step_timing_and_immutable_replay(self):
        plan = {"run_id": "timing", "steps": [
            step("before", "checkpoint"),
            step("check", "assert", {"actual": 1, "equals": 1})]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(result["ok"])
        for record in result["steps"]:
            self.assertIn("completed_at", record)
            self.assertGreaterEqual(record["attempt_duration_ms"], 0)
        self.assertEqual(await self.core.dispatch("scenario_run", plan), result)


class NativeObservationFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_short_credential_is_removed_before_observation_storage(self):
        # Use real native projection and journal, only synthetic data.
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            config(state)
            core = Core(state)
            try:
                account = core.sessions["alice"]
                account.bind("user", 101)
                account.bind(("target", "probe"), 202)
                account.user_id = 101
                account.targets = {"probe": types.User(id=202, bot=True)}
                token = "42:synthetic-short"
                encoded = token.replace(":", "%3A")
                ordinary = "12:34 UTC; ratio 1:2; account:main"
                native = message(mid=5, outgoing=False, text=(
                    ordinary + "; " + token + "\nUse this token to access the HTTP API:\n"
                    + token + "\nRepeated: " + encoded))
                native.reply_markup = types.ReplyInlineMarkup(rows=[
                    types.KeyboardInlineButtonRow(buttons=[
                        types.KeyboardInlineButton(text=token,
                            type=types.InlineButtonTypeCallback(data=b"synthetic"))])])
                await account._observe("message", SimpleNamespace(chat_id=202, message=native))
                rows = core.journal.db.execute("SELECT payload FROM events").fetchall()
                self.assertEqual(len(rows), 1)
                self.assertNotIn(token, encode(rows))
                self.assertNotIn(encoded, encode(rows))
                value = core.journal.events(encode(["main", "alice", "probe"]), 0, 10)[0]
                self.assertIn(ordinary, value["text"])
                self.assertEqual(value["buttons"][0][0]["text"], "[redacted bot token]")
                self.assertTrue(value["buttons"][0][0]["callback_key"].startswith("v2:"))
            finally:
                await core.close()

    async def test_failed_observation_records_bounded_safe_context_and_continues(self):
        observed = Mock(side_effect=[sqlite3.OperationalError("sensitive-details"), None])
        deleted = Mock(side_effect=TelyxError("private_state_permissions"))
        account = TelegramAccount(SimpleNamespace(network="main"), Mock(), observed, deleted, Mock())
        account.user_id = 101
        account.targets = {"one": types.User(id=202, bot=True), "two": types.User(id=202, bot=True)}
        native = message(mid=5)
        await account._observe("message", SimpleNamespace(chat_id=202, message=native))
        self.assertEqual(observed.call_count, 2)
        failure = account.local_status("one")["last_observation_failure"]
        self.assertEqual(failure["count"], 1)
        self.assertEqual(failure["event_kind"], "message")
        self.assertEqual(failure["error_type"], "OperationalError")
        self.assertNotIn("sensitive-details", encode(failure))
        self.assertIsNone(account.local_status("two")["last_observation_failure"])
        raw = types.UpdateDeleteMessages(messages=[5], pts=1, pts_count=1)
        event = events.MessageDeleted.build(raw)
        event.original_update = raw
        await account._observe_deleted(event)
        self.assertEqual(account.local_status("one")["last_observation_failure"]["count"], 2)
        self.assertEqual(account.local_status("two")["last_observation_failure"]["event_kind"], "delete_batch")
        self.assertEqual(account.local_status("two")["last_observation_failure"]["error_kind"],
                         "private_state_permissions")
        self.assertFalse(account.local_status("one")["transport_connected"])


class ObservationServiceShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_sigterm_releases_long_wait_before_draining(self):
        source = """
import asyncio,sys
from pathlib import Path
from fixture_scenarios import JourneySession
from telyx.core import Core
from telyx.local_api import api_app,run_private_http
class BlockingSession(JourneySession):
    async def identity(self,target):
        Path(sys.argv[1],"entered").touch()
        await asyncio.Event().wait()
async def main():
    state=Path(sys.argv[1])
    core=Core(state,adapter=BlockingSession)
    try:
        await run_private_http(api_app(core),state/"api.sock",lifespan="off",on_shutdown=core.begin_shutdown)
    finally:
        await core.close()
asyncio.run(main())
"""
        with tempfile.TemporaryDirectory() as path:
            state = Path(path)
            config(state)
            # The synthetic child imports only the repository-owned fixture.
            import os
            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(Path(__file__).resolve().parent)
            child = await asyncio.create_subprocess_exec(sys.executable, "-c", source, path, env=environment,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            pending = None
            try:
                async with httpx2.AsyncClient(transport=httpx2.AsyncHTTPTransport(uds=str(state/"api.sock")),
                                              timeout=None, trust_env=False) as client:
                    async with asyncio.timeout(10):
                        while True:
                            self.assertIsNone(child.returncode)
                            try:
                                await client.get("http://localhost/v1/status")
                                break
                            except (httpx2.HTTPError, OSError):
                                await asyncio.sleep(.05)
                        pending = asyncio.create_task(client.post("http://localhost/v1/wait_event", json={
                            **SCOPE, "after": 0, "match": {"kind": "wanted"}, "timeout_seconds": 3600}))
                        while not (state/"entered").exists():
                            self.assertIsNone(child.returncode)
                            await asyncio.sleep(.01)
                        child.terminate()
                        result = (await pending).json()
                        self.assertEqual(result["error"]["kind"], "core_stopping")
                        await child.wait()
                    self.assertEqual(child.returncode, 0)
                    self.assertFalse((state/"api.sock").exists())
            finally:
                if pending is not None and not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
                if child.returncode is None:
                    child.kill()
                    await child.wait()


if __name__ == "__main__":
    unittest.main()
