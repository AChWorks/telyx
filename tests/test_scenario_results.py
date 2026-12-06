# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
from copy import deepcopy
import json
import tempfile
import unittest
from pathlib import Path

from telyx.core import Core
from telyx.local_api import ResponseMismatch, verify_response
from telyx.scenario import ScenarioRun, ScenarioRunRequest, operation_id, plan_fingerprint
from telyx.surface import PUBLIC_METHODS, method_schema
from telyx.store import binding_scope
from fixture_core import config, SCOPE
from fixture_scenarios import JourneySession, step


SUMMARY = {"mode": "summary"}


def selected(*ids):
    return {"mode": "selected", "step_ids": list(ids)}


def assertion(name, actual, expected, **extra):
    return {"id": name, "action": "assert", "args": {
        "actual": actual, "equals": expected}, **extra}


def fixture(name, value):
    return {"id": name, "action": "fixture", "args": {"value": value}}


class ScenarioResultTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        self.core = Core(self.state, adapter=JourneySession)

    async def asyncTearDown(self):
        for session in self.core.sessions.values():
            session.release.set()
        await self.core.close()
        self.temp.cleanup()

    async def dispatch(self, method, payload, view=None):
        args = payload if view is None else {**payload, "result_view": view}
        result = await self.core.dispatch(method, args)
        verify_response(method, args, 200, result)
        return result

    def journal_snapshot(self):
        return {table: self.core.journal.db.execute(
            f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in (
                "scenario_runs", "scenario_steps", "scenario_hook_bindings", "operations")}

    async def test_views_are_response_only_and_replay_exactly(self):
        plan = {"run_id": "view-replay", "steps": [
            fixture("large", "synthetic" * 400),
            step("send", "send", {"text": "fixture"}),
            assertion("negative", 1, 2, expect_error={"kind": "assertion_failed"}),
            assertion("skipped", 1, 2, when={"actual": False, "equals": True}),
            assertion("bad", 1, 3, parallel_group="both"),
            assertion("unexpected", 1, 1, expect_error={"kind": "assertion_failed"},
                      parallel_group="both"),
            assertion("later", 1, 1),
        ]}
        args = {"run_id": plan["run_id"]}
        original_plan = ScenarioRun.model_validate(deepcopy(plan))
        public_request = ScenarioRunRequest.model_validate({**deepcopy(plan), "result_view": SUMMARY})
        self.assertEqual(public_request.execution_plan().model_dump(), original_plan.model_dump())
        self.assertEqual(plan_fingerprint(public_request.execution_plan()), plan_fingerprint(original_plan))
        self.assertNotIn("result_view", method_schema(PUBLIC_METHODS["scenario_cancel"])["properties"])
        for method in ("scenario_run", "scenario_status", "scenario_matrix_run"):
            self.assertIn("result_view", method_schema(PUBLIC_METHODS[method])["properties"])
        summary = await self.dispatch("scenario_run", plan, SUMMARY)
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(summary["step_counts"], {"passed": 3, "failed": 2, "skipped": 2, "unfinished": 0})
        self.assertEqual([x["id"] for x in summary["diagnostics"]], ["bad", "unexpected"])
        self.assertFalse(summary["diagnostics"][1]["expectation"]["matched"])
        self.assertNotIn("error", summary["diagnostics"][1])
        self.assertNotIn("synthetic" * 20, json.dumps(summary))
        self.assertNotIn("steps", summary)
        full = await self.dispatch("scenario_status", args)
        self.assertEqual(await self.dispatch("scenario_run", plan), full)
        self.assertEqual(await self.dispatch("scenario_status", args, {"mode": "full"}), full)
        self.assertEqual(await self.dispatch("scenario_status", args, SUMMARY), summary)
        stored = self.journal_snapshot()
        ids = selected("unexpected", "absent", "send", "negative", "send")
        result = await self.dispatch("scenario_run", plan, ids)
        self.assertEqual(result, await self.dispatch("scenario_status", args, ids))
        by_id = {item["id"]: item for item in full["steps"]}
        self.assertEqual(result["selected_steps"], [
            {"step_id": i, "availability": "retained" if i in by_id else "not_recorded",
             "record": by_id.get(i)} for i in ids["step_ids"]])
        self.assertEqual({k: v for k, v in result.items() if k not in ("result_view", "selected_steps")},
                         {k: v for k, v in summary.items() if k != "result_view"})
        self.assertEqual(self.journal_snapshot(), stored)
        self.assertEqual(self.core.sessions["alice"].sent, [operation_id(plan["run_id"], "send")])
        await self.core.close()
        self.core = Core(self.state, adapter=JourneySession)
        self.assertEqual(await self.dispatch("scenario_run", plan, ids), result)
        self.assertEqual(await self.dispatch("scenario_status", args), full)
        self.assertEqual(self.journal_snapshot(), stored)
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_invalid_view_and_unknown_run_have_no_effect(self):
        plan = {"run_id": "invalid-view", "steps": [step("one", "send", {"text": "never"})]}
        for view in ({"mode": "selected"}, {"mode": "summary", "step_ids": ["one"]},
                     {"mode": "full", "step_ids": ["one"]}, {"mode": "bad"},
                     {"mode": "selected", "step_ids": [""]}, {"mode": "selected", "step_ids": [1]},
                     {"mode": "summary", "other": True}):
            with self.subTest(view=view):
                response = await self.dispatch("scenario_run", plan, view)
                self.assertEqual(response["error"]["kind"], "invalid_request")
                self.assertEqual(self.core.sessions["alice"].sent, [])
                self.assertIsNone(self.core.scenarios.store.run(plan["run_id"]))
        for view in (None, SUMMARY, selected("one")):
            response = await self.dispatch("scenario_status", {"run_id": "missing"}, view)
            self.assertEqual(response["error"]["kind"], "unknown_scenario")
            self.assertNotIn("selected_steps", response)

    async def test_running_and_cancelled_keep_exact_unfinished_id(self):
        plan = {"run_id": "running-view", "steps": [
            step("send", "send", {"text": "fixture"}),
            assertion("later", 1, 1)]}
        args = {"run_id": plan["run_id"]}
        session = self.core.sessions["alice"]
        session.release.clear()
        task = asyncio.create_task(self.dispatch("scenario_run", plan, SUMMARY))
        try:
            await asyncio.wait_for(session.entered.wait(), 2)
            view = await self.dispatch("scenario_status", args, selected("send", "later"))
            self.assertEqual(view["status"], "running")
            self.assertEqual(view["step_counts"]["unfinished"], 1)
            self.assertEqual(view["diagnostics"][0]["operation_id"], operation_id(plan["run_id"], "send"))
            self.assertEqual(view["diagnostics"][0]["state"], "unfinished")
            self.assertNotIn("outcome", view["diagnostics"][0])
            broken = deepcopy(view)
            broken["diagnostics"][0]["operation_id"] = operation_id("different-run", "send")
            with self.assertRaises(ResponseMismatch):
                verify_response("scenario_status", {**args, "result_view": selected("send", "later")}, 200, broken)
            # Missing IDs are as invalid as wrong IDs. A selected record
            # and its diagnostic cannot jointly discard the recovery locator.
            summary = await self.dispatch("scenario_status", args, SUMMARY)
            del summary["diagnostics"][0]["operation_id"]
            with self.assertRaisesRegex(ResponseMismatch, "scenario_result_diagnostics_mismatch"):
                verify_response("scenario_status", {**args, "result_view": SUMMARY}, 200, summary)
            for omit_diagnostic in (False, True):
                broken = deepcopy(view)
                del broken["selected_steps"][0]["record"]["operation_id"]
                if omit_diagnostic:
                    del broken["diagnostics"][0]["operation_id"]
                with self.assertRaisesRegex(ResponseMismatch, "scenario_result_.*_mismatch"):
                    verify_response("scenario_status", {**args, "result_view": selected("send", "later")}, 200, broken)
            self.assertIsNone(view["selected_steps"][0]["record"]["response"])
            self.assertEqual(view["selected_steps"][1]["availability"], "not_recorded")
            self.assertTrue((await self.core.dispatch("scenario_cancel", args))["ok"])
            progress = await self.dispatch("scenario_run", plan, SUMMARY)
            self.assertTrue(progress["cancel_requested"])
            self.assertEqual(progress["status"], "running")
        finally:
            session.release.set()
            final = await asyncio.wait_for(task, 3)
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(final["step_counts"], {"passed": 1, "failed": 0, "skipped": 0, "unfinished": 0})
        self.assertTrue(final["cancel_requested"])
        self.assertEqual(await self.dispatch("scenario_run", plan, SUMMARY), final)

    async def test_redacted_durable_locator_format_and_original_selection(self):
        # Synthetic token-shaped ID, never a real credential. Exercise the
        # actual retained running step and its terminal uncertain result.
        original = "12345:" + "x" * 28
        run_id = "redacted-durable-locator"
        plan = {"run_id": run_id, "steps": [step(original, "send", {"text": "fixture"})]}
        locator = operation_id(run_id, original)
        args = {"run_id": run_id}
        view = selected(original, original)
        session = self.core.sessions["alice"]
        session.release.clear()
        task = asyncio.create_task(self.dispatch("scenario_run", plan, SUMMARY))

        async def check_evidence(state):
            summary = await self.dispatch("scenario_status", args, SUMMARY)
            exact = await self.dispatch("scenario_status", args, view)
            full = await self.dispatch("scenario_status", args)
            self.assertEqual(summary["diagnostics"][0]["state"], state)
            self.assertEqual(summary["diagnostics"][0]["id"], "[redacted bot token]")
            self.assertEqual(summary["diagnostics"][0]["operation_id"], locator)
            self.assertEqual(exact["diagnostics"], summary["diagnostics"])
            self.assertEqual([x["record"] for x in exact["selected_steps"]], [full["steps"][0]] * 2)
            self.assertNotIn(original, json.dumps(exact))
            for invalid in ("", "other", "scenario:" + "0" * 63,
                            "scenario:" + "0" * 65, "scenario:" + "g" * 64,
                            "scenario:" + "A" * 64, "scenario:" + "0" * 64 + "\n"):
                broken = deepcopy(summary)
                broken["diagnostics"][0]["operation_id"] = invalid
                with self.subTest(state=state, invalid=invalid), self.assertRaisesRegex(
                        ResponseMismatch, "scenario_result_diagnostics_mismatch"):
                    verify_response("scenario_status", {**args, "result_view": SUMMARY}, 200, broken)
            # With the original requested ID, even a structurally possible
            # but different hash cannot masquerade as its retained evidence.
            broken = json.loads(json.dumps(exact))
            other = operation_id(run_id, "another-step")
            broken["diagnostics"][0]["operation_id"] = other
            for item in broken["selected_steps"]:
                record = item["record"]
                (record if record["response"] is None else record["response"])["operation_id"] = other
            with self.assertRaisesRegex(ResponseMismatch, "scenario_result_selection_mismatch"):
                verify_response("scenario_status", {**args, "result_view": view}, 200, broken)

        try:
            await asyncio.wait_for(session.entered.wait(), 2)
            await check_evidence("unfinished")
            session.failure = TimeoutError()
        finally:
            session.release.set()
            final = await asyncio.wait_for(task, 3)
        self.assertEqual(final["status"], "failed")
        self.assertEqual(final["diagnostics"][0]["outcome"], "outcome_unknown")
        await check_evidence("failed")
        self.assertEqual(await self.dispatch("scenario_run", plan, SUMMARY), final)
        self.assertEqual(session.sent, [locator])

    async def test_interrupted_and_uncertain_effects_preserve_recovery(self):
        session = self.core.sessions["alice"]
        plan = {"run_id": "uncertain-view", "steps": [
            step("send", "send", {"text": "fixture"}),
            step("later", "send", {"text": "never"})]}
        session.release.clear()
        task = asyncio.create_task(self.core.dispatch("scenario_run", plan))
        await asyncio.wait_for(session.entered.wait(), 2)
        try:
            await self.core.scenarios.close()
            with self.assertRaises(asyncio.CancelledError):
                await task
            interrupted = await self.dispatch("scenario_status", {"run_id": plan["run_id"]}, SUMMARY)
            self.assertEqual(interrupted["status"], "interrupted")
            self.assertEqual(interrupted["diagnostics"][0]["operation_id"], operation_id(plan["run_id"], "send"))
            broken = deepcopy(interrupted)
            del broken["diagnostics"][0]["operation_id"]
            with self.assertRaisesRegex(ResponseMismatch, "scenario_result_diagnostics_mismatch"):
                verify_response("scenario_status", {"run_id": plan["run_id"], "result_view": SUMMARY}, 200, broken)
            session.failure = TimeoutError()
        finally:
            session.release.set()
            await asyncio.gather(*list(self.core.mutations.values()))
        result = await self.dispatch("scenario_run", plan, selected("send", "later"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["diagnostics"][0]["outcome"], "outcome_unknown")
        self.assertEqual(result["diagnostics"][0]["operation_id"], operation_id(plan["run_id"], "send"))
        broken = deepcopy(result)
        del broken["diagnostics"][0]["operation_id"]
        del broken["selected_steps"][0]["record"]["response"]["operation_id"]
        with self.assertRaisesRegex(ResponseMismatch, "scenario_result_diagnostics_mismatch"):
            verify_response("scenario_status", {"run_id": plan["run_id"],
                            "result_view": selected("send", "later")}, 200, broken)
        self.assertEqual(result["selected_steps"][1]["availability"], "not_recorded")
        self.assertEqual(session.sent, [operation_id(plan["run_id"], "send")])
        self.assertEqual(await self.dispatch("scenario_run", plan, selected("send", "later")), result)

    async def test_matrix_keeps_every_case_and_failure(self):
        matrix = {"steps": [fixture("value", 1),
                            assertion("a", {"$ref": "value", "path": ["result"]}, 1, parallel_group="checks"),
                            assertion("b", {"$ref": "value", "path": ["result"]}, 1, parallel_group="checks")],
                  "cases": [{"run_id": "case-good"}, {"run_id": "case-bad", "fixtures": {"value": 2}}],
                  "parallel": True}
        compact = await self.dispatch("scenario_matrix_run", matrix, selected("a", "b", "missing"))
        self.assertFalse(compact["ok"])
        rows = compact["result"]["cases"]
        self.assertEqual([(r["run_id"], r["status"]) for r in rows],
                         [("case-good", "passed"), ("case-bad", "failed")])
        self.assertEqual([d["id"] for d in rows[1]["response"]["diagnostics"]], ["a", "b"])
        full = await self.dispatch("scenario_matrix_run", matrix)
        for row, original in zip(rows, full["result"]["cases"]):
            self.assertEqual(row["response"]["selected_steps"][0]["record"], original["response"]["steps"][1])
            self.assertEqual(row["response"]["selected_steps"][1]["record"], original["response"]["steps"][2])
            self.assertEqual(row["response"]["selected_steps"][2]["availability"], "not_recorded")
        stored = self.journal_snapshot()
        self.assertEqual(await self.dispatch("scenario_matrix_run", matrix, selected("a", "b", "missing")), compact)
        self.assertEqual(self.journal_snapshot(), stored)

    async def test_redaction_selects_original_not_colliding_display_id(self):
        # Artificial token-shaped strings, never an actual credential.
        first, second = ("12345:" + char * 28 for char in "xy")
        plan = {"run_id": "redacted-step", "steps": [fixture(first, "one"), fixture(second, "two")]}
        full = await self.dispatch("scenario_run", plan)
        self.assertEqual(full["steps"][0]["id"], full["steps"][1]["id"])
        result = await self.dispatch("scenario_status", {"run_id": plan["run_id"]}, selected(second, first))
        self.assertEqual([x["record"] for x in result["selected_steps"]], list(reversed(full["steps"])))
        self.assertNotIn(first, json.dumps(result))
        self.assertNotIn(second, json.dumps(result))

    async def test_distinct_selection_inventory_and_duplicate_consistency(self):
        plan = {"run_id": "inventory", "steps": [fixture("first", 1), fixture("second", 2)]}
        view = selected("first", "second", "first", "missing", "missing")
        args = {"run_id": plan["run_id"], "result_view": view}
        result = await self.dispatch("scenario_run", plan, view)
        self.assertEqual(result["step_counts"]["passed"], 2)
        self.assertEqual(result["selected_steps"][0], result["selected_steps"][2])
        self.assertEqual(result["selected_steps"][3], result["selected_steps"][4])
        for name, corrupt in (
            ("distinct_count", lambda r: r["step_counts"].update(passed=1)),
            ("different_payload", lambda r: r["selected_steps"][2]["record"]["response"].update(result=2)),
            ("coercible_payload", lambda r: r["selected_steps"][2]["record"]["response"].update(result=True)),
            ("different_availability", lambda r: r["selected_steps"][2].update(
                availability="not_recorded", record=None)),
        ):
            broken = deepcopy(result)
            # Fixture results in the Core may share references. Detach the
            # repeated item as an actual JSON transport would do.
            broken["selected_steps"][2] = deepcopy(broken["selected_steps"][2])
            corrupt(broken)
            with self.subTest(name=name), self.assertRaisesRegex(
                    ResponseMismatch, "scenario_result_selection_mismatch"):
                verify_response("scenario_status", args, 200, broken)

    async def test_diagnostic_inventory_and_expectation_consistency(self):
        plan = {"run_id": "diagnostic-inventory", "steps": [
            assertion("first", 1, 2, parallel_group="both"),
            assertion("second", 1, 2, parallel_group="both",
                      expect_error={"kind": "different_error"})]}
        result = await self.dispatch("scenario_run", plan, SUMMARY)
        self.assertEqual(result["step_counts"]["failed"], 2)
        args = {"run_id": plan["run_id"], "result_view": SUMMARY}
        for name, corrupt in (
            ("duplicate_identity", lambda r: r["diagnostics"].__setitem__(
                1, deepcopy(r["diagnostics"][0]))),
            ("contradictory_expected_failure", lambda r: r["diagnostics"][1]["expectation"].update(
                matched=True)),
        ):
            broken = deepcopy(result)
            corrupt(broken)
            with self.subTest(name=name), self.assertRaisesRegex(
                    ResponseMismatch, "scenario_result_diagnostics_mismatch"):
                verify_response("scenario_status", args, 200, broken)
        view = selected("first", "second", "first")
        selected_result = await self.dispatch("scenario_status", {"run_id": plan["run_id"]}, view)
        broken = deepcopy(selected_result)
        broken["selected_steps"][1].update(availability="not_recorded", record=None)
        with self.assertRaisesRegex(ResponseMismatch, "scenario_result_selection_mismatch"):
            verify_response("scenario_status", {**args, "result_view": view}, 200, broken)

    async def test_redacted_diagnostic_multiplicity_is_not_a_duplicate_identity(self):
        first, second = ("12345:" + char * 28 for char in "xy")
        plan = {"run_id": "redacted-diagnostics", "steps": [
            assertion(first, 1, 2, parallel_group="both"),
            assertion(second, 1, 2, parallel_group="both")]}
        view = selected(second, first, second)
        result = await self.dispatch("scenario_run", plan, view)
        self.assertEqual(result["diagnostics"][0], result["diagnostics"][1])
        self.assertEqual(result["step_counts"]["failed"], 2)
        full = await self.dispatch("scenario_status", {"run_id": plan["run_id"]})
        self.assertEqual([r["record"] for r in result["selected_steps"]],
                         [full["steps"][1], full["steps"][0], full["steps"][1]])
        broken = deepcopy(result)
        broken["step_counts"]["failed"] = 1
        broken["diagnostics"].pop()
        with self.assertRaisesRegex(ResponseMismatch, "scenario_result_selection_mismatch"):
            verify_response("scenario_status", {"run_id": plan["run_id"], "result_view": view},
                            200, broken)

    async def test_unfinished_non_durable_step_needs_no_operation_locator(self):
        # Use the actual runner and hold a read at its existing adapter
        # boundary. The snapshot, rather than a fabricated record, supplies
        # the real non-durable unfinished state.
        entered, release = asyncio.Event(), asyncio.Event()
        session = self.core.sessions["alice"]
        history = session.history
        async def blocked_history(*args, **kwargs):
            entered.set()
            await release.wait()
            return await history(*args, **kwargs)
        session.history = blocked_history
        plan = {"run_id": "read-progress", "steps": [step("read", "history")]}
        args = {"run_id": plan["run_id"]}
        task = asyncio.create_task(self.dispatch("scenario_run", plan, SUMMARY))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            progress = await self.dispatch("scenario_status", args, selected("read", "read"))
            self.assertEqual(progress["step_counts"]["unfinished"], 1)
            self.assertNotIn("operation_id", progress["diagnostics"][0])
            self.assertNotIn("operation_id", progress["selected_steps"][0]["record"])
            self.assertEqual(progress["selected_steps"][0], progress["selected_steps"][1])
        finally:
            release.set()
            final = await asyncio.wait_for(task, 3)
        self.assertTrue(final["ok"], final)

    async def test_view_cannot_bypass_original_scope_validation(self):
        plan = {"run_id": "scoped-view", "steps": [fixture("local", 1), step("send", "send", {"text": "fixture"})]}
        await self.dispatch("scenario_run", plan)
        self.core.journal.invalidate(binding_scope("main", "alice", "user"))
        for view in (None, SUMMARY, selected("local")):
            for method, payload in (("scenario_status", {"run_id": plan["run_id"]}), ("scenario_run", plan)):
                result = await self.dispatch(method, payload, view)
                self.assertEqual(result["error"]["kind"], "identity_verification_required")
                self.assertNotIn("step_counts", result)
                self.assertNotIn("steps", result)
        self.assertEqual(len(self.core.sessions["alice"].sent), 1)

    async def test_pre_submission_durable_failure_has_no_operation_locator(self):
        from telyx.config import TelyxError
        session = self.core.sessions["alice"]
        async def rejected_prepare(*args, **kwargs):
            raise TelyxError("synthetic_pre_submission_rejection")
        session.prepare = rejected_prepare
        plan = {"run_id": "pre-submit", "steps": [step("send", "send", {"text": "never"})]}
        result = await self.dispatch("scenario_run", plan, selected("send"))
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["diagnostics"][0]["error"]["kind"], "synthetic_pre_submission_rejection")
        self.assertNotIn("operation_id", result["diagnostics"][0])
        self.assertNotIn("operation_id", result["selected_steps"][0]["record"]["response"])
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_transport_rejects_mismatched_view_selection_and_diagnostics(self):
        plan = {"run_id": "transport-view", "steps": [step("send", "send", {"text": "fixture"}),
                                                    assertion("fail", 1, 2)]}
        view = selected("send", "fail", "missing")
        args = {"run_id": plan["run_id"], "result_view": view}
        result = await self.dispatch("scenario_run", plan, view)
        for corrupt in (
            lambda x: x.update(result_view="summary"),
            lambda x: x.update(diagnostics=[]),
            lambda x: x["step_counts"].update(failed=True),
            lambda x: x["selected_steps"].reverse(),
            lambda x: x["selected_steps"][0]["record"]["response"].update(operation_id="other"),
            lambda x: x["selected_steps"][0]["record"]["response"].pop("operation_id"),
            lambda x: x["selected_steps"][1]["record"].update(id="other"),
            lambda x: x["selected_steps"][2].update(record=x["selected_steps"][0]["record"]),
            lambda x: x.update(ok=True, status="passed"),
            lambda x: x.update(steps=[]),
        ):
            modified = deepcopy(result)
            corrupt(modified)
            with self.subTest(modified=modified):
                with self.assertRaises(ResponseMismatch):
                    verify_response("scenario_status", args, 200, modified)
        with self.assertRaises(ResponseMismatch):
            verify_response("scenario_status", {"run_id": plan["run_id"]}, 200, result)
        with self.assertRaises(ResponseMismatch):
            verify_response("scenario_status", args, 200,
                            await self.dispatch("scenario_status", {"run_id": plan["run_id"]}))
