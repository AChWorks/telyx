# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import errno
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
from test_lifecycle import LifecycleFixture
from fixture_core import private_write, SCOPE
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
        cfg["accounts"]["alice"]["ai_access"] = {"mode":"full_management"}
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
        self.assertEqual(listed["result"]["effective_authority"]["mode"],"full_management")
        self.assertNotIn("allow_provisioning",listed["result"])
        self.assertNotIn(str(path), json.dumps(listed))
        self.provider.add("synthetic_bot")
        self.assertEqual((await self.call("identity"))["error"]["kind"], "target_provisioning_pending")
        plan={"run_id":"unprovisioned-checkpoint","steps":[
              {"id":"before","action":"checkpoint","scope":SCOPE}]}
        observed=await self.core.dispatch("scenario_run",plan)
        self.assertEqual(observed["status"],"failed",observed)
        self.assertEqual(observed["steps"][0]["response"]["error"]["kind"],"target_provisioning_pending")
        self.assertIsNone(self.core.accounts["alice"].targets["probe"].bot_id)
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
        self.assertEqual(denied["error"]["kind"], "account_management_grant_required")
        self.assertTrue((await self.prepare_target())["ok"])
        conflict = await self.call("target_prepare", "prepare", username="different_bot")
        self.assertEqual(conflict["error"]["kind"], "operation_identity_conflict")
        result = await self.call("target_remove", "wrong", provision_id="other")
        self.assertEqual(result["error"]["kind"], "target_registration_changed")
        result = await self.call("target_prepare", "other", username="different_bot")
        self.assertEqual(result["error"]["kind"], "target_alias_exists")

    async def test_unified_custom_creation_and_live_revocation(self):
        scope = {"network":"main","account":"alice"}
        full = {"mode":"full_management"}
        selected = {"mode":"custom_access","methods":["target_prepare","bot_create","target_list"]}
        async def grant(expected, value):
            response = await self.core.dispatch("operator_access_set",
                {**scope,"expected":expected,"grant":value}, trusted_caller="operator")
            self.assertTrue(response["ok"],response)
        await grant(full, {"mode":"read_only"})
        denied = await self.prepare_target()
        self.assertEqual(denied["error"]["kind"],"authority_method_denied")
        self.assertEqual(self.core.accounts["alice"].targets,{})
        await grant({"mode":"read_only"}, selected)
        prepared = await self.prepare_target()
        self.assertTrue(prepared["ok"],prepared)
        self.assertEqual((await self.call("target_remove","remove-denied",provision_id="prepare"))["error"]["kind"],
                         "authority_method_denied")
        await grant(selected, {"mode":"read_only"})
        before = list(self.provider.actions)
        rejected = await self.call("bot_create","create-denied",username="synthetic_bot",name="Synthetic")
        self.assertEqual(rejected["error"]["kind"],"authority_method_denied")
        self.assertEqual(self.provider.actions,before)
        await grant({"mode":"read_only"},selected)
        created = await self.call("bot_create","create",username="synthetic_bot",name="Synthetic")
        self.assertTrue(created["ok"],created)
        self.assertEqual(await self.call("bot_create","create",username="synthetic_bot",name="Synthetic"),created)
        self.assertNotIn("allow_provisioning",json.loads((self.state/"config.json").read_text())["accounts"]["alice"])

    async def test_custom_fixed_peer_selection_does_not_grant_unknown_target(self):
        response = await self.core.dispatch("operator_access_set",
            {"network":"main","account":"alice","expected":{"mode":"full_management"},
             "grant":{"mode":"custom_access","methods":["target_prepare"],"peer_ids":[202]}},
            trusted_caller="operator")
        self.assertTrue(response["ok"],response)
        result = await self.prepare_target()
        self.assertEqual(result["error"]["kind"],"authority_peer_unverified")
        self.assertEqual(self.core.accounts["alice"].targets,{})

    async def test_trusted_operator_provisions_without_delegated_write(self):
        response = await self.core.dispatch("operator_access_set",
            {"network":"main","account":"alice","expected":{"mode":"full_management"},
             "grant":{"mode":"read_only"}},trusted_caller="operator")
        self.assertTrue(response["ok"],response)
        prepared = await self.core.dispatch("target_prepare",
            {**SCOPE,"operation_id":"operator-prepare","username":"synthetic_bot"},trusted_caller="operator")
        self.assertTrue(prepared["ok"],prepared)
        self.assertEqual((await self.call("bot_create","denied",username="synthetic_bot",name="Synthetic"))["error"]["kind"],
                         "authority_method_denied")
        created = await self.core.dispatch("bot_create",
            {**SCOPE,"operation_id":"operator-create","username":"synthetic_bot","name":"Synthetic"},trusted_caller="operator")
        self.assertTrue(created["ok"],created)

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
        data["accounts"]["alice"]["ai_access"] = {"mode":"read_only"}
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

    async def restart(self):
        await self.core.close()
        self.core = self.make_core()

    async def test_uncertain_creation_recovery_survives_removed_alias_and_restart(self):
        self.assertTrue((await self.prepare_target())["ok"])
        original = Path(self.core.accounts["alice"].targets["probe"].token_file)
        # Native create and private stage succeeded; identity readback lost.
        with patch.object(self.core.lifecycle, "verified_bot", side_effect=OSError(errno.EIO, "synthetic")):
            unknown = await self.call("bot_create", "create", username="synthetic_bot", name="Synthetic")
        self.assertEqual(unknown["progress"], "created_token_staged")
        stage = token_stage_path(original, "create")
        self.assertTrue(stage.exists())
        self.assertFalse(original.exists())
        self.assertIsNone(self.core.journal.binding(
            json.dumps(["main", "alice", ["target", "probe"]], separators=(",", ":"))))
        self.assertTrue((await self.call("target_remove", "remove", provision_id="prepare"))["ok"])
        self.assertEqual(await self.call("operation", "create"), unknown)
        await self.restart()
        restored = await self.call("target_prepare", "restore", target="replacement", username="@SYNTHETIC_BOT")
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(restored["result"]["recovery_operation_id"], "create")
        self.assertEqual(Path(self.core.accounts["alice"].targets["replacement"].token_file), original)
        actions = list(self.provider.actions)
        duplicate = await self.call("bot_create", "second", target="replacement",
                                    username="synthetic_bot", name="Synthetic")
        self.assertEqual(duplicate["error"]["kind"], "creation_requires_reconciliation")
        self.assertEqual(duplicate["error"]["operation_id"], "create")
        self.assertEqual(self.provider.actions, actions)
        recovered = await self.call("target_reconcile", "create", target="replacement")
        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual(self.provider.actions, actions)
        self.assertTrue(original.exists())
        self.assertFalse(stage.exists())
        self.assertTrue((await self.call("bot_inspect", target="replacement"))["ok"])
        await self.restart()
        self.assertTrue((await self.call("target_reconcile", "create", target="replacement"))["ok"])
        self.assertEqual(self.provider.actions, actions)
        self.assertEqual((await self.call("operation", "create"))["outcome"], "outcome_unknown")

    async def test_cross_layout_uncertain_creation_recovery(self):
        from telyx.backup import create, restore, verify
        self.assertTrue((await self.prepare_target())["ok"])
        original=Path(self.core.accounts["alice"].targets["probe"].token_file)
        with patch.object(self.core.lifecycle,"verified_bot",side_effect=OSError(errno.EIO,"synthetic")):
            unknown=await self.call("bot_create","create",username="synthetic_bot",name="Synthetic")
        self.assertEqual(unknown["progress"],"created_token_staged")
        original_stage=token_stage_path(original,"create")
        self.assertTrue(original_stage.exists())
        self.assertTrue((await self.call("target_remove","remove",provision_id="prepare"))["ok"])
        await self.core.close()
        self.core=None
        with tempfile.TemporaryDirectory() as tmp:
            archive=Path(tmp)/"snapshot"
            new=Path(tmp)/"new-state"
            create(self.state,archive)
            result=restore(new,archive)["result"]
            self.assertTrue(result["layout_changed"])
            original_state=self.state
            self.state=new
            path=new/original.relative_to(original_state)
            stage=token_stage_path(path,"create")
            self.assertTrue(stage.exists())
            self.assertFalse((new/original_stage.relative_to(original_state)).exists())
            self.assertTrue(original_stage.exists())
            self.assertTrue(verify(archive)["ok"])
            self.core=self.make_core()
            actions=list(self.provider.actions)
            try:
                prior=await self.call("operation","create")
                self.assertEqual(prior["outcome"],"outcome_unknown")
                self.assertEqual(prior["intent"]["credential"],
                                 {"destination":str(path),"staged":str(stage)})
                prefix=result["new_id_prefix"]
                recovered=await self.call("target_prepare",prefix+"restore",
                                          target="replacement",username="synthetic_bot")
                self.assertTrue(recovered["ok"],recovered)
                self.assertEqual(recovered["result"]["recovery_operation_id"],"create")
                self.assertEqual(Path(self.core.accounts["alice"].targets["replacement"].token_file),path)
                result=await self.call("target_reconcile","create",target="replacement")
                self.assertTrue(result["ok"],result)
                self.assertTrue(path.exists())
                self.assertFalse(stage.exists())
                self.assertEqual(self.provider.actions,actions)
            finally:
                await self.core.close()
                self.core=None
                self.state=original_state

    async def test_cross_layout_retains_exact_committed_registry_evidence(self):
        from telyx.backup import create, restore
        from telyx.config import atomic_write, registry_bytes
        def replaced(state,candidate):
            atomic_write(state/"config.json",registry_bytes(candidate))
            raise OSError(errno.EIO,"synthetic directory sync failure")
        with (patch("telyx.registry.publish_registry",side_effect=replaced),
              patch("telyx.registry.sync_directory",side_effect=OSError(errno.EIO,"synthetic"))):
            failed=await self.prepare_target()
        self.assertEqual(failed["error"]["kind"],"registry_commit_unconfirmed",failed)
        await self.core.close()
        self.core=None
        with tempfile.TemporaryDirectory() as tmp:
            archive=Path(tmp)/"snapshot"
            new=Path(tmp)/"new-state"
            create(self.state,archive)
            restore(new,archive)
            original=self.state
            self.state=new
            self.core=self.make_core()
            try:
                before=(new/"config.json").read_bytes()
                result=await self.prepare_target()
                self.assertTrue(result["ok"],result)
                self.assertEqual(result["progress"],"registry_committed")
                self.assertEqual(result["intent"]["registry_transaction"]["original_after"],
                                 failed["intent"]["registry_transaction"]["after"])
                self.assertEqual((new/"config.json").read_bytes(),before)
                self.assertFalse(self.provider.actions)
            finally:
                await self.core.close()
                self.core=None
                self.state=original

    async def test_creation_lost_acknowledgement_preserves_intent_without_token(self):
        self.assertTrue((await self.prepare_target())["ok"])
        original = self.core.accounts["alice"].targets["probe"].token_file
        self.provider.overrides["username"] = "synthetic lost acknowledgement"
        unknown = await self.call("bot_create", "create", username="synthetic_bot", name="Synthetic")
        self.assertEqual(unknown["progress"], "create_username_intent")
        self.assertIn("synthetic_bot", self.provider.bots)
        self.assertTrue((await self.call("target_remove", "remove", provision_id="prepare"))["ok"])
        await self.restart()
        restored = await self.call("target_prepare", "restore", target="replacement", username="synthetic_bot")
        self.assertEqual(restored["result"]["recovery_operation_id"], "create")
        self.assertEqual(self.core.accounts["alice"].targets["replacement"].token_file, original)
        actions = list(self.provider.actions)
        result = await self.call("target_reconcile", "create", target="replacement")
        self.assertEqual(result["error"]["kind"], "creation_credential_unavailable")
        result = await self.call("bot_create", "new", target="replacement", username="synthetic_bot", name="Synthetic")
        self.assertEqual(result["error"]["kind"], "creation_requires_reconciliation")
        self.assertEqual(self.provider.actions, actions)
        # A different real identity and network do not inherit this intent.
        await self.core.close()
        cfg = json.loads((self.state/"config.json").read_text())
        cfg["accounts"]["bob"]["ai_access"] = {"mode":"full_management"}
        cfg["accounts"]["bob"]["targets"] = {}
        private_write(self.state/"config.json", cfg)
        self.core = self.make_core()
        self.core.sessions["bob"].user_id = 102
        independent = await self.call("target_prepare", "independent-user", account="bob",
                                      username="synthetic_bot")
        self.assertTrue(independent["ok"], independent)
        self.assertNotIn("recovery_operation_id", independent["result"])
        self.assertNotEqual(self.core.accounts["bob"].targets["probe"].token_file, original)
        denied = await self.call("target_reconcile", "create", account="bob")
        self.assertEqual(denied["error"]["kind"], "operation_identity_conflict")
        await self.core.close()
        cfg = json.loads((self.state/"config.json").read_text())
        cfg["accounts"]["bob"]["targets"] = {}
        cfg["accounts"]["bob"]["network"] = "test"
        private_write(self.state/"config.json", cfg)
        self.core = self.make_core()
        independent = await self.call("target_prepare", "independent-test", account="bob", network="test",
                                      target="probe", username="synthetic_bot")
        self.assertTrue(independent["ok"], independent)
        self.assertNotIn("recovery_operation_id", independent["result"])
        self.assertNotEqual(self.core.accounts["bob"].targets["probe"].token_file, original)
        denied = await self.call("target_reconcile", "create", account="bob", network="test")
        self.assertEqual(denied["error"]["kind"], "operation_identity_conflict")
        # Unrelated bot on the original account remains usable.
        self.assertTrue((await self.call("target_prepare", "unrelated", target="other", username="other_bot"))["ok"])
        self.provider.overrides.clear()
        self.assertTrue((await self.call("bot_create", "unrelated-create", target="other",
                                         username="other_bot", name="Other"))["ok"])

    async def test_creation_recovery_uses_verified_user_not_account_alias(self):
        self.assertTrue((await self.prepare_target())["ok"])
        original = self.core.accounts["alice"].targets["probe"].token_file
        with patch.object(self.core.lifecycle, "verified_bot", side_effect=OSError(errno.EIO, "synthetic")):
            failed = await self.call("bot_create", "create", username="synthetic_bot", name="Synthetic")
        self.assertEqual(failed["progress"], "created_token_staged")
        self.assertTrue((await self.call("target_remove", "remove", provision_id="prepare"))["ok"])
        await self.core.close()
        cfg = json.loads((self.state/"config.json").read_text())
        cfg["accounts"]["bob"]["ai_access"] = {"mode":"full_management"}
        cfg["accounts"]["bob"]["targets"] = {}
        private_write(self.state/"config.json", cfg)
        self.core = self.make_core()
        restored = await self.call("target_prepare", "restore", account="bob",
                                   target="replacement", username="synthetic_bot")
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(restored["result"]["recovery_operation_id"], "create")
        self.assertEqual(self.core.accounts["bob"].targets["replacement"].token_file, original)
        actions = list(self.provider.actions)
        recovered = await self.call("target_reconcile", "create", account="bob", target="replacement")
        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual(self.provider.actions, actions)

    async def test_creation_verified_before_publication_can_restore_original_alias(self):
        self.assertTrue((await self.prepare_target())["ok"])
        path = self.core.accounts["alice"].targets["probe"].token_file
        with patch.object(self.core.registry, "promote", side_effect=OSError(errno.EIO, "synthetic")):
            unknown = await self.call("bot_create", "create", username="synthetic_bot", name="Synthetic")
        self.assertEqual(unknown["progress"], "creation_verified")
        self.assertTrue(Path(path).exists())
        self.assertTrue((await self.call("target_remove", "remove", provision_id="prepare"))["ok"])
        await self.restart()
        restored = await self.call("target_prepare", "restore", username="synthetic_bot")
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(restored["result"]["recovery_operation_id"], "create")
        self.assertEqual(self.core.accounts["alice"].targets["probe"].token_file, path)
        actions = list(self.provider.actions)
        self.assertTrue((await self.call("target_reconcile", "create"))["ok"])
        self.assertEqual(self.provider.actions, actions)

    async def test_local_prepare_before_allocation_and_publication_exact_retry(self):
        from telyx.operator_credentials import CredentialFiles
        for target, operation, failing in (
                ("probe", "allocate", "telyx.operator_credentials.CredentialFiles.prepare_bot_token"),
                ("other", "publish", "telyx.registry.publish_registry")):
            with self.subTest(stage=operation):
                before = (self.state/"config.json").read_bytes()
                path = CredentialFiles(self.state).planned_bot_token(operation)
                with patch(failing, side_effect=OSError(errno.ENOSPC, "synthetic")):
                    failed = await self.call("target_prepare", operation, target=target,
                                             username=target+"_bot")
                self.assertEqual(failed["error"]["kind"], "registry_commit_not_applied", failed)
                self.assertEqual(failed["registry_failure"]["errno"], errno.ENOSPC)
                self.assertEqual((self.state/"config.json").read_bytes(), before)
                self.assertNotIn(target, self.core.accounts["alice"].targets)
                # Inspection is readback only, not another local effect.
                self.assertEqual(await self.call("operation", operation, target=target), failed)
                await self.restart()
                retry = await self.call("target_prepare", operation, target=target,
                                        username=target+"_bot")
                self.assertTrue(retry["ok"], retry)
                self.assertEqual(retry["registry_failure"], failed["registry_failure"])
                self.assertEqual(self.core.accounts["alice"].targets[target].token_file, str(path))
                self.assertFalse(path.exists())
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
                self.assertEqual(await self.call("operation", operation, target=target), retry)
        self.assertEqual(len(list((self.state/"credentials"/"bot-tokens").iterdir())), 2)
        self.assertFalse(self.provider.actions)

    async def test_local_publication_after_replace_before_sync_and_restart(self):
        from telyx.config import atomic_write, registry_bytes
        def replaced(state, candidate):
            atomic_write(state/"config.json", registry_bytes(candidate))
            raise OSError(errno.EIO, "synthetic directory sync failure")
        with (patch("telyx.registry.publish_registry", side_effect=replaced),
              patch("telyx.registry.sync_directory", side_effect=OSError(errno.EIO, "synthetic"))):
            failed = await self.prepare_target()
        self.assertEqual(failed["error"]["kind"], "registry_commit_unconfirmed", failed)
        self.assertEqual(failed["registry_failure"]["stage"], "registry_publish")
        self.assertIn("probe", self.core.accounts["alice"].targets)
        before = (self.state/"config.json").read_bytes()
        await self.restart()
        result = await self.prepare_target()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["progress"], "registry_committed")
        self.assertEqual(result["registry_failure"], failed["registry_failure"])
        self.assertEqual((self.state/"config.json").read_bytes(), before)
        self.assertFalse(self.provider.actions)

    async def test_local_update_remove_replay_and_conflicting_registry(self):
        self.assertTrue((await self.prepare_target())["ok"])
        for method, op, args in (
            ("target_update","update",{"provision_id":"prepare","username":"updated_bot"}),
            ("target_remove","remove",{"provision_id":"prepare"})):
            with self.subTest(method=method):
                before = (self.state/"config.json").read_bytes()
                with patch("telyx.registry.publish_registry", side_effect=OSError(errno.EIO,"synthetic")):
                    failed = await self.call(method,op,**args)
                self.assertEqual(failed["error"]["commit_state"],"not_applied")
                self.assertEqual((self.state/"config.json").read_bytes(),before)
                await self.restart()
                result = await self.call(method,op,**args)
                self.assertTrue(result["ok"],result)
                self.assertEqual(result["registry_failure"],failed["registry_failure"])
        self.assertNotIn("probe",self.core.accounts["alice"].targets)
        with patch("telyx.registry.publish_registry",side_effect=OSError(errno.EIO,"synthetic")):
            failed = await self.call("target_prepare","old",username="old_bot")
        self.assertEqual(failed["error"]["commit_state"],"not_applied")
        self.assertTrue((await self.call("target_prepare","new",username="new_bot"))["ok"])
        self.assertTrue((await self.call("target_remove","remove-new",provision_id="new"))["ok"])
        # The content can be identical again after a deliberate edit, but
        # its original file-version precondition is no longer true.
        await self.restart()
        conflict = await self.call("target_prepare","old",username="old_bot")
        self.assertEqual(conflict["error"]["kind"],"registry_transaction_conflict",conflict)
        self.assertNotIn("probe",self.core.accounts["alice"].targets)
        self.assertFalse(self.provider.actions)

    async def test_local_finalization_failure_preserves_commit_through_later_removal(self):
        with patch.object(self.core.journal,"finish",side_effect=OSError(errno.EIO,"synthetic")):
            first = await self.prepare_target()
        self.assertEqual(first["error"]["kind"],"journal_write_failed")
        self.assertTrue((await self.call("target_remove","remove",provision_id="prepare"))["ok"])
        await self.restart()
        result = await self.prepare_target()
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["progress"],"registry_committed")
        self.assertEqual(result["registry_failure"], first["error"])
        self.assertNotIn("probe",self.core.accounts["alice"].targets)
        self.assertFalse(self.provider.actions)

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
