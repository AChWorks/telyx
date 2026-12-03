# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import copy
import json
import base64
import hashlib
from types import SimpleNamespace

from telyx.config import AccountAccess, TelyxError
from telyx.store import encode
from test_core import SCOPE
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
        self.uploads=[]
        self.restricted=False
        self.added=[]
        self.reject=None
        self.bad_reply=False
        self.readback_failure=False
        self.business_owner=405
        self.business_enabled=True
        self.native_id=30
        original=self.provider.api
        def make_api(token,network,timeout):
            fallback=original(token,network,timeout)
            async def call(method,**params):
                self.calls.append((method,copy.deepcopy(params)))
                if method==self.reject:
                    raise TelyxError("provider_rejected",provider_code=400)
                if method=="getChat":
                    return {"id":params["chat_id"],"type":"private","first_name":"Fixture","username":"destination_fixture"}
                if method=="getChatMember":
                    return {"user":{"id":params["user_id"]},"status":"administrator","can_delete_messages":True}
                if method=="getBusinessConnection":
                    return {"id":params["business_connection_id"],"user":{"id":self.business_owner},
                            "user_chat_id":self.business_owner,"is_enabled":self.business_enabled,
                            "rights":{"can_reply":True}}
                if method=="getUpdates":
                    self.assertNotIn("allowed_updates",params)
                    if "offset" in params:
                        self.offset_calls.append(params["offset"])
                        self.updates=[row for row in self.updates if row["update_id"]>=params["offset"]]
                        if self.ack_response_lost:
                            raise TelyxError("outcome_unknown")
                    return copy.deepcopy(self.updates[:params.get("limit",100)])
                if method in ("sendMessage","editMessageText"):
                    if method=="sendMessage":
                        self.native_id+=1
                    mid=params.get("message_id",self.native_id)
                    value={"message_id":mid,"chat":{"id":params["chat_id"],"type":"private"},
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
                    self.messages[(params["chat_id"],mid)]=copy.deepcopy(value)
                    if self.bad_reply:
                        value["chat"]["id"]=999
                    return value
                if method in ("sendContact","sendLocation"):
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
                    else:
                        row["location"]={key:params[key] for key in ("latitude","longitude","horizontal_accuracy") if key in params}
                    return row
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
                if self.bad_reply:
                    row["chat"]["id"]=999
                return row
            return SimpleNamespace(call=call,call_file=call_file)
        self.core.lifecycle.api=make_api

    async def good(self,method,op=None,**params):
        response=await self.call(method,op,**params)
        self.assertTrue(response["ok"],response)
        return response["result"]

    def count(self,method):
        return sum(m==method for m,_ in self.calls)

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


del LifecycleFixture
