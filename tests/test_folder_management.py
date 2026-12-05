# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import unittest
from telethon import functions,types,utils
from telyx.config import AccountAccess
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,HUMAN,CHANNEL,SUPERGROUP

ACCOUNT={"network":"main","account":"alice"}
HUMAN_ID=HUMAN.id
CHANNEL_ID=peer_id(CHANNEL)
GROUP_ID=peer_id(SUPERGROUP)


class FolderManagementTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown

    async def call(self,method,**fields):
        return await self.core.dispatch(method,{**ACCOUNT,**fields})

    def fixture(self,mode="normal"):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        default=types.DialogFilterDefault()
        folder=types.DialogFilter(2,types.TextWithEntities("Original",[]),[],
            [utils.get_input_peer(HUMAN),utils.get_input_peer(CHANNEL)],[],contacts=True,color=2)
        shared=types.DialogFilterChatlist(3,types.TextWithEntities("Shared",[]),[],
            [utils.get_input_peer(SUPERGROUP)],has_my_invites=True)
        state={"folders":{0:default,2:folder,3:shared},"tags":False}
        calls=[]
        async def native(req):
            calls.append(req)
            if isinstance(req,functions.messages.GetDialogFiltersRequest):
                if mode=="lost_readback" and len(calls)>2:
                    raise ConnectionError()
                return types.messages.DialogFilters(list(state["folders"].values()),tags_enabled=state["tags"])
            if mode=="mismatch":
                return True
            if isinstance(req,functions.messages.UpdateDialogFilterRequest):
                if req.filter is None:
                    state["folders"].pop(req.id,None)
                else:
                    state["folders"][req.id]=req.filter
            elif isinstance(req,functions.messages.UpdateDialogFiltersOrderRequest):
                state["folders"]={i:state["folders"][i] for i in req.order}
            elif isinstance(req,functions.messages.ToggleDialogFilterTagsRequest):
                state["tags"]=req.enabled
            else:
                raise AssertionError(type(req))
            bytes(req)
            return True
        self.client.side_effect=native
        return state,calls

    async def test_create_patch_order_tags_delete_and_replay(self):
        state,calls=self.fixture()
        steps=[
            ("folder_set",{"folder_id":4,"title":"Fixture","include_peer_ids":[HUMAN_ID],
                           "pinned_peer_ids":[HUMAN_ID],"groups":True,"color":-1}),
            ("folder_set",{"folder_id":4,"title":"Renamed","exclude_muted":True}),
            ("folder_set",{"folder_id":2,"include_peer_ids":[CHANNEL_ID,GROUP_ID],"contacts":False}),
            ("folder_set",{"folder_id":3,"title":"Shared renamed"}),
            ("folder_order",{"folder_ids":[0,4,3,2]}),
            ("folder_tags_set",{"enabled":True}),
            ("folder_delete",{"folder_id":4}),
        ]
        for i,(method,fields) in enumerate(steps):
            args={"operation_id":f"folder-{i}",**fields}
            r=await self.call(method,**args)
            self.assertTrue(r["ok"],r)
            self.assertEqual(await self.call(method,**args),r)
            if i==1:
                self.assertTrue(state["folders"][4].groups)
                self.assertEqual(peer_id(state["folders"][4].pinned_peers[0]),HUMAN_ID)
            if i==3:
                self.assertTrue(state["folders"][3].has_my_invites)
        self.assertNotIn(4,state["folders"])
        self.assertEqual(list(state["folders"]),[0,3,2])
        self.assertTrue(state["tags"])
        self.assertEqual(sum(not isinstance(x,functions.messages.GetDialogFiltersRequest) for x in calls),len(steps))

    async def test_custom_access_filters_omitted_peers_preserved_and_unauthorized_removal_denied(self):
        state,calls=self.fixture()
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["folder_list","folder_set","folder_delete","account_operation","account_operation_list"],
            peer_ids=[HUMAN_ID])
        r=await self.call("folder_list")
        self.assertTrue(r["ok"],r)
        folder=r["result"]["folders"][1]
        self.assertEqual(folder["include_peer_ids"],[HUMAN_ID])
        self.assertTrue(folder["peer_selection_partial"])
        r=await self.call("folder_set",operation_id="rename",folder_id=2,title="Changed")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["folders"][0]["include_peer_ids"],[HUMAN_ID])
        self.assertEqual([peer_id(p) for p in state["folders"][2].include_peers],[HUMAN_ID,CHANNEL_ID])
        for method,fields in (("folder_set",{"include_peer_ids":[HUMAN_ID]}),("folder_delete",{})):
            r=await self.call(method,operation_id=method,folder_id=2,**fields)
            self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(sum(isinstance(x,functions.messages.UpdateDialogFilterRequest) for x in calls),1)

    async def test_shared_filter_capability_and_no_false_success(self):
        _,calls=self.fixture()
        r=await self.call("folder_set",operation_id="bad-shared",folder_id=3,contacts=True)
        self.assertEqual(r["error"]["kind"],"folder_setting_not_supported_for_kind")
        self.assertFalse(any(isinstance(x,functions.messages.UpdateDialogFilterRequest) for x in calls))
        for mode in ("lost_readback","mismatch"):
            _,calls=self.fixture(mode)
            args={"operation_id":mode,"folder_id":2,"title":"Changed"}
            r=await self.call("folder_set",**args)
            self.assertEqual(r["outcome"],"outcome_unknown",r)
            self.assertEqual(await self.call("folder_set",**args),r)
            self.assertEqual(sum(isinstance(x,functions.messages.UpdateDialogFilterRequest) for x in calls),1)

    async def test_scope_and_historical_authority(self):
        _,calls=self.fixture()
        r=await self.call("folder_set",operation_id="full",folder_id=2,title="Changed")
        self.assertTrue(r["ok"],r)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["account_operation","account_operation_list"],peer_ids=[HUMAN_ID])
        r=await self.call("account_operation",operation_id="full")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.call("account_operation_list"))["result"]["operations"],[])
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        r=await self.call("folder_delete",operation_id="denied",folder_id=2)
        self.assertEqual(r["error"]["kind"],"authority_method_denied")
        self.assertTrue((await self.call("folder_list"))["ok"])
        self.assertEqual(sum(isinstance(x,functions.messages.UpdateDialogFilterRequest) for x in calls),1)

    async def test_uncertain_removed_peer_remains_in_authority_evidence(self):
        state,calls=self.fixture("lost_readback")
        r=await self.call("folder_set",folder_id=2,operation_id="uncertain-remove",
                          include_peer_ids=[HUMAN_ID])
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"]["affected_peer_ids"],sorted([HUMAN_ID,CHANNEL_ID]))
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["account_operation","account_operation_list"],peer_ids=[HUMAN_ID])
        r=await self.call("account_operation",operation_id="uncertain-remove")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.call("account_operation_list"))["result"]["operations"],[])
        self.assertEqual(sum(isinstance(x,functions.messages.UpdateDialogFilterRequest) for x in calls),1)

    async def test_folder_scenario(self):
        _,calls=self.fixture()
        plan={"run_id":"folder-scenario","steps":[
            {"id":"create","action":"folder_set","scope":ACCOUNT,
             "args":{"folder_id":5,"title":"Fixture","include_peer_ids":[HUMAN_ID]}},
            {"id":"remove","action":"folder_delete","scope":ACCOUNT,
             "args":{"folder_id":{"$ref":"create","path":["result","folder_id"]}}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"remove","path":["result","deleted"]},"equals":True}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(sum(isinstance(x,functions.messages.UpdateDialogFilterRequest) for x in calls),2)


del ContextTests
