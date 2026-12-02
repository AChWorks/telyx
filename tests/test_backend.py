"""Offline backend assertion acceptance, without Telegram or retained state."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from telyx.config import TelyxError, configure
from telyx.core import Core
from telyx.scenario import operation_id
from qualification.probe_bot import publish_evidence
from test_core import config, private_write, SCOPE
from test_scenario import JourneySession, journey, step, ref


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

    async def test_source_can_be_published_during_correlated_journey(self):
        self.assertFalse(self.source.exists())
        session = self.core.sessions["alice"]
        prepare = session.prepare
        async def with_backend(action, req):
            invoke = await prepare(action, req)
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
