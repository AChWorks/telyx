# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import copy
import hashlib
import unittest
from datetime import datetime,timezone

from telethon import functions,types
from telyx.config import AccountAccess
from telyx.native_bot_interactions import shared_peer_fields
from telyx.native_updates import normalize
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,BOT,HUMAN,SUPERGROUP,CHANNEL,native_message
from test_core import SCOPE
from test_scenario import ref,step

NOW=datetime(2026,12,4,tzinfo=timezone.utc)


class NativeBotInteractionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    def fixture(self):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        self.bot=copy.deepcopy(BOT)
        self.bot.access_hash=82
        lookup=self.client.get_entity.side_effect
        self.client.get_entity.side_effect=lambda selector:self.bot if selector in (
            self.bot.username,self.bot.id) else lookup(selector)

    async def test_native_private_and_group_deep_link_replay(self):
        self.fixture()
        for alias,entity in (("probe",self.bot),("supergroup",SUPERGROUP)):
            payload="fixture_"+alias
            command="/start"+("@"+self.bot.username if alias=="supergroup" else "")+" "+payload
            message=native_message(entity,mid=70 if alias=="probe" else 71,text=command)
            self.client.get_messages.return_value=message
            async def send(req):
                bytes(req)
                self.assertIsInstance(req,functions.messages.StartBotRequest)
                self.assertEqual(peer_id(req.bot),BOT.id)
                self.assertEqual(peer_id(req.peer),peer_id(entity))
                self.assertEqual(req.start_param,payload)
                return types.Updates([types.UpdateMessageID(message.id,req.random_id)],[],[],NOW,0)
            self.client.side_effect=send
            args={"operation_id":alias+"-start","start_param":payload}
            if alias!="probe":
                args["source_target"]="probe"
            result=await self.call(alias,"bot_start",**args)
            self.assertTrue(result["ok"],result)
            self.assertEqual(result["result"]["message_id"],message.id)
            self.assertTrue(result["result"]["parameter_echoed"])
            self.assertFalse(result["result"]["bot_receipt_verified"])
            self.assertEqual(result["result"]["start_param_sha256"],hashlib.sha256(payload.encode()).hexdigest())
            self.assertNotIn(payload,str(result))
            self.assertEqual(result["intent"]["source_marked_id"],BOT.id)
            self.assertEqual(result["intent"]["destination_marked_id"],peer_id(entity))
            count=self.client.await_count
            self.assertEqual(await self.call(alias,"bot_start",**args),result)
            self.assertEqual(self.client.await_count,count)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["operation","bot_start"],peer_ids=[peer_id(SUPERGROUP)])
        for method,extra in (("bot_start",{"start_param":"fixture_supergroup","source_target":"probe"}),("operation",{})):
            denied=await self.call("supergroup",method,operation_id="supergroup-start",**extra)
            self.assertEqual(denied["error"]["kind"],"authority_peer_denied",denied)

    async def test_start_native_sender_history_can_omit_parameter(self):
        self.fixture()
        args={"operation_id":"opaque-start","start_param":"fixture_parameter"}
        self.client.get_messages.return_value=native_message(self.bot,text="/start")
        async def send(req):
            self.assertEqual(req.start_param,args["start_param"])
            return types.Updates([types.UpdateMessageID(71,req.random_id)],[],[],NOW,0)
        self.client.side_effect=send
        r=await self.call("probe","bot_start",**args)
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["parameter_echoed"])
        self.assertEqual(r["result"]["parameter_verification"],"provider_omitted_parameter")
        self.assertFalse(r["result"]["bot_receipt_verified"])
        self.assertEqual(await self.call("probe","bot_start",**args),r)
        self.assertEqual(self.client.await_count,1)

    async def test_start_unknown_ack_never_repeats(self):
        self.fixture()
        args={"operation_id":"unknown-start","start_param":"secret_fixture"}
        async def send(req):
            return types.Updates([types.UpdateMessageID(71,req.random_id)],[],[],NOW,0)
        self.client.side_effect=send
        self.client.get_messages.return_value=native_message(self.bot,text="/start other")
        result=await self.call("probe","bot_start",**args)
        self.assertEqual(result["outcome"],"outcome_unknown",result)
        self.assertEqual(result["progress"]["message_id"],71)
        self.assertEqual(result["error"]["reason"],"bot_start_message_unconfirmed")
        count=self.client.await_count
        self.assertEqual(await self.call("probe","bot_start",**args),result)
        self.assertEqual(self.client.await_count,count)

    async def request_fixture(self,peer_type=None,max_quantity=2):
        self.fixture()
        self.prompt=native_message(self.bot,mid=11,sender=types.PeerUser(BOT.id),
                                    outgoing=False,text="Choose")
        self.prompt.reply_markup=types.ReplyKeyboardMarkup([types.KeyboardButtonRow([
            types.KeyboardButton("Share",types.ButtonTypeRequestPeer(17,
               peer_type or types.RequestPeerTypeUser(bot=False),max_quantity))])])
        self.service=types.MessageService(id=12,peer_id=types.PeerUser(BOT.id),
             from_id=types.PeerUser(101),out=True,date=NOW,
             action=types.MessageActionRequestedPeer(17,[types.PeerUser(HUMAN.id)]))
        async def get_messages(entity,**kw):
            self.assertEqual(peer_id(entity),BOT.id)
            if "ids" in kw:
                return self.prompt if kw["ids"]==11 else self.service
            return [self.prompt]
        self.client.get_messages.side_effect=get_messages
        history=await self.call("probe","history")
        self.assertTrue(history["ok"],history)
        button=history["result"][0]["buttons"][0][0]
        self.assertEqual(button["button_id"],17)
        self.assertEqual(button["max_quantity"],max_quantity)
        return {"message_id":11,"row":0,"column":0,"button_key":button["button_key"]}

    async def test_share_exact_peer_request_and_replay(self):
        button=await self.request_fixture()
        self.client.return_value=types.Updates([types.UpdateNewMessage(self.service,2,1)],[],[],NOW,0)
        args={"operation_id":"share","button":button,"peer_ids":[HUMAN.id]}
        result=await self.call("probe","bot_share_peers",**args)
        self.assertTrue(result["ok"],result)
        req=self.client.call_args.args[0]
        bytes(req)
        self.assertIsInstance(req,functions.messages.SendBotRequestedPeerRequest)
        self.assertEqual((peer_id(req.peer),req.msg_id,req.button_id),(BOT.id,11,17))
        self.assertEqual([peer_id(p) for p in req.requested_peers],[HUMAN.id])
        self.assertEqual(result["result"]["shared_peer_ids"],[HUMAN.id])
        self.assertEqual(result["progress"]["message_id"],12)
        count=self.client.await_count
        self.assertEqual(await self.call("probe","bot_share_peers",**args),result)
        self.assertEqual(self.client.await_count,count)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["bot_share_peers","operation","events"],peer_ids=[BOT.id])
        for method,extra in (("bot_share_peers",args),("operation",{"operation_id":"share"})):
            r=await self.call("probe",method,**extra)
            self.assertEqual(r["error"]["kind"],"authority_peer_denied",r)
        self.assertEqual(self.client.await_count,count)

    async def test_share_stale_and_wrong_criteria_are_not_dispatched(self):
        button=await self.request_fixture(max_quantity=1)
        args={"button":button,"peer_ids":[HUMAN.id]}
        invalid=await self.call("probe","bot_share_peers",operation_id="bad-type",
                                button=button,peer_ids=[peer_id(SUPERGROUP)])
        self.assertEqual(invalid["error"]["kind"],"requested_peer_constraints_mismatch",invalid)
        invalid=await self.call("probe","bot_share_peers",operation_id="bad-count",
                                button=button,peer_ids=[HUMAN.id,101])
        self.assertEqual(invalid["error"]["kind"],"requested_peer_quantity_exceeded",invalid)
        self.prompt.reply_markup.rows[0].buttons[0].text="Changed"
        invalid=await self.call("probe","bot_share_peers",operation_id="stale",**args)
        self.assertEqual(invalid["error"]["kind"],"button_identity_changed",invalid)
        self.client.assert_not_awaited()

    async def test_share_channel_and_scenario_dynamic_button(self):
        await self.request_fixture(types.RequestPeerTypeBroadcast(has_username=False),1)
        self.service.action=types.MessageActionRequestedPeer(17,[types.PeerChannel(CHANNEL.id)])
        self.client.return_value=types.Updates([types.UpdateNewMessage(self.service,2,1)],[],[],NOW,0)
        scope={**SCOPE,"target":"probe"}
        plan={"run_id":"share-scenario","steps":[
            step("history","history",{},scope),
            step("share","bot_share_peers",{"button":{"message_id":ref("history","result",0,"message_id"),
                 "row":0,"column":0,"button_key":ref("history","result",0,"buttons",0,0,"button_key")},
                 "peer_ids":[peer_id(CHANNEL)]},scope),
            step("assert","assert",{"actual":ref("share","result","shared_peer_ids"),"equals":[peer_id(CHANNEL)]})]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual(self.client.await_count,1)

    async def test_share_ack_mismatch_preserves_unknown_without_retry(self):
        button=await self.request_fixture()
        expected=copy.deepcopy(self.service)
        self.client.return_value=types.Updates([types.UpdateNewMessage(expected,2,1)],[],[],NOW,0)
        self.service.action=types.MessageActionRequestedPeer(17,[types.PeerUser(505)])
        args={"operation_id":"share-unknown","button":button,"peer_ids":[HUMAN.id]}
        r=await self.call("probe","bot_share_peers",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"]["message_id"],12)
        self.assertEqual(await self.call("probe","bot_share_peers",**args),r)
        self.assertEqual(self.client.await_count,1)

    async def test_native_service_observation_projects_only_ids(self):
        await self.request_fixture()
        rows=list(normalize(types.UpdateNewMessage(self.service,2,1),101))
        self.assertEqual(rows[0][1]["shared_peer_ids"],[HUMAN.id])
        incoming=types.MessageActionRequestedPeerSentMe(17,[
            types.RequestedPeerUser(HUMAN.id,first_name="private name"),
            types.RequestedPeerChannel(CHANNEL.id,title="private title")])
        projected=shared_peer_fields(incoming)
        self.assertEqual(projected["shared_peer_ids"],[HUMAN.id,peer_id(CHANNEL)])
        self.assertNotIn("private",str(projected))

del ContextTests
