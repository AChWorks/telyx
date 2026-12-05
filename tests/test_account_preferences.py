# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native interaction preferences and exact contact notes through shared Core."""
import copy
from datetime import datetime,timezone
from inspect import signature
import json
import unittest

from telethon import functions,types,errors
from telyx.config import AccountAccess
from telyx.native_account_preferences import CATEGORIES
from telyx.peers import peer_id
import test_peer_contexts as ctx

ACCOUNT={"network":"main","account":"alice"}
STAMP=datetime(2026,12,4,tzinfo=timezone.utc)
MID=ctx.HUMAN.id
GID=peer_id(ctx.GROUP)


def config_result(reaction):
    args={name:0 for name,p in signature(types.Config).parameters.items() if p.default is p.empty}
    args.update(date=STAMP,expires=STAMP,test_mode=False,dc_options=[],dc_txt_domain_name="fixture.invalid",
                me_url_prefix="https://t.me/",reactions_default=reaction,autologin_token="private-config-secret")
    return types.Config(**args)


class AccountPreferenceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ctx.ContextTests.asyncSetUp
    asyncTearDown=ctx.ContextTests.asyncTearDown

    async def call(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    def fixture(self):
        self.grant()
        state={"reaction":types.ReactionEmoji("👍"),"notify":types.ReactionsNotifySettings(
            types.NotificationSoundLocal("fixture title","private-platform-payload"),True,
            types.ReactionNotificationsFromContacts(),types.ReactionNotificationsFromAll(),None),
            "enabled":True,"peers":[types.TopPeer(types.PeerUser(MID),2.0),types.TopPeer(types.PeerChat(ctx.GROUP.id),1.0)],
            "note":types.TextWithEntities("private initial",[]),"contact":True,"fault":None}
        calls,writes=[],[]
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.help.GetConfigRequest):
                if writes and state["fault"]=="lost_readback":
                    raise ConnectionError()
                return config_result(state["reaction"])
            if isinstance(req,functions.account.GetReactionsNotifySettingsRequest):
                if writes and state["fault"]=="lost_readback":
                    raise ConnectionError()
                return copy.deepcopy(state["notify"])
            if isinstance(req,functions.contacts.GetTopPeersRequest):
                if not state["enabled"]:
                    return types.contacts.TopPeersDisabled()
                category=next((name for name in CATEGORIES if getattr(req,name)),None)
                assert category is not None
                if state["fault"]=="missing_category":
                    return types.contacts.TopPeers([],[],[])
                rows=state["peers"]
                if state["fault"]=="empty_page":
                    subset=[]
                elif state["fault"]=="duplicate_page":
                    subset=rows[:1]
                else:
                    subset=rows[req.offset:req.offset+min(req.limit,1)]
                return types.contacts.TopPeers([types.TopPeerCategoryPeers(CATEGORIES[category](),len(rows),subset)],[],[])
            if isinstance(req,functions.users.GetFullUserRequest):
                identifier=peer_id(req.id)
                self.assertEqual(identifier,MID)
                if writes and state["fault"]=="lost_readback":
                    raise ConnectionError()
                user=types.User(MID,first_name="Fixture",access_hash=81,contact=state["contact"],phone="private-phone")
                return types.users.UserFull(types.UserFull(
                    999 if state["fault"]=="wrong_contact" else MID,types.PeerSettings(),
                    types.PeerNotifySettings(),0,note=copy.deepcopy(state["note"])),[],[user])
            writes.append(req)
            if state["fault"]=="rejected":
                raise errors.ReactionInvalidError(req)
            if isinstance(req,functions.messages.SetDefaultReactionRequest):
                if state["fault"]!="unchanged":
                    state["reaction"]=req.reaction
            elif isinstance(req,functions.account.SetReactionsNotifySettingsRequest):
                if state["fault"]!="unchanged":
                    state["notify"]=copy.deepcopy(req.settings)
                return copy.deepcopy(req.settings if state["fault"]!="wrong_ack" else state["notify"])
            elif isinstance(req,functions.contacts.ToggleTopPeersRequest):
                if state["fault"]!="unchanged":
                    state["enabled"]=req.enabled
            elif isinstance(req,functions.contacts.ResetTopPeerRatingRequest):
                if state["fault"]!="unchanged":
                    state["peers"]=[r for r in state["peers"] if peer_id(r.peer)!=peer_id(req.peer)]
            elif isinstance(req,functions.contacts.UpdateContactNoteRequest):
                if state["fault"]!="unchanged":
                    state["note"]=copy.deepcopy(req.note)
            else:
                raise AssertionError(type(req))
            if state["fault"]=="lost_ack":
                raise ConnectionError()
            return state["fault"]!="wrong_ack"
        self.client.side_effect=native
        return state,calls,writes

    async def test_default_reaction_and_same_id_replay(self):
        state,calls,writes=self.fixture()
        r=await self.call("account_default_reaction_read")
        self.assertEqual(r["result"]["reaction"],{"kind":"emoji","emoji":"👍"})
        self.assertNotIn("private-config-secret",str(r))
        state["reaction"]=None
        self.assertIsNone((await self.call("account_default_reaction_read"))["result"]["reaction"])
        args={"operation_id":"reaction","reaction":{"kind":"custom_emoji","document_id":42}}
        r=await self.call("account_default_reaction_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["reaction"],args["reaction"])
        self.assertEqual(await self.call("account_default_reaction_set",**args),r)
        self.assertEqual(len(writes),1)
        r=await self.call("account_default_reaction_set",**{**args,"operation_id":"same"})
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),1)

    async def test_reaction_notification_patch_and_opaque_sound(self):
        state,calls,writes=self.fixture()
        before=(await self.call("account_reaction_notifications_read"))["result"]
        self.assertEqual(before["audiences"],{"messages":"contacts","stories":"all","poll_votes":"off"})
        self.assertEqual(before["sound"],{"kind":"local"})
        args={"operation_id":"notify","value":{"messages":"off","poll_votes":"contacts","show_previews":False}}
        r=await self.call("account_reaction_notifications_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["audiences"],{"messages":"off","stories":"all","poll_votes":"contacts"})
        self.assertEqual(r["result"]["sound_fingerprint"],before["sound_fingerprint"])
        self.assertFalse(r["result"]["show_previews"])
        self.assertNotIn("private-platform-payload",str(r))
        self.assertEqual(await self.call("account_reaction_notifications_set",**args),r)
        self.assertEqual(len(writes),1)
        r=await self.call("account_reaction_notifications_set",operation_id="sound",value={"sound":71})
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["sound"],{"kind":"ringtone","document_id":71})
        self.assertEqual(r["result"]["audiences"],{"messages":"off","stories":"all","poll_votes":"contacts"})

    async def test_uncertain_and_rejected_reaction_preference(self):
        for fault in ("unchanged","lost_ack","lost_readback","wrong_ack","rejected"):
            state,calls,writes=self.fixture()
            state["fault"]=fault
            args={"operation_id":fault,"reaction":{"kind":"emoji","emoji":"❤️"}}
            r=await self.call("account_default_reaction_set",**args)
            self.assertEqual(r["outcome"],"provider_rejected" if fault=="rejected" else "outcome_unknown",r)
            self.assertEqual(await self.call("account_default_reaction_set",**args),r)
            self.assertEqual(len(writes),1)
        state,calls,writes=self.fixture()
        state["fault"]="unchanged"
        r=await self.call("account_reaction_notifications_set",operation_id="notify-unchanged",value={"show_previews":False})
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"]["stage"],"native_reaction_notifications_ack")
        self.assertEqual(len(writes),1)

    async def test_top_peer_pages_filter_and_reset(self):
        state,calls,writes=self.fixture()
        for i,mid in enumerate((MID,GID)):
            r=await self.call("top_peers_read",category="groups",offset=i,limit=1000)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["peers"][0]["marked_id"],mid)
            self.assertEqual(r["result"]["next_offset"],1 if i==0 else None)
        self.grant("custom_access",methods=["top_peers_read","top_peer_reset","account_operation"],peer_ids=[GID])
        r=await self.call("top_peers_read",category="groups",offset=0)
        self.assertEqual(r["result"]["peers"],[])
        self.assertTrue(r["result"]["peer_selection_partial"])
        self.assertEqual(r["result"]["next_offset"],1)
        denied=await self.call("top_peer_reset",operation_id="outside",category="groups",marked_id=MID)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])
        args={"operation_id":"reset","category":"groups","marked_id":GID}
        r=await self.call("top_peer_reset",**args)
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["present"])
        self.assertEqual(peer_id(writes[0].peer),GID)
        self.assertEqual(await self.call("top_peer_reset",**args),r)
        self.assertEqual(len(writes),1)
        self.grant("custom_access",methods=["account_operation"],peer_ids=[MID])
        r=await self.call("account_operation",operation_id="reset")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")

    async def test_top_peer_partial_never_confirms_absence_or_writes(self):
        for fault in ("missing_category","empty_page","duplicate_page"):
            state,calls,writes=self.fixture()
            state["fault"]=fault
            args={"operation_id":fault,"category":"groups","marked_id":GID}
            r=await self.call("top_peer_reset",**args)
            self.assertFalse(r["ok"],r)
            self.assertIn(r["error"]["kind"],("top_peer_inventory_incomplete","top_peer_inventory_changed"))
            self.assertEqual(writes,[])
        state,calls,writes=self.fixture()
        state["fault"]="unchanged"
        r=await self.call("top_peer_reset",operation_id="stale",category="groups",marked_id=GID)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(len(writes),1)

    async def test_toggle_top_peer_actual_state(self):
        state,calls,writes=self.fixture()
        for index,enabled in enumerate((False,True)):
            args={"operation_id":"toggle-"+str(index),"enabled":enabled}
            r=await self.call("top_peers_set",**args)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["enabled"],enabled)
            self.assertEqual((await self.call("top_peers_read",category="bots_pm"))["result"]["enabled"],enabled)
            self.assertEqual(await self.call("top_peers_set",**args),r)
        self.assertEqual(len(writes),2)

    async def test_contact_note_typed_content_and_durable_private_evidence(self):
        state,calls,writes=self.fixture()
        before=(await self.call("contact_note_read",marked_id=MID))["result"]
        self.assertEqual(before["text"],"private initial")
        self.assertNotIn("private-phone",str(before))
        args={"operation_id":"note","marked_id":MID,"text":"😀 private fixture",
              "entities":[{"kind":"MessageEntityBold","offset":0,"length":2}]}
        r=await self.call("contact_note_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["present"])
        self.assertEqual(r["result"]["entity_count"],1)
        self.assertEqual((await self.call("contact_note_read",marked_id=MID))["result"]["text"],args["text"])
        self.assertEqual(await self.call("contact_note_set",**args),r)
        journal=str(self.core.journal.db.execute("SELECT response,intent FROM operations").fetchall())
        self.assertNotIn("private fixture",journal)
        self.assertNotIn("private initial",journal)
        self.assertEqual(len(writes),1)
        r=await self.call("contact_note_set",operation_id="clear",marked_id=MID,text="")
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["present"])
        self.assertEqual(len(writes),2)

    async def test_contact_note_grant_wrong_identity_and_unknown_effect(self):
        state,calls,writes=self.fixture()
        state["note"]=types.TextWithEntities("other",[types.MessageEntityMentionName(0,5,505)])
        self.grant("custom_access",methods=["contact_note_read","contact_note_set"],peer_ids=[MID])
        r=await self.call("contact_note_read",marked_id=MID)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        r=await self.call("contact_note_set",operation_id="restricted",marked_id=MID,text="new")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])
        self.grant()
        state["fault"]="wrong_contact"
        r=await self.call("contact_note_read",marked_id=MID)
        self.assertEqual(r["error"]["kind"],"contact_note_identity_unconfirmed")
        state["fault"]=None
        state["contact"]=False
        r=await self.call("contact_note_set",operation_id="not-contact",marked_id=MID,text="new")
        self.assertEqual(r["error"]["kind"],"contact_note_requires_existing_contact")
        self.assertEqual(writes,[])
        state["contact"]=True
        state["fault"]="lost_readback"
        args={"operation_id":"uncertain","marked_id":MID,"text":"new"}
        r=await self.call("contact_note_set",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"]["stage"],"native_contact_note_ack")
        self.assertEqual(await self.call("contact_note_set",**args),r)
        self.grant("custom_access",methods=["account_operation"],peer_ids=[MID])
        self.assertEqual((await self.call("account_operation",operation_id="uncertain"))["error"]["kind"],"authority_peer_denied")
        self.assertEqual(len(writes),1)

    async def test_strict_request_models_and_connected_scenario(self):
        state,calls,writes=self.fixture()
        invalid=[("account_default_reaction_set",{"reaction":{"kind":"paid"}}),
                 ("account_reaction_notifications_set",{"value":{}}),
                 ("account_reaction_notifications_set",{"value":{"sound":"inherit"}}),
                 ("top_peer_reset",{"category":"unknown","marked_id":MID}),
                 ("contact_note_set",{"marked_id":MID,"text":"😀","entities":[{"kind":"MessageEntityBold","offset":0,"length":1}]})]
        for method,args in invalid:
            r=await self.call(method,operation_id=method,**args)
            self.assertEqual(r["error"]["kind"],"invalid_request",r)
        self.assertEqual(writes,[])
        plan={"run_id":"preferences","steps":[
            {"id":"set","action":"account_default_reaction_set","scope":ACCOUNT,
             "args":{"reaction":{"kind":"emoji","emoji":"❤️"}}},
            {"id":"read","action":"account_default_reaction_read","scope":ACCOUNT},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"read","path":["result","reaction","emoji"]},"equals":"❤️"}},
            {"id":"notify","action":"account_reaction_notifications_set","scope":ACCOUNT,
             "args":{"value":{"show_previews":False}}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(len(writes),2)
