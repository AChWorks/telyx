# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native provider-boundary qualification; no real Telegram sessions."""
import unittest
from dataclasses import asdict
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telethon import errors, functions, types, utils

from telyx.config import TelyxError
from telyx.models import CORE_METHODS, DURABLE_OPERATIONS, MESSAGE_MUTATIONS, MEMBERSHIP_MUTATIONS, ACCOUNT_MUTATIONS, BOT_ACTOR_MUTATIONS
from telyx.native_membership import read_invite, read_membership
from telyx.peers import describe_peer, iter_dialog_identities, peer_id
from telyx.scenario import SCENARIO_ACTIONS
from telyx.surface import PUBLIC_METHODS
from test_peer_contexts import GROUP, CHANNEL, SUPERGROUP, BOT

ACTOR = 101
PHOTO = types.ChatPhotoEmpty()
USER = types.User(id=303, first_name="Synthetic user", access_hash=88)
SELF = types.User(id=ACTOR, is_self=True, access_hash=77)
FORUM = types.Channel(id=44, title="Synthetic forum", photo=PHOTO, date=None,
                      megagroup=True, forum=True, access_hash=9)
COMMUNITY = types.Community(id=44, title="Synthetic community", photo=PHOTO,
                             date=None, access_hash=10)


def basic_chat(**flags):
    return types.Chat(id=GROUP.id,title="Synthetic group",photo=PHOTO,
                      participants_count=2,date=None,version=4,**flags)


def full_chat(chat, participants):
    return types.messages.ChatFull(
        types.ChatFull(id=chat.id,about="",participants=participants,
                       notify_settings=types.PeerNotifySettings()),[chat],[])


class PeerIdentityTests(unittest.TestCase):
    def test_native_namespaces_and_kinds_not_sign_inference(self):
        peers = [
            (USER,"user","user","full"), (SELF,"user","self","full"),
            (BOT,"user","bot","full"),
            (types.UserEmpty(303),"user","unknown","empty"),
            (types.User(id=303,min=True),"user","unknown","minimal"),
            (types.User(id=303,deleted=True),"user","unknown","deleted"),
            (GROUP,"chat","basic_group","full"),
            (types.ChatForbidden(44,"Unavailable"),"chat","basic_group","forbidden"),
            (types.ChatEmpty(44),"chat","basic_group","empty"),
            (CHANNEL,"channel","broadcast","full"),
            (SUPERGROUP,"channel","supergroup","full"),
            (types.Channel(45,"Synthetic giga",PHOTO,None,megagroup=True,gigagroup=True,access_hash=7),
             "channel","gigagroup","full"),
            (types.ChannelForbidden(44,123,"Unavailable",broadcast=True),"channel","broadcast","forbidden"),
            (types.Channel(44,"Synthetic monoforum",PHOTO,None,monoforum=True,access_hash=8),
             "channel","monoforum","full"),
            (COMMUNITY,"channel","community","full"),
            (types.CommunityForbidden(44,"Unavailable",access_hash=11),"channel","community","forbidden"),
            (types.PeerUser(303),"user","unknown","reference"),
            (types.PeerChannel(44),"channel","unknown","reference"),
        ]
        for entity, namespace, kind, representation in peers:
            with self.subTest(entity=type(entity).__name__,kind=kind):
                identity=describe_peer(entity,actor_id=ACTOR)
                self.assertEqual((identity.namespace,identity.kind,identity.representation),
                                 (namespace,kind,representation))
                self.assertEqual(identity.marked_id,utils.get_peer_id(entity))
                self.assertNotIn("access_hash",asdict(identity))
        self.assertTrue(describe_peer(FORUM).forum)
        self.assertNotEqual(peer_id(GROUP),peer_id(CHANNEL))
        self.assertNotEqual(peer_id(types.User(44)),peer_id(GROUP))

    def test_invalid_raw_or_conflicting_actor_identity(self):
        for entity in (types.PeerUser(0),types.PeerChat(-44),types.PeerChannel(-44),
                       SimpleNamespace(id=44),types.Message(id=44,peer_id=types.PeerUser(303))):
            with self.subTest(entity=type(entity).__name__):
                with self.assertRaises(TelyxError):
                    peer_id(entity)
        for entity in (types.User(id=303,is_self=True),types.User(id=ACTOR,bot=True)):
            with self.assertRaisesRegex(TelyxError,"native_peer_actor_mismatch"):
                describe_peer(entity,actor_id=ACTOR)

    def test_private_native_helpers_do_not_expose_new_actions(self):
        self.assertEqual(SCENARIO_ACTIONS & DURABLE_OPERATIONS,
                         SCENARIO_ACTIONS & (MESSAGE_MUTATIONS | MEMBERSHIP_MUTATIONS | ACCOUNT_MUTATIONS | BOT_ACTOR_MUTATIONS))
        for method in ("read_registered_membership","inspect_invite","iter_peer_identities"):
            self.assertNotIn(method,CORE_METHODS)
            self.assertNotIn(method,PUBLIC_METHODS)
        self.assertIn("peer_discover", PUBLIC_METHODS)
        self.assertIn("membership_read", SCENARIO_ACTIONS)


class MembershipTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client=AsyncMock()

    async def channel_result(self, participant):
        self.client.return_value=types.channels.ChannelParticipant(participant,[],[])
        result=await read_membership(self.client,CHANNEL,ACTOR)
        request=self.client.call_args.args[0]
        self.assertIsInstance(request,functions.channels.GetParticipantRequest)
        self.assertEqual(peer_id(request.channel),peer_id(CHANNEL))
        self.assertIsInstance(request.participant,types.InputPeerSelf)
        self.assertEqual(result.user_id,ACTOR)
        return result

    async def test_channel_roles_restriction_left_and_ban(self):
        cases=[
            (types.ChannelParticipant(ACTOR,None),"member",True),
            (types.ChannelParticipantSelf(ACTOR,303,None),"member",True),
            (types.ChannelParticipantAdmin(ACTOR,303,None,types.ChatAdminRights()),"admin",True),
            (types.ChannelParticipantCreator(ACTOR,types.ChatAdminRights()),"creator",True),
            (types.ChannelParticipantBanned(types.PeerUser(ACTOR),303,None,
                  types.ChatBannedRights(None,send_messages=True)),"restricted",True),
            (types.ChannelParticipantBanned(types.PeerUser(ACTOR),303,None,
                  types.ChatBannedRights(None,view_messages=True)),"not_member",False),
            (types.ChannelParticipantBanned(types.PeerUser(ACTOR),303,None,
                  types.ChatBannedRights(None,send_messages=True),left=True),"not_member",False),
            (types.ChannelParticipantLeft(types.PeerUser(ACTOR)),"not_member",False),
        ]
        for participant,state,member in cases:
            with self.subTest(participant=type(participant).__name__,state=state):
                result=await self.channel_result(participant)
                self.assertEqual((result.state,result.is_member),(state,member))

    async def test_wrong_participant_and_namespace_rejected(self):
        for participant in (types.ChannelParticipant(303,None),
                            types.ChannelParticipantLeft(types.PeerChannel(ACTOR))):
            with self.assertRaisesRegex(TelyxError,"membership_identity_mismatch"):
                await self.channel_result(participant)
        with self.assertRaisesRegex(TelyxError,"membership_chat_required"):
            await read_membership(self.client,USER,ACTOR)

    async def test_provider_denial_is_not_false_nonmembership(self):
        for error,state,member in ((errors.UserNotParticipantError(None),"not_member",False),
                                   (errors.ChannelPrivateError(None),"unknown",None),
                                   (errors.ChatAdminRequiredError(None),"unknown",None)):
            self.client.side_effect=error
            result=await read_membership(self.client,CHANNEL,ACTOR)
            self.assertEqual((result.state,result.is_member,result.provider_error),
                             (state,member,type(error).__name__))
        for error in (errors.FloodWaitError(None, capture=11),ConnectionError()):
            self.client.side_effect=error
            with self.assertRaises(type(error)):
                await read_membership(self.client,CHANNEL,ACTOR)
        self.client.side_effect=None
        self.client.reset_mock()
        for entity in (types.Channel(id=44,title="min",photo=PHOTO,date=None,broadcast=True,min=True,access_hash=4),
                       COMMUNITY,types.PeerChannel(44)):
            result=await read_membership(self.client,entity,ACTOR)
            self.assertEqual((result.state,result.is_member),("unknown",None))
        self.client.assert_not_awaited()

    async def basic_result(self, chat, participants):
        self.client.return_value=full_chat(chat,participants)
        result=await read_membership(self.client,GROUP,ACTOR)
        request=self.client.call_args.args[0]
        self.assertIsInstance(request,functions.messages.GetFullChatRequest)
        self.assertEqual(request.chat_id,GROUP.id)
        return result

    async def test_basic_group_full_roles_and_partial_evidence(self):
        chat=basic_chat()
        for participant,state in ((types.ChatParticipant(ACTOR,303,None),"member"),
                                  (types.ChatParticipantAdmin(ACTOR,303,None),"admin"),
                                  (types.ChatParticipantCreator(ACTOR),"creator")):
            result=await self.basic_result(chat,types.ChatParticipants(chat.id,[participant],chat.version))
            self.assertEqual((result.state,result.is_member),(state,True))
        result=await self.basic_result(chat,types.ChatParticipants(chat.id,[],chat.version))
        self.assertEqual((result.state,result.is_member),("not_member",False))
        result=await self.basic_result(chat,types.ChatParticipantsForbidden(chat.id))
        self.assertEqual((result.state,result.is_member),("unknown",None))
        result=await self.basic_result(chat,types.ChatParticipantsForbidden(chat.id,types.ChatParticipantAdmin(ACTOR,303,None)))
        self.assertEqual((result.state,result.is_member),("admin",True))

    async def test_basic_group_migration_and_inconsistent_snapshots(self):
        chat=basic_chat(migrated_to=types.InputChannel(45,5))
        result=await self.basic_result(chat,types.ChatParticipants(chat.id,[],chat.version))
        self.assertEqual((result.state,result.basis,result.migrated_peer_id),
                         ("unknown","basic_group_migrated",peer_id(SUPERGROUP)))
        chat=basic_chat()
        result=await self.basic_result(chat,types.ChatParticipants(chat.id,[],chat.version-1))
        self.assertEqual((result.state,result.basis),("unknown","basic_group_snapshot_conflict"))
        left=basic_chat(left=True)
        result=await self.basic_result(left,types.ChatParticipants(left.id,[types.ChatParticipant(ACTOR,303,None)],left.version))
        self.assertEqual((result.state,result.basis),("unknown","basic_group_membership_conflict"))
        with self.assertRaisesRegex(TelyxError,"membership_identity_mismatch"):
            await self.basic_result(chat,types.ChatParticipants(chat.id+1,[],chat.version))
        with self.assertRaisesRegex(TelyxError,"membership_identity_mismatch"):
            await self.basic_result(chat,types.ChatParticipantsForbidden(chat.id,types.ChatParticipant(303,101,None)))

    async def test_invite_preview_never_claims_pending_or_member(self):
        secret="synthetic-private-invite"
        self.client.return_value=types.ChatInvite("Synthetic",types.PhotoEmpty(1),2,0,
            channel=True,megagroup=True,request_needed=True)
        result=await read_invite(self.client,secret,ACTOR)
        self.assertEqual((result.state,result.peer,result.requires_approval),("invite_info",None,True))
        self.assertFalse(result.subscription_required)
        self.assertNotIn(secret,str(asdict(result)))
        request=self.client.call_args.args[0]
        self.assertIsInstance(request,functions.messages.CheckChatInviteRequest)
        self.assertEqual(request.hash,secret)
        self.client.return_value=types.ChatInvite("Synthetic",types.PhotoEmpty(1),2,0,
            subscription_pricing=types.StarsSubscriptionPricing(30,1),subscription_form_id=1)
        self.assertTrue((await read_invite(self.client,secret,ACTOR)).subscription_required)
        self.client.return_value=types.ChatInvitePeek(CHANNEL,None)
        result=await read_invite(self.client,secret,ACTOR)
        self.assertEqual((result.state,result.peer.marked_id),("preview_only",peer_id(CHANNEL)))
        self.client.return_value=types.ChatInviteAlready(GROUP)
        self.assertEqual((await read_invite(self.client,secret,ACTOR)).state,"already_joined")
        self.client.return_value=types.ChatInviteAlready(types.ChatForbidden(44,"Unavailable"))
        self.assertEqual((await read_invite(self.client,secret,ACTOR)).state,"unknown")
        self.client.side_effect=errors.InviteHashExpiredError(None)
        with self.assertRaises(errors.InviteHashExpiredError):
            await read_invite(self.client,secret,ACTOR)

    @staticmethod
    def dialog(entity, mid=71, pinned=False):
        raw, kind = utils.resolve_id(peer_id(entity))
        return types.Dialog(kind(raw), mid, 0, 0, 0, 0, 0, 0,
                            types.PeerNotifySettings(), pinned=pinned)

    async def test_dialog_native_mixed_paging(self):
        # Real installed TL constructors, not a mocked SDK Dialog iterator.
        date = datetime(2026, 1, 1, tzinfo=timezone.utc)
        other = types.Community(id=46, title="Community", photo=PHOTO,
                                date=None, access_hash=10)
        community = types.DialogCommunity(other.id, types.PeerNotifySettings())
        first = types.messages.DialogsSlice(5,
            [self.dialog(USER), self.dialog(CHANNEL), community],
            [types.Message(71, types.PeerUser(USER.id), date=date),
             types.Message(71, types.PeerChannel(CHANNEL.id), date=date)],
            [CHANNEL, other], [USER])
        second = types.messages.Dialogs(
            [community, self.dialog(SELF), self.dialog(GROUP)], [],
            [other, GROUP], [SELF])
        self.client.side_effect = [first, second]
        iterator = iter_dialog_identities(self.client, ACTOR, folder=1)
        self.assertEqual((await anext(iterator)).kind, "user")
        self.assertEqual(self.client.await_count, 1)
        self.assertEqual([p.kind async for p in iterator],
                         ["broadcast", "community", "self", "basic_group"])
        start, next_page = [call.args[0] for call in self.client.await_args_list]
        self.assertIsInstance(start, functions.messages.GetDialogsRequest)
        self.assertEqual(start.folder_id, 1)
        self.assertEqual(next_page.folder_id, 1)
        self.assertTrue(next_page.exclude_pinned)
        self.assertEqual((peer_id(next_page.offset_peer), next_page.offset_id, next_page.offset_date),
                         (peer_id(CHANNEL), 71, date))

    async def test_dialog_limit_and_unknown_cursor(self):
        community = types.DialogCommunity(COMMUNITY.id, types.PeerNotifySettings())
        self.client.return_value = types.messages.DialogsSlice(3, [community], [], [COMMUNITY], [])
        iterator = iter_dialog_identities(self.client, ACTOR, limit=1)
        self.assertEqual([p.kind async for p in iterator], ["community"])
        self.client.assert_awaited_once()
        iterator = iter_dialog_identities(self.client, ACTOR)
        self.assertEqual((await anext(iterator)).kind, "community")
        with self.assertRaisesRegex(TelyxError, "native_dialog_pagination_incomplete"):
            await anext(iterator)

    async def test_dialog_native_mismatch_and_missing_entity(self):
        community = types.DialogCommunity(CHANNEL.id, types.PeerNotifySettings())
        self.client.return_value = types.messages.Dialogs([community], [], [CHANNEL], [])
        with self.assertRaisesRegex(TelyxError, "native_dialog_identity_mismatch"):
            await anext(iter_dialog_identities(self.client, ACTOR))
        self.client.return_value = types.messages.Dialogs([self.dialog(USER)], [], [], [])
        with self.assertRaisesRegex(TelyxError, "native_dialog_pagination_incomplete"):
            await anext(iter_dialog_identities(self.client, ACTOR))

    async def test_dialog_repeated_cursor_and_pinned_only_page(self):
        date = datetime(2026, 1, 1, tzinfo=timezone.utc)
        pinned = types.messages.DialogsSlice(3, [self.dialog(USER, pinned=True)],
                                             [], [], [USER])
        normal = types.messages.DialogsSlice(3, [self.dialog(CHANNEL)],
            [types.Message(71, types.PeerChannel(CHANNEL.id), date=date)], [CHANNEL], [])
        self.client.side_effect = [pinned, normal, normal]
        iterator = iter_dialog_identities(self.client, ACTOR)
        self.assertEqual((await anext(iterator)).kind, "user")
        self.assertEqual((await anext(iterator)).kind, "broadcast")
        with self.assertRaisesRegex(TelyxError, "native_dialog_pagination_incomplete"):
            await anext(iterator)
        self.assertTrue(self.client.await_args_list[1].args[0].exclude_pinned)
        self.assertEqual(self.client.await_count, 3)
