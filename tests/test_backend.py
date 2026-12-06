# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Offline backend assertion acceptance, without Telegram or retained state."""
import asyncio
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from telyx.config import TelyxError, configure
from telyx.core import Core
from telyx.scenario import operation_id
from qualification.probe_bot import publish_evidence
from fixture_core import config, private_write, SCOPE
from fixture_scenarios import JourneySession, journey, step, ref


def configure_hook(state, path="evidence.json", scope=SCOPE):
    file = state / "config.json"
    data = json.loads(file.read_text())
    data["backend_hooks"] = {"probe": {"kind": "json_file", **scope, "path": path}}
    private_write(file, data)


def assertion(correlation="challenge", *, hook="probe", path=None, equals="callback_accepted",
              scope=SCOPE, step_id="backend"):
    return step(step_id, "backend_assert", {
        "hook": hook, "correlation": correlation, "path": ["state"] if path is None else path,
        "equals": equals,
    }, scope)


def plan(run_id, *steps):
    return {"run_id": run_id, "steps": list(steps)}


class BackendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        configure_hook(self.state)
        self.source = self.state / "evidence.json"
        self.core = Core(self.state, adapter=JourneySession)

    async def asyncTearDown(self):
        if self.core:
            for session in self.core.sessions.values():
                session.release.set()
            await self.core.close()
        self.temp.cleanup()

    async def restart(self):
        await self.core.close()
        self.core = Core(self.state, adapter=JourneySession)

    async def run_plan(self, payload):
        return await self.core.dispatch("scenario_run", payload)

    async def status(self, run_id):
        return await self.core.dispatch("scenario_status", {"run_id": run_id})

    def evidence(self, value):
        private_write(self.source, {"version": 1, "records": {"challenge": value}})

    async def test_independent_publisher_exact_refs_and_terminal_replay(self):
        publish_evidence(self.source, "challenge", {
            "state": "callback_accepted", "count": 1, "nested": [{"flag": True}],
            "unselected": "not exported in assertion",
        })
        payload = plan("read", step("send", "send", {"text": "challenge"}),
                       assertion(ref("send", "result", "text")),
                       assertion(path=["nested", 0, "flag"], equals=True, step_id="nested"),
                       step("compare", "assert", {"actual": ref("backend", "result", "actual"),
                                                  "equals": "callback_accepted"}))
        result = await self.run_plan(payload)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][1]["response"]["result"]["correlation"], "challenge")
        self.assertEqual(result["steps"][1]["response"]["result"]["source_kind"], "json_file")
        self.assertEqual(len(result["steps"][1]["response"]["result"]["source_fingerprint"]), 64)
        self.assertNotIn("not exported in assertion", json.dumps(result))
        self.assertNotIn(str(self.source), json.dumps(result))
        self.assertEqual(self.core.sessions["alice"].sent, [operation_id("read", "send")])
        # Terminal replay is evidence, not another source read or effect.
        self.source.unlink()
        configure_hook(self.state, "another.json")
        await self.restart()
        self.assertEqual(await self.status("read"), result)
        self.assertEqual(await self.run_plan(payload), result)
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_pending_backend_read_rechecks_method_before_recording_evidence(self):
        from telyx.backend import read_evidence
        full={"mode":"full_management"}
        narrow={"mode":"custom_access","methods":["scenario_run","scenario_status"]}
        async def cas(old,new):
            r=await self.core.dispatch("operator_access_set",
                {"network":"main","account":"alice","expected":old,"grant":new},
                trusted_caller="operator")
            self.assertTrue(r["ok"],r)
        await cas(None,full)
        secret="private evidence not authorized after CAS"
        self.evidence({"state":secret})
        entered=asyncio.Event()
        release=threading.Event()
        loop=asyncio.get_running_loop()
        def delayed(*args):
            evidence=read_evidence(*args)
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise RuntimeError("fixture timeout")
            return evidence
        payload=plan("revoked-read",assertion(equals="not the private value"))
        with patch("telyx.backend.read_evidence",side_effect=delayed):
            task=asyncio.create_task(self.run_plan(payload))
            try:
                await asyncio.wait_for(entered.wait(),2)
                await cas(full,narrow)
            finally:
                release.set()
                result=await task
        self.assertFalse(result["ok"],result)
        self.assertIn("authority_method_denied",json.dumps(result))
        self.assertNotIn(secret,json.dumps(result))
        self.assertNotIn(secret,str(self.core.journal.db.execute(
            "SELECT * FROM scenario_steps").fetchall()))
        self.assertEqual(await self.status("revoked-read"),result)
        await cas(narrow,full)
        self.assertEqual(await self.run_plan(payload),result)
        allowed=await self.run_plan(plan("authorized-read",assertion(equals=secret)))
        self.assertTrue(allowed["ok"],allowed)
        self.assertEqual(allowed["steps"][0]["response"]["result"]["actual"],secret)

    async def test_source_can_be_published_during_correlated_journey(self):
        self.assertFalse(self.source.exists())
        session = self.core.sessions["alice"]
        prepare = session.prepare
        async def with_backend(action, req, *, authorize=lambda: None):
            invoke = await prepare(action, req, authorize=authorize)
            async def effect():
                if action == "click":
                    # Representative application-side commit before feedback.
                    await asyncio.to_thread(publish_evidence, self.source, "synthetic challenge",
                                            {"callback_count": 1, "state": "callback_accepted"})
                return await invoke()
            return effect
        payload = journey("backend-journey")
        payload["steps"].append(assertion(ref("send", "result", "text"),
                                          path=["callback_count"], equals=1))
        with patch.object(session, "prepare", side_effect=with_backend):
            result = await self.run_plan(payload)
        self.assertTrue(result["ok"], result)
        self.assertEqual(session.sent, [operation_id("backend-journey", "send"),
                                       operation_id("backend-journey", "click")])
        self.assertEqual(result["steps"][-1]["response"]["result"]["actual"], 1)
        self.assertEqual(await self.run_plan(payload), result)
        self.assertEqual(len(session.sent), 2)

    async def test_menu_input_backend_diagnosis_and_original_run_recovery(self):
        # The synthetic application boundary owns its input commit. Neither
        # the scenario nor its backend assertion manufactures the evidence.
        session = self.core.sessions["alice"]
        prepare = session.prepare
        app = {"callback_count": 0}
        input_text = "synthetic profile"

        async def with_application(action, req, *, authorize=lambda: None):
            if action == "send" and req.text == input_text:
                await session.identity(req.target)

                async def save_input():
                    session.sent.append(req.operation_id)
                    await session.release.wait()
                    if session.failure is not None:
                        raise session.failure
                    await asyncio.to_thread(publish_evidence, self.source, req.text,
                                            {**app, "value": req.text, "state": "saved"})
                    session.observe(req.target, {"kind": "message", "message_id": 23,
                        "reply_to": 22, "text": "profile saved", "outgoing": False})
                    return {"message_id": 22, "text": req.text}
                return save_input

            invoke = await prepare(action, req, authorize=authorize)

            async def effect():
                result = await invoke()
                if action == "click":
                    app["callback_count"] += 1
                return result
            return effect

        payload = journey("menu-input")
        payload["steps"].extend([
            step("input", "send", {"text": input_text}),
            step("saved", "wait_event", {
                "after": ref("edit", "result", "seq"),
                "match": {"kind": "message", "reply_to": ref("input", "result", "message_id"),
                          "text": "profile saved", "outgoing": False},
                "timeout_seconds": 1,
            }),
            assertion(ref("input", "result", "text"), path=["value"], equals=input_text),
            assertion(ref("input", "result", "text"), path=["callback_count"],
                      equals=1, step_id="callback-count"),
        ])
        with patch.object(session, "prepare", side_effect=with_application):
            result = await self.run_plan(payload)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][-1]["response"]["result"]["actual"], 1)
        self.assertEqual(result["steps"][-2]["response"]["result"]["actual"], input_text)
        self.assertEqual(session.sent, [operation_id("menu-input", item)
                                       for item in ("send", "click", "input")])

        negative = plan("menu-input-negative",
                        assertion(input_text, path=["value"], equals="not saved"),
                        step("unreached", "send", {"text": "must not send"}))
        failed = await self.run_plan(negative)
        self.assertEqual(failed["status"], "failed", failed)
        self.assertEqual(failed["steps"][0]["response"]["error"]["kind"], "assertion_failed")
        self.assertEqual(len(failed["steps"]), 1)
        self.assertEqual(len(session.sent), 3)

        await self.restart()
        for original, retained in ((payload, result), (negative, failed)):
            self.assertEqual(await self.status(original["run_id"]), retained)
            self.assertEqual(await self.run_plan(original), retained)
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_invalid_resource_or_literal_is_preflight_only(self):
        first = step("send", "send", {"text": "not sent"})
        invalid = [
            assertion(hook="unknown"),
            assertion(hook=ref("send", "result", "text")),
            assertion(scope={**SCOPE, "target": "other"}),
            assertion(scope={"network": "test", "account": "bob", "target": "probe"}),
            assertion(correlation=1),
            assertion(path=[-1]),
            assertion(path=[True]),
            assertion(correlation=ref("send", "result", "text"), path=[-1]),
            assertion(correlation=ref("send", "result", "text"),
                      equals="12345:" + "a"*30),
        ]
        for index, bad in enumerate(invalid):
            result = await self.run_plan(plan(str(index), first, bad))
            self.assertFalse(result["ok"], result)
            self.assertNotIn("a"*30, json.dumps(result))
        self.assertEqual(self.core.sessions["alice"].sent, [])
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM scenario_runs").fetchone()[0], 0)

    async def test_mixed_invalid_backend_arguments_fail_before_reservation(self):
        first = step("send", "send", {"text": "state"})
        dynamic = ref("send", "result", "text")
        invalid = [
            assertion(path=[dynamic, -1]),
            assertion(path=[True, dynamic]),
            assertion(path=[dynamic, None]),
            assertion(path=[dynamic, 1.5]),
            assertion(path=[dynamic, {"nested": dynamic}]),
            assertion(path=[[dynamic]]),
            assertion(path={"nested": dynamic}),
            assertion(correlation=[dynamic]),
            assertion(correlation={"nested": dynamic}),
        ]
        for index, bad in enumerate(invalid):
            with self.subTest(index=index):
                result = await self.run_plan(plan("mixed-invalid-" + str(index), first, bad))
                self.assertFalse(result["ok"], result)
                self.assertEqual(result.get("error", {}).get("stage"), "scenario_preflight", result)
                self.assertEqual(result["error"]["step_index"], 1)
                self.assertEqual(self.core.sessions["alice"].sent, [])
                self.assertEqual(self.core.journal.db.execute(
                    "SELECT count(*) FROM scenario_runs").fetchone()[0], 0)
                self.assertEqual(self.core.journal.db.execute(
                    "SELECT count(*) FROM operations").fetchone()[0], 0)

    async def test_valid_mixed_and_whole_field_backend_references(self):
        self.evidence({"items": [{"state": "callback_accepted"}]})
        payload = plan("mixed-valid",
                       step("send", "send", {"text": "state"}),
                       step("index", "assert", {"actual": 0, "equals": 0}),
                       step("selection", "assert", {"actual": ["items", 0, "state"],
                                                     "equals": ["items", 0, "state"]}),
                       assertion(path=["items", ref("index", "result", "actual"),
                                       ref("send", "result", "text")]),
                       assertion(path=ref("selection", "result", "actual"), step_id="whole"))
        result = await self.run_plan(payload)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][-2]["response"]["result"]["path"], ["items", 0, "state"])
        self.assertEqual(result["steps"][-1]["response"]["result"]["path"], ["items", 0, "state"])
        self.assertEqual(self.core.sessions["alice"].sent, [operation_id("mixed-valid", "send")])

    async def test_dynamic_invalid_backend_path_fails_after_resolution(self):
        self.evidence({"items": [{"state": "callback_accepted"}]})
        payload = plan("dynamic-invalid",
                       step("send", "send", {"text": "challenge"}),
                       step("index", "assert", {"actual": -1, "equals": -1}),
                       assertion(path=["items", ref("index", "result", "actual")]),
                       step("later", "send", {"text": "never"}))
        result = await self.run_plan(payload)
        self.assertEqual(result["status"], "failed", result)
        failure = result["steps"][-1]["response"]["error"]
        self.assertEqual(failure["kind"], "invalid_scenario_step")
        self.assertEqual(failure["stage"], "scenario_step_validation")
        self.assertTrue(any(issue.get("field") == "path" for issue in failure["issues"]))
        self.assertEqual(self.core.sessions["alice"].sent, [operation_id("dynamic-invalid", "send")])
        self.assertEqual(await self.run_plan(payload), result)

    async def test_canonical_source_rejects_runtime_symlink_redirection(self):
        original = self.state / "ancestor" / "parent"
        original.mkdir(mode=0o700, parents=True)
        alternate = self.state / "alternate" / "parent"
        alternate.mkdir(mode=0o700, parents=True)
        self.source = original / "evidence.json"
        self.evidence({"state": "original"})
        private_write(alternate / self.source.name, {
            "version": 1, "records": {"challenge": {"state": "redirected"}}})
        configure_hook(self.state, str(self.source))
        await self.restart()
        initial = await self.run_plan(plan("original", assertion(equals="original")))
        self.assertTrue(initial["ok"], initial)
        fingerprint = initial["steps"][0]["response"]["result"]["source_fingerprint"]
        # Every configured component is canonical at startup. Redirect one
        # at a time using only disposable, equally private synthetic sources.
        for index, (component, destination) in enumerate([
            (original.parent, alternate.parent),
            (original, alternate),
            (self.source, alternate / self.source.name),
        ]):
            with self.subTest(component=component.name):
                saved = component.with_name(component.name + "-saved")
                component.rename(saved)
                try:
                    component.symlink_to(destination)
                    run_id = "redirect-" + str(index)
                    result = await self.run_plan(plan(run_id, assertion(equals="redirected")))
                    self.assertFalse(result["ok"], result)
                    self.assertEqual(result["status"], "failed")
                    self.assertEqual(result["steps"][0]["response"]["error"]["kind"],
                                     "backend_evidence_unreadable")
                    binding = self.core.journal.db.execute(
                        "SELECT bindings FROM scenario_hook_bindings WHERE run_id=?",
                        (run_id,)).fetchone()
                    self.assertEqual(json.loads(binding[0]), {"backend": fingerprint})
                    self.assertNotIn(str(destination), json.dumps(result))
                finally:
                    if component.is_symlink():
                        component.unlink()
                    saved.rename(component)
        final = await self.run_plan(plan("restored", assertion(equals="original")))
        self.assertTrue(final["ok"], final)
        self.assertEqual(final["steps"][0]["response"]["result"]["source_fingerprint"], fingerprint)

    async def test_atomic_publication_keeps_source_binding(self):
        parent = self.state / "ancestor" / "parent"
        parent.mkdir(mode=0o700, parents=True)
        self.source = parent / "evidence.json"
        configure_hook(self.state, str(self.source))
        await self.restart()
        # Traversal must not impose directory-listing permission on ancestors.
        parent.parent.chmod(0o100)
        try:
            publish_evidence(self.source, "challenge", {"state": "first"})
            first = await self.run_plan(plan("first-publish", assertion(equals="first")))
            self.assertTrue(first["ok"], first)
            original_inode = self.source.stat().st_ino
            replacement = parent / "replacement.json"
            publish_evidence(replacement, "challenge", {"state": "second"})
            os.replace(replacement, self.source)
            self.assertNotEqual(self.source.stat().st_ino, original_inode)
            second = await self.run_plan(plan("replacement", assertion(equals="second")))
            self.assertTrue(second["ok"], second)
            self.assertEqual(first["steps"][0]["response"]["result"]["source_fingerprint"],
                             second["steps"][0]["response"]["result"]["source_fingerprint"])
            self.assertEqual(await self.run_plan(plan("first-publish", assertion(equals="first"))),
                             first)
        finally:
            parent.parent.chmod(0o700)

    async def test_mismatch_and_missing_are_not_success_or_retried(self):
        self.evidence({"state": True})
        payload = plan("mismatch", assertion(equals=1), step("later", "send", {"text": "never"}))
        result = await self.run_plan(payload)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"][0]["response"]["error"]["kind"], "assertion_failed")
        self.evidence({"state": 1})
        self.assertEqual(await self.run_plan(payload), result)
        for index, (bad, kind) in enumerate([
            (assertion("old"), "backend_correlation_missing"),
            (assertion(path=["absent"]), "backend_evidence_path_missing"),
            (assertion(path=["state", 0]), "backend_evidence_path_missing"),
        ]):
            result = await self.run_plan(plan("missing-" + str(index), bad))
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["steps"][0]["response"]["error"]["kind"], kind)
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_source_errors_safe_and_no_secret_retention(self):
        async def check(run, kind):
            result = await self.run_plan(plan(run, assertion()))
            self.assertEqual(result["status"], "failed", result)
            self.assertEqual(result["steps"][0]["response"]["error"]["kind"], kind)
            self.assertNotIn(str(self.source), json.dumps(result))
            return result
        await check("missing", "backend_evidence_unavailable")
        for index, raw in enumerate([
            '{"version":true,"records":{}}',
            '{"version":1,"records":{},"other":"private"}',
            '{"version":1,"records":{"challenge":{"state":1,"state":2}}}',
            '{"version":1,"records":{"challenge":{"state":NaN}}}',
            '{"version":1,"records":{"challenge":{"state":1e999}}}',
            '{"version":1,"records":{"challenge":{"state":"\\ud800"}}}',
            'not-json',
        ]):
            self.source.write_text(raw)
            self.source.chmod(0o600)
            await check("invalid-" + str(index), "backend_evidence_invalid")
        self.evidence({"state": "12345:" + "z"*30})
        result = await check("secret", "backend_sensitive_evidence")
        self.assertNotIn("z"*30, json.dumps(result))
        rows = self.core.journal.db.execute("SELECT record FROM scenario_steps").fetchall()
        self.assertNotIn("z"*30, json.dumps(rows))
        self.evidence({"state": "callback_accepted"})
        self.source.chmod(0o644)
        await check("permissions", "backend_evidence_permissions")
        self.source.unlink()
        self.source.symlink_to(self.state / "alice.json")
        await check("symlink", "backend_evidence_unreadable")
        self.source.unlink()
        os.mkfifo(self.source, 0o600)
        await asyncio.wait_for(check("fifo", "backend_evidence_permissions"), 2)

    async def test_interrupted_run_binds_unfinished_source_and_reconciles_effect(self):
        self.evidence({"state": "callback_accepted"})
        payload = plan("resume", step("send", "send", {"text": "challenge"}), assertion())
        finish = self.core.scenarios.store.finish_step
        def fail_backend(run_id, pos, record, status):
            if pos == 1:
                raise OSError("synthetic persistence error")
            return finish(run_id, pos, record, status)
        with patch.object(self.core.scenarios.store, "finish_step", side_effect=fail_backend):
            result = await self.run_plan(payload)
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(self.core.sessions["alice"].sent, [operation_id("resume", "send")])
        configure_hook(self.state, "other.json")
        await self.restart()
        denied = await self.run_plan(payload)
        self.assertEqual(denied["error"]["kind"], "backend_hook_configuration_changed")
        self.assertEqual(self.core.sessions["alice"].sent, [])
        self.assertEqual(await self.status("resume"), result)
        configure_hook(self.state)
        await self.restart()
        result = await self.run_plan(payload)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_matrix_checks_retained_hook_before_any_fresh_case(self):
        # The second case already has a confirmed effect and an unfinished
        # assertion. A changed source is a known preflight failure, not an
        # independent case outcome to discover after the first case sends.
        for parallel in (False, True):
            with self.subTest(parallel=parallel):
                configure_hook(self.state)
                self.evidence({"state": "callback_accepted"})
                await self.restart()
                steps = [step("send", "send", {"text": "challenge"}), assertion()]
                original_id = f"interrupted-{parallel}"
                fresh_id = f"fresh-{parallel}"
                original = plan(original_id, *steps)
                finish = self.core.scenarios.store.finish_step

                def fail_backend(run_id, pos, record, status):
                    if pos == 1:
                        raise OSError("synthetic persistence error")
                    return finish(run_id, pos, record, status)

                with patch.object(self.core.scenarios.store, "finish_step", side_effect=fail_backend):
                    retained = await self.run_plan(original)
                self.assertEqual(retained["status"], "interrupted")
                self.assertEqual(self.core.sessions["alice"].sent, [operation_id(original_id, "send")])
                other = f"other-{parallel}.json"
                configure_hook(self.state, other)
                publish_evidence(self.state / other, "challenge", {"state": "callback_accepted"})
                await self.restart()
                matrix = {"steps": steps, "cases": [{"run_id": fresh_id},
                    {"run_id": original_id}], "parallel": parallel}
                denied = await self.core.dispatch("scenario_matrix_run", matrix)
                self.assertEqual(self.core.sessions["alice"].sent, [])
                self.assertIsNone(self.core.scenarios.store.run(fresh_id))
                self.assertEqual(denied["error"]["kind"], "backend_hook_configuration_changed")
                self.assertEqual(denied["error"]["case_index"], 1)
                self.assertEqual(await self.status(original_id), retained)
                configure_hook(self.state)
                await self.restart()
                result = await self.core.dispatch("scenario_matrix_run", matrix)
                self.assertTrue(result["ok"], result)
                self.assertEqual(self.core.sessions["alice"].sent, [operation_id(fresh_id, "send")])
                self.assertEqual(await self.core.dispatch("scenario_matrix_run", matrix), result)
                self.assertEqual(self.core.sessions["alice"].sent, [operation_id(fresh_id, "send")])

    async def test_completed_assertion_not_rechecked_when_later_step_interrupted(self):
        self.evidence({"state": "callback_accepted"})
        payload = plan("completed", assertion(),
                       step("compare", "assert", {"actual": ref("backend", "result", "actual"),
                                                  "equals": "callback_accepted"}))
        finish = self.core.scenarios.store.finish_step
        def fail_last(run_id, pos, record, status):
            if pos == 1:
                raise OSError("synthetic persistence error")
            return finish(run_id, pos, record, status)
        with patch.object(self.core.scenarios.store, "finish_step", side_effect=fail_last):
            self.assertEqual((await self.run_plan(payload))["status"], "interrupted")
        self.source.unlink()
        configure_hook(self.state, "other.json")
        await self.restart()
        self.assertTrue((await self.run_plan(payload))["ok"])

    async def test_offline_configuration_rejects_wrong_scope_without_install(self):
        await self.core.close()
        self.core = None
        original = (self.state / "config.json").read_bytes()
        candidate = self.state / "candidate.json"
        data = json.loads(original)
        data["backend_hooks"]["probe"]["target"] = "missing"
        private_write(candidate, data)
        with self.assertRaisesRegex(TelyxError, "invalid_backend_hook_scope"):
            configure(self.state, candidate)
        self.assertEqual((self.state / "config.json").read_bytes(), original)
        data["backend_hooks"]["probe"]["target"] = "probe"
        private_write(candidate, data)
        self.assertTrue(configure(self.state, candidate)["ok"])
        self.core = Core(self.state, adapter=JourneySession)
        self.assertIn("probe", self.core.backend_hooks)

    async def test_empty_hook_config_preserves_old_registry_schema(self):
        await self.core.close()
        self.core = None
        source = self.state / "candidate.json"
        data = json.loads((self.state / "config.json").read_text())
        del data["backend_hooks"]
        private_write(source, data)
        self.assertTrue(configure(self.state, source)["ok"])
        self.assertNotIn("backend_hooks", json.loads((self.state / "config.json").read_text()))
        self.core = Core(self.state, adapter=JourneySession)
        self.assertEqual(self.core.backend_hooks, {})
