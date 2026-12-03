# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Scoped native media routing with exact acknowledgement and readback."""
import unittest
from datetime import datetime,timezone
from hashlib import sha256

from telethon import TelegramClient,errors,functions,types
from telyx.config import AccountAccess
from telyx.core import operation_fingerprints
from telyx.models import SendAlbum,SendMedia
from telyx.peers import peer_id
from telyx.store import digest,encode
from test_peer_contexts import ContextTests,SUPERGROUP
from test_topic_interactions import message
from test_media import CONTENT,CONTENT64,document

STAMP=datetime(2026,12,3,tzinfo=timezone.utc)


class TopicMediaTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    def fixture(self,mode="normal"):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        peer=types.PeerChannel(SUPERGROUP.id)
        messages={11:message(SUPERGROUP,2,11,outgoing=False),
                  12:message(SUPERGROUP,3,12,outgoing=False),
                  13:message(SUPERGROUP,1,13,outgoing=False)}
        calls,uploads,sends=[],[],[]
        async def convert(stream,**options):
            self.assertEqual(stream.read(),CONTENT)
            self.assertTrue(options["force_document"])
            uploads.append(stream)
            if mode=="upload_lost":
                raise ConnectionError()
            return None,types.InputMediaUploadedDocument(types.InputFile(1,1,stream.name,""),
                        "application/octet-stream",[]),False
        self.client._file_to_media.side_effect=convert

        async def get_messages(entity,ids):
            self.assertEqual(peer_id(entity),peer_id(SUPERGROUP))
            if isinstance(ids,list):
                if mode=="readback_lost":
                    raise ConnectionError()
                return [messages.get(mid) for mid in ids]
            return messages.get(ids)
        self.client.get_messages.side_effect=get_messages

        async def native(req):
            calls.append(req)
            if isinstance(req,functions.messages.GetForumTopicsByIDRequest):
                self.assertEqual(peer_id(req.peer),peer_id(SUPERGROUP))
                topic=types.ForumTopic(req.topics[0],STAMP,peer,"Fixture",0x6FB9F0,20,0,0,0,0,0,0,
                    types.PeerUser(101),types.PeerNotifySettings())
                return types.messages.ForumTopics(1,[topic],[],[],[],0)
            if isinstance(req,functions.messages.UploadMediaRequest):
                self.assertEqual(peer_id(req.peer),peer_id(SUPERGROUP))
                bytes(req)
                return document()
            if isinstance(req,(functions.messages.SendMediaRequest,functions.messages.SendMultiMediaRequest)):
                sends.append(req)
                self.assertEqual(peer_id(req.peer),peer_id(SUPERGROUP))
                bytes(req)
                if mode=="lost" or (mode=="partial" and len(sends)>1):
                    raise ConnectionError()
                if mode=="rejected":
                    raise errors.ChatWriteForbiddenError(None)
                reply=req.reply_to
                tid=1 if reply is None else reply.top_msg_id or (
                    1 if reply.reply_to_msg_id==13 else reply.reply_to_msg_id)
                items=req.multi_media if isinstance(req,functions.messages.SendMultiMediaRequest) else [req]
                updates=[]
                group=1000+len(sends) if len(items)>1 else None
                for item in items:
                    mid=max(messages)+1
                    native=message(SUPERGROUP,3 if mode=="wrong_topic" else tid,mid,item.message,
                                   reply_id=reply.reply_to_msg_id if reply is not None else None)
                    native.media=document()
                    native.entities=item.entities
                    native.grouped_id=group if mode!="wrong_group" else mid
                    messages[mid]=native
                    updates.append(types.UpdateMessageID(mid,item.random_id))
                if mode=="short" and len(items)==1:
                    return types.UpdateShortSentMessage(updates[0].id,1,1,STAMP,out=True)
                if mode=="wrong_ack":
                    updates[0].random_id+=1
                return types.Updates(list(reversed(updates)),[],[],STAMP,1)
            raise AssertionError(type(req))
        self.client.side_effect=native
        return messages,uploads,sends,calls

    def media(self,caption="Fixture"):
        return {"filename":"fixture.bin","content_base64":CONTENT64,"caption":caption,
                "expected_kind":"document","entities":[{"kind":"MessageEntityBold","offset":0,"length":len(caption)}]}

    async def test_single_document_general_root_reply_and_exact_replay(self):
        for tid,reply in ((2,None),(2,11),(1,None),(1,13)):
            _,uploads,sends,calls=self.fixture("short" if tid==1 else "normal")
            args={"operation_id":f"media-{tid}-{reply}",**self.media(),"force_document":True,"topic_id":tid}
            if reply is not None:
                args["reply_to"]=reply
            result=await self.call("supergroup","send_media",**args)
            self.assertTrue(result["ok"],result)
            self.assertEqual(result["result"]["topic_id"],tid)
            self.assertEqual(result["intent"]["topic_id"],tid)
            self.assertEqual(result["progress"]["message_ids"],[result["result"]["message_id"]])
            self.assertNotIn(CONTENT64,encode(result))
            self.assertEqual(await self.call("supergroup","send_media",**args),result)
            self.assertEqual(len(sends),1)
            self.assertTrue(all(stream.closed for stream in uploads))
            native=sends[0].reply_to
            if tid==2:
                self.assertEqual(native.reply_to_msg_id,reply or 2)
                self.assertEqual(native.top_msg_id,2 if reply else None)
            elif reply is None:
                self.assertIsNone(native)

    async def test_installed_sdk_file_conversion_with_native_topic_header(self):
        _,_,sends,_=self.fixture()
        async def upload(stream,**kwargs):
            self.assertEqual(stream.read(),CONTENT)
            stream.seek(0)
            return types.InputFile(81,1,stream.name,"")
        self.client.upload_file.side_effect=upload
        async def convert(stream,**options):
            return await TelegramClient._file_to_media(self.client,stream,**options)
        self.client._file_to_media.side_effect=convert
        result=await self.call("supergroup","send_media",operation_id="sdk-conversion",
                               **self.media(),topic_id=2,reply_to=11,force_document=True)
        self.assertTrue(result["ok"],result)
        native=sends[0]
        self.assertIsInstance(native.media,types.InputMediaUploadedDocument)
        self.assertEqual(native.media.file.id,81)
        self.assertEqual(native.reply_to.top_msg_id,2)
        self.assertEqual(native.reply_to.reply_to_msg_id,11)
        self.assertTrue(any(isinstance(attr,types.DocumentAttributeFilename) and attr.file_name=="fixture.bin"
                            for attr in native.media.attributes))

    async def test_album_order_and_native_batch_continuation(self):
        _,uploads,sends,calls=self.fixture()
        files=[self.media(f"File {n}") for n in range(11)]
        args={"operation_id":"album","files":files,"force_document":True,"topic_id":2,"reply_to":11}
        result=await self.call("supergroup","send_album",**args)
        self.assertTrue(result["ok"],result)
        self.assertEqual(len(result["result"]["messages"]),11)
        self.assertEqual([m["text"] for m in result["result"]["messages"]],[f["caption"] for f in files])
        self.assertEqual([len(g["message_ids"]) for g in result["result"]["groups"]],[10,1])
        self.assertEqual(result["result"]["groups"][-1]["grouped_id"],None)
        self.assertIsInstance(sends[0],functions.messages.SendMultiMediaRequest)
        self.assertIsInstance(sends[1],functions.messages.SendMediaRequest)
        self.assertTrue(all(s.reply_to.top_msg_id==2 for s in sends))
        self.assertEqual(await self.call("supergroup","send_album",**args),result)
        self.assertEqual(len(sends),2)
        self.assertEqual(len(uploads),11)
        self.assertTrue(all(stream.closed for stream in uploads))

    async def test_media_errors_never_repeat_and_retain_acknowledgements(self):
        for mode in ("wrong_topic","wrong_ack","readback_lost","lost","rejected","upload_lost"):
            _,_,sends,_=self.fixture(mode)
            args={"operation_id":mode,**self.media(),"force_document":True,"topic_id":2}
            result=await self.call("supergroup","send_media",**args)
            self.assertEqual(result["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown",result)
            self.assertEqual(await self.call("supergroup","send_media",**args),result)
            self.assertEqual(len(sends),0 if mode=="upload_lost" else 1)
            if mode in ("wrong_topic","readback_lost"):
                self.assertEqual(len(result["progress"]["message_ids"]),1)

    async def test_album_partial_failure_and_wrong_group(self):
        for mode in ("partial","wrong_group"):
            _,_,sends,_=self.fixture(mode)
            args={"operation_id":mode,"files":[self.media() for _ in range(11)],
                  "topic_id":2,"force_document":True}
            result=await self.call("supergroup","send_album",**args)
            self.assertEqual(result["outcome"],"outcome_unknown",result)
            self.assertEqual(len(result["progress"]["message_ids"]),10)
            self.assertEqual(await self.call("supergroup","send_album",**args),result)
            self.assertEqual(len(sends),2 if mode=="partial" else 1)

    async def test_wrong_reply_and_read_only_never_upload(self):
        _,uploads,sends,_=self.fixture()
        result=await self.call("supergroup","send_media",operation_id="wrong-reply",
                               **self.media(),force_document=True,topic_id=2,reply_to=12)
        self.assertEqual(result["error"]["kind"],"forum_reply_message_mismatch")
        self.assertEqual(uploads,[])
        self.assertEqual(sends,[])
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        result=await self.call("supergroup","send_media",operation_id="denied",
                               **self.media(),force_document=True,topic_id=2)
        self.assertEqual(result["error"]["kind"],"authority_method_denied")
        self.assertEqual(uploads,[])

    async def test_artifact_scenario_and_legacy_fingerprint(self):
        _,uploads,sends,_=self.fixture()
        ref={"sha256":sha256(CONTENT).hexdigest(),"size":len(CONTENT)}
        scope={"network":"main","account":"alice","target":"supergroup"}
        r=await self.call("supergroup","artifact_put",artifact=ref,offset=0,content_base64=CONTENT64)
        self.assertTrue(r["ok"],r)
        media={k:v for k,v in self.media().items() if k!="content_base64"}
        plan={"run_id":"topic-media","steps":[
            {"id":"send","action":"send_media","scope":scope,
             "args":{**media,"artifact":ref,"force_document":True,"topic_id":2}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"send","path":["result","topic_id"]},"equals":2}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(len(sends),1)
        self.assertTrue(uploads[0].closed)
        for method,model,args in (
            ("send_media",SendMedia,{**self.media(),"force_document":True}),
            ("send_album",SendAlbum,{"files":[self.media(),self.media()],"force_document":True,
                                     "reply_to":None,"supports_streaming":None})):
            req=model.model_validate({**scope,"operation_id":"legacy",**args})
            self.assertNotIn("topic_id",req.model_dump())
            self.assertEqual(operation_fingerprints(method,req)[0],digest([method,req.model_dump()]))

    async def test_exact_attachment_namespace_and_cross_topic_rejection(self):
        messages,_,sends,_=self.fixture()
        for m in messages.values():
            m.media=document()
        async def download(m,*,file,**kwargs):
            if file is bytes:
                return CONTENT
            file.write(CONTENT)
            return file
        self.client.download_media.side_effect=download
        for method in ("download_media","download_artifact"):
            rejected=await self.call("supergroup",method,message_id=12,topic_id=2)
            self.assertEqual(rejected["error"]["kind"],"media_message_context_mismatch",rejected)
        self.client.download_media.assert_not_called()
        direct=await self.call("supergroup","download_media",message_id=11,topic_id=2)
        self.assertTrue(direct["ok"],direct)
        self.assertEqual(direct["result"]["topic_id"],2)
        self.assertEqual(direct["result"]["content_base64"],CONTENT64)
        captured=await self.call("supergroup","download_artifact",message_id=11,topic_id=2)
        self.assertTrue(captured["ok"],captured)
        ref=captured["result"]["artifact"]
        for fields in ({},{"topic_id":3}):
            info=await self.call("supergroup","artifact_info",artifact=ref,**fields)
            self.assertEqual(info["result"]["status"],"missing",info)
        stored=await self.call("supergroup","artifact_read",artifact=ref,offset=0,length=len(CONTENT),topic_id=2)
        self.assertEqual(stored["result"]["content_base64"],CONTENT64)
        args={"filename":"fixture.bin","artifact":ref,"force_document":True}
        rejected=await self.call("supergroup","send_media",operation_id="foreign-artifact",topic_id=3,**args)
        self.assertEqual(rejected["error"]["kind"],"artifact_incomplete",rejected)
        self.assertFalse(sends)
        plan={"run_id":"exact-topic-artifact","steps":[
            {"id":"capture","action":"download_artifact","scope":{"network":"main","account":"alice","target":"supergroup"},
             "args":{"message_id":11,"topic_id":2}},
            {"id":"send","action":"send_media","scope":{"network":"main","account":"alice","target":"supergroup"},
             "args":{**args,"artifact":{"$ref":"capture","path":["result","artifact"]},"topic_id":2}}]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual(len(sends),1)
        removed=await self.call("supergroup","artifact_delete",artifact=ref,topic_id=2)
        self.assertTrue(removed["result"]["removed"])


del ContextTests
