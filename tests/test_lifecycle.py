import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

from telethon import types, errors

from telyx.bot_api import BotAPI, read_token, redact
from telyx.config import TelyxError, configure
from telyx.core import Core
from telyx.lifecycle import token_stage_path
from telyx.store import binding_scope, digest, encode
from test_core import private_write, config, SCOPE


def synthetic_token(number, letter):
    return str(number) + ":" + letter * 35


class FakeProvider:
    def __init__(self):
        self.bots = {}
        self.tokens = {}
        self.settings = {}
        self.actions = []
        self.calls = []
        self.sequence = 10
        self.active = 0
        self.peak = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.failure = None
        self.rejection = None
        self.bad_readback = False
        self.bad_confirmation = False
        self.wrong_rotation_identity = False

    def add(self, username, token=None):
        bot_id = 123450 + len(self.bots)
        token = token or synthetic_token(bot_id, "a")
        self.bots[username] = bot_id
        self.tokens[token] = username
        self.settings[username] = {"Name": "Synthetic", "Description": "",
                                   "ShortDescription": "", "Commands": []}
        return token

    def api(self, token, network, timeout):
        async def call(method, **params):
            self.calls.append((network, method))
            if token not in self.tokens:
                raise TelyxError("provider_rejected", provider_code=401)
            username = self.tokens[token]
            if method == "getMe":
                return {"id": self.bots[username], "is_bot": True, "username": username}
            setting = method[5:]
            if method.startswith("setMy"):
                if self.rejection:
                    raise TelyxError("provider_rejected", provider_code=400)
                key = {"Name":"name", "Description":"description",
                       "ShortDescription":"short_description", "Commands":"commands"}[setting]
                self.actions.append((method, username))
                self.settings[username][setting] = params[key]
                return True
            value = self.settings[username][setting]
            if self.bad_readback:
                raise TelyxError("provider_rejected", provider_code=429)
            if setting == "Commands":
                return value
            return {{"Name":"name", "Description":"description",
                     "ShortDescription":"short_description"}[setting]: value}
        return SimpleNamespace(call=call)


class FakeConversation:
    def __init__(self, provider, entity):
        self.p, self.entity = provider, entity
        self.state = None
        self.username = None

    async def __aenter__(self):
        self.p.active += 1
        self.p.peak = max(self.p.peak, self.p.active)
        return self

    async def __aexit__(self, *args):
        self.p.active -= 1

    def message(self, text, out=False, options=()):
        self.p.sequence += 1
        return SimpleNamespace(id=self.p.sequence, chat_id=self.entity.id,
                               sender_id=101 if out else self.entity.id, out=out,
                               raw_text=text, reply_markup=SimpleNamespace(rows=[
                                   SimpleNamespace(buttons=[SimpleNamespace(text=x, type=types.ButtonTypeDefault())
                                                            for x in options])]))

    async def send_message(self, text, **kwargs):
        self.p.actions.append(("BotFather", text))
        self.p.entered.set()
        await self.p.release.wait()
        sent = self.message(text, True)
        if self.p.failure is not None:
            raise self.p.failure
        if text == "/help":
            self.reply = self.message("Available commands /revoke")
        elif text == "/newbot":
            self.state = "name"
            self.reply = self.message("Please choose a name for your bot.")
        elif self.state == "name":
            self.state = "username"
            self.reply = self.message("Choose a username for your bot.")
        elif self.state == "username":
            self.state = None
            token = self.p.add(text)
            self.reply = self.message("Done! @" + text + "\n" + token)
        elif text in ("/revoke", "/deletebot"):
            self.state = text[1:]
            self.reply = self.message("Choose a bot to " + self.state, options=list(self.p.bots))
        elif self.state == "revoke":
            username = text.lstrip("@")
            self.state = None
            for token, owner in list(self.p.tokens.items()):
                if owner == username:
                    del self.p.tokens[token]
            if self.p.wrong_rotation_identity:
                token = self.p.add("unrelated_bot")
            else:
                token = synthetic_token(self.p.bots[username], "b")
                self.p.tokens[token] = username
            self.reply = self.message("New token:\n" + token)
        elif self.state == "deletebot":
            self.username = text.lstrip("@")
            self.state = "confirm"
            name = "unrelated_bot" if self.p.bad_confirmation else self.username
            self.reply = self.message("Delete @" + name + "?", options=["Yes, I am totally sure."])
        elif self.state == "confirm":
            if text != "Yes, I am totally sure.":
                raise AssertionError("wrong confirmation")
            self.state = None
            for token, owner in list(self.p.tokens.items()):
                if owner == self.username:
                    del self.p.tokens[token]
            del self.p.bots[self.username]
            self.reply = self.message("Bot deleted")
        else:
            raise AssertionError("unexpected command")
        return sent

    async def get_response(self, message):
        return self.reply


