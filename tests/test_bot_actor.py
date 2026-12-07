# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import copy
import json
import base64
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
from telyx.peers import NativePeer,ResolvedNativePeer
from telyx.native_bot_membership import ADMIN_FIELDS,PERMISSION_FIELDS,effective_admin,effective_permissions

from telyx.config import AccountAccess, TelyxError
from telyx.store import encode
from fixture_core import SCOPE
from test_lifecycle import LifecycleFixture


class BotActorTests(LifecycleFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.secret=self.token()
        self.mid=self.provider.bots["synthetic_bot"]
        self.account=self.core.accounts["alice"]
        self.account.ai_access=AccountAccess(mode="full_management")
        self.calls=[]
        self.messages={}
        self.updates=[]
        self.offset_calls=[]
        self.ack_response_lost=False
        self.poll_entered=asyncio.Event()
        self.poll_release=None
        self.uploads=[]
        self.restricted=False
        self.added=[]
        self.reject=None
        self.bad_reply=False
        self.invoice_fault=None
        self.paid_media_fault=None
        self.star_transactions={}
        self.checkout_fault=False
        self.readback_failure=False
        self.business_owner=405
        self.business_enabled=True
        self.native_id=30
        self.transfer_partial=False
        self.album_fault=None
        self.destination_bot_id=707
        self.member_states={}
        self.default_permissions={}
        self.member_read_error=False
        original=self.provider.api
        def make_api(token,network,timeout):
            fallback=original(token,network,timeout)
            async def call(method,**params):
                self.calls.append((method,copy.deepcopy(params)))
                if method==self.reject:
                    raise TelyxError("provider_rejected",provider_code=400)
                if method=="getChat":
                    return {"id":params["chat_id"],"type":"supergroup" if params["chat_id"]<0 else "private",
                            "first_name":"Fixture","username":"destination_fixture","permissions":self.default_permissions}
                if method=="getChatMember":
                    if self.member_read_error:
                        raise TelyxError("provider_rejected",provider_code=400)
                    return copy.deepcopy(self.member_states.get((params["chat_id"],params["user_id"]),
                           {"user":{"id":params["user_id"]},"status":"administrator","can_delete_messages":True}))
                if method in ("answerChatJoinRequestQuery","sendChatJoinRequestWebApp"):
                    return True
                if method=="setChatPermissions":
                    self.default_permissions=effective_permissions(params["permissions"],params["use_independent_chat_permissions"])
                    return True
                if method in ("approveChatJoinRequest","declineChatJoinRequest","promoteChatMember","restrictChatMember",
                              "banChatMember","unbanChatMember","setChatMemberTag","setChatAdministratorCustomTitle"):
                    key=(params["chat_id"],params["user_id"])
                    member=self.member_states.setdefault(key,{"user":{"id":params["user_id"]},"status":"member"})
                    if method=="promoteChatMember":
                        rights=effective_admin({k:params[k] for k in ADMIN_FIELDS})
                        member={"user":member["user"],"status":"administrator" if any(rights.values()) else "member"}
                        if member["status"]=="administrator":
                            member.update(rights)
                    elif method=="restrictChatMember":
                        rights=effective_permissions(params["permissions"],params["use_independent_chat_permissions"])
                        member={"user":member["user"],"status":"member" if all(rights.values()) else "restricted"}
                        if member["status"]=="restricted":
                            member.update(rights,is_member=True,until_date=params.get("until_date",0))
                    elif method=="banChatMember":
                        member={"user":member["user"],"status":"kicked","until_date":params.get("until_date",0)}
                    elif method=="unbanChatMember":
                        if member["status"]=="kicked" or not params["only_if_banned"]:
                            member={"user":member["user"],"status":"left"}
                    elif method=="approveChatJoinRequest":
                        member={"user":member["user"],"status":"member"}
                    elif method=="declineChatJoinRequest":
                        member={"user":member["user"],"status":"left"}
                    elif method=="setChatMemberTag":
                        member["tag"]=params["tag"]
                    else:
                        member["custom_title"]=params["custom_title"]
                    self.member_states[key]=member
                    return True
                if method=="getBusinessConnection":
                    return {"id":params["business_connection_id"],"user":{"id":self.business_owner},
                            "user_chat_id":self.business_owner,"is_enabled":self.business_enabled,
                            "rights":{"can_reply":True}}
                if method=="getUpdates":
                    self.assertNotIn("allowed_updates",params)
                    if params.get("timeout") and self.poll_release is not None:
                        self.poll_entered.set()
                        await self.poll_release.wait()
                    if "offset" in params:
                        self.offset_calls.append(params["offset"])
                        self.updates=[row for row in self.updates if row["update_id"]>=params["offset"]]
                        if self.ack_response_lost:
                            raise TelyxError("outcome_unknown")
                    return copy.deepcopy(self.updates[:params.get("limit",100)])
                if method in ("editMessageText","editMessageCaption","editMessageReplyMarkup","editMessageMedia") and "inline_message_id" in params:
                    return True
                if method.startswith("editEphemeralMessage") or method in (
                        "deleteEphemeralMessage","closeForumTopic","reopenForumTopic","deleteForumTopic","unpinAllForumTopicMessages"):
                    return True
                if "ephemeral_message_parameters" in params:
                    route=params["ephemeral_message_parameters"]
                    self.native_id+=1
                    row={"message_id":0,"ephemeral_message_id":self.native_id,
                        "chat":{"id":params.get("chat_id",-1000000000101),"type":"supergroup"},
                        "receiver_user":{"id":999 if self.bad_reply else route.get("receiver_user_id",101)},
                        "from":{"id":self.mid}}
                    if "text" in params:
                        row["text"]=params["text"]
                    if "rich_message" in params:
                        row["rich_message"]={"blocks":params["rich_message"].get("blocks",[{"type":"paragraph","text":"parsed"}])}
                    if "reply_parameters" in params:
                        row["reply_to_message"]={"message_id":0,"chat":row["chat"],
                            "receiver_user":row["receiver_user"],
                            "ephemeral_message_id":params["reply_parameters"]["ephemeral_message_id"]}
                    if "reply_markup" in params:
                        row["reply_markup"]=params["reply_markup"]
                    if "entities" in params:
                        row["entities"]=params["entities"]
                    return row
                if method=="sendLivePhoto" or (method=="editMessageMedia" and params.get("media",{}).get("type")=="live_photo"):
                    self.native_id+=1
                    data=params if method=="sendLivePhoto" else params["media"]
                    static={"file_unique_id":"static-fixture","file_id":"not-in-projection","width":100,"height":100}
                    row={"message_id":params.get("message_id",self.native_id),
                         "chat":{"id":params["chat_id"],"type":"private"},"from":{"id":self.mid},
                         "photo":[static],"live_photo":{"file_unique_id":"motion-fixture","file_id":"not-in-projection",
                         "photo":[static],"duration":2,"width":100,"height":100},"caption":data.get("caption","")}
                    if "caption_entities" in data:
                        row["caption_entities"]=data["caption_entities"]
                    return row
                if method in ("sendWidget","sendSharedWidget"):
                    self.native_id+=1
                    widget={"html":params.get("html","<p>Fixture</p>")}
                    if params.get("is_shared") or method=="sendSharedWidget":
                        widget["id"]=params.get("widget_id","shared-fixture")
                    for k in ("public_data","chat_data","width","height"):
                        if k in params:
                            widget[k]=params[k]
                    value={"message_id":self.native_id,
                        "chat":{"id":params["chat_id"],"type":"private"},"from":{"id":self.mid},
                        "widget":widget}
                    if "caption" in params:
                        value["caption"]=params["caption"]
                    if "message_thread_id" in params:
                        value["message_thread_id"]=params["message_thread_id"]
                    return value
                if method in ("answerWidgetQuery","editMessageWidgetData","editSharedWidgetData"):
                    return True
                if method=="answerGuestQuery":
                    return {"inline_message_id":"guest-result"}
                if method in ("sendMessageDraft","sendRichMessageDraft","editForumTopic"):
                    return True
                if method=="createForumTopic":
                    return {"message_thread_id":70,"name":params["name"],"icon_color":7322096}
                if method=="sendRichMessage" or method=="editMessageText" and "rich_message" in params:
                    self.native_id+=1
                    value={"message_id":params.get("message_id",self.native_id),
                           "chat":{"id":params["chat_id"],"type":"private"},"from":{"id":self.mid},
                           "rich_message":{"blocks":params["rich_message"].get("blocks",[{"type":"paragraph","text":"parsed"}])}}
                    if "message_thread_id" in params:
                        value["message_thread_id"]=params["message_thread_id"]
                    if "reply_markup" in params:
                        value["reply_markup"]=params["reply_markup"]
                    return value
                if method=="getMyStarBalance":
                    return {"amount":17,"nanostar_amount":250000001}
                if method=="getStarTransactions":
                    return copy.deepcopy(self.star_transactions)
                if method=="sendPaidMedia":
                    self.native_id+=1
                    row={"message_id":self.native_id,"chat":{"id":params["chat_id"],"type":"private"},
                         "from":{"id":self.mid},"caption":params.get("caption",""),
                         "paid_media":{"star_count":params["star_count"],"paid_media":[
                             {"type":"preview","width":100,"height":100} for item in params["media"]]}}
                    for k in ("caption_entities","reply_markup","show_caption_above_media"):
                        if k in params:
                            row[k]=params[k]
                    if "business_connection_id" in params:
                        row.update(business_connection_id=params["business_connection_id"],
                                   sender_business_bot={"id":self.mid},**{"from":{"id":self.business_owner}})
                    if "message_thread_id" in params:
                        row["message_thread_id"]=params["message_thread_id"]
                    if "reply_parameters" in params:
                        row["reply_to_message"]={"message_id":params["reply_parameters"]["message_id"],"chat":row["chat"]}
                    if self.paid_media_fault=="amount":
                        row["paid_media"]["star_count"]+=1
                    if self.paid_media_fault=="lost":
                        raise TelyxError("outcome_unknown")
                    return row
                if method=="sendInvoice":
                    self.native_id+=1
                    invoice={key:params[key] for key in ("title","description","currency")}
                    invoice["total_amount"]=sum(x["amount"] for x in params["prices"])
                    invoice["start_parameter"]=params.get("start_parameter","")
                    if self.invoice_fault=="amount":
                        invoice["total_amount"]+=1
                    if self.invoice_fault=="start":
                        invoice["start_parameter"]="other"
                    value={"message_id":self.native_id,"chat":{"id":params["chat_id"],"type":"private"},
                           "from":{"id":self.mid},"invoice":invoice}
                    if "message_thread_id" in params:
                        value["message_thread_id"]=params["message_thread_id"]
                    if "reply_parameters" in params:
                        value["reply_to_message"]={"message_id":params["reply_parameters"]["message_id"],"chat":value["chat"]}
                    if "direct_messages_topic_id" in params:
                        value["chat"]["type"]="supergroup"
                        value["direct_messages_topic"]={"topic_id":params["direct_messages_topic_id"],"user":{"id":707}}
                    self.messages[(params["chat_id"],self.native_id)]=value
                    return value
                if method=="answerPreCheckoutQuery":
                    if self.checkout_fault:
                        raise TelyxError("outcome_unknown",method=method)
                    return True
                if method in ("sendMessage","editMessageText"):
                    if method=="sendMessage":
                        self.native_id+=1
                    mid=params.get("message_id",self.native_id)
                    native_chat=self.destination_bot_id if isinstance(params["chat_id"],str) else params["chat_id"]
                    value={"message_id":mid,"chat":{"id":native_chat,"type":"private"},
                           "from":{"id":self.mid},"text":params["text"]}
                    if "business_connection_id" in params:
                        value.update(business_connection_id=params["business_connection_id"],
                            sender_business_bot={"id":self.mid},**{"from":{"id":self.business_owner}})
                    if "message_thread_id" in params:
                        value["message_thread_id"]=params["message_thread_id"]
                    if "reply_parameters" in params:
                        value["reply_to_message"]={"message_id":params["reply_parameters"]["message_id"],
                                                   "chat":value["chat"]}
                    if "entities" in params:
                        value["entities"]=params["entities"]
                    if "reply_markup" in params:
                        value["reply_markup"]=params["reply_markup"]
                    if "direct_messages_topic_id" in params:
                        value["chat"]["type"]="supergroup"
                        value["direct_messages_topic"]={"topic_id":params["direct_messages_topic_id"],"user":{"id":707}}
                    if "message_effect_id" in params:
                        value["effect_id"]=params["message_effect_id"]
                    if "protect_content" in params:
                        value["has_protected_content"]=params["protect_content"]
                    if "link_preview_options" in params:
                        value["link_preview_options"]=params["link_preview_options"]
                    reply=params.get("reply_parameters",{})
                    if "quote" in reply:
                        value["quote"]={"text":reply["quote"],"position":reply.get("quote_position",0),
                                        "entities":reply.get("quote_entities",[])}
                    self.messages[(params["chat_id"],mid)]=copy.deepcopy(value)
                    if self.bad_reply:
                        value["chat"]["id"]=999
                    return value
                if method in ("sendContact","sendLocation","sendVenue","sendDice","editMessageLiveLocation","stopMessageLiveLocation"):
                    self.native_id+=1
                    row={"message_id":self.native_id,"chat":{"id":params["chat_id"],"type":"private"},
                         "from":{"id":self.mid}}
                    if "business_connection_id" in params:
                        row.update(business_connection_id=params["business_connection_id"],
                            sender_business_bot={"id":self.mid},**{"from":{"id":self.business_owner}})
                    if "message_thread_id" in params:
                        row["message_thread_id"]=params["message_thread_id"]
                    if "reply_parameters" in params:
                        row["reply_to_message"]={"message_id":params["reply_parameters"]["message_id"],"chat":row["chat"]}
                    if "reply_markup" in params:
                        row["reply_markup"]=params["reply_markup"]
                    if method=="sendContact":
                        row["contact"]={key:params[key] for key in ("phone_number","first_name","last_name","vcard")}
                    elif method=="sendDice":
                        row["dice"]={"emoji":params["emoji"],"value":4}
                    elif method=="sendVenue":
                        row["venue"]={**{k:params[k] for k in ("title","address","foursquare_id","foursquare_type",
                            "google_place_id","google_place_type") if k in params},
                            "location":{k:params[k] for k in ("latitude","longitude")}}
                        row["location"]=row["venue"]["location"]
                    elif method=="stopMessageLiveLocation":
                        row=copy.deepcopy(self.messages[(params["chat_id"],params["message_id"])])
                        for key in ("live_period","heading","proximity_alert_radius"):
                            row["location"].pop(key,None)
                    else:
                        row["location"]={key:params[key] for key in ("latitude","longitude","horizontal_accuracy",
                            "live_period","heading","proximity_alert_radius") if key in params}
                        if method=="editMessageLiveLocation":
                            original=self.messages[(params["chat_id"],params["message_id"])]
                            row["message_id"]=params["message_id"]
                            row["location"]={**original["location"],**row["location"]}
                    self.messages[(params["chat_id"],row["message_id"])]=copy.deepcopy(row)
                    return row
                if method in ("forwardMessage","copyMessage","forwardMessages","copyMessages"):
                    source=params.get("message_ids",[params.get("message_id")])
                    if self.transfer_partial and len(source)>1:
                        source=source[:-1]
                    rows=[]
                    for mid in source:
                        original=self.messages[(params["from_chat_id"],mid)]
                        self.native_id+=1
                        value=copy.deepcopy(original)
                        value.update(message_id=self.native_id,chat={"id":params["chat_id"],"type":"private"},**{"from":{"id":self.mid}})
                        if method.startswith("forward"):
                            value["forward_origin"]={"type":"user","sender_user":{"id":self.mid},"date":1}
                        if "message_thread_id" in params:
                            value["message_thread_id"]=params["message_thread_id"]
                        self.messages[(params["chat_id"],self.native_id)]=copy.deepcopy(value)
                        rows.append(value if method=="forwardMessage" else {"message_id":self.native_id})
                    return rows[0] if method in ("forwardMessage","copyMessage") else rows
                if method=="sendPoll":
                    self.native_id+=1
                    poll={"id":"poll-"+str(self.native_id),"question":params["question"],
                          "options":[{**item,"voter_count":0} for item in params["options"]],
                          "is_closed":False,"is_anonymous":params["is_anonymous"],
                          "allows_multiple_answers":params["allows_multiple_answers"],"type":params["type"],
                          "total_voter_count":0}
                    for key in ("correct_option_ids","explanation","explanation_entities","question_entities","open_period","close_date"):
                        if key in params:
                            poll[key]=params[key]
                    value={"message_id":self.native_id,"chat":{"id":params["chat_id"],"type":"private"},
                           "from":{"id":self.mid},"poll":poll}
                    if "reply_markup" in params:
                        value["reply_markup"]=params["reply_markup"]
                    self.messages[(params["chat_id"],self.native_id)]=copy.deepcopy(value)
                    return value
                if method=="stopPoll":
                    poll=self.messages[(params["chat_id"],params["message_id"])]["poll"]
                    poll["is_closed"]=True
                    return copy.deepcopy(poll)
                if method in ("editMessageCaption","editMessageReplyMarkup"):
                    value=self.messages[(params["chat_id"],params["message_id"])]
                    if method=="editMessageCaption":
                        value.update(caption=params["caption"],caption_entities=params.get("caption_entities",[]))
                    if "reply_markup" in params:
                        value["reply_markup"]=params["reply_markup"]
                    return copy.deepcopy(value)
                if method in ("pinChatMessage","unpinChatMessage","setMessageReaction","sendChatAction",
                              "readBusinessMessage","deleteBusinessMessages","answerInlineQuery"):
                    return True
                if method=="deleteMessage":
                    self.messages.pop((params["chat_id"],params["message_id"]),None)
                    return True
                if method=="answerCallbackQuery":
                    return True
                if method=="getManagedBotAccessSettings":
                    if self.readback_failure and self.restricted:
                        raise TelyxError("provider_rejected",provider_code=429)
                    return {"is_access_restricted":self.restricted,
                            "added_users":[{"id":i} for i in self.added]}
                if method=="setManagedBotAccessSettings":
                    self.restricted=params["is_access_restricted"]
                    self.added=params["added_user_ids"]
                    return True
                return await fallback.call(method,**params)
            async def call_file(method,field,filename,stream,size,**params):
                raw=stream.read()
                self.assertEqual(len(raw),size)
                self.uploads.append((method,field,filename,raw,copy.deepcopy(params)))
                self.native_id+=1
                row={"message_id":self.native_id,"chat":{"id":params["chat_id"],"type":"private"},
                     "from":{"id":self.mid},field:{"file_id":"not-in-projection","file_unique_id":"fixture-media",
                     "file_name":filename,"file_size":size}}
                if "caption" in params:
                    row["caption"]=params["caption"]
                if "caption_entities" in params:
                    row["caption_entities"]=params["caption_entities"]
                if "reply_markup" in params:
                    row["reply_markup"]=params["reply_markup"]
                self.messages[(params["chat_id"],self.native_id)]=copy.deepcopy(row)
                if self.bad_reply:
                    row["chat"]["id"]=999
                return row
            async def call_files(method,files,**params):
                if method in ("sendRichMessage","editMessageText","sendLivePhoto","sendPaidMedia") or method.startswith("editEphemeralMessage") or (
                        method=="editMessageMedia" and params.get("media",{}).get("type")=="live_photo"):
                    for field,filename,stream,size in files:
                        raw=stream.read()
                        self.assertEqual(len(raw),size)
                        self.assertIn("attach://"+field,json.dumps(params))
                        self.uploads.append((method,field,filename,raw,copy.deepcopy(params)))
                    return await call(method,**params)
                self.calls.append((method,copy.deepcopy(params)))
                if method==self.reject:
                    raise TelyxError("provider_rejected",provider_code=400)
                items=params["media"] if method=="sendMediaGroup" else [params["media"]]
                rows=[]
                for item,(field,filename,stream,size) in zip(items,files):
                    raw=stream.read()
                    self.assertEqual(len(raw),size)
                    self.assertEqual(item["media"],"attach://"+field)
                    self.uploads.append((method,field,filename,raw,copy.deepcopy(params)))
                    if method=="sendMediaGroup":
                        self.native_id+=1
                    mid=params.get("message_id",self.native_id)
                    row={"message_id":mid,"chat":{"id":params["chat_id"],"type":"private"},
                         "from":{"id":self.mid},"caption":item["caption"],
                         item["type"]:{"file_id":"not-in-projection","file_unique_id":"fixture-"+str(mid),
                                       "file_name":filename,"file_size":size}}
                    if method=="sendMediaGroup":
                        row["media_group_id"]="fixture-group"
                    if item["type"]=="photo":
                        row["photo"]=[row["photo"]]
                    if "caption_entities" in item:
                        row["caption_entities"]=item["caption_entities"]
                    if "business_connection_id" in params:
                        row.update(business_connection_id=params["business_connection_id"],
                                   sender_business_bot={"id":self.mid},**{"from":{"id":self.business_owner}})
                    if "message_thread_id" in params:
                        row["message_thread_id"]=params["message_thread_id"]
                    if "reply_parameters" in params:
                        row["reply_to_message"]={"message_id":params["reply_parameters"]["message_id"],"chat":row["chat"]}
                    if "reply_markup" in params:
                        row["reply_markup"]=params["reply_markup"]
                    self.messages[(params["chat_id"],mid)]=copy.deepcopy(row)
                    rows.append(row)
                if method=="editMessageMedia":
                    return rows[0]
                if self.album_fault=="partial":
                    return rows[:1]
                if self.album_fault=="wrong_group":
                    rows[1]["media_group_id"]="other-group"
                if self.album_fault=="wrong_route":
                    rows[1]["chat"]["id"]=999
                if self.album_fault=="duplicate":
                    rows[1]["message_id"]=rows[0]["message_id"]
                if self.album_fault=="wrong_caption":
                    rows[1]["caption"]="unexpected"
                return rows
            async def upload(method,field,filename,stream,size,**params):
                if method=="editMessageMedia":
                    return await call_files(method,[(field,filename,stream,size)],**params)
                return await call_file(method,field,filename,stream,size,**params)
            return SimpleNamespace(call=call,call_file=upload,call_files=call_files)
        self.core.lifecycle.api=make_api

    async def good(self,method,op=None,**params):
        response=await self.call(method,op,**params)
        self.assertTrue(response["ok"],response)
        return response["result"]

    def count(self,method):
        return sum(m==method for m,_ in self.calls)

    def invoice_args(self,**patch):
        return {"chat_id":101,"title":"Fixture","description":"Synthetic invoice",
                "invoice_payload":"fixture-order-private-ref","price_label":"Fixture",
                "amount":3,"start_parameter":"fixture_start",**patch}

    def test_commerce_signed_affiliate_and_balance(self):
        from telyx.bot_commerce import star_amount, transaction_projection
        self.assertEqual(star_amount({"amount":0,"nanostar_amount":-1}),{"stars":0,"nanos":-1})
        native={"id":"private-tx","amount":3,"date":1,"receiver":{
            "type":"user","transaction_type":"paid_media_payment","user":{"id":101},
            "affiliate":{"affiliate_chat":{"id":-1000000000202},"amount":0,
                         "nanostar_amount":-1,"commission_per_mille":100}}}
        row,peers=transaction_projection(native)
        self.assertEqual(row["partner"]["affiliate"]["nanos"],-1)
        self.assertEqual(peers,{101,-1000000000202})
        with self.assertRaises(TelyxError):
            transaction_projection({**native,"nanostar_amount":-1})

    async def test_guided_paid_media_uses_actual_core_artifact_and_operation_journal(self):
        from fixture_terminal import scripted
        from telyx.models import CORE_METHODS
        from telyx.operator import Operator
        from telyx.operator_tasks import TaskMenu
        from telyx.recovery import Recovery

        file = self.state / "fixture.mp4"
        raw = b"synthetic terminal media"
        file.write_bytes(raw)
        schema = CORE_METHODS["bot_actor_paid_media_send"].model.model_json_schema()
        optional = [k for k in schema["properties"] if k not in schema["required"]]
        loop = asyncio.get_running_loop()

        def invoke(method,payload):
            return asyncio.run_coroutine_threadsafe(
                self.core.dispatch(method,payload,trusted_caller="operator"), loop).result(timeout=10)

        def operator(choice):
            # Exact video -> scoped local-file upload -> Finish -> Apply/Cancel.
            values = ["101","3","2","3","1","fixture.mp4","2","1","1",str(file),
                      "2","3","2",str(len(optional)+1),choice,""]
            t,out = scripted("\n".join(values)+"\n")
            op = Operator(self.state,t,invoke=invoke)
            op.scope = dict(SCOPE)
            return op,out

        op,out = operator("2")
        await asyncio.to_thread(TaskMenu(op).execute,"bot_actor_paid_media_send",SCOPE)
        self.assertEqual(self.count("sendPaidMedia"),0)
        self.assertEqual(Recovery(self.state).records("operation"),([],0))
        op,out = operator("1")
        result = await asyncio.to_thread(TaskMenu(op).execute,"bot_actor_paid_media_send",SCOPE)
        self.assertTrue(result["ok"],result)
        self.assertEqual(self.count("sendPaidMedia"),1)
        self.assertEqual(self.uploads[-1][3],raw)
        self.assertFalse(result["result"]["purchase_verified"])
        self.assertFalse(result["result"]["settlement_verified"])
        self.assertIn("Price: 3 Stars",out.getvalue())
        retained = await self.core.dispatch("operation",op.last_operation)
        self.assertEqual(retained["outcome"],"confirmed")
        self.assertEqual(retained["result"],result["result"])
        self.assertEqual(Recovery(self.state).records("operation"),([],0))

    async def test_commerce_paid_media_price_artifact_and_replay(self):
        from telyx.store import digest
        raw=b"synthetic media"
        ref={"sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw)}
        await self.good("artifact_put",artifact=ref,offset=0,content_base64=base64.b64encode(raw).decode())
        args={"chat_id":101,"star_count":3,"payload":"private-order","caption":"Fixture",
              "topic_id":7,"media":[{"type":"photo","source":{"upload":{"filename":"fixture.jpg","artifact":ref}}},
                                   {"type":"video","source":{"file_id":"private-file-id"}}]}
        result=await self.call("bot_actor_paid_media_send","paid-send",**args)
        self.assertTrue(result["ok"],result)
        row=result["result"]
        self.assertEqual(row["paid_media"]["star_count"],3)
        self.assertEqual(row["paid_media_payload_sha256"],digest("private-order"))
        self.assertFalse(row["media_types_verified"])
        self.assertFalse(row["purchase_verified"])
        self.assertFalse(row["settlement_verified"])
        self.assertNotIn("private-order",json.dumps(result))
        self.assertNotIn("private-file-id",json.dumps(result))
        self.assertEqual(self.uploads[-1][3],raw)
        self.assertEqual(await self.call("bot_actor_paid_media_send","paid-send",**args),result)
        self.assertEqual(self.count("sendPaidMedia"),1)
        for fault in ("amount","lost"):
            self.paid_media_fault=fault
            bad=await self.call("bot_actor_paid_media_send","paid-"+fault,**args)
            self.assertEqual(bad["outcome"],"outcome_unknown",bad)
            self.assertEqual(await self.call("bot_actor_paid_media_send","paid-"+fault,**args),bad)
        self.assertEqual(self.count("sendPaidMedia"),3)
        self.paid_media_fault=None
        for i,patch in enumerate(({"star_count":True},{"star_count":0},{"star_count":25001},
                                  {"payload":"آ"*65},{"media":[]})):
            r=await self.call("bot_actor_paid_media_send","invalid-paid-"+str(i),**{**args,**patch})
            self.assertEqual(r["error"]["kind"],"invalid_request",r)
        self.assertEqual(self.count("sendPaidMedia"),3)
        self.account.ai_access=AccountAccess(mode="read_only")
        denied=await self.call("bot_actor_paid_media_send","denied-paid",**args)
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(self.count("sendPaidMedia"),3)

    async def test_commerce_stars_and_purchase_exact_scope(self):
        from telyx.store import digest
        self.assertEqual((await self.good("bot_actor_stars_balance"))["balance"],{"stars":17,"nanos":250000001})
        absent=await self.good("bot_actor_stars_transactions")
        self.assertFalse(absent["complete"])
        self.assertEqual(absent["reason"],"native_vector_absent")
        buyer={"type":"user","transaction_type":"paid_media_payment","user":{"id":101},
               "paid_media_payload":"private-order"}
        tx={"id":"native-private-transaction","amount":3,"nanostar_amount":123,"date":1730000000,"source":buyer}
        refund={**tx,"receiver":{**buyer,"affiliate":{"affiliate_user":{"id":555},"amount":0,"nanostar_amount":-1,"commission_per_mille":100}}}; refund.pop("source")
        self.star_transactions={"transactions":[tx,refund,{"id":"other","amount":2,"date":1,
            "source":{**buyer,"user":{"id":999}}}]}
        row=await self.good("bot_actor_stars_transactions",offset=10,limit=3)
        self.assertEqual(row["next_offset"],13)
        self.assertEqual([r["direction"] for r in row["transactions"]],["inbound","outbound","inbound"])
        self.assertEqual(row["transactions"][0]["amount"],{"stars":3,"nanos":123})
        self.assertNotIn("native-private-transaction",json.dumps(row))
        self.assertNotIn("private-order",json.dumps(row))
        self.updates=[{"update_id":10,"purchased_paid_media":{"from":{"id":101},"paid_media_payload":"private-order"}}]
        event=(await self.good("bot_actor_updates_capture"))["updates"][0]
        args={"update_key":event["update_key"],"transaction_ref":digest(tx["id"]),"limit":3}
        purchase=await self.good("bot_actor_paid_media_purchase_read",**args)
        self.assertTrue(purchase["purchase_observed"])
        self.assertTrue(purchase["transaction_match"])
        self.assertTrue(purchase["same_reference_outbound_observed"])
        self.assertIn(555,purchase["affected_peer_ids"])
        self.assertFalse(purchase["purchase_transaction_link_verified"])
        self.assertFalse(purchase["settlement_verified"])
        self.assertFalse(purchase["message_identity_verified"])
        self.star_transactions={"transactions":[refund]}
        self.assertFalse((await self.good("bot_actor_paid_media_purchase_read",**args))["transaction_match"])
        self.star_transactions={"transactions":[tx]}
        wrong=copy.deepcopy(tx); wrong["source"]["paid_media_payload"]="different"
        self.star_transactions={"transactions":[wrong]}
        self.assertEqual((await self.good("bot_actor_paid_media_purchase_read",**args))["reason"],"selected_transaction_mismatch")
        self.account.ai_access=AccountAccess(mode="custom_access",
            methods=["bot_actor_stars_transactions","bot_actor_paid_media_purchase_read"],peer_ids=[self.mid,101,555])
        self.star_transactions={"transactions":[tx,refund,{"id":"other","amount":2,"date":1,
            "source":{**buyer,"user":{"id":999}}}]}
        filtered=await self.good("bot_actor_stars_transactions",offset=10,limit=3)
        self.assertEqual(filtered["next_offset"],13)
        self.assertTrue(filtered["peer_selection_partial"])
        self.assertEqual(len(filtered["transactions"]),2)
        self.star_transactions={"transactions":[]}
        empty=await self.good("bot_actor_stars_transactions",offset=13,limit=3)
        self.assertTrue(empty["complete"])
        self.assertIsNone(empty["next_offset"])
        self.account.ai_access=AccountAccess(mode="custom_access",
            methods=["bot_actor_paid_media_purchase_read"],peer_ids=[self.mid])
        before=self.count("getStarTransactions")
        denied=await self.call("bot_actor_paid_media_purchase_read",**args)
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(self.count("getStarTransactions"),before)

    async def test_commerce_retained_unknown_counterparty_authority(self):
        from telyx.store import digest
        await self.good("bot_actor_identity")
        unknown={"id":"unknown-counterparty","amount":7,"date":1}
        known={"id":"known-counterparty","amount":3,"date":2,"source":{
            "type":"user","user":{"id":101},"transaction_type":"paid_media_payment",
            "affiliate":{"affiliate_user":{"id":555},"amount":1,"commission_per_mille":100}}}
        chat={"id":"known-chat","amount":2,"date":3,"source":{
            "type":"chat","chat":{"id":-1000000000202}}}
        platform={"id":"platform-counterparty","amount":1,"date":4,
                  "receiver":{"type":"telegram_api","request_count":10}}
        def plan(run_id):
            return {"run_id":run_id,"steps":[{"id":"ledger","action":"bot_actor_stars_transactions",
                    "scope":SCOPE,"args":{"offset":10,"limit":4}}]}
        all_plan=plan("commerce-all-counterparties")
        known_plan=plan("commerce-known-counterparties")
        self.star_transactions={"transactions":[unknown,known,chat,platform]}
        all_result=await self.core.dispatch("scenario_run",all_plan)
        self.assertTrue(all_result["ok"],all_result)
        self.assertEqual(len(all_result["steps"][0]["response"]["result"]["transactions"]),4)
        self.star_transactions={"transactions":[known,chat,platform]}
        known_result=await self.core.dispatch("scenario_run",known_plan)
        self.assertTrue(known_result["ok"],known_result)

        methods=["bot_actor_stars_transactions","scenario_run","scenario_status","scenario_list"]
        allowed=[self.mid,101,555,-1000000000202]
        self.account.ai_access=AccountAccess(mode="custom_access",methods=methods,peer_ids=allowed)
        self.star_transactions={"transactions":[unknown,known,chat,platform]}
        direct=await self.good("bot_actor_stars_transactions",offset=10,limit=4)
        self.assertEqual([r["transaction_ref"] for r in direct["transactions"]],
                         [digest(x["id"]) for x in (known,chat,platform)])
        self.assertTrue(direct["peer_selection_partial"])
        self.assertEqual(direct["next_offset"],14)

        before=self.count("getStarTransactions")
        for method,args in (("scenario_status",{"run_id":all_plan["run_id"]}),
                            ("scenario_run",all_plan)):
            denied=await self.core.dispatch(method,args)
            self.assertFalse(denied["ok"],denied)
            self.assertEqual(denied["error"]["kind"],"authority_peer_unverified")
            self.assertNotIn(digest(unknown["id"]),json.dumps(denied))
        self.assertEqual(await self.core.dispatch("scenario_run",known_plan),known_result)
        visible=await self.core.dispatch("scenario_status",{"run_id":known_plan["run_id"]})
        self.assertTrue(visible["ok"],visible)
        listed=await self.core.dispatch("scenario_list",{})
        self.assertTrue(listed["ok"],listed)
        self.assertEqual([r["run_id"] for r in listed["result"]["runs"]],[known_plan["run_id"]])
        self.assertEqual(self.count("getStarTransactions"),before)

        # The existing checks for each known participant still apply.
        for excluded in (101,555,-1000000000202):
            self.account.ai_access=AccountAccess(mode="custom_access",methods=methods,
                                                 peer_ids=[mid for mid in allowed if mid!=excluded])
            direct=await self.good("bot_actor_stars_transactions",offset=10,limit=4)
            self.assertEqual(direct["next_offset"],14)
            self.assertEqual(len(direct["transactions"]),2)
            self.assertIn(digest(platform["id"]),[r["transaction_ref"] for r in direct["transactions"]])
            denied=await self.core.dispatch("scenario_status",{"run_id":known_plan["run_id"]})
            self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.account.ai_access=AccountAccess(mode="full_management")
        self.assertEqual(await self.core.dispatch("scenario_run",all_plan),all_result)

    async def test_stars_invoice_native_ack_and_replay(self):
        from telyx.store import digest
        args=self.invoice_args(topic_id=3,reply_to=2,silent=True)
        response=await self.call("bot_actor_stars_invoice_send","invoice",**args)
        self.assertTrue(response["ok"],response)
        row=response["result"]
        self.assertEqual(row["invoice"]["currency"],"XTR")
        self.assertEqual(row["invoice"]["total_amount"],3)
        self.assertEqual(row["invoice"]["start_parameter_sha256"],digest("fixture_start"))
        self.assertEqual(row["invoice_payload_sha256"],digest(args["invoice_payload"]))
        self.assertFalse(row["payload_readback_verified"])
        self.assertFalse(row["payment_verified"])
        self.assertEqual(row["topic_id"],3)
        self.assertNotIn(args["invoice_payload"],json.dumps(response))
        self.assertNotIn("fixture_start",json.dumps(response))
        params=next(p for method,p in self.calls if method=="sendInvoice")
        self.assertEqual(params,{"chat_id":101,"message_thread_id":3,
            "reply_parameters":{"message_id":2,"allow_sending_without_reply":False},
            "disable_notification":True,"title":"Fixture","description":"Synthetic invoice",
            "payload":args["invoice_payload"],"currency":"XTR",
            "prices":[{"label":"Fixture","amount":3}],"provider_token":"","start_parameter":"fixture_start"})
        self.assertEqual(await self.call("bot_actor_stars_invoice_send","invoice",**args),response)
        self.assertEqual(self.count("sendInvoice"),1)

    async def test_invoice_validation_and_unconfirmed_ack(self):
        for i,patch in enumerate(({"amount":True},{"amount":0},{"title":"x"*33},
                {"description":"x"*256},{"invoice_payload":"آ"*65},{"invoice_payload":""})):
            invalid=await self.call("bot_actor_stars_invoice_send","invalid-"+str(i),**self.invoice_args(**patch))
            self.assertFalse(invalid["ok"],invalid)
            self.assertEqual(invalid["error"]["kind"],"invalid_request")
        self.assertEqual(self.count("sendInvoice"),0)
        self.account.ai_access=AccountAccess(mode="read_only")
        denied=await self.call("bot_actor_stars_invoice_send","read-only",**self.invoice_args())
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(self.count("sendInvoice"),0)
        self.account.ai_access=AccountAccess(mode="full_management")
        for fault in ("amount","start"):
            self.invoice_fault=fault
            args=self.invoice_args()
            result=await self.call("bot_actor_stars_invoice_send","wrong-"+fault,**args)
            self.assertFalse(result["ok"],result)
            self.assertEqual(result["outcome"],"outcome_unknown")
            self.assertEqual(result["progress"]["stage"],"native_bot_media_ack")
            self.assertEqual(len(result["progress"]["messages"]),1)
            self.assertEqual(await self.call("bot_actor_stars_invoice_send","wrong-"+fault,**args),result)
        self.assertEqual(self.count("sendInvoice"),2)
        self.invoice_fault=None
        self.reject="sendInvoice"
        rejected=await self.call("bot_actor_stars_invoice_send","native-reject",**self.invoice_args())
        self.assertEqual(rejected["outcome"],"provider_rejected")

    async def test_commerce_identity_recheck_failure_is_not_submitted(self):
        from unittest.mock import patch
        from telyx.store import digest
        self.updates=[self.checkout_update()]
        row=(await self.good("bot_actor_updates_capture"))["updates"][0]
        checkout={"update_key":row["update_key"],"sender_id":101,"currency":"XTR","total_amount":3,
                  "invoice_payload_sha256":digest("fixture-order-private-ref"),"ok":True}
        original=self.core.lifecycle.existing
        for method,native,args in (
            ("bot_actor_stars_invoice_send","sendInvoice",self.invoice_args()),
            ("bot_actor_pre_checkout_answer","answerPreCheckoutQuery",checkout),
        ):
            calls=0
            async def existing(*params):
                nonlocal calls
                calls+=1
                if calls==2:
                    raise TelyxError("provider_rejected",provider_code=400)
                return await original(*params)
            with patch.object(self.core.lifecycle,"existing",side_effect=existing):
                result=await self.call(method,"identity-recheck-"+native,**args)
                self.assertEqual(calls,2)
                self.assertEqual(result["outcome"],"not_submitted")
                self.assertEqual(result["error"]["kind"],"provider_read_rejected")
                self.assertFalse(result["error"]["effect_dispatched"])
                self.assertEqual(self.count(native),0)
                self.assertEqual(await self.call(method,"identity-recheck-"+native,**args),result)
                self.assertEqual(calls,2)
            confirmed=await self.call(method,"new-attempt-"+native,**args)
            self.assertTrue(confirmed["ok"],confirmed)
            self.assertEqual(self.count(native),1)

    def checkout_update(self,uid=222,kind="pre_checkout_query",**patch):
        return {"update_id":uid,kind:{"id":"fixture-query-"+str(uid),"from":{"id":101},
                "currency":"XTR","total_amount":3,"invoice_payload":"fixture-order-private-ref",
                "order_info":{"email":"synthetic-private@example.test"},**patch}}

    async def test_checkout_answer_exact_retained_query_and_payment_evidence(self):
        from telyx.store import digest
        self.updates=[self.checkout_update()]
        page=await self.good("bot_actor_updates_capture")
        row=page["updates"][0]
        args={"update_key":row["update_key"],"sender_id":101,"currency":"XTR","total_amount":3,
              "invoice_payload_sha256":digest("fixture-order-private-ref")}
        self.assertNotIn("synthetic-private",json.dumps(page))
        self.assertNotIn("fixture-order-private-ref",json.dumps(page))
        for i,patch in enumerate(({"sender_id":205},{"currency":"USD"},{"total_amount":4},
                {"invoice_payload_sha256":"1"*64},{"update_key":"0"*64})):
            denied=await self.call("bot_actor_pre_checkout_answer","wrong-checkout-"+str(i),**{**args,"ok":True,**patch})
            self.assertFalse(denied["ok"],denied)
            self.assertEqual(denied["error"]["kind"],"bot_actor_pre_checkout_not_observed")
            self.assertEqual(denied["outcome"],"not_submitted")
            self.assertFalse(denied["error"]["effect_dispatched"])
            self.assertEqual(await self.call("bot_actor_pre_checkout_answer","wrong-checkout-"+str(i),
                **{**args,"ok":True,**patch}),denied)
        self.assertEqual(self.count("answerPreCheckoutQuery"),0)
        for i,patch in enumerate(({"ok":False},{"ok":True,"error_message":"unexpected"})):
            invalid=await self.call("bot_actor_pre_checkout_answer","invalid-checkout-"+str(i),**{**args,**patch})
            self.assertEqual(invalid["error"]["kind"],"invalid_request")
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_pre_checkout_answer"],
            peer_ids=[self.mid])
        denied=await self.call("bot_actor_pre_checkout_answer","denied-checkout",**args,ok=True)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertEqual(self.count("answerPreCheckoutQuery"),0)
        self.account.ai_access=AccountAccess(mode="full_management")
        await self.good("bot_actor_updates_ack","ack-checkout",update_keys=[row["update_key"]])
        response=await self.call("bot_actor_pre_checkout_answer","reject-checkout",**args,ok=False,error_message="Fixture unavailable")
        self.assertTrue(response["ok"],response)
        self.assertFalse(response["result"]["checkout_approved"])
        self.assertTrue(response["result"]["answered"])
        self.assertFalse(response["result"]["payment_verified"])
        self.assertEqual(await self.call("bot_actor_pre_checkout_answer","reject-checkout",**args,ok=False,error_message="Fixture unavailable"),response)
        self.assertEqual(self.count("answerPreCheckoutQuery"),1)
        self.updates=[self.checkout_update(uid=223)]
        next_page=await self.good("bot_actor_updates_capture")
        args["update_key"]=next_page["updates"][0]["update_key"]
        approved=await self.call("bot_actor_pre_checkout_answer","approve-checkout",**args,ok=True)
        self.assertTrue(approved["ok"],approved)
        self.assertTrue(approved["result"]["checkout_approved"])
        self.assertFalse(approved["result"]["payment_verified"])
        params=[p for m,p in self.calls if m=="answerPreCheckoutQuery"]
        self.assertEqual(params,[{"pre_checkout_query_id":"fixture-query-222","ok":False,"error_message":"Fixture unavailable"},
                                 {"pre_checkout_query_id":"fixture-query-223","ok":True}])
        self.updates=[self.update_message(224)]
        self.updates[0]["message"]["successful_payment"]={"currency":"XTR","total_amount":3,
            "invoice_payload":"fixture-order-private-ref","telegram_payment_charge_id":"private-charge"}
        paid=(await self.good("bot_actor_updates_capture"))["updates"][0]["message"]["service"]["successful_payment"]
        self.assertEqual(paid["invoice_payload_sha256"],approved["result"]["invoice_payload_sha256"])
        self.assertEqual(paid["total_amount"],3)
        self.assertEqual(paid["telegram_payment_charge_id_sha256"],digest("private-charge"))
        self.assertNotIn("private-charge",json.dumps(paid))

    async def test_checkout_uncertain_answer_replays_and_expired_provider_rejection(self):
        from telyx.store import digest
        self.updates=[self.checkout_update(uid=225)]
        page=await self.good("bot_actor_updates_capture")
        args={"update_key":page["updates"][0]["update_key"],"sender_id":101,"currency":"XTR",
            "total_amount":3,"invoice_payload_sha256":digest("fixture-order-private-ref"),"ok":True}
        self.checkout_fault=True
        failed=await self.call("bot_actor_pre_checkout_answer","lost-checkout",**args)
        self.assertEqual(failed["outcome"],"outcome_unknown")
        self.assertEqual(await self.call("bot_actor_pre_checkout_answer","lost-checkout",**args),failed)
        self.assertEqual(self.count("answerPreCheckoutQuery"),1)
        self.checkout_fault=False
        self.updates=[self.checkout_update(uid=226)]
        page=await self.good("bot_actor_updates_capture")
        args["update_key"]=page["updates"][0]["update_key"]
        self.reject="answerPreCheckoutQuery"
        rejected=await self.call("bot_actor_pre_checkout_answer","expired-checkout",**args)
        self.assertEqual(rejected["outcome"],"provider_rejected")
        self.assertEqual(self.count("answerPreCheckoutQuery"),2)

    async def test_reply_markup_send_native_request_and_non_echo(self):
        keyboard={"kind":"keyboard","keyboard":[[
            {"text":"Share","request_users":{"request_id":-17,"user_is_bot":True,"max_quantity":2}},
            {"text":"Select chat","request_chat":{"request_id":18,"chat_is_channel":False}}],
            [{"text":"Location","request_location":True}]],"one_time_keyboard":True}
        req={**SCOPE,"operation_id":"request-peers","chat_id":101,"text":"Choose","reply_markup":keyboard}
        r=await self.core.dispatch("bot_actor_send_reply_markup",req)
        self.assertTrue(r["ok"],r)
        params=next(p for method,p in self.calls if method=="sendMessage")
        self.assertEqual(params["reply_markup"],{k:v for k,v in keyboard.items() if k!="kind"})
        self.assertFalse(r["result"]["reply_markup_verified"])
        self.assertEqual(r["result"]["reply_markup_kind"],"keyboard")
        count=len(self.calls)
        self.assertEqual(await self.core.dispatch("bot_actor_send_reply_markup",req),r)
        self.assertEqual(len(self.calls),count)
        for kind,expected in (("remove",{"remove_keyboard":True}),
                              ("force_reply",{"force_reply":True})):
            r=await self.core.dispatch("bot_actor_send_reply_markup",{**req,"operation_id":kind,
                    "reply_markup":{"kind":kind}})
            self.assertTrue(r["ok"],r)
            self.assertEqual(self.calls[-1][1]["reply_markup"],expected)
        invalid=await self.core.dispatch("bot_actor_send_reply_markup",{**req,"operation_id":"invalid",
             "reply_markup":{"kind":"keyboard","keyboard":[[{"text":"x","request_location":True,"request_contact":True}]]}})
        self.assertFalse(invalid["ok"],invalid)

    async def test_exact_delivery_and_direct_topic_identity(self):
        chat=-1000000000101
        self.updates=[{"update_id":1,"message":{"message_id":3,"chat":{"id":chat,"type":"supergroup"},
            "from":{"id":707},"direct_messages_topic":{"topic_id":77,"user":{"id":707}},"text":"fixture"}}]
        captured=await self.good("bot_actor_updates_capture")
        key=captured["updates"][0]["update_key"]
        args=dict(chat_id=chat,text="answer",direct_messages_topic_id=77,direct_messages_update_key=key,
                  reply_to=3,reply_quote={"text":"fixture","position":0},
                  message_effect_id="5107584321108051014",protect_content=True,silent=True,
                  link_preview_options={"is_disabled":True})
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_send","operation"],
                                            peer_ids=[self.mid,chat,707])
        sent=await self.call("bot_actor_send","direct",**args)
        self.assertTrue(sent["ok"],sent)
        self.assertTrue(sent["result"]["direct_topic_verified"])
        self.assertEqual(sent["result"]["thread_peer_id"],707)
        self.assertEqual(sent["result"]["delivery_verification"],
                         {"message_effect_id":"matched","protect_content":"matched","silent":"not_observed",
                          "reply_quote":"matched","link_preview_options":"matched"})
        self.assertEqual(self.calls[-1][1]["message_effect_id"],"5107584321108051014")
        self.assertEqual(await self.call("bot_actor_send","direct",**args),sent)
        self.assertEqual(self.count("sendMessage"),1)
        wrong=await self.call("bot_actor_send","wrong-topic",**{**args,"direct_messages_topic_id":78})
        self.assertFalse(wrong["ok"],wrong)
        unbound=await self.call("bot_actor_send","unbound-topic",**{**args,"direct_messages_update_key":None})
        self.assertFalse(unbound["ok"],unbound)
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_send","operation"],
                                            peer_ids=[self.mid,chat])
        denied=await self.call("bot_actor_send","direct",**args)
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(self.count("sendMessage"),1)

    async def test_private_bot_username_transport_rechecks_native_identity(self):
        destination=ResolvedNativePeer(NativePeer(707,"user","bot","full"),"fixture_bot",("fixture_bot",))
        session=self.core.sessions["alice"]
        session.resolve_native_peer=AsyncMock(return_value=destination)
        args=dict(chat_id=707,destination_bot_username="@Fixture_Bot",text="private fixture")
        sent=await self.call("bot_actor_send","bot-name",**args)
        self.assertTrue(sent["ok"],sent)
        self.assertEqual(sent["result"]["destination_bot_id"],707)
        self.assertFalse(sent["result"]["recipient_delivery_verified"])
        self.assertEqual(self.calls[-1][1]["chat_id"],"@fixture_bot")
        session.resolve_native_peer.assert_awaited_once_with(username="@fixture_bot")
        self.assertEqual(await self.call("bot_actor_send","bot-name",**args),sent)
        self.assertEqual(self.count("sendMessage"),1)
        session.resolve_native_peer.return_value=ResolvedNativePeer(NativePeer(708,"user","bot","full"),
                                                                    "fixture_bot",("fixture_bot",))
        wrong=await self.call("bot_actor_send","wrong-name",**args)
        self.assertFalse(wrong["ok"],wrong)
        self.assertEqual(self.count("sendMessage"),1)
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_send","operation"],
                                             peer_ids=[self.mid])
        denied=await self.call("bot_actor_send","bot-name",**args)
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(self.count("sendMessage"),1)

    async def test_advanced_keyboard_native_shape_and_replay(self):
        keyboard=[[{"text":"Copy","copy_text":{"text":"synthetic"},"style":"success"},
                   {"text":"Disabled","disabled":{},"style":"danger"}],
                  [{"text":"Inline","switch_inline_query":""},
                   {"text":"Here","switch_inline_query_current_chat":"fixture"}],
                  [{"text":"Choose","switch_inline_query_chosen_chat":{"query":"fixture","allow_user_chats":True}},
                   {"text":"App","web_app":{"url":"https://example.test/fixture"},"icon_custom_emoji_id":"5123456789012345678"}]]
        args=dict(chat_id=101,text="Keyboard",inline_keyboard=keyboard,inline_force_reply=True)
        sent=await self.call("bot_actor_send","advanced",**args)
        self.assertTrue(sent["ok"],sent)
        self.assertEqual(self.calls[-1][1]["reply_markup"],{"inline_keyboard":keyboard,"force_reply":True})
        self.assertEqual(sent["result"]["inline_keyboard"],keyboard)
        self.assertTrue(sent["result"]["inline_force_reply"])
        self.assertEqual(await self.call("bot_actor_send","advanced",**args),sent)
        invalid=await self.call("bot_actor_send","invalid-actions",chat_id=101,text="bad",inline_keyboard=[[
            {"text":"Bad","disabled":{},"callback_data":"x"}]])
        self.assertFalse(invalid["ok"],invalid)
        self.assertEqual(self.count("sendMessage"),1)
        reply={"kind":"keyboard","keyboard":[[{"text":"New Bot","request_managed_bot":{
            "request_id":19,"suggested_name":"Fixture"},"style":"primary"}],
            [{"text":"App","web_app":{"url":"https://example.test/fixture"}}]],"force_reply":True}
        sent=await self.call("bot_actor_send_reply_markup","managed-button",chat_id=101,text="Fixture",reply_markup=reply)
        self.assertTrue(sent["ok"],sent)
        self.assertEqual(self.calls[-1][1]["reply_markup"],{k:v for k,v in reply.items() if k!="kind"})
        self.assertFalse(sent["result"]["reply_markup_verified"])

    async def test_join_requests_and_exact_guard_query(self):
        chat=-1000000000101
        uid=707
        self.updates=[{"update_id":1,"chat_join_request":{"chat":{"id":chat,"type":"supergroup"},
                        "from":{"id":uid},"user_chat_id":uid,"date":1,"query_id":"guard-fixture"}}]
        captured=await self.good("bot_actor_updates_capture")
        key=captured["updates"][0]["update_key"]
        args=dict(chat_id=chat,user_id=uid,update_key=key)
        web=await self.call("bot_actor_join_query_webapp","guard-app",**args,web_app_url="https://example.test/fixture")
        self.assertTrue(web["ok"],web)
        self.assertFalse(web["result"]["decision_made"])
        self.assertEqual(self.calls[-1][1]["chat_join_request_query_id"],"guard-fixture")
        queued=await self.call("bot_actor_join_query_answer","guard-queue",**args,decision="queue")
        self.assertTrue(queued["ok"],queued)
        self.assertFalse(queued["result"]["membership_verified"])
        self.assertEqual(self.calls[-1][1],{"chat_join_request_query_id":"guard-fixture","result":"queue"})
        self.assertEqual(await self.call("bot_actor_join_query_answer","guard-queue",**args,decision="queue"),queued)
        wrong=await self.call("bot_actor_join_query_answer","guard-wrong",**{**args,"user_id":708},decision="approve")
        self.assertFalse(wrong["ok"],wrong)
        self.assertEqual(self.count("answerChatJoinRequestQuery"),1)
        joined=await self.call("bot_actor_join_request_decide","approve",chat_id=chat,user_id=uid,decision="approve")
        self.assertTrue(joined["ok"],joined)
        self.assertTrue(joined["result"]["membership_verified"])
        declined=await self.call("bot_actor_join_request_decide","decline",chat_id=chat,user_id=uid,decision="decline")
        self.assertTrue(declined["ok"],declined)
        self.assertFalse(declined["result"]["membership_verified"])
        self.assertFalse(declined["result"]["is_member"])
        self.member_read_error=True
        observed=await self.call("bot_actor_join_request_decide","approve-read-lost",chat_id=chat,user_id=uid,decision="approve")
        self.assertTrue(observed["ok"],observed)
        self.assertTrue(observed["result"]["effect_acknowledged"])
        self.assertFalse(observed["result"]["readback_available"])

    async def test_native_member_roles_permissions_tags_and_ban_semantics(self):
        chat=-1000000000101
        uid=707
        args=dict(chat_id=chat,user_id=uid)
        promoted=await self.call("bot_actor_member_admin_set","promote",**args,rights={"can_delete_messages":True})
        self.assertTrue(promoted["ok"],promoted)
        self.assertTrue(promoted["result"]["rights_verified"])
        self.assertTrue(promoted["result"]["member"]["rights"]["can_manage_chat"])
        self.assertFalse(promoted["result"]["member"]["rights"]["can_restrict_members"])
        title=await self.call("bot_actor_member_label_set","admin-title",**args,kind="admin_title",label="Fixture")
        self.assertTrue(title["result"]["label_verified"],title)
        demoted=await self.call("bot_actor_member_admin_set","demote",**args,rights={})
        self.assertTrue(demoted["result"]["rights_verified"],demoted)
        tag=await self.call("bot_actor_member_label_set","tag",**args,kind="tag",label="Fixture")
        self.assertTrue(tag["result"]["label_verified"],tag)
        member=await self.good("bot_actor_member_read",**args)
        self.assertEqual(member["tag"],"Fixture")
        permissions={"can_send_other_messages":True}
        r=await self.call("bot_actor_member_permissions_set","restrict",**args,permissions=permissions,independent=False,until_date=1000)
        self.assertTrue(r["result"]["permissions_verified"],r)
        self.assertTrue(r["result"]["member"]["rights"]["can_send_messages"])
        self.assertTrue(r["result"]["until_date_verified"])
        r=await self.call("bot_actor_chat_permissions_set","defaults",chat_id=chat,permissions=permissions,independent=True)
        self.assertTrue(r["result"]["permissions_verified"],r)
        self.assertFalse(r["result"]["permissions"]["can_send_messages"])
        blocked=await self.call("bot_actor_member_ban_set","preserve-history",**args,banned=True,revoke_messages=False)
        self.assertFalse(blocked["ok"],blocked)
        self.assertEqual(self.count("banChatMember"),0)
        r=await self.call("bot_actor_member_ban_set","ban",**args,banned=True,revoke_messages=True)
        self.assertTrue(r["result"]["ban_verified"],r)
        r=await self.call("bot_actor_member_ban_set","unban",**args,banned=False)
        self.assertTrue(r["result"]["ban_verified"],r)
        self.assertTrue(next(p for m,p in self.calls if m=="unbanChatMember")["only_if_banned"])
        self.assertEqual(r["result"]["membership_state"],"left")

    async def test_membership_ack_survives_readback_failure_and_replay(self):
        args=dict(chat_id=-1000000000101,user_id=707,rights={"can_delete_messages":True})
        self.member_read_error=True
        r=await self.call("bot_actor_member_admin_set","uncertain-admin",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["error"]["kind"],"bot_actor_membership_readback_unconfirmed")
        self.assertEqual(r["progress"]["stage"],"native_membership_acknowledged")
        self.assertTrue(r["progress"]["effect_acknowledged"])
        self.assertEqual(r["progress"]["affected_peer_ids"],[-1000000000101,707])
        self.assertFalse(r["progress"]["readback"]["readback_available"])
        self.assertEqual(await self.call("bot_actor_member_admin_set","uncertain-admin",**args),r)
        self.assertEqual(self.count("promoteChatMember"),1)

    async def test_actor_text_keyboard_reply_edit_delete_and_replay(self):
        bot=await self.good("bot_actor_identity")
        self.assertEqual(bot["bot_id"],self.mid)
        chat=await self.good("bot_actor_chat_read",chat_id=101)
        self.assertEqual(chat["username"],"synthetic_bot")
        self.assertEqual(chat["chat_username"],"destination_fixture")
        self.assertEqual(chat["chat_first_name"],"Fixture")
        member=await self.good("bot_actor_member_read",chat_id=101,user_id=self.mid)
        self.assertTrue(member["rights"]["can_delete_messages"])
        args={"chat_id":101,"text":"Fixture","entities":[{"kind":"MessageEntityBold","offset":0,"length":7}],
              "inline_keyboard":[[{"text":"Confirm","callback_data":"synthetic-action"}]],"topic_id":7,"reply_to":9}
        first=await self.call("bot_actor_send","actor-send",**args)
        self.assertTrue(first["ok"],first)
        self.assertEqual(first["result"]["topic_id"],7)
        self.assertEqual(first["result"]["reply_to"],9)
        self.assertEqual(first["result"]["sender_id"],self.mid)
        self.assertEqual(first["result"]["entities"],[{"type":"bold","offset":0,"length":7}])
        self.assertEqual(await self.call("bot_actor_send","actor-send",**args),first)
        self.assertEqual(self.count("sendMessage"),1)
        mid=first["result"]["message_id"]
        self.assertEqual((await self.good("bot_actor_edit","actor-edit",chat_id=101,message_id=mid,text="Edited",
                                         inline_keyboard=[]))["text"],"Edited")
        self.assertTrue((await self.good("bot_actor_delete","actor-delete",chat_id=101,message_id=mid))["deleted"])
        # Bot API IDs are from a different actor/chat namespace, not
        # user-side owned-message or deletion-association evidence.
        self.assertFalse(self.core.journal.has_confirmed_send(encode(["main","alice","probe"]),mid))
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM message_peers").fetchone()[0],0)

    async def test_updates_callback_no_ack_no_subscription_change(self):
        sent=await self.good("bot_actor_send","keyboard",chat_id=101,text="Click",
                            inline_keyboard=[[{"text":"Confirm","callback_data":"fixture"}]])
        message=self.messages[(101,sent["message_id"])]
        self.updates=[
            {"update_id":1,"message":{"message_id":6,"chat":{"id":101,"type":"private"},
                                      "from":{"id":101},"text":"Hello"}},
            {"update_id":2,"callback_query":{"id":"callback-1","from":{"id":101},"message":message,"data":"fixture"}},
            {"update_id":3,"managed_bot":{"user":{"id":101},"bot":{"id":409}}},
            {"update_id":4,"business_connection":{"id":"biz","user":{"id":405},"user_chat_id":405,
                                                  "is_enabled":True,"rights":{"can_reply":True}}},
        ]
        page=await self.good("bot_actor_updates_peek")
        self.assertFalse(page["acknowledged"])
        self.assertFalse(page["complete"])
        self.assertEqual([u["kind"] for u in page["updates"]],["message","callback_query","managed_bot","business_connection"])
        self.assertEqual(page["updates"][1]["callback_data"],"fixture")
        denied=await self.call("bot_actor_answer_callback","wrong-message",chat_id=101,message_id=999,
                               callback_query_id="callback-1")
        self.assertEqual(denied["error"]["kind"],"bot_actor_callback_not_observed")
        self.assertEqual(self.count("answerCallbackQuery"),0)
        args={"chat_id":101,"message_id":sent["message_id"],"callback_query_id":"callback-1","text":"OK"}
        reply=await self.call("bot_actor_answer_callback","answer",**args)
        self.assertTrue(reply["ok"],reply)
        self.assertEqual(await self.call("bot_actor_answer_callback","answer",**args),reply)
        self.assertEqual(self.count("answerCallbackQuery"),1)
        self.assertTrue(all("offset" not in p and "allowed_updates" not in p for m,p in self.calls if m=="getUpdates"))
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_updates_peek"],
                                             peer_ids=[self.mid,101])
        filtered=await self.good("bot_actor_updates_peek")
        self.assertTrue(filtered["peer_selection_partial"])
        self.assertEqual([u["update_id"] for u in filtered["updates"]],[1,2])

    async def test_business_connection_scope_and_retained_authority(self):
        info=await self.good("bot_actor_business_read",business_connection_id="biz")
        self.assertEqual(info["owner_id"],405)
        args={"chat_id":101,"text":"Business fixture","business_connection_id":"biz"}
        effect=await self.call("bot_actor_send","business-send",**args)
        self.assertTrue(effect["ok"],effect)
        self.assertEqual(effect["result"]["sender_business_bot_id"],self.mid)
        self.assertEqual(effect["result"]["affected_peer_ids"],[101,405])
        self.account.ai_access=AccountAccess(mode="custom_access",
            methods=["bot_actor_send","operation","operation_list"],peer_ids=[self.mid,101])
        denied=await self.call("operation","business-send")
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.good("operation_list"))["operations"],[])
        before=self.count("sendMessage")
        denied=await self.call("bot_actor_send","business-denied",**args)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertEqual(self.count("sendMessage"),before)
        self.account.ai_access=AccountAccess(mode="full_management")
        self.business_enabled=False
        disabled=await self.call("bot_actor_send","business-disabled",**args)
        self.assertEqual(disabled["error"]["kind"],"bot_actor_business_connection_disabled")
        self.assertEqual(self.count("sendMessage"),before)

    async def test_managed_access_readback_replacement_and_unknown(self):
        self.assertFalse((await self.good("managed_bot_access_read",managed_bot_id=409))["is_access_restricted"])
        args={"managed_bot_id":409,"is_access_restricted":True,"added_user_ids":[101,405]}
        r=await self.call("managed_bot_access_set","access",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["added_user_ids"],[101,405])
        self.assertEqual(await self.call("managed_bot_access_set","access",**args),r)
        self.assertEqual(self.count("setManagedBotAccessSettings"),1)
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["managed_bot_access_set"],
                                             peer_ids=[self.mid,409,101])
        denied=await self.call("managed_bot_access_set","denied-remove",managed_bot_id=409,
                               is_access_restricted=False)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertEqual(self.count("setManagedBotAccessSettings"),1)
        self.account.ai_access=AccountAccess(mode="full_management")
        await self.good("managed_bot_access_set","clear",managed_bot_id=409,is_access_restricted=False)
        self.readback_failure=True
        r=await self.call("managed_bot_access_set","uncertain",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(await self.call("managed_bot_access_set","uncertain",**args),r)
        self.assertEqual(self.count("setManagedBotAccessSettings"),3)

    async def test_rejection_uncertain_acknowledgement_and_redacted_tokens(self):
        self.reject="sendMessage"
        rejected=await self.call("bot_actor_send","rejected",chat_id=101,text="Fixture")
        self.assertEqual(rejected["outcome"],"provider_rejected",rejected)
        self.reject=None
        self.bad_reply=True
        args={"chat_id":101,"text":"Fixture"}
        uncertain=await self.call("bot_actor_send","wrong-ack",**args)
        self.assertEqual(uncertain["outcome"],"outcome_unknown",uncertain)
        self.assertEqual(await self.call("bot_actor_send","wrong-ack",**args),uncertain)
        self.assertEqual(self.count("sendMessage"),2)
        self.bad_reply=False
        r=await self.good("bot_actor_send","redact",chat_id=101,text=self.secret)
        self.assertNotIn(self.secret,json.dumps(r))
        self.assertNotIn(self.secret,str(self.core.journal.db.execute("SELECT response,intent FROM operations").fetchall()))

    async def test_scenario_preflight_and_replay_related_destination(self):
        await self.good("bot_actor_identity")
        plan={"run_id":"actor-workflow","steps":[
            {"id":"send","action":"bot_actor_send","scope":SCOPE,"args":{"chat_id":101,"text":"Fixture"}},
            {"id":"edit","action":"bot_actor_edit","scope":SCOPE,"args":{"chat_id":101,
             "message_id":{"$ref":"send","path":["result","message_id"]},"text":"Edited"}},
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual(self.count("sendMessage"),1)
        self.account.ai_access=AccountAccess(mode="custom_access",
            methods=["scenario_run","scenario_status","bot_actor_send","bot_actor_edit"],peer_ids=[self.mid])
        hidden=await self.core.dispatch("scenario_status",{"run_id":"actor-workflow"})
        self.assertEqual(hidden["error"]["kind"],"authority_peer_denied")
        other=copy.deepcopy(plan);other["run_id"]="denied-workflow"
        blocked=await self.core.dispatch("scenario_run",other)
        self.assertEqual(blocked["error"]["kind"],"authority_peer_denied")
        self.assertEqual(self.count("sendMessage"),1)

    def update_message(self,uid,chat=101,text="Fixture"):
        return {"update_id":uid,"message":{"message_id":uid,"chat":{"id":chat,"type":"private"},
                                           "from":{"id":chat},"text":text}}

    async def test_capture_deduplicates_and_acknowledges_only_retained_prefix(self):
        self.updates=[self.update_message(11),self.update_message(12),self.update_message(13)]
        first=await self.good("bot_actor_updates_capture",limit=2)
        again=await self.good("bot_actor_updates_capture",limit=2)
        self.assertEqual(first,again)
        self.assertFalse(first["acknowledged"])
        self.assertEqual(self.offset_calls,[])
        keys=[row["update_key"] for row in first["updates"]]
        events=await self.good("events",after=0)
        self.assertEqual([row["kind"] for row in events],["bot_update","bot_update"])
        self.assertEqual([row["seq"] for row in events],[row["event_seq"] for row in first["updates"]])
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM message_peers").fetchone()[0],0)
        denied=await self.call("bot_actor_updates_ack","not-captured",update_keys=["0"*64])
        self.assertEqual(denied["error"]["kind"],"bot_actor_update_not_captured")
        denied=await self.call("bot_actor_updates_ack","nonprefix",update_keys=keys[1:])
        self.assertEqual(denied["error"]["kind"],"bot_actor_queue_prefix_changed")
        self.assertEqual(self.offset_calls,[])
        args={"update_keys":keys}
        result=await self.call("bot_actor_updates_ack","ack",**args)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["next_page_pending"])
        self.assertEqual(result["result"]["acknowledged_count"],2)
        self.assertEqual(await self.call("bot_actor_updates_ack","ack",**args),result)
        self.assertEqual(self.offset_calls,[13])
        self.assertEqual([row["update_id"] for row in self.updates],[13])
        retained=await self.good("events",after=0)
        self.assertEqual(retained,events)
        from telyx.store import Journal
        # The stored event keys and original cursor remain usable on reopen.
        with __import__("contextlib").closing(Journal(self.state/"journal.sqlite3")) as reopened:
            self.assertEqual(reopened.bot_update(encode(["main","alice","probe"]),keys[0])["seq"],events[0]["seq"])

    async def test_poll_ack_recovers_after_definite_preparation_failures(self):
        from pathlib import Path
        from telyx.polling import consume_updates
        original = [self.update_message(11), self.update_message(12)]
        self.updates = copy.deepcopy(original)
        page = await self.good("bot_actor_updates_capture")
        keys = page["update_keys"]
        first = page["ack_operation_id"]
        self.updates = copy.deepcopy(original[1:])
        stale = await self.call("bot_actor_updates_ack", first, update_keys=keys)
        self.assertEqual(stale["error"]["kind"], "bot_actor_queue_prefix_changed")
        self.assertEqual(stale["outcome"], "not_submitted")
        self.assertFalse(stale["error"]["effect_dispatched"])
        self.assertEqual(self.offset_calls, [])
        self.assertEqual(await self.call("bot_actor_updates_ack", first, update_keys=keys), stale)
        self.updates = copy.deepcopy(original)
        second = (await self.good("bot_actor_updates_capture"))["ack_operation_id"]
        self.assertNotEqual(second, first)
        self.assertEqual((await self.good("bot_actor_updates_capture"))["ack_operation_id"], second)
        self.reject = "getUpdates"
        rejected = await self.call("bot_actor_updates_ack", second, update_keys=keys)
        self.assertEqual(rejected["outcome"], "not_submitted")
        self.assertEqual(rejected["error"]["kind"], "provider_read_rejected")
        self.assertEqual(rejected["error"]["provider_code"], 400)
        self.assertEqual(self.offset_calls, [])
        self.reject = None
        third = (await self.good("bot_actor_updates_capture"))["ack_operation_id"]
        self.assertNotIn(third, (first, second))
        from unittest.mock import patch
        with patch.object(self.core.bot_actor, "fetch_updates", new_callable=AsyncMock,
                          side_effect=TelyxError("outcome_unknown", http_status=503)):
            unavailable = await self.call("bot_actor_updates_ack", third, update_keys=keys)
        self.assertEqual(unavailable["outcome"], "not_submitted")
        self.assertEqual(unavailable["error"]["kind"], "bot_actor_queue_preparation_unavailable")
        self.assertEqual(unavailable["error"]["http_status"], 503)
        self.assertEqual(self.offset_calls, [])
        fourth = (await self.good("bot_actor_updates_capture"))["ack_operation_id"]
        self.assertNotIn(fourth, (first, second, third))
        output = []
        async def call(state, method, payload):
            return await self.core.dispatch(method, payload)
        result = await consume_updates(Path(self.state), SCOPE, acknowledge=True,
                                       emit=output.append, call=call)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["acknowledged"], 2)
        self.assertEqual(output[1]["operation_id"], fourth)
        self.assertEqual(self.offset_calls, [13])
        self.assertEqual(self.updates, [])
        self.assertEqual(await self.call("bot_actor_updates_ack", second, update_keys=keys), rejected)
        self.assertEqual(self.offset_calls, [13])

    async def test_poll_ack_keeps_unknown_intents_and_legacy_no_dispatch_recovery(self):
        original = [self.update_message(11), self.update_message(12)]
        self.updates = copy.deepcopy(original)
        page = await self.good("bot_actor_updates_capture")
        first, keys = page["ack_operation_id"], page["update_keys"]
        scope = encode(["main", "alice", "probe"])
        # Existing releases recorded explicit no-dispatch failures as
        # outcome_unknown. Their exact historical result remains immutable.
        journal = self.core.journal
        journal.begin(first, scope, "legacy-fixture", {"action":"bot_actor_updates_ack", "update_keys":keys})
        journal.finish(first, {"ok":False, "outcome":"outcome_unknown",
                               "error":{"kind":"bot_actor_queue_prefix_changed", "effect_dispatched":False}})
        second = (await self.good("bot_actor_updates_capture"))["ack_operation_id"]
        self.assertNotEqual(first, second)
        self.ack_response_lost = True
        lost = await self.call("bot_actor_updates_ack", second, update_keys=keys)
        self.assertEqual(lost["outcome"], "outcome_unknown")
        self.assertEqual(lost["progress"]["stage"], "bot_actor_queue_ack_intent")
        self.assertNotIn("effect_dispatched", lost["error"])
        self.assertEqual(self.offset_calls, [13])
        # Simulate an inconclusive later queue observation with the old page.
        # Neither an exact nor overlapping capture permits a fresh offset.
        self.updates = copy.deepcopy(original)
        self.assertEqual((await self.good("bot_actor_updates_capture"))["ack_operation_id"], second)
        partial = await self.good("bot_actor_updates_capture", limit=1)
        self.assertTrue(partial["ack_recovery_required"])
        self.assertNotIn("ack_operation_id", partial)
        self.assertEqual(await self.call("bot_actor_updates_ack", second, update_keys=keys), lost)
        self.assertEqual(self.offset_calls, [13])

    async def test_poll_ack_definite_negative_scenario(self):
        plan = {"run_id":"ack-negative", "steps":[
            {"id":"uncaptured", "action":"bot_actor_updates_ack", "scope":SCOPE,
             "args":{"update_keys":["0"*64]}, "expect_error":{"kind":"bot_actor_update_not_captured"}},
            {"id":"next", "action":"assert", "args":{"actual":True,"equals":True}}]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][0]["response"]["outcome"], "not_submitted")
        self.assertTrue(result["steps"][0]["expectation"]["matched"])
        self.assertEqual(self.offset_calls, [])
        self.assertEqual(await self.core.dispatch("scenario_run", plan), result)

    async def test_matched_capture_selects_exact_native_update_without_ack(self):
        self.updates=[self.update_message(11,text="old"),self.update_message(12,text="other")]
        initial=await self.good("bot_actor_updates_capture")
        after=initial["updates"][-1]["event_seq"]
        wait={"after":after,"match":{"kind":"bot_update","update_kind":"message"},
              "predicate":{"op":"equals","path":["update","message","text"],"value":"new"},
              "timeout_seconds":2}
        running=asyncio.create_task(self.call("bot_actor_updates_capture",wait_match=wait))
        await asyncio.sleep(.1)
        self.updates.append(self.update_message(13,text="new"))
        result=await asyncio.wait_for(running,2)
        self.assertTrue(result["ok"],result)
        value=result["result"]
        self.assertEqual(value["matched_event"]["update"]["message"]["text"],"new")
        self.assertEqual(value["updates"][0]["event_seq"],value["matched_event"]["seq"])
        self.assertEqual(value["update_keys"],[value["matched_event"]["update_key"]])
        self.assertFalse(value["acknowledged"])
        self.assertFalse(value["complete"])
        calls=self.count("getUpdates")
        self.updates=[]
        # A retained observation is sufficient even without a new poll.
        retained=await self.good("bot_actor_updates_capture",wait_match=wait|{"timeout_seconds":0})
        self.assertEqual(retained["matched_event"],value["matched_event"])
        self.assertEqual(self.count("getUpdates"),calls)
        self.assertEqual(self.offset_calls,[])
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_updates_capture"],
                                             peer_ids=[self.mid,405])
        denied=await self.call("bot_actor_updates_capture",wait_match=wait|{"timeout_seconds":0})
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(denied["error"]["kind"],"bot_actor_update_timeout")

    async def test_matched_capture_timeout_provider_error_and_queue_visibility(self):
        self.updates=[self.update_message(21,text="old"),self.update_message(22,text="new")]
        wait={"after":0,"match":{"update_kind":"message"},"predicate":
            {"op":"equals","path":["update","message","text"],"value":"new"},"timeout_seconds":.25}
        missed=await self.call("bot_actor_updates_capture",wait_match=wait,limit=1)
        self.assertFalse(missed["ok"],missed)
        self.assertEqual(missed["error"]["kind"],"bot_actor_update_timeout")
        self.assertFalse(missed["error"]["complete"])
        self.assertEqual(self.offset_calls,[])
        self.reject="getUpdates"
        failed=await self.call("bot_actor_updates_capture",wait_match=wait)
        self.assertEqual(failed["error"]["kind"],"provider_rejected")
        self.reject=None
        rejected=await self.call("bot_actor_updates_peek",wait_match=wait)
        self.assertEqual(rejected["error"]["kind"],"invalid_request")

    async def test_matched_capture_scenario_recovery_keeps_original_budget(self):
        import datetime
        self.updates=[self.update_message(31,text="fixture")]
        # Simulate a read step interrupted after its durable start, then
        # a later native observation that must not extend the old deadline.
        sc={"network":"main","account":"alice","target":"probe"}
        plan={"run_id":"matched-recover","steps":[{"id":"wait","action":"bot_actor_updates_capture","scope":sc,
            "args":{"wait_match":{"after":0,"match":{"update_kind":"message"},"timeout_seconds":1}}}]}
        from telyx.scenario import ScenarioRun
        parsed=ScenarioRun.model_validate(plan)
        self.core.scenarios.preflight(parsed)
        self.core.scenarios.store.reserve(parsed)
        self.core.scenarios.store.start_step(plan["run_id"],0,parsed.steps[0])
        old=(datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(seconds=3)).isoformat()
        with self.core.journal.db:
            self.core.journal.db.execute("UPDATE scenario_steps SET started_at=? WHERE run_id=?",(old,plan["run_id"]))
        await self.good("bot_actor_updates_capture")
        polls=self.count("getUpdates")
        result=await self.core.dispatch("scenario_run",plan)
        self.assertFalse(result["ok"],result)
        self.assertEqual(result["steps"][0]["started_at"],old)
        self.assertEqual(result["steps"][0]["response"]["error"]["kind"],"bot_actor_update_timeout")
        self.assertEqual(self.count("getUpdates"),polls)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)

    async def test_matched_capture_cancel_does_not_ack_or_dispatch_following_step(self):
        self.updates=[]
        self.poll_release=asyncio.Event()
        sc={"network":"main","account":"alice","target":"probe"}
        plan={"run_id":"matched-cancel","steps":[
            {"id":"capture","action":"bot_actor_updates_capture","scope":sc,
             "parallel_group":"work","parallel_lane":"bot","args":{"wait_seconds":1,
             "wait_match":{"after":0,"match":{"update_kind":"message"},"timeout_seconds":30}}},
            {"id":"later","action":"bot_actor_send","scope":sc,
             "parallel_group":"work","parallel_lane":"bot","args":{"chat_id":101,"text":"never"}},
        ]}
        task=asyncio.create_task(self.core.dispatch("scenario_run",plan))
        await asyncio.wait_for(self.poll_entered.wait(),2)
        cancel=await self.core.dispatch("scenario_cancel",{"run_id":plan["run_id"]})
        self.assertTrue(cancel["ok"],cancel)
        self.poll_release.set()
        result=await asyncio.wait_for(task,2)
        self.assertEqual(result["status"],"cancelled",result)
        self.assertEqual(result["steps"][0]["response"]["error"]["kind"],"scenario_wait_cancelled")
        self.assertEqual(result["steps"][1]["disposition"],"skipped")
        self.assertEqual(self.count("sendMessage"),0)
        self.assertEqual(self.offset_calls,[])
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)

    async def test_matched_capture_parallel_lane_correlation_and_replay(self):
        self.updates=[self.update_message(41,text="other")]
        sc={"network":"main","account":"alice","target":"probe"}
        def step(id,action,args,lane=None):
            result={"id":id,"action":action,"args":args}
            if action not in ("fixture","assert"):
                result["scope"]=sc
            if lane:
                result.update(parallel_group="exchange",parallel_lane=lane)
            return result
        def ref(id,*path):
            return {"$ref":id,"path":list(path)}
        plan={"run_id":"matched-lanes","steps":[
            step("cursor","checkpoint",{}),
            step("query","fixture",{"value":"target"}),
            step("capture","bot_actor_updates_capture",{"wait_match":{
                "after":ref("cursor","result","cursor"),"timeout_seconds":2,
                "match":{"update_kind":"message"},"predicate":{"op":"equals",
                    "path":["update","message","text"],"value":ref("query","result")}}},"bot"),
            step("sender","bot_actor_send",{"chat_id":101,"text":"reply"},"user"),
            step("answer","bot_actor_send",{"chat_id":101,
                "reply_to":ref("capture","result","updates",0,"message","message_id"),
                "text":"matched"},"bot"),
            step("assert","assert",{"actual":ref("capture","result","updates",0,"message","text"),"equals":"target"}),
        ]}
        task=asyncio.create_task(self.core.dispatch("scenario_run",plan))
        for _ in range(100):
            if self.count("sendMessage"):
                break
            await asyncio.sleep(.01)
        self.assertEqual(self.count("sendMessage"),1)
        self.updates.append(self.update_message(42,text="target"))
        result=await asyncio.wait_for(task,3)
        self.assertTrue(result["ok"],result)
        self.assertEqual(self.count("sendMessage"),2)
        self.assertEqual(self.offset_calls,[])
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual(self.count("sendMessage"),2)

    async def test_ack_authority_prefix_change_and_lost_response(self):
        self.updates=[self.update_message(1),self.update_message(2,405),self.update_message(3)]
        full=await self.good("bot_actor_updates_capture")
        keys=[row["update_key"] for row in full["updates"]]
        self.account.ai_access=AccountAccess(mode="custom_access",
            methods=["bot_actor_updates_capture","bot_actor_updates_ack","events"],peer_ids=[self.mid,101])
        page=await self.good("bot_actor_updates_capture")
        self.assertTrue(page["peer_selection_partial"])
        self.assertEqual([row["update_id"] for row in page["updates"]],[1,3])
        events=await self.good("events",after=0)
        self.assertEqual([row["update"]["update_id"] for row in events],[1,3])
        blocked=await self.call("bot_actor_updates_ack","denied-peer",update_keys=keys)
        self.assertEqual(blocked["error"]["kind"],"authority_peer_denied")
        blocked=await self.call("bot_actor_updates_ack","skip-peer",update_keys=[keys[0],keys[2]])
        self.assertEqual(blocked["error"]["kind"],"bot_actor_queue_prefix_changed")
        self.assertEqual(self.offset_calls,[])
        self.account.ai_access=AccountAccess(mode="full_management")
        self.updates[0]["message"]["text"]="Changed"
        stale=await self.call("bot_actor_updates_ack","changed",update_keys=keys)
        self.assertEqual(stale["error"]["kind"],"bot_actor_queue_prefix_changed")
        page=await self.good("bot_actor_updates_capture")
        args={"update_keys":[row["update_key"] for row in page["updates"]]}
        self.ack_response_lost=True
        result=await self.call("bot_actor_updates_ack","lost-ack",**args)
        self.assertEqual(result["outcome"],"outcome_unknown")
        self.assertEqual(result["progress"]["offset"],4)
        self.assertEqual(await self.call("bot_actor_updates_ack","lost-ack",**args),result)
        self.assertEqual(self.offset_calls,[4])
        self.assertEqual(self.updates,[])
        self.assertEqual(len(await self.good("events",after=0)),4)

    async def test_long_poll_releases_account_and_bot_locks_but_serializes_queue(self):
        self.updates=[self.update_message(51)]
        initial=await self.good("bot_actor_updates_capture")
        key=initial["update_keys"][0]
        self.poll_release=asyncio.Event()
        waiting=asyncio.create_task(self.call("bot_actor_updates_capture",wait_seconds=7,limit=3))
        ack=None
        try:
            await asyncio.wait_for(self.poll_entered.wait(),2)
            ack=asyncio.create_task(self.call("bot_actor_updates_ack","concurrent-ack",update_keys=[key]))
            await asyncio.sleep(0)
            self.assertEqual(self.offset_calls,[])
            # An unrelated actor effect using the same bot/account locks
            # must complete even while the native getUpdates request waits.
            sent=await asyncio.wait_for(self.good("bot_actor_send","during-wait",chat_id=101,text="fixture"),2)
            self.assertGreater(sent["message_id"],0)
            self.assertFalse(ack.done())
        finally:
            self.poll_release.set()
        page=await waiting
        self.assertTrue(page["ok"],page)
        self.assertEqual(page["result"]["updates"][0]["event_seq"],initial["updates"][0]["event_seq"])
        result=await ack
        self.assertTrue(result["ok"],result)
        self.assertEqual(self.offset_calls,[52])
        self.assertIn(("getUpdates",{"limit":3,"timeout":7}),self.calls)
        self.assertEqual(self.updates,[])

    async def test_long_poll_rechecks_authority_before_journal_commit(self):
        self.updates=[self.update_message(52)]
        self.poll_release=asyncio.Event()
        task=asyncio.create_task(self.call("bot_actor_updates_capture",wait_seconds=9))
        try:
            await asyncio.wait_for(self.poll_entered.wait(),2)
            self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_updates_peek"])
        finally:
            self.poll_release.set()
        result=await task
        self.assertFalse(result["ok"],result)
        self.assertEqual(result["error"]["kind"],"authority_method_denied")
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM events").fetchone()[0],0)
        self.assertEqual(self.offset_calls,[])

    async def test_specialized_update_projection_and_private_metadata(self):
        from telyx.bot_actor import update_projection
        from telyx.values import digest
        chat={"id":-101,"type":"group"}
        member={"user":{"id":205},"status":"member"}
        message={"message_id":12,"chat":chat,"from":{"id":101},
                 "users_shared":{"request_id":7,"users":[{"user_id":205},{"user_id":206}]},
                 "forward_origin":{"type":"channel","chat":{"id":-202,"type":"channel"},"message_id":8,"date":1},
                 "web_app_data":{"button_text":"Fixture","data":"private_app_data"}}
        raw=[
            {"message":message},
            {"chat_member":{"chat":chat,"from":{"id":101},"date":2,"old_chat_member":member,
                "new_chat_member":{**member,"status":"administrator","can_delete_messages":True}}},
            {"chat_join_request":{"chat":chat,"from":{"id":205},"user_chat_id":205,"date":3,
                "invite_link":{"invite_link":"https://t.me/+privatefixture","creator":{"id":101},"is_primary":False}}},
            {"message_reaction":{"chat":chat,"message_id":12,"user":{"id":206},"date":4,
                "old_reaction":[],"new_reaction":[{"type":"emoji","emoji":"heart"}]}},
            {"message_reaction_count":{"chat":chat,"message_id":12,"date":5,
                "reactions":[{"type":{"type":"custom_emoji","custom_emoji_id":"7"},"total_count":3}]}},
            {"chat_boost":{"chat":chat,"boost":{"boost_id":"b","add_date":6,"expiration_date":8,
                "source":{"source":"premium","user":{"id":207}}}}},
            {"pre_checkout_query":{"id":"q","from":{"id":205},"currency":"XTR","total_amount":123,
                "invoice_payload":"private_invoice","order_info":{"name":"private_name"}}},
            {"shipping_query":{"id":"s","from":{"id":205},"invoice_payload":"private_invoice",
                "shipping_address":{"street_line1":"private_street"}}},
            {"purchased_paid_media":{"from":{"id":205},"paid_media_payload":"private_paid"}},
            {"subscription":{"user":{"id":205},"state":"active","invoice_payload":"private_invoice"}},
            {"widget_query":{"id":"w","from":{"id":205},"chat":chat,"message_id":12,
                "type":{"type":"sent_transaction","wallet":{"address":"private_wallet"}},"data":"private_widget"}},
            {"stopped_message_generation":{"chat":chat,"draft_id":0,"message_thread_id":6}},
            {"future_kind":{"from":{"id":205},"secret":"private_unknown"}}
        ]
        self.updates=[{"update_id":i,**row} for i,row in enumerate(raw,1)]
        result=await self.good("bot_actor_updates_capture")
        self.assertEqual(result["metadata_only_count"],1)
        rows=result["updates"]
        self.assertEqual(rows[0]["related_peer_ids"],[-202,-101,101,205,206])
        self.assertEqual(rows[0]["message"]["service"]["web_app_data"]["data_sha256"],digest("private_app_data"))
        self.assertEqual(rows[1]["old_member"]["status"],"member")
        self.assertTrue(rows[1]["new_member"]["rights"]["can_delete_messages"])
        self.assertEqual(rows[2]["invite"]["invite_link_sha256"],digest("https://t.me/+privatefixture"))
        self.assertEqual(rows[3]["related_peer_ids"],[-101,206])
        self.assertEqual(rows[4]["reactions"][0]["total_count"],3)
        self.assertEqual(rows[5]["source"]["user_id"],207)
        self.assertEqual(rows[6]["total_amount"],123)
        self.assertEqual(rows[9]["state"],"active")
        self.assertEqual(rows[10]["query_type"]["type"],"sent_transaction")
        self.assertEqual(rows[11]["draft_id"],0)
        text=json.dumps(result)
        for secret in ("private_app_data","privatefixture","private_invoice","private_name","private_street",
                       "private_paid","private_wallet","private_widget","private_unknown"):
            self.assertNotIn(secret,text)
        self.assertEqual(await self.good("bot_actor_updates_capture"),result)
        # Explicitly scoped identities are checked on current and retained
        # evidence, including shared-user and forward-source identities.
        self.account.ai_access=AccountAccess(mode="custom_access",
            methods=["bot_actor_updates_capture","events"],peer_ids=[self.mid,-101,101,205])
        filtered=await self.good("bot_actor_updates_capture")
        self.assertTrue(filtered["peer_selection_partial"])
        self.assertNotIn(1,[row["update_id"] for row in filtered["updates"]])
        self.assertNotIn(4,[row["update_id"] for row in filtered["updates"]])
        retained=await self.good("events",after=0)
        self.assertNotIn(1,[row["update"]["update_id"] for row in retained])

    async def test_private_webhook_auth_commit_retry_and_transport_dedup(self):
        import httpx2 as httpx
        from telyx.webhook_ingress import webhook_app
        from telyx.local_api import api_app
        secret_file=self.state/"probe.webhook-secret"
        secret_file.write_text("fixture-private-webhook-secret")
        secret_file.chmod(0o600)
        self.account.targets["probe"].webhook_secret_file=str(secret_file)
        route="/v1/webhook/main/alice/probe"
        headers={"X-Telegram-Bot-Api-Secret-Token":"fixture-private-webhook-secret"}
        update=self.update_message(81)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=webhook_app(self.core)),
                                     base_url="http://localhost") as client:
            self.assertEqual((await client.post(route,json=update)).status_code,401)
            self.assertEqual((await client.post(route,json=update,headers={"X-Telegram-Bot-Api-Secret-Token":"wrong"})).status_code,401)
            self.assertEqual((await client.post("/v1/webhook/test/alice/probe",json=update,headers=headers)).status_code,401)
            self.assertEqual((await client.post(route,json=[],headers=headers)).status_code,400)
            self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM events").fetchone()[0],0)
            # Simulate local commit failure: no HTTP success may be sent.
            from unittest.mock import patch
            with patch.object(self.core.journal,"capture_bot_updates",side_effect=OSError("fixture")):
                self.assertEqual((await client.post(route,json=update,headers=headers)).status_code,503)
            self.assertEqual((await client.post(route,json=update,headers=headers)).json(),{"ok":True})
            self.assertEqual((await client.post(route,json=update,headers=headers)).json(),{"ok":True})
            self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM events").fetchone()[0],1)
            # The same native object from polling reuses the committed event.
            self.updates=[update]
            result=await self.good("bot_actor_updates_capture")
            self.assertEqual(result["updates"][0]["capture_transport"],"authenticated_webhook")
            self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM events").fetchone()[0],1)
            self.assertEqual(self.offset_calls,[])
            secret_file.write_text("changed-private-secret")
            self.assertEqual((await client.post(route,json=update,headers=headers)).status_code,401)
            self.assertEqual((await client.post("/v1/status",json={},headers=headers)).status_code,404)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_app(self.core)),
                                     base_url="http://localhost") as client:
            self.assertEqual((await client.post(route,json=update,headers=headers)).status_code,404)
        self.assertNotIn("fixture-private-webhook-secret",str(self.core.journal.db.execute("SELECT payload FROM events").fetchall()))

    async def test_webhook_journey_uses_private_ingress_without_polling_or_repeated_effects(self):
        import httpx2 as httpx
        from qualification.hosted_plan import native_plan
        from telyx.bot_actor import update_projection
        from telyx.local_api import api_app, request, run_private_http
        from telyx.webhook_ingress import webhook_app
        from telyx.scenario import operation_id

        secret_file=self.state/"probe.webhook-secret"
        secret_file.write_text("fixture-webhook-journey-secret")
        secret_file.chmod(0o600)
        self.account.targets["probe"].webhook_secret_file=str(secret_file)
        scope=encode(["main","alice","probe"])
        route="/v1/webhook/main/alice/probe"
        headers={"X-Telegram-Bot-Api-Secret-Token":"fixture-webhook-journey-secret"}
        run_id="webhook-journey"
        plan=native_plan(SCOPE,run_id,3,webhook=True)
        challenge="telyx-lanes:"+hashlib.sha256(run_id.encode()).hexdigest()[:32]
        session=self.core.sessions["alice"]
        answered=asyncio.Event()
        effects=[]
        user_messages={7:{"message_id":7,"text":"prior history"}}
        self.updates=[self.update_message(7,text="prior queue")]
        prior_queue=copy.deepcopy(self.updates)
        prior_history=copy.deepcopy(user_messages)
        original_api=self.core.lifecycle.api

        # Keep the actual Core, journal and BotActor boundary. Only the
        # provider and MTProto client observations are synthetic.
        def api_for(token,network,timeout):
            api=original_api(token,network,timeout)
            original=api.call
            async def call(method,**params):
                if method=="getUpdates":
                    self.calls.append((method,copy.deepcopy(params)))
                    raise TelyxError("provider_rejected",provider_code=409)
                result=await original(method,**params)
                if method=="sendMessage":
                    self.assertEqual(params["reply_parameters"]["message_id"],81)
                    self.assertEqual(params["text"],challenge+":ready")
                    user_messages[172]={"kind":"message","message_id":172,"outgoing":False,
                        "reply_to":171,"text":params["text"],"buttons":[[
                        {"text":"Confirm","callback_key":"v2:fixture-webhook-button"}]]}
                    self.core.journal.observe(scope,user_messages[172])
                elif method=="answerCallbackQuery":
                    self.assertEqual(params["callback_query_id"],"exact-callback")
                    answered.set()
                elif method=="editMessageText":
                    self.assertEqual(params["text"],challenge+":done")
                    user_messages[172].update(kind="edit",text=params["text"],buttons=[])
                    self.core.journal.observe(scope,user_messages[172])
                elif method=="deleteMessage":
                    self.assertEqual(params["message_id"],31)
                    user_messages.pop(172)
                return result
            api.call=call
            return api
        self.core.lifecycle.api=api_for

        server=asyncio.create_task(run_private_http(
            api_app(self.core),self.state/"api.sock",lifespan="off",
            additional=((webhook_app(self.core),self.state/"webhook.sock","off"),)))
        try:
            async with asyncio.timeout(5):
                while not (await request(self.state,"status"))["ok"]:
                    await asyncio.sleep(.01)
            async with httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=str(self.state/"webhook.sock"),retries=0),
                    base_url="http://localhost",trust_env=False) as ingress:
                async def deliver(update):
                    response=await ingress.post(route,json=update,headers=headers)
                    self.assertEqual(response.status_code,200,response.text)
                    self.assertEqual(response.json(),{"ok":True})

                async def history(target,limit,before_id):
                    await session.identity(target)
                    return [copy.deepcopy(user_messages[mid]) for mid in sorted(user_messages,reverse=True)
                            if before_id is None or mid<before_id][:limit]

                async def prepare(action,req,*,authorize=lambda:None):
                    await session.identity(req.target)
                    async def invoke():
                        authorize()
                        effects.append((action,req.operation_id))
                        if action=="send":
                            self.assertEqual(req.text,challenge+":request")
                            update=self.update_message(81,text=req.text)
                            # Correct text in a different native chat, then
                            # matching polling evidence after the cursor.
                            await deliver(self.update_message(79,chat=405,text=req.text))
                            polling=update_projection(self.update_message(80,text=req.text))
                            polling["capture_transport"]="polling"
                            self.core.journal.capture_bot_updates(scope,[polling])
                            self.assertEqual((await ingress.post(route,json=update)).status_code,401)
                            await deliver(update)
                            await deliver(update)
                            user_messages[171]={"message_id":171,"text":req.text,"outgoing":True}
                            return copy.deepcopy(user_messages[171])
                        self.assertEqual(action,"delete_message")
                        self.assertEqual(req.message_id,171)
                        user_messages.pop(req.message_id)
                        return {"message_id":req.message_id,"deleted":True}
                    return invoke

                async def prepare_click(req,authorize,*,progress):
                    await session.identity(req.target)
                    self.assertEqual(req.message_id,172)
                    self.assertEqual(req.callback_key,"v2:fixture-webhook-button")
                    async def invoke():
                        authorize()
                        effects.append(("click",req.operation_id))
                        # Wait until the bot lane is actually observing; no
                        # sleeps used to guess the provider delivery order.
                        async with asyncio.timeout(2):
                            while not any(row[1]=="callback" and row[-1] is None
                                    for row in self.core.scenarios.store.rows(run_id)):
                                await asyncio.sleep(.01)
                        message=copy.deepcopy(self.messages[(101,31)])
                        wrong={"update_id":82,"callback_query":{"id":"wrong-callback",
                            "from":{"id":101},"message":{**message,"message_id":99},"data":challenge}}
                        exact={"update_id":83,"callback_query":{"id":"exact-callback",
                            "from":{"id":101},"message":message,"data":challenge}}
                        await deliver(wrong)
                        await deliver(exact)
                        await deliver(exact)
                        await asyncio.wait_for(answered.wait(),2)
                        return {"message_id":req.message_id,"callback_acknowledged":True}
                    return invoke,{}

                session.prepare=prepare
                session.prepare_context_click=prepare_click
                session.history=history
                # LifecycleSession is a deliberately small provider fixture.
                # Reuse the shared fake client diagnostics for timeout reads.
                from fixture_core import FakeSession
                session.local_status=FakeSession.local_status.__get__(session)
                # Discriminator: the unchanged polling plan cannot run
                # with an active webhook; no user or bot mutation starts.
                old=await request(self.state,"scenario_run",native_plan(SCOPE,"polling-conflict",1))
                self.assertEqual(old["status"],"failed",old)
                self.assertEqual(old["steps"][0]["response"]["error"]["kind"],"provider_rejected",old)
                self.assertEqual(old["steps"][0]["response"]["error"]["provider_code"],409)
                self.assertEqual(effects,[])
                self.assertEqual(self.count("sendMessage"),0)
                polls=self.count("getUpdates")
                self.assertGreater(polls,0)
                result=await request(self.state,"scenario_run",plan)
                self.assertTrue(result["ok"],result)
                self.assertEqual(result["status"],"passed")
                rows={row["id"]:row["response"] for row in result["steps"]}
                for name,update_id in (("incoming",81),("callback",83)):
                    event=rows[name]["result"]
                    self.assertEqual(event["update"]["capture_transport"],"authenticated_webhook")
                    self.assertEqual(event["update"]["update_id"],update_id)
                    self.assertEqual(self.core.journal.bot_update(scope,event["update_key"])["seq"],event["seq"])
                self.assertEqual(rows["answer"]["intent"]["update_key"],rows["callback"]["result"]["update_key"])
                self.assertEqual(rows["observed_edit"]["result"]["message_id"],172)
                self.assertEqual(self.count("getUpdates"),polls)
                self.assertEqual(self.offset_calls,[])
                self.assertEqual(self.updates,prior_queue)
                self.assertEqual(effects,[(action,operation_id(run_id,step)) for action,step in
                    (("send","send"),("click","click"),("delete_message","cleanup_send"))])
                for method in ("sendMessage","answerCallbackQuery","editMessageText","deleteMessage"):
                    self.assertEqual(self.count(method),1)
                self.assertFalse(any(method in ("setWebhook","deleteWebhook") for method,_ in self.calls))
                self.assertEqual(user_messages,prior_history)
                self.assertEqual((await request(self.state,"history",{**SCOPE,"limit":10}))["result"],
                                 list(prior_history.values()))
                self.assertEqual(self.messages,{})
                retained=await request(self.state,"events",{**SCOPE,"after":0})
                native=[event for event in retained["result"] if event.get("kind")=="bot_update"]
                self.assertEqual([event["update"]["update_id"] for event in native],[79,80,81,82,83])
                before_calls=copy.deepcopy(self.calls)
                self.assertEqual(await request(self.state,"scenario_run",plan),result)
                self.assertEqual(self.calls,before_calls)

                # A delegated wait cannot reveal a webhook row outside the
                # selected peer grant, even though ingress is operator-owned.
                self.account.ai_access=AccountAccess(mode="custom_access",
                    methods=["wait_event"],peer_ids=[self.mid,101])
                miss=await request(self.state,"wait_event",{**SCOPE,"after":0,
                    "timeout_seconds":0,"match":{"kind":"bot_update"},
                    "predicate":{"op":"equals","path":["update","update_id"],"value":79}})
                self.assertFalse(miss["ok"],miss)
                self.assertEqual(miss["error"]["kind"],"event_timeout")
                self.assertNotIn("update",miss.get("result",{}))
                poll_only=await request(self.state,"wait_event",{**SCOPE,"after":0,
                    "timeout_seconds":0,"match":{"kind":"bot_update"},
                    "predicate":{"op":"all","conditions":[
                        {"op":"equals","path":["update","update_id"],"value":80},
                        {"op":"equals","path":["update","capture_transport"],"value":"authenticated_webhook"}]}})
                self.assertEqual(poll_only["error"]["kind"],"event_timeout",poll_only)
                self.assertEqual(self.count("getUpdates"),polls)
        finally:
            server.cancel()
            await asyncio.gather(server,return_exceptions=True)

    async def test_answer_retained_callback_after_ack_and_replay(self):
        sent=await self.good("bot_actor_send","keyboard-retained",chat_id=101,text="Click",
                            inline_keyboard=[[{"text":"Confirm","callback_data":"fixture"}]])
        self.updates=[{"update_id":42,"callback_query":{"id":"callback-retained","from":{"id":101},
            "message":self.messages[(101,sent["message_id"])],"data":"fixture"}}]
        page=await self.good("bot_actor_updates_capture")
        key=page["updates"][0]["update_key"]
        await self.good("bot_actor_updates_ack","ack-retained",update_keys=[key])
        args={"chat_id":101,"message_id":sent["message_id"],"callback_query_id":"callback-retained",
              "update_key":key,"text":"OK"}
        result=await self.call("bot_actor_answer_callback","answer-retained",**args)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.call("bot_actor_answer_callback","answer-retained",**args),result)
        self.assertEqual(self.count("answerCallbackQuery"),1)
        blocked=await self.call("bot_actor_answer_callback","wrong-retained",**{**args,"message_id":999})
        self.assertEqual(blocked["error"]["kind"],"bot_actor_callback_not_observed")
        self.assertEqual(self.count("answerCallbackQuery"),1)

    async def test_payload_and_media_native_route_scoped_acknowledgement(self):
        payload={"kind":"contact","phone_number":"+15550102000","first_name":"Synthetic"}
        sent=await self.good("bot_actor_send_payload","contact",chat_id=101,payload=payload,
                            business_connection_id="biz",topic_id=3,reply_to=5)
        self.assertTrue(sent["payload_verified"])
        self.assertEqual(sent["affected_peer_ids"],[101,405])
        self.assertNotIn(payload["phone_number"],json.dumps(sent))
        location=await self.good("bot_actor_send_payload","location",chat_id=101,
            payload={"kind":"location","latitude":12.5,"longitude":-18.25,"accuracy_radius":3})
        self.assertTrue(location["payload_verified"])
        raw=b"bot-side fixture"
        media={"filename":"fixture.txt","content_base64":base64.b64encode(raw).decode(),
               "caption":"Fixture","entities":[{"kind":"MessageEntityBold","offset":0,"length":7}]}
        args={"chat_id":101,"media_kind":"document","media":media}
        sent=await self.call("bot_actor_send_media","doc",**args)
        self.assertTrue(sent["ok"],sent)
        self.assertEqual(sent["result"]["source"],{"sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw)})
        self.assertFalse(sent["result"]["delivery_bytes_verified"])
        self.assertNotIn("not-in-projection",json.dumps(sent))
        self.assertEqual(await self.call("bot_actor_send_media","doc",**args),sent)
        self.assertEqual(len(self.uploads),1)
        self.assertEqual(self.uploads[0][3],raw)
        self.assertEqual(self.uploads[0][4]["caption_entities"],[{"type":"bold","offset":0,"length":7}])
        self.bad_reply=True
        bad=await self.call("bot_actor_send_media","bad-doc",**args)
        self.assertEqual(bad["outcome"],"outcome_unknown")
        self.assertEqual(await self.call("bot_actor_send_media","bad-doc",**args),bad)
        self.assertEqual(len(self.uploads),2)

    async def test_specialized_payloads_and_live_location_lifecycle(self):
        venue={"kind":"venue","latitude":10.0,"longitude":20.0,"title":"Synthetic place","address":"Fixture",
               "provider":"foursquare","venue_id":"example","venue_type":"test"}
        v=await self.good("bot_actor_send_payload","venue",chat_id=101,payload=venue)
        self.assertEqual(v["payload"]["kind"],"venue")
        self.assertTrue(v["payload_verified"])
        self.assertNotIn("Synthetic place",json.dumps(v))
        self.assertNotIn("latitude",json.dumps(v))
        params=next(p for m,p in self.calls if m=="sendVenue")
        self.assertEqual(params["foursquare_id"],"example")
        dice={"kind":"dice","emoji":"🎲"}
        args={"chat_id":101,"payload":dice}
        d=await self.call("bot_actor_send_payload","dice",**args)
        self.assertTrue(d["ok"],d)
        self.assertEqual(d["result"]["native_random_value"],4)
        self.assertEqual(d,await self.call("bot_actor_send_payload","dice",**args))
        self.assertEqual(self.count("sendDice"),1)
        live={"kind":"live_location","latitude":10.0,"longitude":20.0,"period":600,
              "heading":90,"proximity_radius":100}
        l=await self.good("bot_actor_send_payload","live-location",chat_id=101,payload=live)
        self.assertEqual(l["payload"]["period"],600)
        sel={"chat_id":101,"message_id":l["message_id"]}
        edit=await self.good("bot_actor_live_location_edit","live-location-edit",**sel,
                             latitude=11.0,longitude=21.0,heading=180)
        self.assertTrue(edit["payload_verified"])
        self.assertEqual(edit["payload"]["kind"],"live_location")
        stopped=await self.good("bot_actor_live_location_stop","live-location-stop",**sel)
        self.assertTrue(stopped["live_location_stopped"])
        self.assertEqual(stopped["payload"]["kind"],"location")
        self.assertEqual(self.count("stopMessageLiveLocation"),1)
        with_unknown=await self.call("bot_actor_send_payload","venue-unrepresentable",chat_id=101,
                                    payload={**venue,"provider":"unsupported-by-bot-api"})
        self.assertFalse(with_unknown["ok"])
        self.assertEqual(self.count("sendVenue"),1)

    async def test_native_media_album_edit_and_exact_replay(self):
        raw=b"first album fixture"
        ref={"sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw)}
        await self.good("artifact_put",artifact=ref,offset=0,content_base64=base64.b64encode(raw).decode())
        files=[{"media_kind":"document","filename":"one.txt","artifact":ref,"caption":"One",
                "entities":[{"kind":"MessageEntityBold","offset":0,"length":3}]},
               {"media_kind":"document","filename":"two.txt","content_base64":"dHdv","caption":"Two"}]
        args={"chat_id":101,"files":files,"business_connection_id":"biz","topic_id":7,"reply_to":9,
              "silent":True,"protect_content":False}
        r=await self.call("bot_actor_send_album","album",**args)
        self.assertTrue(r["ok"],r)
        result=r["result"]
        self.assertTrue(result["complete"])
        self.assertEqual(result["media_group_id"],"fixture-group")
        self.assertEqual([row["caption"] for row in result["messages"]],["One","Two"])
        self.assertEqual(result["messages"][0]["source"],ref)
        self.assertFalse(result["delivery_bytes_verified"])
        self.assertEqual(result["affected_peer_ids"],[101,405])
        self.assertEqual(r["progress"]["stage"],"native_bot_media_ack")
        self.assertEqual([row["message_id"] for row in r["progress"]["messages"]],result["message_ids"])
        self.assertEqual(await self.call("bot_actor_send_album","album",**args),r)
        self.assertEqual(self.count("sendMediaGroup"),1)
        self.assertEqual([u[3] for u in self.uploads],[raw,b"two"])
        params=self.uploads[0][4]
        self.assertEqual(params["media"][0]["caption_entities"],[{"type":"bold","offset":0,"length":3}])
        self.assertEqual(params["message_thread_id"],7)
        self.assertEqual(params["reply_parameters"]["message_id"],9)
        self.assertTrue(params["disable_notification"])
        self.assertFalse(params["protect_content"])
        self.assertNotIn("not-in-projection",json.dumps(r))
        mid=result["message_ids"][0]
        edit={"chat_id":101,"message_id":mid,"business_connection_id":"biz",
              "media_kind":"document","media":{"filename":"new.txt","content_base64":"bmV3","caption":"New"},
              "inline_keyboard":[[{"text":"OK","callback_data":"fixture"}]]}
        r=await self.call("bot_actor_edit_media","edit",**edit)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["message_id"],mid)
        self.assertEqual(r["result"]["caption"],"New")
        self.assertEqual(await self.call("bot_actor_edit_media","edit",**edit),r)
        self.assertEqual(self.count("editMessageMedia"),1)
        self.assertEqual(self.uploads[-1][3],b"new")
        # A confirmed album is a legitimate source for exactly one Business
        # message, not authority to delete an arbitrary message in the connection.
        await self.good("bot_actor_business_message_delete","album-delete",
                        chat_id=101,message_id=result["message_ids"][1],business_connection_id="biz",
                        source_operation_id="album")
        r=await self.call("bot_actor_business_message_delete","wrong-album-delete",
                         chat_id=101,message_id=999,business_connection_id="biz",source_operation_id="album")
        self.assertEqual(r["error"]["kind"],"bot_actor_business_message_unconfirmed")
        self.assertEqual(self.count("deleteBusinessMessages"),1)

    async def test_media_album_partial_scope_group_content_failure_retains_only_verified_ids(self):
        files=[{"media_kind":"photo","filename":"a.png","content_base64":"YQ==","caption":"A"},
               {"media_kind":"video","filename":"b.mp4","content_base64":"Yg==","caption":"B"}]
        for fault,kind,count in (("partial","bot_actor_album_count_unconfirmed",1),
                                  ("wrong_group","bot_actor_album_group_unconfirmed",2),
                                  ("wrong_route","bot_actor_message_scope_mismatch",1),
                                  ("duplicate","bot_actor_album_identity_unconfirmed",1),
                                  ("wrong_caption","bot_actor_caption_unconfirmed",2)):
            self.album_fault=fault
            args={"chat_id":101,"files":files}
            r=await self.call("bot_actor_send_album",fault,**args)
            self.assertEqual(r["outcome"],"outcome_unknown",r)
            self.assertEqual(r["error"]["kind"],kind)
            self.assertEqual(len(r["progress"]["messages"]),count)
            self.assertTrue(all(row["chat_id"]==101 for row in r["progress"]["messages"]))
            self.assertEqual(await self.call("bot_actor_send_album",fault,**args),r)
        self.assertEqual(self.count("sendMediaGroup"),5)

    async def test_media_album_preflight_authority_and_dynamic_file_reference(self):
        raw=b"staged"
        ref={"sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw)}
        await self.good("artifact_put",artifact=ref,offset=0,content_base64=base64.b64encode(raw).decode())
        a={"filename":"a","media_kind":"document","artifact":ref}
        b={"filename":"b","media_kind":"document","content_base64":"Yg=="}
        for i,files in enumerate(([a],[a,b]*6,[a,{**b,"media_kind":"photo"}],
                                  [a,{**b,"filename":"bad\r\nheader"}],
                                  [a,{**b,"artifact":ref}])):
            r=await self.call("bot_actor_send_album","invalid-"+str(i),chat_id=101,files=files)
            self.assertEqual(r["error"]["kind"],"invalid_request",r)
        self.assertEqual(self.count("sendMediaGroup"),0)
        await self.good("bot_actor_identity")
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_send_album"],peer_ids=[self.mid,101])
        r=await self.call("bot_actor_send_album","denied",chat_id=405,files=[a,b])
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(self.count("sendMediaGroup"),0)
        self.account.ai_access=AccountAccess(mode="full_management")
        invalid={"run_id":"invalid-album-mixed-known","steps":[
            {"id":"first","action":"bot_actor_send","scope":SCOPE,"args":{"chat_id":101,"text":"fixture"}},
            {"id":"album","action":"bot_actor_send_album","scope":SCOPE,
             "args":{"chat_id":101,"files":[a,{**b,"media_kind":"photo",
                "caption":{"$ref":"first","path":["result","text"]}}]}}
        ]}
        result=await self.core.dispatch("scenario_run",invalid)
        self.assertFalse(result["ok"],result)
        self.assertEqual(self.count("sendMessage"),0)
        self.assertEqual(self.count("sendMediaGroup"),0)
        plan={"run_id":"native-album-edit","steps":[
            {"id":"fixture","action":"fixture","args":{"value":ref}},
            {"id":"album","action":"bot_actor_send_album","scope":SCOPE,
             "args":{"chat_id":101,"files":[{**a,"artifact":{"$ref":"fixture","path":["result"]}},b]}},
            {"id":"edit","action":"bot_actor_edit_media","scope":SCOPE,
             "args":{"chat_id":101,"message_id":{"$ref":"album","path":["result","message_ids",0]},
                     "media_kind":"document","media":{"filename":"new","artifact":{"$ref":"fixture","path":["result"]}}}}
        ]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["status"],"passed",r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(self.count("sendMediaGroup"),1)
        self.assertEqual(self.count("editMessageMedia"),1)

    async def test_actor_artifact_and_scenario_capture_ack(self):
        raw=b"actor staged media"
        ref={"sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw)}
        put=await self.good("artifact_put",artifact=ref,offset=0,content_base64=base64.b64encode(raw).decode())
        args={"chat_id":101,"media_kind":"document","media":{"filename":"fixture.txt","artifact":ref}}
        sent=await self.good("bot_actor_send_media","artifact",**args)
        self.assertEqual(sent["source"],ref)
        self.assertEqual(self.uploads[0][3],raw)
        media_plan={"run_id":"actor-artifact-reference","steps":[
            {"id":"input","action":"fixture","args":{"value":ref}},
            {"id":"send","action":"bot_actor_send_media","scope":SCOPE,
             "args":{"chat_id":101,"media_kind":"document","media":{"filename":"fixture.txt",
              "artifact":{"$ref":"input","path":["result"]}}}},
        ]}
        result=await self.core.dispatch("scenario_run",media_plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",media_plan),result)
        self.assertEqual(len(self.uploads),2)
        self.updates=[self.update_message(5)]
        plan={"run_id":"actor-queue","steps":[
            {"id":"capture","action":"bot_actor_updates_capture","scope":SCOPE,"args":{}},
            {"id":"ack","action":"bot_actor_updates_ack","scope":SCOPE,
             "args":{"update_keys":{"$ref":"capture","path":["result","update_keys"]}}},
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual(self.offset_calls,[6])



    async def test_transfer_partial_and_source_authority(self):
        one=await self.good("bot_actor_send","source1",chat_id=101,text="Source")
        two=await self.good("bot_actor_send","source2",chat_id=101,text="Source 2")
        mid=one["message_id"]
        args={"source_chat_id":101,"chat_id":405,"message_ids":[mid]}
        result=await self.call("bot_actor_transfer","forward",**args)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["origin_observed"])
        self.assertEqual(result["result"]["forward_origin"]["sender_id"],self.mid)
        self.assertEqual(await self.call("bot_actor_transfer","forward",**args),result)
        self.assertEqual(self.count("forwardMessage"),1)
        copied=await self.good("bot_actor_transfer","copy",**args,mode="copy")
        self.assertTrue(copied["source_mapping_verified"])
        self.transfer_partial=True
        bulk=await self.good("bot_actor_transfer","bulk",source_chat_id=101,chat_id=405,
                             message_ids=[mid,two["message_id"]])
        self.assertFalse(bulk["complete"])
        self.assertEqual(bulk["delivered_count"],1)
        self.assertFalse(bulk["source_mapping_verified"])
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_transfer"],peer_ids=[self.mid,405])
        denied=await self.call("bot_actor_transfer","denied-transfer",**args)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertEqual(self.count("forwardMessage"),1)

    async def test_poll_context_quiz_and_message_actions(self):
        sent=await self.good("bot_actor_poll_send","poll",chat_id=101,
                             question={"text":"Quiz?"},answers=[{"text":"A"},{"text":"B"}],
                             quiz=True,correct_answers=[1],anonymous=False)
        poll=sent["poll"]
        mid=sent["message_id"]
        self.assertEqual(poll["correct_option_ids"],[1])
        self.assertFalse(poll["is_closed"])
        self.assertTrue((await self.good("bot_actor_poll_stop","stop",chat_id=101,
                                         message_id=mid,poll_id=poll["poll_id"]))["poll"]["is_closed"])
        await self.good("bot_actor_pin_set","pin",chat_id=101,message_id=mid,pinned=True,silent=True)
        await self.good("bot_actor_pin_set","unpin",chat_id=101,message_id=mid,pinned=False)
        await self.good("bot_actor_reaction_set","react",chat_id=101,message_id=mid,reactions=[])
        await self.good("bot_actor_chat_action","typing",chat_id=101,action="typing")
        self.updates=[
            {"update_id":1,"poll_answer":{"poll_id":poll["poll_id"],"user":{"id":101},"option_ids":[1]}},
            {"update_id":2,"poll_answer":{"poll_id":"unrelated","user":{"id":101},"option_ids":[0]}},
        ]
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_updates_peek"],peer_ids=[self.mid,101])
        page=await self.good("bot_actor_updates_peek")
        self.assertTrue(page["peer_selection_partial"])
        self.assertEqual([u["update_id"] for u in page["updates"]],[1])
        self.assertEqual(page["updates"][0]["option_ids"],[1])

    async def test_caption_keyboard_and_business_evidence(self):
        sent=await self.good("bot_actor_send","text-for-edit",chat_id=101,text="test")
        mid=sent["message_id"]
        edited=await self.good("bot_actor_caption_set","caption",chat_id=101,message_id=mid,
                               caption="Changed",inline_keyboard=[[{"text":"A","callback_data":"a"}]])
        self.assertEqual(edited["caption"],"Changed")
        await self.good("bot_actor_keyboard_set","keyboard",chat_id=101,message_id=mid,inline_keyboard=[])
        business=await self.good("bot_actor_send","business-message",chat_id=101,text="Business",
                                 business_connection_id="biz")
        args={"message_id":business["message_id"],"business_connection_id":"biz","source_operation_id":"business-message"}
        denied=await self.call("bot_actor_business_message_delete","wrong-chat",chat_id=407,**args)
        self.assertEqual(denied["error"]["kind"],"bot_actor_business_message_unconfirmed")
        self.assertEqual(self.count("deleteBusinessMessages"),0)
        await self.good("bot_actor_business_message_read","read-business",chat_id=101,
                        message_id=business["message_id"],business_connection_id="biz")
        done=await self.call("bot_actor_business_message_delete","delete-business",chat_id=101,**args)
        self.assertTrue(done["ok"],done)
        self.assertEqual(await self.call("bot_actor_business_message_delete","delete-business",chat_id=101,**args),done)
        self.assertEqual(self.count("deleteBusinessMessages"),1)

    async def test_inline_exact_observation_and_replay(self):
        self.updates=[
            {"update_id":1,"inline_query":{"id":"query-1","from":{"id":101},"query":"find","offset":""}},
            {"update_id":2,"callback_query":{"id":"callback-inline","from":{"id":101},"inline_message_id":"inline-1","data":"click"}},
        ]
        page=await self.good("bot_actor_updates_capture")
        await self.good("bot_actor_updates_ack","ack-inline",update_keys=page["update_keys"])
        args={"query_id":"query-1","sender_id":101,"update_key":page["update_keys"][0],
              "articles":[{"id":"result","title":"Fixture","text":"Answer",
                           "inline_keyboard":[[{"text":"Confirm","callback_data":"click"}]]}]}
        wrong=await self.call("bot_actor_inline_answer","inline-wrong",**{**args,"sender_id":405})
        self.assertEqual(wrong["error"]["kind"],"bot_actor_inline_query_not_observed")
        done=await self.call("bot_actor_inline_answer","inline-answer",**args)
        self.assertTrue(done["ok"],done)
        self.assertEqual(await self.call("bot_actor_inline_answer","inline-answer",**args),done)
        self.assertEqual(self.count("answerInlineQuery"),1)
        native=next(p for m,p in self.calls if m=="answerInlineQuery")
        self.assertEqual(native["results"][0]["reply_markup"],
                         {"inline_keyboard":[[{"text":"Confirm","callback_data":"click"}]]})
        cb=await self.good("bot_actor_inline_callback","inline-callback",sender_id=101,
                           callback_query_id="callback-inline",inline_message_id="inline-1",update_key=page["update_keys"][1])
        self.assertTrue(cb["callback_answered"])

    async def test_interactive_read_and_effect_rejections_are_distinct(self):
        from unittest.mock import patch
        original=self.core.lifecycle.existing
        chat={"chat_id":101}
        rich={"rich_message":{"markdown":"**Fixture**"}}
        ephemeral={**chat,"receiver_user_id":101,"ephemeral_message_id":7}
        self.updates=[
            {"update_id":1,"inline_query":{"id":"query","from":{"id":101},"query":"fixture","offset":""}},
            {"update_id":2,"callback_query":{"id":"callback","from":{"id":101},"inline_message_id":"fixture","data":"fixture"}},
            {"update_id":3,"guest_message":{"message_id":7,"chat":{"id":101,"type":"private"},
                 "from":{"id":101},"guest_query_id":"guest","text":"fixture"}},
            {"update_id":4,"chosen_inline_result":{"result_id":"fixture","from":{"id":101},
                 "inline_message_id":"fixture","query":"fixture"}},
            {"update_id":5,"callback_query":{"id":"ephemeral-callback","from":{"id":101},
                 "message":{"message_id":0,"ephemeral_message_id":7,"receiver_user":{"id":101},
                            "chat":{"id":101,"type":"private"},"from":{"id":self.mid}},"data":"fixture"}},
            {"update_id":6,"widget_query":{"id":"widget-query","from":{"id":101},"chat":{"id":101,"type":"private"},
                 "message_id":7,"type":{"type":"data"},"data":"fixture"}},
        ]
        keys=(await self.good("bot_actor_updates_capture"))["update_keys"]
        source={"sender_id":101,"inline_message_id":"fixture","update_key":keys[3]}
        cases=[
            ("inline_answer","answerInlineQuery",{"sender_id":101,"query_id":"query","update_key":keys[0],"articles":[
                {"id":"fixture","title":"Fixture","text":"Fixture"}]}),
            ("inline_callback","answerCallbackQuery",{**source,"callback_query_id":"callback","update_key":keys[1]}),
            ("guest_answer","answerGuestQuery",{**chat,"guest_query_id":"guest","update_key":keys[2],
                "result":{"kind":"article","id":"fixture","title":"Fixture","text":"Fixture"}}),
            ("inline_edit","editMessageText",{**source,**rich}),
            ("inline_widget_edit","editMessageWidgetData",{**source,"chat_data":"fixture"}),
            ("ephemeral_send","sendMessage",{**chat,"receiver_user_id":101,"text":"Fixture"}),
            ("ephemeral_edit","editEphemeralMessageText",{**ephemeral,**rich}),
            ("ephemeral_delete","deleteEphemeralMessage",ephemeral),
            ("ephemeral_callback","answerCallbackQuery",{**ephemeral,"callback_query_id":"ephemeral-callback","update_key":keys[4]}),
            ("rich_send","sendRichMessage",{**chat,**rich}),
            ("rich_edit","editMessageText",{**chat,"message_id":7,**rich}),
            ("draft_send","sendMessageDraft",{**chat,"draft_id":7,"text":"Fixture"}),
            ("widget_send","sendWidget",{**chat,"html":"<p>Fixture</p>"}),
            ("shared_widget_send","sendSharedWidget",{**chat,"widget_id":"fixture"}),
            ("widget_answer","answerWidgetQuery",{"sender_id":101,"widget_query_id":"widget-query","update_key":keys[5]}),
            ("widget_edit","editMessageWidgetData",{**chat,"message_id":7,"chat_data":"fixture"}),
            ("shared_widget_edit","editSharedWidgetData",{"widget_id":"fixture","public_data":"fixture"}),
            ("topic_create","createForumTopic",{**chat,"name":"Fixture"}),
            ("topic_edit","editForumTopic",{**chat,"topic_id":7,"name":"Fixture"}),
            ("topic_action","closeForumTopic",{**chat,"topic_id":7,"action":"close"}),
            ("live_photo_send","sendLivePhoto",{**chat,"photo":{"file_id":"photo"},"video":{"file_id":"video"}}),
            ("live_photo_edit","editMessageMedia",{**chat,"message_id":7,"photo":{"file_id":"photo"},"video":{"file_id":"video"}}),
        ]
        for suffix,native,args in cases:
            with self.subTest(method=suffix):
                calls=0
                async def existing(*params):
                    nonlocal calls
                    calls+=1
                    if calls==2:
                        raise TelyxError("provider_rejected",provider_code=400)
                    return await original(*params)
                method="bot_actor_"+suffix
                op="interactive-recheck-"+suffix
                before=self.count(native)
                with patch.object(self.core.lifecycle,"existing",side_effect=existing):
                    result=await self.call(method,op,**args)
                    self.assertEqual(calls,2,result)
                    self.assertEqual(result.get("outcome"),"not_submitted",result)
                    self.assertEqual(result["error"]["kind"],"provider_read_rejected")
                    self.assertFalse(result["error"]["effect_dispatched"])
                    self.assertEqual(self.count(native),before)
                    self.assertEqual(await self.call(method,op,**args),result)
                    self.assertEqual(calls,2)
                # The same valid contract reaches the effect only under a new
                # explicit intent; a native 4xx at that boundary is different.
                op="interactive-effect-rejected-"+suffix
                self.reject=native
                try:
                    result=await self.call(method,op,**args)
                    self.assertEqual(result["outcome"],"provider_rejected",result)
                    self.assertEqual(result["error"]["kind"],"provider_rejected")
                    self.assertEqual(result["progress"]["stage"],"bot_actor_interactive_submission")
                    self.assertEqual(self.count(native),before+1)
                    self.assertEqual(await self.call(method,op,**args),result)
                    self.assertEqual(self.count(native),before+1)
                finally:
                    self.reject=None

    async def test_interactive_multipart_integrity_failure_is_not_submitted(self):
        from telyx.models import ArtifactRef,Scope
        files=[b"first-fixture-upload",b"second-fixture-upload"]
        refs=[{"sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw)} for raw in files]
        for ref,raw in zip(refs,files):
            await self.good("artifact_put",artifact=ref,offset=0,content_base64=base64.b64encode(raw).decode())
        scope=Scope.model_validate(SCOPE)
        store=self.core.artifacts(scope,encode([scope.network,scope.account,scope.target]))
        path,_=store.paths(ArtifactRef.model_validate(refs[1]))
        path.write_bytes(b"X"*len(files[1]))  # Second file complete by size, not by content.
        rich={"blocks":[{"type":"document","media":{"upload":{"filename":f"fixture-{i}.bin","artifact":ref}}}
                        for i,ref in enumerate(refs)]}
        args={"chat_id":101,"rich_message":rich}
        result=await self.call("bot_actor_rich_send","corrupt-rich-upload",**args)
        self.assertEqual(result.get("outcome"),"not_submitted",result)
        self.assertEqual(result["error"]["kind"],"artifact_integrity_mismatch")
        self.assertFalse(result["error"]["effect_dispatched"])
        self.assertEqual(self.count("sendRichMessage"),0)
        self.assertEqual(len(self.uploads),0)
        path.write_bytes(files[1])
        self.assertEqual(await self.call("bot_actor_rich_send","corrupt-rich-upload",**args),result)
        self.assertEqual(self.count("sendRichMessage"),0)
        await self.good("bot_actor_rich_send","repaired-rich-upload",**args)
        self.assertEqual(self.count("sendRichMessage"),1)
        self.assertEqual([item[3] for item in self.uploads],files)

    async def test_interactive_effect_failures_preserve_submission_distinction(self):
        from unittest.mock import patch
        args={"chat_id":101,"rich_message":{"markdown":"Fixture"}}
        original=self.core.lifecycle.existing
        async def existing(*params):
            token,api,actor=await original(*params)
            call=api.call
            async def lost(method,**fields):
                value=await call(method,**fields)
                if method=="sendRichMessage":
                    if fault=="lost":
                        raise TelyxError("outcome_unknown",transport_phase="response_body")
                    value.pop("rich_message")

                return value
            api.call=lost
            return token,api,actor
        for count,fault,stage in ((1,"lost","bot_actor_interactive_submission"),(2,"malformed","native_bot_media_ack")):
            with self.subTest(fault=fault),patch.object(self.core.lifecycle,"existing",side_effect=existing):
                op="interactive-"+fault
                unknown=await self.call("bot_actor_rich_send",op,**args)
                self.assertEqual(unknown["outcome"],"outcome_unknown",unknown)
                self.assertEqual(unknown["progress"]["stage"],stage)
                self.assertEqual(await self.call("bot_actor_rich_send",op,**args),unknown)
                self.assertEqual(self.count("sendRichMessage"),count)

    async def test_rich_inline_guest_edit_draft_and_private_topics(self):
        from unittest.mock import patch
        from telyx.bot_actor import inline_result
        self.updates=[
            {"update_id":1,"inline_query":{"id":"query-1","from":{"id":101},"query":"fixture","offset":""}},
            {"update_id":2,"guest_message":{"message_id":7,"chat":{"id":101,"type":"private"},
                "from":{"id":101},"guest_query_id":"guest-q","text":"fixture"}},
            {"update_id":3,"chosen_inline_result":{"result_id":"rich","from":{"id":101},
                "inline_message_id":"inline-id","query":"fixture"}},
        ]
        page=await self.good("bot_actor_updates_capture")
        await self.good("bot_actor_updates_ack","p1-ack",update_keys=page["update_keys"])
        rich={"blocks":[{"type":"heading","text":"Fixture","size":2},
                        {"type":"table","cells":[[{"text":"Value","align":"center","valign":"middle"}]]},
                        {"type":"details","summary":"More","blocks":[{"type":"paragraph","text":"Nested"}]},
                        {"type":"buttons","buttons":[{"text":"OK","callback_data":"ok","style":"success"}]}]}
        results=[{"kind":"rich_article","id":"rich","title":"Rich","rich_message":rich},
                 {"kind":"payload","id":"contact","payload":{"kind":"contact","phone_number":"+15550100000","first_name":"Fixture"}},
                 {"kind":"payload","id":"location","title":"Location","payload":{"kind":"location","latitude":1.0,"longitude":2.0}},
                 {"kind":"cached","id":"cached","media_kind":"mpeg4_gif","file_id":"fixture-file"}]
        args={"sender_id":101,"query_id":"query-1","update_key":page["update_keys"][0],"results":results}
        with patch("telyx.bot_actor.inline_result",wraps=inline_result) as convert:
            done=await self.call("bot_actor_inline_answer","p1-inline",**args)
            self.assertTrue(done["ok"],done)
            self.assertEqual(convert.call_count,len(results))
            self.assertEqual(await self.call("bot_actor_inline_answer","p1-inline",**args),done)
            self.assertEqual(convert.call_count,len(results))
        self.assertEqual(self.count("answerInlineQuery"),1)
        sent=next(p["results"] for m,p in self.calls if m=="answerInlineQuery")
        self.assertEqual(sent[0]["input_message_content"]["rich_message"],rich)
        self.assertEqual(sent[3]["mpeg4_file_id"],"fixture-file")
        self.assertEqual(sent[1]["type"],"contact")
        self.assertEqual(sent[2]["type"],"location")
        wrong=await self.call("bot_actor_guest_answer","p1-wrong",chat_id=405,
            guest_query_id="guest-q",update_key=page["update_keys"][1],result=results[0])
        self.assertFalse(wrong["ok"])
        self.assertEqual(self.count("answerGuestQuery"),0)
        with patch("telyx.bot_actor.inline_result",wraps=inline_result) as convert:
            guest=await self.good("bot_actor_guest_answer","p1-guest",chat_id=101,
                guest_query_id="guest-q",update_key=page["update_keys"][1],result=results[0])
            self.assertEqual(convert.call_count,1)
        self.assertEqual(guest["inline_message_id"],"guest-result")
        source={"source_operation_id":"p1-guest","inline_message_id":"guest-result"}
        edit_guest=await self.call("bot_actor_inline_edit","guest-edit",**source,text="Changed")
        self.assertTrue(edit_guest["ok"],edit_guest)
        self.assertEqual(await self.call("bot_actor_inline_edit","guest-edit",**source,text="Changed"),edit_guest)
        before=self.count("editMessageText")
        for changed in ({"inline_message_id":"another"},{"source_operation_id":"p1-inline"}):
            bad=await self.call("bot_actor_inline_edit","bad-guest-"+next(iter(changed)),
                                **{**source,**changed},text="No")
            self.assertFalse(bad["ok"],bad)
        self.assertEqual(self.count("editMessageText"),before)
        await self.good("bot_actor_inline_widget_edit","guest-widget-edit",**source,chat_data="data")
        edit=await self.good("bot_actor_inline_edit","p1-edit",sender_id=101,
            inline_message_id="inline-id",update_key=page["update_keys"][2],rich_message=rich)
        self.assertFalse(edit["content_verified"])
        self.assertTrue(edit["edited"])
        topic=await self.good("bot_actor_topic_create","p1-topic",chat_id=101,name="Fixture")
        self.assertEqual(topic["topic_id"],70)
        await self.good("bot_actor_topic_edit","p1-topic-edit",chat_id=101,topic_id=70,name="Renamed")
        draft=await self.good("bot_actor_draft_send","p1-draft",chat_id=101,topic_id=70,draft_id=8,
                              text="Working",can_stop=True)
        self.assertFalse(draft["persisted_message"])
        draft2=await self.good("bot_actor_draft_send","p1-draft-rich",chat_id=101,topic_id=70,draft_id=8,
                               rich_message=rich,keep_on_stop=True)
        self.assertTrue(draft2["ephemeral"])
        message=await self.good("bot_actor_rich_send","p1-rich",chat_id=101,topic_id=70,rich_message=rich)
        self.assertEqual(message["rich_content"]["block_types"],["heading","table","details","buttons"])
        self.assertFalse(message["content_verified"])
        await self.good("bot_actor_rich_edit","p1-rich-edit",chat_id=101,message_id=message["message_id"],
                        rich_message={"markdown":"**Changed**"})
        self.assertEqual(self.count("sendRichMessage"),1)

    async def test_widget_shared_state_and_exact_query_workflow(self):
        widget=await self.good("bot_actor_widget_send","widget-create",chat_id=101,
            html="<p>Fixture</p>",public_data="public",chat_data="private-data",
            is_shared=True,allow_queries=True)
        self.assertEqual(widget["widget"]["id"],"shared-fixture")
        self.assertEqual(widget["widget_fields_matched"],{"html":True,"public_data":True,"chat_data":True})
        self.assertNotIn("private-data",json.dumps(widget))
        self.assertNotIn("<p>Fixture</p>",json.dumps(widget))
        self.assertFalse(widget["content_verified"])
        resent=await self.good("bot_actor_shared_widget_send","widget-reuse",chat_id=102,
            widget_id=widget["widget"]["id"],chat_data="second")
        self.assertEqual(resent["widget"]["id"],"shared-fixture")
        self.updates=[{"update_id":1,"widget_query":{"id":"wq","from":{"id":101},
            "chat":{"id":101,"type":"private"},"message_id":widget["message_id"],
            "chat_instance":"fixture","type":{"type":"data"},"data":"opaque-input",
            "widget_id":"shared-fixture"}}]
        page=await self.good("bot_actor_updates_capture")
        await self.good("bot_actor_updates_ack","widget-ack",update_keys=page["update_keys"])
        args={"sender_id":101,"widget_query_id":"wq","update_key":page["update_keys"][0],"data":"opaque-response"}
        wrong=await self.call("bot_actor_widget_answer","widget-wrong",**{**args,"sender_id":102})
        self.assertFalse(wrong["ok"])
        self.assertEqual(self.count("answerWidgetQuery"),0)
        done=await self.call("bot_actor_widget_answer","widget-answer",**args)
        self.assertTrue(done["ok"],done)
        self.assertEqual(await self.call("bot_actor_widget_answer","widget-answer",**args),done)
        self.assertEqual(self.count("answerWidgetQuery"),1)
        self.assertNotIn("opaque-response",json.dumps(done))
        await self.good("bot_actor_widget_edit","widget-local-edit",chat_id=101,
            message_id=widget["message_id"],chat_data="")
        await self.good("bot_actor_shared_widget_edit","widget-global-edit",widget_id="shared-fixture",
            public_data="updated",cache_time=30)
        self.account.ai_access=AccountAccess(mode="custom_access",
            methods=["bot_actor_shared_widget_edit"],peer_ids=[101,self.mid])
        blocked=await self.call("bot_actor_shared_widget_edit","widget-outside-scope",
                                widget_id="shared-fixture",public_data="restricted")
        self.assertFalse(blocked["ok"])
        self.assertEqual(self.count("editSharedWidgetData"),1)

    async def test_topic_draft_rich_scenario_replays(self):
        await self.good("bot_actor_identity")
        topic={"$ref":"topic","path":["result","topic_id"]}
        plan={"run_id":"rich-topic-workflow","steps":[
            {"id":"topic","action":"bot_actor_topic_create","scope":SCOPE,
             "args":{"chat_id":101,"name":"Fixture"}},
            {"id":"draft","action":"bot_actor_draft_send","scope":SCOPE,
             "args":{"chat_id":101,"topic_id":topic,"draft_id":17,
                     "rich_message":{"markdown":"Working"}}},
            {"id":"send","action":"bot_actor_rich_send","scope":SCOPE,
             "args":{"chat_id":101,"topic_id":topic,
                     "rich_message":{"blocks":[{"type":"paragraph","text":"Complete"}]}}},
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual(self.count("createForumTopic"),1)
        self.assertEqual(self.count("sendRichMessageDraft"),1)
        self.assertEqual(self.count("sendRichMessage"),1)

    async def test_inline_edit_peer_authority_and_invalid_rich_content(self):
        self.updates=[{"update_id":1,"chosen_inline_result":{"result_id":"rich","from":{"id":101},
                             "inline_message_id":"inline-id","query":"fixture"}}]
        page=await self.good("bot_actor_updates_capture")
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_inline_edit"],
                                              peer_ids=[101,self.mid])
        edit=await self.call("bot_actor_inline_edit","restricted-edit",sender_id=101,
            inline_message_id="inline-id",update_key=page["update_keys"][0],text="Fixture")
        self.assertFalse(edit["ok"])
        self.assertEqual(self.count("editMessageText"),0)
        self.account.ai_access=AccountAccess(mode="full_management")
        invalid=await self.call("bot_actor_rich_send","invalid-rich",chat_id=101,
                                rich_message={"html":"<b>A</b>","markdown":"**A**"})
        self.assertFalse(invalid["ok"])
        self.assertEqual(self.count("sendRichMessage"),0)

    async def test_nested_rich_media_upload_cached_inline_and_draft(self):
        raw=b"fixture-photo"
        ref={"sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw)}
        await self.good("artifact_put",artifact=ref,offset=0,content_base64=base64.b64encode(raw).decode())
        rich={"blocks":[{"type":"paragraph","text":["Nested ",{"type":"bold","text":["strong",{"type":"italic","text":" and emphasis"}]}]},
            {"type":"list","items":[{"has_checkbox":True,"is_checked":True,"blocks":[
                {"type":"photo","media":{"upload":{"filename":"fixture.jpg","artifact":ref}},
                 "caption":{"text":"Photo","credit":{"type":"italic","text":"Fixture"}}}]}]},
            {"type":"collage","blocks":[{"type":"video","media":{"file_id":"fixture-video"}},
                                       {"type":"photo","media":{"file_id":"fixture-photo"}}]},
            {"type":"pullquote","text":{"type":"url","text":"Link","url":"https://example.invalid"}},
            {"type":"map","location":{"latitude":1.0,"longitude":2.0},"zoom":12},
            {"type":"buttons","buttons":[{"text":"Copy","copy_text":{"text":"fixture"}}]}]}
        args={"chat_id":101,"rich_message":rich}
        result=await self.call("bot_actor_rich_send","rich-multipart",**args)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.call("bot_actor_rich_send","rich-multipart",**args),result)
        self.assertEqual(self.count("sendRichMessage"),1)
        native=self.uploads[-1]
        self.assertEqual(native[1:4],("content0","fixture.jpg",raw))
        block=native[4]["rich_message"]["blocks"][1]["items"][0]["blocks"][0]
        self.assertEqual(block["photo"],{"type":"photo","media":"attach://content0"})
        self.assertNotIn("upload",json.dumps(native[4]))
        retained=json.loads(self.core.journal.db.execute("select intent from operations where id='rich-multipart'").fetchone()[0])
        self.assertEqual(retained["content_files"][0]["artifact"],ref)
        await self.good("bot_actor_rich_edit","rich-edit-multipart",chat_id=101,
            message_id=result["result"]["message_id"],rich_message={
                "markdown":"![fixture](tg://photo?id=fixture)",
                "media":[{"id":"fixture","type":"photo","media":{"upload":{"filename":"fixture.jpg","artifact":ref}}}]})
        self.assertEqual(self.uploads[-1][4]["rich_message"]["media"],[
            {"id":"fixture","media":{"type":"photo","media":"attach://content0"}}])
        blocked=await self.call("bot_actor_draft_send","rich-draft-upload",chat_id=101,draft_id=7,rich_message=rich)
        self.assertFalse(blocked["ok"],blocked)
        self.assertEqual(self.count("sendRichMessageDraft"),0)
        await self.good("bot_actor_draft_send","rich-cached-draft",chat_id=101,draft_id=7,
            rich_message={"blocks":[{"type":"photo","media":{"file_id":"fixture-photo"}}]})
        await self.good("bot_actor_draft_send","thinking-draft",chat_id=101,draft_id=8)
        self.assertEqual(next(p for m,p in self.calls if m=="sendMessageDraft")["text"],"")

    async def test_ephemeral_namespace_callback_and_replay(self):
        chat=-1000000000101
        result=await self.call("bot_actor_ephemeral_send","ephemeral",chat_id=chat,receiver_user_id=101,
                               text="Private fixture",inline_keyboard=[[{"text":"OK","callback_data":"ok"}]])
        self.assertTrue(result["ok"],result)
        r=result["result"];eid=r["ephemeral_message_id"]
        self.assertEqual(r["message_id"],0)
        self.assertFalse(r["ordinary_message_available"])
        self.assertFalse(r["delivery_verified"])
        replay=await self.call("bot_actor_ephemeral_send","ephemeral",chat_id=chat,receiver_user_id=101,
                               text="Private fixture",inline_keyboard=[[{"text":"OK","callback_data":"ok"}]])
        self.assertEqual(result,replay)
        self.assertEqual(self.count("sendMessage"),1)
        self.updates=[{"update_id":1,"callback_query":{"id":"ephemeral-cb","from":{"id":101},
             "message":{"message_id":0,"ephemeral_message_id":eid,"receiver_user":{"id":101},
                        "chat":{"id":chat,"type":"supergroup"},"from":{"id":self.mid}},"data":"ok"}}]
        page=await self.good("bot_actor_updates_capture")
        self.assertIn(101,page["updates"][0]["related_peer_ids"])
        await self.good("bot_actor_updates_ack","ephemeral-ack",update_keys=page["update_keys"])
        common={"chat_id":chat,"receiver_user_id":101,"ephemeral_message_id":eid}
        key=page["update_keys"][0]
        bad=await self.call("bot_actor_ephemeral_callback","ephemeral-wrong",**{**common,"receiver_user_id":405},
                            callback_query_id="ephemeral-cb",update_key=key)
        self.assertFalse(bad["ok"])
        self.assertEqual(self.count("answerCallbackQuery"),0)
        await self.good("bot_actor_ephemeral_callback","ephemeral-callback",**common,
                        callback_query_id="ephemeral-cb",update_key=key)
        await self.good("bot_actor_ephemeral_edit","ephemeral-edit",**common,rich_message={"markdown":"**Edited**"})
        await self.good("bot_actor_ephemeral_edit","ephemeral-media",**common,media={"type":"photo","source":{"file_id":"photo"}})
        await self.good("bot_actor_ephemeral_send","ephemeral-reply",callback_query_id="ephemeral-cb",
                        update_key=key,text="Reply")
        await self.good("bot_actor_ephemeral_delete","ephemeral-delete",**common)
        self.assertEqual(self.count("deleteMessage"),0)
        self.assertEqual(self.count("deleteEphemeralMessage"),1)
        self.account.ai_access=AccountAccess(mode="custom_access",methods=["bot_actor_ephemeral_send"],
                                              peer_ids=[chat,self.mid])
        denied=await self.call("bot_actor_ephemeral_send","ephemeral-denied",chat_id=chat,receiver_user_id=101,text="No")
        self.assertFalse(denied["ok"])
        self.assertEqual(self.count("sendMessage"),2)

    async def test_live_photo_and_inline_widget_media_family(self):
        raw=b"synthetic-photo"
        photo={"upload":{"filename":"photo.jpg","content_base64":base64.b64encode(raw).decode()}}
        video={"upload":{"filename":"video.mp4","content_base64":base64.b64encode(b"synthetic-motion").decode()}}
        result=await self.good("bot_actor_live_photo_send","live-photo",chat_id=101,photo=photo,video=video,caption="Fixture")
        self.assertEqual(result["media"]["live_photo"]["file_unique_id"],"motion-fixture")
        self.assertEqual(result["live_photo_static"]["file_unique_id"],"static-fixture")
        self.assertFalse(result["delivery_bytes_verified"])
        params=self.uploads[-1][4]
        self.assertEqual((params["photo"],params["live_photo"]),("attach://content0","attach://content1"))
        await self.good("bot_actor_live_photo_edit","live-photo-edit",chat_id=101,message_id=result["message_id"],
                        photo={"file_id":"static"},video={"file_id":"motion"})
        self.updates=[
            {"update_id":1,"inline_query":{"id":"widget-inline","from":{"id":101},"query":"test","offset":""}},
            {"update_id":2,"chosen_inline_result":{"result_id":"widget","from":{"id":101},"query":"test","inline_message_id":"widget-message"}},
        ]
        page=await self.good("bot_actor_updates_capture")
        await self.good("bot_actor_updates_ack","new-inline-ack",update_keys=page["update_keys"])
        await self.good("bot_actor_inline_answer","widget-results",sender_id=101,query_id="widget-inline",
                        update_key=page["update_keys"][0],results=[
            {"kind":"widget_article","id":"widget","title":"Fixture","html":"<p>Fixture</p>"},
            {"kind":"shared_widget_article","id":"shared","title":"Reuse","widget_id":"widget-id","chat_data":"fixture"}])
        native=next(p["results"] for m,p in self.calls if m=="answerInlineQuery")
        self.assertEqual(native[0]["input_message_content"],{"html":"<p>Fixture</p>"})
        self.assertEqual(native[1]["input_message_content"],{"widget_id":"widget-id","chat_data":"fixture"})
        selector={"sender_id":101,"inline_message_id":"widget-message","update_key":page["update_keys"][1]}
        await self.good("bot_actor_inline_widget_edit","inline-widget-edit",**selector,chat_data="new")
        await self.good("bot_actor_inline_edit","inline-media",**selector,media={"type":"photo","source":{"file_id":"photo"}})
        for action in ("close","reopen","unpin_all","delete"):
            await self.good("bot_actor_topic_action","topic-"+action,chat_id=101,topic_id=7,action=action)

    async def test_rich_scenario_can_use_staged_artifact_reference(self):
        await self.good("bot_actor_identity")
        raw=b"scenario-rich"
        artifact={"sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw)}
        await self.good("artifact_put",artifact=artifact,offset=0,content_base64=base64.b64encode(raw).decode())
        plan={"run_id":"rich-upload-workflow","steps":[
            {"id":"stage","action":"fixture","args":{"value":artifact}},
            {"id":"send","action":"bot_actor_rich_send","scope":SCOPE,"args":{"chat_id":101,
                "rich_message":{"blocks":[{"type":"document","media":{"upload":{"filename":"fixture.bin",
                    "artifact":{"$ref":"stage","path":["result"]}}}}]}}}]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual(self.count("sendRichMessage"),1)

del LifecycleFixture
