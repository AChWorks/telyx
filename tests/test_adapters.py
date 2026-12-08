# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx2 as httpx
import uvicorn
from mcp.client import Client
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

import telyx
from telyx.local_api import PrivateSocket, api_app, delegated_requests, request
from telyx.mcp_adapter import make_mcp
from telyx.config import TelyxError
from telyx.core import Core
from telyx.models import REQUESTS
from telyx.surface import PUBLIC_METHODS, method_schema
from telyx.lifecycle import lifecycle_intent
from telyx.store import binding_scope, digest, encode
from telyx.scenario import ScenarioRunRequest, ScenarioStatusRequest, ScenarioStatus, ScenarioList, ScenarioMatrixRequest
from fixture_core import config, private_write, FakeSession, SCOPE
from fixture_backend import configure_hook, assertion, plan as backend_plan
from qualification.probe_bot import publish_evidence


async def communicate_cli(process, payload, *, timeout=10):
    """Drain and reap the test child even if its deadline or caller fails."""
    task = asyncio.create_task(process.communicate(payload))
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout)
    except BaseException:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await asyncio.gather(task, return_exceptions=True)
        await process.wait()
        raise


async def batched_cli_calls(directory, cases, logs):
    """Run the actual CLI parser, stdin/stdout and Unix API per case.

    Independent cold-start and termination tests still use real one-shot
    entrypoints. This synthetic parity matrix need not reimport hundreds of
    Pydantic models for each invalid payload or equivalent read.
    """
    program = """
import contextlib, io, json, sys
from unittest.mock import patch
from telyx.cli import main
cases = json.load(sys.stdin)
results = []
for method, payload in cases:
    output = io.StringIO()
    with (patch.object(sys, 'argv', ['telyx', '--state', sys.argv[1], 'call', method]),
          patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))),
          contextlib.redirect_stdout(output)):
        code = main()
    results.append([code, json.loads(output.getvalue())])
print(json.dumps(results))
"""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", program, directory,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=logs)
    output, _ = await communicate_cli(process, json.dumps(cases).encode(), timeout=10 * len(cases))
    if process.returncode != 0:
        raise AssertionError(f"CLI parity worker exited {process.returncode}")
    return json.loads(output)


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_timed_out_cli_is_reaped(self):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import time; time.sleep(60)",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        with self.assertRaises(TimeoutError):
            await communicate_cli(process, b"", timeout=.05)
        self.assertIsNotNone(process.returncode)
        self.assertTrue(process.stdout.at_eof())
        self.assertTrue(process.stderr.at_eof())

    async def test_local_api_forwarding(self):
        core = AsyncMock()
        core.dispatch.return_value = {"ok": True, "result": [1]}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_app(core)),
                                     base_url="http://local") as client:
            response = await client.post("/v1/history", json={"account": "a"})
            self.assertEqual(response.json(), {"ok": True, "result": [1]})
            core.dispatch.assert_awaited_with("history", {"account": "a"}, trusted_caller="delegated")
            media = {"network": "main", "account": "a", "target": "b",
                     "operation_id": "media", "filename": "fixture.bin",
                     "content_base64": "eA==", "force_document": True}
            response = await client.post("/v1/send_media", json=media)
            self.assertEqual(response.json(), {"ok": True, "result": [1]})
            core.dispatch.assert_awaited_with("send_media", media, trusted_caller="delegated")
            response = await client.post("/v1/history", json=[1])
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["error"]["kind"], "invalid_request")

    async def test_transport_failure_cannot_confirm_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            value = await request(state, "send", {"operation_id": "one"})
            self.assertEqual(value["outcome"], "outcome_unknown")
            self.assertEqual(value["operation_id"], "one")
            self.assertFalse(value["ok"])
            self.assertNotIn("outcome", await request(state, "status"))
            for method in ("bot_create", "bot_configure", "bot_rotate", "bot_delete", "send_media"):
                value = await request(state, method, {"operation_id": "lifecycle"})
                self.assertEqual(value["outcome"], "outcome_unknown")
                self.assertEqual(value["operation_id"], "lifecycle")
            scenario = await request(state, "scenario_run", {"run_id": "run"})
            self.assertEqual(scenario["status"], "outcome_unknown")
            self.assertEqual(scenario["run_id"], "run")

    async def test_delegated_requests_reuse_lifetime_and_recover_after_core_restart(self):
        from telyx import local_api

        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            calls = []
            all_arrived = asyncio.Event()
            release = asyncio.Event()
            # Deliberately exceed HTTPX's default active pool size, which
            # previously did not constrain independent private requests.
            count = 101
            core = AsyncMock()

            async def dispatch(method, payload, *, trusted_caller):
                calls.append((method, payload, trusted_caller))
                if method == "history":
                    if sum(m == "history" for m, _, _ in calls) == count:
                        all_arrived.set()
                    await release.wait()
                    return {"ok": True, "result": payload}
                if method == "send":
                    return {"ok": True, "operation_id": "different-id",
                            "outcome": "confirmed"}
                return {"ok": True, "result": {"available": True}}

            core.dispatch.side_effect = dispatch

            @asynccontextmanager
            async def running_api():
                listener = PrivateSocket(state / "api.sock")
                server = uvicorn.Server(uvicorn.Config(
                    api_app(core), lifespan="off", log_level="warning",
                    access_log=False))
                task = asyncio.create_task(server.serve(sockets=[listener.sock]))
                try:
                    async with asyncio.timeout(10):
                        while not server.started:
                            self.assertFalse(task.done())
                            await asyncio.sleep(.02)
                    yield
                finally:
                    server.should_exit = True
                    try:
                        await asyncio.wait_for(task, 10)
                    finally:
                        listener.close()

            clients = []
            create = local_api._http_client

            def record_client(*args, **kwargs):
                client = create(*args, **kwargs)
                clients.append(client)
                return client

            with patch.object(local_api, "_http_client", side_effect=record_client):
                async with delegated_requests(state) as call:
                    self.assertEqual(clients, [])
                    async with running_api():
                        self.assertTrue((await call("status"))["ok"])
                        self.assertTrue((await call("status"))["ok"])
                        self.assertEqual(len(clients), 1)
                        self.assertFalse(clients[0].is_closed)

                        mismatch = await call("send", {"operation_id": "expected"})
                        self.assertFalse(mismatch["ok"])
                        self.assertEqual(mismatch["operation_id"], "expected")
                        self.assertEqual(mismatch["outcome"], "outcome_unknown")
                        self.assertEqual(mismatch["error"]["response_problem"],
                                         "operation_id_mismatch")
                        self.assertEqual(sum(m == "send" for m, _, _ in calls), 1)

                        tasks = [asyncio.create_task(call("history", {"n": n}))
                                 for n in range(count)]
                        try:
                            await asyncio.wait_for(all_arrived.wait(), 15)
                        finally:
                            release.set()
                            results = await asyncio.gather(*tasks)
                        self.assertEqual(results, [
                            {"ok": True, "result": {"n": n}} for n in range(count)])
                        self.assertEqual(len(clients), 1)

                    # The same pool must report uncertainty, without an
                    # automatic reissue, when the Core socket disappears.
                    unavailable = await call("send", {"operation_id": "offline"})
                    self.assertFalse(unavailable["ok"])
                    self.assertEqual(unavailable["outcome"], "outcome_unknown")
                    self.assertEqual(unavailable["operation_id"], "offline")
                    self.assertEqual(unavailable["error"]["kind"],
                                     "core_transport_unavailable")
                    self.assertEqual(sum(m == "send" for m, _, _ in calls), 1)

                    # A later explicit call reconnects to a replacement Core.
                    async with running_api():
                        self.assertTrue((await call("status"))["ok"])
                        self.assertEqual(len(clients), 1)
                    self.assertTrue(all(role == "delegated" for _, _, role in calls))
                self.assertTrue(clients[0].is_closed)

    async def test_inconsistent_private_http_reply_is_not_success_through_cli_or_mcp(self):
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.routing import Route

        requests = []
        async def broken_reply(req):
            payload = await req.json()
            requests.append(payload["operation_id"])
            if payload["operation_id"] == "bad-status":
                return JSONResponse({"ok": True, "operation_id": "bad-status",
                                     "outcome": "confirmed"}, status_code=503)
            return JSONResponse({"ok": True, "operation_id": "another-fixture",
                                 "outcome": "confirmed"})

        async def broken_matrix(req):
            payload = await req.json()
            run_id = payload["cases"][0]["run_id"]
            requests.append(run_id)
            if run_id == "matrix-rejection-evidence":
                return JSONResponse({"ok": False, "error": {"kind": "scenario_matrix_incomplete"},
                    "result": {"cases": [{"run_id": run_id, "status": "rejected",
                        "response": {"ok": False, "error": {"kind": "backend_hook_configuration_changed"},
                                     "steps": [{"id": "another-fixture", "response": {"ok": True}}]}}]}})
            if run_id == "matrix-view-mismatch":
                return JSONResponse({"ok": True, "result": {"cases": [
                    {"run_id": run_id, "status": "passed",
                     "response": {"ok": True, "status": "passed", "run_id": run_id,
                         "result_view": "selected",
                         "step_counts": {"passed": 1, "failed": 0, "skipped": 0, "unfinished": 0},
                         "diagnostics": [],
                         "selected_steps": [{"step_id": "check", "availability": "retained",
                             "record": {"id": "another-fixture", "action": "assert", "response": {"ok": True}}}]}}]}})
            if run_id in ("matrix-inventory-overflow", "matrix-missing-operation"):
                missing_operation = run_id == "matrix-missing-operation"
                state = "running" if missing_operation else "passed"
                response = {"ok": not missing_operation, "status": state, "run_id": run_id,
                    "result_view": "selected",
                    "step_counts": {"passed": int(not missing_operation), "failed": 0,
                                    "skipped": 0, "unfinished": int(missing_operation)},
                    "diagnostics": [], "selected_steps": []}
                if missing_operation:
                    response["diagnostics"] = [{"id": "send", "action": "send", "state": "unfinished"}]
                    response["selected_steps"] = [{"step_id": "send", "availability": "retained",
                        "record": {"id": "send", "action": "send", "response": None}}]
                else:
                    response["selected_steps"] = [
                        {"step_id": step_id, "availability": "retained", "record": {
                            "id": step_id, "action": "fixture",
                            "response": {"ok": True, "result": "synthetic-foreign-evidence"}}}
                        for step_id in ("first", "second")]
                return JSONResponse({"ok": response["ok"], "result": {"cases": [
                    {"run_id": run_id, "status": state, "response": response}]},
                    **({"error": {"kind": "scenario_matrix_incomplete"}} if missing_operation else {})})
            if run_id in ("matrix-redacted-locator-empty", "matrix-redacted-locator-invalid"):
                response = {"ok": False, "status": "interrupted", "run_id": run_id,
                    "result_view": "summary",
                    "step_counts": {"passed": 0, "failed": 0, "skipped": 0, "unfinished": 1},
                    "diagnostics": [{"id": "[redacted bot token]", "action": "send",
                        "state": "unfinished", "operation_id": "" if run_id.endswith("empty")
                        else "synthetic-foreign-evidence"}]}
                return JSONResponse({"ok": False, "error": {"kind": "scenario_matrix_incomplete"},
                    "result": {"cases": [{"run_id": run_id, "status": "interrupted",
                                         "response": response}]}})
            if run_id == "matrix-rejection":
                return JSONResponse({"ok": False, "error": {"kind": "backend_hook_configuration_changed",
                                                           "case_index": 0}})
            if run_id == "matrix-contradictory-status":
                return JSONResponse({"ok": False, "status": "passed"})
            return JSONResponse({"ok": True, "result": {"cases": [
                {"run_id": run_id, "status": "passed",
                 "response": {"ok": True, "status": "passed", "run_id": "another-fixture"}}]}})

        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            listener = PrivateSocket(state / "api.sock")
            app = Starlette(routes=[Route("/v1/send", broken_reply, methods=["POST"]),
                                   Route("/v1/scenario_matrix_run", broken_matrix, methods=["POST"])])
            server = uvicorn.Server(uvicorn.Config(app, lifespan="off",
                                                   log_level="warning", access_log=False))
            task = asyncio.create_task(server.serve(sockets=[listener.sock]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        self.assertFalse(task.done())
                        await asyncio.sleep(.02)
                first = {**SCOPE, "operation_id": "bad-status", "text": "synthetic"}
                cli = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "telyx.cli", "--state", directory, "call", "send",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE)
                out, err = await communicate_cli(cli, json.dumps(first).encode())
                self.assertEqual(cli.returncode, 1, err)
                result = json.loads(out)
                self.assertEqual(result["outcome"], "outcome_unknown")
                self.assertEqual(result["operation_id"], first["operation_id"])
                self.assertEqual(result["error"]["http_status"], 503)
                self.assertEqual(result["error"]["response_problem"], "unexpected_http_status")
                second = {**first, "operation_id": "bad-correlation"}
                async with (delegated_requests(state) as call,
                            Client(make_mcp(state, call=call)) as client):
                    response = await client.call_tool("telyx_send", second)
                    result = response.structured_content
                    self.assertFalse(response.is_error)
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["outcome"], "outcome_unknown")
                    self.assertEqual(result["operation_id"], second["operation_id"])
                    self.assertEqual(result["error"]["response_problem"], "operation_id_mismatch")
                    self.assertNotIn("another-fixture", json.dumps(result))
                matrix = {"steps": [{"id": "check", "action": "assert",
                                     "args": {"actual": 1, "equals": 1}}],
                          "cases": [{"run_id": "matrix-expected"}]}
                cli = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "telyx.cli", "--state", directory, "call", "scenario_matrix_run",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE)
                out, err = await communicate_cli(cli, json.dumps(matrix).encode())
                self.assertEqual(cli.returncode, 1, err)
                result = json.loads(out)
                self.assertEqual(result["status"], "outcome_unknown")
                self.assertEqual(result["case_run_ids"], ["matrix-expected"])
                self.assertEqual(result["error"]["response_problem"], "run_id_mismatch")
                async with (delegated_requests(state) as call,
                            Client(make_mcp(state, call=call)) as client):
                    response = await client.call_tool("telyx_scenario_matrix_run", matrix)
                    self.assertFalse(response.is_error)
                    self.assertEqual(response.structured_content, result)
                self.assertNotIn("another-fixture", json.dumps(result))
                matrix_ids = ["matrix-rejection-evidence", "matrix-contradictory-status", "matrix-rejection"]
                plans = [{**matrix, "cases": [{"run_id": run_id}]} for run_id in matrix_ids]
                results = await batched_cli_calls(directory,
                    [("scenario_matrix_run", plan) for plan in plans], logs=asyncio.subprocess.DEVNULL)
                self.assertEqual(len(results), len(plans))
                async with (delegated_requests(state) as call,
                            Client(make_mcp(state, call=call)) as client):
                    for run_id, plan, (code, result) in zip(matrix_ids, plans, results):
                        self.assertEqual(code, 1)
                        response = await client.call_tool("telyx_scenario_matrix_run", plan)
                        self.assertFalse(response.is_error)
                        self.assertEqual(response.structured_content, result)
                        if run_id == "matrix-rejection":
                            self.assertEqual(result, {"ok": False, "error": {
                                "kind": "backend_hook_configuration_changed", "case_index": 0}})
                        else:
                            self.assertEqual(result["status"], "outcome_unknown")
                            self.assertEqual(result["case_run_ids"], [run_id])
                            self.assertEqual(result["error"]["response_problem"],
                                "run_id_mismatch" if run_id == matrix_ids[0]
                                else "scenario_matrix_envelope_mismatch")
                            self.assertNotIn("another-fixture", json.dumps(result))
                invalid_view = {**matrix, "cases": [{"run_id": "matrix-view-mismatch"}],
                                "result_view": {"mode": "selected", "step_ids": ["check"]}}
                code, rejected = (await batched_cli_calls(directory, [("scenario_matrix_run", invalid_view)],
                                                           logs=asyncio.subprocess.DEVNULL))[0]
                self.assertEqual(code, 1)
                self.assertEqual(rejected["status"], "outcome_unknown")
                self.assertEqual(rejected["case_run_ids"], ["matrix-view-mismatch"])
                self.assertEqual(rejected["error"]["response_problem"], "scenario_result_selection_mismatch")
                self.assertNotIn("another-fixture", json.dumps(rejected))
                async with (delegated_requests(state) as call,
                            Client(make_mcp(state, call=call)) as client):
                    response = await client.call_tool("telyx_scenario_matrix_run", invalid_view)
                    self.assertFalse(response.is_error)
                    self.assertEqual(response.structured_content, rejected)
                inventory = {"steps": [
                    {"id": step_id, "action": "fixture", "args": {"value": 1}}
                    for step_id in ("first", "second")],
                    "cases": [{"run_id": "matrix-inventory-overflow"}],
                    "result_view": {"mode": "selected", "step_ids": ["first", "second"]}}
                missing_operation = {"steps": [{"id": "send", "action": "send", "scope": SCOPE,
                                                  "args": {"text": "synthetic"}}],
                    "cases": [{"run_id": "matrix-missing-operation"}],
                    "result_view": {"mode": "selected", "step_ids": ["send"]}}
                redacted_locators = [{**missing_operation,
                    "steps": [{"id": "12345:" + "x" * 28, "action": "send", "scope": SCOPE,
                               "args": {"text": "synthetic"}}],
                    "cases": [{"run_id": "matrix-redacted-locator-" + kind}],
                    "result_view": {"mode": "summary"}} for kind in ("empty", "invalid")]
                remediated = [inventory, missing_operation, *redacted_locators]
                results = await batched_cli_calls(directory,
                    [("scenario_matrix_run", payload) for payload in remediated],
                    logs=asyncio.subprocess.DEVNULL)
                async with (delegated_requests(state) as call,
                            Client(make_mcp(state, call=call)) as client):
                    for payload, (code, result), problem in zip(
                            remediated, results, ("scenario_result_selection_mismatch",
                                                  *("scenario_result_diagnostics_mismatch",) * 3),
                            strict=True):
                        self.assertEqual(code, 1)
                        self.assertFalse(result["ok"])
                        self.assertEqual(result["status"], "outcome_unknown")
                        self.assertEqual(result["case_run_ids"], [payload["cases"][0]["run_id"]])
                        self.assertEqual(result["error"]["response_problem"], problem)
                        self.assertNotIn("result", result)
                        self.assertNotIn("synthetic-foreign-evidence", json.dumps(result))
                        response = await client.call_tool("telyx_scenario_matrix_run", payload)
                        self.assertFalse(response.is_error)
                        self.assertEqual(response.structured_content, result)
                self.assertEqual(requests, ["bad-status", "bad-correlation",
                                            "matrix-expected", "matrix-expected", *matrix_ids, *matrix_ids,
                                            "matrix-view-mismatch", "matrix-view-mismatch",
                                            "matrix-inventory-overflow", "matrix-missing-operation",
                                            "matrix-redacted-locator-empty", "matrix-redacted-locator-invalid",
                                            "matrix-inventory-overflow", "matrix-missing-operation",
                                            "matrix-redacted-locator-empty", "matrix-redacted-locator-invalid"])
            finally:
                server.should_exit = True
                try:
                    await asyncio.wait_for(task, 10)
                finally:
                    listener.close()

    async def test_mcp_native_sdk_tools_and_arguments(self):
        with patch("telyx.mcp_adapter.request", new_callable=AsyncMock) as invoke:
            invoke.return_value = {"ok": True, "result": "synthetic"}
            state = Path("/unused-private-test")
            server = make_mcp(state)
            self.assertIn('telyx_capabilities {"method":"capabilities"}',
                          server.create_initialization_options().instructions)
            async with Client(server) as client:
                tools = await client.list_tools()
                self.assertEqual({tool.name for tool in tools.tools},
                                 {"telyx_status", "telyx_capabilities", "telyx_identity", "telyx_history",
                                  "telyx_events", "telyx_operation", "telyx_send", "telyx_send_media", "telyx_download_media", "telyx_click",
                                  "telyx_membership_read", "telyx_dialog_peer_settings_read", "telyx_dialog_private_configure", "telyx_dialog_contact_bar_dismiss", "telyx_dialog_read", "telyx_dialog_configure", "telyx_dialog_read_history", "telyx_dialog_draft_set", "telyx_chat_inspect", "telyx_chat_admin_log_list", "telyx_chat_statistics_read", "telyx_message_statistics_read", "telyx_chat_profile_appearance_read", "telyx_chat_profile_color_set", "telyx_chat_profile_tab_set", "telyx_chat_usernames_read", "telyx_chat_username_check", "telyx_chat_username_toggle", "telyx_chat_username_order", "telyx_chat_photo_read", "telyx_chat_photo_history", "telyx_chat_photo_upload", "telyx_chat_photo_select", "telyx_chat_photo_clear", "telyx_chat_configure", "telyx_chat_reactions_set", "telyx_chat_convert", "telyx_chat_links", "telyx_chat_discussion_set", "telyx_chat_direct_messages_read", "telyx_chat_direct_messages_set", "telyx_monoforum_list", "telyx_monoforum_read", "telyx_monoforum_history", "telyx_monoforum_read_history", "telyx_monoforum_draft_set", "telyx_monoforum_unread_set", "telyx_community_list", "telyx_community_inspect", "telyx_community_create", "telyx_community_configure", "telyx_community_participant_ban_set", "telyx_community_requests_decide", "telyx_community_collapsed_set", "telyx_community_link_requests", "telyx_community_link_set", "telyx_community_request_decide", "telyx_community_participant_chats", "telyx_topic_list", "telyx_topic_read", "telyx_topic_create", "telyx_topic_edit", "telyx_topic_pin", "telyx_topic_delete", "telyx_topic_notifications_set", "telyx_topic_draft_set", "telyx_topic_read_history", "telyx_invite_admin_owners", "telyx_invite_admin_importers", "telyx_invite_admin_delete", "telyx_invite_admin_clear_revoked", "telyx_invite_admin_list", "telyx_invite_admin_link", "telyx_invite_admin_create", "telyx_invite_admin_edit", "telyx_invite_admin_revoke", "telyx_participant_read", "telyx_participant_list", "telyx_participant_request_list", "telyx_participant_request_decide", "telyx_participant_admin_set", "telyx_participant_invite", "telyx_participant_remove", "telyx_participant_restrictions_set", "telyx_membership_join", "telyx_membership_leave", "telyx_forward_messages", "telyx_edit_message", "telyx_delete_message", "telyx_send_album", "telyx_send_payload", "telyx_artifact_put", "telyx_artifact_info",
                                  "telyx_artifact_read", "telyx_artifact_list", "telyx_artifact_delete",
                                  "telyx_download_artifact", "telyx_operation_list", "telyx_event_search",
                                  "telyx_scenario_run", "telyx_scenario_status", "telyx_scenario_list", "telyx_scenario_cancel", "telyx_scenario_matrix_run",
                                  "telyx_checkpoint", "telyx_wait_event", "telyx_diagnostics", "telyx_observation_recover", "telyx_account_checkpoint", "telyx_account_wait_event", "telyx_account_events", "telyx_account_event_search", "telyx_account_diagnostics", "telyx_account_observation_recover",
                                  "telyx_account_identity", "telyx_folder_list", "telyx_folder_set", "telyx_folder_delete", "telyx_folder_order", "telyx_folder_tags_set", "telyx_folder_invites_list", "telyx_folder_invite_link", "telyx_folder_invite_inspect", "telyx_folder_invite_export", "telyx_folder_invite_edit", "telyx_folder_invite_delete", "telyx_folder_invite_join", "telyx_folder_invite_join_reference", "telyx_folder_updates_read", "telyx_folder_updates_join", "telyx_folder_updates_hide", "telyx_folder_leave_suggestions", "telyx_folder_leave", "telyx_block_list", "telyx_block_read", "telyx_block_set", "telyx_chat_create", "telyx_account_authorizations_list", "telyx_account_authorization_set", "telyx_account_authorization_revoke", "telyx_account_content_policy_read", "telyx_account_content_policy_set", "telyx_account_themes_list", "telyx_account_theme_set", "telyx_account_wallpapers_list", "telyx_account_wallpaper_set", "telyx_chat_themes_list", "telyx_dialog_appearance_read", "telyx_dialog_theme_set", "telyx_dialog_wallpaper_set", "telyx_account_terms_read", "telyx_account_paid_reaction_privacy_read", "telyx_contacts_ids_read", "telyx_contacts_statuses_read", "telyx_contact_requirements_read", "telyx_account_security_read", "telyx_account_privacy_read", "telyx_account_privacy_set", "telyx_account_global_privacy_read", "telyx_account_global_privacy_set", "telyx_account_notification_read", "telyx_account_notification_set", "telyx_account_notification_exceptions", "telyx_profile_color_catalog", "telyx_profile_background_emojis", "telyx_account_profile_appearance_read", "telyx_account_profile_color_set", "telyx_account_profile_tab_set", "telyx_account_profile_music_list", "telyx_account_profile_music_source", "telyx_account_profile_music_set", "telyx_saved_dialogs_list", "telyx_saved_dialog_read", "telyx_saved_history", "telyx_saved_search", "telyx_saved_dialog_pin", "telyx_saved_dialog_order", "telyx_saved_dialog_clear", "telyx_saved_tags_read", "telyx_saved_tag_recommendations", "telyx_saved_tag_title_set", "telyx_saved_message_tags_set", "telyx_account_default_reaction_read", "telyx_account_default_reaction_set", "telyx_account_reaction_notifications_read", "telyx_account_reaction_notifications_set", "telyx_top_peers_read", "telyx_top_peers_set", "telyx_top_peer_reset", "telyx_contact_note_read", "telyx_contact_note_set", "telyx_account_autodownload_read", "telyx_account_autodownload_set", "telyx_account_status_read", "telyx_account_status_set", "telyx_account_preference_read", "telyx_account_preference_set", "telyx_account_usernames_read", "telyx_account_username_check", "telyx_account_username_set", "telyx_account_username_toggle", "telyx_account_username_order", "telyx_close_friends_read", "telyx_close_friends_set", "telyx_account_profile", "telyx_account_profile_update", "telyx_contacts_list", "telyx_contact_add", "telyx_contact_remove", "telyx_invite_inspect", "telyx_invite_join", "telyx_invite_join_reference", "telyx_account_operation", "telyx_account_operation_list", "telyx_peer_history", "telyx_peer_discover", "telyx_peer_resolve", "telyx_peer_associate", "telyx_target_list", "telyx_target_prepare", "telyx_target_update", "telyx_target_remove", "telyx_target_reconcile", "telyx_bot_inspect", "telyx_bot_create",
                                  "telyx_bot_configure", "telyx_bot_rotate", "telyx_bot_delete",
                                  "telyx_message_search", "telyx_message_interaction_read", "telyx_message_read_receipts", "telyx_message_moderate_delete",
                                  "telyx_invoice_form_read", "telyx_paid_message_revenue_read",
                                  "telyx_story_can_send", "telyx_story_active_list", "telyx_story_archive_list",
                                  "telyx_story_pinned_list", "telyx_story_read", "telyx_story_views_read",
                                  "telyx_story_interactions_list", "telyx_story_download_artifact",
                                  "telyx_story_send", "telyx_story_edit", "telyx_story_edit_media",
                                  "telyx_story_pin_set", "telyx_story_delete", "telyx_story_mark_read",
                                  "telyx_story_record_view",
                                  "telyx_message_translate", "telyx_message_transcribe", "telyx_sticker_sets_list",
                                  "telyx_sticker_set_read", "telyx_custom_emoji_read",
                                  "telyx_inline_query_read", "telyx_inline_result_send", "telyx_bot_start", "telyx_bot_share_peers",
                                  "telyx_message_reactions_set", "telyx_message_pin_set", "telyx_live_location_edit", "telyx_live_location_stop",
                                  "telyx_poll_create", "telyx_poll_vote", "telyx_poll_close",
                                  "telyx_scheduled_list", "telyx_scheduled_create", "telyx_scheduled_edit",
                                  "telyx_scheduled_cancel", "telyx_scheduled_send",
                                  "telyx_chat_send_as_read", "telyx_chat_send_as_set",
                                  "telyx_account_owned_bots_list", "telyx_account_extended_profile_read",
                                  "telyx_account_birthday_set", "telyx_business_profile_read",
                                  "telyx_business_hours_set", "telyx_business_location_set",
                                  "telyx_bot_actor_identity", "telyx_bot_actor_chat_read", "telyx_bot_actor_member_read",
                                  "telyx_bot_actor_business_read", "telyx_bot_actor_join_request_decide", "telyx_bot_actor_join_query_answer",
                                   "telyx_bot_actor_join_query_webapp", "telyx_bot_actor_member_admin_set",
                                  "telyx_bot_actor_member_permissions_set", "telyx_bot_actor_member_ban_set",
                                  "telyx_bot_actor_member_label_set", "telyx_bot_actor_chat_permissions_set", "telyx_bot_actor_updates_peek",
                                  "telyx_bot_actor_updates_capture", "telyx_bot_actor_updates_ack",
                                  "telyx_bot_actor_send_payload", "telyx_bot_actor_live_location_edit", "telyx_bot_actor_live_location_stop", "telyx_bot_actor_send_media",
                                  "telyx_bot_actor_send_album", "telyx_bot_actor_edit_media",
                                  "telyx_bot_actor_stars_invoice_send", "telyx_bot_actor_pre_checkout_answer",
                                  "telyx_bot_actor_stars_balance", "telyx_bot_actor_stars_transactions",
                                  "telyx_bot_actor_paid_media_send", "telyx_bot_actor_paid_media_purchase_read",
                                  "telyx_bot_actor_transfer", "telyx_bot_actor_caption_set", "telyx_bot_actor_keyboard_set",
                                  "telyx_bot_actor_poll_send", "telyx_bot_actor_poll_stop", "telyx_bot_actor_pin_set",
                                  "telyx_bot_actor_reaction_set", "telyx_bot_actor_chat_action", "telyx_bot_actor_business_message_read",
                                  "telyx_bot_actor_business_message_delete", "telyx_bot_actor_inline_answer", "telyx_bot_actor_inline_callback",
                                  "telyx_bot_actor_guest_answer", "telyx_bot_actor_inline_edit",
                                  "telyx_bot_actor_rich_send", "telyx_bot_actor_rich_edit", "telyx_bot_actor_draft_send",
                                  "telyx_bot_actor_topic_create", "telyx_bot_actor_topic_edit",
                                  "telyx_bot_actor_widget_send", "telyx_bot_actor_shared_widget_send",
                                  "telyx_bot_actor_widget_answer", "telyx_bot_actor_widget_edit", "telyx_bot_actor_shared_widget_edit",
                                  "telyx_bot_actor_inline_widget_edit", "telyx_bot_actor_ephemeral_send",
                                  "telyx_bot_actor_ephemeral_edit", "telyx_bot_actor_ephemeral_delete",
                                  "telyx_bot_actor_ephemeral_callback", "telyx_bot_actor_live_photo_send",
                                  "telyx_bot_actor_live_photo_edit", "telyx_bot_actor_topic_action",
                                  "telyx_bot_actor_send", "telyx_bot_actor_send_reply_markup", "telyx_bot_actor_edit", "telyx_bot_actor_delete",
                                  "telyx_bot_actor_answer_callback", "telyx_managed_bot_access_read", "telyx_managed_bot_access_set",
                                  "telyx_business_connected_bots_list", "telyx_business_connection_set",
                                  "telyx_business_peer_read", "telyx_business_peer_set",
                                  "telyx_suggested_post_read", "telyx_suggested_post_propose_free",
                                  "telyx_suggested_post_decide_free", "telyx_quick_reply_append_payload",
                                  "telyx_quick_reply_list",
                                  "telyx_quick_reply_read", "telyx_quick_reply_append",
                                  "telyx_quick_reply_edit", "telyx_quick_reply_rename",
                                  "telyx_quick_reply_order", "telyx_quick_reply_delete_messages",
                                   "telyx_quick_reply_delete", "telyx_quick_reply_send",
                                  "telyx_business_intro_set", "telyx_business_greeting_set", "telyx_business_away_set",
                                  "telyx_account_emoji_status_list", "telyx_account_emoji_status_set",
                                  "telyx_account_personal_channels_list", "telyx_account_personal_channel_set",
                                  "telyx_account_entitlements_read", "telyx_account_message_effects_list", "telyx_account_premium_options",
                                  "telyx_account_stars_balance", "telyx_account_stars_transactions",
                                  "telyx_account_stars_subscriptions", "telyx_account_stars_topup_options",
                                  "telyx_account_premium_gift_options", "telyx_account_star_gifts_catalog",
                                  "telyx_account_star_gifts_inventory",
                                  "telyx_account_autosave_read", "telyx_account_autosave_set", "telyx_account_ringtones_list",
                                  "telyx_account_profile_photos_list", "telyx_account_profile_photo_upload",
                                  "telyx_account_profile_photo_select", "telyx_account_profile_photo_delete",
                                  "telyx_account_ringtone_upload", "telyx_account_ringtone_remove",
                                  "telyx_business_chat_links_list", "telyx_business_chat_link_read",
                                  "telyx_business_chat_link_create", "telyx_business_chat_link_edit", "telyx_business_chat_link_delete",
                                   "telyx_dialog_alerts_read", "telyx_topic_alerts_read", "telyx_monoforum_reactions_read",
                                  "telyx_scheduled_create_media", "telyx_scheduled_create_payload",
                                  "telyx_scheduled_edit_media", "telyx_scheduled_edit_payload",
                                  "telyx_quick_reply_append_media", "telyx_quick_reply_edit_media",
                                  "telyx_suggested_post_propose_media_free", "telyx_suggested_post_propose_payload_free"})
                models = {**REQUESTS, "scenario_run": ScenarioRunRequest, "scenario_status": ScenarioStatusRequest, "scenario_list": ScenarioList, "scenario_cancel": ScenarioStatus, "scenario_matrix_run": ScenarioMatrixRequest}
                for tool in tools.tools:
                    method = tool.name.removeprefix("telyx_")
                    self.assertEqual(tool.output_schema, {"type": "object", "additionalProperties": True})
                    self.assertEqual(tool.description, PUBLIC_METHODS[method].description)
                    if method in models:
                        self.assertEqual(tool.input_schema, method_schema(PUBLIC_METHODS[method]))
                scope = {"network": "main", "account": "a", "target": "b"}
                for method in ("checkpoint", "diagnostics"):
                    result = await client.call_tool("telyx_" + method, scope)
                    self.assertFalse(result.is_error)
                    invoke.assert_awaited_with(state, method, scope)
                for method, args in (
                    ("story_read", {**scope,"story_id":71}),
                    ("story_send", {**scope,"operation_id":"story","kind":"photo","filename":"fixture.jpg",
                     "content_base64":"YQ==","privacy_rules":[{"kind":"allow_contacts"}]}),
                    ("story_edit", {**scope,"operation_id":"story-edit","story_id":71,"caption":""}),
                    ("story_mark_read", {**scope,"operation_id":"story-mark-read","max_story_id":71}),
                    ("invoice_form_read", {**scope,"message_id":71}),
                    ("paid_message_revenue_read", {**scope,"thread_peer_id":101}),
                    ("account_star_gifts_inventory", {"network":"main","account":"a","offset":"next","limit":25}),
                    ("bot_actor_stars_balance", scope),
                    ("bot_actor_stars_transactions", {**scope,"offset":10,"limit":3}),
                    ("bot_actor_paid_media_purchase_read", {**scope,"update_key":"a"*64,"transaction_ref":"b"*64}),
                    ("bot_actor_paid_media_send", {**scope,"operation_id":"paid","chat_id":101,
                        "star_count":3,"media":[{"type":"photo","source":{"file_id":"fixture"}}]}),
                    ("bot_actor_stars_invoice_send", {**scope,"operation_id":"invoice","chat_id":101,
                     "title":"Fixture","description":"Synthetic order","invoice_payload":"order",
                     "price_label":"Fixture","amount":3}),
                    ("bot_actor_pre_checkout_answer", {**scope,"operation_id":"checkout",
                     "update_key":"a"*64,"sender_id":101,"currency":"XTR","total_amount":3,
                     "invoice_payload_sha256":"b"*64,"ok":False,"error_message":"Fixture rejection"}),
                ):
                    result = await client.call_tool("telyx_"+method,args)
                    self.assertFalse(result.is_error)
                    invoke.assert_awaited_with(state,method,args)
                appearance = {**scope, "operation_id": "appearance", "action": "set",
                              "wallpaper": {"id": 0}, "settings": {"background_color": 0x123456}}
                result = await client.call_tool("telyx_dialog_wallpaper_set", appearance)
                self.assertFalse(result.is_error)
                invoke.assert_awaited_with(state, "dialog_wallpaper_set", appearance)
                # Optional patch presence and definitive non-submission survive
                # the MCP boundary unchanged; no coercion into a provider denial.
                appearance["settings"] = {"background_color": 0, "second_background_color": None}
                preparation_failure = {"ok": False, "operation_id": "appearance", "outcome": "not_submitted",
                    "error": {"kind": "appearance_request_unrepresentable",
                              "stage": "operation_prepare", "effect_dispatched": False}}
                invoke.return_value = preparation_failure
                result = await client.call_tool("telyx_dialog_wallpaper_set", appearance)
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content, preparation_failure)
                invoke.assert_awaited_with(state, "dialog_wallpaper_set", appearance)
                invoke.return_value = {"ok": True, "result": "synthetic"}
                wait = {**scope, "after": 5, "match": {"kind": "message",
                        "buttons": [[{"text": "Confirm"}]], "reply_to": None},
                        "timeout_seconds": 2}
                result = await client.call_tool("telyx_wait_event", wait)
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content, {"ok": True, "result": "synthetic"})
                invoke.assert_awaited_with(state, "wait_event", wait)
                args = {"network": "main", "account": "a", "target": "b",
                        "operation_id": "abc", "text": "synthetic"}
                result = await client.call_tool("telyx_send", args)
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content, {"ok": True, "result": "synthetic"})
                invoke.assert_awaited_with(state, "send", args)
                media = {"network": "main", "account": "a", "target": "b",
                         "operation_id": "media", "filename": "fixture.bin",
                         "content_base64": "eA==", "force_document": True}
                result = await client.call_tool("telyx_send_media", media)
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content, {"ok": True, "result": "synthetic"})
                invoke.assert_awaited_with(state, "send_media", media)
                download = {**scope, "message_id": 1, "include_content": False}
                result = await client.call_tool("telyx_download_media", download)
                self.assertFalse(result.is_error)
                invoke.assert_awaited_with(state, "download_media", download)
                account = {"network": "main", "account": "a"}
                result = await client.call_tool("telyx_account_identity", account)
                self.assertFalse(result.is_error)
                invoke.assert_awaited_with(state, "account_identity", account)
                lifecycle = {"network": "main", "account": "a", "target": "b",
                             "operation_id": "configure", "setting": "commands",
                             "value": [{"command": "start", "description": "Start"}]}
                result = await client.call_tool("telyx_bot_configure", lifecycle)
                self.assertFalse(result.is_error)
                invoke.assert_awaited_with(state, "bot_configure", lifecycle)
                plan = {"run_id": "example", "steps": [{"id": "check", "action": "assert",
                            "scope": None, "args": {"actual": 1, "equals": 1}}]}
                result = await client.call_tool("telyx_scenario_run", plan)
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content, {"ok": True, "result": "synthetic"})
                invoke.assert_awaited_with(state, "scenario_run", plan)
                result = await client.call_tool("telyx_scenario_status", {"run_id": "example"})
                self.assertFalse(result.is_error)
                invoke.assert_awaited_with(state, "scenario_status", {"run_id": "example"})

    async def seed_historical_lifecycle(self, core):
        """Reproduce pre-fix validated payload shapes, not new provider effects."""
        await core.sessions["alice"].identity("probe")
        scope = encode(["main", "alice", "probe"])
        cases = []
        methods = {
            "bot_create": {"username": "synthetic_bot", "name": "Synthetic"},
            "bot_configure": {"setting": "commands", "value": [
                {"command": "start", "description": "Start"}]},
            "bot_rotate": {},
            "bot_delete": {},
        }
        for method, args in methods.items():
            for historical_default in (30, 30.0):
                for outcome in ("confirmed", "outcome_unknown"):
                    op = f"{method}-{type(historical_default).__name__}-{outcome}"
                    payload = {**SCOPE, "operation_id": op, **args}
                    req = REQUESTS[method].model_validate(payload)
                    self.assertIs(type(req.timeout_seconds), float)
                    # Old Core used an integer default when omitted; old MCP
                    # supplied the default explicitly, yielding a float.
                    historical = {**req.model_dump(), "timeout_seconds": historical_default}
                    fingerprint = digest([method, historical])
                    created, _ = core.journal.begin(
                        op, scope, fingerprint,
                        lifecycle_intent(method, req, core.accounts["alice"].targets["probe"]),
                        account_only=method == "bot_create")
                    self.assertTrue(created)
                    core.journal.progress(op, "synthetic_historical_progress")
                    value = {"ok": outcome == "confirmed", "operation_id": op, "outcome": outcome}
                    if value["ok"]:
                        value["result"] = {"synthetic": True}
                    else:
                        value["error"] = {"kind": "interrupted_operation"}
                    core.journal.finish(op, value)
                    cases.append((method, payload, core.journal.lookup(op, scope, fingerprint)))
        return cases

    async def test_strict_validation_and_safe_diagnostics_across_transports(self):
        # Real CLI and SDK transports, isolated synthetic provider and journal.
        marker = "SYNTHETIC_REJECTED"
        wait = {**SCOPE, "after": 0, "match": {"kind": "message"}, "timeout_seconds": 1}
        mutation = {**SCOPE, "operation_id": "invalid-operation"}
        command = {**mutation, "setting": "commands"}
        media = {**mutation, "filename": "fixture.bin", "content_base64": "eA=="}
        cases = [
            ("wait_event", {**wait, "after": marker}),
            ("wait_event", {**wait, "after": "1"}),
            ("wait_event", {**wait, "timeout_seconds": True}),
            ("wait_event", {**wait, marker: marker}),
            ("wait_event", {**wait, "match": {}}),
            ("checkpoint", {**SCOPE, "target": 123}),
            ("diagnostics", {**SCOPE, marker: marker}),
            ("history", {**SCOPE, "limit": "2"}),
            ("send_media", {**media, "force_document": "true"}),
            ("send_media", {**media, "content_base64": marker}),
            ("download_media", {**SCOPE, "message_id": marker}),
            ("download_media", {**SCOPE, "message_id": 71, "include_content": marker}),
            ("download_media", {**SCOPE, "message_id": 71, "path": marker}),
            ("bot_configure", {**command, "value": [{"command": 42, "description": marker, marker: marker}]}),
            ("bot_configure", {**command, "value": "wrong-setting-type"}),
            ("scenario_run", {"run_id": "invalid", "steps": [
                {"id": "step", "action": "assert", "args": {"actual": 1, "equals": 1}, marker: marker}]}),
            ("scenario_run", {"run_id": "invalid-preflight", "steps": [
                {"id": "first", "action": "send", "scope": SCOPE, "args": {"text": "not sent"}},
                {"id": "second", "action": "wait_event", "scope": SCOPE,
                 "args": {"after": "1", "match": {"kind": "message"}, "timeout_seconds": 1}}]}),
        ]
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryFile(mode="w+") as logs:
            state = Path(directory)
            config(state)
            config_path = state / "config.json"
            data = json.loads(config_path.read_text())
            data["accounts"]["alice"]["targets"]["probe"]["token_file"] = "fixture.token"
            private_write(config_path, data)
            configure_hook(state)
            publish_evidence(state / "evidence.json", "challenge", {"state": "callback_accepted"})
            core = Core(state, adapter=FakeSession)
            try:
                replay_cases = await self.seed_historical_lifecycle(core)
                historical_rows = core.journal.db.execute(
                    "SELECT * FROM operations ORDER BY id").fetchall()
            finally:
                await core.close()
            # Reopen the durable state as the corrected Core would on upgrade.
            core = Core(state, adapter=FakeSession)
            core.lifecycle.prepare = AsyncMock(side_effect=AssertionError("unexpected lifecycle preflight"))
            download = {"message_id": 71, "media": {"kind": "document"}, "content_size": 1,
                        "content_sha256": "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881",
                        "content_base64": "eA=="}
            download_args = {**SCOPE, "message_id": 71}
            digest_only = {key: value for key, value in download.items() if key != "content_base64"}
            digest_args = {**download_args, "include_content": False}
            async def fake_download(target, message_id, include_content):
                self.assertEqual((target, message_id), ("probe", 71))
                return download if include_content else digest_only
            core.sessions["alice"].download_media = AsyncMock(side_effect=fake_download)
            listener = PrivateSocket(state / "api.sock")
            server = uvicorn.Server(uvicorn.Config(api_app(core), lifespan="off",
                                                   log_level="warning", access_log=False))
            api_task = asyncio.create_task(server.serve(sockets=[listener.sock]))
            http_mcp = None
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        self.assertFalse(api_task.done())
                        await asyncio.sleep(.02)
                async with httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=str(state / "api.sock")),
                    base_url="http://localhost", trust_env=False,
                ) as local:
                    expected = []
                    for method, payload in cases:
                        direct = await core.dispatch(method, payload)
                        self.assertEqual(direct["error"]["kind"], "invalid_request")
                        self.assertNotIn(marker, json.dumps(direct))
                        expected.append(direct)
                        response = await local.post("/v1/" + method, json=payload)
                        self.assertEqual(response.json(), direct)
                    # Exercise one cold invocation and every other invalid
                    # payload through the same real CLI code in one child.
                    method, payload = cases[0]
                    process = await asyncio.create_subprocess_exec(
                        sys.executable, "-m", "telyx.cli", "--state", directory, "call", method,
                        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=logs)
                    output, _ = await communicate_cli(process, json.dumps(payload).encode())
                    self.assertEqual(process.returncode, 1)
                    self.assertEqual(json.loads(output), expected[0])
                    results = await batched_cli_calls(directory, cases[1:], logs)
                    self.assertEqual(len(results), len(cases) - 1)
                    for index, result in enumerate(results, 1):
                        with self.subTest(method=cases[index][0], case=index):
                            self.assertEqual(result, [1, expected[index]])

                    cap_args = {"scope": SCOPE, "method": "wait_event", "include_schema": True, "provider_types": "entities"}
                    capabilities = await core.dispatch("capabilities", cap_args)
                    self.assertTrue(capabilities["ok"], capabilities)
                    discovered = capabilities["result"]
                    self.assertEqual(discovered["basis"], "local_contract_not_provider_verification")
                    self.assertTrue(discovered["configured_token_reference"])
                    self.assertRegex(discovered["runtime"]["source_sha256"], r"^[a-f0-9]{64}$")
                    self.assertIn("predicate", discovered["actions"][0]["input_schema"]["properties"])
                    self.assertEqual(discovered["scenario_actions"], ["wait_event"])
                    full = (await core.dispatch("capabilities", {}))["result"]
                    self.assertIn("delete_message", full["scenario_actions"])
                    self.assertIn("send_album", full["scenario_actions"])
                    self.assertIn("fixture", full["scenario_actions"])
                    search_args = {"scope": SCOPE, "query": "bot create"}
                    search_result = await core.dispatch("capabilities", search_args)
                    self.assertTrue(search_result["ok"], search_result)
                    self.assertEqual(search_result["result"]["actions"][0]["method"], "bot_create")
                    self.assertNotIn("input_schema", search_result["result"]["actions"][0])
                    self.assertEqual((await local.post("/v1/capabilities", json=search_args)).json(),
                                     search_result)
                    self.assertTrue(discovered["provider_schema"]["types"])
                    self.assertEqual((await local.post("/v1/capabilities", json=cap_args)).json(), capabilities)
                    typed_plan = {"run_id": "typed-assertion", "steps": [
                        {"id": "check", "action": "assert",
                         "args": {"actual": {"items": [1, True, None]},
                                  "predicate": {"op": "all", "conditions": [
                                      {"op": "type", "path": ["items", 1], "value": "boolean"},
                                      {"op": "equals", "path": ["items", 2], "value": None},
                                      {"op": "not", "condition": {"op": "exists", "path": ["missing"]}}
                                  ]}}}]}
                    typed_result = (await local.post("/v1/scenario_run", json=typed_plan)).json()
                    self.assertTrue(typed_result["ok"], typed_result)
                    setting_args = {"method": "bot_configure", "include_schema": True}
                    setting_result = await core.dispatch("capabilities", setting_args)
                    self.assertIn("webhook", setting_result["result"]["bot_settings"])
                    self.assertEqual((await local.post("/v1/capabilities", json=setting_args)).json(), setting_result)
                    list_args = {"status": "passed", "limit": 20}
                    list_result = await core.dispatch("scenario_list", list_args)
                    self.assertIn("typed-assertion", [row["run_id"] for row in list_result["result"]["runs"]])
                    self.assertEqual((await local.post("/v1/scenario_list", json=list_args)).json(), list_result)
                    discovery_cases = []
                    for payload, selected in (
                        ({"query": "list uncertain operations"}, "operation_list"),
                        ({"query": "send file to bot"}, "send_media"),
                        ({"query": "read latest message buttons"}, "history"),
                        ({"query": "click message button"}, "click"),
                        ({"query": "read forum topic messages"}, "history"),
                        ({"query": "mark topic history read"}, "topic_read_history"),
                        ({"query": "verify peer identity"}, "identity"),
                        ({"query": "verify bot API actor"}, "bot_actor_identity"),
                        ({"query": "read and mark topic history read"}, "topic_read_history"),
                        ({"method": "capabilities"}, "capabilities"),
                    ):
                        direct = await core.dispatch("capabilities", payload)
                        self.assertTrue(direct["ok"], direct)
                        self.assertEqual(direct["result"]["actions"][0]["method"], selected)
                        if selected in {"identity", "bot_actor_identity", "history"}:
                            self.assertTrue(all(a["effect"] == "read"
                                                for a in direct["result"]["actions"]))
                        if selected == "topic_read_history":
                            self.assertEqual(direct["result"]["actions"][0]["effect"],
                                             "membership_mutation")
                        self.assertEqual(direct["result"]["replay"], full["replay"])
                        self.assertNotIn("input_schema", direct["result"]["actions"][0])
                        self.assertEqual((await local.post("/v1/capabilities", json=payload)).json(), direct)
                        discovery_cases.append(("capabilities", payload, direct))
                    self.assertEqual(len(discovery_cases[-1][2]["result"]["actions"]), 1)
                    reads = [("capabilities", search_args, search_result),
                             *discovery_cases,
                             ("scenario_list", list_args, list_result),
                             ("capabilities", cap_args, capabilities),
                             ("scenario_run", typed_plan, typed_result)]
                    process = await asyncio.create_subprocess_exec(
                        sys.executable, "-m", "telyx.cli", "--state", directory, "call", "capabilities",
                        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=logs)
                    output, _ = await communicate_cli(process, json.dumps(setting_args).encode())
                    self.assertEqual(process.returncode, 0)
                    self.assertEqual(json.loads(output), setting_result)
                    results = await batched_cli_calls(directory,
                        [(method, payload) for method, payload, _ in reads], logs)
                    self.assertEqual(len(results), len(reads))
                    for index, result in enumerate(results):
                        with self.subTest(method=reads[index][0], case=index):
                            self.assertEqual(result, [0, reads[index][2]])

                    matrix = {"steps": [
                        {"id": "value", "action": "fixture", "args": {"value": 1}},
                        {"id": "check", "action": "assert",
                         "args": {"actual": {"$ref": "value", "path": ["result"]}, "equals": 1}}],
                        "cases": [{"run_id": "matrix-pass"},
                                  {"run_id": "matrix-fail", "fixtures": {"value": 2}}],
                        "parallel": True}
                    matrix_result = (await local.post("/v1/scenario_matrix_run", json=matrix)).json()
                    self.assertFalse(matrix_result["ok"])
                    self.assertEqual([row["status"] for row in matrix_result["result"]["cases"]],
                                     ["passed", "failed"])
                    self.assertEqual(await request(state, "scenario_matrix_run", matrix), matrix_result)
                    self.assertEqual(await batched_cli_calls(directory, [("scenario_matrix_run", matrix)], logs),
                                     [[1, matrix_result]])

                    summary_view = {"mode": "summary"}
                    selected_view = {"mode": "selected", "step_ids": ["check", "not-recorded"]}
                    projected_cases = []
                    for method, payload in (
                        ("scenario_run", {**typed_plan, "result_view": summary_view}),
                        ("scenario_status", {"run_id": typed_plan["run_id"], "result_view": selected_view}),
                        ("scenario_matrix_run", {**matrix, "result_view": summary_view}),
                        ("scenario_matrix_run", {**matrix, "result_view": selected_view}),
                    ):
                        direct = await core.dispatch(method, payload)
                        self.assertNotIn("steps", direct)
                        self.assertEqual((await local.post("/v1/" + method, json=payload)).json(), direct)
                        self.assertEqual(await request(state, method, payload), direct)
                        projected_cases.append((method, payload, direct))
                    self.assertEqual(projected_cases[0][2]["step_counts"]["passed"], 1)
                    self.assertEqual(projected_cases[1][2]["selected_steps"][0]["record"], typed_result["steps"][0])
                    self.assertEqual(projected_cases[1][2]["selected_steps"][1]["availability"], "not_recorded")
                    results = await batched_cli_calls(directory, [(m, p) for m, p, _ in projected_cases], logs)
                    self.assertEqual(results, [[0 if r["ok"] else 1, r] for _, _, r in projected_cases])

                    backend = backend_plan("backend-api", assertion())
                    backend_response = (await local.post("/v1/scenario_run", json=backend)).json()
                    self.assertTrue(backend_response["ok"], backend_response)
                    self.assertEqual((await local.post("/v1/scenario_status", json={"run_id": "backend-api"})).json(),
                                     backend_response)
                    for payload in (backend, backend_plan("backend-cli", assertion())):
                        process = await asyncio.create_subprocess_exec(
                            sys.executable, "-m", "telyx.cli", "--state", directory, "call", "scenario_run",
                            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=logs)
                        output, _ = await communicate_cli(process, json.dumps(payload).encode())
                        self.assertEqual(process.returncode, 0)
                        result = json.loads(output)
                        self.assertTrue(result["ok"], result)
                        if payload == backend:
                            self.assertEqual(result, backend_response)

                    for args, expected_download in ((download_args, download), (digest_args, digest_only)):
                        response = await local.post("/v1/download_media", json=args)
                        self.assertEqual(response.json(), {"ok": True, "result": expected_download})
                        process = await asyncio.create_subprocess_exec(
                            sys.executable, "-m", "telyx.cli", "--state", directory, "call", "download_media",
                            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=logs)
                        output, _ = await communicate_cli(process, json.dumps(args).encode())
                        self.assertEqual(process.returncode, 0)
                        self.assertEqual(json.loads(output), response.json())

                    for method, payload, recorded in replay_cases:
                        for args in (payload, {**payload, "timeout_seconds": 30},
                                     {**payload, "timeout_seconds": 30.0}):
                            self.assertEqual(await core.dispatch(method, args), recorded)
                            response = await local.post("/v1/" + method, json=args)
                            self.assertEqual(response.json(), recorded)
                        changed = {**payload, "timeout_seconds": 31}
                        direct = await core.dispatch(method, changed)
                        self.assertEqual(direct["error"]["kind"], "operation_identity_conflict")
                        response = await local.post("/v1/" + method, json=changed)
                        self.assertEqual(response.json(), direct)
                        other = {**payload, "target": "other"}
                        self.assertEqual((await core.dispatch(method, other))["error"]["kind"],
                                         "operation_identity_conflict")
                        # One CLI replay per mutation, alternating old forms/outcomes.
                        if payload["operation_id"] in (
                            "bot_create-int-confirmed", "bot_configure-float-outcome_unknown",
                            "bot_rotate-float-confirmed", "bot_delete-int-outcome_unknown",
                        ):
                            process = await asyncio.create_subprocess_exec(
                                sys.executable, "-m", "telyx.cli", "--state", directory, "call", method,
                                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=logs)
                            output, _ = await communicate_cli(process, json.dumps(payload).encode())
                            self.assertEqual(process.returncode, 0 if recorded["ok"] else 1)
                            self.assertEqual(json.loads(output), recorded)
                    create = next(p for m, p, _ in replay_cases if m == "bot_create")
                    configure = next(p for m, p, _ in replay_cases if m == "bot_configure")
                    rotate = next(p for m, p, _ in replay_cases if m == "bot_rotate")
                    conflicts = [
                        ("bot_create", {**create, "name": "Different"}),
                        ("bot_configure", {**configure, "value": [
                            {"command": "start", "description": "Different"}]}),
                        ("bot_delete", rotate),
                    ]
                    for method, payload in conflicts:
                        result = await core.dispatch(method, payload)
                        self.assertEqual(result["error"]["kind"], "operation_identity_conflict")

                    async def check_mcp(session, transport):
                        for method, payload, expected_result in (
                            ("capabilities", setting_args, setting_result),
                            ("capabilities", search_args, search_result),
                            *discovery_cases,
                            ("scenario_list", list_args, await core.dispatch("scenario_list", list_args)),
                            ("capabilities", cap_args, capabilities),
                            ("scenario_run", typed_plan, typed_result),
                            ("scenario_matrix_run", matrix, matrix_result),
                            *projected_cases,
                        ):
                            result = await session.call_tool("telyx_" + method, payload)
                            self.assertFalse(result.is_error)
                            self.assertEqual(result.structured_content, expected_result)
                            self.assertEqual(json.loads(result.content[0].text), expected_result)
                        recorded = await session.call_tool("telyx_scenario_run", backend)
                        self.assertEqual(recorded.structured_content, backend_response)
                        fresh = await session.call_tool("telyx_scenario_run",
                            backend_plan("backend-" + transport, assertion()))
                        self.assertTrue(fresh.structured_content["ok"], fresh.structured_content)
                        self.assertEqual(fresh.structured_content["steps"][0]["response"],
                                         backend_response["steps"][0]["response"])
                        failed = await session.call_tool("telyx_scenario_run",
                            backend_plan("backend-fail-" + transport, assertion(equals="wrong")))
                        self.assertFalse(failed.structured_content["ok"])
                        self.assertEqual(failed.structured_content["steps"][0]["response"]["error"]["kind"],
                                         "assertion_failed")
                        tools = await session.list_tools()
                        self.assertEqual(len(tools.tools), len(PUBLIC_METHODS))
                        for (method, payload), direct in zip(cases, expected):
                            with self.subTest(transport="MCP", method=method):
                                result = await session.call_tool("telyx_" + method, payload)
                                self.assertFalse(result.is_error)
                                self.assertEqual(result.structured_content, direct)
                                self.assertEqual(json.loads(result.content[0].text), direct)
                                self.assertEqual(result.content[0].text,
                                                 json.dumps(direct, ensure_ascii=False, separators=(",", ":")))
                                self.assertNotIn(marker, result.model_dump_json())
                        for method, payload, recorded in replay_cases:
                            for args in (payload, {**payload, "timeout_seconds": 30},
                                         {**payload, "timeout_seconds": 30.0}):
                                result = await session.call_tool("telyx_" + method, args)
                                self.assertFalse(result.is_error)
                                self.assertEqual(result.structured_content, recorded)
                            result = await session.call_tool(
                                "telyx_" + method, {**payload, "timeout_seconds": 31})
                            self.assertEqual(result.structured_content["error"]["kind"],
                                             "operation_identity_conflict")
                        for method, payload in conflicts:
                            result = await session.call_tool("telyx_" + method, payload)
                            self.assertEqual(result.structured_content["error"]["kind"],
                                             "operation_identity_conflict")
                        for args, expected_download in ((download_args, download), (digest_args, digest_only)):
                            result = await session.call_tool("telyx_download_media", args)
                            self.assertFalse(result.is_error)
                            self.assertEqual(result.structured_content, {"ok": True, "result": expected_download})
                            self.assertEqual(json.loads(result.content[0].text), result.structured_content)
                        result = await session.call_tool("telyx_status", {})
                        self.assertTrue(result.structured_content["ok"])

                    # The SDK intentionally sanitizes the child environment.
                    # Test the same imported candidate in source-checkout and
                    # installed runs, not another distribution in this venv.
                    params = StdioServerParameters(command=sys.executable, args=[
                        "-m", "telyx.cli", "--state", directory, "mcp"],
                        env={"PYTHONPATH":str(Path(telyx.__file__).resolve().parent.parent)})
                    async with stdio_client(params, errlog=logs) as (reader, writer):
                        async with ClientSession(reader, writer, read_timeout_seconds=10) as session:
                            await session.initialize()
                            await check_mcp(session, "stdio")

                    http_mcp = await asyncio.create_subprocess_exec(
                        sys.executable, "-m", "telyx.cli", "--state", directory, "mcp",
                        "--transport", "streamable-http", stdout=logs, stderr=logs)
                    async with httpx.AsyncClient(
                        transport=httpx.AsyncHTTPTransport(uds=str(state / "mcp.sock")),
                        trust_env=False, timeout=10,
                    ) as http:
                        async with asyncio.timeout(10):
                            while True:
                                self.assertIsNone(http_mcp.returncode)
                                try:
                                    await http.get("http://localhost/")
                                    break
                                except (httpx.HTTPError, OSError):
                                    await asyncio.sleep(.02)
                        async with streamable_http_client("http://localhost:8765/mcp", http_client=http) as streams:
                            async with ClientSession(streams[0], streams[1], read_timeout_seconds=10) as session:
                                await session.initialize()
                                await check_mcp(session, "http")
                                # Valid input, defaults and nested JSON survive the same route.
                                result = await session.call_tool("telyx_history", SCOPE)
                                self.assertEqual(result.structured_content["result"][0]["limit"], 20)
                                result = await session.call_tool("telyx_checkpoint", SCOPE)
                                self.assertTrue(result.structured_content["ok"])
                                valid = {"run_id": "assertion", "steps": [
                                    {"id": "check", "action": "assert",
                                     "args": {"actual": {"items": [1, True, None]},
                                              "equals": {"items": [1, True, None]}}}]}
                                result = await session.call_tool("telyx_scenario_run", valid)
                                self.assertTrue(result.structured_content["ok"])
                                replay = await session.call_tool("telyx_scenario_run", valid)
                                self.assertEqual(replay.structured_content, result.structured_content)

                    for session in core.sessions.values():
                        self.assertEqual(session.sent, [])
                    self.assertEqual(core.sessions["alice"].identity_calls, 2)
                    self.assertEqual(core.sessions["bob"].identity_calls, 0)
                    core.lifecycle.prepare.assert_not_awaited()
                    self.assertEqual(core.journal.db.execute(
                        "SELECT * FROM operations ORDER BY id").fetchall(), historical_rows)
                    # An equivalent fingerprint is never an identity bypass.
                    core.journal.invalidate(binding_scope("main", "alice", "user"))
                    for method, payload, _ in replay_cases:
                        result = await core.dispatch(method, payload)
                        self.assertEqual(result["error"]["kind"], "identity_verification_required")
                    core.lifecycle.prepare.assert_not_awaited()
                    self.assertEqual((await core.dispatch("download_media", download_args))["error"]["kind"],
                                     "identity_verification_required")
                    self.assertEqual(core.journal.db.execute(
                        "SELECT * FROM operations ORDER BY id").fetchall(), historical_rows)
                    self.assertEqual(core.journal.db.execute("SELECT COUNT(*) FROM scenario_runs").fetchone()[0], 10)
            finally:
                try:
                    if http_mcp is not None and http_mcp.returncode is None:
                        try:
                            http_mcp.terminate()
                            await asyncio.wait_for(http_mcp.wait(), 10)
                        finally:
                            if http_mcp.returncode is None:
                                http_mcp.kill()
                                await http_mcp.wait()
                finally:
                    server.should_exit = True
                    try:
                        await asyncio.wait_for(api_task, 10)
                    finally:
                        listener.close()
                        await core.close()
            logs.seek(0)
            self.assertNotIn(marker, logs.read())

    async def test_sigterm_releases_private_service_sockets(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            config = state / "config.json"
            config.write_text('{"accounts":{}}')
            config.chmod(0o600)
            for command, socket_name in ((["serve"], "api.sock"),
                                         (["mcp", "--transport", "streamable-http"], "mcp.sock")):
                process = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "telyx.cli", "--state", directory, *command,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                socket_path = state / socket_name
                try:
                    async with asyncio.timeout(10):
                        while True:
                            self.assertIsNone(process.returncode)
                            try:
                                async with httpx.AsyncClient(
                                        transport=httpx.AsyncHTTPTransport(uds=str(socket_path)),
                                        timeout=1, trust_env=False) as client:
                                    await client.get("http://localhost/")
                                break
                            except (httpx.HTTPError, OSError):
                                await asyncio.sleep(.05)
                    process.terminate()
                    await asyncio.wait_for(process.wait(), 10)
                    self.assertEqual(process.returncode, 0)
                    self.assertFalse(socket_path.exists())
                    if command == ["serve"]:
                        self.assertFalse((state / "operator.sock").exists())
                        self.assertFalse((state / "webhook.sock").exists())
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()

    async def test_socket_lifecycle_and_live_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local.sock"
            listener = PrivateSocket(path)
            try:
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                with self.assertRaisesRegex(TelyxError, "socket_already_active"):
                    PrivateSocket(path)
            finally:
                listener.close()
            self.assertFalse(path.exists())

    async def test_socket_regular_file_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local.sock"
            path.write_text("unrelated")
            with self.assertRaisesRegex(TelyxError, "socket_path_conflict"):
                PrivateSocket(path)
            self.assertEqual(path.read_text(), "unrelated")


if __name__ == "__main__":
    unittest.main()
