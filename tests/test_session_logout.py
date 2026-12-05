# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exact current-session identity and operator-only native logout lifecycle."""
import asyncio
import hashlib
import json
import tempfile
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from telethon import errors,functions,types

from telyx.config import FileLease,TelyxError,registry_bytes,validate_registry
from telyx.core import Core
from telyx.local_api import request,verify_response,ResponseMismatch,api_app,run_private_http
from telyx.models import CORE_METHODS
from telyx.scenario import SCENARIO_ACTIONS
from telyx.store import binding_scope
from telyx.surface import PUBLIC_METHODS
from telyx.telegram import TelegramAccount
from fixture_core import config,private_write

METHOD="operator_session_logout"
ALICE={"network":"main","account":"alice"}
BOB={"network":"test","account":"bob"}
NOW=datetime(2026,12,4,tzinfo=timezone.utc)
FUTURE_TOKEN=b"synthetic-private-future-token"


class NativeLogoutSession(TelegramAccount):
    """Real adapter retirement/ownership with only synthetic provider I/O."""
    def __init__(self,*args):
        super().__init__(*args)
        self.fake=AsyncMock()
        self.fake.session.auth_key=SimpleNamespace(key_id=1234567890123456)
        self.fake.is_connected=lambda:True
        self.fake.get_me.side_effect=lambda:types.User(101,is_self=True) if self.authorized else None
        self.fake.side_effect=self.native
        self.authorized=True
        self.user_id=101
        self.current_hash=0
        self.other_hash=422
        self.mode="normal"
        self.submissions=0
        self.entered=asyncio.Event()
        self.release=asyncio.Event()
        self.release.set()
        self.calls=[]

    def device(self,hash_,current=False):
        return types.Authorization(hash_,"Synthetic device","Linux","1",111,
            "Synthetic app","1",NOW,NOW,"192.0.2.1","Private country","Private region",
            current=current)

    async def _connect_locked(self):
        await self._finish_retirement()
        if not self.authorized:
            self.invalidate("user")
            raise TelyxError("authorized_user_required")
        self.bind("user",self.user_id)
        self.client=self.fake

    async def native(self,req):
        bytes(req)
        self.calls.append(type(req))
        if isinstance(req,functions.account.GetAuthorizationsRequest):
            if not self.authorized:
                raise errors.AuthKeyUnregisteredError(req)
            return types.account.Authorizations(180,[self.device(self.current_hash,True),
                                                     self.device(self.other_hash)])
        if isinstance(req,functions.auth.LogOutRequest):
            self.submissions+=1
            self.entered.set()
            await self.release.wait()
            if self.mode=="rejected":
                raise errors.FloodWaitError(req,capture=7)
            if self.mode=="lost":
                self.authorized=False
                raise ConnectionResetError()
            if self.mode=="negative_ack":
                return True
            self.authorized=False
            return types.auth.LoggedOut(future_auth_token=FUTURE_TOKEN)
        raise AssertionError(type(req))


class SessionLogoutTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.state=Path(self.temp.name)
        config(self.state)
        path=self.state/"config.json"
        data=json.loads(path.read_text())
        # A fully delegated grant is not permission for private lifecycle.
        data["accounts"]["alice"]["ai_access"]={"mode":"full_management"}
        data["accounts"]["bob"]["ai_access"]={"mode":"full_management"}
        private_write(path,data)
        self.core=Core(self.state,adapter=NativeLogoutSession)
        self.alice=self.core.sessions["alice"]
        self.bob=self.core.sessions["bob"]

    async def asyncTearDown(self):
        await self.core.close()
        self.temp.cleanup()

    async def call(self,method,scope=ALICE,*,operator=True,**fields):
        return await self.core.dispatch(method,{**scope,**fields},
                                        trusted_caller="operator" if operator else "delegated")

    async def inventory(self,scope=ALICE):
        result=await self.call("account_authorizations_list",scope,kind="session")
        self.assertTrue(result["ok"],result)
        return result["result"]["authorizations"]

    async def selected(self,scope=ALICE):
        return next(row["authorization_ref"] for row in await self.inventory(scope) if row["current"])

    async def test_current_ref_tracks_actual_key_not_zero_hash_and_other_refs_stay_stable(self):
        before=await self.inventory()
        self.alice.fake.session.auth_key.key_id+=1
        after=await self.inventory()
        self.assertNotEqual(before[0]["authorization_ref"],after[0]["authorization_ref"])
        self.assertEqual(before[1],after[1])
        self.assertNotIn(str(self.alice.fake.session.auth_key.key_id),json.dumps(after))
        result=await self.call("account_authorization_set",operator=False,
            operation_id="stale-patch",authorization_ref=before[0]["authorization_ref"],
            call_requests_disabled=True)
        self.assertEqual(result["error"]["kind"],"authorization_reference_not_found")
        self.assertNotIn(functions.account.ChangeAuthorizationSettingsRequest,self.alice.calls)
        self.alice.other_hash=0
        result=await self.call("account_authorizations_list",kind="session")
        self.assertEqual(result["error"]["kind"],"authorization_identity_unconfirmed")
        self.assertEqual(self.alice.submissions,0)

    async def test_inventory_does_not_bind_response_to_a_reconnected_key(self):
        old=await self.selected()
        original=self.alice.native
        async def changed(req):
            response=await original(req)
            if isinstance(req,functions.account.GetAuthorizationsRequest):
                self.alice.fake.session.auth_key.key_id+=1
            return response
        self.alice.fake.side_effect=changed
        inventory=await self.call("account_authorizations_list",kind="session")
        self.assertEqual(inventory["error"]["kind"],"authorization_reference_changed")
        result=await self.call(METHOD,operation_id="changed-during-read",
                               authorization_ref=old)
        self.assertEqual(result["error"]["kind"],"authorization_reference_changed")
        self.assertEqual(self.alice.submissions,0)
        self.alice.fake.side_effect=original
        self.assertNotEqual(await self.selected(),old)

    async def test_private_scope_and_exact_selection(self):
        rows=await self.inventory()
        for catalog in (PUBLIC_METHODS,CORE_METHODS,SCENARIO_ACTIONS):
            self.assertNotIn(METHOD,catalog)
        result=await self.call(METHOD,operator=False,operation_id="denied",
                               authorization_ref=rows[0]["authorization_ref"])
        self.assertEqual(result["error"]["kind"],"operator_required")
        result=await self.call(METHOD,operation_id="other-device",
                               authorization_ref=rows[1]["authorization_ref"])
        self.assertEqual(result["error"]["kind"],"current_session_required")
        result=await self.call(METHOD,BOB,operation_id="wrong-actor",
                               authorization_ref=rows[0]["authorization_ref"])
        self.assertEqual(result["error"]["kind"],"authorization_reference_not_found")
        result=await self.call(METHOD,operation_id="stale",
                               authorization_ref="0"*64)
        self.assertEqual(result["error"]["kind"],"authorization_reference_not_found")
        self.assertEqual(self.alice.submissions,0)
        self.assertEqual(self.bob.submissions,0)
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM operations").fetchone()[0],0)

    async def test_acknowledged_logout_retains_files_registry_and_private_replay(self):
        ref=await self.selected()
        raw=(self.state/"config.json").read_bytes()
        old_session=(self.state/"alice.session").stat()
        bob_before=self.bob
        p={"operation_id":"logout","authorization_ref":ref}
        result=await self.call(METHOD,**p)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["outcome"],"confirmed")
        self.assertEqual(result["progress"]["stage"],"native_logout_acknowledged")
        self.assertTrue(result["result"]["remote_logout_acknowledged"])
        self.assertTrue(result["result"]["identity_invalidated"])
        self.assertTrue(result["result"]["local_disconnect_confirmed"])
        self.assertEqual((self.state/"config.json").read_bytes(),raw)
        self.assertEqual((self.state/"alice.session").stat().st_ino,old_session.st_ino)
        self.assertIs(self.core.sessions["bob"],bob_before)
        self.assertIsNone(self.alice.client)
        self.assertIsNone(self.alice._retiring_client)
        self.alice.fake.disconnect.assert_awaited_once()
        self.alice.fake.log_out.assert_not_awaited()
        self.assertEqual(self.core.journal.binding(binding_scope("main","alice","user"))[2],1)
        with self.assertRaisesRegex(TelyxError,"session_owner_active"):
            FileLease(self.state/"alice.session")
        self.assertEqual(await self.call(METHOD,**p),result)
        self.assertEqual(await self.call("account_operation",operation_id="logout"),result)
        hidden=await self.call("account_operation",operator=False,operation_id="logout")
        self.assertEqual(hidden["error"]["kind"],"operator_required")
        self.assertNotIn(FUTURE_TOKEN.decode(),json.dumps(result))
        raw_record=self.core.journal.db.execute("SELECT response,intent FROM operations WHERE id='logout'").fetchone()
        self.assertNotIn(FUTURE_TOKEN.decode(),str(raw_record))
        self.assertEqual(self.alice.submissions,1)
        self.assertTrue((await self.call("account_identity",BOB))["ok"])
        self.assertEqual((await self.call("account_identity"))["error"]["kind"],"authorized_user_required")

    async def test_lost_effect_and_wrong_ack_not_confirmed_or_retried(self):
        for mode in ("lost","negative_ack","rejected"):
            self.alice.authorized=True
            self.alice.mode=mode
            ref=await self.selected()
            p={"operation_id":mode,"authorization_ref":ref}
            previous=self.alice.submissions
            result=await self.call(METHOD,**p)
            self.assertEqual(result["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown",result)
            self.assertEqual(result["progress"]["stage"],"native_logout_intent")
            self.assertIsNone(self.alice.client)
            self.assertEqual(await self.call(METHOD,**p),result)
            self.assertEqual(self.alice.submissions,previous+1)
        await self.core.close()
        self.core=Core(self.state,adapter=NativeLogoutSession)
        for mode in ("lost","negative_ack","rejected"):
            replay=await self.call("account_operation",operation_id=mode)
            self.assertEqual(replay["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown")
        self.assertEqual(self.core.sessions["alice"].calls,[])

    async def test_disconnect_failure_preserves_ack_and_owner_for_retirement(self):
        ref=await self.selected()
        self.alice.fake.disconnect.side_effect=OSError("synthetic private diagnostic")
        p={"operation_id":"close-failed","authorization_ref":ref}
        result=await self.call(METHOD,**p)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["remote_logout_acknowledged"])
        self.assertFalse(result["result"]["local_disconnect_confirmed"])
        self.assertEqual(result["result"]["cleanup_error"]["kind"],"session_close_failed")
        self.assertNotIn("synthetic private diagnostic",json.dumps(result))
        self.assertIs(self.alice._retiring_client,self.alice.fake)
        with self.assertRaisesRegex(TelyxError,"session_owner_active"):
            FileLease(self.state/"alice.session")
        self.assertEqual(await self.call(METHOD,**p),result)
        self.assertEqual(self.alice.submissions,1)
        self.alice.fake.disconnect.side_effect=None
        await self.alice.close()
        self.assertIsNone(self.alice._retiring_client)

    async def test_cancellation_and_concurrent_owner_transitions(self):
        ref=await self.selected()
        self.alice.release.clear()
        p={"operation_id":"cancelled-client","authorization_ref":ref}
        caller=asyncio.create_task(self.call(METHOD,**p))
        try:
            await asyncio.wait_for(self.alice.entered.wait(),5)
            caller.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await caller
            pending=await self.call(METHOD,**p)
            self.assertEqual(pending["outcome"],"pending")
            self.assertEqual((await self.call(METHOD,operation_id="another",authorization_ref=ref))["error"]["kind"],"account_busy")
            self.assertEqual((await self.call("account_identity"))["error"]["kind"],"account_busy")
            self.assertTrue((await self.call("account_identity",BOB))["ok"])
            raw=(self.state/"config.json").read_bytes()
            candidate=validate_registry(json.loads(raw))
            del candidate.accounts["alice"]
            removed=await self.call("operator_account_remove",
                expected_registry_sha256=hashlib.sha256(raw).hexdigest(),
                desired_registry_sha256=hashlib.sha256(registry_bytes(candidate)).hexdigest())
            self.assertEqual(removed["error"]["kind"],"account_busy")
            self.assertEqual(self.alice.submissions,1)
        finally:
            self.alice.release.set()
            if self.core.mutations:
                await asyncio.gather(*list(self.core.mutations.values()))
            await asyncio.sleep(0)
        confirmed=await self.call(METHOD,**p)
        self.assertTrue(confirmed["ok"],confirmed)
        self.assertFalse(self.core.changing_accounts)
        self.assertFalse(self.core.scope_activity)

    async def test_durable_before_submission_and_ack_after_progress_failure(self):
        ref=await self.selected()
        progress=self.core.journal.progress
        def before(op_id,value):
            if value["stage"]=="native_logout_intent":
                raise OSError("synthetic write failure")
            return progress(op_id,value)
        with patch.object(self.core.journal,"progress",side_effect=before):
            blocked=await self.call(METHOD,operation_id="before",authorization_ref=ref)
        self.assertEqual(blocked["outcome"],"outcome_unknown")
        self.assertEqual(blocked["error"]["kind"],"logout_intent_unconfirmed")
        self.assertFalse(blocked["error"]["logout_submitted"])
        self.assertEqual(self.alice.submissions,0)
        def after(op_id,value):
            if value["stage"]=="native_logout_acknowledged":
                raise OSError("synthetic write failure")
            return progress(op_id,value)
        with patch.object(self.core.journal,"progress",side_effect=after):
            result=await self.call(METHOD,operation_id="after",authorization_ref=ref)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["remote_logout_acknowledged"])
        self.assertEqual(result["result"]["local_evidence_error"]["kind"],"journal_write_failed")
        self.assertEqual(self.alice.submissions,1)

    async def test_native_ack_recovery_after_finalize_failure_and_restart(self):
        ref=await self.selected()
        p={"operation_id":"finalize-failed","authorization_ref":ref}
        with patch.object(self.core.journal,"finish",side_effect=OSError("synthetic")):
            unknown=await self.call(METHOD,**p)
        self.assertEqual(unknown["outcome"],"outcome_unknown")
        self.assertEqual(unknown["error"]["kind"],"journal_write_failed")
        self.assertEqual(self.alice.submissions,1)
        # Model loss of volatile receipts before a restart. The durable
        # ack alone must recover the effect, not infer cleanup completion.
        self.core.unfinalized.clear()
        await self.core.close()
        self.core=Core(self.state,adapter=NativeLogoutSession)
        recovered=await self.call(METHOD,**p)
        self.assertTrue(recovered["ok"],recovered)
        self.assertNotIn("error",recovered)
        self.assertEqual(recovered["result"]["recovered_from"],"durable_native_ack")
        self.assertTrue(recovered["result"]["remote_logout_acknowledged"])
        self.assertTrue(recovered["result"]["local_cleanup_requires_inspection"])
        self.assertFalse(recovered["result"]["local_disconnect_confirmed"])
        self.assertEqual(recovered["progress"]["stage"],"native_logout_acknowledged")
        self.assertEqual(await self.call("account_operation",operation_id=p["operation_id"]),recovered)
        self.assertEqual(self.core.sessions["alice"].submissions,0)
        self.assertEqual(self.core.sessions["alice"].calls,[])

    async def test_ack_recovery_after_layout_restore_retains_historical_only(self):
        from telyx.backup import create,restore
        ref=await self.selected()
        p={"operation_id":"before-layout","authorization_ref":ref}
        with patch.object(self.core.journal,"finish",side_effect=OSError("synthetic")):
            self.assertFalse((await self.call(METHOD,**p))["ok"])
        self.core.unfinalized.clear()
        await self.core.close()
        with tempfile.TemporaryDirectory() as outside:
            archive=Path(outside)/"snapshot"
            target=Path(outside)/"relocated"
            self.assertTrue(create(self.state,archive)["ok"])
            self.assertTrue(restore(target,archive)["ok"])
            relocated=Core(target,adapter=NativeLogoutSession)
            try:
                result=await relocated.dispatch(METHOD,{**ALICE,**p},trusted_caller="operator")
                self.assertTrue(result["ok"],result)
                self.assertEqual(result["result"]["recovered_from"],"durable_native_ack")
                self.assertEqual(relocated.sessions["alice"].calls,[])
                inventory=await relocated.dispatch("account_authorizations_list",
                    {**ALICE,"kind":"session"},trusted_caller="operator")
                self.assertTrue(inventory["ok"],inventory)
                current=next(row["authorization_ref"] for row in inventory["result"]["authorizations"] if row["current"])
                self.assertNotEqual(current,ref)
                prefix=relocated.journal.replay_policy()["new_id_prefix"]
                stale=await relocated.dispatch(METHOD,{**ALICE,"operation_id":prefix+"stale",
                    "authorization_ref":ref},trusted_caller="operator")
                self.assertEqual(stale["error"]["kind"],"authorization_reference_not_found")
                self.assertEqual(relocated.sessions["alice"].submissions,0)
            finally:
                await relocated.close()

    async def test_retained_logout_replays_after_verified_same_actor_replacement(self):
        ref=await self.selected()
        p={"operation_id":"old-authorization","authorization_ref":ref}
        original=await self.call(METHOD,**p)
        self.assertTrue(original["ok"],original)
        replacement=self.state/"replacement.session"
        replacement.touch(mode=0o600)
        raw=(self.state/"config.json").read_bytes()
        cfg=validate_registry(json.loads(raw))
        cfg.accounts["alice"].session_file=replacement.name
        fields={"session_file":replacement.name,"expected_user_id":None,
                "expected_registry_sha256":hashlib.sha256(raw).hexdigest(),
                "desired_registry_sha256":hashlib.sha256(registry_bytes(cfg)).hexdigest()}
        adopted=await self.call("operator_account_replace_session",**fields)
        self.assertTrue(adopted["ok"],adopted)
        self.assertNotEqual(await self.selected(),ref)
        self.assertEqual(await self.call(METHOD,**p),original)
        stale=await self.call(METHOD,operation_id="new-id-old-ref",authorization_ref=ref)
        self.assertEqual(stale["error"]["kind"],"authorization_reference_not_found")
        self.assertEqual(self.core.sessions["alice"].submissions,0)
        delegated=await self.call("account_operation_list",operator=False)
        self.assertTrue(delegated["ok"],delegated)
        self.assertNotIn(p["operation_id"],json.dumps(delegated["result"]))
        private=await self.call("account_operation_list")
        self.assertTrue(private["ok"],private)
        self.assertIn(p["operation_id"],json.dumps(private["result"]))
        self.assertTrue((self.state/"alice.session").exists())
        self.assertTrue(replacement.exists())

    async def test_volatile_receipt_reconciles_when_both_ack_and_finish_writes_fail(self):
        ref=await self.selected()
        p={"operation_id":"both-writes-failed","authorization_ref":ref}
        progress=self.core.journal.progress
        def failed_progress(op_id,value):
            if value["stage"]=="native_logout_acknowledged":
                raise OSError("synthetic")
            return progress(op_id,value)
        with patch.object(self.core.journal,"finish",side_effect=OSError("synthetic")), \
             patch.object(self.core.journal,"progress",side_effect=failed_progress):
            unknown=await self.call(METHOD,**p)
            self.assertEqual(unknown["outcome"],"outcome_unknown")
            self.assertNotIn("logout_receipt",unknown)
            still_unknown=await self.call(METHOD,**p)
            self.assertEqual(still_unknown["outcome"],"outcome_unknown")
            self.assertNotIn("logout_receipt",still_unknown)
        recovered=await self.call(METHOD,**p)
        self.assertTrue(recovered["ok"],recovered)
        self.assertTrue(recovered["result"]["local_disconnect_confirmed"])
        self.assertTrue(recovered["result"]["identity_invalidated"])
        self.assertEqual(recovered["result"]["local_evidence_error"]["kind"],"journal_write_failed")
        self.assertEqual(self.core.unfinalized,{})
        self.assertEqual(self.alice.submissions,1)

    async def test_no_durable_receipt_after_process_loss_stays_unknown(self):
        ref=await self.selected()
        p={"operation_id":"lost-volatile-receipt","authorization_ref":ref}
        progress=self.core.journal.progress
        def failed_progress(op_id,value):
            if value["stage"]=="native_logout_acknowledged":
                raise OSError("synthetic")
            return progress(op_id,value)
        with patch.object(self.core.journal,"finish",side_effect=OSError("synthetic")), \
             patch.object(self.core.journal,"progress",side_effect=failed_progress):
            self.assertFalse((await self.call(METHOD,**p))["ok"])
        self.core.unfinalized.clear()
        await self.core.close()
        self.core=Core(self.state,adapter=NativeLogoutSession)
        result=await self.call(METHOD,**p)
        self.assertEqual(result["outcome"],"outcome_unknown")
        self.assertEqual(result["progress"]["stage"],"native_logout_intent")
        self.assertEqual(self.core.sessions["alice"].calls,[])

    async def test_exact_acknowledgement_after_committed_finalize_error(self):
        ref=await self.selected()
        p={"operation_id":"committed-finalize","authorization_ref":ref}
        finish=self.core.journal.finish
        def committed_then_error(op_id,value):
            finish(op_id,value)
            raise OSError("synthetic")
        with patch.object(self.core.journal,"finish",side_effect=committed_then_error):
            unknown=await self.call(METHOD,**p)
        self.assertEqual(unknown["outcome"],"outcome_unknown")
        recovered=await self.call(METHOD,**p)
        self.assertTrue(recovered["ok"],recovered)
        self.assertTrue(recovered["result"]["local_disconnect_confirmed"])
        self.assertTrue(recovered["result"]["identity_invalidated"])
        self.assertNotIn("local_cleanup_requires_inspection",recovered["result"])
        self.assertEqual(self.core.unfinalized,{})
        self.assertEqual(self.alice.submissions,1)

    async def test_shutdown_preserves_committed_ack_even_when_progress_write_failed(self):
        ref=await self.selected()
        p={"operation_id":"shutdown-committed","authorization_ref":ref}
        finish=self.core.journal.finish
        progress=self.core.journal.progress
        def committed_then_error(op_id,value):
            finish(op_id,value)
            raise OSError("synthetic")
        def failed_progress(op_id,value):
            if value["stage"]=="native_logout_acknowledged":
                raise OSError("synthetic")
            return progress(op_id,value)
        with patch.object(self.core.journal,"finish",side_effect=committed_then_error), \
             patch.object(self.core.journal,"progress",side_effect=failed_progress):
            unknown=await self.call(METHOD,**p)
        self.assertEqual(unknown["outcome"],"outcome_unknown")
        await self.core.close()
        self.core=Core(self.state,adapter=NativeLogoutSession)
        recovered=await self.call(METHOD,**p)
        self.assertTrue(recovered["ok"],recovered)
        self.assertTrue(recovered["result"]["local_disconnect_confirmed"])
        self.assertEqual(recovered["result"]["local_evidence_error"]["kind"],"journal_write_failed")
        self.assertEqual(self.core.sessions["alice"].calls,[])

    async def test_real_private_socket_transport_and_replay(self):
        task=asyncio.create_task(run_private_http(api_app(self.core),self.state/"api.sock",
            lifespan="off",on_shutdown=self.core.begin_shutdown,
            additional=((api_app(self.core,operator=True),self.state/"operator.sock","off"),)))
        try:
            async with asyncio.timeout(10):
                while not (await request(self.state,"status"))["ok"]:
                    await asyncio.sleep(.02)
            ref=await self.selected()
            p={**ALICE,"operation_id":"socket-logout","authorization_ref":ref}
            denied=await request(self.state,METHOD,p)
            self.assertEqual(denied["error"]["kind"],"operator_required")
            result=await request(self.state,METHOD,p,operator=True)
            self.assertTrue(result["ok"],result)
            self.assertEqual(await request(self.state,METHOD,p,operator=True),result)
            evidence=await request(self.state,"account_operation",
                {**ALICE,"operation_id":p["operation_id"]},operator=True)
            self.assertEqual(evidence,result)
            self.assertEqual(self.alice.submissions,1)
            self.assertTrue((await request(self.state,"account_identity",BOB,operator=True))["ok"])
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)

    async def test_transport_contract_and_uncertainty(self):
        ref=await self.selected()
        p={**ALICE,"operation_id":"transport","authorization_ref":ref}
        value=await self.call(METHOD,operation_id=p["operation_id"],authorization_ref=ref)
        verify_response(METHOD,p,200,value)
        for result in ({**value["result"],"authorization_ref":"0"*64},
                       {**value["result"],"remote_logout_acknowledged":False},
                       {**value["result"],"local_disconnect_confirmed":1}):
            with self.assertRaises(ResponseMismatch):
                verify_response(METHOD,p,200,{**value,"result":result})
        with tempfile.TemporaryDirectory() as tmp:
            unknown=await request(Path(tmp),METHOD,p,operator=True)
        self.assertEqual(unknown["outcome"],"outcome_unknown")
        self.assertEqual(unknown["operation_id"],p["operation_id"])
