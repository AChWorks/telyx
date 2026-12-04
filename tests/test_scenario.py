# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from telyx.core import Core
from telyx.scenario import ScenarioRun, operation_id
from telyx.operator_scenarios import quick_bot_plan
from telyx.bot_api import contains_token
from telyx.store import encode
from test_core import config, private_write, FakeSession, SCOPE


def ref(step, *path):
    return {"$ref": step, "path": list(path)}


def step(step_id, action, args=None, scope=SCOPE):
    result = {"id": step_id, "action": action, "args": args or {}}
    if action != "assert":
        result["scope"] = scope
    return result


def journey(run_id="journey", scope=SCOPE):
    return {"run_id": run_id, "steps": [
        step("before", "checkpoint", scope=scope),
        step("send", "send", {"text": "synthetic challenge"}, scope),
        step("reply", "wait_event", {
            "after": ref("before", "result", "cursor"),
            "match": {"kind": "message", "reply_to": ref("send", "result", "message_id"),
                      "text": "ready", "outgoing": False},
            "timeout_seconds": 1,
        }, scope),
        step("click", "click", {
            "message_id": ref("reply", "result", "message_id"),
            "row": 0, "column": 0,
            "callback_key": ref("reply", "result", "buttons", 0, 0, "callback_key"),
        }, scope),
        step("edit", "wait_event", {
            "after": ref("reply", "result", "seq"),
            "match": {"kind": "edit", "message_id": ref("reply", "result", "message_id"),
                      "text": "confirmed", "buttons": []},
            "timeout_seconds": 1,
        }, scope),
        step("assert", "assert", {"actual": ref("click", "result", "callback_acknowledged"),
                                   "equals": True}),
    ]}


class JourneySession(FakeSession):
    def __init__(self, account, bind, observe, deleted, invalidate):
        super().__init__(account, bind, observe, deleted, invalidate)
        self.user_id = 101 if account.network == "main" else 102
        self.bot_id = 202 if account.network == "main" else 203

    async def prepare(self, action, req, *, authorize=lambda: None):
        await self.identity(req.target)

        async def invoke():
            self.sent.append(req.operation_id)
            self.entered.set()
            await self.release.wait()
            if self.failure is not None:
                raise self.failure
            if action == "send":
                self.observe(req.target, {"kind": "message", "message_id": 21,
                    "reply_to": 20, "text": "ready", "outgoing": False,
                    "buttons": [[{"callback_key": "v2:synthetic", "text": "Confirm"}]]})
                return {"message_id": 20, "text": req.text}
            self.observe(req.target, {"kind": "edit", "message_id": req.message_id,
                "text": "confirmed", "buttons": [], "outgoing": False})
            return {"message_id": req.message_id, "callback_acknowledged": True}
        return invoke


class ScenarioTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        self.core = Core(self.state, adapter=JourneySession)

    async def asyncTearDown(self):
        if self.core is not None:
            # Release any synthetic effect before graceful shutdown.
            for session in self.core.sessions.values():
                session.release.set()
            await self.core.close()
        self.temp.cleanup()

    async def restart(self):
        await self.core.close()
        self.core = Core(self.state, adapter=JourneySession)

    async def run_plan(self, plan):
        return await self.core.dispatch("scenario_run", plan)

    async def test_quick_bot_plan_executes_and_recovers_on_the_same_runner(self):
        plan = {"run_id": "quick-bot", **quick_bot_plan(
            SCOPE, "synthetic challenge", "ready", 1, reply=True,
            button=(0, 0, "Confirm"))}
        result = await self.run_plan(plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(len(self.effects()), 1)
        replay = await self.run_plan(plan)
        self.assertEqual(replay, result)
        self.assertEqual(len(self.effects()), 1)
        wrong_button = {"run_id": "quick-wrong", **quick_bot_plan(
            SCOPE, "synthetic challenge", "ready", 0, reply=True,
            button=(0, 0, "Missing"))}
        failed = await self.run_plan(wrong_button)
        self.assertFalse(failed["ok"], failed)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(len(self.effects()), 2)

    async def status(self, run_id):
        return await self.core.dispatch("scenario_status", {"run_id": run_id})

    def effects(self, alias="alice"):
        return self.core.sessions[alias].sent

    async def test_full_journey_cursor_refs_assert_and_terminal_replay(self):
        fake = self.core.sessions["alice"]
        await fake.identity("probe")
        fake.observe("probe", {"kind": "message", "message_id": 999,
            "reply_to": 20, "text": "ready", "outgoing": False, "buttons": []})
        plan = journey()
        result = await self.run_plan(plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(len(result["steps"]), 6)
        self.assertEqual(result["steps"][2]["response"]["result"]["message_id"], 21)
        self.assertEqual(result["steps"][4]["response"]["result"]["buttons"], [])
        self.assertEqual(result["steps"][1]["identity"], {**SCOPE, "user_id": 101, "bot_id": 202})
        self.assertEqual(result["steps"][1]["identity_basis"], "historical")
        self.assertEqual(self.effects(), [operation_id("journey", "send"), operation_id("journey", "click")])
        self.assertEqual(await self.status("journey"), result)
        self.assertEqual(await self.run_plan(plan), result)
        await self.restart()
        self.assertEqual(await self.run_plan(plan), result)
        self.assertEqual(await self.status("journey"), result)
        self.assertEqual(self.effects(), [])
        self.assertEqual(self.core.sessions["alice"].identity_calls, 0)

    async def test_explicit_multiple_scopes(self):
        second = {"network": "test", "account": "bob", "target": "other"}
        plan = {"run_id": "multi", "steps": [
            step("one", "send", {"text": "main"}, SCOPE),
            step("two", "send", {"text": "test"}, second),
            step("assert", "assert", {"actual": ref("two", "identity", "network"),
                                       "equals": "test"}),
        ]}
        result = await self.run_plan(plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][0]["identity"]["user_id"], 101)
        self.assertEqual(result["steps"][1]["identity"]["user_id"], 102)
        self.assertEqual(self.effects(), [operation_id("multi", "one")])
        self.assertEqual(self.effects("bob"), [operation_id("multi", "two")])

    async def test_preflight_errors_do_not_execute_earlier_steps(self):
        valid_send = step("send", "send", {"text": "first"})
        invalid = [
            [valid_send, step("send", "identity")],
            [valid_send, step("bad", "assert", {"actual": ref("later", "result"), "equals": 1})],
            [valid_send, step("bad", "send", {"text": "x", "operation_id": "override"})],
            [valid_send, step("bad", "send", {"text": 123})],
            [valid_send, step("bad", "click", {"message_id": ref("send", "result", "message_id"),
                                               "row": -1, "column": 0, "callback_key": "v2:x"})],
            [valid_send, step("bad", "identity", scope={**SCOPE, "network": "test"})],
            [valid_send, step("bad", "wait_event", {"after": 0, "match": {}, "timeout_seconds": 1})],
            [valid_send, step("bad", "wait_event", {"after": 0, "match": {"kind": "edit"}, "timeout_seconds": -1})],
        ]
        for n, steps in enumerate(invalid):
            result = await self.run_plan({"run_id": str(n), "steps": steps})
            self.assertFalse(result["ok"], result)
            self.assertEqual(self.effects(), [])
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM operations").fetchone()[0], 0)

    async def test_invalid_nested_reference_shapes_are_preflight_only(self):
        first = step("send", "send", {"text": "first"})
        dynamic = ref("send", "result", "text")
        invalid = [
            step("bad", "send", {"text": [dynamic]}),
            step("bad", "send", {"text": {"nested": dynamic}}),
            step("bad", "history", {"limit": [dynamic]}),
            step("bad", "download_media", {"message_id": {"nested": dynamic}}),
            step("bad", "click", {"message_id": 21, "row": {"nested": dynamic},
                                  "column": 0, "callback_key": "v2:x"}),
            step("bad", "send_media", {"filename": "test", "content_base64": [dynamic]}),
            step("bad", "wait_event", {"after": 0, "match": [dynamic], "timeout_seconds": 1}),
            step("bad", "wait_event", {"after": 0, "match": {"kind": "message"},
                                        "timeout_seconds": [dynamic]}),
        ]
        for index, bad in enumerate(invalid):
            with self.subTest(index=index):
                result = await self.run_plan({"run_id": "invalid-shape-" + str(index),
                                              "steps": [first, bad]})
                self.assertEqual(result.get("error", {}).get("stage"),
                                 "scenario_preflight", result)
                self.assertEqual(result["error"]["step_index"], 1)
                self.assertEqual(self.effects(), [])
                for table in ("scenario_runs", "operations"):
                    self.assertEqual(self.core.journal.db.execute(
                        "SELECT count(*) FROM " + table).fetchone()[0], 0)

    async def test_old_failed_shape_run_remains_historical_evidence(self):
        payload = {"run_id": "old-invalid", "steps": [
            step("send", "send", {"text": "first"}),
            step("bad", "send", {"text": [ref("send", "result", "text")]}),
        ]}
        # The older preflight skipped a field with a nested reference.
        with patch("telyx.scenario.validate_literals"):
            old = await self.run_plan(payload)
        self.assertEqual(old["status"], "failed", old)
        self.assertEqual(self.effects(), [operation_id("old-invalid", "send")])
        await self.restart()
        self.assertEqual(await self.status("old-invalid"), old)
        self.assertEqual(await self.run_plan(payload), old)
        self.assertEqual(self.effects(), [])
        self.core.journal.invalidate(encode(["main", "alice", "user"]))
        self.assertEqual((await self.run_plan(payload))["error"]["kind"],
                         "identity_verification_required")
        self.assertEqual((await self.status("old-invalid"))["error"]["kind"],
                         "identity_verification_required")

    async def test_changed_plan_and_missing_run(self):
        plan = {"run_id": "once", "steps": [step("send", "send", {"text": "a"})]}
        result = await self.run_plan(plan)
        self.assertTrue(result["ok"], result)
        conflict = await self.run_plan({"run_id": "once", "steps": [step("send", "send", {"text": "b"})]})
        self.assertEqual(conflict["error"]["kind"], "scenario_identity_conflict")
        self.assertEqual((await self.status("missing"))["error"]["kind"], "unknown_scenario")
        self.assertEqual(self.effects(), [operation_id("once", "send")])

    async def test_assertion_failure_stops_later_effects(self):
        plan = {"run_id": "failed", "steps": [
            step("one", "send", {"text": "first"}),
            step("assert", "assert", {"actual": True, "equals": 1}),
            step("later", "send", {"text": "not sent"}),
        ]}
        result = await self.run_plan(plan)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"][-1]["response"]["error"]["kind"], "assertion_failed")
        self.assertEqual(self.effects(), [operation_id("failed", "one")])
        self.assertEqual(await self.run_plan(plan), result)
        await self.restart()
        self.assertEqual(await self.run_plan(plan), result)
        self.assertEqual(self.effects(), [])

    async def test_unresolved_reference_is_a_step_failure(self):
        plan = {"run_id": "badref", "steps": [
            step("one", "identity"),
            step("bad", "send", {"text": ref("one", "result", "missing")}),
        ]}
        result = await self.run_plan(plan)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"][-1]["response"]["error"]["kind"], "scenario_reference_missing")
        self.assertEqual(self.effects(), [])

    async def test_wait_timeout_does_not_execute_later_mutation(self):
        plan = {"run_id": "timeout", "steps": [
            step("wait", "wait_event", {"after": 0, "match": {"kind": "never"}, "timeout_seconds": 0}),
            step("later", "send", {"text": "never"}),
        ]}
        result = await self.run_plan(plan)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"][0]["response"]["error"]["kind"], "event_timeout")
        self.assertEqual(self.effects(), [])

    async def test_wait_budget_also_bounds_live_identity_verification(self):
        async def unavailable(target):
            await asyncio.Event().wait()
        plan = {"run_id": "slow-connect", "steps": [
            step("wait", "wait_event", {"after": 0, "match": {"kind": "never"}, "timeout_seconds": 0.05}),
        ]}
        with patch.object(self.core.sessions["alice"], "identity", side_effect=unavailable):
            result = await asyncio.wait_for(self.run_plan(plan), timeout=1)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"][0]["response"]["error"]["kind"], "event_timeout")

    async def test_wait_paginates_without_truncation_and_excludes_unbound_events(self):
        fake = self.core.sessions["alice"]
        await fake.identity("probe")
        from telyx.store import encode, now
        with self.core.journal.db:
            self.core.journal.db.execute("INSERT INTO events(scope,payload,observed_at,identity) VALUES (?,?,?,NULL)",
                                         (encode(["main", "alice", "probe"]), encode({"kind": "wanted", "message_id": -1}), now()))
        for n in range(205):
            fake.observe("probe", {"kind": "wanted" if n == 204 else "other", "message_id": n})
        result = await self.run_plan({"run_id": "pages", "steps": [
            step("wait", "wait_event", {"after": 0, "match": {"kind": "wanted"}, "timeout_seconds": 1}),
        ]})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][0]["response"]["result"]["message_id"], 204)
        self.assertEqual(self.effects(), [])

    async def test_concurrent_same_run_returns_progress_and_one_effect(self):
        fake = self.core.sessions["alice"]
        fake.release.clear()
        plan = {"run_id": "concurrent", "steps": [step("send", "send", {"text": "one"})]}
        first = asyncio.create_task(self.run_plan(plan))
        await fake.entered.wait()
        current = await self.run_plan(plan)
        self.assertEqual(current["status"], "running")
        self.assertEqual(current["steps"][0]["operation_id"], operation_id("concurrent", "send"))
        self.assertIsNone(current["steps"][0]["response"])
        self.assertEqual(await self.status("concurrent"), current)
        fake.release.set()
        result = await first
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.effects(), [operation_id("concurrent", "send")])

    async def test_caller_cancellation_does_not_cancel_run(self):
        fake = self.core.sessions["alice"]
        fake.release.clear()
        plan = {"run_id": "caller", "steps": [step("send", "send", {"text": "one"})]}
        caller = asyncio.create_task(self.run_plan(plan))
        await fake.entered.wait()
        caller.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await caller
        fake.release.set()
        await asyncio.gather(*list(self.core.scenarios.tasks.values()))
        self.assertTrue((await self.status("caller"))["ok"])
        self.assertEqual(self.effects(), [operation_id("caller", "send")])

    async def test_interruption_after_remote_dispatch_resumes_from_same_id(self):
        fake = self.core.sessions["alice"]
        fake.release.clear()
        plan = {"run_id": "interruption", "steps": [
            step("checkpoint", "checkpoint"),
            step("send", "send", {"text": "one"}),
            step("assert", "assert", {"actual": ref("send", "result", "message_id"), "equals": 20}),
        ]}
        caller = asyncio.create_task(self.run_plan(plan))
        await fake.entered.wait()
        await self.core.scenarios.close()
        with self.assertRaises(asyncio.CancelledError):
            await caller
        interrupted = await self.status("interruption")
        self.assertEqual(interrupted["status"], "interrupted")
        original_cursor = interrupted["steps"][0]["response"]
        original_stamp = interrupted["steps"][1]["started_at"]
        fake.release.set()
        await asyncio.gather(*list(self.core.mutations.values()))
        self.assertEqual(self.effects(), [operation_id("interruption", "send")])
        await self.restart()
        resumed = await self.run_plan(plan)
        self.assertTrue(resumed["ok"], resumed)
        self.assertEqual(resumed["steps"][0]["response"], original_cursor)
        self.assertEqual(resumed["steps"][1]["started_at"], original_stamp)
        self.assertEqual(self.effects(), [])
        self.assertEqual(self.core.sessions["alice"].identity_calls, 0)

    async def test_step_result_write_failure_never_repeats_effect(self):
        plan = {"run_id": "write", "steps": [step("send", "send", {"text": "one"})]}
        with patch.object(self.core.scenarios.store, "finish_step", side_effect=OSError("synthetic write failure")):
            result = await self.run_plan(plan)
            self.assertEqual(result["status"], "interrupted")
            self.assertEqual(result["error"]["kind"], "scenario_execution_interrupted")
            self.assertIsNone(result["steps"][0]["response"])
            self.assertEqual(self.effects(), [operation_id("write", "send")])
        await self.restart()
        resumed = await self.run_plan(plan)
        self.assertTrue(resumed["ok"], resumed)
        self.assertEqual(self.effects(), [])
        self.assertEqual(resumed["steps"][0]["started_at"], result["steps"][0]["started_at"])

    async def test_unknown_mutation_stops_without_replay(self):
        self.core.sessions["alice"].failure = TimeoutError()
        plan = {"run_id": "unknown", "steps": [
            step("send", "send", {"text": "one"}),
            step("later", "send", {"text": "not sent"}),
        ]}
        result = await self.run_plan(plan)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"][0]["response"]["outcome"], "outcome_unknown")
        self.assertEqual(self.effects(), [operation_id("unknown", "send")])
        await self.restart()
        self.assertEqual(await self.run_plan(plan), result)
        self.assertEqual(self.effects(), [])

    async def test_old_wait_deadline_is_retained_on_resume(self):
        # A synthetic interrupted wait started earlier than its observation budget.
        from telyx.scenario import ScenarioRun
        plan = {"run_id": "deadline", "steps": [
            step("wait", "wait_event", {"after": 0, "match": {"kind": "late"}, "timeout_seconds": 1}),
        ]}
        model = ScenarioRun.model_validate(plan)
        store = self.core.scenarios.store
        store.reserve(model)
        store.running(model.run_id)
        store.start_step(model.run_id, 0, model.steps[0])
        stamp = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        with self.core.journal.db:
            self.core.journal.db.execute("UPDATE scenario_steps SET started_at=? WHERE run_id=?", (stamp, model.run_id))
        fake = self.core.sessions["alice"]
        await fake.identity("probe")
        fake.observe("probe", {"kind": "late", "message_id": 44})
        await self.restart()
        result = await self.run_plan(plan)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"][0]["started_at"], stamp)
        self.assertEqual(result["steps"][0]["response"]["error"]["kind"], "event_timeout")
        self.assertEqual(self.effects(), [])
        self.assertEqual(self.core.sessions["alice"].identity_calls, 0)

    async def seed_legacy_records(self, plan, responses, terminal_status="passed"):
        """Simulate an earlier v1 journal, before the token-safe projection."""
        model = ScenarioRun.model_validate(plan)
        store = self.core.scenarios.store
        await self.core.sessions["alice"].identity("probe")
        store.reserve(model)
        store.running(model.run_id)
        for index, response in enumerate(responses):
            entry = model.steps[index]
            stamp = store.start_step(model.run_id, index, entry)
            scope = entry.scope.model_dump() if entry.scope else None
            identity = {**scope, "user_id": 101, "bot_id": 202} if scope else None
            record = {"id": entry.id, "action": entry.action, "scope": scope,
                      "started_at": stamp, "identity": identity,
                      "identity_basis": "historical" if identity else "unavailable",
                      "response": response}
            store.finish_step(model.run_id, index, record,
                              terminal_status if index == len(responses) - 1 else "running")
        return store.rows(model.run_id)

    async def test_legacy_terminal_scenario_projection_preserves_original_rows(self):
        token = "123456789:" + "x" * 35
        second = "987654321:" + "y" * 35
        encoded = second.replace(":", "%3A")
        placeholder = "[redacted bot token]"
        plan = {"run_id": "legacy-terminal", "steps": [
            step("history", "history"),
            step("wait", "wait_event", {"after": 0, "match": {"kind": "message"}, "timeout_seconds": 1}),
            step("send", "send", {"text": "ordinary"}),
            step("click", "click", {"message_id": 21, "row": 0, "column": 0, "callback_key": "v2:synthetic"}),
            step("assert", "assert", {"actual": 1, "equals": 1}),
        ]}
        responses = [
            {"ok": True, "result": [{"message_id": 21, "text": "credential: " + token,
                "buttons": [[{"text": "Confirm " + second, "callback_key": "v2:synthetic"}]]}]},
            {"ok": True, "result": {"kind": "message", "seq": 1, "text": token}},
            {"ok": True, "outcome": "confirmed", "result": {"message_id": 20, "text": second}},
            {"ok": True, "outcome": "confirmed", "result": {"message_id": 21,
                "message": "https://api.telegram.org/bot" + encoded + "/getMe",
                "callback_acknowledged": True}},
            {"ok": True, "result": {
                "actual": {placeholder: "ordinary value", token: {"value": second},
                           second: "second distinct entry"},
                "expected": {"nested": [token, {"callback_key": "v2:synthetic"}]}}},
        ]
        before = await self.seed_legacy_records(plan, responses)
        status = await self.status(plan["run_id"])
        self.assertTrue(status["ok"], status)
        self.assertFalse(contains_token(status))
        self.assertEqual(status["steps"][0]["response"]["result"][0]["text"], "credential: " + placeholder)
        self.assertEqual(status["steps"][0]["response"]["result"][0]["buttons"][0][0],
                         {"text": "Confirm " + placeholder, "callback_key": "v2:synthetic"})
        self.assertEqual(status["steps"][3]["response"]["result"]["callback_acknowledged"], True)
        actual = status["steps"][4]["response"]["result"]["actual"]
        self.assertEqual(actual[placeholder], "ordinary value")
        self.assertEqual(len(actual), 3)
        self.assertIn("second distinct entry", actual.values())
        self.assertEqual(await self.run_plan(plan), status)
        self.assertEqual(self.core.scenarios.store.rows(plan["run_id"]), before)
        await self.restart()
        self.assertEqual(await self.run_plan(plan), status)
        self.assertEqual(await self.status(plan["run_id"]), status)
        self.assertEqual(self.core.scenarios.store.rows(plan["run_id"]), before)
        self.assertEqual(self.effects(), [])

    async def test_legacy_interrupted_sensitive_reference_stops_without_effect(self):
        token = "123456789:" + "x" * 35
        plan = {"run_id": "legacy-sensitive-ref", "steps": [
            step("history", "history"),
            step("send", "send", {"text": ref("history", "result", 0, "text")}),
        ]}
        before = await self.seed_legacy_records(plan, [
            {"ok": True, "result": [{"message_id": 21, "text": token}]},
        ], "interrupted")
        await self.restart()
        result = await self.run_plan(plan)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"][1]["response"]["error"]["kind"], "scenario_sensitive_reference")
        self.assertFalse(contains_token(result))
        self.assertEqual(self.effects(), [])
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM operations").fetchone()[0], 0)
        self.assertEqual(self.core.scenarios.store.rows(plan["run_id"])[0], before[0])
        self.assertEqual(await self.run_plan(plan), result)

    async def test_legacy_sensitive_assertion_reference_is_not_compared_as_placeholder(self):
        token = "123456789:" + "x" * 35
        other = "987654321:" + "y" * 35
        plan = {"run_id": "legacy-assert-ref", "steps": [
            step("before", "assert", {"actual": 1, "equals": 1}),
            step("compare", "assert", {"actual": ref("before", "result", "actual"),
                                        "equals": ref("before", "result", "expected")}),
        ]}
        before = await self.seed_legacy_records(plan, [
            {"ok": True, "result": {"actual": token, "expected": other}},
        ], "interrupted")
        await self.restart()
        result = await self.run_plan(plan)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"][1]["response"]["error"]["kind"], "scenario_sensitive_reference")
        self.assertFalse(contains_token(result))
        self.assertEqual(self.core.scenarios.store.rows(plan["run_id"])[0], before[0])

    async def test_legacy_recovery_allows_nonsensitive_reference_and_callback(self):
        token = "123456789:" + "x" * 35
        plan = {"run_id": "legacy-safe-ref", "steps": [
            step("history", "history"),
            step("click", "click", {"message_id": ref("history", "result", 0, "message_id"),
                                   "row": 0, "column": 0,
                                   "callback_key": ref("history", "result", 0, "buttons", 0, 0, "callback_key")}),
        ]}
        before = await self.seed_legacy_records(plan, [
            {"ok": True, "result": [{"message_id": 21, "text": token,
                "buttons": [[{"text": "Confirm", "callback_key": "v2:synthetic"}]]}]},
        ], "interrupted")
        await self.restart()
        result = await self.run_plan(plan)
        self.assertTrue(result["ok"], result)
        self.assertFalse(contains_token(result))
        self.assertEqual(self.effects(), [operation_id(plan["run_id"], "click")])
        self.assertEqual(self.core.scenarios.store.rows(plan["run_id"])[0], before[0])
        await self.restart()
        self.assertEqual(await self.run_plan(plan), result)
        self.assertEqual(self.effects(), [])

    async def test_historical_scenario_status_checks_reconfigured_identity(self):
        plan = {"run_id": "old", "steps": [step("send", "send", {"text": "one"})]}
        self.assertTrue((await self.run_plan(plan))["ok"])
        await self.core.close()
        self.core = None
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        data["accounts"]["alice"]["targets"]["probe"]["bot_id"] = 999
        private_write(path, data)
        self.core = Core(self.state, adapter=JourneySession)
        for result in (await self.status("old"), await self.run_plan(plan)):
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"]["kind"], "identity_verification_required")
            self.assertNotIn("steps", result)
        self.assertEqual(self.effects(), [])
        self.assertEqual(self.core.sessions["alice"].identity_calls, 0)
