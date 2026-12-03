# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import json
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

    async def test_unicode_filename_and_header_control_validation(self):
        from telyx.bot_api import MultipartFile
        from telyx.config import TelyxError
        raw=b"fixture"
        name="résumé.txt"
        # The native upload body preserves a Unicode filename, and cannot
        # introduce a second multipart header from an untrusted filename.
        body=MultipartFile({},"document",name,BytesIO(raw),len(raw))
        encoded=b"".join(body)
        self.assertIn(name.encode("utf-8"),encoded)
        self.assertEqual(body.length,len(encoded))
        with self.assertRaisesRegex(TelyxError,"invalid_multipart_filename"):
            MultipartFile({},"document","fixture\r\nX-Other: x",BytesIO(raw),len(raw))
