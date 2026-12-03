# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import json
from pathlib import Path
from unittest.mock import patch
from test_lifecycle import LifecycleFixture
from test_core import private_write, SCOPE
from telyx.config import TelyxError
from telyx.bot_api import read_token
from telyx.lifecycle import token_stage_path


# Reuse the existing provider-boundary lifecycle fixture, not a new simulator.
class RegistryTests(LifecycleFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.core.close()
        cfg = json.loads((self.state / "config.json").read_text())
        cfg["accounts"]["alice"]["targets"] = {}
        cfg["accounts"]["alice"]["allow_provisioning"] = True
        private_write(self.state / "config.json", cfg)
        self.core = self.make_core()

    async def prepare_target(self):
        return await self.call("target_prepare", "prepare", username="synthetic_bot")

    async def test_bootstrap_create_and_local_remove(self):
        session = self.core.sessions["alice"]
        self.assertEqual(self.core.status()["accounts"]["alice"]["targets"], [])
        prepared = await self.prepare_target()
        self.assertTrue(prepared["ok"], prepared)
        self.assertEqual(await self.prepare_target(), prepared)
        target = self.core.accounts["alice"].targets["probe"]
        path = Path(target.token_file)
        self.assertFalse(path.exists())
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        listed = await self.core.dispatch("target_list", {"network":"main","account":"alice"})
        self.assertTrue(listed["result"]["targets"][0]["provisioning_pending"])
        self.assertNotIn(str(path), json.dumps(listed))
        self.provider.add("synthetic_bot")
        self.assertEqual((await self.call("identity"))["error"]["kind"], "target_provisioning_pending")
        self.provider.bots.clear()
        self.provider.tokens.clear()
        created = await self.call("bot_create", "create", username="synthetic_bot", name="Synthetic")
        self.assertTrue(created["ok"], created)
        self.assertIs(self.core.sessions["alice"], session)
        self.assertEqual(self.core.accounts["alice"].targets["probe"].bot_id, created["result"]["bot_id"])
        self.assertTrue((await self.call("bot_inspect"))["ok"])
        self.assertTrue((await self.call("bot_configure", "configure", setting="description", value="Updated"))["ok"])
        removed = await self.call("target_remove", "remove", provision_id="prepare")
        self.assertTrue(removed["ok"], removed)
        self.assertEqual(await self.call("target_remove", "remove", provision_id="prepare"), removed)
        self.assertEqual(await self.call("operation", "remove"), removed)
        self.assertTrue(path.exists())
        self.assertIn(read_token(path), self.provider.tokens)
        self.assertNotIn("probe", self.core.accounts["alice"].targets)
        self.assertEqual(await self.prepare_target(), prepared)
        self.assertNotIn("probe", self.core.accounts["alice"].targets)
        await self.core.close()
        self.core = self.make_core()
        self.assertEqual(await self.call("operation", "remove"), removed)
        self.assertNotIn("probe", self.core.accounts["alice"].targets)

    async def test_grant_and_conflict(self):
        denied = await self.call("target_prepare", "deny", username="x_bot", account="bob", target="new")
        self.assertEqual(denied["error"]["kind"], "provisioning_not_authorized")
        self.assertTrue((await self.prepare_target())["ok"])
        conflict = await self.call("target_prepare", "prepare", username="different_bot")
        self.assertEqual(conflict["error"]["kind"], "operation_identity_conflict")
        result = await self.call("target_remove", "wrong", provision_id="other")
        self.assertEqual(result["error"]["kind"], "target_registration_changed")
        result = await self.call("target_prepare", "other", username="different_bot")
        self.assertEqual(result["error"]["kind"], "target_alias_exists")

    async def test_concurrent_prepare_and_busy_remove(self):
        left, right = await asyncio.gather(self.prepare_target(), self.prepare_target())
        self.assertEqual(left, right)
        self.assertTrue(left["ok"])
        self.core.hold_scope(json.dumps(["main","alice","probe"], separators=(",",":")))
        try:
            result = await self.call("target_remove", "busy", provision_id="prepare")
            self.assertEqual(result["error"]["kind"], "target_busy")
        finally:
            self.core.release_scope(json.dumps(["main","alice","probe"], separators=(",",":")))
        self.assertTrue((await self.call("target_remove", "busy", provision_id="prepare"))["ok"])

    async def test_reconcile_after_publication_failure(self):
        self.assertTrue((await self.prepare_target())["ok"])
        with patch.object(self.core.registry, "promote", side_effect=OSError("synthetic")):
            created = await self.call("bot_create", "create", username="synthetic_bot", name="Synthetic")
        self.assertEqual(created["outcome"], "outcome_unknown")
        self.assertEqual((await self.call("identity"))["error"]["kind"], "target_provisioning_pending")
        self.assertEqual((await self.call("bot_create","repeat",username="synthetic_bot",name="Synthetic"))["error"]["kind"], "bot_identity_already_bound")
        reconciled = await self.call("target_reconcile", "create")
        self.assertTrue(reconciled["ok"], reconciled)
        self.assertTrue((await self.call("identity"))["ok"])
        self.assertEqual((await self.call("operation", "create"))["outcome"], "outcome_unknown")

    async def test_local_commit_recovery_replaces_uncertain_response(self):
        with patch("telyx.registry.sync_directory", side_effect=OSError("synthetic")):
            first = await self.prepare_target()
        self.assertEqual(first["outcome"], "outcome_unknown")
        self.assertIn("probe", self.core.accounts["alice"].targets)
        recovered = await self.prepare_target()
        self.assertTrue(recovered["ok"], recovered)
        self.assertNotIn("error", recovered)
        self.assertEqual(await self.call("operation", "prepare"), recovered)
        self.assertEqual(await self.prepare_target(), recovered)

    async def test_registry_drift_prevents_mutation(self):
        data = json.loads((self.state/"config.json").read_text())
        data["accounts"]["alice"]["allow_provisioning"] = False
        private_write(self.state/"config.json", data)
        result = await self.prepare_target()
        self.assertEqual(result["error"]["kind"], "registry_changed")
        self.assertEqual(self.core.accounts["alice"].targets, {})


    async def test_update_prepare_and_staged_rotation_recovery(self):
        self.assertTrue((await self.prepare_target())["ok"])
        args = {"provision_id":"prepare","username":"corrected_bot"}
        changed = await self.call("target_update", "correct", **args)
        self.assertTrue(changed["ok"], changed)
        self.assertEqual(await self.call("target_update", "correct", **args), changed)
        self.assertEqual(self.core.accounts["alice"].targets["probe"].username, "corrected_bot")
        created = await self.call("bot_create", "create", username="corrected_bot", name="Synthetic")
        self.assertTrue(created["ok"], created)
        self.assertEqual((await self.call("target_update", "late", **args))["error"]["kind"],
                         "bot_identity_already_bound")
        path = Path(self.core.accounts["alice"].targets["probe"].token_file)
        old = read_token(path)
        with patch("telyx.lifecycle.os.replace", side_effect=OSError("synthetic rotation interruption")):
            failed = await self.call("bot_rotate", "rotate")
        self.assertEqual(failed["outcome"], "outcome_unknown", failed)
        self.assertEqual(read_token(path), old)
        stage = token_stage_path(path, "rotate")
        self.assertTrue(stage.exists())
        actions = list(self.provider.actions)
        recovered = await self.call("target_reconcile", "rotate")
        self.assertTrue(recovered["ok"], recovered)
        self.assertNotEqual(read_token(path), old)
        self.assertFalse(stage.exists())
        self.assertEqual(self.provider.actions, actions)
        self.assertTrue((await self.call("bot_inspect"))["ok"])

    async def test_cli_and_mcp_provisioning_use_same_core_and_journal(self):
        import sys
        import uvicorn
        from mcp.client import Client
        from telyx.local_api import PrivateSocket, api_app
        from telyx.mcp_adapter import make_mcp
        listener = PrivateSocket(self.state / "api.sock")
        server = uvicorn.Server(uvicorn.Config(api_app(self.core), lifespan="off",
                                                log_level="warning", access_log=False))
        task = asyncio.create_task(server.serve(sockets=[listener.sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    self.assertFalse(task.done())
                    await asyncio.sleep(.02)
            async with Client(make_mcp(self.state)) as client:
                args = {**SCOPE, "operation_id":"prepare-sdk", "username":"synthetic_bot"}
                response = (await client.call_tool("telyx_target_prepare", args)).structured_content
                self.assertTrue(response["ok"], response)
                proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "telyx.cli",
                    "--state", str(self.state), "call", "target_prepare",
                    stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                output, err = await asyncio.wait_for(proc.communicate(json.dumps(args).encode()), 10)
                self.assertEqual(proc.returncode, 0, err)
                self.assertEqual(json.loads(output), response)
                result = (await client.call_tool("telyx_target_list", {
                    "network":"test","account":"alice"})).structured_content
                self.assertEqual(result["error"]["kind"], "account_network_mismatch")
                self.assertTrue((await client.call_tool("telyx_target_remove", {
                    **SCOPE, "operation_id":"remove-sdk", "provision_id":"prepare-sdk"})).structured_content["ok"])
        finally:
            server.should_exit = True
            await asyncio.wait_for(task,10)
            listener.close()
