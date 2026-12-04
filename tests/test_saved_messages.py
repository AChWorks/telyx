# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Saved Messages through shared Core; real TL requests, scoped private fixture."""
import copy
import unittest
from datetime import datetime,timezone
from unittest.mock import Mock

from telethon import functions,types,utils,errors
from telyx.config import AccountAccess
from telyx.native_saved import ANONYMOUS_SOURCE
from telyx.peers import peer_id
import test_peer_contexts as ctx

ACCOUNT={"network":"main","account":"alice"}
ACTOR=101
GID=peer_id(ctx.GROUP)
CID=peer_id(ctx.CHANNEL)
MID=ctx.HUMAN.id
NOW=datetime(2026,12,4,tzinfo=timezone.utc)


def native_peer(mid):
    raw,cls=utils.resolve_id(mid)
    return cls(raw)


def native_input(mid):
    if mid==ACTOR:
        return types.InputPeerSelf()
    raw,cls=utils.resolve_id(mid)
    if cls is types.PeerUser:
        return types.InputPeerUser(raw,123)
    if cls is types.PeerChat:
        return types.InputPeerChat(raw)
    return types.InputPeerChannel(raw,321)


def saved(mid,identifier,*,legacy=False,tagged=False):
    message=types.Message(identifier,types.PeerUser(ACTOR),date=NOW,message=f"fixture {identifier}",out=True,
                          from_id=types.PeerUser(ACTOR),saved_peer_id=None if legacy else native_peer(mid))
    if legacy and mid!=ACTOR:
        message.fwd_from=types.MessageFwdHeader(NOW,from_name="Hidden") if mid==ANONYMOUS_SOURCE else types.MessageFwdHeader(
            NOW,from_id=types.PeerUser(MID),saved_from_peer=native_peer(mid),saved_from_msg_id=7)
    if tagged:
        message.reactions=types.MessageReactions([types.ReactionCount(types.ReactionEmoji("x"),1,chosen_order=0)],
                                                  reactions_as_tags=True)
    return message


class SavedMessagesTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ctx.ContextTests.asyncSetUp
    asyncTearDown=ctx.ContextTests.asyncTearDown

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    async def call(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    def fixture(self):
        self.grant()
        state={"messages":{mid:[saved(mid,identifier,legacy=legacy,tagged=tagged) for identifier,legacy,tagged in specs]
            for mid,specs in {ACTOR:[(100,True,False),(99,False,False)],
                             GID:[(80,False,True),(70,True,False),(60,False,False)],
                             CID:[(90,False,False)],MID:[(65,False,False)],
                             ANONYMOUS_SOURCE:[(50,True,False)]}.items()},
               "pinned":[ACTOR,CID],"tags":[types.SavedReactionTag(types.ReactionEmoji("x"),1,title="Fixture")],
               "fault":None,"page_size":1,"clear_calls":0}
        calls=[]
        writes=[]
        def mid(ref):
            return ACTOR if isinstance(ref,types.InputPeerSelf) else peer_id(ref)
        def dialog(key):
            return types.SavedDialog(native_peer(key),state["messages"][key][0].id,pinned=key in state["pinned"])
        def dlg_result(keys,*,count=None):
            rows=[dialog(key) for key in keys if state["messages"].get(key)]
            messages=[copy.deepcopy(state["messages"][key][0]) for key in keys if state["messages"].get(key)]
            if state["fault"]=="wrong_cursor" and messages:
                messages[-1].saved_peer_id=native_peer(MID)
            if count is not None:
                return types.messages.SavedDialogsSlice(count,rows,messages,[],[])
            return types.messages.SavedDialogs(rows,messages,[],[])
        def messages_result(rows,count=None):
            return (types.messages.Messages(copy.deepcopy(rows),[],[],[]) if count is None else
                    types.messages.MessagesSlice(count,copy.deepcopy(rows),[],[],[]))
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.messages.GetPinnedSavedDialogsRequest):
                return dlg_result(state["pinned"],count=len(state["pinned"])+1 if state["fault"]=="incomplete_pins" else None)
            if isinstance(req,functions.messages.GetSavedDialogsRequest):
                self.assertIsNone(req.parent_peer)
                self.assertTrue(req.exclude_pinned)
                keys=[key for key in state["messages"] if key not in state["pinned"] and state["messages"][key]]
                keys.sort(key=lambda key:state["messages"][key][0].id,reverse=True)
                start=0 if isinstance(req.offset_peer,types.InputPeerEmpty) else keys.index(mid(req.offset_peer))+1
                count=len(keys)
                if state["fault"]=="duplicate_page":
                    start=0
                page=keys[start:start+min(req.limit,state["page_size"])]
                return dlg_result(page,count=count) if start+len(page)<count else dlg_result(page)
            if isinstance(req,functions.messages.GetSavedDialogsByIDRequest):
                self.assertIsNone(req.parent_peer)
                if writes and state["fault"]=="lost_readback":
                    raise ConnectionError()
                key=mid(req.ids[0])
                return dlg_result([MID if state["fault"]=="wrong_dialog" else key])
            if isinstance(req,(functions.messages.GetSavedHistoryRequest,functions.messages.SearchRequest)):
                self.assertIsNone(getattr(req,"parent_peer",None))
                key=mid(req.saved_peer_id if isinstance(req,functions.messages.SearchRequest) else req.peer)
                if isinstance(req,functions.messages.SearchRequest):
                    self.assertIsInstance(req.peer,types.InputPeerSelf)
                if state["fault"]=="partial_history":
                    return messages_result([types.MessageEmpty(1,None)],count=3)
                rows=[m for m in state["messages"].get(key,[]) if (not req.offset_id or m.id<req.offset_id)
                    and (not req.max_id or m.id<req.max_id)]
                if isinstance(req,functions.messages.SearchRequest):
                    rows=[m for m in rows if req.q in m.message and (not req.saved_reaction or
                        m.reactions is not None and m.reactions.reactions_as_tags)]
                if state["fault"]=="wrong_source" and rows:
                    rows=[copy.deepcopy(rows[0])]
                    rows[0].saved_peer_id=native_peer(MID)
                if state["fault"]=="wrong_parent" and rows:
                    rows=[copy.deepcopy(rows[0])]
                    rows[0].peer_id=native_peer(GID)
                if state["fault"]=="lost_clear_readback" and writes:
                    raise ConnectionError()
                page=rows[:min(req.limit,state["page_size"])]
                return messages_result(page,count=len(rows)) if len(page)<len(rows) else messages_result(page)
            if isinstance(req,functions.messages.GetSavedReactionTagsRequest):
                if state["fault"]=="tag_not_modified" and req.hash==0:
                    return types.messages.SavedReactionTagsNotModified()
                if state["fault"]=="tag_no_snapshot":
                    return types.messages.SavedReactionTagsNotModified()
                return types.messages.SavedReactionTags(copy.deepcopy(state["tags"]),5)
            if isinstance(req,functions.messages.GetDefaultTagReactionsRequest):
                return types.messages.Reactions(6,[types.ReactionEmoji("x"),types.ReactionCustomEmoji(9)])
            if isinstance(req,functions.messages.GetMessagesRequest):
                wanted=req.id[0].id
                rows=[m for items in state["messages"].values() for m in items if m.id==wanted]
                return messages_result(rows)
            writes.append(req)
            if state["fault"]=="premium":
                raise errors.PremiumAccountRequiredError(req)
            if state["fault"]=="lost_ack":
                raise ConnectionError()
            if isinstance(req,functions.messages.ToggleSavedDialogPinRequest):
                key=mid(req.peer.peer)
                if state["fault"]!="unchanged":
                    if req.pinned:
                        state["pinned"].insert(0,key)
                    else:
                        state["pinned"].remove(key)
                return True
            if isinstance(req,functions.messages.ReorderPinnedSavedDialogsRequest):
                self.assertFalse(req.force)
                if state["fault"]!="unchanged":
                    state["pinned"]=[mid(ref.peer) for ref in req.order]
                return True
            if isinstance(req,functions.messages.DeleteSavedHistoryRequest):
                self.assertIsNone(req.parent_peer)
                self.assertGreater(req.max_id,0)
                key=mid(req.peer)
                state["clear_calls"]+=1
                if state["fault"]=="partial_delete_failure" and state["clear_calls"]>1:
                    raise errors.FloodWaitError(req,capture=2)
                rows=state["messages"][key]
                eligible=[m for m in rows if m.id<=req.max_id]
                if state["fault"]!="unchanged" and eligible:
                    rows.remove(eligible[-1])
                if not rows and key in state["pinned"]:
                    state["pinned"].remove(key)
                count=sum(m.id<=req.max_id for m in rows)
                return types.messages.AffectedHistory(100+state["clear_calls"],1,
                        0 if state["fault"]=="unchanged" else count)
            if isinstance(req,functions.messages.UpdateSavedReactionTagRequest):
                if state["fault"]!="unchanged":
                    state["tags"][0].title=req.title
                return True
            if isinstance(req,functions.messages.SendReactionRequest):
                self.assertIsInstance(req.peer,types.InputPeerSelf)
                message=next(m for items in state["messages"].values() for m in items if m.id==req.msg_id)
                if state["fault"]!="unchanged":
                    message.reactions=types.MessageReactions(
                        [types.ReactionCount(r,1,chosen_order=i) for i,r in enumerate(req.reaction)],reactions_as_tags=True)
                return types.Updates([],[],[],NOW,0)
            raise AssertionError(type(req))
        self.client.side_effect=native
        self.client.get_input_entity.side_effect=native_input
        return state,calls,writes

    async def test_inventory_pinned_order_and_exact_cursor_including_anonymous(self):
        state,calls,writes=self.fixture()
        r=await self.call("saved_dialogs_list",limit=20)
        self.assertTrue(r["ok"],r)
        result=r["result"]
        self.assertTrue(result["complete"],result)
        self.assertEqual([v["marked_id"] for v in result["peers"]],[ACTOR,CID,GID,MID,ANONYMOUS_SOURCE])
        self.assertEqual(result["peers"][-1]["source_kind"],"anonymous")
        r=await self.call("saved_dialogs_list",limit=2)
        self.assertEqual(r["result"]["next_offset"],2)
        r=await self.call("saved_dialogs_list",offset=2,limit=2)
        self.assertEqual([v["marked_id"] for v in r["result"]["peers"]],[GID,MID])
        self.assertEqual(r["result"]["next_offset"],4)
        r=await self.call("saved_dialogs_list",pinned_only=True)
        self.assertEqual([v["marked_id"] for v in r["result"]["peers"]],[ACTOR,CID])
        self.assertTrue(r["result"]["complete"])
        r=await self.call("saved_dialog_read",saved_peer_id=GID)
        self.assertEqual(r["result"]["dialog"]["top_message_id"],80)
        self.assertEqual(writes,[])

    async def test_native_scope_and_pagination_failures(self):
        for fault,method,args,error in (
            ("wrong_cursor","saved_dialogs_list",{},"saved_dialog_cursor_identity_mismatch"),
            ("wrong_dialog","saved_dialog_read",{"saved_peer_id":GID},"saved_dialog_identity_mismatch"),
            ("wrong_source","saved_history",{"saved_peer_id":GID},"saved_message_scope_mismatch"),
            ("wrong_parent","saved_history",{"saved_peer_id":GID},"saved_message_parent_mismatch")):
            state,calls,writes=self.fixture()
            state["fault"]=fault
            r=await self.call(method,**args)
            self.assertEqual(r["error"]["kind"],error,r)
            self.assertEqual(writes,[])
        state,calls,writes=self.fixture()
        state["fault"]="duplicate_page"
        r=await self.call("saved_dialogs_list")
        self.assertFalse(r["result"]["complete"])
        self.assertEqual(r["result"]["reason"],"saved_dialog_pagination_changed")
        state["fault"]="partial_history"
        r=await self.call("saved_history",saved_peer_id=GID)
        self.assertFalse(r["result"]["complete"])
        self.assertEqual(r["result"]["messages"],[])

    async def test_exact_history_self_legacy_anonymous_and_tag_search(self):
        state,calls,writes=self.fixture()
        for key,expected in ((ACTOR,[100,99]),(GID,[80,70,60]),(ANONYMOUS_SOURCE,[50])):
            r=await self.call("saved_history",saved_peer_id=key,limit=20)
            self.assertTrue(r["ok"],r)
            self.assertTrue(r["result"]["complete"])
            self.assertEqual([m["message_id"] for m in r["result"]["messages"]],expected)
            self.assertTrue(all(m["saved_peer_id"]==key for m in r["result"]["messages"]))
        r=await self.call("saved_history",saved_peer_id=GID,limit=1)
        self.assertEqual(r["result"]["next_before_id"],80)
        r=await self.call("saved_history",saved_peer_id=GID,before_id=80)
        self.assertEqual([m["message_id"] for m in r["result"]["messages"]],[70,60])
        self.assertEqual(r["result"]["messages"][0]["saved_source_basis"],"legacy_saved_from_peer")
        r=await self.call("saved_search",saved_peer_id=GID,query="fixture",tags=[{"kind":"emoji","emoji":"x"}])
        self.assertTrue(r["ok"],r)
        self.assertEqual([m["message_id"] for m in r["result"]["messages"]],[80])
        self.assertEqual(r["result"]["messages"][0]["tag_state"]["mode"],"tags")
        self.assertEqual(r["result"]["messages"][0]["tag_filter_evidence"],"all_requested_present")
        self.assertEqual(peer_id(calls[-1].saved_peer_id),GID)
        r=await self.call("saved_search",saved_peer_id=GID,tags=[{"kind":"emoji","emoji":"not-observed"}])
        self.assertEqual(r["error"]["kind"],"saved_search_tag_mismatch",r)
        self.assertEqual(writes,[])

    async def test_scope_and_replay_with_changed_grant(self):
        state,calls,writes=self.fixture()
        self.grant("custom_access",methods=["saved_dialogs_list","saved_history","saved_dialog_pin","saved_dialog_order","account_operation"],peer_ids=[GID])
        r=await self.call("saved_dialogs_list")
        self.assertEqual([row["marked_id"] for row in r["result"]["peers"]],[GID])
        self.assertTrue(r["result"]["peer_selection_partial"])
        count=len(calls)
        r=await self.call("saved_history",saved_peer_id=CID)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(len(calls),count)
        r=await self.call("saved_dialog_order",operation_id="denied",peer_ids=[GID])
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])
        args={"operation_id":"pin","saved_peer_id":GID,"pinned":True}
        r=await self.call("saved_dialog_pin",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.call("saved_dialog_pin",**args),r)
        self.grant("custom_access",methods=["account_operation"],peer_ids=[CID])
        r=await self.call("account_operation",operation_id="pin")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(len(writes),1)

    async def test_pin_order_and_unknown_result(self):
        state,calls,writes=self.fixture()
        args={"operation_id":"pin","saved_peer_id":GID,"pinned":True}
        r=await self.call("saved_dialog_pin",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(state["pinned"],[GID,ACTOR,CID])
        args={"operation_id":"order","peer_ids":[CID,GID,ACTOR]}
        r=await self.call("saved_dialog_order",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(state["pinned"],args["peer_ids"])
        self.assertEqual(await self.call("saved_dialog_order",**args),r)
        for fault in ("incomplete_pins","unchanged"):
            state["fault"]=fault
            r=await self.call("saved_dialog_order",operation_id=fault,peer_ids=[ACTOR,GID,CID])
            self.assertFalse(r["ok"],r)
        state["fault"]="lost_readback"
        r=await self.call("saved_dialog_pin",operation_id="unknown",saved_peer_id=GID,pinned=False)
        # This preflight fails before mutation because prior writes exist in this fixture.
        self.assertFalse(r["ok"],r)
        state,calls,writes=self.fixture()
        state["fault"]="lost_readback"
        args={"operation_id":"unknown-readback","saved_peer_id":GID,"pinned":True}
        r=await self.call("saved_dialog_pin",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(await self.call("saved_dialog_pin",**args),r)
        self.assertEqual(len(writes),1)

    async def test_bounded_clear_native_pages_no_original_dialog_effect(self):
        state,calls,writes=self.fixture()
        args={"operation_id":"clear","saved_peer_id":GID,"max_id":70}
        r=await self.call("saved_dialog_clear",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["max_id"],70)
        self.assertEqual(r["result"]["acknowledged_pages"],2)
        self.assertEqual([m.id for m in state["messages"][GID]],[80])
        self.assertEqual([m.id for m in state["messages"][ACTOR]],[100,99])
        self.assertTrue(all(isinstance(w,functions.messages.DeleteSavedHistoryRequest) and w.max_id==70 for w in writes))
        self.assertEqual(await self.call("saved_dialog_clear",**args),r)
        self.assertEqual(len(writes),2)
        r=await self.call("saved_dialog_clear",operation_id="clear-rest",saved_peer_id=GID)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["max_id"],80)
        self.assertEqual(state["messages"][GID],[])

    async def test_clear_partial_failure_is_unknown_and_never_replayed(self):
        state,calls,writes=self.fixture()
        state["fault"]="partial_delete_failure"
        args={"operation_id":"partial","saved_peer_id":GID}
        r=await self.call("saved_dialog_clear",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"]["acknowledged_pages"],1)
        self.assertEqual(r["progress"]["max_id"],80)
        self.assertEqual(await self.call("saved_dialog_clear",**args),r)
        self.assertEqual(len(writes),2)

    async def test_tag_hash_zero_collision_requires_explicit_snapshot(self):
        state,calls,writes=self.fixture()
        state["tags"]=[]
        state["fault"]="tag_not_modified"
        r=await self.call("saved_tags_read")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["tags"],[])
        self.assertTrue(r["result"]["complete"])
        self.assertEqual([req.hash for req in calls if isinstance(req,functions.messages.GetSavedReactionTagsRequest)],[0,1])
        state["fault"]="tag_no_snapshot"
        r=await self.call("saved_tags_read")
        self.assertFalse(r["ok"],r)
        self.assertEqual(r["error"]["kind"],"saved_tag_inventory_unavailable")
        self.assertFalse(writes)

    async def test_tags_titles_and_exact_message_tag_mutation(self):
        state,calls,writes=self.fixture()
        r=await self.call("saved_tags_read",saved_peer_id=GID)
        self.assertEqual(r["result"]["tags"][0]["title"],"Fixture")
        r=await self.call("saved_tag_recommendations")
        self.assertEqual(r["result"]["reactions"][1],{"kind":"custom_emoji","document_id":9})
        args={"operation_id":"title","reaction":{"kind":"emoji","emoji":"x"},"title":"New"}
        r=await self.call("saved_tag_title_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertNotIn("New",str(r))
        self.assertEqual(await self.call("saved_tag_title_set",**args),r)
        r=await self.call("saved_tag_title_set",operation_id="untitle",reaction=args["reaction"],title=None)
        self.assertTrue(r["ok"],r)
        self.assertIsNone(state["tags"][0].title)
        args={"operation_id":"tags","saved_peer_id":GID,"message_id":80,
              "tags":[{"kind":"emoji","emoji":"y"},{"kind":"custom_emoji","document_id":9}]}
        r=await self.call("saved_message_tags_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["tag_state"]["tags"],args["tags"])
        self.assertEqual(await self.call("saved_message_tags_set",**args),r)
        r=await self.call("saved_message_tags_set",operation_id="clear-tags",saved_peer_id=GID,message_id=80,tags=[])
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["tag_state"]["tags"],[])
        self.assertEqual(len(writes),4)

    async def test_tags_legacy_wrong_peer_entitlement_and_stale_readback(self):
        state,calls,writes=self.fixture()
        state["messages"][GID][0].reactions.reactions_as_tags=False
        r=await self.call("saved_message_tags_set",operation_id="legacy",saved_peer_id=GID,message_id=80,tags=[])
        self.assertEqual(r["error"]["kind"],"saved_legacy_reactions_present")
        r=await self.call("saved_message_tags_set",operation_id="wrong-source",saved_peer_id=CID,message_id=80,tags=[])
        self.assertEqual(r["error"]["kind"],"saved_message_scope_mismatch")
        self.assertEqual(writes,[])
        state["messages"][GID][0].reactions.reactions_as_tags=True
        for fault in ("premium","unchanged"):
            state["fault"]=fault
            args={"operation_id":fault,"saved_peer_id":GID,"message_id":80,"tags":[{"kind":"emoji","emoji":"y"}]}
            r=await self.call("saved_message_tags_set",**args)
            self.assertEqual(r["outcome"],"provider_rejected" if fault=="premium" else "outcome_unknown",r)
            self.assertEqual(await self.call("saved_message_tags_set",**args),r)
        self.assertEqual(len(writes),2)

    async def test_models_scenario_and_update_authority(self):
        state,calls,writes=self.fixture()
        for method,params in (("saved_history",{"saved_peer_id":0}),
                              ("saved_dialog_order",{"operation_id":"x","peer_ids":[GID,GID]}),
                              ("saved_message_tags_set",{"operation_id":"x","saved_peer_id":GID,"message_id":80,
                               "tags":[{"kind":"emoji","emoji":"x"},{"kind":"emoji","emoji":"x"}]})):
            r=await self.call(method,**params)
            self.assertEqual(r["error"]["kind"],"invalid_request",r)
        plan={"run_id":"saved-fixture","steps":[
            {"id":"pin","action":"saved_dialog_pin","scope":ACCOUNT,"args":{"saved_peer_id":GID,"pinned":True}},
            {"id":"read","action":"saved_dialog_read","scope":ACCOUNT,"args":{"saved_peer_id":GID}},
            {"id":"verify","action":"assert","args":{"actual":{"$ref":"read","path":["result","dialog","pinned"]},"equals":True}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(len(writes),1)
        self.client.is_connected=Mock(return_value=True)
        await self.call("account_checkpoint")
        for u in (types.UpdateSavedDialogPinned(types.DialogPeer(native_peer(GID)),pinned=True),
                  types.UpdateSavedDialogPinned(types.DialogPeer(native_peer(CID)),pinned=True),
                  types.UpdatePinnedSavedDialogs([types.DialogPeer(native_peer(CID))]),
                  types.UpdateSavedReactionTags()):
            bytes(u)
            await self.session._observe_raw(self.client,u)
        self.grant("custom_access",methods=["account_events"],peer_ids=[GID])
        rows=(await self.call("account_events"))["result"]
        self.assertEqual([row["kind"] for row in rows],["saved_dialog_pin_changed","saved_dialog_order_changed","saved_reaction_tags_changed"])
        self.assertEqual(rows[0]["saved_peer_id"],GID)
        self.assertNotIn("order",rows[1])
        # A saved-message reaction update uses a saved bucket, not a
        # Monoforum user thread. Preserve the provider tag flag.
        from telyx.native_updates import normalize
        u=types.UpdateMessageReactions(types.PeerUser(ACTOR),80,types.MessageReactions(
            [types.ReactionCount(types.ReactionEmoji("x"),1)],reactions_as_tags=True),
            saved_peer_id=native_peer(GID))
        marked,event=list(normalize(u,ACTOR))[0]
        self.assertEqual(marked,ACTOR)
        self.assertEqual(event["saved_peer_id"],GID)
        self.assertTrue(event["reactions_as_tags"])
        self.assertNotIn("thread_peer_id",event)
