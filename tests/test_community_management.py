# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native Community contracts on the installed TL schema, without a live actor."""
import copy
import unittest
from datetime import datetime,timezone
from telethon import functions,types,errors
from telethon.tl.types import communities

from telyx.config import AccountAccess
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,CHANNEL,SUPERGROUP,OTHER_CHANNEL,HUMAN
from test_chat_management import channel_full,ACCOUNT,PHOTO

STAMP=datetime(2026,12,3,tzinfo=timezone.utc)


class CommunityManagementTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    async def fixture(self,mode="normal",count=0):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        rows={peer_id(row):copy.deepcopy(row) for row in (CHANNEL,SUPERGROUP,OTHER_CHANNEL)}
        base=types.Community(812,"Fixture community",PHOTO,STAMP,creator=True,access_hash=81)
        old=types.Community(813,"Other community",PHOTO,STAMP,creator=True,access_hash=82)
        base_id,old_id=peer_id(base),peer_id(old)
        rows.update({base_id:base,old_id:old})
        links={base_id:{},old_id:{}}
        about={base_id:"Synthetic",old_id:"Other"}
        joined=[base_id,old_id]
        pending={base_id:{},old_id:{}}
        writes=[]
        calls=[]
        for i in range(count):
            chat=types.Channel(2000+i,"Request fixture",PHOTO,STAMP,megagroup=True,access_hash=i+300)
            marked=peer_id(chat)
            rows[marked]=chat
            pending[base_id][marked]=types.CommunityPeerRequest(types.PeerChannel(chat.id),
                                                            HUMAN.id,STAMP,visible=(i%2==0))
        original=self.client.get_entity.side_effect
        async def get_entity(selector):
            return copy.deepcopy(rows[selector]) if selector in rows else original(selector)
        self.client.get_entity.side_effect=get_entity
        def link(comm,mid,visible):
            if isinstance(rows[mid],types.Channel):
                previous=rows[mid].linked_community_id
                if previous is not None:
                    links[peer_id(types.PeerChannel(previous))].pop(mid,None)
                rows[mid].linked_community_id=rows[comm].id
            links[comm][mid]=types.CommunityPeer(types.PeerChannel(rows[mid].id),
                                                can_view_history=True,visible=visible)
        def unlink(comm,mid):
            links[comm].pop(mid,None)
            pending[comm].pop(mid,None)
            if rows[mid].linked_community_id==rows[comm].id:
                rows[mid].linked_community_id=None
        def snapshot(mid):
            current=copy.deepcopy(rows[mid])
            if isinstance(current,types.Community):
                full=types.CommunityFull(current.id,about[mid],types.PhotoEmpty(1),
                        list(copy.deepcopy(links[mid]).values()),admins_count=1,
                        peer_link_requests_pending=len(pending[mid]))
                if mode=="wrong_full":
                    full.id+=1
                return types.messages.ChatFull(full,[current],[])
            return channel_full(current,"Fixture")
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.communities.GetJoinedCommunitiesRequest):
                visible=[copy.deepcopy(rows[mid]) for mid in joined]
                return types.messages.ChatsSlice(len(visible)+1,visible) if mode=="partial_joined" else types.messages.Chats(visible)
            if isinstance(req,functions.channels.GetFullChannelRequest):
                if writes and mode=="readback_lost":
                    raise ConnectionError()
                return snapshot(peer_id(req.channel))
            if isinstance(req,functions.communities.GetPeerLinkRequestsRequest):
                mid=peer_id(req.community)
                start=int(req.offset.removeprefix("cursor-")) if req.offset else 0
                requests=list(pending[mid].values())
                stop=min(len(requests),start+req.limit)
                cursor=f"cursor-{stop}" if stop<len(requests) else None
                if mode=="cursor_repeat" and req.offset:
                    cursor=req.offset
                return communities.PeerLinkRequests(len(requests),
                    copy.deepcopy(requests[start:stop]),[],[],next_offset=cursor)
            if isinstance(req,functions.communities.GetParticipantJoinedChatsRequest):
                self.assertEqual(peer_id(req.participant),HUMAN.id)
                chat=rows[peer_id(CHANNEL)]
                group=rows[peer_id(SUPERGROUP)]
                return communities.ParticipantJoinedChats([chat.id],[group.id],
                                                          [copy.deepcopy(chat),copy.deepcopy(group)],[])
            writes.append(req)
            if mode=="rejected":
                raise errors.ChatAdminRequiredError(None)
            if mode=="lost":
                raise ConnectionError()
            if mode=="unchanged":
                return True
            if isinstance(req,functions.communities.CreateRequest):
                new=types.Community(899,req.title,PHOTO,STAMP,creator=True,access_hash=991)
                mid=peer_id(new)
                rows[mid]=new
                links[mid]={}
                about[mid]=req.about or ""
                joined.append(mid)
                pending[mid]={}
                link(mid,peer_id(req.peer),not req.hidden)
                return types.Updates([],[],[new],STAMP,1)
            comm=peer_id(req.community)
            if isinstance(req,functions.communities.ToggleCommunityCollapsedInDialogsRequest):
                rows[comm].collapsed_in_dialogs=req.collapsed
                return types.Updates([],[],[rows[comm]],STAMP,1)
            mid=peer_id(req.peer)
            if isinstance(req,functions.communities.TogglePeerLinkRequest):
                self.assertEqual(sum(bool(getattr(req,k)) for k in ("visible","hidden","deleted")),1)
                if req.deleted:
                    unlink(comm,mid)
                elif mode=="pending":
                    pending[comm][mid]=types.CommunityPeerRequest(types.PeerChannel(rows[mid].id),
                                                                 HUMAN.id,STAMP,visible=req.visible)
                else:
                    link(comm,mid,bool(req.visible))
                    if mode=="wrong_link":
                        rows[mid].linked_community_id=rows[old_id].id
                return True
            if isinstance(req,functions.communities.TogglePeerLinkRequestApprovalRequest):
                request=pending[comm].pop(mid)
                if not req.reject:
                    link(comm,mid,bool(request.visible))
                return True
            raise AssertionError(type(req))
        self.client.side_effect=native
        assoc=await self.core.dispatch("peer_associate",{**ACCOUNT,"marked_id":base_id})
        self.assertTrue(assoc["ok"],assoc)
        return assoc["result"]["target"],base_id,old_id,rows,links,pending,joined,writes,calls,link

    async def test_discovery_membership_collapse_and_participant_chats(self):
        alias,mid,old,rows,links,pending,joined,writes,calls,link=await self.fixture()
        link(mid,peer_id(CHANNEL),True)
        r=await self.core.dispatch("community_list",ACCOUNT)
        self.assertTrue(r["ok"],r)
        self.assertEqual([p["marked_id"] for p in r["result"]["peers"]],[mid,old])
        r=await self.call(alias,"community_inspect")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["peers"],[{"marked_id":peer_id(CHANNEL),"visible":True,"can_view_history":True}])
        self.assertEqual(r["result"]["role"],"creator")
        r=await self.call(alias,"membership_read")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["state"],"creator")
        self.assertEqual(r["result"]["basis"],"native_joined_communities")
        r=await self.call(alias,"community_collapsed_set",operation_id="collapse",collapsed=True)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["collapsed"])
        self.assertEqual(await self.call(alias,"community_collapsed_set",operation_id="collapse",collapsed=True),r)
        self.assertEqual(len(writes),1)
        r=await self.call(alias,"community_participant_chats",participant_id=HUMAN.id)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["peers"],[
            {"marked_id":peer_id(CHANNEL),"creator":True,"joined":False},
            {"marked_id":peer_id(SUPERGROUP),"creator":False,"joined":True}])
        joined.remove(mid)
        r=await self.call(alias,"membership_read")
        self.assertEqual(r["result"]["state"],"not_member")
        self.assertNotIn("access_hash",str(r))

    async def test_joined_inventory_resolves_real_get_channels_failure(self):
        alias,mid,old,rows,links,pending,joined,writes,calls,link=await self.fixture()
        original=self.client.get_entity.side_effect
        async def get_entity(selector):
            if selector in (mid,old,peer_id(types.PeerChannel(9999))):
                raise errors.BadRequestError(
                    functions.channels.GetChannelsRequest([]),"CHANNEL_INVALID",400)
            return await original(selector)
        self.client.get_entity.side_effect=get_entity
        session=self.core.sessions["alice"]
        session.targets.clear()
        result=await self.core.dispatch("peer_associate",{**ACCOUNT,"marked_id":mid})
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["target"],alias)
        self.assertFalse(result["result"]["created"])
        result=await self.call(alias,"community_inspect")
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["role"],"creator")
        self.assertTrue(any(isinstance(req,functions.communities.GetJoinedCommunitiesRequest) for req in calls))
        missing=await self.core.dispatch("peer_resolve",{**ACCOUNT,"marked_id":peer_id(types.PeerChannel(9999))})
        self.assertFalse(missing["ok"],missing)
        self.assertEqual(missing["error"]["provider_error"],"BadRequestError")
        self.assertFalse(writes)
        self.assertNotIn("access_hash",str(result))

    async def test_native_creation_and_scenario_association(self):
        _,_,_,rows,_,_,_,writes,_,_=await self.fixture()
        scope={**ACCOUNT,"target":"channel"}
        plan={"run_id":"create-community","steps":[
            {"id":"create","action":"community_create","scope":scope,
             "args":{"title":"New community","about":"Fixture","hidden":True}},
            {"id":"select","action":"peer_associate","scope":ACCOUNT,
             "args":{"marked_id":{"$ref":"create","path":["result","marked_id"]}}},
            {"id":"read","action":"community_inspect","scope":{**ACCOUNT,"target_from":"select"},"args":{}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"read","path":["result","title"]},
                "equals":"New community"}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(len(writes),1)
        self.assertEqual(rows[peer_id(CHANNEL)].linked_community_id,899)

    async def test_creation_failure_and_existing_grant(self):
        alias,mid,old,_,_,_,_,writes,_,_=await self.fixture("readback_lost")
        args={"operation_id":"lost-created","title":"Fixture","hidden":False}
        r=await self.call("channel","community_create",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"]["marked_id"],peer_id(types.PeerChannel(899)))
        self.assertEqual(await self.call("channel","community_create",**args),r)
        self.assertEqual(len(writes),1)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["community_create"],peer_ids=[peer_id(CHANNEL)])
        r=await self.call("channel","community_create",operation_id="narrow",title="Fixture")
        self.assertEqual(r["error"]["kind"],"authority_peer_unverified")
        self.assertEqual(len(writes),1)

    async def test_link_visibility_move_unlink(self):
        alias,mid,old,rows,links,pending,_,writes,_,link=await self.fixture()
        selected=peer_id(CHANNEL)
        link(old,selected,False)
        for state in ("visible","hidden","deleted"):
            args={"operation_id":state,"marked_id":selected,"state":state}
            r=await self.call(alias,"community_link_set",**args)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["state"],state)
            self.assertEqual(await self.call(alias,"community_link_set",**args),r)
            if state=="visible":
                self.assertEqual(r["result"]["affected_peer_ids"],sorted([selected,old]))
                self.assertNotIn(selected,links[old])
            if state=="deleted":
                self.assertNotIn(selected,links[mid])
            else:
                self.assertEqual(bool(links[mid][selected].visible),state=="visible")
        self.assertEqual(len(writes),3)

    async def test_pending_submission_and_decision(self):
        alias,mid,old,rows,links,pending,_,writes,_,_=await self.fixture("pending")
        selected=peer_id(SUPERGROUP)
        r=await self.call(alias,"community_link_set",operation_id="request",marked_id=selected,state="hidden")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["state"],"pending")
        self.assertNotIn(selected,links[mid])
        self.assertIn(selected,pending[mid])
        r=await self.call(alias,"community_request_decide",operation_id="approve",marked_id=selected,approve=True)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["approved"])
        self.assertEqual(r["result"]["linked_state"],"hidden")
        self.assertIn(selected,links[mid])
        self.assertNotIn(selected,pending[mid])
        second=peer_id(OTHER_CHANNEL)
        r=await self.call(alias,"community_link_set",operation_id="request2",marked_id=second,state="visible")
        self.assertTrue(r["ok"],r)
        r=await self.call(alias,"community_request_decide",operation_id="decline",marked_id=second,approve=False)
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["approved"])
        self.assertEqual(r["result"]["linked_state"],"not_linked")
        self.assertEqual(len(writes),4)

    async def test_provider_pagination_and_partial_cursor(self):
        alias,mid,old,rows,links,pending,_,writes,calls,_=await self.fixture(count=205)
        r=await self.call(alias,"community_link_requests",offset=99,limit=105)
        self.assertTrue(r["ok"],r)
        self.assertEqual(len(r["result"]["peers"]),105)
        self.assertEqual(r["result"]["next_offset"],204)
        self.assertEqual(r["result"]["peers"][0]["marked_id"],list(pending[mid])[99])
        pages=[req for req in calls if isinstance(req,functions.communities.GetPeerLinkRequestsRequest)]
        self.assertEqual([req.limit for req in pages],[100,100,4])
        r=await self.call(alias,"community_link_requests",offset=204,limit=10)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["complete"])
        self.assertEqual(len(r["result"]["peers"]),1)
        self.assertNotIn("cursor-",str(r))
        self.session.targets.clear()
        alias,mid,_,_,_,_,_,_,_,_=await self.fixture("cursor_repeat",count=205)
        r=await self.call(alias,"community_link_requests",limit=205)
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["complete"])
        self.assertEqual(r["result"]["reason"],"community_request_cursor_unavailable")

    async def test_related_authority_and_uncertain_replay(self):
        alias,mid,old,rows,links,pending,_,writes,calls,link=await self.fixture("wrong_link",count=2)
        selected=peer_id(CHANNEL)
        link(old,selected,False)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["community_link_set","community_link_requests","community_participant_chats"],
            peer_ids=[mid,selected,HUMAN.id,next(iter(pending[mid]))])
        r=await self.call(alias,"community_link_requests")
        self.assertTrue(r["ok"],r)
        self.assertEqual(len(r["result"]["peers"]),1)
        self.assertTrue(r["result"]["peer_selection_partial"])
        r=await self.call(alias,"community_participant_chats",participant_id=HUMAN.id)
        self.assertTrue(r["ok"],r)
        self.assertEqual(len(r["result"]["peers"]),1)
        denied=await self.call(alias,"community_link_set",operation_id="denied",marked_id=selected,state="visible")
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        args={"operation_id":"wrong","marked_id":selected,"state":"visible"}
        r=await self.call(alias,"community_link_set",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"]["affected_peer_ids"],sorted([old,selected]))
        self.assertEqual(await self.call(alias,"community_link_set",**args),r)
        self.assertEqual(len(writes),1)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["operation","community_link_set"],peer_ids=[mid,selected])
        r=await self.call(alias,"operation",operation_id="wrong")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")

    async def test_partial_joined_inventory_does_not_confirm_absence(self):
        alias,mid,old,_,_,_,joined,_,_,_=await self.fixture("partial_joined")
        joined.remove(mid)
        r=await self.call(alias,"membership_read")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["state"],"unknown")
        self.assertIsNone(r["result"]["is_member"])


del ContextTests
