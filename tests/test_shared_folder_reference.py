# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Two selected account actors using a private shared-folder capability by reference."""
import copy
import hashlib
import json
import tempfile
import unittest
from datetime import datetime,timezone
from pathlib import Path

from telethon import functions,types,utils,errors
from telyx.config import AccountAccess
from telyx.core import Core
from telyx.peers import peer_id
from test_core import config,private_write
from test_peer_contexts import NativeContextSession,CHANNEL,SUPERGROUP,OTHER_CHANNEL

STAMP=datetime(2026,12,3,tzinfo=timezone.utc)
SLUG="fixture-shared-private-cross-account"
REF=hashlib.sha256(SLUG.encode()).hexdigest()
MID=peer_id(CHANNEL)
OTHER=peer_id(SUPERGROUP)
UNRELATED=peer_id(OTHER_CHANNEL)
ALICE={"network":"main","account":"alice"}
BOB={"network":"main","account":"bob"}


class SharedFolderReferenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.state=Path(self.temp.name)
        config(self.state)
        path=self.state/"config.json"
        data=json.loads(path.read_text())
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
        inputs=[utils.get_input_peer(row) for row in (CHANNEL,SUPERGROUP)]
        peers=[types.PeerChannel(row.id) for row in (CHANNEL,SUPERGROUP)]
        shared=types.DialogFilterChatlist(3,types.TextWithEntities("Source",[]),[],inputs,has_my_invites=True)
        invite=types.ExportedChatlistInvite("Source invite","https://t.me/addlist/"+SLUG,peers)
        state={"source_calls":[],"destination_calls":[],"exported":False,"joined":[],"writes":0}
        async def source(req):
            state["source_calls"].append(req)
            bytes(req)
            if isinstance(req,functions.messages.GetDialogFiltersRequest):
                return types.messages.DialogFilters([copy.deepcopy(shared)])
            if isinstance(req,functions.chatlists.GetExportedInvitesRequest):
                return types.chatlists.ExportedInvites([copy.deepcopy(invite)] if state["exported"] else [],[],[])
            if isinstance(req,functions.chatlists.ExportChatlistInviteRequest):
                state["exported"]=True
                invite.title=req.title
                invite.peers=[types.PeerChannel(p.channel_id) for p in req.peers]
                return types.chatlists.ExportedChatlistInvite(copy.deepcopy(shared),copy.deepcopy(invite))
            raise AssertionError(type(req))
        async def destination(req):
            state["destination_calls"].append(req)
            bytes(req)
            if isinstance(req,functions.chatlists.CheckChatlistInviteRequest):
                self.assertEqual(req.slug,SLUG)
                if mode=="revoked":
                    self.core.accounts["alice"].ai_access=AccountAccess(
                        mode="custom_access",methods=["folder_list"])
                if mode=="wrong_preview":
                    return types.chatlists.ChatlistInvite(types.TextWithEntities("Unrelated",[]),
                              [types.PeerChannel(OTHER_CHANNEL.id)],[OTHER_CHANNEL],[])
                if state["joined"]:
                    return types.chatlists.ChatlistInviteAlready(9,
                        [p for p in peers if peer_id(p) not in state["joined"]],
                        [p for p in peers if peer_id(p) in state["joined"]],
                        [CHANNEL,SUPERGROUP],[])
                return types.chatlists.ChatlistInvite(types.TextWithEntities("Source",[]),peers,[CHANNEL,SUPERGROUP],[])
            if isinstance(req,functions.chatlists.JoinChatlistInviteRequest):
                state["writes"]+=1
                state["joined"]=[peer_id(p) for p in req.peers]
                if mode=="lost":
                    raise ConnectionError()
                return types.Updates([],[],[],STAMP,1)
            if isinstance(req,functions.messages.GetDialogFiltersRequest):
                return types.messages.DialogFilters([
                    types.DialogFilterChatlist(9,types.TextWithEntities("Imported",[]),[],
                        [p for p in inputs if peer_id(p) in state["joined"]])])
            if isinstance(req,functions.channels.GetParticipantRequest):
                self.assertIn(peer_id(req.channel),state["joined"])
                return types.channels.ChannelParticipant(types.ChannelParticipantSelf(505,101,STAMP),[],[])
            raise AssertionError(type(req))
        self.source.side_effect=source
        self.destination.side_effect=destination
        return state

    async def call(self,op,**extra):
        return await self.core.dispatch("folder_invite_join_reference",{
            **BOB,"source_account":"alice","source_folder_id":3,"invite_ref":REF,
            "peer_ids":[MID],"operation_id":op,**extra})

    async def test_two_account_scenario_without_manual_link_or_private_journal_input(self):
        state=self.fixture()
        plan={"run_id":"cross-shared-folder","steps":[
            {"id":"export","action":"folder_invite_export","scope":ALICE,
             "args":{"folder_id":3,"title":"Fixture","peer_ids":[MID,OTHER]}},
            {"id":"join","action":"folder_invite_join_reference","scope":BOB,
             "args":{"source_account":"alice","source_folder_id":3,
                     "invite_ref":{"$ref":"export","path":["result","invite","invite_ref"]},
                     "peer_ids":[MID]}},
            {"id":"assert","action":"assert","args":{
                "actual":{"$ref":"join","path":["result","joined_peer_ids"]},"equals":[MID]}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(state["joined"],[MID])
        self.assertEqual(state["writes"],1)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertNotIn(SLUG,json.dumps(r))
        for path in self.state.glob("*.sqlite3*"):
            self.assertNotIn(SLUG.encode(),path.read_bytes())

    async def test_rejected_reference_has_no_durable_intent_and_remains_visible(self):
        state=self.fixture()
        state["exported"]=True
        self.assertTrue((await self.core.dispatch("account_identity",ALICE))["ok"])
        self.assertTrue((await self.core.dispatch("account_identity",BOB))["ok"])
        plan={"run_id":"wrong-folder-ref","steps":[{"id":"join","action":"folder_invite_join_reference",
            "scope":BOB,"args":{"source_account":"alice","source_folder_id":3,
                "invite_ref":"0"*64,"peer_ids":[MID]}}]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertEqual(result["status"],"failed",result)
        step=result["steps"][0]["response"]
        self.assertFalse(step["ok"])
        self.assertNotIn("intent",step)
        self.assertEqual(await self.core.dispatch("scenario_status",{"run_id":plan["run_id"]}),result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        listing=await self.core.dispatch("scenario_list",{})
        self.assertTrue(listing["ok"],listing)
        self.assertEqual(listing["result"]["runs"][0]["run_id"],plan["run_id"])
        self.assertEqual(state["writes"],0)

    async def test_source_destination_and_existing_custom_grants(self):
        state=self.fixture()
        state["exported"]=True
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["folder_invite_link"],peer_ids=[MID,OTHER])
        self.core.accounts["bob"].ai_access=AccountAccess(mode="custom_access",
            methods=["folder_invite_join_reference","account_operation","account_operation_list"],peer_ids=[MID])
        r=await self.call("join")
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.call("join"),r)
        self.assertEqual(state["writes"],1)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["folder_invite_link","account_operation","account_operation_list"],peer_ids=[MID])
        r=await self.call("join")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        r=await self.core.dispatch("account_operation",{**BOB,"operation_id":"join"})
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        r=await self.core.dispatch("account_operation_list",BOB)
        self.assertEqual(r["result"]["operations"],[])

    async def test_revoked_wrong_preview_and_lost_ack(self):
        for mode in ("revoked","wrong_preview","lost"):
            state=self.fixture(mode)
            state["exported"]=True
            self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
            r=await self.call(mode)
            if mode=="lost":
                self.assertEqual(r["outcome"],"outcome_unknown",r)
                self.assertEqual(await self.call(mode),r)
                self.assertEqual(state["writes"],1)
            else:
                self.assertFalse(r["ok"],r)
                self.assertEqual(state["writes"],0)
            self.assertNotIn(SLUG,str(r))

    async def test_selected_peer_outside_source_and_wrong_network(self):
        state=self.fixture()
        state["exported"]=True
        r=await self.call("unrelated",peer_ids=[UNRELATED])
        self.assertEqual(r["error"]["kind"],"shared_folder_peer_not_in_invite")
        self.assertEqual(state["destination_calls"],[])
        self.core.accounts["alice"].network="test"
        r=await self.call("wrong-network")
        self.assertEqual(r["error"]["kind"],"account_network_mismatch")
        self.assertEqual(state["writes"],0)
