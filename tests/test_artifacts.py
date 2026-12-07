# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import base64
import hashlib
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from telethon import types

from telyx.artifacts import ArtifactRef, ArtifactStore
from telyx.config import TelyxError
from telyx.core import Core
from telyx.models import SendMedia
from telyx.store import encode, binding_scope
from telyx.telegram import TelegramAccount
from fixture_core import FakeSession, SCOPE, config, private_write
from fixture_media import document, message
from fixture_scenarios import step, ref


DATA = b"private synthetic fixture bytes"
REFERENCE = {"sha256": hashlib.sha256(DATA).hexdigest(), "size":len(DATA)}


class ArtifactSession(FakeSession):
    async def prepare(self, action, req, *, authorize=lambda: None):
        if action != "send_media":
            return await super().prepare(action, req, authorize=authorize)
        await self.identity(req.target)
        async def invoke():
            async with req.open_content() as stream:
                self.asserted_bytes = stream.read()
                self.asserted_name = stream.name
            self.sent.append(req.operation_id)
            return {"message_id":71}
        return invoke

    async def download_media(self, target, message_id, include_content, *, artifact_stream=None):
        await self.identity(target)
        artifact_stream.write(DATA[:5])
        artifact_stream.write(DATA[5:])
        return {"message_id":message_id, "content_size":len(DATA),
                "content_sha256":REFERENCE["sha256"], "media":{"kind":"document"}}


class ArtifactTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        self.core = Core(self.state, adapter=ArtifactSession)

    async def asyncTearDown(self):
        await self.core.close()
        self.temp.cleanup()

    async def call(self, method, **args):
        return await self.core.dispatch(method, {**SCOPE, **args})

    async def put(self, offset, content, reference=REFERENCE, **scope):
        return await self.call("artifact_put", artifact=reference, offset=offset,
                               content_base64=base64.b64encode(content).decode(), **scope)

    async def test_chunks_overlap_replay_restart_and_scoped_send(self):
        first = await self.put(0, DATA[:10])
        self.assertEqual(first["result"]["received"],10)
        self.assertEqual(first["result"]["status"],"partial")
        self.assertEqual((await self.put(12, DATA[12:]))["error"]["kind"],"artifact_offset_mismatch")
        self.assertEqual((await self.put(5,b"wrong"))["error"]["kind"],"artifact_chunk_conflict")
        await self.core.close()
        self.core = Core(self.state, adapter=ArtifactSession)
        sealed = await self.put(5, DATA[5:])
        self.assertEqual(sealed["result"]["status"],"complete")
        self.assertEqual(await self.put(0, DATA[:5]), sealed)
        read = (await self.call("artifact_read",artifact=REFERENCE,length=5))["result"]
        self.assertEqual(base64.b64decode(read["content_base64"]),DATA[:5])
        self.assertEqual(read["chunk_sha256"],hashlib.sha256(DATA[:5]).hexdigest())
        rest = (await self.call("artifact_read",artifact=REFERENCE,offset=read["next_offset"]))["result"]
        self.assertTrue(rest["eof"])
        self.assertEqual(base64.b64decode(rest["content_base64"]),DATA[5:])
        other = await self.call("artifact_info",artifact=REFERENCE,target="other")
        self.assertEqual(other["result"]["status"],"missing")
        payload = {"operation_id":"file-send", "filename":"fixture.bin","artifact":REFERENCE,"force_document":True}
        sent = await self.call("send_media", **payload)
        self.assertTrue(sent["ok"],sent)
        self.assertEqual(self.core.sessions["alice"].asserted_bytes,DATA)
        self.assertEqual(self.core.sessions["alice"].asserted_name,"fixture.bin")
        self.assertEqual(sent["intent"]["content_sha256"],REFERENCE["sha256"])
        self.assertNotIn(DATA.decode(),encode(self.core.journal.db.execute("SELECT intent,response FROM operations").fetchall()))
        self.assertTrue((await self.call("artifact_delete",artifact=REFERENCE))["result"]["removed"])
        self.assertEqual(await self.call("send_media",**payload),sent)
        self.assertEqual(self.core.sessions["alice"].sent,["file-send"])
        new = await self.call("send_media",**{**payload,"operation_id":"different"})
        self.assertEqual(new["error"]["kind"],"artifact_incomplete")
        listed = await self.call("operation_list",action="send_media",outcome="confirmed")
        self.assertEqual([r["operation_id"] for r in listed["result"]["operations"]],["file-send"])

    async def test_read_length_beyond_eof_uses_only_remaining_bytes(self):
        self.assertTrue((await self.put(0, DATA))["ok"])
        # The API accepts a caller-selected positive integer. A length
        # larger than Py_ssize_t must not fail when only a few bytes remain.
        for offset in (0, 5, len(DATA)):
            for length in (len(DATA) + 1, 2**63):
                with self.subTest(offset=offset, length=length):
                    result = await self.call("artifact_read", artifact=REFERENCE,
                                             offset=offset, length=length)
                    self.assertTrue(result["ok"], result)
                    chunk = result["result"]
                    self.assertEqual(base64.b64decode(chunk["content_base64"]), DATA[offset:])
                    self.assertEqual(chunk["chunk_sha256"],
                                     hashlib.sha256(DATA[offset:]).hexdigest())
                    self.assertEqual(chunk["next_offset"], len(DATA))
                    self.assertTrue(chunk["eof"])
        result = await self.call("artifact_read", artifact=REFERENCE,
                                 offset=len(DATA) + 1, length=2**63)
        self.assertEqual(result["error"]["kind"], "artifact_chunk_outside_size")
        empty = {"sha256": hashlib.sha256(b"").hexdigest(), "size": 0}
        self.assertTrue((await self.put(0, b"", reference=empty))["ok"])
        result = await self.call("artifact_read", artifact=empty, length=2**63)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["content_base64"], "")
        self.assertEqual(result["result"]["next_offset"], 0)
        self.assertTrue(result["result"]["eof"])

    async def test_repeated_cancel_retains_artifact_lock_until_worker_finishes(self):
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        finished = threading.Event()
        original = ArtifactStore.put

        def delayed_put(store, ref, offset, content):
            loop.call_soon_threadsafe(entered.set)
            try:
                if not release.wait(10):
                    raise AssertionError("test did not release the worker")
                return original(store, ref, offset, content)
            finally:
                finished.set()

        other = None
        with patch.object(ArtifactStore, "put", delayed_put):
            task = asyncio.create_task(self.put(0, DATA))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                for _ in range(3):
                    task.cancel()
                    await asyncio.sleep(0)
                    self.assertFalse(task.done())
                    self.assertFalse(finished.is_set())
                    self.assertTrue(self.core._artifact_lock.locked())
                other = asyncio.create_task(self.call("artifact_info", artifact=REFERENCE))
                await asyncio.sleep(0)
                self.assertFalse(other.done())
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(finished.is_set())
                result = await asyncio.wait_for(other, 5)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["result"]["status"], "complete")
                self.assertEqual(result["result"]["received"], len(DATA))
                # Caller cancellation did not corrupt or duplicate the
                # completed local write; exact replay is still safe.
                self.assertTrue((await self.put(0, DATA))["ok"])
            finally:
                release.set()
                await asyncio.gather(task, *([other] if other is not None else []),
                                     return_exceptions=True)
                await asyncio.to_thread(finished.wait, 5)

    async def test_integrity_conflict_and_explicit_cleanup(self):
        wrong = await self.put(0,b"x"*len(DATA))
        self.assertEqual(wrong["error"]["kind"],"artifact_integrity_mismatch")
        self.assertEqual((await self.call("artifact_info",artifact=REFERENCE))["result"]["status"],"partial")
        self.assertTrue((await self.call("artifact_delete",artifact=REFERENCE))["result"]["removed"])
        self.assertTrue((await self.put(0,DATA))["ok"])
        _, key = self.core.select(SendMedia.model_validate({**SCOPE,"operation_id":"test",
                                                           "filename":"x","artifact":REFERENCE}))
        store = self.core.artifacts(SimpleNamespace(**SCOPE),key)
        complete = store.paths(ArtifactRef.model_validate(REFERENCE))[0]
        complete.write_bytes(b"x"*len(DATA))
        result = await self.call("send_media",operation_id="corrupt",filename="x",artifact=REFERENCE)
        self.assertEqual(result["error"]["kind"],"artifact_integrity_mismatch")
        self.assertEqual(self.core.sessions["alice"].sent,[])
        complete.write_bytes(DATA+b"x")
        self.assertTrue((await self.call("artifact_delete",artifact=REFERENCE))["ok"])
        self.assertFalse(complete.exists())

    async def test_download_publication_search_and_scenario_reference(self):
        # A previous partial upload can be safely completed by verified
        # native download of exactly the same bytes.
        await self.put(0,DATA[:7])
        plan = {"run_id":"artifact", "steps":[
            step("get","download_artifact",{"message_id":71}),
            step("send","send_media",{"filename":"fixture.bin",
                "artifact":ref("get","result","artifact")})]}
        result = await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["steps"][0]["response"]["result"]["artifact"],REFERENCE)
        self.assertNotIn("content_base64",encode(result))
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual((await self.call("artifact_list"))["result"]["artifacts"][0]["status"],"complete")
        self.assertEqual((await self.call("artifact_list",modified_before="2000-01-01T00:00:00Z"))["result"]["artifacts"],[])
        self.assertEqual(len((await self.call("artifact_list",modified_before="2100-01-01T00:00:00Z"))["result"]["artifacts"]),1)
        key = encode(["main","alice","probe"])
        self.core.journal.observe(key,{"kind":"message","message_id":1,"text":"unmatched"})
        self.core.journal.observe(key,{"kind":"message","message_id":2,"text":"match"})
        self.core.journal.observe(key,{"kind":"message","message_id":3,"text":"match"})
        page = (await self.call("event_search",match={"text":"match"},limit=1))["result"]
        self.assertEqual(page["events"][0]["message_id"],2)
        page2 = (await self.call("event_search",match={"text":"match"},after=page["next_after"]))["result"]
        self.assertEqual([e["message_id"] for e in page2["events"]],[3])
        self.assertIsNone(page2["next_after"])

    async def test_validation_and_identity_guard(self):
        for req in [
            {"artifact":{"sha256":"../../escape","size":1},"offset":0,"content_base64":"eA=="},
            {"artifact":REFERENCE,"offset":len(DATA),"content_base64":"eA=="},
        ]:
            self.assertEqual((await self.call("artifact_put",**req))["error"]["kind"],"invalid_request")
        self.assertTrue((await self.put(0,DATA))["ok"])
        self.assertTrue((await self.call("identity"))["ok"])
        self.core.journal.invalidate(binding_scope("main","alice","user"))
        result = await self.call("artifact_read",artifact=REFERENCE)
        self.assertEqual(result["error"]["kind"],"identity_verification_required")


class NativeArtifactTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_native_download_sink_and_upload_stream(self):
        session = TelegramAccount(SimpleNamespace(network="main"),Mock(),Mock(),Mock(),Mock())
        session.user_id = 101
        bot = types.User(id=202,bot=True,username="fixture_bot")
        client = AsyncMock()
        session.resolve = AsyncMock(return_value=(client,bot))
        session.client=client
        session.targets["probe"]=bot
        native = message(document(size=len(DATA)),mid=71,text="")
        client.get_messages.return_value = native
        async def native_download(msg, file, **options):
            self.assertEqual(file.tell(),0)
            file.write(DATA[:5])
            file.write(DATA[5:])
            return file
        client.download_media.side_effect = native_download
        with tempfile.TemporaryDirectory() as directory:
            store = ArtifactStore(Path(directory),"synthetic")
            with store.capture() as stream:
                result = await session.download_media("probe",71,False,artifact_stream=stream)
                self.assertEqual(result["content_sha256"],REFERENCE["sha256"])
                store.publish(stream,ArtifactRef.model_validate(REFERENCE))
            req = SendMedia.model_validate({**SCOPE,"operation_id":"send","filename":"chosen.bin",
                                            "artifact":REFERENCE,"force_document":True})
            req.attach_store(store)
            async def native_upload(peer, stream, **options):
                self.assertEqual(peer,bot)
                self.assertEqual(stream.name,"chosen.bin")
                self.assertEqual(stream.read(),DATA)
                return native
            client.send_file.side_effect = native_upload
            sent = await (await session.prepare("send_media",req))()
            self.assertEqual(sent["message_id"],71)
