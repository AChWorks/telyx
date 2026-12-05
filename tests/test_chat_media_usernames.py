# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import copy
import hashlib
import base64
import unittest
from datetime import datetime,timezone
from telethon import functions,types,errors
from telyx.config import AccountAccess
from telyx.peers import peer_id
from test_chat_management import channel_full,basic_full
from test_peer_contexts import ContextTests,CHANNEL,GROUP,HUMAN,SUPERGROUP
from test_scenario import step,ref
from test_core import SCOPE

NOW=datetime(2026,12,4,tzinfo=timezone.utc)


def fixture_photo(mid):
    return types.Photo(mid,91,b"private-photo-reference",NOW,[],1)


class ChatMediaUsernameTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    async def fixture(self,alias="channel",fault=None):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        entity=copy.deepcopy(GROUP if alias=="group" else CHANNEL)
        peer=types.PeerChat(entity.id) if alias=="group" else types.PeerChannel(entity.id)
        old=fixture_photo(41)
        entity.photo=types.ChatPhoto(old.id,1)
        state={"current":old,"next_id":42,"messages":[types.MessageService(id=1,peer_id=peer,action=
              types.MessageActionChatEditPhoto(old),date=NOW)],"writes":[],"uploads":[]}
        async def upload(stream,**kw):
            content=stream.read()
            self.assertEqual(len(content),kw["file_size"])
            state["uploads"].append(content)
            return types.InputFile(9,1,kw["file_name"],"hash")
        self.client.upload_file.side_effect=upload
        async def history(e,**kw):
            self.assertEqual(peer_id(e),peer_id(entity))
            if "ids" in kw:
                return next((m for m in state["messages"] if m.id==kw["ids"]),None)
            self.assertIsInstance(kw["filter"],types.InputMessagesFilterChatPhotos)
            return [m for m in reversed(state["messages"]) if not kw["offset_id"] or m.id<kw["offset_id"]][:kw["limit"]]
        self.client.get_messages.side_effect=history
        async def native(req):
            bytes(req)
            if isinstance(req,(functions.channels.GetFullChannelRequest,functions.messages.GetFullChatRequest)):
                if fault=="lost_readback" and state["writes"]:
                    raise ConnectionError()
                full=channel_full(copy.deepcopy(entity),"Fixture") if alias!="group" else basic_full(
                    copy.deepcopy(entity),"Fixture",[types.ChatParticipantCreator(101)])
                full.full_chat.chat_photo=copy.deepcopy(state["current"]) if state["current"] else types.PhotoEmpty(1)
                return full
            if isinstance(req,(functions.channels.EditPhotoRequest,functions.messages.EditChatPhotoRequest)):
                state["writes"].append(req)
                if alias=="group":
                    self.assertEqual(req.chat_id,entity.id)
                else:
                    self.assertEqual(peer_id(req.channel),peer_id(entity))
                value=req.photo
                if isinstance(value,types.InputChatUploadedPhoto):
                    new=fixture_photo(state["next_id"])
                    state["next_id"]+=1
                elif isinstance(value,types.InputChatPhoto):
                    new=next(m.action.photo for m in state["messages"]
                             if isinstance(m.action,types.MessageActionChatEditPhoto) and m.action.photo.id==value.id.id)
                    if fault=="copied_selection":
                        new=copy.deepcopy(new)
                        new.id=state["next_id"]
                        state["next_id"]+=1
                else:
                    self.assertIsInstance(value,types.InputChatPhotoEmpty)
                    new=None
                action=types.MessageActionChatEditPhoto(new) if new else types.MessageActionChatDeletePhoto()
                msg=types.MessageService(id=len(state["messages"])+1,peer_id=peer,action=action,date=NOW)
                state["messages"].append(msg)
                if fault!="unchanged":
                    state["current"]=new
                    entity.photo=types.ChatPhoto(new.id,1) if new else types.ChatPhotoEmpty()
                row=copy.deepcopy(entity)
                row.photo=types.ChatPhoto(new.id,1) if new else types.ChatPhotoEmpty()
                if fault=="conflicting_ack":
                    row.photo=types.ChatPhoto(999,1)
                update=(types.UpdateNewMessage if alias=="group" else types.UpdateNewChannelMessage)(msg,1,1)
                return types.Updates([update],[],[row],NOW,0)
            raise AssertionError(type(req))
        self.client.side_effect=native
        return entity,state

    async def test_photo_artifact_upload_history_restore_clear_replay(self):
        for alias in ("channel","group"):
            with self.subTest(alias=alias):
                entity,state=await self.fixture(alias)
                initial=await self.call(alias,"chat_photo_read")
                self.assertEqual(initial["result"]["current_photo_id"],41)
                data=b"synthetic picture"
                artifact={"sha256":hashlib.sha256(data).hexdigest(),"size":len(data)}
                r=await self.call(alias,"artifact_put",artifact=artifact,offset=0,content_base64=base64.b64encode(data).decode())
                self.assertTrue(r["ok"],r)
                args={"operation_id":alias+"-upload","filename":"picture.png","artifact":artifact}
                r=await self.call(alias,"chat_photo_upload",**args)
                self.assertTrue(r["ok"],r)
                self.assertEqual(r["result"]["current_photo_id"],42)
                self.assertEqual(r["intent"]["content_sha256"],artifact["sha256"])
                self.assertEqual(r["progress"]["stage"],"native_chat_photo_ack")
                self.assertEqual(r["progress"]["prior_photo_id"],41)
                self.assertEqual(await self.call(alias,"chat_photo_upload",**args),r)
                self.assertEqual(state["uploads"],[data])
                history=await self.call(alias,"chat_photo_history",limit=1)
                self.assertEqual(history["result"]["photos"][0]["photo_id"],42)
                self.assertEqual(history["result"]["next_before_id"],2)
                history=await self.call(alias,"chat_photo_history",limit=2,before_id=2)
                self.assertEqual(history["result"]["photos"][0]["photo_id"],41)
                self.assertTrue(history["result"]["complete"])
                r=await self.call(alias,"chat_photo_select",operation_id=alias+"-restore",message_id=1)
                self.assertTrue(r["ok"],r)
                self.assertEqual(r["result"]["current_photo_id"],41)
                bad=await self.call(alias,"chat_photo_clear",operation_id=alias+"-wrong",photo_id=42)
                self.assertEqual(bad["error"]["kind"],"chat_photo_current_changed",bad)
                r=await self.call(alias,"chat_photo_clear",operation_id=alias+"-clear",photo_id=41)
                self.assertTrue(r["ok"],r)
                self.assertIsNone(r["result"]["current_photo_id"])
                self.assertEqual(len(state["writes"]),3)
                self.assertNotIn("private-photo-reference",str(r))

    async def test_native_selection_can_copy_to_new_photo_identity(self):
        _,state=await self.fixture(fault="copied_selection")
        upload=await self.call("channel","chat_photo_upload",operation_id="fixture-upload",
                               filename="fixture.png",content_base64="YQ==")
        self.assertTrue(upload["ok"],upload)
        self.assertEqual(upload["result"]["current_photo_id"],42)
        args={"operation_id":"copy-select","message_id":1}
        result=await self.call("channel","chat_photo_select",**args)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["source_photo_id"],41)
        self.assertEqual(result["result"]["current_photo_id"],43)
        self.assertFalse(result["result"]["identity_preserved"])
        self.assertEqual(result["progress"]["photo_id"],43)
        self.assertEqual(state["writes"][-1].photo.id.id,41)
        self.assertEqual(await self.call("channel","chat_photo_select",**args),result)
        self.assertEqual(len(state["writes"]),2)

    async def test_uncertain_photo_readback_retains_native_identity(self):
        for fault in ("lost_readback","unchanged","conflicting_ack"):
            with self.subTest(fault=fault):
                entity,state=await self.fixture(fault=fault)
                args={"operation_id":fault,"filename":"fixture.png","content_base64":"YQ=="}
                result=await self.call("channel","chat_photo_upload",**args)
                self.assertEqual(result["outcome"],"outcome_unknown",result)
                self.assertEqual(result["error"]["kind"],"chat_photo_readback_unconfirmed")
                if fault!="conflicting_ack":
                    self.assertEqual(result["progress"]["photo_id"],42)
                else:
                    self.assertEqual(result["progress"]["stage"],"native_chat_photo_intent")
                self.assertEqual(await self.call("channel","chat_photo_upload",**args),result)
                self.assertEqual(len(state["writes"]),1)

    async def test_photo_history_and_select_never_use_other_peer(self):
        _,state=await self.fixture()
        state["messages"][0].peer_id=types.PeerChannel(SUPERGROUP.id)
        r=await self.call("channel","chat_photo_history")
        self.assertEqual(r["error"]["kind"],"chat_photo_service_scope_mismatch",r)
        r=await self.call("channel","chat_photo_select",operation_id="wrong-peer",message_id=1)
        self.assertEqual(r["error"]["kind"],"chat_photo_service_scope_mismatch",r)
        self.assertFalse(state["writes"])

    async def test_photo_scenario_source_and_read_only_grant(self):
        _,state=await self.fixture()
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        denied=await self.call("channel","chat_photo_upload",operation_id="denied",filename="a",content_base64="YQ==")
        self.assertEqual(denied["error"]["kind"],"authority_method_denied",denied)
        self.assertFalse(state["uploads"])
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        scope={**SCOPE,"target":"channel"}
        artifact={"sha256":hashlib.sha256(b"a").hexdigest(),"size":1}
        staged=await self.call("channel","artifact_put",artifact=artifact,offset=0,content_base64="YQ==")
        self.assertTrue(staged["ok"],staged)
        plan={"run_id":"chat-photo","steps":[
            {"id":"file","action":"fixture","args":{"value":artifact}},
            step("upload","chat_photo_upload",{"filename":"a","artifact":ref("file","result")},scope),
            step("clear","chat_photo_clear",{"photo_id":ref("upload","result","current_photo_id")},scope)]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual(len(state["writes"]),2)

    async def test_community_current_photo_uses_exact_full_snapshot(self):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        entity=types.Community(820,"Community",types.ChatPhotoEmpty(),NOW,creator=True,access_hash=80)
        marked=peer_id(entity)
        original=self.client.get_entity.side_effect
        self.client.get_entity.side_effect=lambda selector: entity if selector==marked else original(selector)
        a=await self.core.dispatch("peer_associate",{"network":"main","account":"alice","marked_id":marked})
        self.assertTrue(a["ok"],a)
        alias=a["result"]["target"]
        photo=fixture_photo(51)
        state={"photo":None,"writes":0,"conflicting":False}
        async def native(req):
            bytes(req)
            self.assertEqual(peer_id(req.channel),marked)
            if isinstance(req,functions.channels.GetFullChannelRequest):
                row=copy.deepcopy(entity)
                duplicate=copy.deepcopy(row)
                if state["conflicting"]:
                    duplicate.title="conflict"
                full=types.CommunityFull(entity.id,"",state["photo"] or types.PhotoEmpty(1),[])
                return types.messages.ChatFull(full,[row,duplicate],[])
            self.assertIsInstance(req,functions.channels.EditPhotoRequest)
            state["writes"]+=1
            if isinstance(req.photo,types.InputChatUploadedPhoto):
                entity.photo=types.ChatPhoto(photo.id,1)
                state["photo"]=photo
            else:
                self.assertIsInstance(req.photo,types.InputChatPhotoEmpty)
                entity.photo=types.ChatPhotoEmpty()
                state["photo"]=None
            return types.Updates([],[],[copy.deepcopy(entity)],NOW,1)
        self.client.side_effect=native
        self.client.upload_file.return_value=types.InputFile(9,1,"fixture.png","hash")
        r=await self.call(alias,"chat_photo_read")
        self.assertTrue(r["ok"],r)
        self.assertIsNone(r["result"]["current_photo_id"])
        r=await self.call(alias,"chat_photo_upload",operation_id="comm-upload",filename="fixture.png",content_base64="YQ==")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["current_photo_id"],51)
        r=await self.call(alias,"chat_photo_clear",operation_id="comm-clear",photo_id=51)
        self.assertTrue(r["ok"],r)
        self.assertEqual(state["writes"],2)
        state["conflicting"]=True
        r=await self.call(alias,"chat_photo_read")
        self.assertEqual(r["error"]["kind"],"community_identity_mismatch")

    async def test_collectible_username_order_toggle_check_and_editable_alias(self):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        entity=copy.deepcopy(CHANNEL)
        entity.username="CollectibleFirst"
        entity.usernames=[types.Username("CollectibleFirst",active=True),
                          types.Username("Editable",active=True,editable=True),
                          types.Username("Inactive")]
        writes=[]
        async def native(req):
            bytes(req)
            if isinstance(req,functions.channels.GetFullChannelRequest):
                return channel_full(copy.deepcopy(entity),"Fixture")
            self.assertEqual(peer_id(req.channel),peer_id(entity))
            if isinstance(req,functions.channels.CheckUsernameRequest):
                if req.username=="Occupied":
                    raise errors.UsernameOccupiedError(None)
                return True
            writes.append(req)
            if isinstance(req,functions.channels.UpdateUsernameRequest):
                for row in entity.usernames:
                    if row.editable: row.username=req.username
            elif isinstance(req,functions.channels.ToggleUsernameRequest):
                next(row for row in entity.usernames if row.username==req.username).active=req.active
            elif isinstance(req,functions.channels.ReorderUsernamesRequest):
                rows={row.username:row for row in entity.usernames}
                entity.usernames=[rows[name] for name in req.order]+[row for row in entity.usernames if not row.active]
                entity.username=req.order[0]
            else:
                raise AssertionError(type(req))
            return True
        self.client.side_effect=native
        r=await self.call("channel","chat_usernames_read")
        self.assertEqual(r["result"]["primary_username"],"CollectibleFirst")
        self.assertEqual(r["result"]["editable_username"],"Editable")
        r=await self.call("channel","chat_username_check",username="@Occupied")
        self.assertEqual(r["result"]["state"],"occupied")
        r=await self.call("channel","chat_configure",operation_id="edit",field="username",value="NewEditable")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["editable_username"],"NewEditable")
        self.assertEqual(r["result"]["username"],"CollectibleFirst")
        r=await self.call("channel","chat_username_toggle",operation_id="activate",username="inactive",active=True)
        self.assertTrue(r["ok"],r)
        r=await self.call("channel","chat_username_order",operation_id="bad-order",order=["Inactive"])
        self.assertEqual(r["error"]["kind"],"username_order_requires_active_inventory",r)
        args={"operation_id":"order","order":["Inactive","NewEditable","CollectibleFirst"]}
        r=await self.call("channel","chat_username_order",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["primary_username"],"Inactive")
        self.assertEqual(await self.call("channel","chat_username_order",**args),r)
        self.assertEqual(len(writes),3)


del ContextTests
