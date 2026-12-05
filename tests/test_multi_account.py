# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Offline qualification at the native SDK boundary, using real local MCP HTTP."""
import asyncio
import errno
from contextlib import AsyncExitStack
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import httpx2 as httpx
import uvicorn
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from telethon import errors, functions, types
from telethon.sessions import MemorySession

from telyx.core import Core
from telyx.config import TelyxError
from telyx.native_client import MainClient, TestClient, native_client
from telyx.models import REQUESTS
from telyx.local_api import PrivateSocket, api_app
from fixture_core import config, private_write


ALICE = {"network": "main", "account": "alice", "target": "probe"}
BOB = {**ALICE, "account": "bob"}
TEST = {**ALICE, "network": "test", "account": "test-user"}


def native_message(bot, *, outgoing=False, text="ready", message_id=12):
    message = MagicMock(spec=types.Message)
    message.id, message.chat_id = message_id, bot.id
    message.peer_id = types.PeerUser(bot.id)
    message.sender_id, message.out = (None if outgoing else bot.id), outgoing
    message.raw_text, message.reply_to_msg_id = text, None
    message.date = message.edit_date = message.media = None
    message.reply_markup = None if outgoing else types.ReplyInlineMarkup(rows=[
        types.KeyboardInlineButtonRow(buttons=[
            types.KeyboardInlineButton(text="Confirm", type=types.InlineButtonTypeCallback(data=b"yes"))
        ])
    ])
    return message


class ProviderClient:
    """Only the native provider boundary is substituted; no Telegram credentials or sockets."""
    def __init__(self, user_id, network):
        self.user_id, self.test_mode = user_id, network == "test"
        self.connected = False
        self.bot = types.User(id=202, access_hash=1, bot=True, username="synthetic_bot")
        self.message = native_message(self.bot)
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.release.set()
        self.client = MagicMock()
        self.client.connect = AsyncMock(side_effect=self.connect)
        self.client.disconnect = AsyncMock(side_effect=self.disconnect)
        self.client.is_connected.side_effect = lambda: self.connected
        self.client.get_me = AsyncMock(side_effect=lambda: types.User(id=self.user_id, bot=False))
        self.client.get_entity = AsyncMock(return_value=self.bot)
        self.client.get_input_entity = AsyncMock(return_value=types.InputPeerUser(user_id=202, access_hash=1))
        self.client.get_messages = AsyncMock(side_effect=self.messages)
        self.client.catch_up = AsyncMock()
        self.client.send_message = AsyncMock(side_effect=self.send)
        self.client.side_effect = self.rpc
        # Native TelegramClient is an asynchronous callable (separate from its methods).
        self.requests = []

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def rpc(self, request):
        self.requests.append(request)
        if isinstance(request, functions.help.GetConfigRequest):
            return SimpleNamespace(test_mode=self.test_mode)
        if isinstance(request, functions.messages.GetBotCallbackAnswerRequest):
            return types.messages.BotCallbackAnswer(cache_time=0)
        raise AssertionError(type(request))

    async def messages(self, bot, **kwargs):
        assert bot is self.bot
        return self.message if "ids" in kwargs else [self.message]

    async def send(self, bot, text, **kwargs):
        assert bot is self.bot
        self.entered.set()
        await self.release.wait()
        return native_message(bot, outgoing=True, text=text, message_id=11)

    async def observe(self):
        handler = self.client.add_event_handler.call_args_list[0].args[0]
        await handler(SimpleNamespace(chat_id=self.bot.id, message=self.message))


class MultiAccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        accounts = data["accounts"]
        accounts["bob"]["network"] = "main"
        accounts["alice"]["user_id"] = 101
        accounts["bob"]["user_id"] = 102
        (self.state / "test.session").touch(mode=0o600)
        private_write(self.state / "test.json", {"api_id": 1, "api_hash": "synthetic"})
        accounts["test-user"] = {
            "network": "test", "api_file": "test.json", "session_file": "test.session",
            "user_id": 101, "targets": {
                "probe": {"username": "synthetic_bot", "bot_id": 202},
                "create": {"username": "new_bot", "token_file": "new.token"},
            }
        }
        private_write(path, data)
        self.providers = {"alice": ProviderClient(101, "main"),
                          "bob": ProviderClient(102, "main"),
                          "test": ProviderClient(101, "test")}
        def factory(network, session, *args, **kwargs):
            self.assertEqual(network, "test" if Path(session).stem == "test" else "main")
            self.assertEqual(Path(session).parent, self.state)
            self.assertEqual(kwargs["request_retries"], 0)
            return self.providers[Path(session).stem].client
        self.patch = patch("telyx.telegram.native_client", side_effect=factory)
        self.native = self.patch.start()
        self.addCleanup(self.patch.stop)
        self.core = Core(self.state)
        self.addCleanup(self.temp.cleanup)

    async def asyncTearDown(self):
        for provider in self.providers.values():
            provider.release.set()
        await self.core.close()

    async def test_native_identity_network_and_reconnect_isolation(self):
        identities = await asyncio.gather(*(self.core.dispatch("identity", s)
                                            for s in (ALICE, BOB, TEST)))
        self.assertEqual(identities, [{"ok": True, "result": {"user_id": uid, "bot_id": 202}}
                                      for uid in (101, 102, 101)])
        self.assertEqual(self.native.call_count, 3)
        for provider in self.providers.values():
            provider.client.connect.assert_awaited_once()
            provider.client.get_me.assert_awaited_once()
            self.assertEqual(provider.client.add_event_handler.call_count, 4)
        # Equal bot/chat/message numbers are deliberately used across all three
        # accounts. The actual native projection must still distinguish them.
        history = await asyncio.gather(*(self.core.dispatch("history", s)
                                         for s in (ALICE, BOB, TEST)))
        keys = [h["result"][0]["buttons"][0][0]["callback_key"] for h in history]
        self.assertEqual(len(set(keys)), 3)
        for scope, provider in zip((ALICE, BOB, TEST), self.providers.values()):
            await provider.observe()
            events = (await self.core.dispatch("events", scope))["result"]
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["identity"], {**scope, "user_id": provider.user_id, "bot_id": 202})
        # A failed reconnect cannot authorize a different account or network.
        test = self.providers["test"]
        test.connected = False
        test.test_mode = False
        bad = await self.core.dispatch("identity", TEST)
        self.assertEqual(bad["error"]["kind"], "network_mismatch")
        self.assertEqual(test.client.get_me.await_count, 1)
        test.client.disconnect.assert_awaited_once()
        self.assertEqual((await self.core.dispatch("events", TEST))["error"]["kind"],
                         "identity_verification_required")
        self.assertTrue((await self.core.dispatch("events", ALICE))["ok"])
        self.assertTrue((await self.core.dispatch("events", BOB))["ok"])
        self.assertEqual(self.native.call_count, 3)  # no implicit network fallback
        test.test_mode = True
        self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])
        self.assertEqual((await self.core.dispatch("events", TEST))["result"][0]["identity"]["network"], "test")

    async def test_registered_raw_handler_keeps_account_and_network_streams_isolated(self):
        from telyx.config import AccountAccess
        for scope,provider in zip((ALICE,BOB,TEST),self.providers.values()):
            self.core.accounts[scope["account"]].ai_access=AccountAccess(mode="full_management")
            self.assertTrue((await self.core.dispatch("identity",scope))["ok"])
            raw_handler,builder=provider.client.add_event_handler.call_args_list[-1].args
            self.assertEqual(type(builder).__name__,"Raw")
            # Same user ID on Main and Test is deliberately possible.
            await raw_handler(types.UpdateNewAuthorization(123,unconfirmed=True))
            await raw_handler(types.UpdateUserTyping(202,types.SendMessageTypingAction()))
        for scope,provider in zip((ALICE,BOB,TEST),self.providers.values()):
            actor_scope={k:v for k,v in scope.items() if k!="target"}
            own=(await self.core.dispatch("account_events",actor_scope))["result"]
            peer=(await self.core.dispatch("events",scope))["result"]
            self.assertEqual(len(own),1)
            self.assertEqual(len(peer),1)
            self.assertEqual(own[0]["kind"],"account_authorization_changed")
            self.assertEqual(peer[0]["kind"],"typing")
            self.assertEqual(own[0]["identity"],{**actor_scope,"target":None,"bot_id":None,"user_id":provider.user_id})
            self.assertEqual(peer[0]["identity"],{**scope,"bot_id":202,"user_id":provider.user_id})

    async def test_provider_boundary_rejection_and_lost_acknowledgement(self):
        # A narrow native-boundary fixture, not a simulated Telegram service.
        # Independent synthetic provider history records only applied effects.
        provider = self.providers["alice"]
        applied = []
        attempts = []

        async def send(bot, text, **kwargs):
            attempts.append(text)
            if text == "reject":
                raise errors.FloodWaitError(request=None, capture=3)
            applied.append(native_message(bot, outgoing=True, text=text, message_id=31))
            raise TimeoutError("synthetic acknowledgement lost after apply")

        provider.client.send_message.side_effect = send
        provider.client.get_messages.side_effect = lambda bot, **kw: list(applied)
        reject = {**ALICE, "operation_id": "reject-before-effect", "text": "reject"}
        lost = {**ALICE, "operation_id": "lost-after-effect", "text": "applied"}
        r1 = await self.core.dispatch("send", reject)
        self.assertEqual(r1["outcome"], "provider_rejected", r1)
        self.assertEqual(r1["error"]["retry_after"], 3)
        self.assertEqual(applied, [])
        r2 = await self.core.dispatch("send", lost)
        self.assertEqual(r2["outcome"], "outcome_unknown", r2)
        self.assertEqual(len(applied), 1)
        history = await self.core.dispatch("history", ALICE)
        self.assertTrue(history["ok"], history)
        self.assertEqual([(m["message_id"], m["text"]) for m in history["result"]],
                         [(31, "applied")])
        self.assertEqual(await self.core.dispatch("send", reject), r1)
        self.assertEqual(await self.core.dispatch("send", lost), r2)
        await self.core.close()
        self.core = Core(self.state)
        self.assertEqual(await self.core.dispatch("send", lost), r2)
        self.assertEqual(attempts, ["reject", "applied"])
        self.assertEqual(len(applied), 1)

    async def test_native_verification_rejections_invalidate_only_affected_binding(self):
        provider = self.providers["test"]
        self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])
        await provider.observe()
        events = await self.core.dispatch("events", TEST)
        other = {**TEST, "target": "create"}
        with patch.object(provider.client, "get_entity", AsyncMock(
                return_value=types.User(id=203, bot=True, username="new_bot"))):
            self.assertTrue((await self.core.dispatch("identity", other))["ok"])

        # Disconnection and an unavailable transport are not identity rejection.
        provider.connected = False
        self.assertEqual(await self.core.dispatch("events", TEST), events)
        with patch.object(provider.client, "connect", AsyncMock(side_effect=OSError("synthetic"))):
            self.assertEqual((await self.core.dispatch("identity", TEST))["error"]["kind"],
                             "request_unavailable")
        self.assertEqual(await self.core.dispatch("events", TEST), events)
        self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])

        # These provider-level rejections are recorded before returning from
        # the verification boundary, not inferred from the enclosing caller.
        for kind, entity in (
            ("bot_identity_required", types.User(id=202, bot=False)),
            ("bot_username_mismatch", types.User(id=202, bot=True, username="different_bot")),
            ("bot_identity_mismatch", types.User(id=999, bot=True, username="synthetic_bot")),
        ):
            with self.subTest(kind=kind):
                provider.connected = False
                with patch.object(provider.client, "get_entity", AsyncMock(return_value=entity)):
                    self.assertEqual((await self.core.dispatch("identity", TEST))["error"]["kind"], kind)
                self.assertEqual((await self.core.dispatch("events", TEST))["error"]["kind"],
                                 "identity_verification_required")
                self.assertTrue((await self.core.dispatch("events", other))["ok"])
                self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])
                self.assertEqual(await self.core.dispatch("events", TEST), events)

        for kind, me in (
            ("authorized_user_required", None),
            ("user_identity_mismatch", types.User(id=999, bot=False)),
        ):
            with self.subTest(kind=kind):
                provider.connected = False
                with patch.object(provider.client, "get_me", AsyncMock(return_value=me)):
                    self.assertEqual((await self.core.dispatch("identity", TEST))["error"]["kind"], kind)
                for scope in (TEST, other):
                    self.assertEqual((await self.core.dispatch("events", scope))["error"]["kind"],
                                     "identity_verification_required")
                self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])
                self.assertEqual(await self.core.dispatch("events", TEST), events)
                self.assertTrue((await self.core.dispatch("events", other))["ok"])

    async def test_reconnect_verification_failure_preserves_identity_and_cleanup(self):
        test = self.providers["test"]
        self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])
        await test.observe()
        test.connected = False
        test.test_mode = False
        # Native disconnect may fail after a rejected reconnect. The original
        # identity rejection must survive and the unverified client must not
        # be replaced until its cleanup succeeds.
        test.client.disconnect.side_effect = OSError(errno.EIO, "synthetic cleanup failure")
        try:
            bad = await self.core.dispatch("identity", TEST)
            self.assertEqual(bad["error"]["kind"], "network_mismatch")
            cleanup = bad["error"]["cleanup_error"]
            self.assertEqual(cleanup["kind"], "session_close_failed")
            self.assertEqual(cleanup["error_type"], "OSError")
            self.assertEqual(cleanup["errno_name"], "EIO")
            self.assertNotIn("synthetic cleanup failure", json.dumps(cleanup))
            self.assertEqual((await self.core.dispatch("events", TEST))["error"]["kind"],
                             "identity_verification_required")
            status = self.core.sessions[TEST["account"]].local_status("probe")
            self.assertFalse(status["transport_connected"])
            self.assertFalse(status["account_cached"])
            self.assertFalse(status["target_cached"])
            self.assertEqual(self.native.call_count, 1)
            second = await self.core.dispatch("identity", TEST)
            self.assertEqual(second["error"]["kind"], "session_close_failed")
            self.assertEqual(self.native.call_count, 1)
        finally:
            test.client.disconnect.side_effect = test.disconnect
        test.test_mode = True
        self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])
        self.assertEqual(self.native.call_count, 2)
        self.assertEqual(len((await self.core.dispatch("events", TEST))["result"]), 1)

    async def test_cancelled_reconnect_retains_inflight_disconnect(self):
        provider = self.providers["test"]
        self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])
        self.assertTrue((await self.core.dispatch("identity", ALICE))["ok"])
        await provider.observe()
        sent = {**TEST, "operation_id": "prior-send", "text": "fixture"}
        original = await self.core.dispatch("send", sent)
        self.assertTrue(original["ok"])
        plan = {"run_id": "prior-run", "steps": [
            {"id": "verify", "action": "identity", "scope": TEST}]}
        scenario = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(scenario["ok"])
        provider.connected = False
        provider.test_mode = False
        entered, release = asyncio.Event(), asyncio.Event()

        async def disconnect():
            entered.set()
            await release.wait()
            await provider.disconnect()

        with patch.object(provider.client, "disconnect", AsyncMock(side_effect=disconnect)):
            first = asyncio.create_task(self.core.dispatch("identity", TEST))
            second = None
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertFalse(first.done())
                # A rejected identity is authoritative before the cleanup
                # await returns, across all historical reconciliation paths.
                for method, payload in (
                    ("events", TEST),
                    ("operation", {**TEST, "operation_id": sent["operation_id"]}),
                    ("send", sent),
                    ("scenario_status", {"run_id": plan["run_id"]}),
                    ("scenario_run", plan),
                ):
                    result = await self.core.dispatch(method, payload)
                    self.assertEqual(result["error"]["kind"],
                                     "identity_verification_required", method)
                self.assertTrue((await self.core.dispatch("events", ALICE))["ok"])
                first.cancel()
                failed = await asyncio.wait_for(first, 2)
                self.assertEqual(failed["error"]["kind"], "network_mismatch")
                self.assertEqual(failed["error"]["cleanup_error"]["kind"], "session_cleanup_interrupted")
                self.assertEqual((await self.core.dispatch("events", TEST))["error"]["kind"],
                                 "identity_verification_required")
                provider.test_mode = True
                second = asyncio.create_task(self.core.dispatch("identity", TEST))
                await asyncio.sleep(0)
                self.assertFalse(second.done())
                self.assertEqual(self.native.call_count, 2)
                self.assertEqual(provider.client.disconnect.await_count, 1)
                release.set()
                self.assertTrue((await asyncio.wait_for(second, 2))["ok"])
                self.assertEqual(self.native.call_count, 3)
                self.assertEqual(provider.client.disconnect.await_count, 1)
                self.assertEqual(await self.core.dispatch("send", sent), original)
                self.assertEqual(await self.core.dispatch("scenario_run", plan), scenario)
                provider.client.send_message.assert_awaited_once()
            finally:
                release.set()
                for task in (first, second):
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    async def test_lifecycle_reconnect_rejection_is_durable_after_reservation(self):
        provider = self.providers["test"]
        self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])
        await provider.observe()
        payload = {**TEST, "target": "create", "operation_id": "reserved-create",
                   "username": "new_bot", "name": "Fixture"}
        req = REQUESTS["bot_create"].model_validate(payload)
        session = self.core.sessions[TEST["account"]]
        reserved = asyncio.Event()
        begin = self.core.journal.begin

        def journal_begin(*args, **kwargs):
            result = begin(*args, **kwargs)
            reserved.set()
            return result

        task = None
        try:
            async with self.core.lifecycle.account_lock(req, session):
                with patch.object(self.core.journal, "begin", side_effect=journal_begin):
                    task = asyncio.create_task(self.core.dispatch("bot_create", payload))
                    await asyncio.wait_for(reserved.wait(), 2)
                    provider.connected = False
                    provider.test_mode = False
            result = await asyncio.wait_for(task, 2)
            self.assertEqual(result["outcome"], "outcome_unknown")
            self.assertEqual(result["operation_id"], payload["operation_id"])
            self.assertEqual(result["error"]["kind"], "network_mismatch")
            self.assertEqual((await self.core.dispatch("events", TEST))["error"]["kind"],
                             "identity_verification_required")
            provider.client.conversation.assert_not_called()
            self.assertFalse((self.state / "new.token").exists())
            await self.core.close()
            self.core = Core(self.state)
            self.assertEqual((await self.core.dispatch("events", TEST))["error"]["kind"],
                             "identity_verification_required")
            lookup = {**TEST, "target": "create", "operation_id": payload["operation_id"]}
            self.assertEqual((await self.core.dispatch("operation", lookup))["error"]["kind"],
                             "identity_verification_required")
            provider.test_mode = True
            self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])
            self.assertEqual(await self.core.dispatch("operation", lookup), result)
            self.assertEqual(await self.core.dispatch("bot_create", payload), result)
            provider.client.conversation.assert_not_called()
            self.assertEqual(len((await self.core.dispatch("events", TEST))["result"]), 1)
        finally:
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def assert_owner_held(self):
        with self.assertRaisesRegex(TelyxError, "session_owner_active"):
            Core(self.state)
        # A different registry cannot acquire the same actual session either.
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            data = json.loads((self.state / "config.json").read_text())
            entry = data["accounts"][TEST["account"]]
            for key in ("session_file", "api_file"):
                entry[key] = str(self.state / entry[key])
            private_write(state / "config.json", {"accounts": {"another": entry}})
            with self.assertRaisesRegex(TelyxError, "session_owner_active"):
                Core(state)

    async def test_failed_core_shutdown_retains_leases_until_cleanup(self):
        provider = self.providers["test"]
        alice = self.providers["alice"]
        self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])
        self.assertTrue((await self.core.dispatch("identity", ALICE))["ok"])
        await provider.observe()
        sent = {**TEST, "operation_id": "shutdown-prior", "text": "fixture"}
        original = await self.core.dispatch("send", sent)
        with patch.object(provider.client, "disconnect", AsyncMock(
                side_effect=OSError(errno.ENOSPC, "synthetic close failure"))):
            with self.assertRaisesRegex(TelyxError, "session_close_failed") as failure:
                await self.core.close()
            self.assertEqual(failure.exception.details["accounts"], [TEST["account"]])
            self.assertEqual(failure.exception.details["failures"][TEST["account"]]["errno_name"], "ENOSPC")
            self.assert_owner_held()
            alice.client.disconnect.assert_awaited_once()
        await asyncio.gather(self.core.close(), self.core.close())
        alice.client.disconnect.assert_awaited_once()
        provider.client.disconnect.assert_awaited_once()
        self.core = Core(self.state)
        # A transport/cleanup failure alone must not invalidate evidence.
        self.assertEqual(await self.core.dispatch("send", sent), original)
        self.assertEqual(len((await self.core.dispatch("events", TEST))["result"]), 1)
        provider.client.send_message.assert_awaited_once()

    async def test_shutdown_cancellation_retains_existing_retirement(self):
        provider = self.providers["test"]
        self.assertTrue((await self.core.dispatch("identity", TEST))["ok"])
        provider.connected = False
        provider.test_mode = False
        entered, release, closing = asyncio.Event(), asyncio.Event(), asyncio.Event()
        session = self.core.sessions[TEST["account"]]
        original_close = session.close

        async def disconnect():
            entered.set()
            await release.wait()
            await provider.disconnect()

        async def close():
            closing.set()
            await original_close()

        first = shutdown = None
        with patch.object(provider.client, "disconnect", AsyncMock(side_effect=disconnect)):
            try:
                first = asyncio.create_task(self.core.dispatch("identity", TEST))
                await asyncio.wait_for(entered.wait(), 2)
                first.cancel()
                await asyncio.wait_for(first, 2)
                with patch.object(session, "close", side_effect=close):
                    shutdown = asyncio.create_task(self.core.close())
                    await asyncio.wait_for(closing.wait(), 2)
                    shutdown.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await shutdown
                self.assert_owner_held()
                self.assertEqual(self.native.call_count, 1)
                self.assertEqual(provider.client.disconnect.await_count, 1)
                release.set()
                await asyncio.wait_for(self.core.close(), 2)
                self.assertEqual(provider.client.disconnect.await_count, 1)
                provider.client.send_message.assert_not_awaited()
                self.core = Core(self.state)
                self.assertEqual((await self.core.dispatch("events", TEST))["error"]["kind"],
                                 "identity_verification_required")
            finally:
                release.set()
                for task in (first, shutdown):
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    async def test_independent_mcp_sessions_share_core_without_cross_account_effects(self):
        # Native MCP SDK clients use the actual Unix-socket HTTP adapter process.
        # No TCP listener, external connector, OAuth provider or ChatGPT is involved.
        listener = PrivateSocket(self.state / "api.sock")
        server = uvicorn.Server(uvicorn.Config(api_app(self.core), lifespan="off",
                                               log_level="warning", access_log=False))
        api_task = asyncio.create_task(server.serve(sockets=[listener.sock]))
        mcp = None
        alice = self.providers["alice"]
        bob = self.providers["bob"]
        pending = None
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    self.assertFalse(api_task.done())
                    await asyncio.sleep(.02)
            mcp = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "telyx.cli", "--state", str(self.state),
                "mcp", "--transport", "streamable-http",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            async with AsyncExitStack() as stack:
                async def connect():
                    http = await stack.enter_async_context(httpx.AsyncClient(
                        transport=httpx.AsyncHTTPTransport(uds=str(self.state / "mcp.sock")),
                        trust_env=False, timeout=10))
                    async with asyncio.timeout(10):
                        while True:
                            self.assertIsNone(mcp.returncode)
                            try:
                                await http.get("http://localhost/")
                                break
                            except (httpx.HTTPError, OSError):
                                await asyncio.sleep(.02)
                    streams = await stack.enter_async_context(streamable_http_client(
                        "http://localhost:8765/mcp", http_client=http))
                    client = await stack.enter_async_context(ClientSession(
                        streams[0], streams[1], read_timeout_seconds=10))
                    await client.initialize()
                    return client
                first, second = await connect(), await connect()
                async def call(client, name, payload):
                    result = await client.call_tool("telyx_" + name, payload)
                    self.assertFalse(result.is_error, result)
                    self.assertEqual(json.loads(result.content[0].text), result.structured_content)
                    return result.structured_content
                self.assertEqual({t.name for t in (await first.list_tools()).tools},
                                 {t.name for t in (await second.list_tools()).tools})
                h1, h2 = await asyncio.gather(call(first, "history", ALICE), call(second, "history", BOB))
                key1 = h1["result"][0]["buttons"][0][0]["callback_key"]
                key2 = h2["result"][0]["buttons"][0][0]["callback_key"]
                self.assertNotEqual(key1, key2)
                click = {**BOB, "operation_id": "bad-cross-account-click",
                         "message_id": 12, "row": 0, "column": 0, "callback_key": key1}
                self.assertEqual((await call(second, "click", click))["error"]["kind"],
                                 "button_identity_changed")
                self.assertFalse(any(isinstance(r, functions.messages.GetBotCallbackAnswerRequest)
                                     for r in bob.requests))
                alice.release.clear()
                send_a = {**ALICE, "operation_id": "alice-send", "text": "first"}
                send_b = {**BOB, "operation_id": "bob-send", "text": "second"}
                pending = asyncio.create_task(call(first, "send", send_a))
                await asyncio.wait_for(alice.entered.wait(), 5)
                # The other account progresses while Alice's mutation is in flight.
                completed_b = await asyncio.wait_for(call(second, "send", send_b), 5)
                self.assertTrue(completed_b["ok"], completed_b)
                self.assertFalse(pending.done())
                self.assertEqual((await call(second, "send", send_a))["outcome"], "pending")
                conflict = await call(second, "send", {**send_a, "account": "bob"})
                self.assertEqual(conflict["error"]["kind"], "operation_identity_conflict")
                alice.release.set()
                completed_a = await pending
                self.assertTrue(completed_a["ok"])
                self.assertEqual(await call(second, "send", send_a), completed_a)
                self.assertEqual(await call(first, "send", send_b), completed_b)
                self.assertEqual(completed_a["identity"]["user_id"], 101)
                self.assertEqual(completed_b["identity"]["user_id"], 102)
                alice.client.send_message.assert_awaited_once()
                bob.client.send_message.assert_awaited_once()
                await alice.observe()
                await bob.observe()
                for scope, uid in ((ALICE, 101), (BOB, 102)):
                    value = await call(second, "events", scope)
                    self.assertEqual(len(value["result"]), 1)
                    self.assertEqual(value["result"][0]["identity"]["user_id"], uid)
                self.assertEqual((await call(first, "events", {**BOB, "network": "test"}))
                                 ["error"]["kind"], "account_network_mismatch")
                good = await call(second, "click", {**click, "operation_id": "bob-click", "callback_key": key2})
                self.assertTrue(good["ok"], good)
                self.assertEqual(sum(isinstance(r, functions.messages.GetBotCallbackAnswerRequest)
                                     for r in bob.requests), 1)
                self.assertEqual((await call(first, "operation", {**ALICE, "operation_id": "bob-click"}))
                                 ["error"]["kind"], "operation_identity_conflict")
                self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM operations").fetchone()[0], 3)
                self.assertEqual(self.native.call_count, 2)
        finally:
            alice.release.set()
            if pending is not None and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            if mcp is not None and mcp.returncode is None:
                mcp.terminate()
                await asyncio.wait_for(mcp.wait(), 10)
            server.should_exit = True
            try:
                await asyncio.wait_for(api_task, 10)
            finally:
                listener.close()
        self.assertFalse((self.state / "mcp.sock").exists())
        self.assertFalse((self.state / "api.sock").exists())


