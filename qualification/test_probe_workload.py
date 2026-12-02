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
            active += 1
            maximum = max(maximum, active)
            if active == 2:
                overlap.set()
            try:
                await asyncio.wait_for(overlap.wait(), 2)
                if value["run_id"] == "b":
                    raise TimeoutError("synthetic lost response")
                return {"ok": True, "status": "passed", "run_id": value["run_id"]}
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
            finally:
                server.should_exit = True
                await task
                listener.close()
                await core.close()
