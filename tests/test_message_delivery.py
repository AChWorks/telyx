# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exercise exact native delivery controls, receipts and moderation via Core."""
import unittest
from datetime import datetime,timezone

from telethon import errors,functions,types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,HUMAN,SUPERGROUP,OTHER_CHANNEL,native_message

STAMP=datetime(2026,12,4,tzinfo=timezone.utc)
EFFECT="5107584321108051014"


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    async def test_quote_preview_effect_and_edit(self):
        self.grant()
        original=native_message(HUMAN,mid=44,text="A\U0001f600 quote",outgoing=False)
        original.from_id=types.PeerUser(HUMAN.id)
        messages={44:original}
        requests=[]
        url="https://example.test/"
        async def native(req):
            requests.append(req)
            bytes(req)
            if isinstance(req,functions.messages.SendMediaRequest):
                self.assertIsInstance(req.media,types.InputMediaWebPage)
                self.assertEqual(req.media.url,url)
                self.assertTrue(req.media.force_large_media)
                self.assertEqual(req.reply_to.quote_text,"quote")
                self.assertEqual(req.reply_to.quote_offset,4)
                self.assertEqual(req.effect,int(EFFECT))
                self.assertTrue(req.silent and req.noforwards and req.invert_media)
                msg=native_message(HUMAN,mid=45,text=req.message)
                msg.effect=int(EFFECT)
                msg.silent=msg.noforwards=msg.invert_media=True
                msg.media=types.MessageMediaWebPage(types.WebPage(9,url,url,0),force_large_media=True)
                msg.reply_to=types.MessageReplyHeader(reply_to_msg_id=44,quote=True,quote_text="quote",quote_offset=4)
                messages[45]=msg
                return types.Updates([types.UpdateMessageID(45,req.random_id)],[],[],STAMP,1)
            if isinstance(req,functions.messages.EditMessageRequest):
                self.assertTrue(req.no_webpage)
                messages[45].message=req.message
                messages[45].media=None
                return types.Updates([],[],[],STAMP,1)
            self.fail(type(req).__name__)
        self.client.side_effect=native
        self.client.get_messages.side_effect=lambda entity,ids: messages.get(ids)
        args=dict(operation_id="deliver",text="preview",reply_to=44,
                  reply_quote={"text":"quote","position":4},message_effect_id=EFFECT,
                  silent=True,protect_content=True,link_preview_options={"url":url,"prefer_large_media":True,"show_above_text":True})
        sent=await self.call("human","send",**args)
        self.assertTrue(sent["ok"],sent)
        self.assertEqual(sent["result"]["message_effect_id"],EFFECT)
        self.assertEqual(set(sent["result"]["delivery_verification"].values()),{"matched"})
        self.assertEqual(await self.call("human","send",**args),sent)
        self.assertEqual(len(requests),1)
        bad=await self.call("human","send",**{**args,"operation_id":"wrong-quote","reply_quote":{"text":"quote","position":3}})
        self.assertFalse(bad["ok"],bad)
        self.assertEqual(len(requests),1)
        edited=await self.call("human","edit_message",operation_id="edit",message_id=45,text="without preview",
                              link_preview_options={"is_disabled":True})
        self.assertTrue(edited["ok"],edited)
        self.assertEqual(edited["result"]["delivery_verification"],{"link_preview_options":"matched"})

    async def test_receipts_catalog_and_privacy(self):
        self.grant()
        self.client.get_messages.side_effect=lambda entity,ids: native_message(entity,mid=ids)
        async def native(req):
            if isinstance(req,functions.messages.GetOutboxReadDateRequest):
                return types.OutboxReadDate(STAMP)
            if isinstance(req,functions.messages.GetMessageReadParticipantsRequest):
                return [types.ReadParticipantDate(HUMAN.id,STAMP),types.ReadParticipantDate(707,STAMP)]
            if isinstance(req,functions.messages.GetAvailableEffectsRequest):
                return types.messages.AvailableEffects(1,[types.AvailableEffect(int(EFFECT),"fixture",123,premium_required=True)],[])
            self.fail(type(req).__name__)
        self.client.side_effect=native
        private=await self.call("human","message_read_receipts",message_id=71)
        self.assertTrue(private["ok"],private)
        self.assertEqual(private["result"]["read_state"],"read")
        catalog=await self.core.dispatch("account_message_effects_list",{"network":"main","account":"alice"})
        self.assertTrue(catalog["ok"],catalog)
        self.assertEqual(catalog["result"]["effects"][0]["message_effect_id"],EFFECT)
        self.grant("custom_access",methods=["message_read_receipts"],peer_ids=[peer_id(SUPERGROUP),HUMAN.id])
        group=await self.call("supergroup","message_read_receipts",message_id=72)
        self.assertTrue(group["ok"],group)
        self.assertEqual([p["participant_id"] for p in group["result"]["participants"]],[HUMAN.id])
        self.assertFalse(group["result"]["complete"])
        self.client.side_effect=errors.UserPrivacyRestrictedError(None)
        unavailable=await self.call("human","message_read_receipts",message_id=71)
        self.assertTrue(unavailable["ok"],unavailable)
        self.assertEqual(unavailable["result"]["reason"],"USER_PRIVACY_RESTRICTED")
        self.assertFalse(unavailable["result"]["complete"])

    async def test_bot_receipt_unavailable_is_not_a_false_receipt(self):
        self.grant()
        resolve=self.client.get_entity.side_effect
        self.client.get_entity.side_effect=lambda selector: (
            types.User(id=202,bot=True,username="synthetic_bot",access_hash=81)
            if selector=="synthetic_bot" else resolve(selector))
        self.client.get_messages.side_effect=lambda entity,ids: native_message(entity,mid=ids)
        self.client.side_effect=errors.PeerIdInvalidError(None)
        result=await self.call("probe","message_read_receipts",message_id=71)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["read_state"],"unavailable")
        self.assertEqual(result["result"]["reason"],"PEER_ID_INVALID")
        self.assertFalse(result["result"]["complete"])
        human=await self.call("human","message_read_receipts",message_id=71)
        self.assertFalse(human["ok"],human)

    async def test_admin_exact_deletion_and_replay(self):
        self.grant()
        messages={i:native_message(SUPERGROUP,mid=i,sender=types.PeerUser(707),outgoing=False) for i in (11,12,13)}
        state={"admin":True}
        async def native(req):
            self.assertIsInstance(req,functions.channels.GetParticipantRequest)
            own=(types.ChannelParticipantCreator(101,types.ChatAdminRights(delete_messages=True)) if state["admin"] else
                 types.ChannelParticipant(101,STAMP))
            return types.channels.ChannelParticipant(own,[SUPERGROUP],[])
        self.client.side_effect=native
        self.client.get_messages.side_effect=lambda entity,ids:[messages.get(mid) for mid in ids]
        async def remove(entity,ids,revoke):
            self.assertTrue(revoke)
            self.assertEqual(entity.id,SUPERGROUP.id)
            for mid in ids:
                del messages[mid]
            return [types.messages.AffectedMessages(1,len(ids))]
        self.client.delete_messages.side_effect=remove
        args=dict(operation_id="moderate",message_ids=[11,12])
        done=await self.call("supergroup","message_moderate_delete",**args)
        self.assertTrue(done["ok"],done)
        self.assertTrue(done["result"]["absence_confirmed"])
        self.assertEqual(await self.call("supergroup","message_moderate_delete",**args),done)
        self.assertEqual(self.client.delete_messages.await_count,1)
        messages[13]=native_message(OTHER_CHANNEL,mid=13)
        bad=await self.call("supergroup","message_moderate_delete",operation_id="foreign",message_ids=[13])
        self.assertFalse(bad["ok"],bad)
        messages[13]=native_message(SUPERGROUP,mid=13)
        state["admin"]=False
        denied=await self.call("supergroup","message_moderate_delete",operation_id="no-admin",message_ids=[13])
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(self.client.delete_messages.await_count,1)


# The imported fixture is not a second copy of its own test suite.
del ContextTests
