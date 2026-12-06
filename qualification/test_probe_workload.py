# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""The project-owned workload driver needs no Telegram simulator."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

import uvicorn

from probe_workload import WorkloadError, run_workload
from telyx.core import Core
from telyx.local_api import PrivateSocket, api_app, request


def summary(run_id, status="passed", **extra):
    return {"ok": status == "passed", "status": status, "run_id": run_id,
            "result_view": "summary", "step_counts": {
                "passed": 0, "failed": 0, "skipped": 0, "unfinished": 0},
            "diagnostics": [], **extra}


def plan(run_id):
    return {"run_id": run_id, "steps": [
        {"id": "input", "action": "fixture", "args": {"value": run_id}},
        {"id": "check", "action": "assert", "args": {
            "actual": {"$ref": "input", "path": ["result"]}, "equals": run_id}},
    ]}


class WorkloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_validate_before_any_submission(self):
        calls = []

        async def invoke(value):
            calls.append(value)
            raise AssertionError("invalid workload submitted")

        for plans, parallel in (([], 1), ([plan("a")], 0),
                                ([plan("a"), plan("a")], 2),
                                ([plan("a"), {"run_id": "b", "steps": []}], 2)):
            with self.assertRaises(WorkloadError):
                await run_workload(plans, parallel, invoke)
        self.assertEqual(calls, [])

    async def test_concurrency_order_and_no_retry_of_unknown_result(self):
        active = 0
        maximum = 0
        calls = []
        overlap = asyncio.Event()

        async def invoke(value):
            nonlocal active, maximum
            calls.append(value["run_id"])
            self.assertEqual(value["result_view"], {"mode": "summary"})
            active += 1
            maximum = max(maximum, active)
            if active == 2:
                overlap.set()
            try:
                await asyncio.wait_for(overlap.wait(), 2)
                if value["run_id"] == "b":
                    raise TimeoutError("synthetic lost response")
                return summary(value["run_id"])
            finally:
                active -= 1

        result = await run_workload([plan(x) for x in "abcd"], 2, invoke)
        self.assertFalse(result["ok"], result)
        self.assertEqual(maximum, 2)
        self.assertEqual(sorted(calls), list("abcd"))
        self.assertEqual([x["run_id"] for x in result["runs"]], list("abcd"))
        self.assertEqual(result["counts"], {"passed": 3, "outcome_unknown": 1})
        self.assertEqual(result["runs"][1]["error"]["error_type"], "TimeoutError")
        self.assertNotIn("synthetic lost response", json.dumps(result))

    async def test_inconsistent_success_cannot_pass(self):
        async def invoke(_):
            return {"ok": True, "status": "passed", "run_id": "other"}

        result = await run_workload([plan("a")], 1, invoke)
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"], {"outcome_unknown": 1})
        self.assertEqual(result["runs"][0]["error_kind"],
                         "workload_response_identity_or_status_mismatch")

    async def test_cancelled_and_inconsistent_known_outcomes(self):
        replies = {
            "cancel": summary("cancel", "cancelled", error={"kind": "scenario_cancelled"}),
            "wrong-id": {"ok": False, "status": "cancelled", "run_id": "other"},
            "no-id": {"ok": False, "status": "cancelled"},
            "wrong-ok": {"ok": True, "status": "cancelled", "run_id": "wrong-ok"},
            "running-ok": {"ok": True, "status": "running", "run_id": "running-ok"},
            "interrupt-ok": {"ok": True, "status": "interrupted", "run_id": "interrupt-ok"},
        }

        async def invoke(value):
            return replies[value["run_id"]]

        result = await run_workload([plan(key) for key in replies], 2, invoke)
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"], {"cancelled": 1, "outcome_unknown": 5})
        self.assertEqual(result["runs"][0]["error_kind"], "scenario_cancelled")
        self.assertEqual(result["runs"][0]["run_id"], "cancel")
        self.assertTrue(all(row["error_kind"] == "workload_response_identity_or_status_mismatch"
                            for row in result["runs"][1:]))

    async def test_malformed_compact_diagnosis_is_unknown_not_passed(self):
        async def invoke(value):
            return summary(value["run_id"], step_counts={
                "passed": 0, "failed": 1, "skipped": 0, "unfinished": 0})
        result = await run_workload([plan("malformed")], 1, invoke)
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"], {"outcome_unknown": 1})
        self.assertEqual(result["runs"][0]["error_kind"], "workload_response_diagnostics_mismatch")

    async def test_inconsistent_inventory_and_missing_recovery_locator_are_unknown(self):
        calls = []
        async def invoke(value):
            run_id = value["run_id"]
            calls.append(run_id)
            if run_id == "duplicate":
                item = {"id": "first", "action": "assert", "state": "failed",
                        "error": {"kind": "assertion_failed", "detail": "synthetic-foreign-evidence"}}
                return summary(run_id, "failed", step_counts={
                    "passed": 0, "failed": 2, "skipped": 0, "unfinished": 0},
                    diagnostics=[item, dict(item)])
            return summary(run_id, "interrupted", step_counts={
                "passed": 0, "failed": 0, "skipped": 0, "unfinished": 1},
                diagnostics=[{"id": "send", "action": "send", "state": "unfinished"}])
        ids = ["duplicate", "missing-recovery"]
        result = await run_workload([plan(key) for key in ids], 1, invoke)
        self.assertEqual(calls, ids)
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"], {"outcome_unknown": 2})
        self.assertEqual([row["run_id"] for row in result["runs"]], ids)
        self.assertTrue(all(row["error_kind"] == "workload_response_diagnostics_mismatch"
                            for row in result["runs"]))
        self.assertNotIn("synthetic-foreign-evidence", json.dumps(result))

    async def test_installed_core_private_api_and_exact_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            registry = state / "config.json"
            registry.write_text(json.dumps({"accounts": {}}))
            registry.chmod(0o600)
            core = Core(state)
            listener = PrivateSocket(state / "api.sock")
            server = uvicorn.Server(uvicorn.Config(api_app(core), lifespan="off",
                                                   log_level="warning", access_log=False))
            task = asyncio.create_task(server.serve(sockets=[listener.sock]))
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        self.assertFalse(task.done())
                        await asyncio.sleep(.02)

                async def invoke(value):
                    return await request(state, "scenario_run", value)

                plans = [plan(f"local-{i}") for i in range(8)]
                result = await run_workload(plans, 4, invoke)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["counts"], {"passed": 8})
                first = await request(state, "scenario_status", {"run_id": "local-0"})
                self.assertTrue(first["ok"], first)
                self.assertTrue((await run_workload(plans, 4, invoke))["ok"])
                self.assertEqual(await request(state, "scenario_status",
                                               {"run_id": "local-0"}), first)
                self.assertEqual(core.journal.db.execute("SELECT count(*) FROM scenario_runs").fetchone()[0], 8)
                self.assertEqual(core.journal.db.execute("SELECT count(*) FROM operations").fetchone()[0], 0)
                failing = plan("intentional-failure")
                failing["steps"][1]["args"]["equals"] = "different"
                mixed = await run_workload([plans[0], failing], 2, invoke)
                self.assertEqual(mixed["counts"], {"passed": 1, "failed": 1})
                self.assertEqual(mixed["runs"][1]["failed_step"]["id"], "check")
                self.assertEqual(mixed["runs"][1]["failed_step"]["action"], "assert")
                self.assertEqual((await run_workload([failing], 1, invoke))["counts"], {"failed": 1})

                # Real Core records a skipped branch and an expected negative
                # result as ok=False, but neither is the reason the run fails.
                composed = {"run_id": "composed", "steps": [
                    {"id": "skip", "action": "assert", "args": {"actual": 1, "equals": 2},
                     "when": {"actual": False, "equals": True}},
                    {"id": "expected", "action": "assert", "args": {"actual": 1, "equals": 2},
                     "expect_error": {"kind": "assertion_failed"}},
                    {"id": "real-failure", "action": "assert",
                     "args": {"actual": 1, "equals": 3}},
                ]}
                unexpected = {"run_id": "unexpected-success", "steps": [
                    {"id": "expected-error", "action": "assert", "args": {"actual": 1, "equals": 1},
                     "expect_error": {"kind": "assertion_failed"}},
                ]}
                result = await run_workload([composed, unexpected], 2, invoke)
                self.assertEqual(result["counts"], {"failed": 2})
                self.assertEqual(result["runs"][0]["failed_step"]["id"], "real-failure")
                self.assertEqual(result["runs"][0]["failed_step"]["error"]["kind"], "assertion_failed")
                self.assertEqual(result["runs"][1]["failed_step"]["id"], "expected-error")
                self.assertFalse(result["runs"][1]["failed_step"]["expectation_matched"])
                retained = await request(state, "scenario_status", {"run_id": "composed"})
                self.assertEqual(retained["steps"][0]["disposition"], "skipped")
                self.assertTrue(retained["steps"][1]["expectation"]["matched"])
                replay = await run_workload([composed, unexpected], 2, invoke)
                self.assertEqual([r["failed_step"] for r in replay["runs"]],
                                 [r["failed_step"] for r in result["runs"]])
                self.assertEqual(await request(state, "scenario_status", {"run_id": "composed"}),
                                 retained)
            finally:
                server.should_exit = True
                await task
                listener.close()
                await core.close()
