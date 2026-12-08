# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import unittest
from telethon import functions, types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from telyx.core import operation_fingerprints
from telyx.models import Send,ForwardMessages
from telyx.store import digest
from fixture_peers import ContextFixture, SUPERGROUP

from fixture_topics import STAMP, message, topic_fixture



class TopicInteractions(ContextFixture, unittest.IsolatedAsyncioTestCase):
    fixture = topic_fixture

    async def test_native_topic_send_root_reply_and_general_with_exact_replay(self):
        for index,(tid,reply) in enumerate(((2,None),(2,10),(1,None),(1,12))):
            _,calls=self.fixture("short" if index==3 else "normal")
            args={"operation_id":f"send-{index}","text":"Fixture","topic_id":tid,
                  **({"reply_to":reply} if reply is not None else {})}
            result=await self.call("supergroup","send",**args)
            self.assertTrue(result["ok"],result)
            self.assertEqual(result["result"]["topic_id"],tid)
            self.assertEqual(await self.call("supergroup","send",**args),result)
            native=[x for x in calls if isinstance(x,functions.messages.SendMessageRequest)]
            self.assertEqual(len(native),1)
            if tid==2 and reply==10:
                self.assertEqual(native[0].reply_to.top_msg_id,2)
                self.assertEqual(native[0].reply_to.reply_to_msg_id,10)
            elif tid==2:
                self.assertEqual(native[0].reply_to.reply_to_msg_id,2)
                self.assertIsNone(native[0].reply_to.top_msg_id)
            elif reply is None:
                self.assertIsNone(native[0].reply_to)

    async def test_wrong_topic_reply_never_sent_and_uncertain_send_not_replayed(self):
        _,calls=self.fixture()
        r=await self.call("supergroup","send",operation_id="wrong-reply",topic_id=2,reply_to=11,text="Fixture")
        self.assertFalse(r["ok"],r)
        self.assertEqual(r["error"]["kind"],"forum_reply_message_mismatch")
        self.assertFalse(any(isinstance(x,functions.messages.SendMessageRequest) for x in calls))
        for mode in ("lost","wrong_topic","readback_lost","rejected"):
            _,calls=self.fixture(mode)
            args={"operation_id":mode,"topic_id":2,"text":"Fixture"}
            r=await self.call("supergroup","send",**args)
            self.assertEqual(r["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown",r)
            self.assertEqual(await self.call("supergroup","send",**args),r)
            self.assertEqual(sum(isinstance(x,functions.messages.SendMessageRequest) for x in calls),1)
            if mode in ("wrong_topic","readback_lost"):
                self.assertEqual(r["progress"]["message_id"],100)

    async def test_native_payloads_use_same_topic_and_reply_evidence(self):
        for i,payload in enumerate((
            {"kind":"contact","phone_number":"123456789","first_name":"Fixture"},
            {"kind":"location","latitude":1.25,"longitude":2.5,"accuracy_radius":12})):
            _,calls=self.fixture()
            args={"operation_id":f"payload-{i}","topic_id":2,"reply_to":10,"payload":payload}
            r=await self.call("supergroup","send_payload",**args)
            self.assertTrue(r["ok"],r)
            self.assertTrue(r["result"]["payload_verified"])
            self.assertEqual(r["result"]["topic_id"],2)
            self.assertEqual(await self.call("supergroup","send_payload",**args),r)
            self.assertEqual(sum(isinstance(x,functions.messages.SendMediaRequest) for x in calls),1)

    async def test_topic_history_and_native_observation_scope(self):
        _,calls=self.fixture()
        r=await self.call("supergroup","history",topic_id=2,limit=10,before_id=20)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"][0]["message_id"],10)
        self.assertEqual(r["result"][0]["topic_id"],2)
        self.client.get_messages.assert_awaited_with(SUPERGROUP,limit=10,offset_id=20,reply_to=2)
        self.fixture("foreign_history")
        r=await self.call("supergroup","history",topic_id=2)
        self.assertEqual(r["error"]["kind"],"forum_history_message_mismatch")

    async def test_topic_history_continues_past_service_messages(self):
        self.fixture()
        service = types.MessageService(id=13, peer_id=types.PeerChannel(SUPERGROUP.id),
            date=STAMP, action=types.MessageActionPinMessage(),
            reply_to=types.MessageReplyHeader(forum_topic=True, reply_to_msg_id=2))
        inventory = [service, message(SUPERGROUP,2,10,outgoing=False)]
        async def read(entity, *, limit, offset_id, reply_to):
            self.assertEqual(reply_to,2)
            return [m for m in inventory if not offset_id or m.id<offset_id][:limit]
        self.client.get_messages.side_effect=read
        r=await self.call("supergroup","history",topic_id=2,limit=1)
        self.assertTrue(r["ok"],r)
        self.assertEqual([m["message_id"] for m in r["result"]],[10])
        self.assertEqual(r["result"][0]["topic_id"],2)

    async def test_native_copy_between_topics_and_wrong_source_rejected(self):
        for mode in ("normal","wrong_topic"):
            _,calls=self.fixture(mode)
            args={"operation_id":f"copy-{mode}","source_target":"supergroup",
                  "source_topic_id":2,"topic_id":3,"message_ids":[10],"mode":"copy"}
            r=await self.call("supergroup","forward_messages",**args)
            self.assertEqual(r["outcome"],"confirmed" if mode=="normal" else "outcome_unknown",r)
            self.assertEqual(await self.call("supergroup","forward_messages",**args),r)
            self.assertEqual(sum(isinstance(x,functions.messages.ForwardMessagesRequest) for x in calls),1)
        _,calls=self.fixture()
        r=await self.call("supergroup","forward_messages",operation_id="wrong-source",source_target="supergroup",
                          source_topic_id=3,topic_id=2,message_ids=[10])
        self.assertEqual(r["error"]["kind"],"forward_source_topic_mismatch")
        self.assertFalse(any(isinstance(x,functions.messages.ForwardMessagesRequest) for x in calls))

    async def test_legacy_request_fingerprints_unchanged_and_read_only(self):
        scope={"network":"main","account":"alice","target":"supergroup","operation_id":"old"}
        for method,model,values in (
            ("send",Send,{"text":"Fixture","reply_to":None,"entities":None}),
            ("forward_messages",ForwardMessages,{"source_target":"supergroup","message_ids":[10],"mode":"copy"})):
            payload={**scope,**values}
            self.assertEqual(operation_fingerprints(method,model.model_validate(payload))[0],
                             digest([method,payload]))
        _,calls=self.fixture()
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        r=await self.call("supergroup","send",operation_id="denied",topic_id=2,text="Fixture")
        self.assertEqual(r["error"]["kind"],"authority_method_denied")
        self.assertFalse(calls)
        self.assertTrue((await self.call("supergroup","history",topic_id=2))["ok"])

    async def test_exact_topic_callback_reply_keyboard_and_replay(self):
        from telyx.telegram import serialize_message
        messages,calls=self.fixture()
        native=self.client.side_effect
        button=types.KeyboardInlineButton(text="Confirm",type=types.InlineButtonTypeCallback(data=b"fixture"))
        messages[10].reply_markup=types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([button])])
        callbacks=[]
        async def provider(req):
            if isinstance(req,functions.messages.GetBotCallbackAnswerRequest):
                callbacks.append(req)
                self.assertEqual(peer_id(req.peer),peer_id(SUPERGROUP))
                self.assertEqual(req.msg_id,10)
                self.assertEqual(req.data,b"fixture")
                return types.messages.BotCallbackAnswer(cache_time=0,message="Confirmed")
            return await native(req)
        self.client.side_effect=provider
        key=serialize_message(messages[10],"main",101,peer_id(SUPERGROUP))["buttons"][0][0]["callback_key"]
        args={"message_id":10,"row":0,"column":0,"callback_key":key}
        bad=await self.call("supergroup","click",operation_id="wrong-topic",topic_id=3,**args)
        self.assertEqual(bad["error"]["kind"],"callback_message_context_mismatch",bad)
        self.assertFalse(callbacks)
        good=await self.call("supergroup","click",operation_id="topic-callback",topic_id=2,**args)
        self.assertTrue(good["ok"],good)
        self.assertEqual(good["result"]["topic_id"],2)
        self.assertEqual(good["intent"]["topic_id"],2)
        self.assertEqual(await self.call("supergroup","click",operation_id="topic-callback",topic_id=2,**args),good)
        self.assertEqual(len(callbacks),1)
        messages[10].reply_markup=types.ReplyKeyboardMarkup([types.KeyboardButtonRow([
            types.KeyboardButton(text="Reply fixture",type=types.ButtonTypeDefault())])])
        key=serialize_message(messages[10],"main",101,peer_id(SUPERGROUP))["buttons"][0][0]["button_key"]
        reply=await self.call("supergroup","click",operation_id="topic-keyboard",topic_id=2,
                              message_id=10,row=0,column=0,button_key=key)
        self.assertTrue(reply["ok"],reply)
        self.assertEqual(reply["result"]["topic_id"],2)
        self.assertEqual(reply["result"]["text"],"Reply fixture")
        self.assertEqual(reply["result"]["button_message_id"],10)
