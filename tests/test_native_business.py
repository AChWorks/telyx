# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Business and Quick Reply native workflows, using no live account."""
import copy
import unittest
from unittest.mock import Mock
from telethon import functions,types
from telyx.config import AccountAccess
from telyx.peers import peer_id
import test_peer_contexts
from test_peer_contexts import HUMAN,OTHER_CHANNEL,native_message
from test_chat_management import ACCOUNT
from test_native_interactions import STAMP,page,updates
from test_scenario import ref,step

class NativeBusinessTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_peer_contexts.ContextTests.asyncSetUp
    asyncTearDown=test_peer_contexts.ContextTests.asyncTearDown
    call=test_peer_contexts.ContextTests.call

    def fixture(self):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        self.client.is_connected=Mock(return_value=True)
        user=types.User(101,is_self=True,premium=True,access_hash=1)
        full=types.UserFull(101,types.PeerSettings(),types.PeerNotifySettings(),0,
            personal_channel_id=OTHER_CHANNEL.id,
            business_greeting_message=types.BusinessGreetingMessage(1,types.BusinessRecipients(users=[HUMAN.id,999]),7))
        shortcuts={}
        delivered={}
        calls=[]
        state={"next":0,"sent":100,"lost":False,"wrong":False,"effect":False}
        def inventory():
            return types.messages.QuickReplies([types.QuickReply(sid,row["name"],max(row["messages"]),len(row["messages"]))
                for sid,row in shortcuts.items()],[],[],[])
        async def get_messages(entity,ids=None,**kwargs):
            return [copy.deepcopy(delivered[i]) for i in ids]
        self.client.get_messages.side_effect=get_messages
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.users.GetFullUserRequest):
                if state["lost"] and state["effect"]:
                    raise ConnectionError("readback interrupted")
                return types.users.UserFull(copy.deepcopy(full),[],[user])
            if isinstance(req,functions.account.GetConnectedBotsRequest):
                return types.account.ConnectedBots([types.ConnectedBot(201,
                    types.BusinessBotRecipients(users=[HUMAN.id,999]),
                    types.BusinessBotRights(reply=True),device="private fixture")],
                    [types.User(201,bot=True,username="business_fixture",access_hash=7)])
            if isinstance(req,functions.messages.GetQuickRepliesRequest):
                return inventory()
            if isinstance(req,functions.messages.GetQuickReplyMessagesRequest):
                rows=shortcuts.get(req.shortcut_id,{}).get("messages",{})
                result=copy.deepcopy(list(rows.values()) if req.id is None else [
                    rows.get(i,types.MessageEmpty(i,types.PeerUser(101))) for i in req.id])
                if state["wrong"] and result and isinstance(result[0],types.Message):
                    result[0].quick_reply_shortcut_id+=1
                return page(result)
            if isinstance(req,functions.messages.CheckQuickReplyShortcutRequest):
                return True
            state["effect"]=True
            if isinstance(req,functions.account.UpdateBusinessWorkHoursRequest):
                full.business_work_hours=copy.deepcopy(req.business_work_hours)
            elif isinstance(req,functions.account.UpdateBusinessLocationRequest):
                full.business_location=types.BusinessLocation(req.address,
                    types.GeoPoint(req.geo_point.long,req.geo_point.lat,1) if req.geo_point else None) if req.address is not None else None
            elif isinstance(req,functions.account.UpdateBirthdayRequest):
                full.birthday=req.birthday
            elif isinstance(req,functions.messages.SendMessageRequest):
                selector=req.quick_reply_shortcut
                if isinstance(selector,types.InputQuickReplyShortcutId):
                    sid=selector.shortcut_id
                else:
                    sid=next((i for i,r in shortcuts.items() if r["name"]==selector.shortcut),None)
                    if sid is None:
                        sid=max(shortcuts,default=0)+1
                        shortcuts[sid]={"name":selector.shortcut,"messages":{}}
                state["next"]+=1
                mid=state["next"]
                msg=types.Message(mid,types.PeerUser(101),date=STAMP,message=req.message,out=True,
                    quick_reply_shortcut_id=sid,entities=req.entities)
                shortcuts[sid]["messages"][mid]=msg
                return updates(types.UpdateMessageID(mid,req.random_id),types.UpdateQuickReplyMessage(copy.deepcopy(msg)))
            elif isinstance(req,functions.messages.EditMessageRequest):
                msg=shortcuts[req.quick_reply_shortcut_id]["messages"][req.id]
                msg.message=req.message
                msg.entities=req.entities
                return updates(types.UpdateQuickReplyMessage(copy.deepcopy(msg)))
            elif isinstance(req,functions.messages.EditQuickReplyShortcutRequest):
                shortcuts[req.shortcut_id]["name"]=req.shortcut
            elif isinstance(req,functions.messages.ReorderQuickRepliesRequest):
                ordered={i:shortcuts[i] for i in req.order}
                shortcuts.clear()
                shortcuts.update(ordered)
            elif isinstance(req,functions.messages.DeleteQuickReplyMessagesRequest):
                for i in req.id:
                    del shortcuts[req.shortcut_id]["messages"][i]
                if not shortcuts[req.shortcut_id]["messages"]:
                    del shortcuts[req.shortcut_id]
                return updates()
            elif isinstance(req,functions.messages.DeleteQuickReplyShortcutRequest):
                del shortcuts[req.shortcut_id]
            elif isinstance(req,functions.messages.SendQuickReplyMessagesRequest):
                self.assertEqual(peer_id(req.peer),HUMAN.id)
                acks=[]
                for i,random_id in zip(req.id,req.random_id):
                    state["sent"]+=1
                    msg=copy.deepcopy(shortcuts[req.shortcut_id]["messages"][i])
                    msg.id=state["sent"]
                    msg.peer_id=types.PeerUser(HUMAN.id)
                    msg.quick_reply_shortcut_id=None
                    delivered[msg.id]=msg
                    acks.append(types.UpdateMessageID(msg.id,random_id))
                return updates(*acks)
            else:
                raise AssertionError(type(req))
            return True
        self.client.side_effect=native
        return shortcuts,delivered,calls,state

    async def account(self,method,**args):
        result=await self.core.dispatch(method,{**ACCOUNT,**args})
        self.assertTrue(result["ok"],result)
        return result["result"]

    async def test_profile_mutation_and_connection_projection(self):
        self.fixture()
        hours=await self.account("business_hours_set",operation_id="hours",hours={"timezone_id":"UTC","weekly_open":[{"start_minute":10000,"end_minute":10100},{"start_minute":0,"end_minute":60}]})
        self.assertEqual(hours["hours"]["weekly_open"],[{"start_minute":10000,"end_minute":10140}])
        location=await self.account("business_location_set",operation_id="location",location={"address":"Fixture address","latitude":1.0,"longitude":2.0})
        self.assertEqual(location["location"]["longitude"],2.0)
        birthday=await self.account("account_birthday_set",operation_id="birthday",birthday={"day":29,"month":2})
        self.assertEqual(birthday["birthday"]["day"],29)
        extended=await self.account("account_extended_profile_read")
        self.assertTrue(extended["premium"])
        self.assertEqual(extended["birthday"]["month"],2)
        self.assertIsNone((await self.account("business_hours_set",operation_id="clear-hours",hours=None))["hours"])
        self.assertIsNone((await self.account("business_location_set",operation_id="clear-location",location=None))["location"])
        self.assertIsNone((await self.account("account_birthday_set",operation_id="clear-birthday",birthday=None))["birthday"])
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",methods=["business_profile_read","business_connected_bots_list","account_extended_profile_read"],peer_ids=[HUMAN.id,201])
        profile=await self.account("business_profile_read")
        self.assertEqual(profile["greeting"]["recipients"]["recipient_peer_ids"],[HUMAN.id])
        bots=await self.account("business_connected_bots_list")
        self.assertEqual(bots["peers"][0]["recipients"]["recipient_peer_ids"],[HUMAN.id])
        self.assertNotIn("private fixture",str(bots))
        self.assertNotIn("access_hash",str(bots))
        self.assertNotIn(str(peer_id(OTHER_CHANNEL)),str(await self.account("account_extended_profile_read")))

    async def test_quick_reply_complete_lifecycle_and_delivery(self):
        shortcuts,delivered,calls,_=self.fixture()
        a=await self.account("quick_reply_append",operation_id="a",shortcut="hello",text="First")
        sid,mid=a["shortcut_id"],a["shortcut_message_id"]
        b=await self.account("quick_reply_append",operation_id="b",shortcut_id=sid,text="Second")
        c=await self.account("quick_reply_append",operation_id="c",shortcut="other",text="Other")
        read=await self.account("quick_reply_read",shortcut_id=sid)
        self.assertTrue(read["complete"])
        self.assertEqual(len(read["messages"]),2)
        self.assertNotIn("message_id",read["messages"][0])
        await self.account("quick_reply_edit",operation_id="edit",shortcut_id=sid,shortcut_message_id=mid,text="Edited")
        await self.account("quick_reply_rename",operation_id="rename",shortcut_id=sid,shortcut="renamed")
        ordered=await self.account("quick_reply_order",operation_id="order",order=[c["shortcut_id"],sid])
        self.assertEqual([row["shortcut_id"] for row in ordered["shortcuts"]],[c["shortcut_id"],sid])
        args={"operation_id":"deliver","shortcut_id":sid,"shortcut_message_ids":[b["shortcut_message_id"],mid]}
        sent=await self.call("human","quick_reply_send",**args)
        self.assertTrue(sent["ok"],sent)
        self.assertEqual([row["shortcut_message_id"] for row in sent["result"]["messages"]],args["shortcut_message_ids"])
        self.assertEqual(len(delivered),2)
        self.assertTrue((await self.call("human","quick_reply_send",**args))["ok"])
        self.assertEqual(len(delivered),2)
        await self.account("quick_reply_delete_messages",operation_id="delete-one",shortcut_id=sid,shortcut_message_ids=[mid])
        self.assertEqual(len(shortcuts[sid]["messages"]),1)
        await self.account("quick_reply_delete",operation_id="delete",shortcut_id=sid)
        self.assertNotIn(sid,shortcuts)

    async def test_unknown_effect_and_wrong_shortcut_fail_closed(self):
        shortcuts,delivered,calls,state=self.fixture()
        a=await self.account("quick_reply_append",operation_id="a",shortcut="hello",text="Fixture")
        state["wrong"]=True
        before=len(delivered)
        result=await self.call("human","quick_reply_send",operation_id="wrong",shortcut_id=a["shortcut_id"])
        self.assertFalse(result["ok"],result)
        self.assertEqual(len(delivered),before)
        state.update(wrong=False,lost=True,effect=False)
        request={**ACCOUNT,"operation_id":"lost","birthday":{"day":1,"month":1}}
        r=await self.core.dispatch("account_birthday_set",request)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual((await self.core.dispatch("account_birthday_set",request))["outcome"],"outcome_unknown")
        self.assertEqual(sum(isinstance(c,functions.account.UpdateBirthdayRequest) for c in calls),1)

    async def test_connected_account_and_peer_scenario(self):
        _,delivered,calls,_=self.fixture()
        plan={"run_id":"business-journey","steps":[
            step("create","quick_reply_append",{"shortcut":"fixture","text":"Template"},ACCOUNT),
            step("send","quick_reply_send",{"shortcut_id":ref("create","result","shortcut_id"),
                  "shortcut_message_ids":[ref("create","result","shortcut_message_id")]},{**ACCOUNT,"target":"human"}),
            step("delete","quick_reply_delete",{"shortcut_id":ref("create","result","shortcut_id")},ACCOUNT),
            step("check","assert",{"actual":ref("delete","result","absence_confirmed"),"equals":True}),
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(len(delivered),1)
        before=len(calls)
        self.assertTrue((await self.core.dispatch("scenario_run",plan))["ok"])
        self.assertEqual(len(calls),before)
