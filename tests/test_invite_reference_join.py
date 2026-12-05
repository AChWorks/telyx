# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import json
import tempfile
import unittest
from datetime import datetime,timezone
from pathlib import Path

from telethon import errors,functions,types
from telyx.config import AccountAccess
from telyx.core import Core
from telyx.native_invites import invite_ref
from telyx.peers import peer_id
from test_core import config,private_write
from test_peer_contexts import NativeContextSession,CHANNEL,OTHER_CHANNEL

HASH="private-cross-account-fixture"
LINK="https://t.me/+"+HASH
ACCOUNT={"network":"main","account":"bob"}
SOURCE={"network":"main","account":"alice","target":"channel"}


class InviteReferenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.state=Path(self.temp.name)
        config(self.state)
        path=self.state/"config.json"
        data=json.loads(path.read_text())
        data["accounts"]["alice"]["targets"]["channel"]={"kind":"channel","peer_id":peer_id(CHANNEL)}
        data["accounts"]["bob"]["network"]="main"
        for account in data["accounts"].values():
            account["ai_access"]={"mode":"full_management"}
        private_write(path,data)
        self.core=Core(self.state,adapter=NativeContextSession)
        self.core.sessions["bob"].user_id=505
        self.source=self.core.sessions["alice"].fake
        self.destination=self.core.sessions["bob"].fake

    async def asyncTearDown(self):
        await self.core.close()
        self.temp.cleanup()

    def fixture(self,mode="normal"):
        row=types.ChatInviteExported(LINK,101,datetime(2026,12,3,tzinfo=timezone.utc))
        state={"joined":False,"source_calls":[],"dest_calls":[]}
        async def source(req):
            state["source_calls"].append(req)
            self.assertEqual(peer_id(req.peer),peer_id(CHANNEL))
            if isinstance(req,functions.messages.ExportChatInviteRequest):
                return row
            if isinstance(req,functions.messages.GetExportedChatInviteRequest):
                self.assertEqual(req.link,LINK)
                return types.messages.ExportedChatInvite(row,[])
            if isinstance(req,functions.messages.GetExportedChatInvitesRequest):
                return types.messages.ExportedChatInvites(1,[row],[])
            raise AssertionError(type(req))
        async def destination(req):
            state["dest_calls"].append(req)
            self.assertEqual(req.hash,HASH)
            if isinstance(req,functions.messages.CheckChatInviteRequest):
                if mode=="revoke" and len(state["dest_calls"])==2:
                    self.core.accounts["alice"].ai_access=AccountAccess(
                        mode="custom_access",methods=["chat_inspect"])
                if state["joined"]:
                    return types.ChatInviteAlready(OTHER_CHANNEL if mode=="wrong_after" else CHANNEL)
                if mode=="wrong_before":
                    return types.ChatInvitePeek(OTHER_CHANNEL,None)
                return types.ChatInvite("Fixture",types.PhotoEmpty(1),0,0,
                    channel=True,request_needed=mode=="pending",
                    subscription_pricing=types.StarsSubscriptionPricing(30,1) if mode=="paid" else None)
            if isinstance(req,functions.messages.ImportChatInviteRequest):
                if mode=="pending":
                    raise errors.InviteRequestSentError(None)
                state["joined"]=True
                if mode=="lost":
                    raise ConnectionError()
                return types.Updates([],[],[],None,1)
            raise AssertionError(type(req))
        self.source.side_effect=source
        self.destination.side_effect=destination
        return row,state

    async def call(self,op,row,**extra):
        return await self.core.dispatch("invite_join_reference",
            {**ACCOUNT,"source_account":"alice","source_target":"channel",
             "invite_ref":invite_ref(row),"operation_id":op,**extra})

    async def test_two_accounts_dynamic_scenario_without_manual_link_or_secret_evidence(self):
        row,state=self.fixture()
        plan={"run_id":"cross-account-invite","steps":[
            {"id":"create","action":"invite_admin_create","scope":SOURCE,"args":{}},
            {"id":"join","action":"invite_join_reference","scope":ACCOUNT,
             "args":{"source_account":"alice","source_target":"channel",
                     "invite_ref":{"$ref":"create","path":["result","invite","invite_ref"]}}},
            {"id":"assert","action":"assert","args":{
                "actual":{"$ref":"join","path":["result","is_member"]},"equals":True}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertTrue(state["joined"])
        self.assertEqual(sum(isinstance(x,functions.messages.ImportChatInviteRequest) for x in state["dest_calls"]),1)
        self.assertNotIn(HASH,json.dumps(r))
        for path in self.state.glob("*.sqlite3*"):
            self.assertNotIn(HASH.encode(),path.read_bytes())

    async def test_pre_submission_failure_and_skipped_step_remain_recoverable(self):
        row,state=self.fixture("wrong_before")
        self.assertTrue((await self.core.dispatch("identity",SOURCE))["ok"])
        self.assertTrue((await self.core.dispatch("account_identity",ACCOUNT))["ok"])
        join={"id":"join","action":"invite_join_reference","scope":ACCOUNT,
              "args":{"source_account":"alice","source_target":"channel","invite_ref":invite_ref(row)}}
        for name,step,expected_status,expected_kind in (
                ("rejected",join,"failed","invite_identity_changed"),
                ("negative",dict(join,expect_error={"kind":"invite_identity_changed"}),"passed","invite_identity_changed"),
                ("skipped",dict(join,when={"actual":False,"equals":True}),"passed","step_skipped")):
            with self.subTest(name=name):
                plan={"run_id":"invite-"+name,"steps":[step]}
                result=await self.core.dispatch("scenario_run",plan)
                self.assertEqual(result["status"],expected_status,result)
                self.assertEqual(result["steps"][0]["response"]["error"]["kind"],expected_kind)
                self.assertEqual(await self.core.dispatch("scenario_status",{"run_id":plan["run_id"]}),result)
                self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
                listing=await self.core.dispatch("scenario_list",{})
                self.assertTrue(listing["ok"],listing)
                self.assertIn(plan["run_id"],[item["run_id"] for item in listing["result"]["runs"]])
        self.assertFalse(any(isinstance(x,functions.messages.ImportChatInviteRequest) for x in state["dest_calls"]))

    async def test_running_invite_can_be_listed_before_intent_is_recorded(self):
        row,state=self.fixture("wrong_before")
        self.assertTrue((await self.core.dispatch("identity",SOURCE))["ok"])
        self.assertTrue((await self.core.dispatch("account_identity",ACCOUNT))["ok"])
        entered,release=asyncio.Event(),asyncio.Event()
        original=self.source.side_effect
        async def paused(req):
            entered.set()
            await release.wait()
            return await original(req)
        self.source.side_effect=paused
        plan={"run_id":"invite-running","steps":[{"id":"join","action":"invite_join_reference","scope":ACCOUNT,
            "args":{"source_account":"alice","source_target":"channel","invite_ref":invite_ref(row)}}]}
        task=asyncio.create_task(self.core.dispatch("scenario_run",plan))
        try:
            await asyncio.wait_for(entered.wait(),2)
            listing=await self.core.dispatch("scenario_list",{})
            self.assertTrue(listing["ok"],listing)
            self.assertEqual(listing["result"]["runs"][0]["status"],"running")
            status=await self.core.dispatch("scenario_status",{"run_id":plan["run_id"]})
            self.assertEqual(status["status"],"running")
            self.assertIsNone(status["steps"][0]["response"])
        finally:
            release.set()
            result=await task
        self.assertEqual(result["status"],"failed",result)
        self.assertEqual(result["steps"][0]["response"]["error"]["kind"],"invite_identity_changed")

    async def test_existing_custom_permissions_are_sufficient_even_without_preview_peer_id(self):
        row,state=self.fixture()
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["invite_admin_link"],peer_ids=[peer_id(CHANNEL)])
        self.core.accounts["bob"].ai_access=AccountAccess(mode="custom_access",
            methods=["invite_join_reference"],peer_ids=[peer_id(CHANNEL)])
        result=await self.call("custom",row)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.call("custom",row),result)
        self.assertEqual(sum(isinstance(x,functions.messages.ImportChatInviteRequest) for x in state["dest_calls"]),1)

    async def test_grant_revoked_between_preview_and_import(self):
        row,state=self.fixture("revoke")
        result=await self.call("revoked",row)
        self.assertFalse(result["ok"],result)
        self.assertEqual(result["error"]["kind"],"authority_method_denied")
        self.assertFalse(any(isinstance(x,functions.messages.ImportChatInviteRequest) for x in state["dest_calls"]))

    async def test_pending_lost_mismatch_and_paid_distinct(self):
        for mode in ("pending","lost","wrong_before","wrong_after","paid"):
            with self.subTest(mode=mode):
                row,state=self.fixture(mode)
                result=await self.call(mode,row)
                if mode=="pending":
                    self.assertTrue(result["ok"],result)
                    self.assertEqual(result["result"]["state"],"pending_approval")
                elif mode in ("lost","wrong_after"):
                    self.assertEqual(result["outcome"],"outcome_unknown",result)
                else:
                    self.assertFalse(result["ok"],result)
                    self.assertEqual(result["error"]["kind"],"invite_identity_changed" if mode=="wrong_before" else "invite_subscription_required")
                if mode in ("pending","lost","wrong_after"):
                    self.assertEqual(await self.call(mode,row),result)
                self.assertEqual(sum(isinstance(x,functions.messages.ImportChatInviteRequest) for x in state["dest_calls"]),
                                 0 if mode in ("wrong_before","paid") else 1)

    async def test_source_and_destination_authority_and_historical_evidence(self):
        row,state=self.fixture()
        self.core.accounts["bob"].ai_access=AccountAccess(mode="custom_access",
            methods=["invite_join_reference"],peer_ids=[peer_id(OTHER_CHANNEL)])
        self.assertEqual((await self.call("denied",row))["error"]["kind"],"authority_peer_denied")
        self.assertFalse(state["dest_calls"])
        self.core.accounts["bob"].ai_access=AccountAccess(mode="full_management")
        result=await self.call("valid",row)
        self.assertTrue(result["ok"],result)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["invite_admin_link","account_operation","account_operation_list"],
            peer_ids=[peer_id(OTHER_CHANNEL)])
        self.assertEqual((await self.core.dispatch("account_operation",{**ACCOUNT,"operation_id":"valid"}))["error"]["kind"],
                         "authority_peer_denied")
        self.assertEqual((await self.core.dispatch("account_operation_list",ACCOUNT))["result"]["operations"],[])