class FakeClient:
    def __init__(self, provider):
        self.provider = provider
        self.entity = types.User(id=900, bot=True, verified=True, username="BotFather")

    async def get_entity(self, username):
        if username != "BotFather":
            raise AssertionError("unexpected peer")
        return self.entity

    def conversation(self, entity, **kwargs):
        return FakeConversation(self.provider, entity)


class LifecycleSession:
    def __init__(self, provider, account, bind, observe):
        self.provider, self.account, self.bind = provider, account, bind
        self.client = FakeClient(provider)
        self.user_id = 101
        self.targets = {}

    async def connect(self):
        self.bind("user", self.user_id)

    async def account_identity(self):
        await self.connect()
        return {"user_id": self.user_id}

    async def identity(self, target):
        await self.connect()
        username = self.account.targets[target].username
        if username not in self.provider.bots:
            raise TelyxError("bot_identity_required")
        bot_id = self.provider.bots[username]
        self.bind(("target", target), bot_id)
        self.targets[target] = SimpleNamespace(id=bot_id)
        return {"user_id": self.user_id, "bot_id": bot_id}

    async def close(self):
        pass


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        data["accounts"]["alice"]["targets"]["probe"]["token_file"] = "probe.token"
        data["accounts"]["alice"]["targets"]["other"]["token_file"] = "other.token"
        # Same real user under two aliases, different physical session files.
        data["accounts"]["bob"]["network"] = "main"
        data["accounts"]["bob"]["targets"]["other"]["token_file"] = "other.token"
        private_write(path, data)
        self.provider = FakeProvider()
        self.core = self.make_core()

    def make_core(self):
        core = Core(self.state, adapter=lambda *args: LifecycleSession(self.provider, *args))
        core.lifecycle.api = self.provider.api
        return core

    async def asyncTearDown(self):
        if self.core is not None:
            await self.core.close()
        self.temp.cleanup()

    def token(self, username="synthetic_bot", filename="probe.token"):
        token = self.provider.add(username)
        path = self.state / filename
        path.write_text(token)
        path.chmod(0o600)
        return token

    async def call(self, method, op=None, **kwargs):
        args = {**SCOPE, **kwargs}
        if op is not None:
            args["operation_id"] = op
        return await self.core.dispatch(method, args)

    async def test_create_configure_rotate_delete_and_exact_replay(self):
        create = await self.call("bot_create", "create", username="synthetic_bot", name="Synthetic")
        self.assertTrue(create["ok"], create)
        self.assertIsNone(create["identity"]["bot_id"])
        self.assertEqual(create["progress"], "creation_verified")
        old = read_token(self.state / "probe.token")
        self.assertEqual((self.state / "probe.token").stat().st_mode & 0o777, 0o600)
        self.assertEqual(await self.call("bot_create", "create", username="synthetic_bot", name="Synthetic"), create)
        inspect = await self.call("bot_inspect")
        self.assertTrue(inspect["ok"], inspect)
        self.assertEqual(inspect["result"]["bot_id"], create["result"]["bot_id"])
        commands = [{"command": "start", "description": "Start"}]
        result = await self.call("bot_configure", "settings", setting="commands", value=commands)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["value"], commands)
        rotate = await self.call("bot_rotate", "rotate")
        self.assertTrue(rotate["ok"], rotate)
        new = read_token(self.state / "probe.token")
        self.assertNotEqual(old, new)
        self.assertNotIn(old, self.provider.tokens)
        delete = await self.call("bot_delete", "delete")
        self.assertTrue(delete["ok"], delete)
        self.assertFalse((self.state / "probe.token").exists())
        self.assertFalse(self.core.sessions["alice"].targets)
        self.assertEqual(await self.call("bot_delete", "delete"), delete)
        self.assertEqual(await self.call("operation", "create"), create)
        self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/newbot")]), 1)
        self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/revoke")]), 1)
        self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/deletebot")]), 1)
        self.assertNotIn(old, encode([create, inspect, result, rotate, delete]))
        self.assertNotIn(new, encode([create, inspect, result, rotate, delete]))
        rows = self.core.journal.db.execute("SELECT response,intent FROM operations").fetchall()
        self.assertNotIn(old, encode(rows))
        self.assertNotIn(new, encode(rows))
        self.assertEqual(list(self.state.glob(".telyx-token-*")), [])

    async def test_account_identity_without_target_and_network(self):
        result = await self.core.dispatch("account_identity", {"network":"main","account":"alice"})
        self.assertEqual(result, {"ok": True, "result": {"user_id": 101}})
        result = await self.core.dispatch("account_identity", {"network":"test","account":"alice"})
        self.assertEqual(result["error"]["kind"], "account_network_mismatch")
        self.assertFalse(self.provider.actions)

    async def test_wrong_token_target_and_command_name_do_not_mutate(self):
        self.token("unrelated_bot")
        self.provider.add("synthetic_bot")
        result = await self.call("bot_rotate", "wrong")
        self.assertEqual(result["error"]["kind"], "bot_token_identity_mismatch")
        self.assertFalse(self.provider.actions)
        result = await self.call("bot_create", "bad", target="other",
                                 username="other_bot", name="/deletebot")
        self.assertEqual(result["error"]["kind"], "bot_name_not_plain_text")
        self.assertFalse(self.provider.actions)

    async def test_accidentally_referenced_non_token_not_sent(self):
        self.provider.add("synthetic_bot")
        private_write(self.state / "probe.token", {"api_id": 1, "api_hash": "synthetic"})
        result = await self.call("bot_inspect")
        self.assertEqual(result["error"]["kind"], "invalid_private_token")
        self.assertFalse(self.provider.calls)
        self.assertFalse(self.provider.actions)

    async def test_setter_rejection_vs_after_apply_readback_failure(self):
        self.token()
        self.provider.rejection = True
        result = await self.call("bot_configure", "rejected", setting="description", value="x")
        self.assertEqual(result["outcome"], "provider_rejected")
        self.provider.rejection = None
        self.provider.bad_readback = True
        result = await self.call("bot_configure", "unknown", setting="description", value="y")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["progress"], "configuration_acknowledged")
        self.assertEqual(await self.call("bot_configure", "unknown", setting="description", value="y"), result)
        self.assertEqual(self.provider.actions, [("setMyDescription", "synthetic_bot")])

    async def test_rotation_wrong_identity_preserves_staged_token_and_old_file(self):
        old = self.token()
        self.provider.wrong_rotation_identity = True
        result = await self.call("bot_rotate", "wrong-rotation")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["progress"], "replacement_token_staged")
        self.assertEqual(read_token(self.state / "probe.token"), old)
        stage = token_stage_path(self.state / "probe.token", "wrong-rotation")
        self.assertTrue(stage.exists())
        self.assertEqual(stage.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(read_token(stage), encode(result))
        self.assertEqual(await self.call("bot_rotate", "wrong-rotation"), result)
        self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/revoke")]), 1)

    async def test_delete_requires_exact_confirmed_target(self):
        token = self.token()
        self.provider.bad_confirmation = True
        result = await self.call("bot_delete", "bad-delete")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["error"]["kind"], "bot_delete_target_unconfirmed")
        self.assertEqual(read_token(self.state / "probe.token"), token)
        self.assertIn(token, self.provider.tokens)
        self.assertNotIn(("BotFather", "Yes, I am totally sure."), self.provider.actions)

    async def test_creation_local_publish_failure_recovers_without_remote_replay(self):
        with patch("telyx.lifecycle.os.link", side_effect=OSError("synthetic")):
            result = await self.call("bot_create", "interrupted", username="synthetic_bot", name="Synthetic")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["progress"], "creation_verified")
        stage = token_stage_path(self.state / "probe.token", "interrupted")
        self.assertTrue(stage.exists())
        self.assertFalse((self.state / "probe.token").exists())
        await self.core.close()
        self.core = self.make_core()
        self.assertEqual(await self.call("bot_create", "interrupted", username="synthetic_bot", name="Synthetic"), result)
        self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/newbot")]), 1)
        self.assertTrue(stage.exists())

    async def test_shared_user_serialization_pending_and_cancellation(self):
        self.provider.release.clear()
        first = asyncio.create_task(self.call("bot_create", "first", username="synthetic_bot", name="Synthetic"))
        await self.provider.entered.wait()
        pending = await self.call("bot_create", "first", username="synthetic_bot", name="Synthetic")
        self.assertEqual(pending["outcome"], "pending")
        second = asyncio.create_task(self.call("bot_create", "second", account="bob", target="other",
                                               username="other_bot", name="Second"))
        await asyncio.sleep(0)
        self.assertEqual(self.provider.peak, 1)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.provider.release.set()
        self.assertTrue((await second)["ok"])
        if self.core.mutations:
            await asyncio.gather(*list(self.core.mutations.values()))
        self.assertEqual(self.provider.peak, 1)
        self.assertTrue((await self.call("operation", "first"))["ok"])

    async def test_pending_stage_survives_restart_and_identity_reconfiguration(self):
        await self.core.sessions["alice"].connect()
        scope = encode(["main", "alice", "probe"])
        from telyx.models import BotCreate
        req = BotCreate.model_validate({**SCOPE, "operation_id": "pending",
                                        "username": "synthetic_bot", "name": "Synthetic"})
        self.core.journal.begin("pending", scope, digest(["bot_create", req.model_dump()]),
                                {"action": "bot_create", "username": "synthetic_bot"},
                                account_only=True)
        self.core.journal.progress("pending", "create_username_intent")
        await self.core.close()
        self.core = self.make_core()
        result = await self.call("operation", "pending")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["progress"], "create_username_intent")
        self.assertEqual(await self.call("bot_create", "pending", username="synthetic_bot", name="Synthetic"), result)
        self.assertFalse(self.provider.actions)
        await self.core.close()
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        data["accounts"]["alice"]["targets"]["probe"]["username"] = "replacement_bot"
        private_write(path, data)
        self.core = self.make_core()
        result = await self.call("operation", "pending")
        self.assertEqual(result["error"]["kind"], "identity_configuration_changed")
        self.assertFalse(self.provider.actions)

    async def test_duplicate_completes_while_other_preflight_is_waiting(self):
        real_prepare = self.core.lifecycle.prepare
        started = asyncio.Event()
        release = asyncio.Event()
        count = 0
        async def slow_prepare(*args):
            nonlocal count
            count += 1
            if count == 1:
                started.set()
                await release.wait()
            return await real_prepare(*args)
        with patch.object(self.core.lifecycle, "prepare", side_effect=slow_prepare):
            delayed = asyncio.create_task(self.call("bot_create", "same", username="synthetic_bot", name="Synthetic"))
            await started.wait()
            first = await self.call("bot_create", "same", username="synthetic_bot", name="Synthetic")
            release.set()
            self.assertTrue(first["ok"])
            self.assertEqual(await delayed, first)
            self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/newbot")]), 1)

    async def test_provider_failure_during_multistep_is_unknown(self):
        self.provider.failure = errors.FloodWaitError(request=None, capture=5)
        result = await self.call("bot_create", "flood", username="synthetic_bot", name="Synthetic")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["error"]["retry_after"], 5)
        self.assertEqual(result["progress"], "create_command_intent")


