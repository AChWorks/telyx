# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native shared folder effects, identity, membership and private references."""
import copy
import hashlib
import unittest
from datetime import datetime,timezone

from telethon import functions,types,utils,errors
from telyx.config import AccountAccess
from telyx.core import Core
from telyx.models import FolderInviteInspect,normalize_folder_invite
from telyx.operator_scenarios import display_plan
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,NativeContextSession,GROUP,CHANNEL,SUPERGROUP,OTHER_CHANNEL
from test_chat_management import ACCOUNT,PHOTO,channel_full

NOW=datetime(2026,12,3,tzinfo=timezone.utc)
OLD_GROUP=peer_id(GROUP)
BROADCAST=peer_id(CHANNEL)
SUPER=peer_id(SUPERGROUP)
OTHER=peer_id(OTHER_CHANNEL)
DEST=peer_id(types.PeerChannel(777))
INCOMING="incoming_fixture"
EXPORTED="exported_fixture"
ORIGINAL="original_fixture"


def ref(slug):
    return hashlib.sha256(slug.encode()).hexdigest()


def native_ref(mid):
    raw,kind=utils.resolve_id(mid)
    return kind(raw)


class SharedFolderTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown

    async def call(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    def fixture(self,mode="normal"):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        entities={peer_id(x):copy.deepcopy(x) for x in (GROUP,CHANNEL,SUPERGROUP,OTHER_CHANNEL)}
        entities[DEST]=types.Channel(777,"Migrated fixture",PHOTO,NOW,megagroup=True,access_hash=700)
        def inputs(ids):
            return [utils.get_input_peer(entities[mid]) for mid in ids]
        def invite(slug,title,ids):
            return types.ExportedChatlistInvite(title,"https://t.me/addlist/"+slug,
                                                [native_ref(mid) for mid in ids])
        def shared(fid,ids,*,title="Shared",exported=False):
            return types.DialogFilterChatlist(fid,types.TextWithEntities(title,[]),
                                               [],inputs(ids),has_my_invites=exported)
        folders={0:types.DialogFilterDefault(),
                 2:types.DialogFilter(2,types.TextWithEntities("Original",[]),[],
                                     inputs([OLD_GROUP,BROADCAST]),[]),
                 3:shared(3,[BROADCAST,SUPER],exported=True)}
        invites={3:{ORIGINAL:invite(ORIGINAL,"Existing",[BROADCAST,SUPER])}}
        state={"folders":folders,"invites":invites,"imported":None,
               "members":{BROADCAST,SUPER},"updates":[],"new_slug":EXPORTED}
        calls=[]
        writes=[]
        original=self.client.get_entity.side_effect
        async def get_entity(selector):
            if selector==OLD_GROUP and entities[OLD_GROUP].migrated_to is not None:
                # A convenience entity lookup may redirect after migration.
                return copy.deepcopy(entities[DEST])
            if selector in entities:
                return copy.deepcopy(entities[selector])
            return original(selector)
        self.client.get_entity.side_effect=get_entity
        def updates():
            return types.Updates([],[],[],NOW,1)
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.messages.GetDialogFiltersRequest):
                if writes and mode=="lost_folder_readback":
                    raise ConnectionError()
                return types.messages.DialogFilters(copy.deepcopy(list(folders.values())))
            if isinstance(req,functions.chatlists.GetExportedInvitesRequest):
                if writes and mode=="lost_invite_readback":
                    raise ConnectionError()
                return types.chatlists.ExportedInvites(
                    copy.deepcopy(list(invites.get(req.chatlist.filter_id,{}).values())),[],[])
            if isinstance(req,functions.messages.GetChatsRequest):
                self.assertEqual(req.id,[GROUP.id])
                return types.messages.Chats([copy.deepcopy(entities[OLD_GROUP])])
            if isinstance(req,functions.channels.GetFullChannelRequest):
                mid=peer_id(req.channel)
                full=channel_full(copy.deepcopy(entities[mid]),"Fixture")
                if mid==DEST:
                    full.full_chat.migrated_from_chat_id=GROUP.id+(mode=="bad_migration")
                    full.full_chat.migrated_from_max_id=80
                return full
            if isinstance(req,functions.channels.GetParticipantRequest):
                mid=peer_id(req.channel)
                if mid not in state["members"] or mode=="membership_mismatch":
                    raise errors.UserNotParticipantError(None)
                return types.channels.ChannelParticipant(
                    types.ChannelParticipantSelf(101,101,NOW),[],[])
            if isinstance(req,functions.chatlists.CheckChatlistInviteRequest):
                self.assertEqual(req.slug,INCOMING)
                candidates=[BROADCAST,SUPER,OTHER]
                inventory=[copy.deepcopy(entities[mid]) for mid in candidates]
                if state["imported"] is None:
                    if mode=="forbidden":
                        inventory[-1]=types.ChannelForbidden(OTHER_CHANNEL.id,7,"Unavailable",broadcast=True)
                    return types.chatlists.ChatlistInvite(
                        types.TextWithEntities("Fixture "+INCOMING,[]),
                        [native_ref(mid) for mid in candidates],inventory,[])
                current=[peer_id(p) for p in folders[state["imported"]].include_peers]
                return types.chatlists.ChatlistInviteAlready(state["imported"],
                    [native_ref(mid) for mid in candidates if mid not in current],
                    [native_ref(mid) for mid in candidates if mid in current],inventory,[])
            if isinstance(req,functions.chatlists.GetChatlistUpdatesRequest):
                return types.chatlists.ChatlistUpdates(
                    [native_ref(mid) for mid in state["updates"]],
                    [copy.deepcopy(entities[mid]) for mid in state["updates"]],[])
            if isinstance(req,functions.chatlists.GetLeaveChatlistSuggestionsRequest):
                return [native_ref(OTHER)]
            writes.append(req)
            if mode=="lost":
                raise ConnectionError()
            if isinstance(req,functions.chatlists.ExportChatlistInviteRequest):
                ids=[peer_id(p) for p in req.peers]
                if OLD_GROUP in ids:
                    entities[OLD_GROUP].migrated_to=types.InputChannel(777,700)
                    entities[OLD_GROUP].deactivated=True
                    ids=[DEST if mid==OLD_GROUP else mid for mid in ids]
                fid=req.chatlist.filter_id
                old=folders[fid]
                included=[DEST if peer_id(p)==OLD_GROUP else peer_id(p) for p in old.include_peers]
                folders[fid]=shared(fid,included,title=old.title.text,exported=True)
                result=invite(state["new_slug"],req.title,ids)
                invites.setdefault(fid,{})[state["new_slug"]]=result
                ack=copy.deepcopy(result)
                if mode=="wrong_export":
                    ack.peers=[native_ref(OTHER)]
                return types.chatlists.ExportedChatlistInvite(copy.deepcopy(folders[fid]),ack)
            if isinstance(req,functions.chatlists.EditExportedInviteRequest):
                item=invites[req.chatlist.filter_id][req.slug]
                if mode!="unchanged":
                    if req.title is not None:
                        item.title=req.title
                    if req.peers is not None:
                        item.peers=[native_ref(peer_id(p)) for p in req.peers]
                return copy.deepcopy(item)
            if isinstance(req,functions.chatlists.DeleteExportedInviteRequest):
                if mode!="unchanged":
                    invites[req.chatlist.filter_id].pop(req.slug)
                return True
            if isinstance(req,functions.chatlists.JoinChatlistInviteRequest):
                self.assertEqual(req.slug,INCOMING)
                ids=[peer_id(p) for p in req.peers]
                fid=state["imported"] or 8
                existing=[peer_id(p) for p in folders[fid].include_peers] if fid in folders else []
                folders[fid]=shared(fid,existing+ids)
                state["imported"]=fid
                state["members"].update(ids)
                return updates()
            if isinstance(req,functions.chatlists.JoinChatlistUpdatesRequest):
                ids=[peer_id(p) for p in req.peers]
                fid=req.chatlist.filter_id
                folders[fid].include_peers.extend(inputs(ids))
                state["members"].update(ids)
                state["updates"]=[mid for mid in state["updates"] if mid not in ids]
                return updates()
            if isinstance(req,functions.chatlists.HideChatlistUpdatesRequest):
                if mode!="unchanged":
                    state["updates"]=[]
                return True
            if isinstance(req,functions.chatlists.LeaveChatlistRequest):
                ids=[peer_id(p) for p in req.peers]
                if mode!="unchanged":
                    folders.pop(req.chatlist.filter_id)
                    state["members"].difference_update(ids)
                    state["imported"]=None
                return updates()
            raise AssertionError(type(req))
        self.client.side_effect=native
        return state,writes,calls

    async def test_export_migration_and_private_link_inventory(self):
        state,writes,_=self.fixture()
        before=await self.call("folder_invites_list",folder_id=2)
        self.assertTrue(before["ok"],before)
        self.assertEqual(before["result"]["invites"],[])
        args={"operation_id":"export","folder_id":2,"title":"Fixture link","peer_ids":[OLD_GROUP,BROADCAST]}
        r=await self.call("folder_invite_export",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["invite"],{"invite_ref":ref(EXPORTED),"title":"Fixture link",
                                               "peer_ids":[DEST,BROADCAST]})
        self.assertEqual(r["result"]["migrations"][0]["source_marked_id"],OLD_GROUP)
        self.assertEqual(r["result"]["migrations"][0]["destination_marked_id"],DEST)
        self.assertNotIn(EXPORTED,str(r))
        self.assertEqual(await self.call("folder_invite_export",**args),r)
        self.assertEqual(len(writes),1)
        self.assertEqual(self.core.accounts["alice"].targets["group"].peer_id,OLD_GROUP)
        listing=await self.call("folder_invites_list",folder_id=2)
        self.assertTrue(listing["ok"],listing)
        self.assertNotIn(EXPORTED,str(listing))
        link=await self.call("folder_invite_link",folder_id=2,invite_ref=ref(EXPORTED))
        self.assertEqual(link["result"]["link"],"https://t.me/addlist/"+EXPORTED)
        self.assertEqual(len(writes),1)

    async def test_edit_preserves_omissions_and_revoke(self):
        state,writes,_=self.fixture()
        r=await self.call("folder_invite_edit",folder_id=3,invite_ref=ref(ORIGINAL),
                          title="Renamed",operation_id="edit")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["invite"]["peer_ids"],[BROADCAST,SUPER])
        self.assertIsNone(writes[-1].peers)
        r=await self.call("folder_invite_edit",folder_id=3,invite_ref=ref(ORIGINAL),
                          peer_ids=[BROADCAST],operation_id="peers")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["invite"]["title"],"Renamed")
        self.assertIsNone(writes[-1].title)
        r=await self.call("folder_invite_delete",folder_id=3,invite_ref=ref(ORIGINAL),
                          operation_id="delete")
        self.assertTrue(r["ok"],r)
        self.assertEqual(state["members"],{BROADCAST,SUPER})
        self.assertIn(3,state["folders"])
        self.assertEqual((await self.call("folder_invites_list",folder_id=3))["result"]["invites"],[])
        self.assertEqual(len(writes),3)

    async def test_import_selection_updates_hide_and_leave(self):
        state,writes,_=self.fixture()
        r=await self.call("folder_invite_inspect",invite_slug="https://t.me/addlist/"+INCOMING)
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["imported"])
        self.assertNotIn(INCOMING,str(r))
        args={"operation_id":"join","invite_slug":"tg://addlist?slug="+INCOMING,"peer_ids":[BROADCAST]}
        r=await self.call("folder_invite_join",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["folder_id"],8)
        self.assertEqual([peer_id(p) for p in state["folders"][8].include_peers],[BROADCAST])
        self.assertEqual(await self.call("folder_invite_join",**{**args,"invite_slug":INCOMING}),r)
        self.assertNotIn(INCOMING,str(r))
        r=await self.call("folder_invite_join",**{**args,"operation_id":"already"})
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),1)
        state["updates"]=[SUPER,OTHER]
        r=await self.call("folder_updates_read",folder_id=8)
        self.assertEqual([p["marked_id"] for p in r["result"]["peers"]],[SUPER,OTHER])
        r=await self.call("folder_updates_join",folder_id=8,operation_id="update",peer_ids=[OTHER])
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["joined_peer_ids"],[OTHER])
        self.assertEqual(state["updates"],[SUPER])
        r=await self.call("folder_updates_hide",folder_id=8,operation_id="hide")
        self.assertTrue(r["ok"],r)
        self.assertEqual(state["updates"],[])
        self.assertEqual((await self.call("folder_leave_suggestions",folder_id=8))["result"]["peers"],
                         [{"marked_id":OTHER}])
        r=await self.call("folder_leave",folder_id=8,operation_id="leave",peer_ids=[OTHER])
        self.assertTrue(r["ok"],r)
        self.assertNotIn(8,state["folders"])
        self.assertEqual(state["members"],{BROADCAST,SUPER})
        self.assertEqual(len(writes),4)

    async def test_leave_empty_preserves_membership(self):
        state,writes,_=self.fixture()
        r=await self.call("folder_invite_join",operation_id="import",invite_slug=INCOMING,peer_ids=[OTHER])
        self.assertTrue(r["ok"],r)
        before=set(state["members"])
        r=await self.call("folder_leave",operation_id="keep",folder_id=8,peer_ids=[])
        self.assertTrue(r["ok"],r)
        self.assertEqual(state["members"],before)
        self.assertEqual(writes[-1].peers,[])

    async def test_partial_grants_and_historical_related_evidence(self):
        state,writes,_=self.fixture()
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["folder_invites_list","folder_invite_link","folder_invite_edit",
                     "folder_invite_join","folder_invite_inspect","account_operation","account_operation_list"],
            peer_ids=[BROADCAST])
        r=await self.call("folder_invites_list",folder_id=3)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["invites"][0]["peer_selection_partial"])
        self.assertEqual(r["result"]["invites"][0]["peer_ids"],[BROADCAST])
        r=await self.call("folder_invite_link",folder_id=3,invite_ref=ref(ORIGINAL))
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        r=await self.call("folder_invite_edit",folder_id=3,invite_ref=ref(ORIGINAL),
                          operation_id="denied",title="Changed")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        r=await self.call("folder_invite_inspect",invite_slug=INCOMING)
        self.assertEqual([x["marked_id"] for x in r["result"]["peers"]],[BROADCAST])
        self.assertTrue(r["result"]["peer_selection_partial"])
        r=await self.call("folder_invite_join",operation_id="denied-peer",invite_slug=INCOMING,peer_ids=[OTHER])
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        r=await self.call("folder_invite_edit",folder_id=3,invite_ref=ref(ORIGINAL),
                          operation_id="change",peer_ids=[BROADCAST])
        self.assertTrue(r["ok"],r)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["account_operation","account_operation_list"],peer_ids=[BROADCAST])
        r=await self.call("account_operation",operation_id="change")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        r=await self.call("account_operation_list")
        # A no-effect denial record contains no related-peer evidence.
        # The successful edit involving the now-excluded peer is hidden.
        self.assertNotIn("change",[row["operation_id"] for row in r["result"]["operations"]])

    async def test_uncertain_migration_and_invite_effect_replay_after_restart(self):
        for mode in ("bad_migration","wrong_export","lost_invite_readback","lost"):
            state,writes,_=self.fixture(mode)
            args={"operation_id":mode,"folder_id":2,"title":"Fixture","peer_ids":[OLD_GROUP,BROADCAST]}
            r=await self.call("folder_invite_export",**args)
            self.assertEqual(r["outcome"],"outcome_unknown",r)
            self.assertNotIn(EXPORTED,str(r))
            if mode!="lost":
                self.assertEqual(r["progress"]["invite_ref"],ref(EXPORTED))
            if mode=="bad_migration":
                self.assertEqual(r["progress"]["migration_candidates"],
                                 [{"source_marked_id":OLD_GROUP,"destination_marked_id":DEST}])
            self.assertEqual(await self.call("folder_invite_export",**args),r)
            self.assertEqual(len(writes),1)
        await self.core.close()
        self.core=Core(self.state,adapter=NativeContextSession)
        self.session=self.core.sessions["alice"]
        self.client=self.session.fake
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        r=await self.call("account_operation",operation_id="bad_migration")
        self.assertEqual(r["progress"]["migration_candidates"][0]["destination_marked_id"],DEST)
        self.client.assert_not_awaited()
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
             methods=["account_operation","account_operation_list"],peer_ids=[BROADCAST])
        r=await self.call("account_operation",operation_id="bad_migration")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.call("account_operation_list"))["result"]["operations"],[])

    async def test_invalid_or_inaccessible_peer_no_effect(self):
        state,writes,_=self.fixture("forbidden")
        for selected in ([OTHER],[-1000000123456]):
            r=await self.call("folder_invite_join",operation_id=str(selected),
                              invite_slug=INCOMING,peer_ids=selected)
            self.assertFalse(r["ok"],r)
        self.assertEqual(writes,[])
        r=await self.call("folder_invite_join",operation_id="invalid",
                          invite_slug="https://example.org/addlist/fixture",peer_ids=[BROADCAST])
        self.assertEqual(r["error"]["kind"],"invalid_request")

    async def test_membership_mismatch_after_import_not_confirmed(self):
        state,writes,_=self.fixture("membership_mismatch")
        args={"operation_id":"wrong-member","invite_slug":INCOMING,"peer_ids":[BROADCAST]}
        r=await self.call("folder_invite_join",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"]["folder_id"],8)
        self.assertEqual(await self.call("folder_invite_join",**args),r)
        self.assertEqual(len(writes),1)

    async def test_scenario_reference_and_private_display(self):
        state,writes,_=self.fixture()
        plan={"run_id":"share-folder","steps":[
            {"id":"preview","action":"folder_invite_inspect","scope":ACCOUNT,
             "args":{"invite_slug":INCOMING}},
            {"id":"export","action":"folder_invite_export","scope":ACCOUNT,
             "args":{"folder_id":3,"title":"New share","peer_ids":[BROADCAST]}},
            {"id":"revoke","action":"folder_invite_delete","scope":ACCOUNT,
             "args":{"folder_id":3,"invite_ref":{"$ref":"export","path":["result","invite","invite_ref"]}}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"revoke","path":["result","deleted"]},"equals":True}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertNotIn(INCOMING,str(r))
        self.assertNotIn(EXPORTED,str(r))
        self.assertNotIn(INCOMING,str(display_plan(plan)))
        self.assertEqual(len(writes),2)


del ContextTests
