# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import unittest
from telethon import errors, functions, types

from telyx.config import AccountAccess
from test_peer_contexts import ContextTests, BOT, HUMAN, native_message
from test_scenario import ref, step
from test_core import SCOPE


class InlineTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    async def query(self,target="human"):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        self.keyboard=types.ReplyInlineMarkup([types.KeyboardButtonRow([
            types.KeyboardButton("Confirm",types.InlineButtonTypeCallback(b"fixture"))])])
        self.native=types.BotInlineMessageText("Answer",entities=[types.MessageEntityBold(0,6)],
                                               reply_markup=self.keyboard)
        self.client.return_value=types.messages.BotResults(query_id=56,cache_time=0,
            results=[types.BotInlineResult("article","article",self.native,title="Fixture")],
            users=[],next_offset="second")
        response=await self.call(target,"inline_query_read",source_target="probe",query="find")
        self.assertTrue(response["ok"],response)
        self.assertEqual(response["result"]["next_offset"],"second")
        self.assertEqual(response["result"]["source_marked_id"],BOT.id)
        self.assertIsInstance(self.client.call_args.args[0],functions.messages.GetInlineBotResultsRequest)
        self.assertEqual(self.client.call_args.args[0].peer.user_id,HUMAN.id)
        return {"source_target":"probe","query_ref":response["result"]["query_ref"],
                "result_ref":response["result"]["results"][0]["result_ref"]}

    def prepare_send(self,*,via=None,failure=None):
        async def send(req):
            self.assertIsInstance(req,functions.messages.SendInlineBotResultRequest)
            self.assertEqual((req.query_id,req.id),(56,"article"))
            if failure:
                raise failure
            return types.Updates([types.UpdateMessageID(71,req.random_id)],[],[],None,0)
        self.client.side_effect=send
        message=native_message(HUMAN,text="Answer")
        message.via_bot_id=BOT.id if via is None else via
        message.entities=self.native.entities
        message.reply_markup=self.keyboard
        self.client.get_messages.return_value=message

    async def test_native_query_send_and_exact_replay(self):
        args=await self.query()
        self.prepare_send()
        result=await self.call("human","inline_result_send",operation_id="inline",**args)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["message_id"],71)
        self.assertEqual(result["result"]["via_bot_id"],BOT.id)
        self.assertTrue(result["result"]["content_verified"])
        count=self.client.await_count
        self.assertEqual(await self.call("human","inline_result_send",operation_id="inline",**args),result)
        self.assertEqual(self.client.await_count,count)

    async def test_unobserved_selection_and_wrong_destination_are_preflight(self):
        args=await self.query()
        count=self.client.await_count
        bad=await self.call("human","inline_result_send",operation_id="bad",
                            **{**args,"result_ref":"0"*64})
        self.assertEqual(bad["error"]["kind"],"inline_result_not_observed",bad)
        # Bind the alternate destination, but no query exists in its scope.
        await self.call("saved","identity")
        bad=await self.call("saved","inline_result_send",operation_id="wrong",**args)
        self.assertEqual(bad["error"]["kind"],"inline_query_not_observed",bad)
        self.assertEqual(self.client.await_count,count)

    async def test_provider_ack_with_wrong_via_bot_is_not_confirmed(self):
        args=await self.query()
        self.prepare_send(via=909)
        result=await self.call("human","inline_result_send",operation_id="unknown",**args)
        self.assertEqual(result["outcome"],"outcome_unknown",result)
        self.assertEqual(result["error"]["reason"],"inline_message_identity_unconfirmed")
        count=self.client.await_count
        self.assertEqual(await self.call("human","inline_result_send",operation_id="unknown",**args),result)
        self.assertEqual(self.client.await_count,count)

    async def test_source_authority_applies_to_replay_and_send(self):
        args=await self.query()
        self.prepare_send()
        result=await self.call("human","inline_result_send",operation_id="inline",**args)
        self.assertTrue(result["ok"],result)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["inline_query_read","inline_result_send","operation"],peer_ids=[HUMAN.id])
        count=self.client.await_count
        for method,extra in (("inline_result_send",args),("operation",{})):
            denied=await self.call("human",method,operation_id="inline",**extra)
            self.assertEqual(denied["error"]["kind"],"authority_peer_denied",denied)
        self.assertEqual(self.client.await_count,count)

    async def test_scenario_can_select_observed_result(self):
        await self.query()
        self.prepare_send()
        query_response=self.client.return_value
        send=self.client.side_effect
        async def execute(req):
            if isinstance(req,functions.messages.GetInlineBotResultsRequest):
                return query_response
            return await send(req)
        self.client.side_effect=execute
        scope={**SCOPE,"target":"human"}
        plan={"run_id":"inline-scenario","steps":[
            step("query","inline_query_read",{"source_target":"probe","query":"find"},scope),
            step("choose","inline_result_send",{"source_target":"probe",
                "query_ref":ref("query","result","query_ref"),
                "result_ref":ref("query","result","results",0,"result_ref")},scope),
            step("assert","assert",{"actual":ref("choose","result","content_verified"),"equals":True}),
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)

    async def test_user_sent_inline_callback_and_existing_grants(self):
        args=await self.query()
        self.prepare_send()
        sent=await self.call("human","inline_result_send",operation_id="inline",**args)
        self.assertTrue(sent["ok"],sent)
        button=sent["result"]["buttons"][0][0]
        callback={"message_id":71,"row":0,"column":0,"callback_key":button["callback_key"]}
        calls=[]
        async def answer(req):
            self.assertIsInstance(req,functions.messages.GetBotCallbackAnswerRequest)
            self.assertEqual((req.peer.user_id,req.msg_id,req.data),(HUMAN.id,71,b"fixture"))
            calls.append(req)
            return types.messages.BotCallbackAnswer(cache_time=0,message="Confirmed")
        self.client.side_effect=answer
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["click","operation"],peer_ids=[HUMAN.id])
        denied=await self.call("human","click",operation_id="denied",**callback)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied",denied)
        self.assertFalse(calls)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        clicked=await self.call("human","click",operation_id="clicked",**callback)
        self.assertTrue(clicked["ok"],clicked)
        self.assertEqual(clicked["result"]["via_bot_id"],BOT.id)
        self.assertEqual(clicked["intent"]["via_bot_id"],BOT.id)
        self.assertEqual(await self.call("human","click",operation_id="clicked",**callback),clicked)
        self.assertEqual(len(calls),1)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["click","operation"],peer_ids=[HUMAN.id])
        for method,extra in (("click",callback),("operation",{})):
            denied=await self.call("human",method,operation_id="clicked",**extra)
            self.assertEqual(denied["error"]["kind"],"authority_peer_denied",denied)
        self.assertEqual(len(calls),1)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        self.client.get_messages.return_value.via_bot_id=None
        denied=await self.call("human","click",operation_id="not-inline",**callback)
        self.assertEqual(denied["error"]["kind"],"callback_message_mismatch",denied)
        self.assertEqual(len(calls),1)

    async def test_inline_callback_rechecks_via_identity_before_effect(self):
        await self.query()
        self.prepare_send()
        message=self.client.get_messages.return_value
        from telyx.telegram import serialize_message
        key=serialize_message(message,"main",101,HUMAN.id)["buttons"][0][0]["callback_key"]
        other=native_message(HUMAN,text="Answer")
        other.via_bot_id=909
        other.reply_markup=self.keyboard
        self.client.get_messages.side_effect=[message,other]
        count=self.client.await_count
        result=await self.call("human","click",operation_id="changed",message_id=71,row=0,column=0,callback_key=key)
        self.assertEqual(result["error"]["kind"],"button_identity_changed",result)
        self.assertEqual(self.client.await_count,count)

    async def test_explicit_expiry_is_provider_rejection(self):
        args=await self.query()
        self.prepare_send(failure=errors.InlineResultExpiredError(None))
        result=await self.call("human","inline_result_send",operation_id="expired",**args)
        self.assertEqual(result["outcome"],"provider_rejected",result)


del ContextTests


class RichInlineEvidenceTests(unittest.TestCase):
    def test_native_rich_blocks_match_and_differ(self):
        from telyx.native_inline import result_evidence,content_readback
        rich=types.RichMessage([types.PageBlockParagraph(types.TextPlain("Fixture"))],[],[])
        result=types.BotInlineResult("rich","article",types.BotInlineMessageRichMessage(rich),title="Fixture")
        evidence=result_evidence(result,12)
        self.assertEqual(evidence["native_rich_content"]["block_types"],["PageBlockParagraph"])
        message=native_message(HUMAN,text="")
        message.rich_message=rich
        self.assertTrue(content_readback(message,evidence)["content_verified"])
        message.rich_message=types.RichMessage([types.PageBlockParagraph(types.TextPlain("Different"))],[],[])
        self.assertFalse(content_readback(message,evidence)["content_verified"])
