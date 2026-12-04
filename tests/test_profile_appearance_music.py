# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Profile appearance and music through typed Core and native TL fixtures."""
import copy
import base64
import unittest
from datetime import datetime,timezone

from telethon import errors,functions,types,utils
from telyx.config import AccountAccess
from telyx.peers import peer_id
import test_peer_contexts as ctx
from test_chat_management import channel_full

ACCOUNT={"network":"main","account":"alice"}
ACTOR=ctx.SELF.id
MID=ctx.HUMAN.id
CID=peer_id(ctx.CHANNEL)
NOW=datetime(2026,12,4,tzinfo=timezone.utc)


def song(mid,voice=False):
    return types.Document(mid,91,b"private-file-reference",NOW,"audio/mpeg",1234,2,
        [types.DocumentAttributeAudio(2,voice=voice,title="Fixture",performer="Synthetic")])


class AppearanceMusicTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ctx.ContextTests.asyncSetUp
    asyncTearDown=ctx.ContextTests.asyncTearDown

    async def call(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    def fixture(self):
        self.grant()
        actor=copy.deepcopy(ctx.SELF)
        actor.color=types.PeerColor(0,17)
        actor.profile_color=types.PeerColor(3)
        channel=copy.deepcopy(ctx.CHANNEL)
        channel.profile_color=types.PeerColor(1)
        state={"user":actor,"channel":channel,"tab":types.ProfileTabMedia(),"channel_tab":None,
               "songs":[song(41),song(42)],"source":ctx.native_message(ctx.HUMAN,mid=9),
               "fault":None,"page_size":1}
        state["source"].media=types.MessageMediaDocument(document=song(43))
        calls,writes=[],[]
        async def read_message(entity,*,ids):
            return copy.deepcopy(state["source"])
        self.client.get_messages.side_effect=read_message
        async def native(req):
            calls.append(req)
            bytes(req)
            fault=state["fault"]
            if isinstance(req,functions.users.GetFullUserRequest):
                if not isinstance(req.id,types.InputUserSelf):
                    self.assertEqual(peer_id(req.id),MID)
                    return types.users.UserFull(types.UserFull(MID,types.PeerSettings(),
                        types.PeerNotifySettings(),0,noforwards_peer_enabled=state["fault"]=="protected_source"),[],
                        [copy.deepcopy(ctx.HUMAN)])
                if writes and fault=="lost_readback":
                    raise ConnectionError()
                user=copy.deepcopy(actor)
                full=types.UserFull(ACTOR,types.PeerSettings(),types.PeerNotifySettings(),0,
                                    main_tab=copy.deepcopy(state["tab"]))
                if fault=="wrong_identity":
                    full.id=999
                return types.users.UserFull(full,[],[user])
            if isinstance(req,functions.channels.GetFullChannelRequest):
                self.assertEqual(peer_id(req.channel),CID)
                r=channel_full(copy.deepcopy(channel),"Fixture")
                r.full_chat.main_tab=copy.deepcopy(state["channel_tab"])
                return r
            if isinstance(req,(functions.help.GetPeerColorsRequest,functions.help.GetPeerProfileColorsRequest)):
                if fault=="hash_collision" and req.hash==0:
                    return types.help.PeerColorsNotModified()
                if fault=="no_snapshot":
                    return types.help.PeerColorsNotModified()
                color=(types.help.PeerColorProfileSet([1,2],[3],[4]) if isinstance(req,functions.help.GetPeerProfileColorsRequest)
                       else types.help.PeerColorSet([0x112233]))
                return types.help.PeerColors(5,[types.help.PeerColorOption(0),types.help.PeerColorOption(8,
                    hidden=True,colors=color,dark_colors=color,channel_min_level=3,group_min_level=5)])
            if isinstance(req,functions.account.GetDefaultBackgroundEmojisRequest):
                return types.EmojiList(1,[21,22])
            if isinstance(req,functions.users.GetSavedMusicRequest):
                self.assertIsInstance(req.id,types.InputUserSelf)
                if writes and fault=="lost_readback":
                    raise ConnectionError()
                if fault=="music_hash_collision" and req.hash==0:
                    return types.users.SavedMusicNotModified(len(state["songs"]))
                if fault=="music_no_snapshot":
                    return types.users.SavedMusicNotModified(len(state["songs"]))
                offset=0 if fault=="music_duplicate_page" else req.offset
                documents=copy.deepcopy(state["songs"][offset:offset+min(req.limit,state["page_size"])])
                if fault=="music_partial":
                    documents=[]
                return types.users.SavedMusic(len(state["songs"]),documents)
            writes.append(req)
            if fault=="premium":
                raise errors.PremiumAccountRequiredError(req)
            if fault=="boosts":
                raise errors.RPCError(req,"BOOSTS_REQUIRED",400)
            if fault=="lost_ack":
                raise ConnectionError()
            if isinstance(req,(functions.account.UpdateColorRequest,functions.channels.UpdateColorRequest)):
                own=isinstance(req,functions.account.UpdateColorRequest)
                entity=actor if own else channel
                if not own:
                    self.assertEqual(peer_id(req.channel),CID)
                field="profile_color" if req.for_profile else "color"
                if fault!="unchanged":
                    val=req.color if own else types.PeerColor(req.color,req.background_emoji_id)
                    setattr(entity,field,copy.deepcopy(val))
                    if req.for_profile and isinstance(entity.emoji_status,types.EmojiStatusCollectible):
                        entity.emoji_status=None
                    if fault=="collateral":
                        entity.color=types.PeerColor(99)
                return True if own else types.Updates([],[],[],NOW,0)
            if isinstance(req,(functions.account.SetMainProfileTabRequest,functions.channels.SetMainProfileTabRequest)):
                if fault!="unchanged":
                    state["tab" if isinstance(req,functions.account.SetMainProfileTabRequest) else "channel_tab"]=req.tab
                return True
            if isinstance(req,functions.account.SaveMusicRequest):
                target=req.id.id
                self.assertEqual(req.id.file_reference,b"private-file-reference")
                # Observed on Main and Test: an anchor on an unsaved
                # document is acknowledged without insertion.
                if req.after_id is not None and not any(d.id==target for d in state["songs"]):
                    return True
                if fault=="move_rejected" and req.after_id is not None:
                    raise errors.DocumentInvalidError(req)
                if fault!="unchanged":
                    doc=next((d for d in state["songs"] if d.id==target),state["source"].media.document)
                    rows=[d for d in state["songs"] if d.id!=target]
                    if not req.unsave:
                        pos=0 if req.after_id is None else [d.id for d in rows].index(req.after_id.id)+1
                        rows.insert(pos,doc)
                    state["songs"]=rows
                return fault!="wrong_ack"
            raise AssertionError(type(req))
        self.client.side_effect=native
        return state,calls,writes

    async def test_palette_catalog_and_hash_snapshot(self):
        state,calls,writes=self.fixture()
        state["fault"]="hash_collision"
        for kind in ("message","profile"):
            r=await self.call("profile_color_catalog",kind=kind)
            self.assertTrue(r["ok"],r)
            rows=r["result"]["palettes"]
            self.assertIsNone(rows[0]["light"])
            self.assertEqual(rows[1]["light"]["kind"],kind)
            self.assertTrue(rows[1]["hidden"])
            self.assertEqual(rows[1]["group_min_level"],5)
        r=await self.call("profile_background_emojis")
        self.assertEqual(r["result"]["document_ids"],[21,22])
        state["fault"]="no_snapshot"
        r=await self.call("profile_color_catalog",kind="profile")
        self.assertEqual(r["error"]["kind"],"profile_palette_catalog_unavailable")
        self.assertFalse(writes)

    async def test_own_color_replace_reset_and_tab_replay(self):
        state,calls,writes=self.fixture()
        before=(await self.call("account_profile_appearance_read"))["result"]
        self.assertEqual(before["message_color"]["color_id"],0)
        args={"operation_id":"palette","kind":"profile","value":{"color_id":8,"background_emoji_id":33}}
        r=await self.call("account_profile_color_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["profile_color"],{"kind":"custom",**args["value"]})
        self.assertEqual(r["result"]["message_color"],before["message_color"])
        self.assertEqual(await self.call("account_profile_color_set",**args),r)
        r=await self.call("account_profile_color_set",operation_id="reset",kind="profile",value=None)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["profile_color"],{"kind":"default"})
        r=await self.call("account_profile_tab_set",operation_id="tab",tab="music")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["main_tab"],"music")
        r=await self.call("account_profile_tab_set",operation_id="tab-same",tab="music")
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),3)

    async def test_collectible_color_native_effect_is_explicit(self):
        state,calls,writes=self.fixture()
        state["user"].profile_color=None
        state["user"].emoji_status=types.EmojiStatusCollectible(11,12,"Fixture","fixture",13,1,2,3,4)
        r=await self.call("account_profile_color_set",operation_id="replace-collectible",
                          kind="profile",value={"color_id":8})
        self.assertTrue(r["ok"],r)
        self.assertIsNone(r["result"]["emoji_status"])
        self.assertEqual(r["result"]["previous_emoji_status"]["collectible_id"],11)
        self.assertEqual(len(writes),1)

    async def test_channel_appearance_and_provider_boost_requirement(self):
        state,calls,writes=self.fixture()
        r=await self.call("chat_profile_appearance_read",target="channel")
        self.assertEqual(r["result"]["marked_id"],CID)
        args={"target":"channel","operation_id":"chat-color","kind":"profile","value":{"color_id":8}}
        r=await self.call("chat_profile_color_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["profile_color"]["color_id"],8)
        self.assertEqual(await self.call("chat_profile_color_set",**args),r)
        r=await self.call("chat_profile_tab_set",target="channel",operation_id="chat-tab",tab="posts")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["main_tab"],"posts")
        state["fault"]="boosts"
        r=await self.call("chat_profile_color_set",**{**args,"operation_id":"boost","value":{"color_id":9}})
        self.assertEqual(r["outcome"],"provider_rejected",r)
        self.assertEqual(r["error"]["provider_identifier"],"BOOSTS_REQUIRED")
        self.assertEqual(len(writes),3)

    async def test_appearance_unknown_effect_and_entitlement(self):
        for fault in ("unchanged","collateral","lost_readback","premium"):
            state,calls,writes=self.fixture()
            state["fault"]=fault
            args={"operation_id":fault,"kind":"profile","value":{"color_id":8}}
            r=await self.call("account_profile_color_set",**args)
            self.assertEqual(r["outcome"],"provider_rejected" if fault=="premium" else "outcome_unknown",r)
            self.assertEqual(await self.call("account_profile_color_set",**args),r)
            self.assertEqual(len(writes),1)
        state,calls,writes=self.fixture()
        state["fault"]="wrong_identity"
        r=await self.call("account_profile_appearance_read")
        self.assertEqual(r["error"]["kind"],"profile_readback_unconfirmed")
        self.assertFalse(writes)

    async def test_explicit_audio_metadata_shared_file_path(self):
        from telyx.models import SendMedia
        from telyx.native_file_content import prepare_file,verify_file_content
        from telyx.core import media_intent
        from telyx.config import TelyxError
        from unittest.mock import AsyncMock
        args={**ACCOUNT,"target":"saved","operation_id":"audio","filename":"fixture.wav",
              "content_base64":base64.b64encode(b"audio fixture").decode(),"expected_kind":"audio",
              "audio_metadata":{"duration":2,"title":"Fixture","performer":"Synthetic"}}
        req=SendMedia.model_validate(args)
        client=AsyncMock()
        client._file_to_media.return_value=(None,types.InputMediaUploadedDocument(
            types.InputFile(1,1,"fixture.wav","md5"),"audio/wav",[]),False)
        await prepare_file(client,req,req,lambda:None,lambda:None)
        native=client._file_to_media.call_args.kwargs["attributes"][0]
        self.assertIsInstance(native,types.DocumentAttributeAudio)
        self.assertEqual((native.duration,native.title,native.performer),(2,"Fixture","Synthetic"))
        msg=ctx.native_message(ctx.SELF,text="")
        msg.media=types.MessageMediaDocument(document=song(43))
        verify_file_content(msg,req,req,"audio_mismatch")
        msg.media.document.attributes[0].title="Different"
        with self.assertRaises(TelyxError):
            verify_file_content(msg,req,req,"audio_mismatch")
        intent=media_intent(req)
        self.assertIn("audio_metadata_sha256",intent)
        self.assertNotIn("Synthetic",str(intent))
        old=SendMedia.model_validate({k:v for k,v in args.items() if k!="audio_metadata"})
        self.assertNotIn("audio_metadata",old.model_dump())
        self.assertNotIn("audio_metadata_sha256",media_intent(old))

    async def test_music_page_and_explicit_snapshot(self):
        state,calls,writes=self.fixture()
        state["fault"]="music_hash_collision"
        r=await self.call("account_profile_music_list",limit=1)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["next_offset"],1)
        self.assertEqual(r["result"]["songs"][0]["document_id"],41)
        r=await self.call("account_profile_music_list",offset=1)
        self.assertTrue(r["result"]["complete"])
        self.assertEqual(r["result"]["songs"][0]["document_id"],42)
        self.assertNotIn("private-file-reference",str(r))
        for fault in ("music_partial","music_duplicate_page"):
            state["fault"]=fault
            r=await self.call("account_profile_music_list")
            self.assertFalse(r["result"]["complete"],r)
        state["fault"]="music_no_snapshot"
        r=await self.call("account_profile_music_list")
        self.assertEqual(r["error"]["kind"],"profile_music_snapshot_unavailable")
        self.assertFalse(writes)

    async def test_music_source_add_move_remove_exact_order(self):
        state,calls,writes=self.fixture()
        source={"marked_id":MID,"message_id":9}
        r=await self.call("account_profile_music_source",source=source)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["document_id"],43)
        self.assertNotIn("private-file-reference",str(r))
        args={"operation_id":"add","document_id":43,"present":True,"source":source,"after_document_id":41}
        r=await self.call("account_profile_music_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["document_ids"],[41,43,42])
        self.assertEqual(r["result"]["native_phases"],2)
        self.assertEqual([p["phase"] for p in r["progress"]["phases"]],["add_first","move_after"])
        self.assertTrue(all(p["verified"] for p in r["progress"]["phases"]))
        self.assertIsNone(writes[0].after_id)
        self.assertEqual(writes[1].after_id.id,41)
        self.assertEqual(await self.call("account_profile_music_set",**args),r)
        r=await self.call("account_profile_music_set",operation_id="move",document_id=42,present=True)
        self.assertEqual(r["result"]["document_ids"],[42,41,43])
        r=await self.call("account_profile_music_set",operation_id="remove",document_id=43,present=False)
        self.assertEqual(r["result"]["document_ids"],[42,41])
        self.assertNotIn("private-file-reference",str(r))
        self.assertEqual(len(writes),4)

    async def test_anchored_add_partial_effect_retains_first_readback(self):
        state,calls,writes=self.fixture()
        state["fault"]="move_rejected"
        args={"operation_id":"partial-add","document_id":43,"present":True,
              "source":{"marked_id":MID,"message_id":9},"after_document_id":41}
        r=await self.call("account_profile_music_set",**args)
        self.assertFalse(r["ok"],r)
        self.assertEqual(r["outcome"],"outcome_unknown")
        self.assertEqual(r["error"]["kind"],"profile_music_partial_effect")
        self.assertEqual(r["error"]["provider_error"],"DocumentInvalidError")
        self.assertEqual(r["progress"]["prior_order"],[41,42])
        self.assertEqual(r["progress"]["requested_order"],[41,43,42])
        self.assertEqual(r["progress"]["phases"],[{"phase":"add_first","acknowledged":True,
            "observed_order":[43,41,42],"complete":True,"verified":True}])
        self.assertEqual([d.id for d in state["songs"]],[43,41,42])
        self.assertEqual(await self.call("account_profile_music_set",**args),r)
        self.assertEqual(len(writes),2)
        state["fault"]=None
        recovery=await self.call("account_profile_music_set",operation_id="explicit-move",
                                 document_id=43,present=True,after_document_id=41)
        self.assertTrue(recovery["ok"],recovery)
        self.assertEqual(recovery["result"]["document_ids"],[41,43,42])

    async def test_protected_music_source_metadata_but_no_republication(self):
        state,calls,writes=self.fixture()
        source={"marked_id":MID,"message_id":9}
        for fault in ("protected_source","protected_message"):
            state["fault"]=fault
            state["source"].noforwards=fault=="protected_message"
            r=await self.call("account_profile_music_source",source=source)
            self.assertTrue(r["ok"],r)
            r=await self.call("account_profile_music_set",operation_id=fault,
                document_id=43,present=True,source=source)
            self.assertEqual(r["error"]["kind"],"provider_content_protected",r)
        self.assertFalse(writes)

    async def test_music_missing_anchor_bad_source_and_partial_inventory(self):
        state,calls,writes=self.fixture()
        source={"marked_id":MID,"message_id":9}
        args={"document_id":43,"present":True,"source":source}
        r=await self.call("account_profile_music_set",operation_id="anchor",after_document_id=99,**args)
        self.assertEqual(r["error"]["kind"],"profile_music_anchor_not_present")
        r=await self.call("account_profile_music_set",operation_id="doc",**{**args,"document_id":44})
        self.assertEqual(r["error"]["kind"],"profile_music_document_identity_mismatch")
        state["source"].peer_id=types.PeerUser(ACTOR)
        r=await self.call("account_profile_music_source",source=source)
        self.assertEqual(r["error"]["kind"],"profile_music_source_message_mismatch")
        state["source"].peer_id=types.PeerUser(MID)
        state["source"].media.document=song(43,voice=True)
        r=await self.call("account_profile_music_source",source=source)
        self.assertEqual(r["error"]["kind"],"profile_music_audio_required")
        state["fault"]="music_partial"
        r=await self.call("account_profile_music_set",operation_id="partial",document_id=41,present=False)
        self.assertEqual(r["error"]["kind"],"profile_music_inventory_incomplete")
        self.assertFalse(writes)

    async def test_music_saved_context_and_grant_replay(self):
        state,calls,writes=self.fixture()
        source={"marked_id":ACTOR,"message_id":9,"saved_peer_id":MID}
        state["source"].peer_id=types.PeerUser(ACTOR)
        state["source"].saved_peer_id=types.PeerUser(MID)
        self.grant("custom_access",methods=["account_profile_music_source","account_profile_music_set","account_operation"],
                   peer_ids=[ACTOR])
        r=await self.call("account_profile_music_source",source=source)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertFalse(calls)
        r=await self.call("account_profile_music_source",source={"marked_id":ACTOR,"message_id":9})
        self.assertEqual(r["error"]["kind"],"profile_music_source_context_mismatch")
        self.grant("custom_access",methods=["account_profile_music_source","account_profile_music_set","account_operation"],
                   peer_ids=[ACTOR,MID])
        args={"operation_id":"source-save","document_id":43,"present":True,"source":source}
        r=await self.call("account_profile_music_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["intent"]["affected_peer_ids"],sorted([ACTOR,MID]))
        self.grant("custom_access",methods=["account_operation"],peer_ids=[ACTOR])
        r=await self.call("account_operation",operation_id="source-save")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(len(writes),1)

    async def test_music_ack_not_effect_and_scenario(self):
        state,calls,writes=self.fixture()
        state["fault"]="unchanged"
        args={"operation_id":"unknown","document_id":42,"present":True}
        r=await self.call("account_profile_music_set",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(await self.call("account_profile_music_set",**args),r)
        state["fault"]=None
        plan={"run_id":"profile-music-scenario","steps":[
            {"id":"move","action":"account_profile_music_set","scope":ACCOUNT,"args":{"document_id":42,"present":True}},
            {"id":"read","action":"account_profile_music_list","scope":ACCOUNT,"args":{}},
            {"id":"verify","action":"assert","args":{"actual":{"$ref":"read","path":["result","songs",0,"document_id"]},"equals":42}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(len(writes),2)
