# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
from contextlib import closing
import json
import multiprocessing
import os
import signal
import sqlite3
import tempfile
import unittest
from pathlib import Path

from telethon import errors

from telyx.config import AccountAccess
from telyx.core import Core
from telyx.scenario import ScenarioRun, operation_id
from fixture_core import config, SCOPE
from fixture_scenarios import JourneySession, ref, step

SECOND={"network":"test","account":"bob","target":"other"}


def phase(item,name,**extra):
    return {**item,"phase":name,**extra}


def interrupted_parallel_core(state, ledger, plan, ready):
    """Separate process: persist a synthetic provider effect, withhold its reply."""
    async def run():
        other_preparing = asyncio.Event()
        blocked = asyncio.Event()

        class CrashSession(JourneySession):
            async def prepare(self, action, req, *, authorize=lambda: None):
                if req.account == "bob":
                    other_preparing.set()
                    await blocked.wait()  # preparation, before journal reservation
                await self.identity(req.target)

                async def invoke():
                    await other_preparing.wait()
                    # A provider-side commit independent of the Core journal.
                    with ledger.open("a", encoding="utf-8") as stream:
                        stream.write(req.operation_id + "\n")
                        stream.flush()
                        os.fsync(stream.fileno())
                    ready.send(req.operation_id)
                    await blocked.wait()  # no acknowledgement before process death
                return invoke

        core = Core(state, adapter=CrashSession)
        try:
            await core.dispatch("scenario_run", plan)
        finally:
            await core.close()

    asyncio.run(run())


class CompositionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.state=Path(self.temp.name)
        config(self.state)
        self.core=Core(self.state,adapter=JourneySession)
        self.alice=self.core.sessions["alice"]
        self.bob=self.core.sessions["bob"]

    async def asyncTearDown(self):
        for session in self.core.sessions.values():
            session.release.set()
        await self.core.close()
        self.temp.cleanup()

    async def call(self,m,**args):
        return await self.core.dispatch(m,args)

    async def test_phases_conditions_and_cleanup_after_assertion_failure(self):
        plan={"run_id":"composed","steps":[
            phase(step("prepare","send",{"text":"setup"}),"setup"),
            step("skip","send",{"text":"not sent"})|{"when":{"actual":False,"equals":True}},
            step("fail","assert",{"actual":ref("prepare","result","message_id"),"equals":99}),
            step("unreached","send",{"text":"never"}),
            phase(step("undo","send",{"text":"explicit compensation"}),"compensation",
                  when={"actual":ref("prepare","ok"),"equals":True}),
            phase(step("cleanup","send",{"text":"explicit teardown"}),"teardown"),
        ]}
        result=await self.call("scenario_run",**plan)
        self.assertEqual(result["status"],"failed",result)
        self.assertEqual([r["id"] for r in result["steps"]],
                         ["prepare","skip","fail","unreached","undo","cleanup"])
        self.assertEqual(result["steps"][1]["disposition"],"skipped")
        self.assertEqual(result["steps"][3]["response"]["error"]["reason"],"prior_step_failed")
        self.assertEqual(self.alice.sent,[operation_id("composed",i) for i in ("prepare","undo","cleanup")])
        self.assertEqual(await self.call("scenario_run",**plan),result)
        self.assertEqual(await self.call("scenario_status",run_id=plan["run_id"]),result)

    async def test_success_skips_compensation_and_teardown_is_executed(self):
        plan={"run_id":"success","steps":[
            phase(step("setup","assert",{"actual":1,"equals":1}),"setup"),
            step("main","send",{"text":"normal"}),
            phase(step("undo","send",{"text":"undo"}),"compensation"),
            phase(step("cleanup","send",{"text":"cleanup"}),"teardown"),
        ]}
        result=await self.call("scenario_run",**plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["steps"][2]["response"]["error"]["reason"],"compensation_not_needed")
        self.assertEqual(self.alice.sent,[operation_id("success",i) for i in ("main","cleanup")])

    async def test_independent_parallel_batch_and_dependency_validation(self):
        self.alice.release.clear()
        self.bob.release.clear()
        plan={"run_id":"parallel","steps":[
            step("one","send",{"text":"main"})|{"parallel_group":"both"},
            step("two","send",{"text":"test"},SECOND)|{"parallel_group":"both"},
            step("assert","assert",{"actual":ref("two","result","text"),"equals":"test"}),
        ]}
        task=asyncio.create_task(self.call("scenario_run",**plan))
        await asyncio.wait_for(asyncio.gather(self.alice.entered.wait(),self.bob.entered.wait()),2)
        state=await self.call("scenario_status",run_id="parallel")
        self.assertEqual(state["status"],"running")
        self.assertEqual(len(state["steps"]),2)
        self.alice.release.set();self.bob.release.set()
        result=await task
        self.assertTrue(result["ok"],result)
        self.assertEqual([r["id"] for r in result["steps"]],["one","two","assert"])
        self.assertEqual(await self.call("scenario_run",**plan),result)
        bad={"run_id":"invalid-parallel","steps":[
            step("one","send",{"text":"x"})|{"parallel_group":"both"},
            step("two","send",{"text":ref("one","result","text")},SECOND)|{"parallel_group":"both"},
        ]}
        self.assertFalse((await self.call("scenario_run",**bad))["ok"])
        self.assertEqual(len(self.alice.sent),1)

    async def test_abrupt_parallel_recovery_never_submits_unstarted_sibling(self):
        state = self.state / "crash-state"
        state.mkdir(mode=0o700)
        config(state)
        ledger = self.state / "synthetic-provider-effects"
        plan = {"run_id": "crash-recover", "steps": [
            step("fresh", "send", {"text": "unsubmitted"}, SECOND)|{"parallel_group": "both"},
            step("retained", "send", {"text": "submitted"})|{"parallel_group": "both"},
            phase(step("cleanup", "send", {"text": "unsafe guess"}, SECOND), "teardown"),
        ]}
        retained = operation_id(plan["run_id"], "retained")
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=interrupted_parallel_core, args=(state, ledger, plan, sender))
        try:
            process.start()
            sender.close()
            self.assertTrue(await asyncio.to_thread(receiver.poll, 15), "provider commit not observed")
            self.assertEqual(receiver.recv(), retained)
            process.kill()
            await asyncio.to_thread(process.join, 10)
            self.assertEqual(process.exitcode, -signal.SIGKILL)
        finally:
            sender.close()
            receiver.close()
            if process.pid is not None:
                if process.is_alive():
                    process.kill()
                    await asyncio.to_thread(process.join, 10)
                process.close()

        self.assertEqual(ledger.read_text().splitlines(), [retained])
        # The real SQLite journal survived SIGKILL with exactly one pending
        # effect, not a manufactured scenario or operation record.
        with closing(sqlite3.connect((state / "journal.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT id,outcome,submitted_at,identity,intent FROM operations").fetchall()
            self.assertEqual([(r[0], r[1]) for r in rows], [(retained, "pending")])
            original = {"submitted_at": rows[0][2], "identity": json.loads(rows[0][3]),
                        "intent": json.loads(rows[0][4])}
            self.assertEqual(db.execute("SELECT status FROM scenario_runs").fetchall(), [("running",)])
            self.assertEqual(db.execute("SELECT step_id,record FROM scenario_steps ORDER BY position").fetchall(),
                             [("fresh", None), ("retained", None)])
        core = Core(state, adapter=JourneySession)
        try:
            before = await core.dispatch("scenario_status", {"run_id": plan["run_id"]})
            self.assertEqual(before["status"], "interrupted")
            result = await core.dispatch("scenario_run", plan)
            self.assertEqual(result["status"], "failed", result)
            self.assertEqual(result["error"]["kind"], "scenario_effect_unsettled")
            recovered = await core.dispatch("operation", {**SCOPE, "operation_id": retained})
            self.assertEqual(recovered["outcome"], "outcome_unknown")
            self.assertEqual(recovered["error"]["kind"], "interrupted_operation")
            for field in ("submitted_at", "identity", "intent"):
                self.assertEqual(recovered[field], original[field])
            self.assertEqual([r["response"] for r in result["steps"] if r["id"] == "retained"], [recovered])
            self.assertEqual(core.sessions["alice"].sent, [])
            self.assertEqual(core.sessions["bob"].sent, [])
            self.assertEqual(core.journal.db.execute("SELECT id FROM operations").fetchall(), [(retained,)])
            self.assertEqual(await core.dispatch("scenario_run", plan), result)
            self.assertEqual(ledger.read_text().splitlines(), [retained])
        finally:
            await core.close()

    async def test_resumed_ordinary_group_pending_drains_before_fresh_work(self):
        plan = {"run_id": "parallel-pending", "steps": [
            step("fresh", "send", {"text": "fresh"}, SECOND)|{"parallel_group": "both"},
            step("retained", "send", {"text": "retained"})|{"parallel_group": "both"},
        ]}
        parsed = ScenarioRun.model_validate(plan)
        self.core.scenarios.preflight(parsed)
        self.core.scenarios.store.reserve(parsed)
        self.core.scenarios.store.start_step(plan["run_id"], 1, parsed.steps[1])
        retained = operation_id(plan["run_id"], "retained")
        self.alice.release.clear()
        original = asyncio.create_task(self.call("send", **SCOPE, operation_id=retained, text="retained"))
        try:
            await asyncio.wait_for(self.alice.entered.wait(), 2)
            pending = await self.call("scenario_run", **plan)
            self.assertEqual(pending["status"], "interrupted", pending)
            self.assertEqual(pending["error"]["kind"], "operation_pending")
            self.assertEqual(self.bob.sent, [])
        finally:
            self.alice.release.set()
            confirmed = await original
        self.assertEqual(confirmed["outcome"], "confirmed")
        result = await self.call("scenario_run", **plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][1]["response"], confirmed)
        self.assertEqual(self.alice.sent, [retained])
        self.assertEqual(self.bob.sent, [operation_id(plan["run_id"], "fresh")])
        self.assertEqual(await self.call("scenario_run", **plan), result)

    async def test_resumed_ordinary_group_known_rejection_preserves_independence(self):
        plan = {"run_id": "parallel-known-negative", "steps": [
            step("fresh", "send", {"text": "fresh"}, SECOND)|{"parallel_group": "both"},
            step("retained", "send", {"text": "retained"})|{
                "parallel_group": "both", "expect_error": {"kind": "provider_rejected", "provider_error": "FloodWaitError"}},
        ]}
        parsed = ScenarioRun.model_validate(plan)
        self.core.scenarios.preflight(parsed)
        self.core.scenarios.store.reserve(parsed)
        self.core.scenarios.store.start_step(plan["run_id"], 1, parsed.steps[1])
        retained = operation_id(plan["run_id"], "retained")
        self.alice.failure = errors.FloodWaitError(request=None, capture=7)
        known = await self.call("send", **SCOPE, operation_id=retained, text="retained")
        self.assertEqual(known["outcome"], "provider_rejected")
        result = await self.call("scenario_run", **plan)
        self.assertEqual(result["steps"][1]["response"], known)
        self.assertEqual(self.alice.sent, [retained])
        self.assertEqual(self.bob.sent, [operation_id(plan["run_id"], "fresh")])
        self.assertTrue(result["ok"], result)
        self.assertEqual(await self.call("scenario_run", **plan), result)

    async def test_resumed_ordinary_group_cancel_recovers_all_submitted_effects(self):
        plan = {"run_id": "parallel-cancel-unknown", "steps": [
            step("fresh", "send", {"text": "fresh"}, SECOND)|{"parallel_group": "both"},
            step("unknown", "send", {"text": "first"})|{"parallel_group": "both"},
            step("known", "send", {"text": "second"}, SECOND)|{"parallel_group": "both"},
            phase(step("cleanup", "send", {"text": "unsafe guess"}, SECOND), "teardown"),
        ]}
        parsed = ScenarioRun.model_validate(plan)
        self.core.scenarios.preflight(parsed)
        self.core.scenarios.store.reserve(parsed)
        for position in (1, 2):
            self.core.scenarios.store.start_step(plan["run_id"], position, parsed.steps[position])
        unknown_id, known_id = (operation_id(plan["run_id"], name) for name in ("unknown", "known"))
        self.alice.failure = TimeoutError()
        unknown = await self.call("send", **SCOPE, operation_id=unknown_id, text="first")
        known = await self.call("send", **SECOND, operation_id=known_id, text="second")
        self.assertEqual(unknown["outcome"], "outcome_unknown")
        self.assertEqual(known["outcome"], "confirmed")
        self.assertTrue((await self.call("scenario_cancel", run_id=plan["run_id"]))["ok"])
        result = await self.call("scenario_run", **plan)
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["error"]["kind"], "scenario_effect_unsettled")
        self.assertTrue(result["cancel_requested"])
        self.assertEqual({r["id"]: r["response"] for r in result["steps"]},
                         {"unknown": unknown, "known": known})
        self.assertEqual(self.alice.sent, [unknown_id])
        self.assertEqual(self.bob.sent, [known_id])
        self.assertEqual(await self.call("scenario_run", **plan), result)

    async def test_dependent_parallel_lanes_order_and_reference_isolation(self):
        def lane(item,name):
            return item|{"parallel_group":"exchange","parallel_lane":name}
        self.alice.release.clear()
        self.bob.release.clear()
        plan={"run_id":"lanes","steps":[
            lane(step("one","send",{"text":"main"}),"user"),
            lane(step("two","send",{"text":"test"},SECOND),"bot"),
            lane(step("one_next","send",{"text":ref("one","result","text")}),"user"),
            lane(step("two_next","assert",{"actual":ref("two","result","text"),"equals":"test"}),"bot"),
            step("after","assert",{"actual":ref("one_next","result","text"),"equals":"main"}),
        ]}
        task=asyncio.create_task(self.call("scenario_run",**plan))
        await asyncio.wait_for(asyncio.gather(self.alice.entered.wait(),self.bob.entered.wait()),2)
        self.assertEqual([r["id"] for r in (await self.call("scenario_status",run_id="lanes"))["steps"]],
                         ["one","two"])
        self.alice.release.set()
        for _ in range(100):
            if len(self.alice.sent)==2:
                break
            await asyncio.sleep(.01)
        self.assertEqual(self.alice.sent,[operation_id("lanes","one"),operation_id("lanes","one_next")])
        self.assertFalse(task.done())
        self.bob.release.set()
        result=await task
        self.assertTrue(result["ok"],result)
        self.assertEqual([r["id"] for r in result["steps"]],[x["id"] for x in plan["steps"]])
        self.assertEqual(result["steps"][2]["parallel_lane"],"user")
        self.assertEqual(await self.call("scenario_run",**plan),result)
        bad={"run_id":"cross-lane","steps":[
            lane(step("one","send",{"text":"x"}),"user"),
            lane(step("two","send",{"text":ref("one","result","text")},SECOND),"bot"),
        ]}
        self.assertFalse((await self.call("scenario_run",**bad))["ok"])
        bad["run_id"]="missing-group"
        bad["steps"][0].pop("parallel_group")
        self.assertFalse((await self.call("scenario_run",**bad))["ok"])
        self.assertEqual(len(self.alice.sent),2)
        self.assertEqual(len(self.bob.sent),1)

    async def test_dependent_lane_recovery_and_cancel_drains_effects(self):
        self.alice.release.clear()
        plan={"run_id":"lane-recover","steps":[
            step("first","send",{"text":"first"})|{"parallel_group":"work","parallel_lane":"user"},
            step("second","send",{"text":ref("first","result","text")})|{"parallel_group":"work","parallel_lane":"user"},
            step("wait","wait_event",{"after":0,"match":{"kind":"never"},"timeout_seconds":600},SECOND)
                |{"parallel_group":"work","parallel_lane":"bot"},
            phase(step("cleanup","send",{"text":"cleanup"},SECOND),"teardown"),
        ]}
        running=asyncio.create_task(self.call("scenario_run",**plan))
        await asyncio.wait_for(self.alice.entered.wait(),2)
        await self.core.scenarios.close()
        with self.assertRaises(asyncio.CancelledError):
            await running
        self.alice.release.set()
        await asyncio.gather(*list(self.core.mutations.values()))
        self.assertTrue((await self.call("scenario_cancel",run_id=plan["run_id"]))["ok"])
        await self.core.close()
        self.core=Core(self.state,adapter=JourneySession)
        result=await self.call("scenario_run",**plan)
        self.assertEqual(result["status"],"cancelled",result)
        self.assertEqual(result["steps"][0]["response"]["outcome"],"confirmed")
        self.assertEqual([r.get("disposition") for r in result["steps"][1:3]],["skipped","skipped"])
        self.assertEqual(self.core.sessions["alice"].sent,[])
        self.assertEqual(self.core.sessions["bob"].sent,[operation_id(plan["run_id"],"cleanup")])
        self.assertEqual(await self.call("scenario_run",**plan),result)

    async def test_resumed_lanes_reconcile_retained_effect_before_new_lane(self):
        plan={"run_id":"lane-resume-unknown","steps":[
            step("new","send",{"text":"must not submit"},SECOND)|{"parallel_group":"work","parallel_lane":"b"},
            step("retained","send",{"text":"first"})|{"parallel_group":"work","parallel_lane":"a"},
        ]}
        parsed=ScenarioRun.model_validate(plan)
        self.core.scenarios.preflight(parsed)
        self.core.scenarios.store.reserve(parsed)
        self.core.scenarios.store.start_step(plan["run_id"],1,parsed.steps[1])
        self.alice.failure=TimeoutError()
        effect=await self.call("send",**SCOPE,operation_id=operation_id(plan["run_id"],"retained"),text="first")
        self.assertEqual(effect["outcome"],"outcome_unknown")
        result=await self.call("scenario_run",**plan)
        self.assertEqual(result["status"],"failed",result)
        self.assertEqual(result["error"]["kind"],"scenario_effect_unsettled")
        self.assertEqual(self.bob.sent,[])
        self.assertEqual(self.alice.sent,[operation_id(plan["run_id"],"retained")])

    async def test_dependent_lanes_unknown_effect_stops_following_steps(self):
        self.alice.failure=TimeoutError()
        self.bob.release.clear()
        plan={"run_id":"lane-unknown","steps":[
            step("one","send",{"text":"first"})|{"parallel_group":"work","parallel_lane":"a"},
            step("two","send",{"text":"second"},SECOND)|{"parallel_group":"work","parallel_lane":"b"},
            step("next","send",{"text":"must not submit"},SECOND)|{"parallel_group":"work","parallel_lane":"b"},
            phase(step("cleanup","send",{"text":"unsafe"},SECOND),"teardown"),
        ]}
        running=asyncio.create_task(self.call("scenario_run",**plan))
        await asyncio.wait_for(self.bob.entered.wait(),2)
        for _ in range(100):
            state=await self.call("scenario_status",run_id=plan["run_id"])
            if any((r.get("response") or {}).get("outcome")=="outcome_unknown" for r in state["steps"]):
                break
            await asyncio.sleep(.01)
        self.bob.release.set()
        result=await running
        self.assertEqual(result["status"],"failed",result)
        self.assertEqual(result["error"]["kind"],"scenario_effect_unsettled")
        self.assertEqual(self.bob.sent,[operation_id(plan["run_id"],"two")])
        self.assertEqual(await self.call("scenario_run",**plan),result)

    async def test_cancel_during_parallel_wait_drains_effect_and_runs_cleanup(self):
        self.alice.release.clear()
        plan={"run_id":"cancel","steps":[
            step("effect","send",{"text":"effect"})|{"parallel_group":"work"},
            step("wait","wait_event",{"after":0,"match":{"kind":"never"},"timeout_seconds":600},SECOND)|{"parallel_group":"work"},
            step("later","send",{"text":"never"}),
            phase(step("cleanup","send",{"text":"cleanup"},SECOND),"teardown"),
        ]}
        running=asyncio.create_task(self.call("scenario_run",**plan))
        await asyncio.wait_for(self.alice.entered.wait(),2)
        request=await self.call("scenario_cancel",run_id="cancel")
        self.assertTrue(request["ok"],request)
        self.assertTrue(request["result"]["cancel_requested"])
        self.assertFalse(running.done())
        self.alice.release.set()
        result=await asyncio.wait_for(running,2)
        self.assertEqual(result["status"],"cancelled",result)
        self.assertEqual(result["steps"][1]["response"]["error"]["kind"],"scenario_wait_cancelled")
        self.assertEqual(result["steps"][2]["disposition"],"skipped")
        self.assertEqual(self.alice.sent,[operation_id("cancel","effect")])
        self.assertEqual(self.bob.sent,[operation_id("cancel","cleanup")])
        self.assertEqual(await self.call("scenario_run",**plan),result)

    async def test_unknown_effect_blocks_implicit_compensation_and_teardown(self):
        self.alice.failure=TimeoutError()
        plan={"run_id":"uncertain","steps":[
            phase(step("create","send",{"text":"fixture"}),"setup"),
            phase(step("undo","send",{"text":"unsafe guess"},SECOND),"compensation"),
            phase(step("cleanup","send",{"text":"cleanup"},SECOND),"teardown"),
        ]}
        result=await self.call("scenario_run",**plan)
        self.assertEqual(result["status"],"failed")
        self.assertEqual(result["error"]["kind"],"scenario_effect_unsettled")
        self.assertEqual(result["steps"][0]["response"]["outcome"],"outcome_unknown")
        self.assertEqual(self.bob.sent,[])
        self.assertEqual(await self.call("scenario_run",**plan),result)

    async def test_interrupted_parallel_effect_reconciles_before_cancel_cleanup(self):
        self.alice.release.clear()
        self.bob.release.clear()
        plan={"run_id":"recover-batch","steps":[
            step("one","send",{"text":"main"})|{"parallel_group":"both"},
            step("two","send",{"text":"test"},SECOND)|{"parallel_group":"both"},
            phase(step("cleanup","send",{"text":"cleanup"},SECOND),"teardown"),
        ]}
        caller=asyncio.create_task(self.call("scenario_run",**plan))
        await asyncio.wait_for(asyncio.gather(self.alice.entered.wait(),self.bob.entered.wait()),2)
        await self.core.scenarios.close()
        with self.assertRaises(asyncio.CancelledError):
            await caller
        self.alice.release.set();self.bob.release.set()
        await asyncio.gather(*list(self.core.mutations.values()))
        self.assertEqual(len(self.alice.sent),1)
        self.assertEqual(len(self.bob.sent),1)
        request=await self.call("scenario_cancel",run_id=plan["run_id"])
        self.assertTrue(request["ok"],request)
        await self.core.close()
        self.core=Core(self.state,adapter=JourneySession)
        result=await self.call("scenario_run",**plan)
        self.assertEqual(result["status"],"cancelled",result)
        self.assertEqual([r["response"]["outcome"] for r in result["steps"]],["confirmed"]*3)
        self.assertEqual(self.core.sessions["alice"].sent,[])
        self.assertEqual(self.core.sessions["bob"].sent,[operation_id(plan["run_id"],"cleanup")])

    async def test_cancel_checks_future_scope_and_operator_origin(self):
        self.alice.release.clear()
        plan={"run_id":"authority-cancel","steps":[step("one","send",{"text":"x"}),
            phase(step("future","send",{"text":"cleanup"},SECOND),"teardown")]}
        task=asyncio.create_task(self.core.dispatch("scenario_run",plan,trusted_caller="operator"))
        await asyncio.wait_for(self.alice.entered.wait(),2)
        denied=await self.call("scenario_cancel",run_id=plan["run_id"])
        self.assertEqual(denied["error"]["kind"],"operator_required")
        self.alice.release.set()
        self.assertTrue((await task)["ok"])
        self.alice.entered.clear();self.alice.release.clear()
        plan["run_id"]="future-scope"
        task=asyncio.create_task(self.call("scenario_run",**plan))
        await asyncio.wait_for(self.alice.entered.wait(),2)
        self.core.accounts["bob"].ai_access=AccountAccess(mode="custom_access",methods=["scenario_status","send"])
        denied=await self.call("scenario_cancel",run_id=plan["run_id"])
        self.assertEqual(denied["error"]["kind"],"authority_method_denied")
        self.core.accounts["bob"].ai_access=None
        self.alice.release.set()
        self.assertTrue((await task)["ok"])

    async def test_matrix_parameters_parallel_and_exact_replay(self):
        plan={"steps":[{"id":"input","action":"fixture","args":{"value":"default"}},
            {"id":"send","action":"send","scope":"destination","args":{"text":ref("input","result")}}],
            "cases":[{"run_id":"case-main","scopes":{"destination":SCOPE},"fixtures":{"input":"main"}},
                     {"run_id":"case-test","scopes":{"destination":SECOND},"fixtures":{"input":"test"}}],
            "parallel":True}
        self.alice.release.clear();self.bob.release.clear()
        task=asyncio.create_task(self.call("scenario_matrix_run",**plan))
        await asyncio.wait_for(asyncio.gather(self.alice.entered.wait(),self.bob.entered.wait()),2)
        self.alice.release.set();self.bob.release.set()
        result=await task
        self.assertTrue(result["ok"],result)
        self.assertEqual([r["run_id"] for r in result["result"]["cases"]],["case-main","case-test"])
        self.assertEqual(await self.call("scenario_matrix_run",**plan),result)
        self.assertEqual(self.alice.sent,[operation_id("case-main","send")])
        self.assertEqual(self.bob.sent,[operation_id("case-test","send")])
        plan["cases"][0]["fixtures"]["input"]="different"
        denied=await self.call("scenario_matrix_run",**plan)
        self.assertEqual(denied["error"]["kind"],"scenario_identity_conflict")

    async def test_matrix_preflights_every_case(self):
        plan={"steps":[{"id":"input","action":"fixture","args":{"value":"default"}},
            {"id":"send","action":"send","scope":"destination","args":{"text":ref("input","result")}}],
            "cases":[{"run_id":"valid-case","scopes":{"destination":SCOPE}},
                     {"run_id":"bad-case","scopes":{"destination":{"network":"test","account":"absent","target":"other"}}}]}
        result=await self.call("scenario_matrix_run",**plan)
        self.assertFalse(result["ok"],result)
        self.assertEqual(self.alice.sent,[])
        self.assertIsNone(self.core.scenarios.store.run("valid-case"))
        self.assertEqual(result["error"]["case_index"], 1)
        self.assertEqual(result["error"]["kind"], "account_network_mismatch")
        self.assertEqual(result["error"]["step_index"], 1)
