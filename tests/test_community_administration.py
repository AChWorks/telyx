# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native Community administration, exact membership and multi-effect moderation."""
import copy
import unittest
from datetime import datetime,timezone

from telethon import errors,functions,types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,HUMAN,CHANNEL,SUPERGROUP,OTHER_CHANNEL
from test_chat_management import ACCOUNT,PHOTO,channel_full

NOW=datetime(2026,12,3,tzinfo=timezone.utc)
C=peer_id(types.PeerChannel(820))
OLD=peer_id(types.PeerChannel(821))
CREATED=peer_id(CHANNEL)
JOINED=peer_id(SUPERGROUP)
OTHER=peer_id(OTHER_CHANNEL)
BOT=909


class CommunityAdministrationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    async def fixture(self,mode="normal"):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        community=types.Community(820,"Community",PHOTO,NOW,creator=True,access_hash=80,
                    default_banned_rights=types.ChatBannedRights(None,send_reactions=True))
        old=types.Community(821,"Old",PHOTO,NOW,creator=True,access_hash=81)
        bot=types.User(BOT,bot=True,username="fixture_linked_bot",access_hash=909,
                       linked_community_id=old.id)
        rows={peer_id(row):copy.deepcopy(row) for row in (community,old,CHANNEL,SUPERGROUP,OTHER_CHANNEL,bot,HUMAN)}
        rows[CREATED].linked_community_id=community.id
        rows[JOINED].linked_community_id=community.id
        def linkrow(mid,visible=True):
            row=rows[mid]
            return types.CommunityPeer(types.PeerUser(row.id) if isinstance(row,types.User)
                         else types.PeerChannel(row.id),visible=visible,can_view_history=True)
        links={C:{CREATED:linkrow(CREATED),JOINED:linkrow(JOINED)},OLD:{BOT:linkrow(BOT)}}
        state={"about":"Original","links":links,"role":"member","created":{CREATED},"joined":{JOINED},
               "other_member":True,"pinned":False,
               "notify":types.PeerNotifySettings(show_previews=True,silent=False,
                         other_sound=types.NotificationSoundDefault()),
               "pending":{},"rights":None,"rank":None}
        writes=[]
        calls=[]
        original=self.client.get_entity.side_effect
        async def get_entity(selector):
            return copy.deepcopy(rows[selector]) if selector in rows else original(selector)
        self.client.get_entity.side_effect=get_entity
        def native_peer(mid):
            return types.PeerUser(rows[mid].id) if isinstance(rows[mid],types.User) else types.PeerChannel(rows[mid].id)
        def add_request(mid,visible=True):
            state["pending"][mid]=types.CommunityPeerRequest(native_peer(mid),HUMAN.id,NOW,visible=visible)
        def set_link(mid,visible):
            previous=rows[mid].linked_community_id
            if previous is not None:
                links[peer_id(types.PeerChannel(previous))].pop(mid,None)
            rows[mid].linked_community_id=rows[C].id
            links[C][mid]=linkrow(mid,visible)
        def native_participant(mid):
            uid=HUMAN.id
            if mid==C:
                role=state["role"]
                if role=="banned":
                    return types.ChannelParticipantBanned(types.PeerUser(uid),101,NOW,
                                types.ChatBannedRights(None,view_messages=True),left=True)
                if role=="admin":
                    return types.ChannelParticipantAdmin(uid,101,NOW,state["rights"],can_edit=True,rank=state["rank"])
                if role=="member":
                    return types.ChannelParticipant(uid,NOW)
                if role=="absent":
                    raise errors.UserNotParticipantError(None)
                raise AssertionError(role)
            if mid in state["joined"] or mid in state["created"] or (mid==OTHER and state["other_member"]):
                return types.ChannelParticipant(uid,NOW)
            raise errors.UserNotParticipantError(None)
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.channels.GetFullChannelRequest):
                mid=peer_id(req.channel)
                row=copy.deepcopy(rows[mid])
                if mid in (C,OLD):
                    if mode=="lost_readback" and writes:
                        raise ConnectionError()
                    full=types.CommunityFull(row.id,state["about"] if mid==C else "Old",
                            types.PhotoEmpty(1),copy.deepcopy(list(links[mid].values())),
                            admins_count=1,kicked_count=int(state["role"]=="banned"),
                            peer_link_requests_pending=len(state["pending"]))
                    return types.messages.ChatFull(full,[row],[])
                return channel_full(row,"Fixture")
            if isinstance(req,functions.users.GetUsersRequest):
                self.assertEqual(peer_id(req.id[0]),BOT)
                row=copy.deepcopy(rows[BOT])
                if mode=="bot_wrong_reciprocal" and writes:
                    row.linked_community_id=old.id
                return [row]
            if isinstance(req,functions.communities.GetJoinedCommunitiesRequest):
                return types.messages.Chats([copy.deepcopy(rows[C]),copy.deepcopy(rows[OLD])])
            if isinstance(req,functions.channels.GetParticipantRequest):
                self.assertEqual(peer_id(req.participant),HUMAN.id)
                return types.channels.ChannelParticipant(native_participant(peer_id(req.channel)),[],[])
            if isinstance(req,functions.channels.GetParticipantsRequest):
                self.assertEqual(peer_id(req.channel),C)
                participants=[]
                if (isinstance(req.filter,types.ChannelParticipantsAdmins) and state["role"]=="admin"
                    or isinstance(req.filter,types.ChannelParticipantsKicked) and state["role"]=="banned"):
                    participants=[native_participant(C)]
                return types.channels.ChannelParticipants(len(participants),participants[req.offset:req.offset+req.limit],[],[])
            if isinstance(req,functions.communities.GetParticipantJoinedChatsRequest):
                self.assertEqual(peer_id(req.participant),HUMAN.id)
                ids=state["created"]|state["joined"]
                return types.communities.ParticipantJoinedChats(
                    [rows[mid].id for mid in state["created"]],[rows[mid].id for mid in state["joined"]],
                    [copy.deepcopy(rows[mid]) for mid in ids],[])
            if isinstance(req,functions.communities.GetPeerLinkRequestsRequest):
                start=int(req.offset) if req.offset else 0
                pending=list(state["pending"].values())
                selected=pending[start:start+req.limit]
                next_offset=str(start+len(selected)) if start+len(selected)<len(pending) else None
                return types.communities.PeerLinkRequests(len(pending),copy.deepcopy(selected),[],[],next_offset=next_offset)
            if isinstance(req,functions.messages.GetPeerDialogsRequest):
                self.assertIsInstance(req.peers[0],types.InputDialogPeerCommunity)
                self.assertEqual(peer_id(req.peers[0].community),C)
                row=types.DialogCommunity(rows[C].id,copy.deepcopy(state["notify"]),pinned=state["pinned"])
                return types.messages.PeerDialogs([row],[],[copy.deepcopy(rows[C])],[],
                                                   types.updates.State(1,1,NOW,1,0))
            writes.append(req)
            if isinstance(req,functions.channels.EditTitleRequest):
                rows[C].title=req.title
            elif isinstance(req,functions.messages.EditChatAboutRequest):
                state["about"]=req.about
            elif isinstance(req,functions.messages.EditChatDefaultBannedRightsRequest):
                rows[C].default_banned_rights=req.banned_rights
            elif isinstance(req,functions.channels.EditAdminRequest):
                self.assertEqual(peer_id(req.channel),C)
                self.assertEqual(peer_id(req.user_id),HUMAN.id)
                state["rights"]=req.admin_rights
                state["rank"]=req.rank
                state["role"]="admin" if req.admin_rights.manage_linked_peers or req.admin_rights.ban_users else "absent"
            elif isinstance(req,functions.communities.ToggleParticipantBannedRequest):
                self.assertEqual(peer_id(req.participant),HUMAN.id)
                if req.unban:
                    state["role"]="absent"
                else:
                    state["role"]="banned"
                    if mode!="keep_link":
                        for mid in state["created"]:
                            links[C].pop(mid,None)
                            if mode!="keep_reciprocal":
                                rows[mid].linked_community_id=None
                        state["created"].clear()
                    if mode!="keep_membership":
                        state["joined"].clear()
                if mode=="lost_ban":
                    raise ConnectionError()
                return True
            elif isinstance(req,functions.communities.TogglePeerLinkRequestApprovalRequest):
                mid=peer_id(req.peer)
                if mode=="partial_bulk" and len(writes)>1:
                    raise errors.ChatAdminRequiredError(None)
                requested=state["pending"].pop(mid)
                if not req.reject:
                    set_link(mid,bool(requested.visible))
                if mode=="new_request" and len(writes)==1:
                    add_request(OTHER,False)
                return True
            elif isinstance(req,functions.communities.TogglePeerLinkRequest):
                mid=peer_id(req.peer)
                if req.deleted:
                    links[C].pop(mid,None)
                    rows[mid].linked_community_id=None
                else:
                    set_link(mid,bool(req.visible))
                return True
            elif isinstance(req,functions.messages.ToggleDialogPinRequest):
                self.assertIsInstance(req.peer,types.InputDialogPeerCommunity)
                self.assertEqual(peer_id(req.peer.community),C)
                state["pinned"]=req.pinned
                return True
            elif isinstance(req,functions.account.UpdateNotifySettingsRequest):
                self.assertIsInstance(req.peer,types.InputNotifyCommunity)
                self.assertEqual(peer_id(req.peer.community),C)
                for key in ("show_previews","silent","mute_until","stories_muted","stories_hide_sender"):
                    setattr(state["notify"],key,getattr(req.settings,key))
                state["notify"].other_sound=req.settings.sound
                state["notify"].stories_other_sound=req.settings.stories_sound
                return True
            else:
                raise AssertionError(type(req))
            return types.Updates([],[],[],NOW,1)
        self.client.side_effect=native
        r=await self.core.dispatch("peer_associate",{**ACCOUNT,"marked_id":C})
        self.assertTrue(r["ok"],r)
        return r["result"]["target"],state,rows,writes,calls,add_request

    async def test_configuration_preserves_native_rights_and_dialog_selectors(self):
        target,state,rows,writes,_,_=await self.fixture()
        for i,(field,value) in enumerate((("title","Renamed"),("about","Updated description"),
                                          ("manage_linked_peers_admin_only",True))):
            args={"operation_id":f"configure-{i}","field":field,"value":value}
            r=await self.call(target,"community_configure",**args)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"][field],value)
            self.assertEqual(await self.call(target,"community_configure",**args),r)
        self.assertTrue(rows[C].default_banned_rights.send_reactions)
        r=await self.call(target,"community_inspect")
        self.assertTrue(r["result"]["manage_linked_peers_admin_only"])
        r=await self.call(target,"dialog_read")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["basis"],"native_community_dialog")
        self.assertNotIn("top_message_id",r["result"])
        r=await self.call(target,"dialog_configure",operation_id="pin",field="pinned",value=True)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["pinned"])
        r=await self.call(target,"dialog_configure",operation_id="notify",field="notifications",
                          value={"silent":True,"stories_muted":True})
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["notifications"]["stories_muted"])
        r=await self.call(target,"dialog_read_history",operation_id="not-applicable")
        self.assertEqual(r["error"]["kind"],"dialog_setting_not_applicable_to_community")
        self.assertEqual(len(writes),5)

    async def test_admin_promotion_inventory_and_demotion_without_fake_membership(self):
        target,state,_,writes,_,_=await self.fixture()
        state["role"]="absent"
        r=await self.call(target,"participant_admin_set",operation_id="promote",
             participant_id=HUMAN.id,is_admin=True,rights={"manage_linked_peers":True,"ban_users":True})
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["state"],"admin")
        r=await self.call(target,"participant_list",mode="admins")
        self.assertEqual([x["participant_id"] for x in r["result"]["participants"]],[HUMAN.id])
        r=await self.call(target,"participant_admin_set",operation_id="demote",participant_id=HUMAN.id,is_admin=False)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["state"],"not_member")
        r=await self.call(target,"participant_admin_set",operation_id="already-demoted",participant_id=HUMAN.id,is_admin=False)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),2)

    async def test_ban_and_unban_exact_link_and_membership_effects(self):
        target,state,_,writes,_,_=await self.fixture()
        args={"operation_id":"ban","participant_id":HUMAN.id,"banned":True}
        r=await self.call(target,"community_participant_ban_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["detached_creator_chat_ids"],[CREATED])
        self.assertEqual(r["result"]["removed_from_chat_ids"],[JOINED])
        self.assertTrue(state["other_member"])
        self.assertEqual(await self.call(target,"community_participant_ban_set",**args),r)
        r=await self.call(target,"participant_list",mode="kicked")
        self.assertEqual([x["participant_id"] for x in r["result"]["participants"]],[HUMAN.id])
        r=await self.call(target,"community_participant_ban_set",operation_id="unban",
                          participant_id=HUMAN.id,banned=False)
        self.assertTrue(r["ok"],r)
        self.assertEqual(state["joined"],set())
        self.assertNotIn(CREATED,state["links"][C])
        self.assertEqual(len(writes),2)

    async def test_ban_incomplete_effects_and_unchanged_grants(self):
        for mode in ("keep_link","keep_reciprocal","keep_membership","lost_ban"):
            target,state,_,writes,_,_=await self.fixture(mode)
            args={"operation_id":mode,"participant_id":HUMAN.id,"banned":True}
            r=await self.call(target,"community_participant_ban_set",**args)
            self.assertEqual(r["outcome"],"outcome_unknown",r)
            self.assertEqual(r["progress"]["creator_chat_ids"],[CREATED])
            self.assertEqual(await self.call(target,"community_participant_ban_set",**args),r)
            self.assertEqual(len(writes),1)
        target,state,_,writes,_,_=await self.fixture()
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["community_participant_ban_set","operation"],peer_ids=[C,HUMAN.id,JOINED])
        r=await self.call(target,"community_participant_ban_set",operation_id="denied",
                          participant_id=HUMAN.id,banned=True)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])
        r=await self.call(target,"operation",operation_id="lost_ban")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")

    async def test_request_snapshot_excludes_newly_arrived_and_records_partial(self):
        for mode in ("new_request","partial_bulk"):
            target,state,rows,writes,_,add_request=await self.fixture(mode)
            state["links"][C].clear()
            rows[CREATED].linked_community_id=None
            rows[JOINED].linked_community_id=None
            add_request(CREATED,True)
            add_request(JOINED,False)
            args={"operation_id":mode,"approve":True}
            r=await self.call(target,"community_requests_decide",**args)
            if mode=="new_request":
                self.assertTrue(r["ok"],r)
                self.assertEqual(set(state["pending"]),{OTHER})
                self.assertEqual([row["marked_id"] for row in r["result"]["decisions"]],[CREATED,JOINED])
            else:
                self.assertEqual(r["outcome"],"outcome_unknown",r)
                self.assertEqual(r["progress"]["confirmed"],[{"marked_id":CREATED,"linked_state":"visible","approved":True}])
                self.assertIn(JOINED,state["pending"])
            self.assertEqual(await self.call(target,"community_requests_decide",**args),r)
            self.assertEqual(len(writes),2)

    async def test_bulk_preflight_covers_previous_community_before_any_effect(self):
        target,state,rows,writes,_,add_request=await self.fixture()
        add_request(OTHER)
        add_request(BOT)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["community_requests_decide"],peer_ids=[C,OTHER,BOT])
        r=await self.call(target,"community_requests_decide",operation_id="bulk-denied",approve=True)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])
        self.assertEqual(set(state["pending"]),{OTHER,BOT})

    async def test_bot_link_reciprocal_identity_and_old_community_grant(self):
        target,state,rows,writes,_,_=await self.fixture()
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["community_link_set"],peer_ids=[C,BOT])
        r=await self.call(target,"community_link_set",operation_id="denied",marked_id=BOT,state="visible")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        r=await self.call(target,"community_link_set",operation_id="bot-link",marked_id=BOT,state="visible")
        self.assertTrue(r["ok"],r)
        self.assertIn(BOT,state["links"][C])
        self.assertNotIn(BOT,state["links"][OLD])
        self.assertEqual(set(r["result"]["affected_peer_ids"]),{BOT,OLD})
        target,state,rows,writes,_,_=await self.fixture("bot_wrong_reciprocal")
        r=await self.call(target,"community_link_set",operation_id="bot-mismatch",marked_id=BOT,state="visible")
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(len(writes),1)


del ContextTests
