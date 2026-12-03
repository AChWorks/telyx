# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import unittest
from datetime import datetime,timezone

from telethon import errors,functions,types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,CHANNEL,HUMAN,OTHER_CHANNEL,native_message

STAMP=datetime(2026,12,3,tzinfo=timezone.utc)


class DialogTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    def fixture(self,entity=CHANNEL,mode="normal"):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        peer=types.PeerChannel(entity.id) if isinstance(entity,types.Channel) else types.PeerUser(entity.id)
        notify=types.PeerNotifySettings(show_previews=True,silent=False,stories_muted=True,
                 other_sound=types.NotificationSoundDefault(),stories_other_sound=types.NotificationSoundNone())
        state={"folder_id":0,"pinned":False,"unread_mark":False,"draft":None,
               "read_inbox_max_id":10,"read_outbox_max_id":15,"notify_settings":notify}
        calls=[]
        async def native(req):
            calls.append(req)
            if isinstance(req,functions.messages.GetPeerDialogsRequest):
                self.assertEqual(peer_id(req.peers[0].peer),peer_id(entity))
                if mode=="lost_readback" and len(calls)>2:
                    raise ConnectionError()
                d=types.Dialog(peer if mode!="foreign" else types.PeerChannel(OTHER_CHANNEL.id),
                    20,state["read_inbox_max_id"],state["read_outbox_max_id"],
                    max(0,20-state["read_inbox_max_id"]),0,0,0,notify,
                    **{k:state[k] for k in ("folder_id","pinned","unread_mark","draft")})
                return types.messages.PeerDialogs([d],[],[],[],types.updates.State(0,0,STAMP,0,0))
            if mode=="rejected":
                raise errors.PeerIdInvalidError(None)
            if mode=="mismatch":
                return True
            if isinstance(req,functions.folders.EditPeerFoldersRequest):
                self.assertEqual(peer_id(req.folder_peers[0].peer),peer_id(entity))
                state["folder_id"]=req.folder_peers[0].folder_id
            elif isinstance(req,functions.messages.ToggleDialogPinRequest):
                self.assertEqual(peer_id(req.peer.peer),peer_id(entity))
                state["pinned"]=req.pinned
            elif isinstance(req,functions.messages.MarkDialogUnreadRequest):
                self.assertEqual(peer_id(req.peer.peer),peer_id(entity))
                state["unread_mark"]=req.unread
            elif isinstance(req,functions.account.UpdateNotifySettingsRequest):
                self.assertEqual(peer_id(req.peer.peer),peer_id(entity))
                self.assertIsInstance(req.settings.sound,types.NotificationSoundDefault)
                self.assertIsInstance(req.settings.stories_sound,types.NotificationSoundNone)
                for k in ("show_previews","silent","mute_until","stories_muted","stories_hide_sender"):
                    v=getattr(req.settings,k)
                    if v is not None:
                        setattr(notify,k,v)
            elif isinstance(req,(functions.messages.ReadHistoryRequest,functions.channels.ReadHistoryRequest)):
                self.assertEqual(peer_id(req.channel if isinstance(entity,types.Channel) else req.peer),peer_id(entity))
                state["read_inbox_max_id"]=max(state["read_inbox_max_id"],req.max_id)
            elif isinstance(req,functions.messages.SaveDraftRequest):
                self.assertEqual(peer_id(req.peer),peer_id(entity))
                state["draft"]=(types.DraftMessage(req.message,STAMP,no_webpage=req.no_webpage,
                    reply_to=req.reply_to,entities=req.entities) if req.message or req.reply_to
                    else types.DraftMessageEmpty())
            else:
                raise AssertionError(type(req))
            bytes(req)
            return True
        self.client.side_effect=native
        self.client.get_messages.return_value=native_message(entity,outgoing=False,mid=12)
        return state,calls

    async def test_archive_pin_unread_and_notification_patch_preserves_other_settings(self):
        state,calls=self.fixture()
        for i,(field,value) in enumerate((
                ("archived",True),("pinned",True),("unread_mark",True),
                ("notifications",{"mute_until":"forever","show_previews":False}),
                ("notifications",{"mute_until":"off"}),("pinned",False),
                ("archived",False),("unread_mark",False))):
            args={"operation_id":f"setting-{i}","field":field,"value":value}
            r=await self.call("channel","dialog_configure",**args)
            self.assertTrue(r["ok"],r)
            self.assertEqual(await self.call("channel","dialog_configure",**args),r)
        self.assertTrue(state["notify_settings"].stories_muted)
        self.assertFalse(state["notify_settings"].show_previews)
        self.assertEqual(state["folder_id"],0)
        self.assertEqual(sum(not isinstance(x,functions.messages.GetPeerDialogsRequest) for x in calls),8)

    async def test_read_through_exact_pointer_preserves_read_state_and_manual_mark(self):
        for target,entity in (("channel",CHANNEL),("human",HUMAN)):
            state,calls=self.fixture(entity)
            r=await self.call(target,"dialog_read_history",operation_id=target,max_id=17)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["read_through"],17)
            self.assertEqual(state["read_inbox_max_id"],17)
            self.assertEqual(state["read_outbox_max_id"],15)
            r=await self.call(target,"dialog_read_history",operation_id=target+"-latest")
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["read_through"],20)
            self.assertEqual(state["read_inbox_max_id"],20)
            r=await self.call(target,"dialog_read_history",operation_id=target+"-noop",max_id=17)
            self.assertEqual(r["result"]["transition"],"already_in_requested_state")
            self.assertEqual(sum(isinstance(x,(functions.messages.ReadHistoryRequest,functions.channels.ReadHistoryRequest)) for x in calls),2)

    async def test_draft_text_entities_reply_clear_and_exact_replay(self):
        state,calls=self.fixture(HUMAN)
        args={"operation_id":"draft","text":"Fixture","reply_to":12,"no_webpage":True,
              "entities":[{"kind":"MessageEntityBold","offset":0,"length":7}]}
        r=await self.call("human","dialog_draft_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["draft"]["text"],"Fixture")
        self.assertEqual(r["result"]["draft"]["reply_to"],12)
        self.assertEqual(await self.call("human","dialog_draft_set",**args),r)
        self.assertTrue((await self.call("human","dialog_read"))["ok"])
        r=await self.call("human","dialog_draft_set",operation_id="clear",text="")
        self.assertTrue(r["ok"],r)
        self.assertIsNone(r["result"]["draft"])
        self.assertEqual(sum(isinstance(x,functions.messages.SaveDraftRequest) for x in calls),2)

    async def test_provider_rejection_mismatch_and_transport_uncertainty(self):
        for mode in ("rejected","mismatch","lost_readback","foreign"):
            _,calls=self.fixture(mode=mode)
            args={"operation_id":mode,"field":"archived","value":True}
            r=await self.call("channel","dialog_configure",**args)
            self.assertFalse(r["ok"],r)
            self.assertEqual(r["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown")
            self.assertEqual(await self.call("channel","dialog_configure",**args),r)
            self.assertEqual(sum(isinstance(x,functions.folders.EditPeerFoldersRequest) for x in calls),0 if mode=="foreign" else 1)

    async def test_read_only_and_invalid_patch_do_not_invoke_provider(self):
        _,calls=self.fixture()
        r=await self.call("channel","dialog_configure",operation_id="invalid",field="pinned",value={"silent":True})
        self.assertEqual(r["error"]["kind"],"invalid_request")
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        r=await self.call("channel","dialog_draft_set",operation_id="denied",text="Fixture")
        self.assertEqual(r["error"]["kind"],"authority_method_denied")
        self.assertEqual(calls,[])
        self.assertTrue((await self.call("channel","dialog_read"))["ok"])


del ContextTests
