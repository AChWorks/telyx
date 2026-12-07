# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exact subject/peer administration and native participant pagination."""
import asyncio
import unittest

from telethon import errors, functions, types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from telyx.native_participants import admin_fields
from fixture_peers import ContextFixture,HUMAN,CHANNEL,GROUP,OTHER_CHANNEL
from test_native_membership import full_chat


class ParticipantManagementTests(ContextFixture, unittest.IsolatedAsyncioTestCase):

    def grant(self, mode="full_management", **fields):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**fields)

    def channel_fixture(self, *, mode="normal", admin=True):
        calls=[]
        state={"rights":dict.fromkeys(admin_fields(),False),"rank":"Original" if admin else ""}
        if admin:
            state["rights"]["delete_messages"]=True
        def participant():
            if mode=="creator":
                return types.ChannelParticipantCreator(HUMAN.id,types.ChatAdminRights())
            if any(state["rights"].values()):
                return types.ChannelParticipantAdmin(HUMAN.id,101,None,
                    types.ChatAdminRights(**state["rights"]),can_edit=True,rank=state["rank"])
            return types.ChannelParticipant(HUMAN.id,None)
        async def native(req):
            calls.append(type(req))
            if isinstance(req,functions.channels.GetParticipantRequest):
                self.assertEqual(peer_id(req.channel),peer_id(CHANNEL))
                self.assertEqual(peer_id(req.participant),HUMAN.id)
                if mode=="wrong":
                    return types.channels.ChannelParticipant(types.ChannelParticipant(404,None),[],[])
                if mode=="readback" and state["rights"]["ban_users"]:
                    raise ConnectionError()
                return types.channels.ChannelParticipant(participant(),[],[])
            if isinstance(req,functions.channels.EditAdminRequest):
                self.assertEqual(peer_id(req.channel),peer_id(CHANNEL))
                self.assertEqual(peer_id(req.user_id),HUMAN.id)
                if mode=="rejected":
                    raise errors.ChatAdminRequiredError(None)
                if mode!="mismatch":
                    state["rights"]={name:bool(getattr(req.admin_rights,name)) for name in admin_fields()}
                    state["rank"]=req.rank or ""
                    if mode in ("implied_other","unexpected_right") and any(state["rights"].values()):
                        state["rights"]["other"]=True
                    if mode=="unexpected_right":
                        state["rights"]["add_admins"]=True
                if mode=="lost":
                    raise ConnectionError()
                return types.Updates([],[],[],None,1)
            raise AssertionError(type(req))
        self.client.side_effect=native
        return state,calls

    async def test_exact_subject_read_patch_demote_and_replay(self):
        self.grant()
        state,calls=self.channel_fixture()
        result=await self.call("channel","participant_read",participant_id=HUMAN.id)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["state"],"admin")
        self.assertTrue(result["result"]["admin_rights"]["delete_messages"])
        args={"operation_id":"patch","participant_id":HUMAN.id,"is_admin":True,
              "rights":{"ban_users":True}}
        changed=await self.call("channel","participant_admin_set",**args)
        self.assertTrue(changed["ok"],changed)
        self.assertTrue(state["rights"]["delete_messages"])
        self.assertTrue(state["rights"]["ban_users"])
        self.assertFalse(state["rights"]["add_admins"])
        self.assertEqual(state["rank"],"Original")
        self.assertEqual(await self.call("channel","participant_admin_set",**args),changed)
        self.assertEqual(calls.count(functions.channels.EditAdminRequest),1)
        result=await self.call("channel","participant_admin_set",operation_id="demote",
                               participant_id=HUMAN.id,is_admin=False)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["state"],"member")
        self.assertFalse(any(state["rights"].values()))

    def broadcast_bot_fixture(self, *, mode="normal", bot=True, channel=CHANNEL):
        subject=types.User(id=404,bot=bot,access_hash=99)
        original=self.client.get_entity.side_effect
        def resolve(selector):
            return subject if selector==subject.id else original(selector)
        self.client.get_entity.side_effect=resolve
        state={"member":False,"rights":None}
        calls=[]
        async def native(req):
            calls.append(type(req))
            if isinstance(req,functions.channels.GetParticipantRequest):
                self.assertEqual(peer_id(req.channel),peer_id(channel))
                self.assertEqual(peer_id(req.participant),subject.id)
                if mode=="unknown":
                    raise errors.ChatAdminRequiredError(req)
                if mode=="banned":
                    native=types.ChannelParticipantBanned(types.PeerUser(subject.id),101,None,
                        types.ChatBannedRights(None,view_messages=True),left=True)
                elif not state["member"]:
                    raise errors.UserNotParticipantError(req)
                else:
                    native=types.ChannelParticipantAdmin(subject.id,101,None,state["rights"],can_edit=True,rank="")
                return types.channels.ChannelParticipant(native,[],[])
            if isinstance(req,functions.channels.EditAdminRequest):
                self.assertEqual(peer_id(req.channel),peer_id(channel))
                self.assertEqual(peer_id(req.user_id),subject.id)
                self.assertTrue(req.admin_rights.manage_direct_messages)
                self.assertFalse(req.admin_rights.post_messages)
                self.assertFalse(req.admin_rights.add_admins)
                if mode=="rejected":
                    raise errors.ChatAdminRequiredError(req)
                state.update(member=True,rights=types.ChatAdminRights(manage_direct_messages=True,other=True))
                if mode=="lost":
                    raise ConnectionError()
                return types.Updates([],[],[],None,1)
            raise AssertionError(type(req))
        self.client.side_effect=native
        return subject,state,calls

    async def test_absent_broadcast_bot_direct_admin_admission_and_replay(self):
        self.grant()
        bot,state,calls=self.broadcast_bot_fixture()
        args={"operation_id":"admit-bot","participant_id":bot.id,"is_admin":True,
              "rights":{"manage_direct_messages":True}}
        result=await self.call("channel","participant_admin_set",**args)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["state"],"admin")
        self.assertTrue(result["result"]["is_member"])
        self.assertTrue(result["result"]["admin_rights"]["manage_direct_messages"])
        self.assertFalse(result["result"]["admin_rights"]["post_messages"])
        self.assertEqual(await self.call("channel","participant_admin_set",**args),result)
        self.assertEqual(calls.count(functions.channels.EditAdminRequest),1)
        self.assertNotIn(functions.channels.InviteToChannelRequest,calls)

    async def test_broadcast_bot_admission_eligibility_and_uncertainty(self):
        self.grant()
        from fixture_peers import SUPERGROUP
        for n,(mode,is_bot,target,channel,rights,expected) in enumerate((
                ("normal",False,"channel",CHANNEL,{"manage_direct_messages":True},"participant_membership_unconfirmed"),
                ("unknown",True,"channel",CHANNEL,{"manage_direct_messages":True},"participant_membership_unconfirmed"),
                ("banned",True,"channel",CHANNEL,{"manage_direct_messages":True},"participant_membership_unconfirmed"),
                ("normal",True,"supergroup",SUPERGROUP,{"manage_direct_messages":True},"participant_membership_unconfirmed"),
                ("normal",True,"channel",CHANNEL,None,"admin_rights_required"),
                ("rejected",True,"channel",CHANNEL,{"manage_direct_messages":True},"provider_rejected"),
                ("lost",True,"channel",CHANNEL,{"manage_direct_messages":True},"outcome_unknown"),
        )):
            with self.subTest(mode=mode,target=target,expected=expected):
                bot,state,calls=self.broadcast_bot_fixture(mode=mode,bot=is_bot,channel=channel)
                args={"operation_id":"admit-"+str(n),"participant_id":bot.id,"is_admin":True,"rights":rights}
                result=await self.call(target,"participant_admin_set",**args)
                self.assertFalse(result["ok"],result)
                self.assertEqual(result["error"]["kind"],expected)
                outcome={"rejected":"provider_rejected","lost":"outcome_unknown"}.get(mode,"not_submitted")
                self.assertEqual(result["outcome"],outcome)
                if outcome=="not_submitted":
                    self.assertFalse(result["error"]["effect_dispatched"])
                self.assertEqual(calls.count(functions.channels.EditAdminRequest),int(mode in ("rejected","lost")))
                self.assertEqual(await self.call(target,"participant_admin_set",**args),result)
        self.grant("custom_access",methods=["participant_admin_set"],peer_ids=[peer_id(CHANNEL)])
        bot,state,calls=self.broadcast_bot_fixture()
        result=await self.call("channel","participant_admin_set",operation_id="denied-bot",
                              participant_id=bot.id,is_admin=True,rights={"manage_direct_messages":True})
        self.assertEqual(result["error"]["kind"],"authority_peer_denied")
        self.assertFalse(calls)

    async def test_implied_other_is_semantically_equal_but_extra_right_is_not(self):
        from telyx.native_participants import equivalent_admin_rights
        self.grant()
        state,calls=self.channel_fixture(mode="implied_other",admin=False)
        args={"operation_id":"implied","participant_id":HUMAN.id,"is_admin":True,
              "rights":{"manage_topics":True,"delete_messages":True}}
        changed=await self.call("channel","participant_admin_set",**args)
        self.assertTrue(changed["ok"],changed)
        self.assertTrue(changed["result"]["admin_rights"]["other"])
        self.assertEqual(await self.call("channel","participant_admin_set",**args),changed)
        same=await self.call("channel","participant_admin_set",**{**args,
            "operation_id":"effective-equivalence","rights":{"other":False}})
        self.assertTrue(same["ok"],same)
        self.assertEqual(same["result"]["transition"],"already_in_requested_state")
        self.assertEqual(calls.count(functions.channels.EditAdminRequest),1)
        state,calls=self.channel_fixture(mode="unexpected_right",admin=False)
        bad=await self.call("channel","participant_admin_set",**{**args,"operation_id":"unexpected"})
        self.assertFalse(bad["ok"],bad)
        self.assertEqual(bad["error"]["kind"],"admin_rights_readback_mismatch")
        self.assertFalse(equivalent_admin_rights({"other":True},{"other":False}))

    async def test_role_rejection_unknown_and_wrong_subject(self):
        self.grant()
        for mode in ("rejected","lost","readback","mismatch","wrong","creator"):
            with self.subTest(mode=mode):
                state,calls=self.channel_fixture(mode=mode)
                args={"operation_id":mode,"participant_id":HUMAN.id,"is_admin":True,"rights":{"ban_users":True}}
                result=await self.call("channel","participant_admin_set",**args)
                self.assertFalse(result["ok"],result)
                outcome=("provider_rejected" if mode=="rejected" else "not_submitted" if mode in ("wrong","creator")
                         else "outcome_unknown")
                self.assertEqual(result["outcome"],outcome,result)
                if outcome=="not_submitted":
                    self.assertFalse(result["error"]["effect_dispatched"])
                self.assertEqual(await self.call("channel","participant_admin_set",**args),result)
                self.assertEqual(calls.count(functions.channels.EditAdminRequest),
                                 0 if mode in ("wrong","creator") else 1)

    async def test_both_peer_and_subject_grants_and_historical_evidence(self):
        self.grant("custom_access",methods=["participant_read","participant_admin_set"],
                   peer_ids=[peer_id(CHANNEL)])
        self.assertEqual((await self.call("channel","participant_read",participant_id=HUMAN.id))["error"]["kind"],
                         "authority_peer_denied")
        self.client.get_entity.assert_not_awaited()
        self.grant()
        self.channel_fixture()
        result=await self.call("channel","participant_admin_set",operation_id="role",
            participant_id=HUMAN.id,is_admin=True,rights={"ban_users":True})
        self.assertTrue(result["ok"],result)
        self.grant("custom_access",methods=["operation","operation_list"],
                   peer_ids=[peer_id(CHANNEL)])
        self.assertEqual((await self.call("channel","operation",operation_id="role"))["error"]["kind"],
                         "authority_peer_denied")
        self.assertEqual((await self.call("channel","operation_list"))["result"]["operations"],[])

    async def test_native_paging_and_restricted_subject_visibility(self):
        self.grant("custom_access",methods=["participant_list"],peer_ids=[peer_id(CHANNEL),HUMAN.id])
        async def native(req):
            self.assertIsInstance(req,functions.channels.GetParticipantsRequest)
            self.assertEqual(peer_id(req.channel),peer_id(CHANNEL))
            self.assertIsInstance(req.filter,types.ChannelParticipantsAdmins)
            entries=[types.ChannelParticipantCreator(101,types.ChatAdminRights()),
                     types.ChannelParticipantAdmin(HUMAN.id,101,None,types.ChatAdminRights(ban_users=True))]
            return types.channels.ChannelParticipants(len(entries),entries[req.offset:req.offset+req.limit],[],[])
        self.client.side_effect=native
        page=await self.call("channel","participant_list",limit=1,mode="admins")
        self.assertTrue(page["ok"],page)
        self.assertEqual(page["result"]["participants"],[])
        self.assertEqual(page["result"]["next_offset"],1)
        page=await self.call("channel","participant_list",limit=1,offset=1,mode="admins")
        self.assertEqual([row["participant_id"] for row in page["result"]["participants"]],[HUMAN.id])
        self.assertTrue(page["result"]["complete"])

    async def test_native_window_not_total_cap_and_partial_evidence(self):
        self.grant()
        calls=[]
        async def native(req):
            calls.append((req.offset,req.limit))
            entries=[types.ChannelParticipant(i,None) for i in range(2000,2251)]
            return types.channels.ChannelParticipants(len(entries),entries[req.offset:req.offset+req.limit],[],[])
        self.client.side_effect=native
        result=await self.call("channel","participant_list",limit=251)
        self.assertTrue(result["ok"],result)
        self.assertEqual(len(result["result"]["participants"]),251)
        self.assertEqual(calls,[(0,200),(200,51)])
        self.assertTrue(result["result"]["complete"])
        self.client.side_effect=None
        self.client.return_value=types.channels.ChannelParticipants(1,[],[],[])
        result=await self.call("channel","participant_list")
        self.assertFalse(result["result"]["complete"])
        self.assertEqual(result["result"]["reason"],"participant_snapshot_incomplete")

    async def test_basic_group_uses_native_boolean_admin_semantics(self):
        self.grant()
        actual={"admin":False}
        async def native(req):
            if isinstance(req,functions.messages.GetFullChatRequest):
                self.assertEqual(req.chat_id,GROUP.id)
                member=(types.ChatParticipantAdmin if actual["admin"] else types.ChatParticipant)(HUMAN.id,101,None)
                return full_chat(GROUP,types.ChatParticipants(GROUP.id,
                     [types.ChatParticipantCreator(101),member],GROUP.version))
            if isinstance(req,functions.messages.EditChatAdminRequest):
                self.assertEqual(req.chat_id,GROUP.id)
                self.assertEqual(peer_id(req.user_id),HUMAN.id)
                actual["admin"]=req.is_admin
                return True
            raise AssertionError(type(req))
        self.client.side_effect=native
        result=await self.call("group","participant_admin_set",operation_id="basic",
                               participant_id=HUMAN.id,is_admin=True)
        self.assertTrue(result["ok"],result)
        self.assertTrue(actual["admin"])
        page=await self.call("group","participant_list",mode="admins")
        self.assertEqual([row["participant_id"] for row in page["result"]["participants"]],[101,HUMAN.id])
        invalid=await self.call("group","participant_admin_set",operation_id="wrong-rights",
                                participant_id=HUMAN.id,is_admin=True,rights={"ban_users":True})
        self.assertEqual(invalid["error"]["kind"],"basic_group_admin_rights_unavailable")

    async def test_scenario_historical_subject_visibility(self):
        self.grant()
        self.channel_fixture()
        scope={"network":"main","account":"alice","target":"channel"}
        plan={"run_id":"role-scenario","steps":[{"id":"set","action":"participant_admin_set",
              "scope":scope,"args":{"participant_id":HUMAN.id,"is_admin":True,"rights":{"ban_users":True}}},
              {"id":"verify","action":"participant_read","scope":scope,"args":{"participant_id":HUMAN.id}},
              {"id":"assert","action":"assert","args":{"actual":{"$ref":"verify","path":["result","admin_rights","ban_users"]},"equals":True}}]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.grant("custom_access",methods=["scenario_status"],peer_ids=[peer_id(CHANNEL)])
        denied=await self.core.dispatch("scenario_status",{"run_id":plan["run_id"]})
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
