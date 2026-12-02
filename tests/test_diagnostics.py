# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import errno
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from telyx.bot_api import BotAPI
from telyx.config import TelyxError, read_private_json
from telyx.core import Core
from telyx.diagnostic import exception_details, failure_log
from telyx.local_api import request
from test_core import FakeSession, config, send, SCOPE


class DiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_bot_api_preserves_reason_redacts_credentials_and_endpoint(self):
        token = "1:synthetic"
        secret = "fixture_private_secret"
        endpoint = "https://example.invalid/private"
        conn = MagicMock()
        conn.getresponse.return_value.status = 400
        conn.getresponse.return_value.read.return_value = json.dumps({
            "ok": False, "error_code": 400,
            "description": (f"Bad Request: webhook rejected {endpoint} {token} {secret} "
                            f"https://example.invalid/{token}/private_suffix "
                            f"https%3A%2F%2Fexample.invalid%2F{secret}%2Fencoded_suffix"),
        }).encode()
        with patch("telyx.bot_api.http.client.HTTPSConnection", return_value=conn):
            with self.assertRaises(TelyxError) as caught:
                await BotAPI(token, "test", 4).call("setWebhook", url=endpoint, secret_token=secret)
        details = caught.exception.details
        self.assertEqual(details["provider_code"], 400)
        self.assertIn("Bad Request: webhook rejected", details["provider_description"])
        for value in (token, secret, endpoint, "private_suffix", "encoded_suffix"):
            self.assertNotIn(value, json.dumps(details))

    async def test_bot_api_invalid_response_preserves_http_phase_and_json_location(self):
        conn = MagicMock()
        conn.getresponse.return_value.status = 502
        conn.getresponse.return_value.read.return_value = b"private proxy text"
        with patch("telyx.bot_api.http.client.HTTPSConnection", return_value=conn):
            with self.assertRaises(TelyxError) as caught:
                await BotAPI("1:synthetic", "test", 4).call("getMe")
        error = caught.exception.details
        self.assertEqual(error["kind"], "outcome_unknown")
        self.assertEqual(error["http_status"], 502)
        self.assertEqual(error["transport_phase"], "response_body")
        self.assertEqual(error["json_line"], 1)
        self.assertNotIn("private proxy text", json.dumps(error))

    async def test_missing_private_socket_preserves_connection_diagnosis(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = await request(Path(tmp), "send", {"operation_id": "fixture"})
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["operation_id"], "fixture")
        self.assertEqual(result["error"]["transport_phase"], "connect")
        self.assertEqual(result["error"]["error_type"], "ConnectError")
        self.assertNotIn(tmp, json.dumps(result))

    async def test_native_failure_log_correlates_without_secret_and_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            config(state)
            core = Core(state, adapter=FakeSession)
            try:
                core.sessions["alice"].failure = OSError(errno.ENOSPC, "fixture secret path")
                with self.assertLogs("telyx.diagnostics", level="WARNING") as logs:
                    result = await core.dispatch("send", send("fixture-id"))
                    self.assertEqual(await core.dispatch("send", send("fixture-id")), result)
                self.assertEqual(len(logs.records), 1)
                entry = json.loads(logs.records[0].getMessage())
                self.assertEqual(entry["correlation_sha256"], hashlib.sha256(b"fixture-id").hexdigest())
                self.assertEqual(entry["errno_name"], "ENOSPC")
                self.assertEqual(result["error"]["errno_name"], "ENOSPC")
                self.assertNotIn("fixture secret path", json.dumps([entry, result]))
                self.assertNotIn("fixture-id", json.dumps(entry))
                self.assertEqual(core.sessions["alice"].sent, ["fixture-id"])
                self.assertEqual(result["outcome"], "outcome_unknown")
                # A logging-handler failure cannot prevent finalization.
                with patch("telyx.diagnostic.LOG.warning", side_effect=OSError("logging failed")):
                    other = await core.dispatch("send", send("another-fixture"))
                self.assertEqual(await core.dispatch("operation", {**SCOPE, "operation_id": "another-fixture"}), other)
            finally:
                await core.close()

    def test_private_config_reports_json_position_without_contents_or_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "private.json"
            path.write_text('{"fixture_private_field": }')
            path.chmod(0o600)
            with self.assertRaises(TelyxError) as caught:
                read_private_json(path)
            error = caught.exception.details
            self.assertEqual(error["kind"], "invalid_private_json")
            self.assertEqual(error["json_line"], 1)
            self.assertNotIn("fixture_private_field", json.dumps(error))
            self.assertNotIn(tmp, json.dumps(error))

    def test_sqlite_native_code_and_nested_log_without_descriptions(self):
        with sqlite3.connect(":memory:") as db:
            try:
                db.execute("select * from fixture_private_table")
            except sqlite3.Error as exc:
                details = exception_details(exc)
        self.assertEqual(details["sqlite_errorname"], "SQLITE_ERROR")
        self.assertNotIn("fixture_private_table", json.dumps(details))
        with self.assertLogs("telyx.diagnostics", level="WARNING") as logs:
            failure_log("operation_failed", {"kind": "readback_failed", "readback_error": {
                "kind": "provider_rejected", "provider_code": 429, "provider_description": "private content"}},
                correlation="example")
        entry = json.loads(logs.records[0].getMessage())
        self.assertEqual(entry["readback_error"]["provider_code"], 429)
        self.assertNotIn("private content", json.dumps(entry))
