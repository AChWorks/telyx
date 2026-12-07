# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import json
import threading
import unittest
from io import BytesIO
from email import policy
from email.parser import BytesParser
from unittest.mock import patch, MagicMock

from telyx.bot_api import BotAPI


class MultipartTests(unittest.IsolatedAsyncioTestCase):
    async def test_streamed_native_multipart_both_routes(self):
        payload = b"synthetic-public-fixture"
        for network, route in (("main","/"),("test","/test/")):
            conn = MagicMock()
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = b'{"ok":true,"result":true}'
            def request(method,path,body,headers):
                self.assertEqual(method,"POST")
                self.assertTrue(path.endswith(route+"setWebhook"))
                raw = b"".join(body)
                self.assertEqual(len(raw),int(headers["Content-Length"]))
                message = BytesParser(policy=policy.default).parsebytes(
                    b"Content-Type: "+headers["Content-Type"].encode()+b"\r\n\r\n"+raw)
                parts = {part.get_param("name",header="content-disposition"):part for part in message.iter_parts()}
                self.assertEqual(parts["certificate"].get_filename(),"certificate.pem")
                self.assertEqual(parts["certificate"].get_payload(decode=True),payload)
                self.assertEqual(json.loads(parts["allowed_updates"].get_payload()),["message"])
                self.assertEqual(parts["url"].get_payload(),"https://example.invalid/test")
            conn.request.side_effect = request
            with patch("telyx.bot_api.http.client.HTTPSConnection",return_value=conn):
                result = await BotAPI("1:synthetic",network,10).call_file(
                    "setWebhook","certificate","certificate.pem",BytesIO(payload),len(payload),
                    url="https://example.invalid/test",allowed_updates=["message"])
                self.assertIs(result,True)
                conn.close.assert_called_once()

    async def test_repeated_cancellation_keeps_multipart_stream_open(self):
        payload = b"synthetic multipart fixture"
        stream = BytesIO(payload)
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        consumed = []
        api = BotAPI("1:synthetic", "test", 10)

        def request(method, params, body):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(10):
                raise AssertionError("test did not release the worker")
            consumed.append(b"".join(body))
            # Even a worker-side failure must finish before caller cleanup.
            raise OSError("synthetic lost response")

        async def invoke():
            with stream:
                await api.call_file("sendDocument", "document", "fixture.txt",
                                    stream, len(payload), chat_id=101)

        with patch.object(api, "_request", side_effect=request) as native:
            task = asyncio.create_task(invoke())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                for _ in range(3):
                    task.cancel()
                    await asyncio.sleep(0)
                    self.assertFalse(task.done())
                    self.assertFalse(stream.closed)
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(stream.closed)
                self.assertEqual(len(consumed), 1)
                self.assertIn(payload, consumed[0])
                native.assert_called_once()
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)

    async def test_unicode_filename_and_header_control_validation(self):
        from telyx.bot_api import MultipartFiles
        from telyx.config import TelyxError
        raw=b"fixture"
        name="résumé.txt"
        # The native upload body preserves a Unicode filename, and cannot
        # introduce a second multipart header from an untrusted filename.
        body=MultipartFiles({},[("document",name,BytesIO(raw),len(raw))])
        encoded=b"".join(body)
        self.assertIn(name.encode("utf-8"),encoded)
        self.assertEqual(body.length,len(encoded))
        with self.assertRaisesRegex(TelyxError,"invalid_multipart_filename"):
            MultipartFiles({},[("document","fixture\r\nX-Other: x",BytesIO(raw),len(raw))])


    async def test_streamed_multi_file_multipart_and_json_attachment_mapping(self):
        conn=MagicMock()
        conn.getresponse.return_value.status=200
        conn.getresponse.return_value.read.return_value=b'{"ok":true,"result":[]}'
        files=[("file0","first.txt",BytesIO(b"a"*70000),70000),
               ("file1","second.txt",BytesIO(b"second"),6)]
        media=[{"type":"document","media":"attach://file0"},{"type":"document","media":"attach://file1"}]
        def request(method,path,body,headers):
            self.assertTrue(path.endswith("/test/sendMediaGroup"))
            raw=b"".join(body)
            self.assertEqual(len(raw),int(headers["Content-Length"]))
            message=BytesParser(policy=policy.default).parsebytes(
                b"Content-Type: "+headers["Content-Type"].encode()+b"\r\n\r\n"+raw)
            parts={part.get_param("name",header="content-disposition"):part for part in message.iter_parts()}
            self.assertEqual(json.loads(parts["media"].get_payload()),media)
            self.assertEqual(parts["file0"].get_payload(decode=True),b"a"*70000)
            self.assertEqual(parts["file1"].get_payload(decode=True),b"second")
            self.assertEqual(parts["file0"].get_filename(),"first.txt")
            self.assertEqual(parts["file1"].get_filename(),"second.txt")
        conn.request.side_effect=request
        with patch("telyx.bot_api.http.client.HTTPSConnection",return_value=conn):
            self.assertEqual(await BotAPI("1:synthetic","test",10).call_files(
                "sendMediaGroup",files,chat_id=101,media=media),[])
        from telyx.bot_api import MultipartFiles
        from telyx.config import TelyxError
        with self.assertRaisesRegex(TelyxError,"duplicate_multipart_field"):
            MultipartFiles({"media":"x"},[("media","a",BytesIO(b"a"),1)])
        with self.assertRaisesRegex(TelyxError,"artifact_read_incomplete"):
            b"".join(MultipartFiles({},[("file0","a",BytesIO(b"a"),2)]))