class ConfigurationTests(unittest.TestCase):
    def test_atomic_configuration_reuse_and_bad_input(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            config(state)
            original = (state / "config.json").read_bytes()
            data = json.loads(original)
            data["accounts"]["alice"]["targets"] = {}
            candidate = state / "candidate.json"
            private_write(candidate, data)
            core = Core(state)
            try:
                with self.assertRaisesRegex(TelyxError, "session_owner_active"):
                    configure(state, candidate)
            finally:
                asyncio.run(core.close())
            bad = json.loads(original)
            bad["accounts"]["alice"]["session_file"] = "missing.session"
            private_write(candidate, bad)
            with self.assertRaises(TelyxError):
                configure(state, candidate)
            self.assertEqual((state / "config.json").read_bytes(), original)
            private_write(candidate, data)
            result = configure(state, candidate)
            self.assertEqual(result["accounts"]["alice"]["targets"], [])
            self.assertEqual((state / "config.json").stat().st_mode & 0o777, 0o600)
            self.assertTrue((state / "alice.session").exists())
            self.assertEqual(list(state.glob(".config-*")), [])


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_routes_and_no_token_bearing_errors(self):
        token = synthetic_token(123456, "s")
        for network, route in (("main", "/"), ("test", "/test/")):
            conn = MagicMock()
            response = conn.getresponse.return_value
            response.status = 401
            response.read.return_value = json.dumps({"ok": False, "error_code": 401,
                                                     "description": token}).encode()
            with patch("telyx.bot_api.http.client.HTTPSConnection", return_value=conn) as factory:
                with self.assertRaises(TelyxError) as caught:
                    await BotAPI(token, network, 8).call("getMe")
                self.assertEqual(caught.exception.details["provider_code"], 401)
                self.assertNotIn(token, encode(caught.exception.details))
                self.assertEqual(conn.request.call_args.args[:2], ("POST", "/bot" + token + route + "getMe"))
                factory.assert_called_once_with("api.telegram.org", timeout=8)
                conn.close.assert_called_once()
        self.assertNotIn(token, redact("https://api.telegram.org/bot" + token + "/getMe"))
        self.assertNotIn(token.replace(":", "%3A"), redact(token.replace(":", "%3A")))
