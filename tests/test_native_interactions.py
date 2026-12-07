# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native interaction requests, durable effects, queue identity and scenarios."""
import asyncio
import copy
import unittest
from datetime import datetime,timedelta,timezone
from unittest.mock import Mock
from hashlib import sha256
from fixture_media import CONTENT, CONTENT64, document, photo

from telethon import errors,functions,types

from telyx.config import AccountAccess
from telyx.peers import peer_id
from telyx.core import Core
from telyx.native_interactions import option_ref
import fixture_peers
from fixture_peers import NativeContextSession,HUMAN,OTHER_CHANNEL,native_message
from fixture_chats import ACCOUNT,PHOTO
from fixture_scenarios import ref,step

STAMP=datetime(2026,12,3,tzinfo=timezone.utc)
PEER=types.PeerUser(HUMAN.id)
SCOPE={**ACCOUNT,"target":"human"}
DUE=(datetime.now(timezone.utc)+timedelta(days=1)).replace(microsecond=0)


def page(rows):
    return types.messages.Messages(rows,[],[],[])


def updates(*rows):
    return types.Updates(list(rows),[],[],STAMP,1)


class NativeInteractionTests(fixture_peers.ContextFixture, unittest.IsolatedAsyncioTestCase):

    def fixture(self):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        self.client.is_connected=Mock(return_value=True)
        messages={}
        queued={}
        calls=[]
        state={"mode":"normal","next_id":100,"next_scheduled":8}
        def new_message(mid,text="",entity=HUMAN):
            message=native_message(entity,mid=mid,text=text)
            message.date=STAMP
            return message
        messages[12]=new_message(12,"alpha")
        messages[11]=new_message(11,"beta")
        async def get_messages(entity,ids=None,**kwargs):
            if state["mode"]=="readback_lost" and state.get("effect"):
                raise ConnectionError("fixture readback interrupted")
            return copy.deepcopy(messages.get(ids))
        self.client.get_messages.side_effect=get_messages
        async def convert(stream,**options):
            self.assertEqual(stream.read(),CONTENT)
            return None,types.InputMediaUploadedDocument(types.InputFile(1,1,stream.name,""),
                "application/octet-stream",[]),False
        self.client._file_to_media.side_effect=convert
        def convert_media(value):
            if isinstance(value,types.InputMediaUploadedDocument):
                result=document()
                result.document.id=state.get("document_id",987)
                return result
            if isinstance(value,types.InputMediaContact):
                return types.MessageMediaContact(value.phone_number,value.first_name,value.last_name,value.vcard,0)
            if isinstance(value,types.InputMediaGeoPoint):
                point=value.geo_point
                return types.MessageMediaGeo(types.GeoPoint(point.long,point.lat+float(state.get("location_adjustment",0)),0,accuracy_radius=point.accuracy_radius))
            raise AssertionError(type(value))
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.bots.GetAdminedBotsRequest):
                return [types.User(201,bot=True,access_hash=1,username="owned_fixture_bot"),
                        types.User(202,bot=True,access_hash=2,username="second_fixture_bot")]
            self.assertEqual(peer_id(req.peer),HUMAN.id)
            if isinstance(req,functions.messages.SearchRequest):
                selected=[copy.deepcopy(messages[i]) for i in sorted(messages,reverse=True)
                          if not req.offset_id or i<req.offset_id][:req.limit]
                if state["mode"]=="wrong_peer":
                    return page([new_message(12,entity=OTHER_CHANNEL)])
                if len(selected)<len(messages) and not req.offset_id:
                    return types.messages.MessagesSlice(len(messages),selected,[],[],[])
                return page(selected)
            if isinstance(req,(functions.messages.GetScheduledHistoryRequest,functions.messages.GetScheduledMessagesRequest)):
                rows=(copy.deepcopy(list(queued.values())) if isinstance(req,functions.messages.GetScheduledHistoryRequest)
                      else [copy.deepcopy(queued[i]) if i in queued else types.MessageEmpty(i,PEER) for i in req.id])
                if state.get("scheduled_channel_page"):
                    return types.messages.ChannelMessages(1,len(rows)+int(state.get("scheduled_partial",False)),rows,[],[],[])
                return page(rows)
            if state["mode"]=="reject":
                raise errors.ReactionInvalidError(None)
            if state["mode"]=="lost":
                raise ConnectionError("fixture transmission interrupted")
            state["effect"]=True
            if isinstance(req,functions.messages.SendReactionRequest):
                messages[req.msg_id].reactions=types.MessageReactions([
                    types.ReactionCount(reaction,1,chosen_order=i) for i,reaction in enumerate(req.reaction or [])])
            elif isinstance(req,functions.messages.UpdatePinnedMessageRequest):
                messages[req.id].pinned=not req.unpin
            elif isinstance(req,functions.messages.SendMediaRequest) and req.schedule_date is not None:
                state["next_scheduled"]+=1
                mid=state["next_scheduled"]
                msg=new_message(mid,req.message)
                msg.date=req.schedule_date
                msg.schedule_repeat_period=req.schedule_repeat_period
                msg.entities=req.entities
                msg.media=convert_media(req.media)
                queued[mid]=msg
                ack=copy.deepcopy(msg)
                if state.get("wrong_media_ack"):
                    ack.media=photo()
                return updates(types.UpdateMessageID(mid,req.random_id),types.UpdateNewScheduledMessage(ack))
            elif isinstance(req,functions.messages.SendMediaRequest):
                state["next_id"]+=1
                mid=state["next_id"]
                msg=new_message(mid)
                poll=copy.deepcopy(req.media.poll)
                poll.id=9001
                msg.media=types.MessageMediaPoll(poll,types.PollResults(results=[
                    types.PollAnswerVoters(a.option,chosen=False,correct=i in (req.media.correct_answers or []),voters=0)
                    for i,a in enumerate(poll.answers)],total_voters=0))
                messages[mid]=msg
                return updates(types.UpdateMessageID(mid,req.random_id))
            elif isinstance(req,functions.messages.SendVoteRequest):
                msg=messages[req.msg_id]
                msg.media.results=types.PollResults(results=[
                    types.PollAnswerVoters(a.option,chosen=a.option in req.options,voters=int(a.option in req.options))
                    for a in msg.media.poll.answers],total_voters=int(bool(req.options)))
            elif isinstance(req,functions.messages.EditMessageRequest) and isinstance(req.media,types.InputMediaPoll):
                messages[req.id].media.poll=copy.deepcopy(req.media.poll)
            elif isinstance(req,functions.messages.SendMessageRequest):
                state["next_scheduled"]+=1
                mid=state["next_scheduled"]
                msg=new_message(mid,req.message)
                msg.date=req.schedule_date
                msg.schedule_repeat_period=req.schedule_repeat_period
                msg.entities=req.entities
                queued[mid]=msg
                return updates(types.UpdateMessageID(mid,req.random_id),types.UpdateNewScheduledMessage(copy.deepcopy(msg)))
            elif isinstance(req,functions.messages.EditMessageRequest):
                if state.get("schedule_not_modified"):
                    raise errors.MessageNotModifiedError(req)
                msg=queued[req.id]
                msg.message=req.message
                msg.date=req.schedule_date
                msg.schedule_repeat_period=req.schedule_repeat_period
                msg.entities=req.entities
                if req.media is not None:
                    msg.media=convert_media(req.media)
                elif state.get("wrong_preserved_media"):
                    msg.media=photo()
                ack=copy.deepcopy(msg)
                if state.get("wrong_media_ack"):
                    ack.media=photo()
                return updates(types.UpdateNewScheduledMessage(ack))
            elif isinstance(req,functions.messages.DeleteScheduledMessagesRequest):
                for i in req.id:
                    queued.pop(i)
                return updates(types.UpdateDeleteScheduledMessages(PEER,req.id))
            elif isinstance(req,functions.messages.SendScheduledMessagesRequest):
                sent=[]
                for i in req.id:
                    msg=queued.pop(i)
                    state["next_id"]+=1
                    msg.id=state["next_id"]
                    msg.date=STAMP
                    msg.from_scheduled=not state.get("scheduled_flag_absent")
                    if state.get("scheduled_wrong_content"):
                        msg.message="different fixture"
                    if state.get("scheduled_wrong_media"):
                        msg.media=photo()
                    if state.get("scheduled_wrong_entities"):
                        msg.entities=[]
                    messages[msg.id]=msg
                    sent.append(msg.id)
                return updates(types.UpdateDeleteScheduledMessages(PEER,req.id,sent_messages=sent))
            else:
                raise AssertionError(type(req))
            return updates()
        self.client.side_effect=native
        return messages,queued,calls,state

    async def invoke(self,method,**args):
        return await self.call("human",method,**args)

    async def successful(self,method,**args):
        result=await self.invoke(method,**args)
        self.assertTrue(result["ok"],result)
        return result["result"]

    async def test_search_native_page_and_foreign_peer(self):
        _,_,calls,state=self.fixture()
        first=await self.successful("message_search",query="a",limit=1,filter="all")
        self.assertEqual([m["message_id"] for m in first["messages"]],[12])
        self.assertEqual(first["next_before_id"],12)
        self.assertFalse(first["complete"])
        second=await self.successful("message_search",before_id=first["next_before_id"])
        self.assertEqual([m["message_id"] for m in second["messages"]],[11])
        self.assertTrue(second["complete"])
        self.assertIsInstance(calls[0].filter,types.InputMessagesFilterEmpty)
        state["mode"]="wrong_peer"
        rejected=await self.invoke("message_search")
        self.assertEqual(rejected["error"]["kind"],"message_search_scope_mismatch")

    async def test_search_empty_inexact_count_is_not_complete(self):
        self.fixture()
        for constructor in (lambda inexact: types.messages.MessagesSlice(0,[],[],[],[],inexact=inexact),
                            lambda inexact: types.messages.ChannelMessages(1,0,[],[],[],[],inexact=inexact)):
            with self.subTest(constructor=constructor):
                self.client.side_effect=lambda req: constructor(True)
                result=await self.successful("message_search",query="missing",limit=1)
                self.assertEqual(result["messages"],[])
                self.assertFalse(result["complete"])
                self.assertEqual(result["reason"],"native_search_partial")
                self.assertIsNone(result["next_before_id"])
                self.client.side_effect=lambda req: constructor(False)
                result=await self.successful("message_search",query="missing",limit=1)
                self.assertTrue(result["complete"])
                self.assertIsNone(result["reason"])

    async def test_owned_bots_discovery_and_filtered_authority(self):
        self.fixture()
        r=await self.core.dispatch("account_owned_bots_list",ACCOUNT)
        self.assertTrue(r["ok"],r)
        self.assertEqual([row["marked_id"] for row in r["result"]["peers"]],[201,202])
        self.assertNotIn("access_hash",str(r))
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",methods=["account_owned_bots_list"],peer_ids=[202])
        r=await self.core.dispatch("account_owned_bots_list",ACCOUNT)
        self.assertTrue(r["ok"],r)
        self.assertEqual([row["marked_id"] for row in r["result"]["peers"]],[202])
        self.assertTrue(r["result"]["peer_selection_partial"])

    async def test_live_location_edit_stop_scoped_readback(self):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        geo=types.GeoPoint(long=2.0,lat=1.0,access_hash=7)
        initial=native_message(HUMAN,mid=71,text="")
        initial.media=types.MessageMediaGeoLive(geo,600)
        state={"message":initial,"calls":[]}
        async def read(entity,ids=None,**kw):
            return copy.deepcopy(state["message"])
        async def native(req):
            self.assertIsInstance(req,functions.messages.EditMessageRequest)
            self.assertEqual(req.id,71)
            self.assertEqual(peer_id(req.peer),HUMAN.id)
            state["calls"].append(req)
            m=req.media
            if m.stopped:
                self.assertIsInstance(m.geo_point,types.InputGeoPointEmpty)
                state["message"].media=types.MessageMediaGeo(geo)
            else:
                point=m.geo_point
                state["message"].media=types.MessageMediaGeoLive(
                    types.GeoPoint(long=point.long,lat=point.lat,access_hash=7),600,heading=m.heading)
            return updates()
        self.client.get_messages.side_effect=read
        self.client.side_effect=native
        args={"message_id":71,"latitude":3.0,"longitude":4.0,"heading":90}
        e=await self.call("human","live_location_edit",operation_id="live-edit",**args)
        self.assertTrue(e["ok"],e)
        self.assertTrue(e["result"]["payload_verified"])
        self.assertEqual(await self.call("human","live_location_edit",operation_id="live-edit",**args),e)
        self.assertEqual(len(state["calls"]),1)
        s=await self.call("human","live_location_stop",operation_id="live-stop",message_id=71)
        self.assertTrue(s["ok"],s)
        self.assertTrue(s["result"]["live_location_stopped"])
        self.assertEqual(s["result"]["media"]["kind"],"location")
        self.assertEqual(len(state["calls"]),2)
        bad=await self.call("human","live_location_edit",operation_id="live-edit-after-stop",**args)
        self.assertFalse(bad["ok"])
        self.assertEqual(len(state["calls"]),2)

    async def test_reactions_pin_replay_concurrency_and_rejection(self):
        _,_,calls,state=self.fixture()
        args={"operation_id":"react","message_id":12,"reactions":[{"kind":"emoji","emoji":"x"},{"kind":"custom_emoji","document_id":77}]}
        a,b=await asyncio.gather(self.invoke("message_reactions_set",**args),self.invoke("message_reactions_set",**args))
        self.assertTrue(a["ok"],a)
        self.assertIn(b["outcome"],("pending","confirmed"),b)
        self.assertTrue((await self.invoke("message_reactions_set",**args))["ok"])
        self.assertEqual(sum(isinstance(c,functions.messages.SendReactionRequest) for c in calls),1)
        self.assertEqual(len(a["result"]["reaction_state"]["reactions"]),2)
        pin=await self.successful("message_pin_set",operation_id="pin",message_id=12,pinned=True,silent=True)
        self.assertTrue(pin["pinned"])
        self.assertFalse(pin["counterparty_state_verified"])
        clear=await self.successful("message_reactions_set",operation_id="clear",message_id=12,reactions=[])
        self.assertEqual(clear["reaction_state"]["reactions"],[])
        state["mode"]="reject"
        rejected=await self.invoke("message_reactions_set",operation_id="reject",message_id=12,reactions=args["reactions"])
        self.assertEqual(rejected["outcome"],"provider_rejected")
        bad=await self.invoke("message_pin_set",operation_id="bad-peer",message_id=999,pinned=True)
        self.assertEqual(bad["error"]["kind"],"interaction_message_mismatch")
        self.assertNotIn("outcome",bad)

    async def test_poll_create_vote_retract_close_and_identity(self):
        messages,_,calls,_=self.fixture()
        created=await self.successful("poll_create",operation_id="poll",question={"text":"Choose"},
                                      answers=[{"text":"A"},{"text":"B"}],quiz=True,correct_answers=[1])
        mid=created["message_id"]
        poll=created["poll"]
        self.assertEqual(poll["poll_id"],9001)
        self.assertTrue(created["correct_answers_verified"])
        options=[a["option_sha256"] for a in poll["answers"]]
        args={"message_id":mid,"poll_id":9001}
        wrong=await self.invoke("poll_vote",operation_id="wrong",**args,option_sha256=["0"*64])
        self.assertEqual(wrong["error"]["kind"],"poll_option_mismatch")
        vote=await self.successful("poll_vote",operation_id="vote",**args,option_sha256=[options[1]])
        self.assertTrue(vote["poll"]["answers"][1]["chosen"])
        retract=await self.successful("poll_vote",operation_id="retract",**args,option_sha256=[])
        self.assertFalse(any(a.get("chosen") for a in retract["poll"]["answers"]))
        closed=await self.successful("poll_close",operation_id="close",**args)
        self.assertTrue(closed["poll"]["closed"])
        self.assertEqual(sum(isinstance(c,functions.messages.SendVoteRequest) for c in calls),2)
        self.assertTrue(messages[mid].media.poll.closed)

    async def test_scheduled_queue_id_namespace_and_workflow(self):
        messages,queued,calls,state=self.fixture()
        state["scheduled_channel_page"]=True
        state["scheduled_flag_absent"]=True
        due=DUE.isoformat()
        created=await self.successful("scheduled_create",operation_id="create",text="future",schedule_at=due)
        sid=created["scheduled_id"]
        self.assertNotIn("message_id",created)
        self.assertNotIn("buttons",created)
        self.assertIn(sid,queued)
        listed=await self.successful("scheduled_list")
        self.assertEqual([m["scheduled_id"] for m in listed["messages"]],[sid])
        self.assertTrue(listed["complete"])
        state["scheduled_partial"]=True
        self.assertFalse((await self.successful("scheduled_list"))["complete"])
        state["scheduled_partial"]=False
        edited=await self.successful("scheduled_edit",operation_id="edit",scheduled_id=sid,text="changed",schedule_at=due)
        self.assertEqual(edited["text"],"changed")
        self.assertEqual(edited["scheduled_id"],sid)
        sent=await self.successful("scheduled_send",operation_id="deliver",scheduled_id=sid)
        self.assertNotEqual(sent["message_id"],sid)
        self.assertEqual(sent["text"],"changed")
        self.assertFalse(sent["from_scheduled_observed"])
        self.assertEqual(sent["delivery_basis"],"native_scheduled_update_mapping_and_readback")
        self.assertNotIn(sid,queued)
        self.assertIn(sent["message_id"],messages)
        next_one=await self.successful("scheduled_create",operation_id="next",text="cancel fixture",schedule_at=due)
        cancelled=await self.successful("scheduled_cancel",operation_id="cancel",scheduled_id=next_one["scheduled_id"])
        self.assertTrue(cancelled["absence_confirmed"])
        self.assertEqual(queued,{})
        past=await self.invoke("scheduled_create",operation_id="past",text="no accidental immediate delivery",schedule_at=STAMP.isoformat())
        self.assertEqual(past["error"]["kind"],"schedule_date_would_send_immediately")
        self.assertEqual(sum(isinstance(c,functions.messages.SendMessageRequest) for c in calls),2)

    async def test_scheduled_file_artifact_edit_caption_delivery_and_replay(self):
        messages,queued,calls,state=self.fixture()
        ref={"sha256":sha256(CONTENT).hexdigest(),"size":len(CONTENT)}
        self.assertTrue((await self.invoke("artifact_put",artifact=ref,offset=0,content_base64=CONTENT64))["ok"])
        args={"operation_id":"file-create","filename":"fixture.bin","artifact":ref,
              "caption":"first","force_document":True,"expected_kind":"document","schedule_at":DUE.isoformat(),
              "entities":[{"kind":"MessageEntityBold","offset":0,"length":5}]}
        created=await self.invoke("scheduled_create_media",**args)
        self.assertTrue(created["ok"],created)
        sid=created["result"]["scheduled_id"]
        self.assertEqual(created["intent"]["content_sha256"],ref["sha256"])
        self.assertEqual(created["result"]["media"]["kind"],"document")
        self.assertEqual(await self.invoke("scheduled_create_media",**args),created)
        state["document_id"]=9881
        edited=await self.successful("scheduled_edit_media",operation_id="replace",scheduled_id=sid,
            filename="replacement.bin",content_base64=CONTENT64,force_document=True,caption="second",
            schedule_at=DUE.isoformat())
        self.assertEqual(queued[sid].media.document.id,9881)
        self.assertEqual(edited["text"],"second")
        await self.successful("scheduled_edit",operation_id="caption",scheduled_id=sid,text="final",
                              schedule_at=DUE.isoformat())
        self.assertEqual(queued[sid].media.document.id,9881)
        sent=await self.successful("scheduled_send",operation_id="deliver-file",scheduled_id=sid)
        self.assertNotIn(sid,queued)
        self.assertEqual(messages[sent["message_id"]].media.document.id,9881)
        self.assertEqual(sent["text"],"final")
        self.assertEqual(sum(isinstance(c,functions.messages.SendMediaRequest) for c in calls),1)

    async def test_scheduled_payload_create_replace_send_and_cancel(self):
        messages,queued,calls,state=self.fixture()
        due=DUE.isoformat()
        contact={"kind":"contact","phone_number":"12345","first_name":"Fixture"}
        location={"kind":"location","latitude":0.0,"longitude":0.0}
        created=await self.successful("scheduled_create_payload",operation_id="payload",payload=contact,schedule_at=due)
        sid=created["scheduled_id"]
        self.assertTrue(created["payload_verified"])
        edited=await self.successful("scheduled_edit_payload",operation_id="payload-edit",
            scheduled_id=sid,payload=location,schedule_at=due)
        self.assertTrue(edited["payload_verified"])
        self.assertEqual(edited["media"]["kind"],"location")
        sent=await self.successful("scheduled_send",operation_id="payload-send",scheduled_id=sid)
        self.assertIsInstance(messages[sent["message_id"]].media,types.MessageMediaGeo)
        next_item=await self.successful("scheduled_create_payload",operation_id="next",payload=contact,schedule_at=due)
        await self.successful("scheduled_cancel",operation_id="cancel-payload",scheduled_id=next_item["scheduled_id"])
        self.assertEqual(queued,{})

    async def test_schedule_payload_provider_adjustment_and_explicit_edit_rejection(self):
        _,queued,calls,state=self.fixture()
        due=DUE.isoformat()
        state["location_adjustment"]=0.25
        payload={"kind":"location","latitude":0.0,"longitude":0.0}
        result=await self.invoke("scheduled_create_payload",operation_id="adjusted",
                                 schedule_at=due,payload=payload)
        self.assertEqual(result["outcome"],"confirmed",result)
        self.assertFalse(result["result"]["payload_verified"])
        self.assertEqual(result["result"]["transition"],"provider_payload_fields_differ")
        sid=result["result"]["scheduled_id"]
        before=bytes(queued[sid].media)
        state["schedule_not_modified"]=True
        args={"operation_id":"not-modified","scheduled_id":sid,"schedule_at":due,
              "payload":{"kind":"location","latitude":1.0,"longitude":1.0}}
        result=await self.invoke("scheduled_edit_payload",**args)
        self.assertEqual(result["outcome"],"provider_rejected",result)
        self.assertEqual(result["error"]["provider_error"],"MessageNotModifiedError")
        self.assertEqual(bytes(queued[sid].media),before)
        self.assertEqual(await self.invoke("scheduled_edit_payload",**args),result)
        self.assertEqual(sum(isinstance(c,functions.messages.EditMessageRequest) for c in calls),1)

    async def test_scheduled_media_readback_and_delivery_mismatch_remain_unknown(self):
        messages,queued,calls,state=self.fixture()
        args={"operation_id":"bad-ack","filename":"fixture.bin","content_base64":CONTENT64,
              "caption":"fixture","force_document":True,"schedule_at":DUE.isoformat()}
        state["wrong_media_ack"]=True
        bad=await self.invoke("scheduled_create_media",**args)
        self.assertEqual(bad["outcome"],"outcome_unknown",bad)
        self.assertEqual(bad["error"]["reason"],"scheduled_media_identity_mismatch")
        self.assertEqual(await self.invoke("scheduled_create_media",**args),bad)
        state["wrong_media_ack"]=False
        good=await self.successful("scheduled_create_media",**{**args,"operation_id":"next"})
        state["scheduled_wrong_media"]=True
        send_args={"operation_id":"wrong-delivery","scheduled_id":good["scheduled_id"]}
        wrong=await self.invoke("scheduled_send",**send_args)
        self.assertEqual(wrong["outcome"],"outcome_unknown",wrong)
        self.assertEqual(await self.invoke("scheduled_send",**send_args),wrong)
        self.assertEqual(sum(isinstance(c,functions.messages.SendScheduledMessagesRequest) for c in calls),1)
        state["scheduled_wrong_media"]=False
        good=await self.successful("scheduled_create_media",**{**args,"operation_id":"third"})
        state["wrong_preserved_media"]=True
        r=await self.invoke("scheduled_edit",operation_id="caption-wrong",scheduled_id=good["scheduled_id"],
                            text="new caption",schedule_at=DUE.isoformat())
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["error"]["reason"],"scheduled_media_mismatch")

    async def test_scheduled_send_requires_mapped_content(self):
        _,queued,calls,state=self.fixture()
        created=await self.successful("scheduled_create",operation_id="queue-wrong",text="correct",schedule_at=DUE.isoformat())
        state["scheduled_flag_absent"]=True
        state["scheduled_wrong_content"]=True
        result=await self.invoke("scheduled_send",operation_id="send-wrong",scheduled_id=created["scheduled_id"])
        self.assertEqual(result["outcome"],"outcome_unknown")
        self.assertEqual(result["error"]["reason"],"scheduled_send_readback_unconfirmed")
        self.assertNotIn(created["scheduled_id"],queued)
        self.assertEqual((await self.invoke("scheduled_send",operation_id="send-wrong",scheduled_id=created["scheduled_id"]))["outcome"],"outcome_unknown")
        self.assertEqual(sum(isinstance(c,functions.messages.SendScheduledMessagesRequest) for c in calls),1)

    async def test_readback_loss_durable_replay_and_restart(self):
        _,_,calls,state=self.fixture()
        state["mode"]="readback_lost"
        args={"operation_id":"unknown","message_id":12,"pinned":True}
        result=await self.invoke("message_pin_set",**args)
        self.assertEqual(result["outcome"],"outcome_unknown",result)
        self.assertEqual(result["error"]["kind"],"interaction_readback_unconfirmed")
        self.assertEqual((await self.invoke("message_pin_set",**args))["outcome"],"outcome_unknown")
        self.assertEqual(sum(isinstance(c,functions.messages.UpdatePinnedMessageRequest) for c in calls),1)
        await self.core.close()
        self.core=Core(self.state,adapter=NativeContextSession)
        self.session=self.core.sessions["alice"]
        self.client=self.session.fake
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        replay=await self.invoke("message_pin_set",**args)
        self.assertEqual(replay["outcome"],"outcome_unknown")
        self.client.assert_not_called()

    async def test_schedule_observations_separate_from_normal_messages(self):
        self.fixture()
        established=await self.invoke("checkpoint")
        self.assertTrue(established["ok"],established)
        msg=native_message(HUMAN,mid=9,text="private scheduled body")
        msg.date=DUE
        for update in (types.UpdateNewScheduledMessage(msg),types.UpdateDeleteScheduledMessages(PEER,[9],[101])):
            bytes(update)
            await self.session._observe_raw(self.client,update)
        r=await self.invoke("events")
        self.assertTrue(r["ok"],r)
        self.assertEqual([row["kind"] for row in r["result"]],["scheduled_message_changed","scheduled_queue_changed"])
        self.assertEqual(r["result"][0]["scheduled_id"],9)
        self.assertEqual(r["result"][1]["sent_message_ids"],[101])
        self.assertNotIn("private scheduled body",str(r))
        self.assertNotIn("message_id",r["result"][0])

    async def test_cross_family_scenario_and_replay(self):
        _,_,calls,_=self.fixture()
        plan={"run_id":"interaction-journey","steps":[
            step("find","message_search",{"query":"alpha","limit":1},SCOPE),
            step("pin","message_pin_set",{"message_id":ref("find","result","messages",0,"message_id"),"pinned":True},SCOPE),
            step("make","poll_create",{"question":{"text":"Choose"},"answers":[{"text":"A"},{"text":"B"}]},SCOPE),
            step("vote","poll_vote",{"message_id":ref("make","result","message_id"),"poll_id":ref("make","result","poll","poll_id"),
                                    "option_sha256":[ref("make","result","poll","answers",0,"option_sha256")]},SCOPE),
            step("queue","scheduled_create",{"text":"future","schedule_at":DUE.isoformat()},SCOPE),
            step("cancel","scheduled_cancel",{"scheduled_id":ref("queue","result","scheduled_id")},SCOPE),
            step("check","assert",{"actual":ref("cancel","result","absence_confirmed"),"equals":True}),
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        before=len(calls)
        replay=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(replay["ok"],replay)
        self.assertEqual(len(calls),before)

    async def test_read_only_and_custom_peer_authority(self):
        _,_,calls,_=self.fixture()
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        allowed=await self.invoke("message_search")
        self.assertTrue(allowed["ok"],allowed)
        before=len(calls)
        denied=await self.invoke("message_pin_set",operation_id="read-only",message_id=12,pinned=True)
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(len(calls),before)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",methods=["message_search"],peer_ids=[HUMAN.id])
        denied=await self.call("channel","message_search")
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(len(calls),before)

    async def test_send_as_inventory_update_and_related_authority(self):
        from fixture_peers import CHANNEL
        from fixture_chats import channel_full
        self.fixture()
        chosen=types.PeerUser(101)
        calls=[]
        async def native(req):
            nonlocal chosen
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.channels.GetFullChannelRequest):
                result=channel_full(CHANNEL,"fixture")
                result.full_chat.default_send_as=chosen
                return result
            if isinstance(req,functions.channels.GetSendAsRequest):
                return types.channels.SendAsPeers([
                    types.SendAsPeer(types.PeerUser(101)),
                    types.SendAsPeer(types.PeerChannel(CHANNEL.id)),
                    types.SendAsPeer(types.PeerChannel(OTHER_CHANNEL.id),premium_required=True)],
                    [CHANNEL,OTHER_CHANNEL],[types.User(101,is_self=True,access_hash=1)])
            if isinstance(req,functions.messages.SaveDefaultSendAsRequest):
                chosen=types.PeerUser(101) if isinstance(req.send_as,types.InputPeerSelf) else types.PeerChannel(req.send_as.channel_id)
                return True
            raise AssertionError(type(req))
        self.client.side_effect=native
        r=await self.call("channel","chat_send_as_read")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["stored_default_send_as_id"],101)
        self.assertTrue(r["result"]["peers"][-1]["premium_required"])
        args={"operation_id":"send-as","send_as_id":peer_id(OTHER_CHANNEL)}
        r=await self.call("channel","chat_send_as_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["send_as_id"],args["send_as_id"])
        self.assertTrue((await self.call("channel","chat_send_as_set",**args))["ok"])
        self.assertEqual(sum(isinstance(c,functions.messages.SaveDefaultSendAsRequest) for c in calls),1)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["chat_send_as_read","chat_send_as_set"],peer_ids=[peer_id(CHANNEL)])
        read=await self.call("channel","chat_send_as_read")
        self.assertTrue(read["ok"],read)
        self.assertEqual(len(read["result"]["peers"]),1)
        self.assertNotIn(str(peer_id(OTHER_CHANNEL)),str(read))
        denied=await self.call("channel","chat_send_as_set",operation_id="denied",send_as_id=peer_id(OTHER_CHANNEL))
        self.assertFalse(denied["ok"],denied)
        self.assertFalse((await self.call("channel","chat_send_as_set",**args))["ok"])
        self.assertEqual(sum(isinstance(c,functions.messages.SaveDefaultSendAsRequest) for c in calls),1)