class NativeDCCacheTests(unittest.IsolatedAsyncioTestCase):
    def client(self, network, reported_network, address):
        client = native_client(network, MemorySession(), 1, "synthetic",
                               request_retries=0, flood_sleep_threshold=0)
        client.session.set_dc(2, "127.0.0.1", 80)
        def send(request, **kwargs):
            self.assertIsInstance(request, functions.help.GetConfigRequest)
            future = asyncio.get_running_loop().create_future()
            future.set_result(SimpleNamespace(test_mode=reported_network == "test",
                dc_options=[SimpleNamespace(id=3, ipv6=False, cdn=False,
                                            ip_address=address, port=80)]))
            return future
        client._sender.send = Mock(side_effect=send)
        return client

    async def test_native_cross_network_dc_cache_isolation(self):
        with patch.object(MainClient, "_config", None), patch.object(TestClient, "_config", None):
            main = self.client("main", "main", "127.0.0.2")
            test = self.client("test", "test", "127.0.0.3")
            dcs = await asyncio.gather(main._get_dc(3), test._get_dc(3))
            self.assertEqual([dc.ip_address for dc in dcs], ["127.0.0.2", "127.0.0.3"])
            self.assertIsNot(MainClient._config, TestClient._config)
            self.assertEqual((await main._get_dc(3)).ip_address, "127.0.0.2")
            self.assertEqual((await test._get_dc(3)).ip_address, "127.0.0.3")
            main._sender.send.assert_called_once()
            test._sender.send.assert_called_once()

    async def test_wrong_network_cannot_seed_cache(self):
        with patch.object(TestClient, "_config", None):
            wrong = self.client("test", "main", "127.0.0.2")
            with self.assertRaisesRegex(TelyxError, "network_mismatch"):
                await wrong._get_dc(3)
            self.assertIsNone(TestClient._config)
            correct = self.client("test", "test", "127.0.0.3")
            self.assertEqual((await correct._get_dc(3)).ip_address, "127.0.0.3")
