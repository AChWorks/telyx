# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Extended native settings use the existing verified/journaled owner."""
import json
import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from telyx.bot_api import BotAPI
from telyx.config import TelyxError
from telyx.core import Core
from telyx.store import encode, digest
from fixture_core import config, private_write, SCOPE
from test_lifecycle import FakeProvider, LifecycleSession


class ExtendedProvider(FakeProvider):
    def __init__(self):
        super().__init__()
        self.commands = {}
        self.menus = {}
        self.rights = {False: {"is_anonymous": False, "can_manage_chat": False, "can_future_right": True},
                       True: {"is_anonymous": False, "can_manage_chat": True, "can_future_right": False}}
        self.flags = {"can_join_groups": True, "can_read_all_group_messages": False,
                      "supports_future_feature": True}
        self.webhook = {"url": "", "pending_update_count": 2, "has_custom_certificate": False}
        self.requests = []
        self.ignore_feature = None
        self.profile = {"total_count":0,"photos":[]}
        self.file_requests = []
        self.ignore_photo = False

    def api(self, token, network, timeout):
        baseline = super().api(token, network, timeout)

        async def call(method, **params):
            if method == "getMe":
                return {**await baseline.call(method, **params), **self.flags,
                        "unknown_private_metadata": "synthetic-hidden-data"}
            if token not in self.tokens:
                raise TelyxError("provider_rejected", provider_code=401)
            if method in ("setMyCommands", "getMyCommands"):
                key = encode([params.get("scope"), params.get("language_code")])
                if method.startswith("get"):
                    return self.commands.get(key, [])
                self.requests.append((method, params))
                self.commands[key] = params["commands"]
                return True
            if method in ("setChatMenuButton", "getChatMenuButton"):
                key = params.get("chat_id")
                if method.startswith("get"):
                    return self.menus.get(key, {"type": "default"})
                self.requests.append((method, params))
                self.menus[key] = params["menu_button"]
                return True
            if method in ("setMyDefaultAdministratorRights", "getMyDefaultAdministratorRights"):
                key = params.get("for_channels", False)
                if method.startswith("get"):
                    return self.rights[key]
                self.requests.append((method, params))
                self.rights[key] = params["rights"]
                return True
            if method == "setMySettings":
                self.requests.append((method, params))
                if self.rejection:
                    raise TelyxError("provider_rejected", provider_code=404)
                self.flags.update({key: value for key, value in params.items() if key != self.ignore_feature})
                return True
            if method == "getUserProfilePhotos":
                self.asserted_profile_id = params["user_id"]
                return self.profile
            if method == "removeMyProfilePhoto":
                self.requests.append((method, params))
                self.profile = {"total_count":0,"photos":[]}
                return True
            if method == "getWebhookInfo":
                return self.webhook
            if method == "setWebhook":
                self.requests.append((method, params))
                self.webhook = {**self.webhook, "url": params["url"],
                                **{k: params[k] for k in ("ip_address","max_connections","allowed_updates") if k in params}}
                if params.get("drop_pending_updates"):
                    self.webhook["pending_update_count"] = 0
                return True
            return await baseline.call(method, **params)
        async def call_file(method, field, filename, stream, size, **params):
            content = stream.read()
            if len(content) != size:
                raise AssertionError("incorrect upload size")
            self.file_requests.append((method, field, filename, content, params))
            if method == "setMyProfilePhoto":
                if not self.ignore_photo:
                    self.profile = {"total_count":1,"photos":[[{
                        "file_unique_id":hashlib.sha256(content).hexdigest(),
                        "file_id":"provider-private-file-reference","width":100,"height":100}]]}
                return True
            if method == "setWebhook":
                self.webhook["has_custom_certificate"] = True
                return await call(method, **params)
            raise AssertionError("unexpected multipart request")
        return SimpleNamespace(call=call, call_file=call_file)


class ExtendedSettingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        data["accounts"]["alice"]["targets"]["probe"].update(
            token_file="probe.token", webhook_secret_file="webhook.secret")
        private_write(path, data)
        self.provider = ExtendedProvider()
        token = self.provider.add("synthetic_bot")
        for name, value in (("probe.token", token), ("webhook.secret", "synthetic_webhook_secret")):
            path = self.state / name
            path.write_text(value)
            path.chmod(0o600)
        self.core = self.make_core()

    def make_core(self):
        core = Core(self.state, adapter=lambda *args: LifecycleSession(self.provider, *args))
        core.lifecycle.api = self.provider.api
        return core

    async def asyncTearDown(self):
        await self.core.close()
        self.temp.cleanup()

    async def write(self, op, setting, value, **selector):
        return await self.core.dispatch("bot_configure", {
            **SCOPE, "operation_id": op, "setting": setting, "value": value, **selector})

    async def read(self, setting, **selector):
        return await self.core.dispatch("bot_inspect", {**SCOPE, "setting": setting, **selector})

    async def test_scoped_localized_commands_and_menu(self):
        commands = [{"command":"start","description":"Start"}]
        first = await self.write("commands", "commands", commands,
                                 audience="account_chat", language_code="fa")
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["result"]["selector"], {"scope":{"type":"chat","chat_id":101},"language_code":"fa"})
        self.assertEqual((await self.read("commands", audience="account_chat", language_code="fa"))["result"]["settings"]["commands"], commands)
        self.assertEqual((await self.read("commands", audience="all_private_chats"))["result"]["settings"]["commands"], [])
        menu = {"type":"web_app","text":"Open","web_app":{"url":"https://example.invalid/demo?mode=test"}}
        saved = await self.write("menu", "menu_button", menu, audience="account_chat")
        self.assertTrue(saved["ok"], saved)
        self.assertEqual(saved["result"]["selector"], {"chat_id":101})
        self.assertEqual((await self.read("menu_button", audience="account_chat"))["result"]["settings"]["menu_button"], menu)
        self.assertEqual((await self.read("menu_button"))["result"]["settings"]["menu_button"], {"type":"default"})
        self.assertEqual(await self.write("menu", "menu_button", menu, audience="account_chat"), saved)
        self.assertEqual([method for method, _ in self.provider.requests], ["setMyCommands","setChatMenuButton"])

    async def test_verified_identity_and_features_reuse_the_same_native_read(self):
        # The first getMe already verified the exact token/actor. Use its
        # observed fields for this read, but never cache across requests.
        def count():
            return sum(method == "getMe" for _, method in self.provider.calls)
        # Full management is an existing explicit grant for Bot Actor reads.
        from telyx.config import AccountAccess
        self.core.accounts["alice"].ai_access = AccountAccess(mode="full_management")
        start = count()
        first = await self.core.dispatch("bot_actor_identity", SCOPE)
        self.assertTrue(first["ok"], first)
        self.assertTrue(first["result"]["supports_future_feature"])
        self.assertEqual(first["result"]["id"], first["result"]["bot_id"])
        self.assertNotIn("synthetic-hidden-data", encode(first))
        self.assertEqual(count() - start, 1)

        self.provider.flags["supports_future_feature"] = False
        second = await self.read("features")
        self.assertTrue(second["ok"], second)
        self.assertFalse(second["result"]["settings"]["features"]["supports_future_feature"])
        self.assertIn("supports_future_feature", second["result"]["adaptive_boolean_candidates"])
        self.assertNotIn("synthetic-hidden-data", encode(second))
        self.assertEqual(count() - start, 2)

        self.provider.flags["supports_future_feature"] = True
        third = await self.core.dispatch("bot_actor_identity", SCOPE)
        self.assertTrue(third["ok"], third)
        self.assertTrue(third["result"]["supports_future_feature"])
        self.assertEqual(count() - start, 3)

        # Each later read must still verify the actual token identity.
        original = self.core.lifecycle.api
        def wrong_identity(token, network, timeout):
            api = original(token, network, timeout)
            call = api.call
            async def invoke(method, **params):
                value = await call(method, **params)
                if method == "getMe":
                    value["id"] += 1
                return value
            api.call = invoke
            return api
        with patch.object(self.core.lifecycle, "api", side_effect=wrong_identity):
            for method, params in (("bot_actor_identity", SCOPE),
                                   ("bot_inspect", {**SCOPE, "setting":"features"})):
                denied = await self.core.dispatch(method, params)
                self.assertFalse(denied["ok"], denied)
                self.assertEqual(denied["error"]["kind"], "bot_token_identity_mismatch")
                self.assertNotIn("result", denied)
        self.assertEqual(count() - start, 5)
        self.assertEqual(self.provider.requests, [])

    async def test_adaptive_features_and_rights_preserve_other_native_flags(self):
        result = await self.read("features")
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["result"]["settings"]["features"]["supports_future_feature"])
        self.assertNotIn("synthetic-hidden-data", encode(result))
        self.assertNotIn("supports_future_feature", result["result"]["documented_writable_fields"])
        self.assertIn("supports_future_feature", result["result"]["adaptive_boolean_candidates"])
        future = await self.write("future","features",{"supports_future_feature":False})
        self.assertTrue(future["ok"],future)
        self.assertFalse(future["result"]["value"]["supports_future_feature"])
        change = await self.write("features", "features", {"can_join_groups":False})
        self.assertTrue(change["ok"], change)
        self.assertFalse(change["result"]["value"]["can_join_groups"])
        self.assertFalse(change["result"]["value"]["supports_future_feature"])
        change = await self.write("rights", "admin_rights", {"can_manage_chat":True})
        self.assertTrue(change["ok"], change)
        self.assertTrue(change["result"]["value"]["can_future_right"])
        self.assertFalse(change["result"]["value"]["is_anonymous"])
        change = await self.write("channels", "admin_rights", {"can_manage_chat":False}, for_channels=True)
        self.assertTrue(change["ok"], change)
        self.assertTrue(self.provider.rights[False]["can_manage_chat"])
        self.assertFalse(self.provider.rights[True]["can_manage_chat"])
        self.provider.ignore_feature = "callback_query_mode"
        unknown = await self.write("ack-only","features",{"callback_query_mode":"inline"})
        self.assertEqual(unknown["outcome"], "outcome_unknown")
        self.assertEqual(unknown["progress"], "configuration_acknowledged")
        self.assertEqual(unknown["error"]["kind"],"bot_configuration_readback_unavailable")
        self.assertEqual(unknown["error"]["unobservable_fields"],["callback_query_mode"])
        self.assertTrue(unknown["error"]["acknowledged"])
        self.assertEqual(await self.write("ack-only","features",{"callback_query_mode":"inline"}),unknown)
        self.provider.rejection = True
        rejected = await self.write("rejected","features",{"supports_inline_queries":True})
        self.assertEqual(rejected["outcome"],"provider_rejected")

    async def test_configuration_read_failure_before_setter_is_definite(self):
        from unittest.mock import AsyncMock
        value = {"can_manage_chat": True}
        with patch.object(self.core.lifecycle, "read_setting", new_callable=AsyncMock,
                          side_effect=TelyxError("outcome_unknown", http_status=503)):
            result = await self.write("pre-read", "admin_rights", value)
        self.assertEqual(result["outcome"], "not_submitted", result)
        self.assertEqual(result["error"]["kind"], "bot_configuration_preparation_unavailable")
        self.assertEqual(result["error"]["http_status"], 503)
        self.assertFalse(result["error"]["effect_dispatched"])
        self.assertEqual(self.provider.requests, [])
        self.assertEqual(await self.write("pre-read", "admin_rights", value), result)
        self.assertEqual(self.provider.requests, [])
        self.assertTrue((await self.write("explicit-new", "admin_rights", value))["ok"])
        self.assertEqual(len(self.provider.requests), 1)

    async def test_webhook_private_secret_and_endpoint_readback(self):
        url = "https://example.invalid/private-route?token=synthetic-endpoint-secret"
        value = {"url":url, "max_connections":25, "allowed_updates":["message","future_update"],
                 "use_configured_secret":True, "drop_pending_updates":False}
        result = await self.write("webhook","webhook",value)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.provider.requests[-1][1]["secret_token"],"synthetic_webhook_secret")
        self.assertEqual(result["result"]["value"]["endpoint_digest"], digest(url))
        self.assertEqual(result["result"]["value"]["endpoint_origin"], "https://example.invalid")
        self.assertEqual(result["result"]["value"]["allowed_updates"],value["allowed_updates"])
        self.assertEqual(result["result"]["verification"]["secret"],"acknowledged_not_readable")
        self.assertNotIn(url, encode(result))
        self.assertNotIn("synthetic_webhook_secret", encode(result))
        self.assertNotIn("synthetic-endpoint-secret", encode(result))
        read = await self.read("webhook")
        self.assertEqual(read["result"]["settings"]["webhook"]["endpoint_digest"],digest(url))
        before = self.provider.requests[:]
        await self.core.close()
        self.core = self.make_core()
        self.assertEqual(await self.write("webhook","webhook",value),result)
        self.assertEqual(self.provider.requests,before)
        removed = await self.write("remove","webhook",{"url":""})
        self.assertTrue(removed["ok"],removed)
        self.assertFalse(removed["result"]["value"]["configured"])
        rows = self.core.journal.db.execute("SELECT intent,response FROM operations").fetchall()
        self.assertNotIn("synthetic_webhook_secret",encode(rows))
        self.assertNotIn("synthetic-endpoint-secret",encode(rows))

    async def test_webhook_native_network_routes_and_delivery_diagnostics(self):
        # Exercise Core + native BotAPI JSON transport on each selected
        # network. Only the external HTTPS/provider boundary is synthetic.
        await self.core.close()
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        data["accounts"]["bob"]["targets"]["probe"].update(
            username="synthetic_test_bot", token_file="probe-test.token",
            webhook_secret_file="webhook.secret")
        private_write(path, data)
        test_token = self.provider.add("synthetic_test_bot")
        path = self.state / "probe-test.token"
        path.write_text(test_token)
        path.chmod(0o600)
        self.core = self.make_core()
        self.core.lifecycle.api = BotAPI
        for network, alias, username, token in (
            ("main", "alice", "synthetic_bot", (self.state / "probe.token").read_text()),
            ("test", "bob", "synthetic_test_bot", test_token),
        ):
            with self.subTest(network=network):
                scope = {"network": network, "account": alias, "target": "probe"}
                route = "/bot" + token + ("/test/" if network == "test" else "/")
                endpoint = "https://example.invalid/synthetic-webhook"
                observed = {"url": "", "pending_update_count": 2,
                            "has_custom_certificate": False}
                requests = []
                mode = "normal"
                conn = MagicMock()
                reply = conn.getresponse.return_value

                def response(status, **data):
                    reply.status = status
                    reply.read.return_value = json.dumps(data).encode()

                def native_request(method, path, *, body, headers):
                    self.assertEqual(method, "POST")
                    self.assertTrue(path.startswith(route))
                    action = path.removeprefix(route)
                    arguments = json.loads(body)
                    requests.append((action, arguments))
                    if action == "getMe":
                        response(200, ok=True, result={"id": self.provider.bots[username],
                                                       "is_bot": True, "username": username})
                    elif action == "setWebhook":
                        if mode == "rejected":
                            response(400, ok=False, error_code=400, description="Bad Request")
                            return
                        self.assertFalse(arguments.get("drop_pending_updates", False))
                        observed["url"] = arguments["url"]
                        if observed["url"]:
                            observed.update(last_error_date=1700000000,
                                            last_error_message="HTTP 503 at " + endpoint,
                                            last_synchronization_error_date=1700000001,
                                            allowed_updates=arguments.get("allowed_updates", ["message"]))
                        response(200, ok=True, result=True)
                    elif action == "getWebhookInfo":
                        if mode == "readback_unavailable":
                            response(503, ok=False, error_code=503)
                        else:
                            response(200, ok=True, result=observed)
                    else:
                        self.fail("Unexpected synthetic native method: " + action)

                conn.request.side_effect = native_request
                def writes():
                    return [args for action, args in requests if action == "setWebhook"]
                async def configure(op, value):
                    return await self.core.dispatch("bot_configure", {
                        **scope, "operation_id": network + "-" + op,
                        "setting": "webhook", "value": value})
                value = {"url": endpoint, "allowed_updates": ["message"],
                         "drop_pending_updates": False, "use_configured_secret": True}
                with patch("telyx.bot_api.http.client.HTTPSConnection", return_value=conn):
                    configured = await configure("apply", value)
                    self.assertTrue(configured["ok"], configured)
                    self.assertEqual(configured["outcome"], "confirmed")
                    self.assertEqual(configured["result"]["verification"]["endpoint"], "exact_readback")
                    self.assertEqual(writes()[0]["secret_token"], "synthetic_webhook_secret")
                    self.assertEqual(writes()[0]["drop_pending_updates"], False)
                    read = await self.core.dispatch("bot_inspect", {**scope, "setting": "webhook"})
                    self.assertTrue(read["ok"], read)
                    diagnostics = read["result"]["settings"]["webhook"]
                    self.assertEqual(diagnostics["pending_update_count"], 2)
                    self.assertEqual(diagnostics["last_error_date"], 1700000000)
                    self.assertEqual(diagnostics["last_synchronization_error_date"], 1700000001)
                    self.assertIn("HTTP 503", diagnostics["last_error_message"])
                    self.assertNotIn(endpoint, encode(read))
                    self.assertNotIn(token, encode(read))
                    self.assertNotIn("synthetic_webhook_secret", encode(configured))
                    self.assertEqual(await configure("apply", value), configured)
                    self.assertEqual(len(writes()), 1)

                    mode = "rejected"
                    rejected = await configure("reject", value)
                    self.assertEqual(rejected["outcome"], "provider_rejected", rejected)
                    self.assertEqual(rejected["error"]["provider_code"], 400)
                    self.assertEqual(await configure("reject", value), rejected)
                    self.assertEqual(len(writes()), 2)

                    mode = "readback_unavailable"
                    unknown = await configure("unknown", value)
                    self.assertEqual(unknown["outcome"], "outcome_unknown", unknown)
                    self.assertEqual(unknown["progress"], "configuration_acknowledged")
                    self.assertEqual(unknown["error"]["readback_error"]["http_status"], 503)
                    self.assertEqual(await configure("unknown", value), unknown)
                    self.assertEqual(len(writes()), 3)

                    mode = "normal"
                    removed = await configure("remove", {"url": ""})
                    self.assertTrue(removed["ok"], removed)
                    self.assertFalse(removed["result"]["value"]["configured"])
                    self.assertEqual(removed["result"]["value"]["pending_update_count"], 2)
                    self.assertEqual(len(writes()), 4)

    async def test_invalid_values_before_any_effect(self):
        for setting,value,selector in [
            ("commands", [], {"for_channels": True}),
            ("menu_button", {"type":"web_app"}, {}),
            ("menu_button", {"type":"commands"}, {"audience":"all_group_chats"}),
            ("features", {"can_join_groups":1}, {}),
            ("features", {}, {}),
            ("admin_rights", {"can_manage_chat":"yes"}, {}),
            ("webhook", {"url":"","allowed_updates":["message"]}, {}),
            ("webhook", {"url":"https://example.invalid/","secret_token":"secret"}, {}),
        ]:
            result = await self.write(setting,setting,value,**selector)
            self.assertEqual(result["error"]["kind"],"invalid_request",result)
        unknown = await self.write("unknown","features",{"supports_unobserved_future":True})
        self.assertEqual(unknown["error"]["kind"],"bot_feature_not_observed")
        (self.state/"webhook.secret").unlink()
        result = await self.write("missing","webhook",{"url":"https://example.invalid/","use_configured_secret":True})
        self.assertEqual(result["error"]["kind"],"private_webhook_secret_unavailable")
        self.assertFalse(self.provider.requests)
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM operations").fetchone()[0],0)

    async def stage_artifact(self, content):
        reference = {"sha256":hashlib.sha256(content).hexdigest(),"size":len(content)}
        result = await self.core.dispatch("artifact_put",{**SCOPE,"artifact":reference,"offset":0,
            "content_base64":base64.b64encode(content).decode()})
        self.assertTrue(result["ok"],result)
        return reference

    async def test_profile_photo_native_file_and_readback(self):
        artifact = await self.stage_artifact(b"synthetic-photo-bytes")
        value = {"type":"static","artifact":artifact}
        result = await self.write("photo","profile_photo",value)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["verification"]["profile"],"acknowledged_current_photo_changed")
        self.assertEqual(self.provider.file_requests[0][0:3],("setMyProfilePhoto","profile","profile.jpg"))
        self.assertEqual(self.provider.file_requests[0][4],{"photo":{"type":"static","photo":"attach://profile"}})
        self.assertEqual(self.provider.asserted_profile_id,result["result"]["bot_id"])
        self.assertNotIn("provider-private-file-reference",encode(result))
        self.assertEqual(await self.write("photo","profile_photo",value),result)
        self.assertEqual(len(self.provider.file_requests),1)
        self.provider.ignore_photo = True
        changed = await self.stage_artifact(b"other-photo-bytes")
        unknown = await self.write("photo-unknown","profile_photo",{"type":"animated","artifact":changed,
                                                                    "main_frame_timestamp":1.0})
        self.assertEqual(unknown["outcome"],"outcome_unknown")
        self.assertEqual(self.provider.file_requests[-1][4],{"photo":{"type":"animated",
            "animation":"attach://profile","main_frame_timestamp":1.0}})
        removed = await self.write("photo-remove","profile_photo",{"type":"remove"})
        self.assertTrue(removed["ok"],removed)
        self.assertIsNone(removed["result"]["value"]["current"])

    async def test_public_webhook_certificate_and_no_private_key_upload(self):
        cert = b"-----BEGIN CERTIFICATE-----\nYWJj\n-----END CERTIFICATE-----\n"
        good = await self.stage_artifact(cert)
        result = await self.write("cert","webhook",{"url":"https://example.invalid/test","certificate":good})
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["verification"]["certificate"],"acknowledged_custom_certificate_present")
        self.assertEqual(self.provider.file_requests[0][0:4],("setWebhook","certificate","certificate.pem",cert))
        self.assertNotIn("certificate",self.provider.file_requests[0][4])
        bad = await self.stage_artifact(cert+b"-----BEGIN PRIVATE KEY-----\nYWJj\n-----END PRIVATE KEY-----\n")
        rejected = await self.write("private","webhook",{"url":"https://example.invalid/test","certificate":bad})
        self.assertEqual(rejected["error"]["kind"],"public_certificate_required")
        self.assertEqual(len(self.provider.file_requests),1)
