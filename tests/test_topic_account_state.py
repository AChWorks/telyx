# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native per-topic account state through Core and durable scenarios."""
import unittest
from datetime import datetime,timezone

from telethon import errors,functions,types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,SUPERGROUP,OTHER_CHANNEL
from test_topic_interactions import message

STAMP=datetime(2026,12,3,tzinfo=timezone.utc)


class TopicAccountStateTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    def fixture(self,mode="normal"):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        peer=types.PeerChannel(SUPERGROUP.id)
        calls=[]
        rows={tid:types.ForumTopic(tid,STAMP,peer,"Fixture",0x6FB9F0,20,5,6,3,1,2,0,
                  types.PeerUser(101),types.PeerNotifySettings(show_previews=True,
                      silent=False,stories_muted=True,other_sound=types.NotificationSoundDefault()))
              for tid in (1,2,3)}
        if mode=="short":
            rows[2].short=True
        if mode=="foreign":
            rows[2].peer=types.PeerChannel(OTHER_CHANNEL.id)
        if mode=="deleted":
            rows[2]=types.ForumTopicDeleted(2)
        replies={11:message(SUPERGROUP,2,11,outgoing=False),12:message(SUPERGROUP,3,12,outgoing=False),
                 13:message(SUPERGROUP,1,13,outgoing=False)}
        self.client.get_messages.side_effect=lambda entity,ids: replies.get(ids)
        writes=[]
        async def native(req):
            calls.append(req)
            if isinstance(req,functions.messages.GetForumTopicsByIDRequest):
                self.assertEqual(peer_id(req.peer),peer_id(SUPERGROUP))
                if writes and mode=="readback_lost":
                    raise ConnectionError()
                return types.messages.ForumTopics(1,[rows[req.topics[0]]],[],[],[],0)
            writes.append(req)
            if mode=="rejected":
                raise errors.PeerIdInvalidError(None)
            if mode=="mismatch":
                return True
            if isinstance(req,functions.account.UpdateNotifySettingsRequest):
                self.assertIsInstance(req.peer,types.InputNotifyForumTopic)
                self.assertEqual(peer_id(req.peer.peer),peer_id(SUPERGROUP))
                topic=rows[req.peer.top_msg_id]
                self.assertIsInstance(req.settings.sound,types.NotificationSoundDefault)
                for k in ("show_previews","silent","mute_until","stories_muted","stories_hide_sender"):
                    if getattr(req.settings,k) is not None:
                        setattr(topic.notify_settings,k,getattr(req.settings,k))
            elif isinstance(req,functions.messages.ReadDiscussionRequest):
                self.assertEqual(peer_id(req.peer),peer_id(SUPERGROUP))
                topic=rows[req.msg_id]
                topic.read_inbox_max_id=max(topic.read_inbox_max_id,req.read_max_id)
            elif isinstance(req,functions.messages.SaveDraftRequest):
                self.assertEqual(peer_id(req.peer),peer_id(SUPERGROUP))
                reply=req.reply_to
                tid=1 if reply is None else reply.top_msg_id or (
                    1 if reply.reply_to_msg_id==13 else reply.reply_to_msg_id)
                topic=rows[tid]
                topic.draft=types.DraftMessage(req.message,STAMP,reply_to=reply,
                            entities=req.entities,no_webpage=req.no_webpage) if req.message else types.DraftMessageEmpty()
            else:
                raise AssertionError(type(req))
            bytes(req)
            return True
        self.client.side_effect=native
        return rows,calls,writes

    async def test_topic_notification_patch_no_other_topic_or_draft_change(self):
        rows,calls,writes=self.fixture()
        rows[2].draft=types.DraftMessage("unrelated fixture",STAMP)
        args={"operation_id":"mute","topic_id":2,"notifications":{"mute_until":"forever","show_previews":False}}
        r=await self.call("supergroup","topic_notifications_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertNotIn("draft",r["result"])
        self.assertEqual(await self.call("supergroup","topic_notifications_set",**args),r)
        self.assertEqual(len(writes),1)
        self.assertTrue(rows[2].notify_settings.stories_muted)
        self.assertFalse(rows[2].notify_settings.show_previews)
        self.assertTrue(rows[3].notify_settings.show_previews)
        self.assertEqual(rows[2].draft.message,"unrelated fixture")
        r=await self.call("supergroup","topic_read",topic_id=2)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["draft"]["text"],"unrelated fixture")
        self.assertEqual(r["result"]["notifications"]["mute_until"],2147483647)

    async def test_topic_draft_set_reply_clear_and_general(self):
        rows,calls,writes=self.fixture()
        for tid,reply in ((2,None),(2,11),(1,None),(1,13)):
            args={"operation_id":f"draft-{tid}-{reply}","topic_id":tid,"text":"Fixture",
                  "no_webpage":True,"entities":[{"kind":"MessageEntityBold","offset":0,"length":7}]}
            if reply is not None:
                args["reply_to"]=reply
            r=await self.call("supergroup","topic_draft_set",**args)
            self.assertTrue(r["ok"],r)
            self.assertEqual(await self.call("supergroup","topic_draft_set",**args),r)
            header=writes[-1].reply_to
            if tid==2:
                self.assertEqual(header.reply_to_msg_id,reply or 2)
                self.assertEqual(header.top_msg_id,2 if reply else None)
            elif reply is None:
                self.assertIsNone(header)
            r=await self.call("supergroup","topic_draft_set",operation_id=f"clear-{tid}-{reply}",topic_id=tid,text="")
            self.assertTrue(r["ok"],r)
            self.assertIsNone(r["result"]["draft"])
        self.assertEqual(len(writes),8)
        self.assertIsNone(rows[3].draft)

    async def test_read_pointer_and_scenario_replay(self):
        rows,calls,writes=self.fixture()
        scope={"network":"main","account":"alice","target":"supergroup"}
        plan={"run_id":"read-topic","steps":[
            {"id":"read","action":"topic_read_history","scope":scope,"args":{"topic_id":2,"max_id":100}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"read","path":["result","read_through"]},"equals":20}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(rows[2].read_inbox_max_id,20)
        self.assertEqual(rows[2].read_outbox_max_id,6)
        self.assertEqual(rows[3].read_inbox_max_id,5)
        r=await self.call("supergroup","topic_read_history",operation_id="noop",topic_id=2,max_id=15)
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),1)

    async def test_invalid_reply_partial_identity_and_authority(self):
        for mode in ("normal","short","foreign","deleted"):
            rows,calls,writes=self.fixture(mode)
            r=await self.call("supergroup","topic_draft_set",operation_id=mode,topic_id=2,text="Fixture",reply_to=12)
            self.assertFalse(r["ok"],r)
            self.assertEqual(writes,[])
        self.fixture()
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        r=await self.call("supergroup","topic_notifications_set",operation_id="denied",topic_id=2,notifications={"silent":True})
        self.assertEqual(r["error"]["kind"],"authority_method_denied")

    async def test_provider_failure_and_uncertain_effect_not_replayed(self):
        for mode in ("mismatch","readback_lost","rejected"):
            _,_,writes=self.fixture(mode)
            args={"operation_id":mode,"topic_id":2,"notifications":{"silent":True}}
            r=await self.call("supergroup","topic_notifications_set",**args)
            self.assertFalse(r["ok"],r)
            self.assertEqual(r["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown")
            self.assertEqual(await self.call("supergroup","topic_notifications_set",**args),r)
            self.assertEqual(len(writes),1)


del ContextTests
