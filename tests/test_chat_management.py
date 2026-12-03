# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Actual Core, typed Native creation/configuration and durable recovery."""
import asyncio
import copy
import unittest

from telethon import errors, functions, types
from telyx.config import AccountAccess
from telyx.core import Core
from telyx.peers import peer_id
from test_peer_contexts import ContextTests, NativeContextSession, GROUP, CHANNEL, HUMAN, OTHER_CHANNEL

ACCOUNT={"network":"main","account":"alice"}
PHOTO=types.ChatPhotoEmpty()


def channel_full(entity, about):
    full=types.ChannelFull(entity.id,about,0,0,0,types.PhotoEmpty(1),
                           types.PeerNotifySettings(),[],0)
    return types.messages.ChatFull(full,[entity],[])


def basic_full(entity, about, members):
    full=types.ChatFull(entity.id,about,
        types.ChatParticipants(entity.id,members,entity.version),types.PeerNotifySettings())
    return types.messages.ChatFull(full,[entity],[])


def created_update(entity):
    basic=isinstance(entity,types.Chat)
    msg=types.MessageService(id=1,
        peer_id=types.PeerChat(entity.id) if basic else types.PeerChannel(entity.id),
        action=types.MessageActionChatCreate(entity.title,[101,HUMAN.id]) if basic
               else types.MessageActionChannelCreate(entity.title))
    update=(types.UpdateNewMessage if basic else types.UpdateNewChannelMessage)(msg,1,1)
    return types.Updates([update],[],[OTHER_CHANNEL,entity],None,1)


class ChatManagementTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    async def account_call(self,method,**kwargs):
        return await self.core.dispatch(method,{**ACCOUNT,**kwargs})

    async def test_full_chat_identical_duplicate_vs_conflict(self):
        self.grant()
        duplicate=copy.deepcopy(CHANNEL)
        reply=channel_full(CHANNEL,"Fixture")
        reply.chats.extend([duplicate,OTHER_CHANNEL])
        self.client.return_value=reply
        accepted=await self.call("channel","chat_inspect")
        self.assertTrue(accepted["ok"],accepted)
        duplicate.title="Conflicting snapshot"
        rejected=await self.call("channel","chat_inspect")
        self.assertFalse(rejected["ok"],rejected)
        self.assertEqual(rejected["error"]["kind"],"chat_readback_identity_mismatch")
        self.assertEqual(rejected["error"]["reason"],"peer_vector_identity")

    def creation_fixture(self,kind, *, mode="normal"):
        calls=[]
        basic=kind=="basic_group"
        entity=(types.Chat(777,"New fixture",PHOTO,2,None,1,creator=True) if basic else
                types.Channel(777,"New fixture",PHOTO,None,creator=True,
                    broadcast=kind=="broadcast",megagroup=kind!="broadcast",forum=kind=="forum",access_hash=6))
        about="" if basic else "Synthetic description"
        async def native(req):
            calls.append(type(req))
            if isinstance(req,(functions.messages.CreateChatRequest,functions.channels.CreateChannelRequest)):
                self.assertEqual(req.title,entity.title)
                if basic:
                    self.assertIsInstance(req,functions.messages.CreateChatRequest)
                    self.assertEqual([peer_id(x) for x in req.users],[HUMAN.id])
                else:
                    self.assertIsInstance(req,functions.channels.CreateChannelRequest)
                    self.assertEqual((bool(req.broadcast),bool(req.megagroup),bool(req.forum)),
                                     (kind=="broadcast",kind!="broadcast",kind=="forum"))
                    self.assertEqual(req.about,about)
                if mode=="lost":
                    raise ConnectionError()
                if mode=="rejected":
                    raise errors.ChatTitleEmptyError(None)
                reply=created_update(entity)
                if mode=="uncorrelated":
                    reply.updates=[]
                if mode=="wrong_peer":
                    reply.chats=[OTHER_CHANNEL]
                return types.messages.InvitedUsers(reply,[types.MissingInvitee(HUMAN.id)] if mode=="missing" else []) if basic else reply
            if mode=="readback":
                raise ConnectionError()
            if isinstance(req,functions.messages.GetFullChatRequest):
                self.assertEqual(req.chat_id,entity.id)
                members=[types.ChatParticipantCreator(101)]
                if mode not in ("missing","missing_unreported"):
                    members.append(types.ChatParticipant(HUMAN.id,101,None))
                return basic_full(entity,about,members)
            if isinstance(req,functions.channels.GetFullChannelRequest):
                self.assertEqual(peer_id(req.channel),peer_id(entity))
                return channel_full(entity,about)
            if isinstance(req,functions.channels.GetParticipantRequest):
                self.assertEqual(peer_id(req.channel),peer_id(entity))
                self.assertIsInstance(req.participant,types.InputPeerSelf)
                return types.channels.ChannelParticipant(types.ChannelParticipantCreator(101,types.ChatAdminRights()),[],[])
            raise AssertionError(type(req))
        self.client.side_effect=native
        original=self.client.get_entity.side_effect
        self.client.get_entity.side_effect=lambda selector: entity if selector==peer_id(entity) else original(selector)
        return entity,calls

    def create_args(self,kind,op):
        return {"operation_id":op,"kind":kind,"title":"New fixture",
                **({"initial_member_ids":[HUMAN.id]} if kind=="basic_group" else {"about":"Synthetic description"})}

    async def test_creation_kinds_exact_replay_and_association(self):
        self.grant()
        for kind in ("basic_group","supergroup","broadcast","forum"):
            with self.subTest(kind=kind):
                entity,calls=self.creation_fixture(kind)
                args=self.create_args(kind,kind)
                result=await self.account_call("chat_create",**args)
                self.assertTrue(result["ok"],result)
                self.assertEqual(result["result"]["marked_id"],peer_id(entity))
                self.assertEqual(result["result"]["forum"],kind=="forum")
                self.assertTrue(result["result"]["initial_invites_complete"])
                self.assertEqual(result["progress"],{"stage":"chat_created_acknowledgement","marked_id":peer_id(entity)})
                self.assertEqual(await self.account_call("chat_create",**args),result)
                self.assertEqual(await self.account_call("account_operation",operation_id=kind),result)
                native=functions.messages.CreateChatRequest if kind=="basic_group" else functions.channels.CreateChannelRequest
                self.assertEqual(calls.count(native),1)
                assoc=await self.account_call("peer_associate",marked_id=peer_id(entity))
                # Different native kinds cannot reuse an incompatible association
                # even with a synthetic reused marked ID across cases.
                self.assertTrue(assoc["ok"],assoc)
                changed=await self.account_call("chat_create",**{**args,"title":"Different"})
                self.assertEqual(changed["error"]["kind"],"operation_identity_conflict")

    async def test_creation_uncertain_rejection_partial_and_readback_locator(self):
        self.grant()
        for mode in ("lost","rejected","uncorrelated","wrong_peer","readback","missing","missing_unreported"):
            with self.subTest(mode=mode):
                kind="basic_group" if mode.startswith("missing") else "broadcast"
                entity,calls=self.creation_fixture(kind,mode=mode)
                args=self.create_args(kind,mode)
                result=await self.account_call("chat_create",**args)
                if mode.startswith("missing"):
                    self.assertTrue(result["ok"],result)
                    self.assertFalse(result["result"]["initial_invites_complete"])
                    self.assertEqual(result["result"]["initial_members"],[{"participant_id":HUMAN.id,"is_member":False}])
                else:
                    self.assertFalse(result["ok"],result)
                    self.assertEqual(result["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown",result)
                    if mode=="readback":
                        self.assertEqual(result["progress"]["marked_id"],peer_id(entity))
                    else:
                        self.assertNotIn("progress",result)
                self.assertEqual(await self.account_call("chat_create",**args),result)
                native=functions.messages.CreateChatRequest if kind=="basic_group" else functions.channels.CreateChannelRequest
                self.assertEqual(calls.count(native),1)

    async def test_readback_failure_recover_after_restart_without_creation_replay(self):
        self.grant()
        entity,calls=self.creation_fixture("supergroup",mode="readback")
        args=self.create_args("supergroup","interrupted")
        result=await self.account_call("chat_create",**args)
        self.assertEqual(result["outcome"],"outcome_unknown",result)
        await self.core.close()
        self.core=Core(self.state,adapter=NativeContextSession)
        self.session=self.core.sessions["alice"]
        self.client=self.session.fake
        self.grant()
        self.assertEqual(await self.account_call("chat_create",**args),result)
        self.client.assert_not_awaited()

    async def test_create_grant_and_validation_before_provider_effect(self):
        args=self.create_args("basic_group","denied")
        self.grant("read_only")
        self.assertEqual((await self.account_call("chat_create",**args))["error"]["kind"],"authority_method_denied")
        self.grant("custom_access",methods=["chat_create"],peer_ids=[HUMAN.id])
        self.assertEqual((await self.account_call("chat_create",**args))["error"]["kind"],"authority_peer_unverified")
        self.client.get_entity.assert_not_awaited()
        self.client.assert_not_awaited()
        self.grant()
        invalid=await self.account_call("chat_create",**{**args,"initial_member_ids":[HUMAN.id,HUMAN.id]})
        self.assertEqual(invalid["error"]["kind"],"invalid_request")
        self.client.assert_not_awaited()

    async def test_settings_title_and_description_exact_identity_and_replay(self):
        self.grant()
        for target,base in (("group",GROUP),("channel",CHANNEL)):
            state={"title":base.title,"about":"Previous"}
            calls=[]
            async def native(req):
                calls.append(type(req))
                basic=isinstance(base,types.Chat)
                if isinstance(req,(functions.messages.GetFullChatRequest,functions.channels.GetFullChannelRequest)):
                    entity=(types.Chat(base.id,state["title"],PHOTO,2,None,1) if basic else
                            types.Channel(base.id,state["title"],PHOTO,None,broadcast=True,access_hash=base.access_hash))
                    return basic_full(entity,state["about"],[types.ChatParticipantCreator(101)]) if basic else channel_full(entity,state["about"])
                if isinstance(req,(functions.messages.EditChatTitleRequest,functions.channels.EditTitleRequest)):
                    self.assertEqual(req.chat_id if basic else peer_id(req.channel),base.id if basic else peer_id(base))
                    state["title"]=req.title
                elif isinstance(req,functions.messages.EditChatAboutRequest):
                    self.assertEqual(peer_id(req.peer),peer_id(base))
                    state["about"]=req.about
                else:
                    raise AssertionError(type(req))
                return True
            self.client.side_effect=native
            for field,value in (("title","Changed"),("about","")):
                args={"operation_id":target+field,"field":field,"value":value}
                result=await self.call(target,"chat_configure",**args)
                self.assertTrue(result["ok"],result)
                self.assertEqual(result["result"][field],value)
                self.assertEqual(await self.call(target,"chat_configure",**args),result)
                self.assertEqual((await self.call(target,"chat_inspect"))["result"][field],value)
            self.assertEqual(calls.count(functions.messages.EditChatAboutRequest),1)

    async def test_scenario_create_associate_and_configure(self):
        self.grant()
        entity,calls=self.creation_fixture("forum")
        plan={"run_id":"create-forum","steps":[
            {"id":"create","action":"chat_create","scope":ACCOUNT,
             "args":{key:value for key,value in self.create_args("forum","ignored").items() if key!="operation_id"}},
            {"id":"associate","action":"peer_associate","scope":ACCOUNT,
             "args":{"marked_id":{"$ref":"create","path":["result","marked_id"]}}},
            {"id":"inspect","action":"chat_inspect","scope":{**ACCOUNT,"target_from":"associate"},"args":{}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"inspect","path":["result","forum"]},"equals":True}}
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual(calls.count(functions.channels.CreateChannelRequest),1)

del ContextTests
