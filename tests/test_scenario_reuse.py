# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import tempfile
import unittest
from pathlib import Path

from telyx.core import Core
from telyx.store import binding_scope
from fixture_core import config, SCOPE
from fixture_scenarios import JourneySession, journey, ref, step


class ScenarioReuseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        self.core = Core(self.state,adapter=JourneySession)

    async def asyncTearDown(self):
        await self.core.close()
        self.temp.cleanup()

    async def run_plan(self, plan):
        return await self.core.dispatch("scenario_run",plan)

    async def test_reusable_scope_and_literal_fixture_replay(self):
        plan = journey("reusable")
        plan["scopes"] = {"tester":SCOPE}
        plan["steps"].insert(0, {"id":"inputs","action":"fixture","args":{"value":{
            "challenge":"fixture challenge","literal":{"$ref":"not-a-step","path":["x"]}}}})
        for item in plan["steps"]:
            if "scope" in item:
                item["scope"] = "tester"
            if item["id"] == "send":
                item["args"]["text"] = ref("inputs","result","challenge")
        plan["steps"].append(step("literal","assert",{
            "actual":ref("inputs","result","literal"),
            "equals":ref("inputs","result","literal")}))
        result = await self.run_plan(plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["steps"][2]["response"]["result"]["text"],"fixture challenge")
        self.assertEqual(result["steps"][-1]["response"]["result"]["actual"],{"$ref":"not-a-step","path":["x"]})
        self.assertEqual(len(self.core.sessions["alice"].sent),2)
        await self.core.close()
        self.core = Core(self.state,adapter=JourneySession)
        self.assertEqual(await self.run_plan(plan),result)
        self.assertEqual(self.core.sessions["alice"].sent,[])
        plan["steps"][0]["args"]["value"]["challenge"] = "different intent"
        self.assertEqual((await self.run_plan(plan))["error"]["kind"],"scenario_identity_conflict")

    async def test_invalid_known_fixture_and_alias_fail_before_effects(self):
        for i, bad in enumerate((
            {"id":"invalid","action":"send","scope":"tester","args":{"text":ref("inputs","result")}},
            {"id":"invalid","action":"send","scope":"unknown","args":{"text":"no"}},
        )):
            plan = {"run_id":str(i),"scopes":{"tester":SCOPE},"steps":[
                {"id":"inputs","action":"fixture","args":{"value":123}},
                step("before","send",{"text":"must not send"}),bad]}
            result = await self.run_plan(plan)
            self.assertEqual(result["error"]["kind"],"invalid_request",result)
        self.assertEqual(self.core.sessions["alice"].sent,[])
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM scenario_runs").fetchone()[0],0)

    async def test_history_summary_pagination_and_incompatible_scope(self):
        scoped = await self.run_plan(journey("scoped"))
        self.assertTrue(scoped["ok"],scoped)
        local = {"run_id":"local","steps":[{"id":"input","action":"fixture","args":{"value":"local"}}]}
        self.assertTrue((await self.run_plan(local))["ok"])
        listed = await self.core.dispatch("scenario_list",{"limit":1})
        self.assertTrue(listed["ok"],listed)
        self.assertEqual(listed["result"]["next_offset"],1)
        other = await self.core.dispatch("scenario_list",{"offset":1})
        self.assertEqual({listed["result"]["runs"][0]["run_id"],other["result"]["runs"][0]["run_id"]},{"scoped","local"})
        filtered = await self.core.dispatch("scenario_list",{"scope":SCOPE,"status":"passed"})
        self.assertEqual([r["run_id"] for r in filtered["result"]["runs"]],["scoped"])
        self.assertEqual(filtered["result"]["runs"][0]["finished_steps"],6)
        self.core.journal.invalidate(binding_scope("main","alice","user"))
        listed = await self.core.dispatch("scenario_list",{})
        self.assertEqual([r["run_id"] for r in listed["result"]["runs"]],["local"])
        self.assertEqual(listed["result"]["skipped_unavailable"],1)
        result = await self.core.dispatch("scenario_list",{"scope":SCOPE})
        self.assertEqual(result["error"]["kind"],"identity_verification_required")
