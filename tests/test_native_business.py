# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Business and Quick Reply native workflows, using no live account."""
import copy
import unittest
from unittest.mock import Mock
from hashlib import sha256
from test_media import CONTENT, CONTENT64, document, photo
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
            business_intro=types.BusinessIntro("Original","Fixture",types.Document(44,7,b"fixture",STAMP,"image/webp",10,2,[])),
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
        async def convert(stream,**options):
            self.assertEqual(stream.read(),CONTENT)
            return None,types.InputMediaUploadedDocument(types.InputFile(1,1,stream.name,""),
                "application/octet-stream",[]),False
        self.client._file_to_media.side_effect=convert
        def file_media():
            row=document()
            row.document.id=state.get("document_id",987)
            return row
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
            if isinstance(req,functions.channels.GetAdminedPublicChannelsRequest):
                self.assertTrue(req.for_personal)
                return types.messages.ChatsSlice(2,[OTHER_CHANNEL]) if state.get("partial") else types.messages.Chats([OTHER_CHANNEL])
            if isinstance(req,(functions.account.GetRecentEmojiStatusesRequest,
                               functions.account.GetDefaultEmojiStatusesRequest,
                               functions.account.GetCollectibleEmojiStatusesRequest)):
                return types.account.EmojiStatuses(1,[types.EmojiStatus(100)])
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
            elif isinstance(req,functions.account.UpdateBusinessIntroRequest):
                full.business_intro=(types.BusinessIntro(req.intro.title,req.intro.description,
                    full.business_intro.sticker if req.intro.sticker else None) if req.intro else None)
            elif isinstance(req,(functions.account.UpdateBusinessGreetingMessageRequest,
                                 functions.account.UpdateBusinessAwayMessageRequest)):
                message=req.message
                result=None
                if message:
                    recipients=types.BusinessRecipients(**{k:getattr(message.recipients,k)
                        for k in ("existing_chats","new_chats","contacts","non_contacts","exclude_selected")},
                        users=[u.user_id if isinstance(u,types.InputUser) else 101 for u in message.recipients.users or []])
                    if isinstance(req,functions.account.UpdateBusinessGreetingMessageRequest):
                        result=types.BusinessGreetingMessage(message.shortcut_id,recipients,message.no_activity_days)
                    else:
                        result=types.BusinessAwayMessage(message.shortcut_id,message.schedule,recipients,message.offline_only)
                field=("business_greeting_message" if isinstance(req,functions.account.UpdateBusinessGreetingMessageRequest)
                       else "business_away_message")
                setattr(full,field,result)
            elif isinstance(req,functions.account.UpdateEmojiStatusRequest):
                value=req.emoji_status
                if isinstance(value,types.InputEmojiStatusCollectible):
                    value=types.EmojiStatusCollectible(value.collectible_id,123,"Fixture","fixture",456,0,0,0,0,value.until)
                user.emoji_status=value
            elif isinstance(req,functions.account.UpdatePersonalChannelRequest):
                full.personal_channel_id=req.channel.channel_id if isinstance(req.channel,types.InputChannel) else None
            elif isinstance(req,(functions.messages.SendMessageRequest,functions.messages.SendMediaRequest)):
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
                if isinstance(req,functions.messages.SendMediaRequest):
                    media=req.media
                    if isinstance(media,types.InputMediaContact):
                        msg.media=types.MessageMediaContact(media.phone_number,media.first_name,media.last_name,media.vcard,0)
                    elif isinstance(media,types.InputMediaGeoPoint):
                        point=media.geo_point
                        msg.media=types.MessageMediaGeo(types.GeoPoint(point.long,point.lat,0,accuracy_radius=point.accuracy_radius))
                    elif isinstance(media,types.InputMediaUploadedDocument):
                        msg.media=file_media()
                    else:
                        raise AssertionError(type(media))
                shortcuts[sid]["messages"][mid]=msg
                return updates(types.UpdateMessageID(mid,req.random_id),types.UpdateQuickReplyMessage(copy.deepcopy(msg)))
            elif isinstance(req,functions.messages.EditMessageRequest):
                msg=shortcuts[req.quick_reply_shortcut_id]["messages"][req.id]
                msg.message=req.message
                msg.entities=req.entities
                if req.media is not None:
                    self.assertIsInstance(req.media,types.InputMediaUploadedDocument)
                    msg.media=file_media()
                ack=copy.deepcopy(msg)
                if state.get("wrong_media_ack"):
                    ack.media=photo()
                return updates(types.UpdateQuickReplyMessage(ack))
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

    async def test_connection_and_peer_lifecycle_with_native_readback(self):
        self.fixture()
        base=self.client.side_effect
        bot=types.User(201,bot=True,bot_business=True,username="business_fixture",access_hash=7)
        other=types.User(203,bot=True,bot_business=True,username="other_fixture",access_hash=8)
        recipient=types.User(999,first_name="Fixture",access_hash=9)
        existing=self.client.get_entity.side_effect
        self.client.get_entity.side_effect=lambda mid:{201:bot,203:other,999:recipient}.get(mid) or existing(mid)
        connections={}
        paused=False
        peer_bot=None
        effects=[]
        lost=False
        async def provider(req):
            nonlocal paused,peer_bot
            if isinstance(req,functions.account.GetConnectedBotsRequest):
                if lost and effects:
                    raise ConnectionError()
                return types.account.ConnectedBots(list(connections.values()),[bot,other])
            if isinstance(req,functions.account.UpdateConnectedBotRequest):
                effects.append(req)
                bytes(req)
                mid=req.bot.user_id
                if req.deleted:
                    connections.pop(mid,None)
                else:
                    # Telegram may replace a previous connection.
                    r=req.recipients
                    recipients=types.BusinessBotRecipients(**{k:getattr(r,k)
                        for k in ("existing_chats","new_chats","contacts","non_contacts","exclude_selected")},
                        users=[u.user_id for u in r.users or []],exclude_users=[u.user_id for u in r.exclude_users or []])
                    connections.clear()
                    connections[mid]=types.ConnectedBot(mid,recipients,req.rights)
                return updates()
            if isinstance(req,functions.messages.GetPeerSettingsRequest):
                self.assertEqual(peer_id(req.peer),HUMAN.id)
                return types.messages.PeerSettings(types.PeerSettings(business_bot_id=peer_bot,
                    business_bot_paused=paused,business_bot_can_reply=not paused and peer_bot is not None,
                    business_bot_manage_url="https://example.invalid/private"),[],[])
            if isinstance(req,functions.account.ToggleConnectedBotPausedRequest):
                self.assertEqual(peer_id(req.peer),HUMAN.id)
                paused=req.paused
                effects.append(req)
                return True
            if isinstance(req,functions.account.DisablePeerConnectedBotRequest):
                self.assertEqual(peer_id(req.peer),HUMAN.id)
                peer_bot=None
                paused=False
                effects.append(req)
                return True
            return await base(req)
        self.client.side_effect=provider
        value={"rights":{"reply":True,"read_messages":True},"recipients":{
            "contacts":True,"recipient_peer_ids":[HUMAN.id],"excluded_peer_ids":[999]}}
        args={**ACCOUNT,"operation_id":"connect","bot_id":201,"connection":value}
        created=await self.core.dispatch("business_connection_set",args)
        self.assertTrue(created["ok"],created)
        self.assertTrue(created["result"]["connection"]["rights"]["read_messages"])
        self.assertEqual(created["result"]["connection"]["recipients"]["excluded_peer_ids"],[999])
        self.assertEqual(await self.core.dispatch("business_connection_set",args),created)
        self.assertEqual(len(effects),1)
        same=await self.account("business_connection_set",operation_id="same",bot_id=201,connection=value)
        self.assertEqual(same["transition"],"already_in_requested_state")
        self.assertEqual(len(effects),1)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["business_connection_set","account_operation"],peer_ids=[201,203,HUMAN.id])
        denied=await self.core.dispatch("business_connection_set",{**ACCOUNT,
            "operation_id":"remove-denied","bot_id":201,"connection":None})
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied",denied)
        retained=await self.core.dispatch("account_operation",{**ACCOUNT,"operation_id":"connect"})
        self.assertEqual(retained["error"]["kind"],"authority_peer_denied",retained)
        self.assertEqual(len(effects),1)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        replacement=await self.account("business_connection_set",operation_id="replace",bot_id=203,connection=value)
        self.assertEqual(replacement["removed_bot_ids"],[201])
        peer_bot=203
        state=await self.account("business_peer_read",peer_id=HUMAN.id)
        self.assertNotIn("private",str(state))
        self.assertEqual(state["bot_id"],203)
        for action,expected in (("pause",True),("resume",False)):
            changed=await self.account("business_peer_set",operation_id=action,peer_id=HUMAN.id,action=action)
            self.assertEqual(changed["paused"],expected)
        disabled=await self.account("business_peer_set",operation_id="disable",peer_id=HUMAN.id,action="disable")
        self.assertIsNone(disabled["bot_id"])
        removed=await self.account("business_connection_set",operation_id="remove",bot_id=203,connection=None)
        self.assertIsNone(removed["connection"])
        self.assertEqual((await self.account("business_connected_bots_list"))["peers"],[])

    async def test_connection_unknown_effect_and_scope_replay(self):
        self.fixture()
        native=self.client.side_effect
        bot=types.User(201,bot=True,bot_business=True,access_hash=7)
        resolver=self.client.get_entity.side_effect
        self.client.get_entity.side_effect=lambda mid:bot if mid==201 else resolver(mid)
        effects=[]
        async def provider(req):
            if isinstance(req,functions.account.GetConnectedBotsRequest):
                if effects:
                    raise ConnectionError("lost readback")
                return types.account.ConnectedBots([],[])
            if isinstance(req,functions.account.UpdateConnectedBotRequest):
                effects.append(req)
                bytes(req)
                return updates()
            return await native(req)
        self.client.side_effect=provider
        args={**ACCOUNT,"operation_id":"lost-connection","bot_id":201,
              "connection":{"rights":{"reply":True},"recipients":{"recipient_peer_ids":[HUMAN.id]}}}
        result=await self.core.dispatch("business_connection_set",args)
        self.assertEqual(result["outcome"],"outcome_unknown",result)
        self.assertEqual(result["progress"]["affected_peer_ids"],sorted([201,HUMAN.id]))
        replay=await self.core.dispatch("business_connection_set",args)
        self.assertEqual(replay,result)
        self.assertEqual(len(effects),1)

    async def test_intro_automation_and_profile_controls(self):
        shortcuts,_,calls,state=self.fixture()
        sid=(await self.account("quick_reply_append",operation_id="template",shortcut="hello",text="Fixture"))["shortcut_id"]
        intro=await self.account("business_intro_set",operation_id="intro",intro={"title":"Welcome","description":"Fixture"})
        self.assertEqual(intro["intro"]["title"],"Welcome")
        self.assertEqual(intro["intro"]["sticker_document_id"],44)
        removed=await self.account("business_intro_set",operation_id="intro-remove-sticker",intro={"title":"Welcome","description":"Fixture","keep_sticker":False})
        self.assertIsNone(removed["intro"]["sticker_document_id"])
        self.assertIsNone((await self.account("business_intro_set",operation_id="intro-clear",intro=None))["intro"])
        recipients={"recipient_peer_ids":[HUMAN.id],"contacts":True}
        greeting=await self.account("business_greeting_set",operation_id="greeting",
                     greeting={"shortcut_id":sid,"recipients":recipients,"no_activity_days":14})
        self.assertEqual(greeting["greeting"]["recipients"]["recipient_peer_ids"],[HUMAN.id])
        self.assertEqual(greeting["greeting"]["no_activity_days"],14)
        for kind in ("always","outside_work_hours","custom"):
            schedule={"kind":kind}
            if kind=="custom":schedule.update(start="2027-01-01T01:00:00+01:00",end="2027-01-02T00:00:00Z")
            args={"operation_id":"away-"+kind,"away":{"shortcut_id":sid,"recipients":recipients,"schedule":schedule,"offline_only":True}}
            actual=await self.account("business_away_set",**args)
            self.assertEqual(actual["away"]["schedule"]["kind"],kind)
            self.assertTrue(actual["away"]["offline_only"])
            if kind=="custom":self.assertEqual(actual["away"]["schedule"]["start"],"2027-01-01T00:00:00+00:00")
        self.assertIsNone((await self.account("business_away_set",operation_id="away-clear",away=None))["away"])
        self.assertIsNone((await self.account("business_greeting_set",operation_id="greeting-clear",greeting=None))["greeting"])
        self.assertEqual((await self.account("account_emoji_status_list",kind="default"))["statuses"][0]["document_id"],100)
        status=await self.account("account_emoji_status_set",operation_id="emoji",emoji_status={"kind":"document","document_id":100})
        self.assertEqual(status["emoji_status"]["document_id"],100)
        status=await self.account("account_emoji_status_set",operation_id="collectible",emoji_status={"kind":"collectible","collectible_id":88})
        self.assertEqual(status["emoji_status"]["collectible_id"],88)
        self.assertIsNone((await self.account("account_emoji_status_set",operation_id="emoji-clear",emoji_status=None))["emoji_status"])
        inventory=await self.account("account_personal_channels_list")
        mid=peer_id(OTHER_CHANNEL)
        self.assertEqual(inventory["peers"][0]["marked_id"],mid)
        state["partial"]=True
        self.assertFalse((await self.account("account_personal_channels_list"))["complete"])
        state["partial"]=False
        # Current selection is already requested, then explicitly clear and restore.
        self.assertEqual((await self.account("account_personal_channel_set",operation_id="already",personal_channel_id=mid))["transition"],"already_in_requested_state")
        self.assertIsNone((await self.account("account_personal_channel_set",operation_id="channel-clear",personal_channel_id=None))["personal_channel_id"])
        self.assertEqual((await self.account("account_personal_channel_set",operation_id="channel",personal_channel_id=mid))["personal_channel_id"],mid)
        self.assertFalse(any(isinstance(c,functions.account.UpdateBusinessGreetingMessageRequest) and c.message and c.message.shortcut_id!=sid for c in calls))

    async def test_automation_scope_and_unavailable_shortcut(self):
        _,_,calls,_=self.fixture()
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",methods=["business_greeting_set","account_personal_channel_set","account_personal_channels_list"],peer_ids=[HUMAN.id])
        result=await self.core.dispatch("business_greeting_set",{**ACCOUNT,"operation_id":"clear-denied","greeting":None})
        self.assertEqual(result["error"]["kind"],"authority_peer_denied")
        result=await self.core.dispatch("account_personal_channel_set",{**ACCOUNT,"operation_id":"channel-denied","personal_channel_id":None})
        self.assertEqual(result["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.account("account_personal_channels_list"))["peers"],[])
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        result=await self.core.dispatch("business_greeting_set",{**ACCOUNT,"operation_id":"missing",
            "greeting":{"shortcut_id":999,"recipients":{},"no_activity_days":7}})
        self.assertEqual(result["error"]["kind"],"quick_reply_shortcut_unavailable")
        self.assertFalse(any(isinstance(c,(functions.account.UpdateBusinessGreetingMessageRequest,
                                            functions.account.UpdatePersonalChannelRequest)) for c in calls))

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

    async def test_rich_quick_reply_payload_creation_and_exact_delivery(self):
        shortcuts,delivered,calls,_=self.fixture()
        contact={"kind":"contact","first_name":"Synthetic fixture","phone_number":"12345"}
        place={"kind":"location","latitude":1.0,"longitude":2.0}
        args={**ACCOUNT,"operation_id":"rich-contact","shortcut":"rich","payload":contact}
        first=await self.core.dispatch("quick_reply_append_payload",args)
        self.assertTrue(first["ok"],first)
        self.assertTrue(first["result"]["payload_verified"])
        self.assertEqual(await self.core.dispatch("quick_reply_append_payload",args),first)
        sid=first["result"]["shortcut_id"]
        second=await self.account("quick_reply_append_payload",operation_id="rich-location",shortcut_id=sid,payload=place)
        self.assertTrue(second["payload_verified"])
        read=await self.account("quick_reply_read",shortcut_id=sid)
        self.assertTrue(read["complete"])
        self.assertEqual([m["payload"]["kind"] for m in read["messages"]],["contact","location"])
        self.assertNotIn("12345",str(read))
        sent=await self.call("human","quick_reply_send",operation_id="rich-deliver",shortcut_id=sid)
        self.assertTrue(sent["ok"],sent)
        self.assertEqual(len(delivered),2)
        self.assertEqual(sum(isinstance(c,functions.messages.SendMediaRequest) for c in calls),2)
        plan={"run_id":"rich-quick-reply","steps":[
            step("fixture","fixture",{"value":{"phone":"12345"}},None),
            step("template","quick_reply_append_payload",{"shortcut":"scenario_rich","payload":
                {"kind":"contact","first_name":"Fixture","phone_number":ref("fixture","result","phone")}},ACCOUNT)]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)

    async def test_quick_reply_file_inline_and_scoped_artifact_replace_deliver(self):
        shortcuts,delivered,calls,state=self.fixture()
        args={"operation_id":"file","shortcut":"file_fixture","filename":"fixture.bin",
              "content_base64":CONTENT64,"caption":"first","force_document":True}
        r=await self.core.dispatch("quick_reply_append_media",{**ACCOUNT,**args})
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("quick_reply_append_media",{**ACCOUNT,**args}),r)
        sid=r["result"]["shortcut_id"]; mid=r["result"]["shortcut_message_id"]
        ref={"sha256":sha256(CONTENT).hexdigest(),"size":len(CONTENT)}
        self.assertTrue((await self.call("human","artifact_put",artifact=ref,offset=0,content_base64=CONTENT64))["ok"])
        state["document_id"]=9881
        replace={**ACCOUNT,"operation_id":"replace-template","shortcut_id":sid,"shortcut_message_id":mid,
                 "filename":"fixture.bin","artifact":ref,"artifact_source":{"target":"human"},
                 "caption":"second","force_document":True}
        result=await self.core.dispatch("quick_reply_edit_media",replace)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["template"]["media"]["kind"],"document")
        self.assertEqual(shortcuts[sid]["messages"][mid].media.document.id,9881)
        self.assertEqual(result["intent"]["content_sha256"],ref["sha256"])
        self.assertEqual(result["intent"]["artifact_source"],{"target":"human"})
        await self.account("quick_reply_edit",operation_id="caption",shortcut_id=sid,shortcut_message_id=mid,text="final")
        sent=await self.call("human","quick_reply_send",operation_id="deliver-file",shortcut_id=sid)
        self.assertTrue(sent["ok"],sent)
        self.assertEqual(delivered[sent["result"]["messages"][0]["message_id"]].media.document.id,9881)
        self.assertTrue((await self.call("human","artifact_delete",artifact=ref))["ok"])
        self.assertEqual(await self.core.dispatch("quick_reply_edit_media",replace),result)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["quick_reply_edit_media","account_operation","account_operation_list"],peer_ids=[peer_id(OTHER_CHANNEL)])
        self.assertEqual((await self.core.dispatch("quick_reply_edit_media",replace))["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.core.dispatch("account_operation",{**ACCOUNT,"operation_id":"replace-template"}))["error"]["kind"],"authority_peer_denied")
        listed=await self.core.dispatch("account_operation_list",{**ACCOUNT,"action":"quick_reply_edit_media"})
        self.assertEqual(listed["result"]["operations"],[])

    async def test_quick_reply_file_wrong_source_and_readback(self):
        shortcuts,delivered,calls,state=self.fixture()
        ref={"sha256":sha256(CONTENT).hexdigest(),"size":len(CONTENT)}
        self.assertTrue((await self.call("human","artifact_put",artifact=ref,offset=0,content_base64=CONTENT64))["ok"])
        args={**ACCOUNT,"operation_id":"bad-source","shortcut":"file_fixture","filename":"fixture.bin",
              "artifact":ref,"artifact_source":{"target":"channel"},"force_document":True}
        bad=await self.core.dispatch("quick_reply_append_media",args)
        self.assertEqual(bad["error"]["kind"],"artifact_incomplete")
        self.assertFalse(shortcuts)
        a=await self.account("quick_reply_append_media",operation_id="new",shortcut="file_fixture",
                filename="fixture.bin",content_base64=CONTENT64,force_document=True)
        state["wrong_media_ack"]=True
        edit={**ACCOUNT,"operation_id":"wrong-edit","shortcut_id":a["shortcut_id"],
            "shortcut_message_id":a["shortcut_message_id"],"filename":"fixture.bin","content_base64":CONTENT64,
            "caption":"new","force_document":True}
        r=await self.core.dispatch("quick_reply_edit_media",edit)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["error"]["reason"],"quick_reply_media_identity_mismatch")
        self.assertEqual(await self.core.dispatch("quick_reply_edit_media",edit),r)

    async def test_quick_reply_scoped_artifact_composed_scenario(self):
        shortcuts,delivered,calls,state=self.fixture()
        ref_value={"sha256":sha256(CONTENT).hexdigest(),"size":len(CONTENT)}
        self.assertTrue((await self.call("human","artifact_put",artifact=ref_value,offset=0,content_base64=CONTENT64))["ok"])
        plan={"run_id":"file-quick-reply-scenario","steps":[
            step("fixture","fixture",{"value":{"target":"human","artifact":ref_value}},None),
            step("template","quick_reply_append_media",{"shortcut":"file_scenario","filename":"fixture.bin",
                "artifact":ref("fixture","result","artifact"),
                "artifact_source":{"target":ref("fixture","result","target")},"force_document":True},ACCOUNT),
            step("send","quick_reply_send",{"shortcut_id":ref("template","result","shortcut_id")},{**ACCOUNT,"target":"human"}),
            step("delete","quick_reply_delete",{"shortcut_id":ref("template","result","shortcut_id")},ACCOUNT)]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual(shortcuts,{})
        self.assertEqual(len(delivered),1)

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
