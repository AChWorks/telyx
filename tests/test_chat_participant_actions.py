# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Single-subject invitation/removal and native restriction transitions."""
import asyncio
import unittest
from datetime import datetime, timezone

from telethon import errors, functions, types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from telyx.native_participants import banned_fields
from test_peer_contexts import ContextTests, HUMAN, GROUP, CHANNEL
from test_native_membership import full_chat


class ParticipantActionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    def grant(self,mode="full_management",**args):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**args)

    def basic_fixture(self):
        state={"member":False}
        calls=[]
        async def native(req):
            calls.append(req)
            if isinstance(req,functions.messages.GetFullChatRequest):
                self.assertEqual(req.chat_id,GROUP.id)
                members=[types.ChatParticipantCreator(101)]
                if state["member"]:
                    members.append(types.ChatParticipant(HUMAN.id,101,None))
                return full_chat(GROUP,types.ChatParticipants(GROUP.id,members,GROUP.version))
            if isinstance(req,functions.messages.AddChatUserRequest):
                self.assertEqual(req.chat_id,GROUP.id)
                self.assertEqual(peer_id(req.user_id),HUMAN.id)
                self.assertEqual(req.fwd_limit,7)
                state["member"]=True
                return types.messages.InvitedUsers(types.Updates([],[],[],None,1),[])
            if isinstance(req,functions.messages.DeleteChatUserRequest):
                self.assertEqual(req.chat_id,GROUP.id)
                self.assertEqual(peer_id(req.user_id),HUMAN.id)
                self.assertFalse(req.revoke_history)
                state["member"]=False
                return types.Updates([],[],[],None,1)
            raise AssertionError(type(req))
        self.client.side_effect=native
        return state,calls

    def channel_fixture(self,mode="normal"):
        state={"member":False,"rights":None}
        calls=[]
        async def native(req):
            calls.append(req)
            if isinstance(req,functions.channels.GetParticipantRequest):
                self.assertEqual(peer_id(req.channel),peer_id(CHANNEL))
                self.assertEqual(peer_id(req.participant),HUMAN.id)
                if mode=="readback" and state["member"]:
                    raise ConnectionError()
                if state["rights"] is not None:
                    p=types.ChannelParticipantBanned(types.PeerUser(HUMAN.id),101,None,
                        state["rights"],left=not state["member"])
                elif state["member"]:
                    p=types.ChannelParticipant(HUMAN.id,None)
                else:
                    raise errors.UserNotParticipantError(None)
                return types.channels.ChannelParticipant(p,[],[])
            if isinstance(req,functions.channels.InviteToChannelRequest):
                self.assertEqual([peer_id(x) for x in req.users],[HUMAN.id])
                self.assertEqual(peer_id(req.channel),peer_id(CHANNEL))
                if mode=="rejected":
                    raise errors.UserPrivacyRestrictedError(None)
                if mode=="missing":
                    return types.messages.InvitedUsers(types.Updates([],[],[],None,1),
                                                       [types.MissingInvitee(HUMAN.id)])
                state["member"]=True
                if mode=="lost":
                    raise ConnectionError()
                return types.messages.InvitedUsers(types.Updates([],[],[],None,1),[])
            if isinstance(req,functions.channels.EditBannedRequest):
                self.assertEqual(peer_id(req.channel),peer_id(CHANNEL))
                self.assertEqual(peer_id(req.participant),HUMAN.id)
                if mode=="rejected" or (mode=="restore_rejected" and not req.banned_rights.view_messages):
                    raise errors.ChatAdminRequiredError(None)
                if mode!="mismatch":
                    state["rights"]=req.banned_rights if any(getattr(req.banned_rights,x) for x in banned_fields()) else None
                    if req.banned_rights.view_messages:
                        state["member"]=False
                if mode=="lost":
                    raise ConnectionError()
                return types.Updates([],[],[],None,1)
            raise AssertionError(type(req))
        self.client.side_effect=native
        return state,calls

    async def test_basic_group_invite_remove_replay_and_history(self):
        self.grant()
        state,calls=self.basic_fixture()
        args={"operation_id":"add","participant_id":HUMAN.id,"history_limit":7}
        result=await self.call("group","participant_invite",**args)
        self.assertTrue(result["ok"],result)
        self.assertTrue(state["member"])
        self.assertEqual(await self.call("group","participant_invite",**args),result)
        duplicate=await self.call("group","participant_invite",**{**args,"operation_id":"add-again"})
        self.assertEqual(duplicate["result"]["transition"],"already_in_requested_state")
        remove={"operation_id":"remove","participant_id":HUMAN.id}
        result=await self.call("group","participant_remove",**remove)
        self.assertTrue(result["ok"],result)
        self.assertFalse(state["member"])
        self.assertEqual(await self.call("group","participant_remove",**remove),result)
        self.assertEqual(sum(isinstance(x,functions.messages.AddChatUserRequest) for x in calls),1)
        self.assertEqual(sum(isinstance(x,functions.messages.DeleteChatUserRequest) for x in calls),1)

    async def test_channel_invite_missing_rejection_uncertainty_and_exact_replay(self):
        self.grant()
        for mode in ("normal","missing","rejected","lost","readback"):
            with self.subTest(mode=mode):
                state,calls=self.channel_fixture(mode)
                args={"operation_id":mode,"participant_id":HUMAN.id}
                result=await self.call("channel","participant_invite",**args)
                self.assertEqual(result["outcome"],"confirmed" if mode=="normal" else
                                 "provider_rejected" if mode in ("missing","rejected") else "outcome_unknown",result)
                self.assertEqual(await self.call("channel","participant_invite",**args),result)
                self.assertEqual(sum(isinstance(x,functions.channels.InviteToChannelRequest) for x in calls),1)

    async def test_restrictions_patch_retains_rights_and_expiry_and_explicit_ban(self):
        self.grant()
        state,calls=self.channel_fixture()
        end=datetime(2027,1,1,tzinfo=timezone.utc)
        state.update(member=True,rights=types.ChatBannedRights(end,send_photos=True))
        args={"operation_id":"restrict","participant_id":HUMAN.id,"rights":{"send_polls":True}}
        result=await self.call("channel","participant_restrictions_set",**args)
        self.assertTrue(result["ok"],result)
        self.assertTrue(state["rights"].send_photos)
        self.assertTrue(state["rights"].send_polls)
        self.assertEqual(state["rights"].until_date,end)
        self.assertEqual(await self.call("channel","participant_restrictions_set",**args),result)
        result=await self.call("channel","participant_restrictions_set",operation_id="ban",
            participant_id=HUMAN.id,rights={"view_messages":True},until_date="forever")
        self.assertTrue(result["ok"],result)
        self.assertFalse(result["result"]["is_member"])
        self.assertTrue(state["rights"].view_messages)
        self.assertIsNone(state["rights"].until_date)
        result=await self.call("channel","participant_restrictions_set",operation_id="lift",
            participant_id=HUMAN.id,rights={"view_messages":False,"send_polls":False,"send_photos":False})
        self.assertTrue(result["ok"],result)
        self.assertIsNone(state["rights"])
        self.assertFalse(state["member"])
        self.assertEqual(sum(isinstance(x,functions.channels.EditBannedRequest) for x in calls),3)

    async def test_channel_removal_preserves_prior_restrictions_and_existing_ban(self):
        self.grant()
        state,calls=self.channel_fixture()
        end=datetime(2027,1,1,tzinfo=timezone.utc)
        state.update(member=True,rights=types.ChatBannedRights(end,send_photos=True))
        args={"operation_id":"kick","participant_id":HUMAN.id}
        result=await self.call("channel","participant_remove",**args)
        self.assertTrue(result["ok"],result)
        self.assertFalse(state["member"])
        self.assertFalse(state["rights"].view_messages)
        self.assertTrue(state["rights"].send_photos)
        self.assertEqual(state["rights"].until_date,end)
        self.assertEqual(result["progress"],{"stage":"participant_removal_verified"})
        self.assertEqual(await self.call("channel","participant_remove",**args),result)
        self.assertEqual(sum(isinstance(x,functions.channels.EditBannedRequest) for x in calls),2)
        state["rights"]=types.ChatBannedRights(None,view_messages=True)
        result=await self.call("channel","participant_remove",**{**args,"operation_id":"already-removed"})
        self.assertTrue(result["ok"],result)
        self.assertTrue(state["rights"].view_messages)
        self.assertEqual(sum(isinstance(x,functions.channels.EditBannedRequest) for x in calls),2)

    async def test_channel_removal_second_phase_failure_retains_recovery_evidence(self):
        self.grant()
        state,calls=self.channel_fixture("restore_rejected")
        end=datetime(2027,1,1,tzinfo=timezone.utc)
        state.update(member=True,rights=types.ChatBannedRights(end,send_photos=True))
        args={"operation_id":"partial-kick","participant_id":HUMAN.id}
        result=await self.call("channel","participant_remove",**args)
        self.assertEqual(result["outcome"],"outcome_unknown",result)
        self.assertFalse(state["member"])
        self.assertTrue(state["rights"].view_messages)
        self.assertEqual(result["progress"]["stage"],"participant_removal_restore_submitting")
        self.assertTrue(result["progress"]["restore"]["rights"]["send_photos"])
        self.assertEqual(result["progress"]["restore"]["until_date"],end.isoformat())
        self.assertEqual(await self.call("channel","participant_remove",**args),result)
        self.assertEqual(sum(isinstance(x,functions.channels.EditBannedRequest) for x in calls),2)

    async def test_restriction_mismatch_and_transport_failure_remain_unknown(self):
        self.grant()
        for mode in ("mismatch","lost","rejected"):
            state,calls=self.channel_fixture(mode)
            state["member"]=True
            args={"operation_id":mode,"participant_id":HUMAN.id,"rights":{"send_polls":True}}
            result=await self.call("channel","participant_restrictions_set",**args)
            self.assertEqual(result["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown",result)
            self.assertEqual(await self.call("channel","participant_restrictions_set",**args),result)
            self.assertEqual(sum(isinstance(x,functions.channels.EditBannedRequest) for x in calls),1)

    async def test_scope_validation_and_historical_authority(self):
        self.grant("custom_access",methods=["participant_invite","participant_restrictions_set"],
                   peer_ids=[peer_id(CHANNEL)])
        result=await self.call("channel","participant_invite",operation_id="denied",participant_id=HUMAN.id)
        self.assertEqual(result["error"]["kind"],"authority_peer_denied")
        self.client.get_entity.assert_not_awaited()
        self.grant()
        state,calls=self.channel_fixture()
        args={"operation_id":"valid","participant_id":HUMAN.id}
        self.assertTrue((await self.call("channel","participant_invite",**args))["ok"])
        self.grant("custom_access",methods=["operation","operation_list"],peer_ids=[peer_id(CHANNEL)])
        self.assertEqual((await self.call("channel","operation",operation_id="valid"))["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.call("channel","operation_list"))["result"]["operations"],[])
        self.grant()
        for target,method,extra,expected in (
            ("group","participant_restrictions_set",{"rights":{"send_polls":True}},"participant_restrictions_unavailable"),
            ("channel","participant_invite",{"history_limit":2},"channel_invite_history_limit_unavailable"),
            ("channel","participant_restrictions_set",{"rights":{"not_a_native_flag":True}},"invalid_request"),
        ):
            result=await self.call(target,method,operation_id=expected,participant_id=HUMAN.id,**extra)
            self.assertEqual(result["error"]["kind"],expected,result)

    async def test_scenario_invite_and_restrict(self):
        self.grant()
        self.channel_fixture()
        scope={"network":"main","account":"alice","target":"channel"}
        plan={"run_id":"invite-restrict","steps":[
            {"id":"invite","action":"participant_invite","scope":scope,"args":{"participant_id":HUMAN.id}},
            {"id":"restrict","action":"participant_restrictions_set","scope":scope,
             "args":{"participant_id":HUMAN.id,"rights":{"send_polls":True}}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"restrict","path":["result","state"]},"equals":"restricted"}}
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.grant("custom_access",methods=["scenario_status"],peer_ids=[peer_id(CHANNEL)])
        self.assertEqual((await self.core.dispatch("scenario_status",{"run_id":plan["run_id"]}))["error"]["kind"],"authority_peer_denied")

del ContextTests
