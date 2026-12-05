# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import unittest
from datetime import datetime, timezone
from telethon import errors, functions, types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from test_peer_contexts import ContextTests, HUMAN, CHANNEL


class JoinRequestTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = ContextTests.asyncSetUp
    asyncTearDown = ContextTests.asyncTearDown
    call = ContextTests.call

    def fixture(self, *, mode="normal", count=1):
        self.core.accounts["alice"].ai_access = AccountAccess(mode="full_management")
        users = [types.User(id=i, access_hash=123) for i in range(1000,1000+count-1)] + [HUMAN]
        state = {"pending": list(users), "member": False}
        calls = []
        stamp = datetime(2026, 12, 3, tzinfo=timezone.utc)
        async def native(req):
            calls.append(req)
            if isinstance(req, functions.messages.GetChatInviteImportersRequest):
                self.assertEqual(peer_id(req.peer), peer_id(CHANNEL))
                self.assertTrue(req.requested)
                start = 0
                if isinstance(req.offset_user, types.InputUser):
                    start = next(i+1 for i,u in enumerate(state["pending"]) if u.id==req.offset_user.user_id)
                if mode=="incomplete":
                    return types.messages.ChatInviteImporters(1,[],[])
                batch = state["pending"][start:start+req.limit]
                return types.messages.ChatInviteImporters(len(state["pending"]),
                    [types.ChatInviteImporter(u.id,stamp,requested=True) for u in batch],batch)
            if isinstance(req,functions.messages.HideChatJoinRequestRequest):
                self.assertEqual(peer_id(req.peer),peer_id(CHANNEL))
                self.assertEqual(peer_id(req.user_id),HUMAN.id)
                state["pending"] = [u for u in state["pending"] if u.id!=HUMAN.id]
                state["member"]=bool(req.approved)
                if mode=="lost":
                    raise ConnectionError()
                return types.Updates([],[],[],None,1)
            if isinstance(req,functions.channels.GetParticipantRequest):
                if mode=="readback":
                    raise ConnectionError()
                if not state["member"]:
                    raise errors.UserNotParticipantError(None)
                return types.channels.ChannelParticipant(types.ChannelParticipant(HUMAN.id,None),[],[])
            raise AssertionError(type(req))
        self.client.side_effect=native
        return state,calls

    async def test_provider_paging_beyond_one_window(self):
        _,calls=self.fixture(count=205)
        result=await self.call("channel","participant_request_list",offset=100,limit=105)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["complete"])
        self.assertEqual(len(result["result"]["participants"]),105)
        self.assertEqual(result["result"]["participants"][-1]["participant_id"],HUMAN.id)
        self.assertEqual(len(calls),3)

    async def test_approval_decline_and_exact_replay(self):
        for approve in (True,False):
            with self.subTest(approve=approve):
                state,calls=self.fixture(count=102)
                args={"operation_id":f"decision-{approve}","participant_id":HUMAN.id,"approve":approve}
                result=await self.call("channel","participant_request_decide",**args)
                self.assertTrue(result["ok"],result)
                self.assertEqual(result["result"]["is_member"],approve)
                self.assertEqual(state["member"],approve)
                self.assertEqual(await self.call("channel","participant_request_decide",**args),result)
                self.assertEqual(sum(isinstance(c,functions.messages.HideChatJoinRequestRequest) for c in calls),1)
                absent=await self.call("channel","participant_request_decide",**{**args,"operation_id":f"absent-{approve}"})
                self.assertEqual(absent["error"]["kind"],"join_request_not_pending")

    async def test_incomplete_snapshot_never_claims_absence(self):
        _,calls=self.fixture(mode="incomplete")
        result=await self.call("channel","participant_request_list")
        self.assertFalse(result["result"]["complete"])
        rejected=await self.call("channel","participant_request_decide",operation_id="incomplete",participant_id=HUMAN.id,approve=True)
        self.assertFalse(rejected["ok"])
        self.assertFalse(any(isinstance(c,functions.messages.HideChatJoinRequestRequest) for c in calls))

    async def test_lost_acknowledgement_and_readback_unknown(self):
        for mode in ("lost","readback"):
            with self.subTest(mode=mode):
                _,calls=self.fixture(mode=mode)
                args={"operation_id":mode,"participant_id":HUMAN.id,"approve":True}
                result=await self.call("channel","participant_request_decide",**args)
                self.assertEqual(result["outcome"],"outcome_unknown",result)
                self.assertEqual(await self.call("channel","participant_request_decide",**args),result)
                self.assertEqual(sum(isinstance(c,functions.messages.HideChatJoinRequestRequest) for c in calls),1)

    async def test_custom_grant_filters_subjects_and_blocks_mutation(self):
        _,calls=self.fixture(count=3)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["participant_request_list","participant_request_decide"],peer_ids=[peer_id(CHANNEL),HUMAN.id])
        rows=await self.call("channel","participant_request_list")
        self.assertEqual([r["participant_id"] for r in rows["result"]["participants"]],[HUMAN.id])
        result=await self.call("channel","participant_request_decide",operation_id="denied",participant_id=1000,approve=True)
        self.assertEqual(result["error"]["kind"],"authority_peer_denied")
        self.assertFalse(any(isinstance(c,functions.messages.HideChatJoinRequestRequest) for c in calls))


del ContextTests
