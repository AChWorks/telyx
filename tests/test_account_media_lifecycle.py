# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Own profile media and ringtone lifecycle across the shared Core."""
import base64
import hashlib
import json
import unittest
from datetime import datetime, timezone

from telethon import errors, functions, types
from telyx.config import AccountAccess
from telyx.models import AccountProfilePhotoUpload
import test_peer_contexts as context

ACCOUNT = {"network":"main","account":"alice"}
STAMP = datetime(2026,12,3,tzinfo=timezone.utc)
CONTENT = b"synthetic media bytes"
MEDIA = {"filename":"fixture.bin","content_base64":base64.b64encode(CONTENT).decode()}


def photo(identifier, video=False):
    return types.Photo(identifier,2,b"private-photo-ref",STAMP,[],2,
                       video_sizes=[types.VideoSize("v",10,10,100)] if video else None)


def document(identifier,mime="audio/ogg"):
    return types.Document(identifier,2,b"private-ringtone-ref",STAMP,mime,12,2,
                          [types.DocumentAttributeAudio(3)])


class AccountMediaLifecycleTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = context.ContextTests.asyncSetUp
    asyncTearDown = context.ContextTests.asyncTearDown

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    async def call(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    def fixture(self):
        self.grant()
        state={"photos":{51:photo(51),52:photo(52)}, "current":51,"fallback":None,
               "tones":{61:document(61)}, "next":100,"fault":None,"converted":True}
        calls=[]
        writes=[]
        uploads=[]
        def user():
            return types.User(101,is_self=True,access_hash=9,
                photo=types.UserProfilePhoto(state["current"],2) if state["current"] is not None else None)
        async def upload(stream,**kwargs):
            uploads.append((stream.read(),kwargs))
            return types.InputFile(99,1,"fixture.bin","hash")
        self.client.upload_file.side_effect=upload
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.users.GetFullUserRequest):
                if state["fault"]=="readback" and writes:
                    raise ConnectionError()
                full=types.UserFull(101,types.PeerSettings(),types.PeerNotifySettings(),0,
                    profile_photo=state["photos"].get(state["current"]),
                    fallback_photo=state["photos"].get(state["fallback"]))
                return types.users.UserFull(full,[],[user()])
            if isinstance(req,functions.photos.GetUserPhotosRequest):
                self.assertIsInstance(req.user_id,types.InputUserSelf)
                rows=list(state["photos"].values())
                if state["fault"]=="incomplete":
                    return types.photos.PhotosSlice(10,[],[user()])
                limit=min(req.limit,1)
                return types.photos.PhotosSlice(len(rows),rows[req.offset:req.offset+limit],[user()])
            if isinstance(req,functions.photos.UploadProfilePhotoRequest):
                writes.append(req)
                state["next"]+=1
                identifier=state["next"]
                state["photos"][identifier]=photo(identifier,req.video is not None)
                state["fallback" if req.fallback else "current"]=identifier
                if state["fault"]=="lost":
                    raise ConnectionError()
                return types.photos.Photo(state["photos"][identifier],[user()])
            if isinstance(req,functions.photos.UpdateProfilePhotoRequest):
                writes.append(req)
                identifier=req.id.id
                state["fallback" if req.fallback else "current"]=identifier
                return types.photos.Photo(state["photos"][identifier],[user()])
            if isinstance(req,functions.photos.DeletePhotosRequest):
                writes.append(req)
                identifier=req.id[0].id
                state["photos"].pop(identifier)
                for field in ("current","fallback"):
                    if state[field]==identifier:
                        state[field]=None
                return [] if state["fault"]=="wrong_ack" else [identifier]
            if isinstance(req,functions.account.GetSavedRingtonesRequest):
                return types.account.SavedRingtones(42,list(state["tones"].values()))
            if isinstance(req,functions.account.UploadRingtoneRequest):
                writes.append(req)
                return document(70)
            if isinstance(req,functions.account.SaveRingtoneRequest):
                writes.append(req)
                if req.unsave:
                    state["tones"].pop(req.id.id)
                    return types.account.SavedRingtone()
                if state["fault"]=="save_failed":
                    raise errors.FloodWaitError(req,capture=3)
                if state["converted"]:
                    state["tones"][71]=document(71,"audio/mpeg")
                    return types.account.SavedRingtoneConverted(state["tones"][71])
                state["tones"][70]=document(70)
                return types.account.SavedRingtone()
            raise AssertionError(type(req))
        self.client.side_effect=native
        return state,calls,writes,uploads

    async def test_profile_photo_inventory_pagination_and_full_lifecycle(self):
        state,calls,writes,uploads=self.fixture()
        r=await self.call("account_profile_photos_list",limit=1)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["current_photo_id"],51)
        self.assertEqual(r["result"]["next_offset"],1)
        self.assertEqual(r["result"]["photos"][0]["photo_id"],51)
        r=await self.call("account_profile_photos_list",offset=1)
        self.assertIsNone(r["result"]["next_offset"])
        self.assertEqual(r["result"]["photos"][0]["photo_id"],52)
        r=await self.call("account_profile_photo_select",operation_id="select",photo_id=52)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["current_photo_id"],52)
        args={"operation_id":"upload","kind":"video","fallback":True,"video_start_ts":0.5,**MEDIA}
        r=await self.call("account_profile_photo_upload",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["fallback_photo_id"],101)
        self.assertTrue(r["result"]["has_video"])
        self.assertEqual(r["intent"]["content_sha256"],hashlib.sha256(CONTENT).hexdigest())
        self.assertNotIn("private-photo-ref",json.dumps(r))
        self.assertNotIn(MEDIA["content_base64"],json.dumps(r))
        self.assertEqual(await self.call("account_profile_photo_upload",**args),r)
        self.assertEqual(len(uploads),1)
        self.assertEqual(uploads[0][0],CONTENT)
        self.assertEqual(writes[1].video_start_ts,.5)
        self.assertIsNone(writes[1].file)
        r=await self.call("account_profile_photo_delete",operation_id="delete",photo_id=101)
        self.assertTrue(r["ok"],r)
        self.assertIsNone(r["result"]["fallback_photo_id"])
        self.assertEqual(r["result"]["current_photo_id"],52)
        r=await self.call("account_profile_photo_delete",operation_id="already",photo_id=101)
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),3)

    async def test_photo_unknown_effect_and_incomplete_inventory_never_replayed(self):
        state,calls,writes,uploads=self.fixture()
        state["fault"]="lost"
        args={"operation_id":"lost",**MEDIA}
        r=await self.call("account_profile_photo_upload",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(await self.call("account_profile_photo_upload",**args),r)
        self.assertEqual(len(writes),1)
        state["fault"]="incomplete"
        r=await self.call("account_profile_photo_delete",operation_id="missing",photo_id=999)
        self.assertFalse(r["ok"],r)
        self.assertEqual(len(writes),1)
        state["fault"]="wrong_ack"
        args={"operation_id":"wrong-delete","photo_id":51}
        r=await self.call("account_profile_photo_delete",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(await self.call("account_profile_photo_delete",**args),r)
        self.assertEqual(len(writes),2)

    async def test_ringtone_conversion_and_removal_use_exact_returned_id(self):
        state,calls,writes,uploads=self.fixture()
        args={"operation_id":"sound","mime_type":"audio/ogg",**MEDIA}
        r=await self.call("account_ringtone_upload",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["uploaded_document_id"],70)
        self.assertEqual(r["result"]["document_id"],71)
        self.assertTrue(r["result"]["converted"])
        self.assertEqual(r["progress"]["document_id"],71)
        self.assertEqual(await self.call("account_ringtone_upload",**args),r)
        self.assertEqual(len(writes),2)
        self.assertNotIn("private-ringtone-ref",json.dumps(r))
        r=await self.call("account_ringtone_remove",operation_id="remove",document_id=71)
        self.assertTrue(r["ok"],r)
        self.assertEqual(writes[-1].id.id,71)
        self.assertEqual(list(state["tones"]),[61])
        state["converted"]=False
        r=await self.call("account_ringtone_upload",**{**args,"operation_id":"no-convert"})
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["converted"])
        self.assertEqual(r["result"]["document_id"],70)

    async def test_partial_ringtone_effect_preserves_ack_and_provider_error(self):
        state,calls,writes,uploads=self.fixture()
        state["fault"]="save_failed"
        args={"operation_id":"partial","mime_type":"audio/ogg",**MEDIA}
        r=await self.call("account_ringtone_upload",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"]["uploaded_document_id"],70)
        self.assertEqual(r["error"]["provider_error"],"FloodWaitError")
        self.assertEqual(r["error"]["retry_after"],3)
        self.assertEqual(await self.call("account_ringtone_upload",**args),r)
        self.assertEqual(len(writes),2)

    async def test_scope_and_artifact_source_replay(self):
        state,calls,writes,uploads=self.fixture()
        self.grant("read_only")
        r=await self.call("account_profile_photo_upload",operation_id="denied",**MEDIA)
        self.assertEqual(r["error"]["kind"],"authority_method_denied")
        self.assertEqual(uploads,[])
        self.grant()
        source={**ACCOUNT,"target":"human"}
        ref={"sha256":hashlib.sha256(CONTENT).hexdigest(),"size":len(CONTENT)}
        r=await self.core.dispatch("artifact_put",{**source,"artifact":ref,"offset":0,"content_base64":MEDIA["content_base64"]})
        self.assertTrue(r["ok"],r)
        args={"operation_id":"artifact","filename":MEDIA["filename"],"artifact":ref,
              "artifact_source":{"target":"human"}}
        r=await self.call("account_profile_photo_upload",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["intent"]["artifact_source"]["target"],"human")
        self.assertEqual(uploads[-1][0],CONTENT)
        self.grant("custom_access",methods=["account_profile_photo_upload","account_operation"],
                   peer_ids=[context.peer_id(context.OTHER_CHANNEL)])
        r=await self.call("account_profile_photo_upload",**args)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(len(writes),1)

    async def test_composed_scenario_native_ids_and_replay(self):
        state,calls,writes,uploads=self.fixture()
        plan={"run_id":"account-media","steps":[
            {"id":"upload","action":"account_profile_photo_upload","scope":ACCOUNT,"args":MEDIA},
            {"id":"delete","action":"account_profile_photo_delete","scope":ACCOUNT,
             "args":{"photo_id":{"$ref":"upload","path":["result","photo_id"]}}},
            {"id":"sound","action":"account_ringtone_upload","scope":ACCOUNT,
             "args":{**MEDIA,"mime_type":"audio/ogg"}},
            {"id":"remove","action":"account_ringtone_remove","scope":ACCOUNT,
             "args":{"document_id":{"$ref":"sound","path":["result","document_id"]}}}
        ]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["status"],"passed",r)
        self.assertEqual((await self.core.dispatch("scenario_run",plan))["status"],"passed")
        self.assertEqual(len(writes),5)

    def test_media_model_exact_source(self):
        from pydantic import ValidationError
        base={**ACCOUNT,"operation_id":"o","filename":"fixture.bin"}
        for args in ({**base,"content_base64":"invalid"},
                     {**base,"artifact_source":{"target":"human"},**MEDIA},
                     {**base,**MEDIA,"video_start_ts":.5}):
            with self.assertRaises(ValidationError):
                AccountProfilePhotoUpload.model_validate(args)
