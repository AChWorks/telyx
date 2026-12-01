import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx2 as httpx
from mcp.client import Client

from telyx.local_api import PrivateSocket, api_app, request
from telyx.mcp_adapter import make_mcp
from telyx.config import TelyxError


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_api_forwarding(self):
        core = AsyncMock()
        core.dispatch.return_value = {"ok": True, "result": [1]}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_app(core)),
                                     base_url="http://local") as client:
            response = await client.post("/v1/history", json={"account": "a"})
            self.assertEqual(response.json(), {"ok": True, "result": [1]})
            core.dispatch.assert_awaited_with("history", {"account": "a"})
            media = {"network": "main", "account": "a", "target": "b",
                     "operation_id": "media", "filename": "fixture.bin",
                     "content_base64": "eA==", "force_document": True}
            response = await client.post("/v1/send_media", json=media)
            self.assertEqual(response.json(), {"ok": True, "result": [1]})
            core.dispatch.assert_awaited_with("send_media", media)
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

    async def test_mcp_native_sdk_tools_and_arguments(self):
        with patch("telyx.mcp_adapter.request", new_callable=AsyncMock) as invoke:
            invoke.return_value = {"ok": True, "result": "synthetic"}
            state = Path("/unused-private-test")
            async with Client(make_mcp(state)) as client:
                tools = await client.list_tools()
                self.assertEqual({tool.name for tool in tools.tools},
                                 {"telyx_status", "telyx_identity", "telyx_history",
                                  "telyx_events", "telyx_operation", "telyx_send", "telyx_send_media", "telyx_click",
                                  "telyx_scenario_run", "telyx_scenario_status",
                                  "telyx_checkpoint", "telyx_wait_event", "telyx_diagnostics",
                                  "telyx_account_identity", "telyx_bot_inspect", "telyx_bot_create",
                                  "telyx_bot_configure", "telyx_bot_rotate", "telyx_bot_delete"})
                scope = {"network": "main", "account": "a", "target": "b"}
                for method in ("checkpoint", "diagnostics"):
                    result = await client.call_tool("telyx_" + method, scope)
                    self.assertFalse(result.is_error)
                    invoke.assert_awaited_with(state, method, scope)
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
                invoke.assert_awaited_with(state, "send_media", {**media, "caption": ""})
                account = {"network": "main", "account": "a"}
                result = await client.call_tool("telyx_account_identity", account)
                self.assertFalse(result.is_error)
                invoke.assert_awaited_with(state, "account_identity", account)
                lifecycle = {"network": "main", "account": "a", "target": "b",
                             "operation_id": "configure", "setting": "commands",
                             "value": [{"command": "start", "description": "Start"}]}
                result = await client.call_tool("telyx_bot_configure", lifecycle)
                self.assertFalse(result.is_error)
                invoke.assert_awaited_with(state, "bot_configure",
                                           {**lifecycle, "language_code": None, "timeout_seconds": 30})
                plan = {"run_id": "example", "steps": [{"id": "check", "action": "assert",
                            "scope": None, "args": {"actual": 1, "equals": 1}}]}
                result = await client.call_tool("telyx_scenario_run", plan)
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content, {"ok": True, "result": "synthetic"})
                invoke.assert_awaited_with(state, "scenario_run", plan)
                result = await client.call_tool("telyx_scenario_status", {"run_id": "example"})
                self.assertFalse(result.is_error)
                invoke.assert_awaited_with(state, "scenario_status", {"run_id": "example"})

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
