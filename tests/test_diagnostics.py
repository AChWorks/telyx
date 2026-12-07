# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

from contextlib import closing
import errno
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2 as httpx

from telyx.bot_api import BotAPI
from telyx.config import TelyxError, read_private_json, load_config, load_api_config
from telyx.core import Core
from telyx.diagnostic import exception_details, failure_log
from telyx.local_api import request
from fixture_core import FakeSession, config, send, SCOPE


class DiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_response_verification_preserves_original_identity_and_outcome(self):
        cases = [
            ("send", {"operation_id": "expected"}, 503,
             {"ok": True, "operation_id": "expected", "outcome": "confirmed"}, "unexpected_http_status"),
            ("send", {"operation_id": "expected"}, 200,
             {"ok": True, "operation_id": "unrelated-secret", "outcome": "confirmed"}, "operation_id_mismatch"),
            ("send", {"operation_id": "expected"}, 200,
             {"ok": True, "operation_id": "expected", "outcome": "pending"}, "operation_outcome_mismatch"),
            ("operation", {"operation_id": "expected"}, 200,
             {"ok": False, "operation_id": "unrelated-secret", "outcome": "pending"}, "operation_id_mismatch"),
            ("scenario_run", {"run_id": "expected"}, 200,
             {"ok": True, "run_id": "unrelated-secret", "status": "passed"}, "run_id_mismatch"),
            ("scenario_run", {"run_id": "expected"}, 200,
             {"ok": True, "run_id": "expected"}, "scenario_status_mismatch"),
            ("artifact_put", {}, 503, {"ok": True}, "unexpected_http_status"),
            ("history", {}, 502, {"ok": True}, "unexpected_http_status"),
            ("history", {}, 200, {"ok": False}, "invalid_envelope"),
            ("history", {}, 200, {"ok": False, "error": "private text"}, "invalid_envelope"),
        ]
        for method, args, status, reply, problem in cases:
            with self.subTest(method=method, problem=problem):
                client = AsyncMock()
                client.__aenter__.return_value = client
                client.post.return_value = httpx.Response(status, json=reply)
                with patch("telyx.local_api.httpx.AsyncClient", return_value=client):
                    result = await request(Path("/synthetic-state"), method, args)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["error"]["response_problem"], problem)
                self.assertEqual(result["error"]["http_status"], status)
                self.assertEqual(result["error"]["transport_phase"], "response_verify")
                self.assertNotIn("unrelated-secret", json.dumps(result))
                self.assertEqual(client.post.await_count, 1)
                if method == "send":
                    self.assertEqual(result["outcome"], "outcome_unknown")
                    self.assertEqual(result["operation_id"], "expected")
                elif method == "scenario_run":
                    self.assertEqual(result["status"], "outcome_unknown")
                    self.assertEqual(result["run_id"], "expected")
                elif method == "artifact_put":
                    self.assertEqual(result["outcome"], "local_effect_unknown")

    async def test_local_response_keeps_valid_preflight_and_pending_results(self):
        cases = [
            ("send", {"operation_id": "expected"}, 200,
             {"ok": False, "error": {"kind": "invalid_request"}}),
            ("send", {"operation_id": "expected"}, 400,
             {"ok": False, "error": {"kind": "invalid_request"}}),
            ("send", {"operation_id": "expected"}, 200,
             {"ok": False, "operation_id": "expected", "outcome": "pending"}),
            ("send", {"operation_id": "expected"}, 200,
             {"ok": True, "operation_id": "expected", "outcome": "confirmed", "result": {}}),
            ("scenario_run", {"run_id": "expected"}, 200,
             {"ok": False, "run_id": "expected", "status": "interrupted"}),
            ("scenario_status", {"run_id": "expected"}, 200,
             {"ok": False, "run_id": "expected", "error": {"kind": "identity_verification_required"}}),
        ]
        for method, args, status, reply in cases:
            with self.subTest(method=method, reply=reply):
                client = AsyncMock()
                client.__aenter__.return_value = client
                client.post.return_value = httpx.Response(status, json=reply)
                with patch("telyx.local_api.httpx.AsyncClient", return_value=client):
                    self.assertEqual(await request(Path("/synthetic-state"), method, args), reply)

    async def test_matrix_transport_rejects_malformed_or_mismatched_case_evidence(self):
        payload = {"cases": [{"run_id": "expected"}]}
        valid = {"ok": True, "run_id": "expected", "status": "passed"}
        variants = [
            ({"run_id": "expected", "status": "passed",
              "response": {**valid, "run_id": "unrelated-secret"}}, "run_id_mismatch"),
            ({"run_id": "expected", "response": valid}, "scenario_matrix_case_mismatch"),
            ({"run_id": "expected", "status": "passed",
              "response": {**valid, "ok": 1}}, "invalid_envelope"),
            ({"run_id": "expected", "status": "passed",
              "response": {"ok": True, "status": "passed"}}, "run_id_mismatch"),
            ({"run_id": "expected", "status": "failed",
              "response": {**valid, "status": "failed"}}, "scenario_status_mismatch"),
            ({"run_id": "expected", "status": "unknown",
              "response": {"ok": False, "run_id": "expected", "status": "unknown"}},
             "scenario_status_mismatch"),
            ({"run_id": "expected", "status": "rejected",
              "response": {"ok": False, "error": "private-error"}}, "invalid_envelope"),
            ({"run_id": "expected", "status": "rejected",
              "response": {"ok": False, "outcome": "pending"}}, "scenario_matrix_case_mismatch"),
            ({"run_id": "expected", "status": "rejected",
              "response": {"ok": False, "run_id": "unrelated-secret",
                           "error": {"kind": "backend_hook_configuration_changed"}}}, "run_id_mismatch"),
        ]
        for row, problem in variants:
            with self.subTest(problem=problem, row=row):
                client = AsyncMock()
                client.__aenter__.return_value = client
                reply = {"ok": row.get("status") == "passed",
                         "result": {"cases": [row]}, "error": {"kind": "scenario_matrix_incomplete"}}
                client.post.return_value = httpx.Response(200, json=reply)
                with patch("telyx.local_api.httpx.AsyncClient", return_value=client):
                    result = await request(Path("/synthetic-state"), "scenario_matrix_run", payload)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["status"], "outcome_unknown")
                self.assertEqual(result["case_run_ids"], ["expected"])
                self.assertEqual(result["error"]["response_problem"], problem)
                self.assertNotIn("unrelated-secret", json.dumps(result))
                self.assertNotIn("private-error", json.dumps(result))
                self.assertEqual(client.post.await_count, 1)

    async def test_scenario_envelopes_distinguish_rejection_from_execution_evidence(self):
        error = {"kind": "backend_hook_configuration_changed"}
        preflight = {"ok": False, "error": error}
        cases = [
            ({**preflight, "steps": [{"id": "unrelated-step", "response": {"ok": True}}]},
             "run_id_mismatch"),
            ({**preflight, "run_id": "expected", "steps": []}, "scenario_status_mismatch"),
            ({**preflight, "created_at": "unrelated-time"}, "run_id_mismatch"),
            ({**preflight, "outcome": "confirmed"}, "scenario_outcome_mismatch"),
            ({**preflight, "operation_id": "unrelated-operation"}, "scenario_outcome_mismatch"),
            ({**preflight, "run_id": "expected", "status": "failed", "outcome": "confirmed"},
             "scenario_outcome_mismatch"),
            ({**preflight, "run_id": "expected", "status": "failed", "steps": {}},
             "scenario_envelope_mismatch"),
            ({**preflight, "run_id": "expected", "status": "failed", "result": {"foreign": True}},
             "scenario_envelope_mismatch"),
        ]
        for nested, problem in cases:
            for method in ("scenario_run", "scenario_status", "scenario_matrix_run"):
                with self.subTest(method=method, problem=problem, fields=list(nested)):
                    payload = {"run_id": "expected"}
                    reply = nested
                    if method == "scenario_matrix_run":
                        payload = {"cases": [payload]}
                        reply = {"ok": False, "result": {"cases": [
                            {"run_id": "expected", "status": nested.get("status", "rejected"),
                             "response": nested}]}, "error": {"kind": "scenario_matrix_incomplete"}}
                    client = AsyncMock()
                    client.__aenter__.return_value = client
                    client.post.return_value = httpx.Response(200, json=reply)
                    with patch("telyx.local_api.httpx.AsyncClient", return_value=client):
                        result = await request(Path("/synthetic-state"), method, payload)
                    self.assertFalse(result["ok"], result)
                    self.assertEqual(result["error"]["kind"], "core_transport_unavailable")
                    self.assertEqual(result["error"]["response_problem"], problem)
                    self.assertNotIn("unrelated-", json.dumps(result))
                    self.assertNotIn("foreign", json.dumps(result))
                    if method == "scenario_run":
                        self.assertEqual(result["status"], "outcome_unknown")
                        self.assertEqual(result["run_id"], "expected")
                    elif method == "scenario_matrix_run":
                        self.assertEqual(result["status"], "outcome_unknown")
                        self.assertEqual(result["case_run_ids"], ["expected"])
                    self.assertEqual(client.post.await_count, 1)

    async def test_matrix_top_level_rejection_and_uncertainty_classification(self):
        payload = {"cases": [{"run_id": "expected"}]}
        invalid = {"ok": False, "error": {"kind": "invalid_request"}}
        for http_status, reply, valid in [
            (200, invalid, True),
            (200, {"ok": False, "error": {"kind": "backend_hook_configuration_changed",
                                          "case_index": 0}}, True),
            (400, invalid, True),
            (200, {"ok": False, "status": "passed"}, False),
            (200, {**invalid, "status": "outcome_unknown"}, False),
            (200, {**invalid, "outcome": "confirmed"}, False),
            (200, {**invalid, "run_id": "unrelated-run"}, False),
            (200, {**invalid, "steps": [{"id": "unrelated-step"}]}, False),
            (200, {**invalid, "result": None}, False),
            (200, {**invalid, "result": {"cases": []}}, False),
            (400, {**invalid, "steps": [{"id": "unrelated-step"}]}, False),
            (400, {**invalid, "result": {"cases": []}}, False),
        ]:
            with self.subTest(http_status=http_status, reply=reply):
                client = AsyncMock()
                client.__aenter__.return_value = client
                client.post.return_value = httpx.Response(http_status, json=reply)
                with patch("telyx.local_api.httpx.AsyncClient", return_value=client):
                    result = await request(Path("/synthetic-state"), "scenario_matrix_run", payload)
                self.assertEqual(client.post.await_count, 1)
                if valid:
                    self.assertEqual(result, reply)
                else:
                    self.assertEqual(result["status"], "outcome_unknown")
                    self.assertEqual(result["case_run_ids"], ["expected"])
                    self.assertEqual(result["error"]["kind"], "core_transport_unavailable")
                    self.assertNotIn("unrelated-", json.dumps(result))

    async def test_scenario_http400_only_allows_request_rejection(self):
        invalid = {"ok": False, "error": {"kind": "invalid_request"}}
        for method in ("scenario_run", "scenario_status"):
            for extra in ({}, {"steps": [{"id": "unrelated-step"}]}, {"result": {}}):
                with self.subTest(method=method, extra=extra):
                    client = AsyncMock()
                    client.__aenter__.return_value = client
                    reply = {**invalid, **extra}
                    client.post.return_value = httpx.Response(400, json=reply)
                    with patch("telyx.local_api.httpx.AsyncClient", return_value=client):
                        result = await request(Path("/synthetic-state"), method, {"run_id": "expected"})
                    if not extra:
                        self.assertEqual(result, reply)
                    else:
                        self.assertEqual(result["error"]["kind"], "core_transport_unavailable")
                        self.assertNotIn("unrelated-step", json.dumps(result))
                    self.assertEqual(client.post.await_count, 1)

    async def test_matrix_transport_keeps_exact_valid_mixed_outcomes(self):
        rows = []
        for status in ("passed", "failed", "interrupted", "running", "cancelled", "outcome_unknown"):
            rows.append({"run_id": status, "status": status,
                         "response": {"ok": status == "passed", "run_id": status, "status": status}})
        rows.extend([
            {"run_id": "rejected", "status": "rejected",
             "response": {"ok": False, "error": {"kind": "backend_hook_configuration_changed"}}},
            {"run_id": "unavailable", "status": "rejected",
             "response": {"ok": False, "run_id": "unavailable", "error": {"kind": "identity_configuration_changed"}}},
        ])
        payload = {"cases": [{"run_id": row["run_id"]} for row in rows]}
        reply = {"ok": False, "result": {"cases": rows, "parallel": True, "basis": "independent_scenario_runs"},
                 "error": {"kind": "scenario_matrix_incomplete"}}
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.return_value = httpx.Response(200, json=reply)
        with patch("telyx.local_api.httpx.AsyncClient", return_value=client):
            self.assertEqual(await request(Path("/synthetic-state"), "scenario_matrix_run", payload), reply)
        self.assertEqual(client.post.await_count, 1)

    def test_config_reports_safe_nested_fields_without_rejected_aliases_or_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            path = state / "config.json"
            path.write_text(json.dumps({"accounts": {"private-alias": {
                "network": "private-value", "api_file": "a", "session_file": "b",
                "targets": {"private-target": {"kind": "private-kind"}}}}}))
            path.chmod(0o600)
            with self.assertRaises(TelyxError) as caught:
                load_config(path)
            error = caught.exception.details
            self.assertEqual(error["stage"], "registry_validation")
            self.assertTrue(any(i.get("account_field") == "network" for i in error["issues"]))
            self.assertTrue(any(i.get("target_field") == "kind" for i in error["issues"]))
            for secret in ("private-alias", "private-value", "private-target", "private-kind", tmp):
                self.assertNotIn(secret, json.dumps(error))
            path.write_text(json.dumps({"api_id": "private-id", "api_hash": "synthetic"}))
            with self.assertRaises(TelyxError) as caught:
                load_api_config(path)
            self.assertEqual(caught.exception.details["stage"], "api_config_validation")
            self.assertEqual(caught.exception.details["issues"], [{"type": "int_type", "field": "api_id"}])
            self.assertNotIn("private-id", json.dumps(caught.exception.details))

    async def test_preflight_and_shutdown_failures_retain_native_causes(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            config(state)
            core = Core(state, adapter=FakeSession)
            original = core.sessions["alice"].close
            try:
                with patch.object(core.sessions["alice"], "prepare", new_callable=AsyncMock,
                                  side_effect=TelyxError("fixture_unavailable", error_type="OSError",
                                                        errno=errno.EIO, errno_name="EIO")):
                    with self.assertLogs("telyx.diagnostics", level="WARNING") as logs:
                        result = await core.dispatch("send", send("preflight-fixture"))
                    self.assertEqual(result["error"]["errno_name"], "EIO")
                    entry = json.loads(logs.records[0].getMessage())
                    self.assertEqual(entry["method"], "send")
                    self.assertEqual(entry["correlation_sha256"], hashlib.sha256(b"preflight-fixture").hexdigest())
                    self.assertEqual(core.sessions["alice"].sent, [])
                core.sessions["alice"].close = AsyncMock(side_effect=OSError(errno.ENOSPC, "private-value"))
                with self.assertLogs("telyx.diagnostics", level="WARNING") as logs:
                    with self.assertRaises(TelyxError) as caught:
                        await core.close()
                self.assertEqual(caught.exception.details["accounts"], ["alice"])
                self.assertEqual(caught.exception.details["failures"]["alice"]["errno_name"], "ENOSPC")
                self.assertNotIn("private-value", json.dumps(caught.exception.details))
                self.assertNotIn("alice", logs.records[0].getMessage())
            finally:
                core.sessions["alice"].close = original
                await core.close()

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

    async def test_invoice_provider_error_keeps_reason_not_order_payload(self):
        from urllib.parse import quote
        payload="private order/123"
        conn=MagicMock()
        conn.getresponse.return_value.status=400
        conn.getresponse.return_value.read.return_value=json.dumps({"ok":False,"error_code":400,
            "description":f"Bad Request: invoice rejected {payload} {quote(payload,safe='')}"}).encode()
        with patch("telyx.bot_api.http.client.HTTPSConnection",return_value=conn):
            with self.assertRaises(TelyxError) as caught:
                await BotAPI("1:synthetic","test",4).call("sendInvoice",payload=payload)
        error=caught.exception.details
        self.assertEqual(error["provider_code"],400)
        self.assertIn("invoice rejected",error["provider_description"])
        self.assertNotIn(payload,json.dumps(error))
        self.assertNotIn(quote(payload,safe=""),json.dumps(error))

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
        with closing(sqlite3.connect(":memory:")) as db:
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
