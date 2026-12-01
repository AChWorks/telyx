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
            for method in ("bot_create", "bot_configure", "bot_rotate", "bot_delete"):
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
                                  "telyx_events", "telyx_operation", "telyx_send", "telyx_click",
                                  "telyx_scenario_run", "telyx_scenario_status",
                                  "telyx_account_identity", "telyx_bot_inspect", "telyx_bot_create",
                                  "telyx_bot_configure", "telyx_bot_rotate", "telyx_bot_delete"})
                args = {"network": "main", "account": "a", "target": "b",
                        "operation_id": "abc", "text": "synthetic"}
                result = await client.call_tool("telyx_send", args)
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content, {"ok": True, "result": "synthetic"})
                invoke.assert_awaited_with(state, "send", args)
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
