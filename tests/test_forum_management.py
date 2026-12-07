# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import unittest
from datetime import datetime,timezone

from telethon import errors,functions,types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from fixture_peers import ContextFixture,SUPERGROUP,OTHER_CHANNEL,BOT

STAMP=datetime(2026,12,3,tzinfo=timezone.utc)


class ForumManagementTests(ContextFixture, unittest.IsolatedAsyncioTestCase):

    def fixture(self,mode="normal",count=0,entity=SUPERGROUP):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        peer=(types.PeerUser(entity.id) if isinstance(entity,types.User) else types.PeerChannel(entity.id))
        rows={}
        deleted=set()
        calls=[]
        def topic(tid,title="Fixture"):
            return types.ForumTopic(tid,STAMP,peer,title,0x6FB9F0,tid+10000,0,0,0,0,0,0,
                                    types.PeerUser(101),types.PeerNotifySettings())
        for i in range(2,2+count):
            rows[i]=topic(i)
        async def native(req):
            calls.append(req)
            self.assertEqual(peer_id(req.peer),peer_id(entity))
            if isinstance(req,functions.messages.GetForumTopicsRequest):
                self.assertEqual(req.q,"Fixture")
                keys=list(rows)
                start=keys.index(req.offset_topic)+1 if req.offset_topic else 0
                size=req.limit+1 if mode in ("overreturned", "overreturned_wrong_peer", "overreturned_duplicate") else req.limit
                page=[rows[k] for k in keys[start:start+size]]
                if len(page)>req.limit:
                    if mode=="overreturned_wrong_peer":
                        page[-1].peer=types.PeerChannel(OTHER_CHANNEL.id)
                    if mode=="overreturned_duplicate":
                        page[-1]=page[0]
                messages=[types.Message(t.top_message,peer,date=STAMP) for t in page]
                if mode=="missing_cursor":
                    messages=[]
                return types.messages.ForumTopics(len(rows),page,messages,[],[],0)
            if isinstance(req,functions.messages.GetForumTopicsByIDRequest):
                if mode=="readback":
                    raise ConnectionError()
                tid=req.topics[0]
                value=types.ForumTopicDeleted(tid) if tid in deleted else rows.get(tid)
                if mode=="wrong_peer" and isinstance(value,types.ForumTopic):
                    value.peer=types.PeerChannel(OTHER_CHANNEL.id)
                return types.messages.ForumTopics(1,[value] if value else [],[],[],[],0)
            if isinstance(req,functions.messages.CreateForumTopicRequest):
                tid=1001
                t=rows[tid]=topic(tid,req.title)
                if req.icon_color is not None:
                    t.icon_color=req.icon_color
                t.icon_emoji_id=req.icon_emoji_id
                if mode=="lost":
                    raise ConnectionError()
                mid=tid+1 if mode=="wrong_ack" else tid
                msg=types.MessageService(tid,peer,action=types.MessageActionTopicCreate(req.title,t.icon_color))
                updates=[types.UpdateMessageID(mid,req.random_id)]
                if mode!="mapping_only":
                    updates.append(types.UpdateNewChannelMessage(msg,1,1))
                return types.Updates(updates,[],[],STAMP,1)
            if isinstance(req,functions.messages.EditForumTopicRequest):
                t=rows[req.topic_id]
                if req.closed is not None:
                    self.assertIsNone(req.title)
                    self.assertIsNone(req.hidden)
                    self.assertIsNone(req.icon_emoji_id)
                    if mode=="partial_edit":
                        raise errors.ChatAdminRequiredError(None)
                for k in ("title","icon_emoji_id","closed","hidden"):
                    if getattr(req,k) is not None:
                        setattr(t,k,getattr(req,k))
                return types.Updates([],[],[],STAMP,1)
            if isinstance(req,functions.messages.UpdatePinnedForumTopicRequest):
                rows[req.topic_id].pinned=req.pinned
                return types.Updates([],[],[],STAMP,1)
            if isinstance(req,functions.messages.DeleteTopicHistoryRequest):
                previous=sum(isinstance(c,functions.messages.DeleteTopicHistoryRequest) for c in calls)
                if previous==1:
                    return types.messages.AffectedHistory(1,1,1)
                if mode=="partial_delete":
                    raise ConnectionError()
                if mode=="stalled":
                    return types.messages.AffectedHistory(1,1,1)
                deleted.add(req.top_msg_id)
                rows.pop(req.top_msg_id)
                return types.messages.AffectedHistory(2,1,0)
            raise AssertionError(type(req))
        self.client.side_effect=native
        return rows,calls

    async def test_create_edit_close_reopen_pin_delete_and_exact_replay(self):
        rows,calls=self.fixture()
        args={"operation_id":"new","title":"Fixture","icon_emoji_id":789}
        result=await self.call("supergroup","topic_create",**args)
        self.assertTrue(result["ok"],result)
        tid=result["result"]["topic_id"]
        self.assertEqual(tid,1001)
        self.assertEqual(await self.call("supergroup","topic_create",**args),result)
        for op,method,patch in (
                ("close","topic_edit",{"closed":True,"title":"Changed"}),
                ("open","topic_edit",{"closed":False}),
                ("pin","topic_pin",{"pinned":True}),
                ("unpin","topic_pin",{"pinned":False}),
                ("delete","topic_delete",{})):
            args={"operation_id":op,"topic_id":tid,**patch}
            result=await self.call("supergroup",method,**args)
            self.assertTrue(result["ok"],result)
            self.assertEqual(await self.call("supergroup",method,**args),result)
        self.assertEqual(result["result"]["state"],"deleted")
        self.assertEqual(sum(isinstance(c,functions.messages.CreateForumTopicRequest) for c in calls),1)
        self.assertEqual(sum(isinstance(c,functions.messages.DeleteTopicHistoryRequest) for c in calls),2)

    async def test_native_separate_close_automatically_and_partial_edit(self):
        rows,calls=self.fixture("partial_edit",count=1)
        args={"operation_id":"partial-edit","topic_id":2,"title":"Changed","closed":True}
        r=await self.call("supergroup","topic_edit",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"]["fields"],["title"])
        self.assertEqual(rows[2].title,"Changed")
        self.assertFalse(rows[2].closed)
        self.assertEqual(await self.call("supergroup","topic_edit",**args),r)
        self.assertEqual(sum(isinstance(c,functions.messages.EditForumTopicRequest) for c in calls),2)

    async def test_random_id_mapping_without_service_update_is_sufficient_with_readback(self):
        _,calls=self.fixture("mapping_only")
        r=await self.call("supergroup","topic_create",operation_id="mapped",title="Fixture")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["topic_id"],1001)

    async def test_paging_beyond_transport_window_and_missing_cursor(self):
        _,calls=self.fixture(count=205)
        r=await self.call("supergroup","topic_list",query="Fixture",offset=100,limit=105)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["complete"])
        self.assertEqual(len(r["result"]["topics"]),105)
        self.assertEqual(len(calls),3)
        _,calls=self.fixture("missing_cursor",count=205)
        r=await self.call("supergroup","topic_list",query="Fixture",limit=205)
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["complete"])
        self.assertEqual(r["result"]["reason"],"forum_topic_cursor_unavailable")

    async def test_provider_overreturned_topics_keep_logical_page_boundary(self):
        # Dedicated Main/Test forums exceeded a native window of one;
        # full reads showed two topics. Keep the logical page and offset.
        _,calls=self.fixture("overreturned",count=2)
        first=await self.call("supergroup","topic_list",query="Fixture",limit=1)
        self.assertTrue(first["ok"],first)
        self.assertEqual([t["topic_id"] for t in first["result"]["topics"]],[2])
        self.assertFalse(first["result"]["complete"])
        self.assertEqual(first["result"]["next_offset"],1)
        second=await self.call("supergroup","topic_list",query="Fixture",limit=1,
                               offset=first["result"]["next_offset"])
        self.assertTrue(second["ok"],second)
        self.assertEqual([t["topic_id"] for t in second["result"]["topics"]],[3])
        self.assertTrue(second["result"]["complete"])
        self.assertIsNone(second["result"]["next_offset"])
        full=await self.call("supergroup","topic_list",query="Fixture",limit=2)
        self.assertEqual(full["result"]["topics"],first["result"]["topics"]+second["result"]["topics"])
        self.assertEqual([c.limit for c in calls],[1,2,2])

    async def test_overreturned_native_windows_preserve_cursor_and_skip(self):
        _,calls=self.fixture("overreturned",count=205)
        result=await self.call("supergroup","topic_list",query="Fixture",offset=99,limit=3)
        self.assertTrue(result["ok"],result)
        self.assertEqual([t["topic_id"] for t in result["result"]["topics"]],[101,102,103])
        self.assertFalse(result["result"]["complete"])
        self.assertEqual(result["result"]["next_offset"],102)
        self.assertEqual([(c.offset_topic,c.limit) for c in calls],[(0,100),(102,1)])
        tail=await self.call("supergroup","topic_list",query="Fixture",offset=203,limit=5)
        self.assertTrue(tail["ok"],tail)
        self.assertEqual([t["topic_id"] for t in tail["result"]["topics"]],[205,206])
        self.assertTrue(tail["result"]["complete"])

    async def test_overreturned_topics_do_not_hide_unverified_native_rows(self):
        for mode in ("overreturned_wrong_peer","overreturned_duplicate"):
            with self.subTest(mode=mode):
                _,calls=self.fixture(mode,count=2)
                r=await self.call("supergroup","topic_list",query="Fixture",limit=1)
                if mode=="overreturned_wrong_peer":
                    self.assertFalse(r["ok"],r)
                    self.assertEqual(r["error"]["kind"],"forum_topic_identity_mismatch")
                else:
                    self.assertTrue(r["ok"],r)
                    self.assertFalse(r["result"]["complete"])
                    self.assertEqual(r["result"]["reason"],"forum_topic_snapshot_incomplete")
                    self.assertIsNone(r["result"]["next_offset"])
                self.assertEqual(len(calls),1)

    async def test_uncertain_creation_never_repeated(self):
        for mode in ("lost","readback","wrong_ack","wrong_peer"):
            _,calls=self.fixture(mode)
            args={"operation_id":mode,"title":"Fixture"}
            r=await self.call("supergroup","topic_create",**args)
            self.assertEqual(r["outcome"],"outcome_unknown",r)
            self.assertEqual(await self.call("supergroup","topic_create",**args),r)
            self.assertEqual(sum(isinstance(c,functions.messages.CreateForumTopicRequest) for c in calls),1)
            if mode=="readback":
                self.assertEqual(r["progress"]["topic_id"],1001)

    async def test_partial_or_stalled_deletion_retains_progress(self):
        for mode in ("partial_delete","stalled"):
            _,calls=self.fixture(mode,count=1)
            args={"operation_id":mode,"topic_id":2}
            r=await self.call("supergroup","topic_delete",**args)
            self.assertEqual(r["outcome"],"outcome_unknown",r)
            self.assertEqual(r["progress"]["remaining_offset"],1)
            self.assertEqual(await self.call("supergroup","topic_delete",**args),r)
            self.assertEqual(sum(isinstance(c,functions.messages.DeleteTopicHistoryRequest) for c in calls),2)

    async def test_private_bot_forum_uses_exact_user_peer_and_no_artificial_flag_gate(self):
        bot=types.User(id=BOT.id,bot=True,username=BOT.username,access_hash=93)
        original=self.client.get_entity.side_effect
        self.client.get_entity.side_effect=lambda selector: bot if selector in (BOT.username,BOT.id) else original(selector)
        _,calls=self.fixture(entity=bot)
        r=await self.call("probe","topic_create",operation_id="bot-topic",title="Fixture")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["peer"]["marked_id"],BOT.id)
        self.assertIsInstance(calls[0].peer,types.InputPeerUser)

    async def test_scenario_references_and_read_only_grant(self):
        _,calls=self.fixture()
        scope={"network":"main","account":"alice","target":"supergroup"}
        plan={"run_id":"forum-plan","steps":[
            {"id":"create","action":"topic_create","scope":scope,"args":{"title":"Fixture"}},
            {"id":"close","action":"topic_edit","scope":scope,
             "args":{"topic_id":{"$ref":"create","path":["result","topic_id"]},"closed":True}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"close","path":["result","closed"]},"equals":True}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        denied=await self.call("supergroup","topic_create",operation_id="denied",title="Other")
        self.assertEqual(denied["error"]["kind"],"authority_method_denied")
        self.assertTrue((await self.call("supergroup","topic_read",topic_id=1001))["ok"])
        self.assertEqual(sum(isinstance(c,functions.messages.CreateForumTopicRequest) for c in calls),1)
