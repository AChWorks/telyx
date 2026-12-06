# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Safety and evidence of the installed media fixture; no provider connection."""
import asyncio
import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from probe_runtime import coordinated_journey, media_journey, save_evidence, QualificationError, read_private_json


class MediaProbeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.args = SimpleNamespace(state=Path(self.temp.name), network="main", account="fixture",
                                    target="bot", token_file=Path("/unused"), seconds=1)

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def run_fixture(self, *, bad_digest=False):
        sc = {"network": "main", "account": "fixture", "target": "bot"}
        identity = {**sc, "user_id": 101, "bot_id": 202}
        saved = {}
        api = Mock()
        api.call.side_effect = lambda method: ({"id": 202, "is_bot": True} if method == "getMe" else {"url": ""})
        received = {"message_id": 12}
        echo = {"message_id": 50}
        async def cli(args, method, payload):
            self.assertEqual(method, "send_media")
            content = base64.b64decode(payload["content_base64"], validate=True)
            saved["content"] = content
            saved["send"] = payload
            saved["digest"] = hashlib.sha256(content).hexdigest()
            saved["sent"] = {"ok": True, "outcome": "confirmed", "identity": identity,
                "intent": {"content_sha256": saved["digest"]},
                "result": {"message_id": 71, "media": {"kind": "document", "size": len(content)}}}
            return saved["sent"]

        async def api_request(state, method, payload):
            if method == "send_media":
                self.assertEqual(payload, saved["send"])
                return saved["sent"]
            self.assertEqual(method, "scenario_run")
            self.assertEqual(payload["steps"][0]["args"], {"message_id": 72})
            self.assertEqual(payload["steps"][1]["args"]["equals"], saved["digest"])
            self.assertEqual(payload["steps"][2]["args"]["equals"], len(saved["content"]))
            saved["scenario"] = {"ok": True, "status": "passed", "steps": [
                {"response": {"result": {"content_sha256": saved["digest"]}}}]}
            return saved["scenario"]

        async def invoke(client, method, payload):
            if method == "checkpoint":
                return {"ok": True, "result": {"cursor": 1, "user_id": 101, "bot_id": 202}}
            if method == "wait_event":
                match = payload["match"]
                if match["kind"] == "message":
                    self.assertEqual(match["reply_to"], 71)
                    self.assertEqual(match["text"], saved["send"]["caption"] + ":echo")
                    return {"ok": True, "result": {"identity": identity, "message_id": 72,
                            "media": {"kind": "document"}}}
                self.assertEqual(match, {"kind": "delete", "message_id": 72})
                return {"ok": True, "result": {"identity": identity,
                        "correlation_basis": "prior_message_identity", "message_id": 72}}
            if method == "download_media":
                self.assertEqual(payload, {**sc, "message_id": 72})
                return {"ok": True, "result": {"message_id": 72,
                    "content_sha256": "wrong" if bad_digest else saved["digest"],
                    "content_size": len(saved["content"]), "content_base64": saved["send"]["content_base64"]}}
            self.assertEqual(method, "scenario_run")
            return saved["scenario"]

        with patch("probe_runtime.BotAPI", return_value=api), patch("probe_runtime.read_token", return_value="fixture"), \
             patch("probe_runtime.cli_call", side_effect=cli), patch("probe_runtime.request", side_effect=api_request), \
             patch("probe_runtime.tool", side_effect=invoke), patch("probe_runtime.wait_document", return_value=received), \
             patch("probe_runtime.echo_document", return_value=echo) as reply, \
             patch("probe_runtime.mutation", return_value=True) as delete:
            if bad_digest:
                with self.assertRaisesRegex(QualificationError, "media_exact_bytes"):
                    await media_journey(self.args, object(), object())
                delete.assert_not_called()
            else:
                await media_journey(self.args, object(), object())
                delete.assert_called_once()
                self.assertEqual(delete.call_args.args[1], "deleteMessage")
                self.assertEqual(delete.call_args.kwargs, {"chat_id": 101, "message_id": 50})
            self.assertEqual(reply.call_count, 1)
            with self.assertRaisesRegex(QualificationError, "media_evidence_exists_reconcile_first"):
                await media_journey(self.args, object(), object())
            self.assertEqual(reply.call_count, 1)
        evidence = read_private_json(self.args.state / "media-last.json")
        self.assertNotIn("content_base64", evidence["download"]["result"])
        return evidence

    async def test_complete_journey_and_one_shot_evidence(self):
        evidence = await self.run_fixture()
        self.assertEqual(evidence["stage"], "complete")
        self.assertEqual(evidence["bot_echo_id"], 50)
        self.assertEqual(evidence["bot_received_id"], 12)

    async def test_hash_mismatch_preserves_evidence_and_never_deletes(self):
        evidence = await self.run_fixture(bad_digest=True)
        self.assertEqual(evidence["stage"], "download_result")
        self.assertEqual(evidence["failure"], {"stage": "media_exact_bytes"})

    async def test_exclusive_evidence_creation_preserves_existing_record(self):
        # Fixture CLI normally installs a private umask before dispatch.
        path = self.args.state / "media-last.json"
        save_evidence(self.args, {"stage": "first"}, path.name, exclusive=True)
        with self.assertRaisesRegex(QualificationError, "media_evidence_exists_reconcile_first"):
            save_evidence(self.args, {"stage": "second"}, path.name, exclusive=True)
        self.assertEqual(read_private_json(path), {"stage": "first"})


class CoordinatedProbeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.args = SimpleNamespace(state=Path(self.temp.name), network="test", account="fixture",
                                    target="bot", run_id="test-coordinated", seconds=1)
        self.scope = {"network": "test", "account": "fixture", "target": "bot"}
        self.challenge = "telyx-coord:" + hashlib.sha256(self.args.run_id.encode()).hexdigest()[:32]
        self.calls = []
        self.plans = {}
        self.runs = {}
        self.clicked = asyncio.Event()
        self.answered = asyncio.Event()
        self.unknown = False
        self.ambiguous = False
        self.old = {"kind": "message", "update_key": "a" * 64, "event_seq": 1,
                    "message": {"chat_id": 101, "sender_id": 101, "text": "old", "message_id": 1}}
        self.incoming = {"kind": "message", "update_key": "b" * 64, "event_seq": 2,
                         "message": {"chat_id": 101, "sender_id": 101,
                                     "text": self.challenge + ":request", "message_id": 12}}
        self.callback = {"kind": "callback_query", "update_key": "c" * 64, "event_seq": 3,
                         "sender_id": 101, "callback_data": self.challenge, "callback_query_id": "exact",
                         "message": {"chat_id": 101, "message_id": 13}}
        self.wrong = {**self.callback, "update_key": "d" * 64, "callback_query_id": "wrong",
                      "message": {"chat_id": 101, "message_id": 99}}
        self.effects = []

    def result(self, result):
        return {"ok": True, "result": result}

    async def invoke(self, state, method, payload):
        self.calls.append((method, payload))
        self.assertEqual(state, self.args.state)
        if method == "scenario_run":
            from telyx.scenario import ScenarioRun
            ScenarioRun.model_validate(payload)
            rid = payload["run_id"]
            if rid in self.runs:
                self.assertEqual(payload, self.plans[rid])
                return self.runs[rid]
            self.plans[rid] = payload
            is_user = rid.endswith(":user")
            if is_user:
                self.assertEqual(payload["steps"][0]["args"]["message_id"], 72)
                self.clicked.set()
                if self.ambiguous:
                    await asyncio.sleep(.01)
                else:
                    await asyncio.wait_for(self.answered.wait(), 1)
            else:
                self.assertTrue(self.clicked.is_set(), "bot did not run concurrently with click")
                args = payload["steps"][0]["args"]
                self.assertEqual(args["update_key"], self.callback["update_key"])
                self.assertEqual(args["callback_query_id"], "exact")
                self.assertEqual(args["message_id"], 13)
                self.assertEqual(args["chat_id"], 101)
                self.answered.set()
            passed = not (self.unknown or self.ambiguous)
            result = {"ok": passed, "status": "passed" if passed else "failed", "run_id": rid,
                      "steps": [{"id": "click" if is_user else "answer",
                                 "response": {"ok": passed, "outcome": "confirmed" if passed else "outcome_unknown"},
                                 "attempt_duration_ms": 10}]}
            if passed and is_user:
                result["steps"].append({"id": "edit", "response": self.result(
                    {"message_id": 72, "text": self.challenge + ":done", "buttons": [], "seq": 4})})
            self.runs[rid] = result
            return result
        expected_scope = {k: v for k, v in self.scope.items() if k != "target" or method != "account_identity"}
        self.assertEqual({k: payload[k] for k in expected_scope}, expected_scope)
        if method == "checkpoint":
            return self.result({"cursor": 1, "user_id": 101, "bot_id": 202})
        if method == "account_identity":
            return self.result({"user_id": 101})
        if method == "bot_actor_identity":
            return self.result({"bot_id": 202})
        if method == "bot_inspect":
            return self.result({"settings": {"webhook": {"configured": False}}})
        if method == "bot_actor_updates_peek":
            return self.result({"updates": [self.old] if not self.answered.is_set()
                                else [self.old, self.incoming, self.callback]})
        if method == "bot_actor_updates_capture":
            rows = [self.old, self.incoming]
            if self.clicked.is_set():
                rows += [self.wrong, self.callback]
                if self.ambiguous:
                    rows.append({**self.callback, "update_key": "e" * 64})
            return self.result({"updates": rows})
        if method == "wait_event":
            self.assertEqual(payload["match"]["reply_to"], 71)
            return self.result({"seq": 2, "message_id": 72, "buttons": [[
                {"text": "Confirm", "callback_key": "v2:fixture"}]]})
        if method == "history":
            self.assertEqual(payload["limit"], 1)
            self.assertIn(payload["before_id"], (72, 73))
            return self.result([{"message_id": 8}])
        if method in ("send", "bot_actor_send", "bot_actor_delete", "delete_message"):
            self.effects.append((method, payload))
            if method == "bot_actor_send":
                self.assertEqual(payload["reply_to"], 12)
                self.assertEqual(payload["inline_keyboard"][0][0]["callback_data"], self.challenge)
            if method == "bot_actor_delete":
                self.assertEqual(payload["message_id"], 13)
            if method == "delete_message":
                self.assertEqual(payload["message_id"], 71)
            return {"ok": True, "outcome": "confirmed",
                    "result": {"message_id": 71 if method == "send" else 13}}
        self.fail("Unexpected method: " + method)

    def evidence(self):
        files = list(self.args.state.glob("coordinated-*.json"))
        self.assertEqual(len(files), 1)
        return read_private_json(files[0])

    async def test_exact_concurrent_capture_replay_cleanup_and_one_shot(self):
        with patch("probe_runtime.request", side_effect=self.invoke):
            result = await coordinated_journey(self.args)
            self.assertEqual(result["stage"], "complete")
            self.assertTrue(result["prior_queue_keys_observed"])
            self.assertTrue(result["cleanup_confirmed"])
            self.assertEqual(result["callback"]["update_key"], self.callback["update_key"])
            self.assertEqual(self.evidence(), result)
            self.assertEqual([m for m, _ in self.effects],
                             ["send", "bot_actor_send", "bot_actor_delete", "delete_message"])
            self.assertEqual(sum(m == "scenario_run" for m, _ in self.calls), 4)
            before = list(self.calls)
            with self.assertRaisesRegex(QualificationError, "coordinated_evidence_exists_reconcile_first"):
                await coordinated_journey(self.args)
            self.assertEqual(before, self.calls)

    async def test_uncertain_effect_drains_and_retains_exact_plans_without_cleanup(self):
        self.unknown = True
        with patch("probe_runtime.request", side_effect=self.invoke):
            with self.assertRaisesRegex(QualificationError, "coordinated_user_not_passed"):
                await coordinated_journey(self.args)
        record = self.evidence()
        self.assertEqual(record["failure"]["kind"], "coordinated_user_not_passed")
        self.assertEqual(set(record["scenarios"]), {"user", "bot"})
        self.assertEqual(record["scenarios"]["bot"]["steps"][0]["outcome"], "outcome_unknown")
        self.assertEqual([m for m, _ in self.effects], ["send", "bot_actor_send"])
        self.assertEqual(sum(m == "scenario_run" for m, _ in self.calls), 2)

    async def test_ambiguous_callback_never_answers_or_deletes_and_drains_user(self):
        self.ambiguous = True
        with patch("probe_runtime.request", side_effect=self.invoke):
            with self.assertRaisesRegex(QualificationError, "coordinated_callback_ambiguous"):
                await coordinated_journey(self.args)
        record = self.evidence()
        self.assertEqual(set(record["scenarios"]), {"user"})
        self.assertEqual(record["scenarios"]["user"]["status"], "failed")
        self.assertEqual([m for m, _ in self.effects], ["send", "bot_actor_send"])


