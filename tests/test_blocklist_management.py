# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import unittest
from datetime import datetime,timezone
from telethon import functions,types,utils
from telyx.config import AccountAccess
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,HUMAN,CHANNEL
from test_chat_management import ACCOUNT

NOW=datetime(2026,12,3,tzinfo=timezone.utc)


class BlocklistTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown

    async def call(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    def fixture(self,mode="normal",count=205):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        state={"main":list(range(1000,1000+count)),"stories":[peer_id(CHANNEL)]}
        writes=[]
        calls=[]
        async def native(req):
            calls.append(req)
            bytes(req)
            kind="stories" if req.my_stories_from else "main"
            ids=state[kind]
            if isinstance(req,functions.contacts.GetBlockedRequest):
                if writes and mode=="lost":
                    raise ConnectionError()
                start=0 if mode=="repeat" else req.offset
                selected=ids[start:start+req.limit]
                if mode in ("partial","partial_terminal") and req.offset>0:
                    selected=[]
                rows=[types.PeerBlocked(utils.resolve_id(mid)[1](utils.resolve_id(mid)[0]),NOW)
                      for mid in selected]
                if mode=="partial_terminal" and req.offset>0:
                    return types.contacts.Blocked(rows,[],[])
                return types.contacts.BlockedSlice(len(ids),rows,[],[])
            writes.append(req)
            mid=peer_id(req.id)
            if mode!="unchanged":
                if isinstance(req,functions.contacts.BlockRequest):
                    if mid not in ids:
                        ids.insert(0,mid)
                elif isinstance(req,functions.contacts.UnblockRequest):
                    if mid in ids:
                        ids.remove(mid)
                else:
                    raise AssertionError(type(req))
            return True
        self.client.side_effect=native
        return state,writes,calls

    async def test_main_story_independence_and_noop(self):
        state,writes,_=self.fixture()
        uid=HUMAN.id
        for kind in ("main","stories"):
            r=await self.call("block_read",marked_id=uid,kind=kind)
            self.assertIs(r["result"]["blocked"],False)
            args={"operation_id":kind,"marked_id":uid,"kind":kind,"blocked":True}
            r=await self.call("block_set",**args)
            self.assertTrue(r["ok"],r)
            self.assertIs(r["result"]["blocked"],True)
            self.assertEqual(await self.call("block_set",**args),r)
            self.assertTrue((await self.call("block_set",**{**args,"operation_id":kind+"-noop"}))["ok"])
            self.assertIn(uid,state[kind])
        r=await self.call("block_set",operation_id="unblock",kind="main",marked_id=uid,blocked=False)
        self.assertTrue(r["ok"],r)
        self.assertNotIn(uid,state["main"])
        self.assertIn(uid,state["stories"])
        self.assertEqual(len(writes),3)
        self.assertFalse(bool(writes[0].my_stories_from))
        self.assertTrue(writes[1].my_stories_from)

    async def test_native_paging_and_filtered_projection(self):
        state,writes,calls=self.fixture()
        r=await self.call("block_list",offset=99,limit=105)
        self.assertTrue(r["ok"],r)
        self.assertEqual([x["marked_id"] for x in r["result"]["peers"]],state["main"][99:204])
        self.assertEqual(r["result"]["next_offset"],204)
        self.assertEqual([x.limit for x in calls],[100,5])
        r=await self.call("block_list",offset=204,limit=10)
        self.assertTrue(r["result"]["complete"])
        self.assertEqual(len(r["result"]["peers"]),1)
        r=await self.call("block_list",offset=999,limit=10)
        self.assertTrue(r["result"]["complete"])
        self.assertEqual(r["result"]["peers"],[])
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["block_list","block_read","block_set"],peer_ids=[1001])
        r=await self.call("block_list",limit=3)
        self.assertEqual([x["marked_id"] for x in r["result"]["peers"]],[1001])
        self.assertTrue(r["result"]["peer_selection_partial"])
        r=await self.call("block_read",marked_id=1002)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        r=await self.call("block_set",operation_id="denied",marked_id=HUMAN.id,blocked=True)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])

    async def test_partial_or_duplicate_pages_cannot_prove_absence(self):
        for mode in ("partial","repeat","partial_terminal"):
            _,writes,_=self.fixture(mode)
            r=await self.call("block_read",marked_id=HUMAN.id)
            self.assertTrue(r["ok"],r)
            self.assertIsNone(r["result"]["blocked"])
            r=await self.call("block_list",limit=205)
            self.assertFalse(r["result"]["complete"])
            self.assertEqual(writes,[])

    async def test_unknown_readback_and_replay_grant(self):
        for mode in ("lost","unchanged"):
            _,writes,_=self.fixture(mode)
            args={"operation_id":mode,"marked_id":HUMAN.id,"blocked":True}
            r=await self.call("block_set",**args)
            self.assertEqual(r["outcome"],"outcome_unknown",r)
            self.assertEqual(await self.call("block_set",**args),r)
            self.assertEqual(len(writes),1)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
              methods=["account_operation","account_operation_list"],peer_ids=[1001])
        r=await self.call("account_operation",operation_id="lost")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.call("account_operation_list"))["result"]["operations"],[])

    async def test_scenario_and_read_only_grant(self):
        _,writes,_=self.fixture()
        plan={"run_id":"block","steps":[
             {"id":"block","action":"block_set","scope":ACCOUNT,"args":{"marked_id":HUMAN.id,"blocked":True}},
             {"id":"unblock","action":"block_set","scope":ACCOUNT,"args":{"marked_id":HUMAN.id,"blocked":False}},
             {"id":"assert","action":"assert","args":{"actual":{"$ref":"unblock","path":["result","blocked"]},"equals":False}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(len(writes),2)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        self.assertTrue((await self.call("block_list",limit=1))["ok"])
        r=await self.call("block_set",operation_id="read-only",marked_id=HUMAN.id,blocked=True)
        self.assertEqual(r["error"]["kind"],"authority_method_denied")
        self.assertEqual(len(writes),2)


del ContextTests
