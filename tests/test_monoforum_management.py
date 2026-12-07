# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Direct-message channel configuration and exact user-thread boundary tests."""
import copy
import unittest
from datetime import datetime,timezone

from telethon import functions,types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from fixture_chats import channel_full,ACCOUNT,PHOTO
from fixture_peers import ContextFixture,CHANNEL,HUMAN,native_message

STAMP=datetime(2026,12,3,tzinfo=timezone.utc)


class MonoforumManagementTests(ContextFixture, unittest.IsolatedAsyncioTestCase):

    async def fixture(self,mode="normal",count=105):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        channel=copy.deepcopy(CHANNEL)
        channel.creator=True
        mono=types.Channel(901,"Direct messages",PHOTO,STAMP,megagroup=True,
                           monoforum=True,creator=False,access_hash=22,linked_monoforum_id=channel.id)
        mmid=peer_id(mono)
        users=[copy.deepcopy(HUMAN)]+[
            types.User(500+i,first_name="Fixture",access_hash=900+i) for i in range(count-1)]
        entities={peer_id(x):x for x in (channel,mono,*users)}
        dialogs={user.id:types.MonoForumDialog(types.PeerUser(user.id),5000-i*2,
                 0,0,2,1,unread_mark=True,nopaid_messages_exception=i==0)
                 for i,user in enumerate(users)}
        state={"price":0}
        writes=[]
        calls=[]
        original=self.client.get_entity.side_effect
        async def entity(selector):
            return copy.deepcopy(entities[selector]) if selector in entities else original(selector)
        self.client.get_entity.side_effect=entity
        def message(mid,thread):
            m=native_message(mono,mid=mid,sender=types.PeerUser(thread),outgoing=False)
            m.date=STAMP
            m.saved_peer_id=types.PeerUser(thread)
            return m
        def enable(value=True,stars=0):
            channel.broadcast_messages_allowed=value
            channel.linked_monoforum_id=mono.id if value else None
            state["price"]=stars
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.channels.GetFullChannelRequest):
                target=entities[peer_id(req.channel)]
                if writes and mode=="readback_lost" and target.id==mono.id:
                    raise ConnectionError()
                full=channel_full(copy.deepcopy(target),"Fixture")
                if target.id==mono.id:
                    full.chats.extend([copy.deepcopy(channel),copy.deepcopy(target)])
                    full.full_chat.send_paid_messages_stars=state["price"]
                    if writes and mode=="wrong_parent":
                        for item in full.chats:
                            if item.id==mono.id:item.linked_monoforum_id=channel.id+1
                return full
            if isinstance(req,functions.account.GetPaidMessagesRevenueRequest):
                self.assertEqual(peer_id(req.parent_peer),mmid)
                self.assertIn(peer_id(req.user_id),dialogs)
                return types.account.PaidMessagesRevenue(17)
            if isinstance(req,functions.channels.UpdatePaidMessagesPriceRequest):
                self.assertEqual(peer_id(req.channel),peer_id(channel))
                writes.append(req)
                if mode=="lost":
                    raise ConnectionError()
                enable(bool(req.broadcast_messages_allowed),req.send_paid_messages_stars)
                return types.Updates([],[],[channel,mono],STAMP,1)
            if isinstance(req,(functions.messages.GetSavedDialogsRequest,
                               functions.messages.GetSavedDialogsByIDRequest,
                               functions.messages.GetSavedHistoryRequest,
                               functions.messages.ReadSavedHistoryRequest)):
                self.assertEqual(peer_id(req.parent_peer),mmid)
            if isinstance(req,functions.messages.GetSavedDialogsRequest):
                ids=list(dialogs)
                start=ids.index(peer_id(req.offset_peer))+1 if req.offset_id else 0
                selected=ids[start:start+req.limit]
                rows=[copy.deepcopy(dialogs[i]) for i in selected]
                messages=[message(dialogs[i].top_message,i) for i in selected]
                if mode=="bad_cursor" and messages:
                    messages[-1].saved_peer_id=types.PeerUser(999999)
                return types.messages.SavedDialogsSlice(len(ids),rows,messages,[],
                                                        [entities[i] for i in selected])
            if isinstance(req,functions.messages.GetSavedDialogsByIDRequest):
                uid=peer_id(req.ids[0])
                row=copy.deepcopy(dialogs[uid])
                if mode=="wrong_dialog":
                    row.peer=types.PeerUser(999999)
                return types.messages.SavedDialogs([row],[],[],[entities[uid]])
            if isinstance(req,functions.messages.GetSavedHistoryRequest):
                uid=peer_id(req.peer)
                top=dialogs[uid].top_message
                mids=[i for i in (top,top-1) if not req.offset_id or i<req.offset_id][:req.limit]
                msgs=[message(i,uid) for i in mids]
                if mode=="wrong_message" and msgs:
                    msgs[0].saved_peer_id=types.PeerUser(999999)
                if len(mids)<2 and mids:
                    return types.messages.MessagesSlice(2,msgs,[],[],[])
                return types.messages.Messages(msgs,[],[],[])
            if isinstance(req,functions.messages.ReadReactionsRequest):
                self.assertEqual(peer_id(req.peer),mmid)
                self.assertIsNone(req.top_msg_id)
                uid=peer_id(req.saved_peer_id)
                writes.append(req)
                dialogs[uid].unread_reactions_count=0
                return types.messages.AffectedHistory(2,1,0)
            if isinstance(req,functions.messages.ReadSavedHistoryRequest):
                writes.append(req)
                if mode=="lost":
                    raise ConnectionError()
                if mode!="unchanged":
                    dialogs[peer_id(req.peer)].read_inbox_max_id=req.max_id
                return True
            raise AssertionError(type(req))
        self.client.side_effect=native
        assoc=await self.core.dispatch("peer_associate",{**ACCOUNT,"marked_id":mmid})
        self.assertTrue(assoc["ok"],assoc)
        return assoc["result"]["target"],mmid,channel,mono,users,dialogs,writes,calls,enable

    async def test_guided_artifacts_stage_in_final_user_thread_and_scenario(self):
        """Real scoped Core/Journal and native route, only provider I/O synthetic."""
        import asyncio
        import base64
        import hashlib
        from unittest.mock import Mock
        from fixture_core import SCOPE
        from fixture_media import CONTENT, document
        from fixture_terminal import scripted
        from telyx.models import CORE_METHODS
        from telyx.operator import Operator
        from telyx.operator_tasks import TaskMenu
        from telyx.operator_scenarios import ScenarioMenu
        from telyx.scenario import ARGUMENTS

        alias,mid,channel,mono,users,_,_,_,enable=await self.fixture(count=3)
        enable()
        scope={**SCOPE,"target":alias}
        first,final,third=(user.id for user in users)
        path=self.state/"guided-fixture.bin"
        path.write_bytes(CONTENT)
        ref={"sha256":hashlib.sha256(CONTENT).hexdigest(),"size":len(CONTENT)}
        sends,uploads,requests,messages=[],[],[],{}
        original=self.client.side_effect

        async def convert(stream,**options):
            self.assertEqual(stream.read(),CONTENT)
            uploads.append(stream.name)
            return None,types.InputMediaUploadedDocument(types.InputFile(1,1,stream.name,""),
                                                         "application/octet-stream",[]),False

        async def native(req):
            if isinstance(req,functions.messages.SendMediaRequest):
                self.assertEqual(peer_id(req.peer),mid)
                self.assertIsInstance(req.reply_to,types.InputReplyToMonoForum)
                thread=peer_id(req.reply_to.monoforum_peer_id)
                sends.append(thread)
                message_id=7000+len(sends)
                item=native_message(mono,mid=message_id,sender=types.PeerChannel(channel.id),
                                    text=req.message,outgoing=True)
                item.date=STAMP
                item.saved_peer_id=types.PeerUser(thread)
                item.media=document()
                item.entities=req.entities
                messages[message_id]=item
                return types.Updates([types.UpdateMessageID(message_id,req.random_id)],[],[],STAMP,1)
            return await original(req)

        async def readback(entity,ids):
            self.assertEqual(peer_id(entity),mid)
            return [messages.get(value) for value in ids]

        self.client.side_effect=native
        self.client._file_to_media.side_effect=convert
        self.client.get_messages.side_effect=readback
        loop=asyncio.get_running_loop()
        def invoke(method,payload):
            requests.append((method,copy.deepcopy(payload)))
            return asyncio.run_coroutine_threadsafe(
                self.core.dispatch(method,payload,trusted_caller="operator"),loop).result(timeout=10)

        optional=[name for name in CORE_METHODS["send_media"].model.model_json_schema()["properties"]
                  if name in ARGUMENTS["send_media"][1] and name not in {"artifact","content_base64"}]

        def operator(values):
            t,out=scripted("\n".join(values)+"\n")
            op=Operator(self.state,t,invoke=invoke)
            op.scope=dict(SCOPE)
            op.topic_context=(dict(SCOPE),{"topic_id":73})
            return op,out

        # Choose file, enter first thread then edit to the final thread
        # before Finish. Neither earlier route nor unrelated active target
        # may receive the bytes.
        values=["1",str(path),"",str(optional.index("thread_peer_id")+1),"1",str(first),
                str(len(optional)+1),"2","1","1",str(final),str(len(optional))]
        op,out=operator([*values,"1",""])
        result=await asyncio.to_thread(TaskMenu(op).execute,"send_media",scope)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["thread_peer_id"],final)
        self.assertEqual(sends,[final])
        self.assertEqual(op.scope,SCOPE)
        self.assertEqual(op.topic_context,(SCOPE,{"topic_id":73}))
        self.assertEqual([args for method,args in requests if method=="artifact_put"],
                         [{**scope,"thread_peer_id":final,"artifact":ref,"offset":0,
                           "content_base64":base64.b64encode(CONTENT).decode()}])
        for thread,expected in ((first,"missing"),(final,"complete"),(third,"missing")):
            result=await self.call(alias,"artifact_info",artifact=ref,thread_peer_id=thread)
            self.assertTrue(result["ok"],result)
            self.assertEqual(result["result"]["status"],expected)
        unrelated=await self.core.dispatch("artifact_info",{**SCOPE,"artifact":ref})
        self.assertEqual(unrelated["result"]["status"],"missing")

        # Selected thread is also exact; Cancel must not send or allocate
        # a durable operation. It may retain the explicitly staged file.
        requests.clear()
        op,out=operator(["1",str(path),"",str(len(optional)-1),"2"])
        op.topic_context=(scope,{"thread_peer_id":third})
        await asyncio.to_thread(TaskMenu(op).execute,"send_media",scope)
        self.assertEqual(sends,[final])
        self.assertIsNone(op.last_operation)
        self.assertEqual([args["thread_peer_id"] for method,args in requests if method=="artifact_put"],[third])

        # Author a literal Scenario route using the same deferred source.
        # Run the actual typed plan and verify consumption/readback.
        requests.clear()
        op,out=operator(["thread-send","1","1",str(path),"",
                         str(optional.index("thread_peer_id")+1),"1",str(first),str(len(optional))])
        op.scope=scope
        op.ready=Mock()
        menu=ScenarioMenu(op)
        menu.choose_action=Mock(return_value="send_media")
        step=await asyncio.to_thread(menu.step,[])
        self.assertEqual(step["scope"],scope)
        self.assertEqual(step["args"],{"filename":path.name,"artifact":ref,"thread_peer_id":first})
        self.assertEqual([args["thread_peer_id"] for method,args in requests if method=="artifact_put"],[first])
        self.assertEqual(sends,[final])
        plan={"run_id":"guided-thread-media","steps":[step]}
        result=await self.core.dispatch("scenario_run",plan,trusted_caller="operator")
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan,trusted_caller="operator"),result)
        self.assertEqual(sends,[final,first])
        self.assertEqual(uploads,[path.name,path.name])

    async def test_paid_message_revenue_thread_and_authority(self):
        alias,mid,channel,mono,users,_,writes,calls,enable=await self.fixture(count=2)
        enable()
        result=await self.call(alias,"paid_message_revenue_read",thread_peer_id=users[0].id)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["total_nonrefunded_spent_stars"],17)
        self.assertEqual(result["result"]["sender_id"],users[0].id)
        self.assertFalse(result["result"]["settlement_verified"])
        self.assertEqual(len([r for r in calls if isinstance(r,functions.account.GetPaidMessagesRevenueRequest)]),1)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["paid_message_revenue_read"],peer_ids=[mid])
        denied=await self.call(alias,"paid_message_revenue_read",thread_peer_id=users[0].id)
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(len([r for r in calls if isinstance(r,functions.account.GetPaidMessagesRevenueRequest)]),1)
        self.assertEqual(writes,[])

    async def test_exact_thread_moderation_and_replay(self):
        alias,mid,channel,mono,users,_,_,_,enable=await self.fixture(count=2)
        enable()
        messages={}
        for ident,thread in ((11,users[0].id),(12,users[0].id),(13,users[1].id)):
            msg=native_message(mono,mid=ident,outgoing=False)
            msg.saved_peer_id=types.PeerUser(thread)
            messages[ident]=msg
        self.client.get_messages.side_effect=lambda entity,ids:[messages.get(i) for i in ids]
        async def remove(entity,ids,revoke):
            self.assertEqual(peer_id(entity),mid)
            self.assertTrue(revoke)
            for i in ids: del messages[i]
            return [types.messages.AffectedMessages(1,len(ids))]
        self.client.delete_messages.side_effect=remove
        base=dict(thread_peer_id=users[0].id)
        wrong=await self.call(alias,"message_moderate_delete",operation_id="wrong-thread",
                              message_ids=[11,13],**base)
        self.assertEqual(wrong["error"]["kind"],"moderation_message_scope_mismatch")
        channel.creator=False
        channel.admin_rights=types.ChatAdminRights(manage_direct_messages=True)
        args=dict(operation_id="dm-moderate",message_ids=[11,12],**base)
        done=await self.call(alias,"message_moderate_delete",**args)
        self.assertTrue(done["ok"],done)
        self.assertTrue(done["result"]["absence_confirmed"])
        self.assertEqual(done["result"]["thread_peer_id"],users[0].id)
        self.assertEqual(await self.call(alias,"message_moderate_delete",**args),done)
        self.assertEqual(list(messages),[13])
        channel.admin_rights=types.ChatAdminRights(delete_messages=True)
        denied=await self.call(alias,"message_moderate_delete",operation_id="lost-role",
                              message_ids=[13],thread_peer_id=users[1].id)
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(self.client.delete_messages.await_count,1)

    async def moderation_batches(self,mode):
        alias,mid,channel,mono,users,_,_,_,enable=await self.fixture(count=2)
        enable()
        channel.creator=False
        channel.admin_rights=types.ChatAdminRights(manage_direct_messages=True)
        ids=list(range(1,206))
        batches=[ids[:100],ids[100:200],ids[200:]]
        messages={}
        for ident,thread in [(i,users[0].id) for i in ids]+[(999,users[1].id)]:
            msg=native_message(mono,mid=ident,outgoing=False)
            msg.saved_peer_id=types.PeerUser(thread)
            messages[ident]=msg
        reads=[]
        writes=[]
        async def read(entity,ids):
            reads.append(list(ids))
            self.assertEqual(peer_id(entity),mid)
            if mode=="late_scope_change" and len(reads)>1 and 205 in ids:
                messages[205].saved_peer_id=types.PeerUser(users[1].id)
            if mode=="second_readback_lost" and len(writes)==2:
                raise ConnectionError("synthetic readback failure")
            result=[messages.get(i) for i in ids]
            if mode=="first_role_loss" and len(reads)==1:
                channel.admin_rights=types.ChatAdminRights(delete_messages=True)
            return result
        async def remove(entity,ids,revoke):
            writes.append(list(ids))
            self.assertTrue(revoke)
            self.assertEqual(peer_id(entity),mid)
            if (mode=="first_provider_failure" and len(writes)==1 or
                    mode=="second_provider_failure" and len(writes)==2):
                raise ConnectionError("synthetic provider failure")
            for i in ids:
                del messages[i]
            if mode=="role_loss" and len(writes)==1:
                channel.admin_rights=types.ChatAdminRights(delete_messages=True)
            return [types.messages.AffectedMessages(1,len(ids))]
        self.client.get_messages.side_effect=read
        self.client.delete_messages.side_effect=remove
        args={"operation_id":"multi-"+mode,"message_ids":ids,"thread_peer_id":users[0].id}
        result=await self.call(alias,"message_moderate_delete",**args)
        snapshot=(list(reads),list(writes))
        self.assertEqual(await self.call(alias,"message_moderate_delete",**args),result)
        self.assertEqual((reads,writes),snapshot)
        self.assertIn(999,messages)
        return result,ids,batches,messages,reads,writes

    async def test_multibatch_moderation_avoids_redundant_first_batch_read(self):
        result,ids,batches,messages,reads,writes=await self.moderation_batches("normal")
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["message_ids"],ids)
        self.assertEqual(writes,batches)
        self.assertEqual(reads,[ids,ids[100:]]+[part for batch in batches for part in (batch,batch)])
        self.assertEqual(sum(map(len,reads)),4*len(ids)-100)
        self.assertEqual(list(messages),[999])

    async def test_multibatch_moderation_role_loss_preserves_verified_progress(self):
        result,ids,batches,messages,_,writes=await self.moderation_batches("role_loss")
        self.assertEqual(result["outcome"],"outcome_unknown")
        self.assertEqual(result["error"]["kind"],"moderation_delete_incomplete")
        self.assertEqual(result["error"]["reason"],"native_moderation_right_unavailable")
        self.assertEqual(result["progress"]["deleted_message_ids"],batches[0])
        self.assertEqual(writes,batches[:1])
        self.assertEqual(list(messages),ids[100:]+[999])

    async def test_first_moderation_submission_lost_remains_uncertain(self):
        result,ids,batches,messages,_,writes=await self.moderation_batches("first_provider_failure")
        self.assertEqual(result["outcome"],"outcome_unknown")
        self.assertEqual(result["progress"]["stage"],"moderation_delete_submission")
        self.assertEqual(result["progress"]["batch_message_ids"],batches[0])
        self.assertEqual(writes,batches[:1])
        self.assertEqual(list(messages),ids+[999])

    async def test_multibatch_moderation_provider_failure_preserves_verified_progress(self):
        result,ids,batches,messages,_,writes=await self.moderation_batches("second_provider_failure")
        self.assertEqual(result["outcome"],"outcome_unknown")
        self.assertEqual(result["error"]["kind"],"moderation_delete_incomplete")
        self.assertEqual(result["progress"]["deleted_message_ids"],batches[0])
        self.assertEqual(writes,batches[:2])
        self.assertEqual(list(messages),ids[100:]+[999])

    async def test_multibatch_moderation_readback_failure_distinguishes_verified_and_acknowledged(self):
        result,ids,batches,messages,_,writes=await self.moderation_batches("second_readback_lost")
        self.assertEqual(result["outcome"],"outcome_unknown")
        self.assertEqual(result["error"]["kind"],"moderation_delete_readback_unconfirmed")
        self.assertEqual(result["progress"]["acknowledged_ids"],ids[:200])
        self.assertEqual(result["progress"]["deleted_message_ids"],batches[0])
        self.assertEqual(writes,batches[:2])
        self.assertEqual(list(messages),ids[200:]+[999])

    async def test_multibatch_moderation_pre_dispatch_failures_are_not_submitted(self):
        for mode in ("first_role_loss","late_scope_change"):
            result,ids,_,messages,_,writes=await self.moderation_batches(mode)
            self.assertEqual(result["outcome"],"not_submitted",result)
            self.assertFalse(result["error"]["effect_dispatched"])
            self.assertEqual(writes,[])
            self.assertEqual(list(messages),ids+[999])

    async def test_thread_moderation_denies_non_admin_own_thread_and_wrong_grant(self):
        alias,mid,channel,mono,users,_,_,_,enable=await self.fixture(count=1)
        enable()
        channel.creator=False
        channel.admin_rights=None
        denied=await self.call(alias,"message_moderate_delete",operation_id="own-thread",
                              message_ids=[11],thread_peer_id=101)
        self.assertEqual(denied["error"]["kind"],"native_moderation_right_unavailable")
        channel.creator=True
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["message_moderate_delete"],peer_ids=[mid])
        denied=await self.call(alias,"message_moderate_delete",operation_id="denied-thread",
                              message_ids=[11],thread_peer_id=users[0].id)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertEqual(self.client.delete_messages.await_count,0)

    async def test_direct_messages_configuration_and_noop(self):
        alias,mid,channel,mono,_,_,writes,_,_=await self.fixture()
        r=await self.call("channel","chat_direct_messages_read")
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["enabled"])
        args={"operation_id":"enable","enabled":True,"price_stars":12}
        r=await self.call("channel","chat_direct_messages_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["monoforum_marked_id"],mid)
        self.assertEqual(r["result"]["price_stars"],12)
        self.assertEqual(await self.call("channel","chat_direct_messages_set",**args),r)
        self.assertEqual(len(writes),1)
        r=await self.call("channel","chat_direct_messages_set",**{**args,"operation_id":"noop"})
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),1)
        r=await self.call("channel","chat_direct_messages_set",operation_id="disable",enabled=False,price_stars=0)
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["enabled"])
        self.assertIsNone(r["result"]["price_stars"])
        self.assertEqual(len(writes),2)

    async def test_wrong_reciprocal_link_and_lost_readback_preserve_reference(self):
        for mode in ("wrong_parent","readback_lost"):
            # Each operation uses a fresh native state, but the same verified local
            # association; errors after the write must never trigger a retry.
            _,mid,_,_,_,_,writes,_,_=await self.fixture(mode=mode)
            args={"operation_id":mode,"enabled":True,"price_stars":0}
            r=await self.call("channel","chat_direct_messages_set",**args)
            self.assertEqual(r["outcome"],"outcome_unknown",r)
            self.assertEqual(r["progress"]["monoforum_marked_id"],mid)
            self.assertEqual(await self.call("channel","chat_direct_messages_set",**args),r)
            self.assertEqual(len(writes),1)

    async def test_thread_pagination_and_authority(self):
        alias,mid,_,_,users,_,writes,calls,enable=await self.fixture()
        enable()
        r=await self.call(alias,"monoforum_list",limit=105)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["complete"])
        self.assertEqual([p["marked_id"] for p in r["result"]["peers"]],[u.id for u in users])
        pages=[p for p in calls if isinstance(p,functions.messages.GetSavedDialogsRequest)]
        self.assertEqual([p.limit for p in pages],[100,5])
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["monoforum_list","monoforum_read","monoforum_history","monoforum_read_history"],
            peer_ids=[mid,HUMAN.id])
        r=await self.call(alias,"monoforum_list",limit=3)
        self.assertTrue(r["ok"],r)
        self.assertEqual([p["marked_id"] for p in r["result"]["peers"]],[HUMAN.id])
        self.assertTrue(r["result"]["peer_selection_partial"])
        r=await self.call(alias,"monoforum_history",thread_peer_id=users[1].id)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        r=await self.call(alias,"monoforum_read_history",operation_id="denied",thread_peer_id=users[1].id)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])

    async def test_thread_history_identity_and_read_pointer(self):
        alias,mid,_,_,_,dialogs,writes,_,enable=await self.fixture()
        enable()
        r=await self.call(alias,"monoforum_read",thread_peer_id=HUMAN.id)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["thread"]["no_paid_messages_exception"])
        r=await self.call(alias,"monoforum_history",thread_peer_id=HUMAN.id,limit=1)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["messages"][0]["thread_peer_id"],HUMAN.id)
        self.assertEqual(r["result"]["next_before_id"],dialogs[HUMAN.id].top_message)
        args={"operation_id":"read","thread_peer_id":HUMAN.id,"max_id":99999}
        r=await self.call(alias,"monoforum_read_history",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["read_through"],dialogs[HUMAN.id].top_message)
        self.assertEqual(await self.call(alias,"monoforum_read_history",**args),r)
        self.assertEqual(len(writes),1)

    async def test_ordinary_history_continues_past_service_thread_rows(self):
        alias,_,_,mono,_,dialogs,_,_,enable=await self.fixture()
        enable()
        top=dialogs[HUMAN.id].top_message
        service=types.MessageService(id=top,peer_id=types.PeerChannel(mono.id),
            date=STAMP,action=types.MessageActionPinMessage(),saved_peer_id=types.PeerUser(HUMAN.id))
        ordinary=native_message(mono,mid=top-1,outgoing=False)
        ordinary.saved_peer_id=types.PeerUser(HUMAN.id)
        original=self.client.side_effect
        async def native(req):
            if isinstance(req,functions.messages.GetSavedHistoryRequest):
                rows=[m for m in (service,ordinary) if not req.offset_id or m.id<req.offset_id]
                selected=rows[:req.limit]
                if len(selected)<len(rows):
                    return types.messages.MessagesSlice(len(rows),selected,[],[],[])
                return types.messages.Messages(selected,[],[],[])
            return await original(req)
        self.client.side_effect=native
        # The existing explicit native page still counts native records and
        # retains its cursor, even when the page has no ordinary messages.
        r=await self.call(alias,"monoforum_history",thread_peer_id=HUMAN.id,limit=1)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["messages"],[])
        self.assertEqual(r["result"]["next_before_id"],top)
        r=await self.call(alias,"history",thread_peer_id=HUMAN.id,limit=1)
        self.assertTrue(r["ok"],r)
        self.assertEqual([m["message_id"] for m in r["result"]],[top-1])

    async def test_thread_reactions_use_exact_native_saved_peer_and_replay(self):
        alias,mid,_,_,users,dialogs,writes,_,enable=await self.fixture()
        enable()
        args={"operation_id":"clear-reactions","thread_peer_id":HUMAN.id}
        r=await self.call(alias,"monoforum_reactions_read",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["unread_reactions_count"],0)
        self.assertEqual(dialogs[users[1].id].unread_reactions_count,1)
        self.assertEqual(await self.call(alias,"monoforum_reactions_read",**args),r)
        self.assertEqual(len(writes),1)

    async def test_cross_thread_and_missing_paging_anchor_are_not_success(self):
        alias,_,_,_,_,_,_,_,enable=await self.fixture("wrong_message")
        enable()
        r=await self.call(alias,"monoforum_history",thread_peer_id=HUMAN.id)
        self.assertFalse(r["ok"],r)
        self.assertEqual(r["error"]["kind"],"monoforum_history_message_mismatch")
        alias,_,_,_,_,_,_,_,enable=await self.fixture("bad_cursor")
        enable()
        r=await self.call(alias,"monoforum_list",limit=105)
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["complete"])
        self.assertEqual(r["result"]["reason"],"monoforum_dialog_cursor_unavailable")

    async def test_readback_uncertain_and_replay_respects_changed_grant(self):
        alias,mid,_,_,_,_,writes,_,enable=await self.fixture("unchanged")
        enable()
        args={"operation_id":"uncertain-read","thread_peer_id":HUMAN.id}
        r=await self.call(alias,"monoforum_read_history",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(await self.call(alias,"monoforum_read_history",**args),r)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["monoforum_read_history","operation"],peer_ids=[mid])
        r=await self.call(alias,"monoforum_read_history",**args)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(len(writes),1)