class HostedPlanTests(unittest.TestCase):
    def test_callback_and_inline_plans_are_valid_deterministic_contracts(self):
        from hosted_plan import native_plan
        from telyx.scenario import ScenarioRun,plan_fingerprint,validate_literals
        sc={"network":"test","account":"fixture","target":"bot"}
        for inline in (False,True):
            raw=native_plan(sc,"hosted-fixture",10,inline=inline)
            plan=ScenarioRun.model_validate(raw)
            self.assertEqual(plan_fingerprint(plan),plan_fingerprint(ScenarioRun.model_validate(
                native_plan(sc,"hosted-fixture",10,inline=inline))))
            for step in plan.steps:
                validate_literals(step,plan.run_id)
            self.assertEqual({step.parallel_lane for step in plan.steps if step.parallel_group=="exchange"},
                             {"user","bot"})
            self.assertNotIn("bot_actor_updates_ack",{step.action for step in plan.steps})
            captures=[step for step in plan.steps if step.action=="bot_actor_updates_capture" and
                      step.args.get("wait_match")]
            self.assertEqual(len(captures),1 if inline else 2)
            self.assertTrue(all(step.args["wait_match"]["predicate"]["op"]=="all" for step in captures))

    def test_webhook_variants_use_exact_retained_events_without_native_polling(self):
        from hosted_plan import native_plan, reference
        from telyx.scenario import ScenarioRun, plan_fingerprint, validate_literals
        scope={"network":"test","account":"fixture","target":"bot"}
        for variant in ({},{"inline":True},{"inline_delivery":True},{"rich_inline_delivery":True}):
            with self.subTest(variant=variant):
                raw=native_plan(scope,"webhook-fixture",10,webhook=True,**variant)
                plan=ScenarioRun.model_validate(raw)
                self.assertEqual(plan_fingerprint(plan),plan_fingerprint(ScenarioRun.model_validate(
                    native_plan(scope,"webhook-fixture",10,webhook=True,**variant))))
                by_id={step.id:step for step in plan.steps}
                self.assertFalse({"bot_actor_updates_capture","bot_actor_updates_peek",
                    "bot_actor_updates_ack","bot_configure"} & {s.action for s in plan.steps})
                self.assertNotIn("initial",by_id)
                self.assertNotIn("final_queue",by_id)
                for step in plan.steps:
                    validate_literals(step,plan.run_id)
                waits=[s for s in plan.steps if s.args.get("match",{}).get("kind")=="bot_update"]
                self.assertEqual(len(waits),1 if variant=={"inline":True} else 2)
                for wait in waits:
                    self.assertEqual(wait.action,"wait_event")
                    self.assertIn({"op":"equals","path":["update","capture_transport"],
                        "value":"authenticated_webhook"},wait.args["predicate"]["conditions"])
                if variant:
                    self.assertEqual(by_id["answer"].args["query_id"],reference("native_query","result","update","id"))
                    self.assertEqual(by_id["answer"].args["update_key"],reference("native_query","result","update_key"))
                    if "inline_callback" in by_id:
                        self.assertEqual(by_id["inline_callback"].args["after"],reference("native_query","result","seq"))
                        self.assertEqual(by_id["callback_answer"].args["update_key"],
                            reference("inline_callback","result","update_key"))
                        self.assertEqual(by_id["edit"].args["update_key"],by_id["callback_answer"].args["update_key"])
                else:
                    self.assertEqual(by_id["reply"].args["reply_to"],
                        reference("incoming","result","update","message","message_id"))
                    self.assertEqual(by_id["callback"].args["after"],reference("incoming","result","seq"))
                    self.assertEqual(by_id["answer"].args["update_key"],reference("callback","result","update_key"))

    def test_inline_delivery_plan_is_exact_scoped_and_keeps_legacy_query(self):
        from hosted_plan import native_plan, reference
        from telyx.scenario import ScenarioRun,plan_fingerprint,validate_literals
        sc={"network":"test","account":"fixture","target":"bot"}
        raw=native_plan(sc,"inline-delivery",20,inline_delivery=True)
        plan=ScenarioRun.model_validate(raw)
        self.assertEqual(plan_fingerprint(plan),plan_fingerprint(ScenarioRun.model_validate(
            native_plan(sc,"inline-delivery",20,inline_delivery=True))))
        by_id={step.id:step for step in plan.steps}
        for step in plan.steps:
            validate_literals(step,plan.run_id)
        self.assertEqual({step.parallel_group for step in plan.steps if step.parallel_lane},
                         {"exchange","interaction"})
        self.assertNotIn("bot_actor_updates_ack",{step.action for step in plan.steps})
        self.assertEqual(by_id["choose"].args["result_ref"],reference("query","result","results",0,"result_ref"))
        self.assertEqual(by_id["via_bot"].args["equals"],reference("before","result","bot_id"))
        self.assertEqual(by_id["content"].args["equals"],True)
        self.assertEqual(by_id["callback_answer"].args["inline_message_id"],
                         reference("inline_callback","result","updates",0,"inline_message_id"))
        self.assertEqual(by_id["edit"].args["update_key"],by_id["callback_answer"].args["update_key"])
        self.assertEqual(by_id["cleanup_inline"].args["message_id"],reference("choose","result","message_id"))
        self.assertEqual(by_id["cleanup_inline"].when,{"actual":reference("choose","ok"),"equals":True})
        self.assertEqual(by_id["cleanup_inline"].phase,"teardown")
        legacy=native_plan(sc,"inline-delivery",20,inline=True)
        self.assertNotIn("inline_result_send",{step["action"] for step in legacy["steps"]})
        self.assertNotIn("inline_keyboard",next(step for step in legacy["steps"] if step["id"]=="answer")["args"]["articles"][0])

    def test_rich_inline_delivery_compares_distinct_native_metadata(self):
        from hosted_plan import native_plan, reference
        from telyx.scenario import ScenarioRun,plan_fingerprint,validate_literals
        sc={"network":"test","account":"fixture","target":"bot"}
        raw=native_plan(sc,"rich-delivery",20,rich_inline_delivery=True)
        plan=ScenarioRun.model_validate(raw)
        self.assertEqual(plan_fingerprint(plan),plan_fingerprint(ScenarioRun.model_validate(
            native_plan(sc,"rich-delivery",20,rich_inline_delivery=True))))
        for step in plan.steps:
            validate_literals(step,plan.run_id)
        by_id={step.id:step for step in plan.steps}
        results=by_id["answer"].args["results"]
        self.assertEqual([r["kind"] for r in results],["rich_article","rich_article"])
        self.assertNotEqual(results[0]["rich_message"],results[1]["rich_message"])
        self.assertEqual(by_id["edit"].args["rich_message"],results[1]["rich_message"])
        self.assertEqual(by_id["observed_edit"].args["match"]["native_rich_content"],
                         reference("query","result","results",1,"native_rich_content"))
        self.assertEqual(by_id["delivered_rich"].args["equals"],
                         reference("query","result","results",0,"native_rich_content"))
        self.assertEqual(by_id["edited_rich"].args["equals"],
                         by_id["observed_edit"].args["match"]["native_rich_content"])
        self.assertNotIn("bot_actor_updates_ack",{step.action for step in plan.steps})
