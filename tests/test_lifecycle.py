# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from telethon import types, errors

from telyx.bot_api import BotAPI, contains_token, read_token, redact, redact_json, stage_token
from telyx.config import TelyxError, configure
from telyx.core import Core
from telyx.telegram import TelegramAccount
from telyx.lifecycle import token_stage_path, CONFIRM_DELETE, lifecycle_intent
from telyx.models import REQUESTS
from telyx.store import digest, encode
from fixture_core import private_write, config, SCOPE
from fixture_lifecycle import synthetic_token, LifecycleSession, LifecycleFixture


class DeliverySession(LifecycleSession):
    prepare = TelegramAccount.prepare
    prepare_topic_send = TelegramAccount.prepare_topic_send
    participant_context = TelegramAccount.participant_context

    async def resolve(self, target):
        await self.connect()
        entry = self.account.targets[target]
        if target in self.targets:
            return self.client, self.targets[target]
        if entry.username == "BotFather":
            entity = self.client.entity
        else:
            entity = types.User(id=self.provider.bots[entry.username], access_hash=123,
                                bot=True, username=entry.username)
        self.bind(("target",target),entity.id)
        self.targets[target] = entity
        return self.client, entity

    async def identity(self, target):
        _,entity = await self.resolve(target)
        return {"user_id":self.user_id,"bot_id":entity.id}


class LifecycleTests(LifecycleFixture):
    async def set_grant(self, expected, grant):
        result = await self.core.dispatch("operator_access_set", {
            "network": "main", "account": "alice", "expected": expected,
            "grant": grant}, trusted_caller="operator")
        self.assertTrue(result["ok"], result)

    async def test_revoked_grant_while_waiting_for_bot_lock(self):
        self.token()
        full, read_only = {"mode":"full_management"}, {"mode":"read_only"}
        await self.set_grant(None, full)
        session = self.core.sessions["alice"]
        await session.identity("probe")
        req = REQUESTS["bot_configure"].model_validate({
            **SCOPE, "operation_id":"queued-setting", "setting":"commands",
            "value":[{"command":"start","description":"Start"}]})
        async with self.core.lifecycle.account_lock(req,session):
            task = asyncio.create_task(self.call("bot_configure","queued-setting",
                                                setting="commands",value=req.value))
            try:
                async with asyncio.timeout(2):
                    while "queued-setting" not in self.core.mutations:
                        if task.done():
                            self.fail(str(task.result()))
                        await asyncio.sleep(0)
                await self.set_grant(full,read_only)
            except BaseException:
                task.cancel()
                raise
        result = await task
        self.assertFalse(result["ok"],result)
        self.assertEqual(result["error"]["kind"],"authority_method_denied")
        self.assertEqual(result["outcome"],"not_submitted")
        self.assertFalse(result["error"]["effect_dispatched"])
        self.assertEqual(self.provider.actions,[])
        self.assertEqual(self.provider.settings["synthetic_bot"]["Commands"],[])
        await self.set_grant(read_only,full)
        replay = await self.call("bot_configure","queued-setting",setting="commands",value=req.value)
        self.assertEqual(replay,result)
        self.assertEqual(self.provider.actions,[])

    async def test_revoked_grant_stops_next_botfather_exchange(self):
        full, read_only = {"mode":"full_management"}, {"mode":"read_only"}
        await self.set_grant(None,full)
        self.provider.release.clear()
        task=asyncio.create_task(self.call("bot_create","revoked-create",
                                          username="synthetic_bot",name="Synthetic"))
        try:
            await asyncio.wait_for(self.provider.entered.wait(),2)
            await self.set_grant(full,read_only)
        finally:
            self.provider.release.set()
        result=await task
        self.assertFalse(result["ok"],result)
        self.assertEqual(result["error"]["kind"],"authority_method_denied")
        self.assertEqual(self.provider.actions,[("BotFather","/newbot")])
        self.assertNotIn("synthetic_bot",self.provider.bots)
        self.assertFalse((self.state/"probe.token").exists())
        await self.set_grant(read_only,full)
        replay=await self.call("bot_create","revoked-create",
                               username="synthetic_bot",name="Synthetic")
        self.assertEqual(replay,result)
        self.assertEqual(self.provider.actions,[("BotFather","/newbot")])

    async def test_create_configure_rotate_delete_and_exact_replay(self):
        create = await self.call("bot_create", "create", username="synthetic_bot", name="Synthetic")
        self.assertTrue(create["ok"], create)
        self.assertIsNone(create["identity"]["bot_id"])
        self.assertEqual(create["progress"], "creation_verified")
        self.assertEqual(create["result"]["credential_basis"], "historical")
        self.assertEqual(create["intent"]["credential"], {
            "destination": str(self.state / "probe.token"),
            "staged": str(token_stage_path(self.state / "probe.token", "create"))})
        old = read_token(self.state / "probe.token")
        self.assertEqual((self.state / "probe.token").stat().st_mode & 0o777, 0o600)
        self.assertEqual(await self.call("bot_create", "create", username="synthetic_bot", name="Synthetic",
                                         timeout_seconds=30), create)
        inspect = await self.call("bot_inspect")
        self.assertTrue(inspect["ok"], inspect)
        self.assertEqual(inspect["result"]["bot_id"], create["result"]["bot_id"])
        commands = [{"command": "start", "description": "Start"}]
        result = await self.call("bot_configure", "settings", setting="commands", value=commands)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["value"], commands)
        self.assertEqual(await self.call("bot_configure", "settings", setting="commands",
                                         value=commands, timeout_seconds=30.0), result)
        rotate = await self.call("bot_rotate", "rotate")
        self.assertTrue(rotate["ok"], rotate)
        self.assertEqual(await self.call("bot_rotate", "rotate", timeout_seconds=30), rotate)
        new = read_token(self.state / "probe.token")
        self.assertNotEqual(old, new)
        self.assertNotIn(old, self.provider.tokens)
        delete = await self.call("bot_delete", "delete")
        self.assertTrue(delete["ok"], delete)
        self.assertFalse((self.state / "probe.token").exists())
        self.assertFalse(self.core.sessions["alice"].targets)
        self.assertEqual(await self.call("bot_delete", "delete", timeout_seconds=30.0), delete)
        self.assertEqual(await self.call("operation", "create"), create)
        for method, op, extra in (
            ("bot_create", "create", {"username": "synthetic_bot", "name": "Synthetic"}),
            ("bot_configure", "settings", {"setting": "commands", "value": commands}),
            ("bot_rotate", "rotate", {}),
            ("bot_delete", "delete", {}),
        ):
            explicit = REQUESTS[method].model_validate(
                {**SCOPE, "operation_id": op, **extra, "timeout_seconds": 30}).model_dump()
            self.assertIs(type(explicit["timeout_seconds"]), float)
            fingerprint = self.core.journal.db.execute(
                "SELECT fingerprint FROM operations WHERE id=?", (op,)).fetchone()[0]
            self.assertEqual(fingerprint, digest([method, explicit]))
            self.assertNotEqual(fingerprint, digest([method, {**explicit, "timeout_seconds": 30}]))
        self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/newbot")]), 1)
        self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/revoke")]), 1)
        self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/deletebot")]), 1)
        self.assertNotIn(old, encode([create, inspect, result, rotate, delete]))
        self.assertNotIn(new, encode([create, inspect, result, rotate, delete]))
        rows = self.core.journal.db.execute("SELECT response,intent FROM operations").fetchall()
        self.assertNotIn(old, encode(rows))
        self.assertNotIn(new, encode(rows))
        self.assertEqual(list(self.state.glob(".telyx-token-*")), [])

    async def test_provider_confirmed_credentials_do_not_require_guessed_lengths(self):
        # Synthetic provider acceptance, not a claim about live token length.
        # The same lifecycle must rely on getMe in either network.
        with patch("fixture_lifecycle.synthetic_token",
                   side_effect=lambda number, letter: str(number) + ":" + letter * 12):
            self.provider.overrides["username"] = (
                "Done! Congratulations on your new bot. You will find it at t.me/synthetic_bot. "
                "Use this token to access the HTTP API: 123450:aaaaaaaaaaaa\n"
                "Clock: 12:34 UTC; ratio 1:2; account:main")
            created = await self.call("bot_create", "short-create",
                                      username="synthetic_bot", name="Synthetic")
            self.assertTrue(created["ok"], created)
            old = read_token(self.state / "probe.token")
            rotated = await self.call("bot_rotate", "short-rotate")
            self.assertTrue(rotated["ok"], rotated)
            new = read_token(self.state / "probe.token")
            self.assertNotEqual(old, new)
            self.assertTrue((await self.call("bot_inspect"))["ok"])
            self.assertNotIn(old, encode([created, rotated]))
            self.assertNotIn(new, encode([created, rotated]))
            self.assertNotIn(old, encode(self.core.journal.db.execute(
                "SELECT response,intent FROM operations").fetchall()))
            self.assertNotIn(new, encode(self.core.journal.db.execute(
                "SELECT response,intent FROM operations").fetchall()))

    async def test_duplicate_explicit_creation_fields_cannot_be_selected(self):
        for delimiter in (" . ", ". ", "/\n"):
            with self.subTest(delimiter=delimiter):
                # First field must still count even when its value would
                # fail the action-specific extraction grammar.
                self.provider.overrides["username"] = (
                    "Done! Congratulations on your new bot. You will find it at t.me/synthetic_bot. "
                    "Use this token to access the HTTP API: 123:synthetic-first" + delimiter
                    + "Use this token to access the HTTP API: " + synthetic_token(123450, "a"))
                op = "duplicate-create-" + delimiter
                result = await self.call("bot_create", op, username="synthetic_bot", name="Synthetic")
                self.assertEqual(result.get("error", {}).get("kind"), "bot_creation_unconfirmed")
                self.assertEqual(result["outcome"], "outcome_unknown")
                self.assertFalse((self.state / "probe.token").exists())
                self.assertFalse(token_stage_path(self.state / "probe.token", op).exists())
                actions = list(self.provider.actions)
                self.assertEqual(await self.call("bot_create", op, username="synthetic_bot", name="Synthetic"),
                                 result)
                self.assertEqual(self.provider.actions, actions)
                # Reset only the synthetic provider's newly created remote bot
                # between independent subcases (no live operations).
                self.provider.bots.clear()
                self.provider.tokens.clear()

    async def test_duplicate_explicit_rotation_fields_cannot_be_selected(self):
        old = self.token()
        new = synthetic_token(self.provider.bots["synthetic_bot"], "b")
        self.provider.overrides["revoke"] = (
            "Your token was replaced with a new one. You can use this token to access HTTP API:\n"
            + new + "\nUse this token to access the HTTP API: 456:synthetic-second.")
        result = await self.call("bot_rotate", "duplicate-rotation")
        self.assertEqual(result.get("error", {}).get("kind"), "bot_rotation_unconfirmed")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(read_token(self.state / "probe.token"), old)
        self.assertFalse(token_stage_path(self.state / "probe.token", "duplicate-rotation").exists())
        self.assertEqual(await self.call("bot_rotate", "duplicate-rotation"), result)
        self.assertEqual(self.provider.actions.count(("BotFather", "/revoke")), 1)

    async def test_known_short_credential_projection_preserves_native_comparison(self):
        with patch("fixture_lifecycle.synthetic_token",
                   side_effect=lambda number, letter: str(number) + ":" + letter * 12):
            created = await self.call("bot_create", "known-create",
                                      username="synthetic_bot", name="Synthetic")
        self.assertTrue(created["ok"], created)
        token = read_token(self.state / "probe.token")
        ordinary = "12:34 UTC; ratio 1:2; account:main"
        provider_text = ordinary + "; fixture " + token
        self.provider.settings["synthetic_bot"]["Description"] = provider_text
        result = await self.call("bot_inspect")
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"]["settings"]["description"],
                         ordinary + "; fixture [redacted bot token]")
        commands = [{"command": "start", "description": provider_text}]
        # A synthetic known credential in another echoed parameter must
        # not enter the original intent or later result either.
        configured = await self.call("bot_configure", "known-configure",
                                     setting="commands", value=commands, language_code=token)
        self.assertTrue(configured["ok"], configured)
        self.assertEqual(self.provider.settings["synthetic_bot"]["Commands"], commands)
        self.assertEqual(configured["result"]["value"],
                         [{"command": "start", "description": ordinary + "; fixture [redacted bot token]"}])
        self.assertEqual(configured["intent"]["language_code"], "[redacted bot token]")
        self.assertEqual(configured["result"]["language_code"], "[redacted bot token]")
        self.assertNotIn(token, encode(self.core.journal.db.execute(
            "SELECT response,intent FROM operations").fetchall()))
        self.assertEqual(await self.call("bot_configure", "known-configure", setting="commands",
                                         value=commands, language_code=token), configured)
        self.assertEqual(self.provider.actions.count(("setMyCommands", "synthetic_bot")), 1)

    async def test_account_identity_without_target_and_network(self):
        result = await self.core.dispatch("account_identity", {"network":"main","account":"alice"})
        self.assertEqual(result, {"ok": True, "result": {"user_id": 101}})
        result = await self.core.dispatch("account_identity", {"network":"test","account":"alice"})
        self.assertEqual(result["error"]["kind"], "account_network_mismatch")
        self.assertFalse(self.provider.actions)

    async def test_test_network_unverified_botfather_lifecycle(self):
        await self.core.close()
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        data["accounts"]["alice"]["network"] = "test"
        private_write(path, data)
        self.core = self.make_core()
        client = self.core.sessions["alice"].client
        client.entity.verified = False
        # The provider resolves the exact canonical username on Test Network.
        # The observed Test service ID is not embedded in the implementation.
        create = await self.call("bot_create", "test-create", network="test",
                                 username="synthetic_bot", name="Synthetic")
        self.assertTrue(create["ok"], create)
        self.assertTrue((await self.call("bot_rotate", "test-rotate", network="test"))["ok"])
        self.assertTrue((await self.call("bot_delete", "test-delete", network="test"))["ok"])
        self.assertEqual(client.resolution_calls, ["BotFather"] * 3)
        self.assertTrue(all(network == "test" for network, _ in self.provider.calls))
        self.assertEqual(await self.call("bot_create", "test-create", network="test",
                                         username="synthetic_bot", name="Synthetic"), create)
        self.assertEqual(client.resolution_calls, ["BotFather"] * 3)

    async def test_main_network_still_requires_verified_botfather(self):
        client = self.core.sessions["alice"].client
        client.entity.verified = False
        result = await self.call("bot_create", "main-unverified",
                                 username="synthetic_bot", name="Synthetic")
        self.assertEqual(result["error"]["kind"], "unexpected_botfather_identity")
        self.assertFalse(self.provider.actions)
        self.assertFalse(client.resolution_calls)

    async def test_test_network_rejects_inconsistent_or_suspicious_botfather(self):
        await self.core.close()
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        data["accounts"]["alice"]["network"] = "test"
        private_write(path, data)
        self.core = self.make_core()
        client = self.core.sessions["alice"].client
        good = dict(id=900, bot=True, username="BotFather", verified=False)
        cases = [
            ("non-user-peer", types.PeerChannel(900), [types.User(**good)]),
            ("wrong-peer", types.PeerUser(901), [types.User(**good)]),
            ("duplicate-peer", types.PeerUser(900), [types.User(**good), types.User(**good)]),
            ("empty-user", types.PeerUser(900), [types.UserEmpty(900)]),
        ]
        for field, value in (("bot", False), ("username", "AnotherBot"),
                             ("deleted", True), ("scam", True), ("fake", True)):
            cases.append((field, types.PeerUser(900), [types.User(**{**good, field: value})]))
        for name, peer, users in cases:
            with self.subTest(name=name):
                client.resolved = types.contacts.ResolvedPeer(peer=peer, chats=[], users=users)
                result = await self.call("bot_create", "test-bad-" + name, network="test",
                                         username="synthetic_bot", name="Synthetic")
                self.assertEqual(result["error"]["kind"], "unexpected_botfather_identity")
                self.assertFalse(self.provider.actions)
                self.assertFalse((self.state / "probe.token").exists())
        self.assertEqual(client.resolution_calls, ["BotFather"] * len(cases))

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
        self.assertEqual(result["error"]["readback_error"]["provider_code"], 429)
        self.assertEqual(result["error"]["readback_error"]["kind"], "provider_rejected")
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
        self.assertEqual(result["intent"]["credential"], {
            "destination": str(self.state / "probe.token"), "staged": str(stage)})
        self.assertNotIn(read_token(stage), encode(result))
        await self.reconfigure_token("relocated.token")
        self.assertEqual(await self.call("operation", "interrupted"), result)
        self.assertEqual(await self.call("bot_create", "interrupted", username="synthetic_bot", name="Synthetic"), result)
        self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/newbot")]), 1)
        self.assertTrue(Path(result["intent"]["credential"]["staged"]).exists())
        self.assertFalse((self.state / "relocated.token").exists())
        # Operator-managed recovery can publish the verified credential at
        # the new location without reinterpreting the old durable result.
        await self.reconfigure_token("relocated.token", move_from=stage)
        self.assertTrue((await self.call("bot_inspect"))["ok"])
        self.assertEqual(await self.call("operation", "interrupted"), result)

    async def reconfigure_token(self, filename, *, move_from=None):
        await self.core.close()
        self.core = None
        if move_from is not None:
            move_from.rename(self.state / filename)
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        data["accounts"]["alice"]["targets"]["probe"]["token_file"] = filename
        candidate = self.state / "candidate.json"
        private_write(candidate, data)
        configure(self.state, candidate)
        self.core = self.make_core()

    async def test_rotation_recovery_retains_original_locator_after_registry_edit(self):
        old = self.token()
        with patch("telyx.lifecycle.os.replace", side_effect=OSError("synthetic")):
            result = await self.call("bot_rotate", "rotation-interrupted")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["progress"], "rotation_verified")
        stage = token_stage_path(self.state / "probe.token", "rotation-interrupted")
        new = read_token(stage)
        association = {"destination": str(self.state / "probe.token"), "staged": str(stage)}
        self.assertEqual(result["intent"]["credential"], association)
        self.assertNotIn(old, encode(result))
        self.assertNotIn(new, encode(result))
        await self.reconfigure_token("new-location.token")
        self.assertEqual(await self.call("operation", "rotation-interrupted"), result)
        self.assertEqual(await self.call("bot_rotate", "rotation-interrupted"), result)
        self.assertEqual(read_token(Path(association["staged"])), new)
        self.assertFalse((self.state / "new-location.token").exists())
        self.assertFalse((await self.call("bot_inspect"))["ok"])
        await self.reconfigure_token("new-location.token", move_from=stage)
        self.assertTrue((await self.call("bot_inspect"))["ok"])
        self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/revoke")]), 1)
        self.assertEqual(await self.call("operation", "rotation-interrupted"), result)
        self.assertNotIn(new, encode(self.core.journal.db.execute("SELECT response,intent FROM operations").fetchall()))

    async def test_confirmed_credential_publication_replays_historically_after_relocation(self):
        result = await self.call("bot_create", "created", username="synthetic_bot", name="Synthetic")
        self.assertTrue(result["ok"], result)
        original_path = self.state / "probe.token"
        self.assertEqual(result["intent"]["credential"]["destination"], str(original_path))
        await self.reconfigure_token("new-location.token", move_from=original_path)
        self.assertTrue((await self.call("bot_inspect"))["ok"])
        self.assertEqual(await self.call("bot_create", "created", username="synthetic_bot", name="Synthetic"), result)
        self.assertEqual(result["result"]["credential_basis"], "historical")
        self.assertFalse(original_path.exists())
        self.assertEqual(len([a for a in self.provider.actions if a == ("BotFather", "/newbot")]), 1)

    async def test_delayed_explicit_reply_from_earlier_dialogue_cannot_advance(self):
        self.provider.reply_overrides["/newbot"] = 1
        result = await self.call("bot_create", "stale", username="synthetic_bot", name="Synthetic")
        self.assertEqual(result["error"]["kind"], "botfather_reply_mismatch")
        self.assertEqual(result["progress"], "create_command_intent")
        self.assertEqual(self.provider.actions, [("BotFather", "/newbot")])
        self.assertEqual(await self.call("bot_create", "stale", username="synthetic_bot", name="Synthetic"), result)

    async def test_intervening_provider_message_stops_before_next_input(self):
        self.provider.changed_dialogue = True
        result = await self.call("bot_create", "changed", username="synthetic_bot", name="Synthetic")
        self.assertEqual(result["error"]["kind"], "botfather_dialogue_changed")
        self.assertEqual(self.provider.actions, [("BotFather", "/newbot")])

    async def test_other_action_prompt_without_keyboard_cannot_select_target(self):
        self.token()
        self.provider.omit_selection_keyboard = True
        self.provider.overrides["/revoke"] = "Choose a bot to delete."
        rotate = await self.call("bot_rotate", "wrong-dialogue")
        self.assertEqual(rotate["error"]["kind"], "unexpected_botfather_selection")
        self.assertNotIn(("BotFather", "@synthetic_bot"), self.provider.actions)
        self.assertEqual(rotate["progress"], "revoke_command_intent")
        self.provider.overrides["/deletebot"] = "Choose a bot to generate a new token. Warning: your old token will stop working."
        delete = await self.call("bot_delete", "other-dialogue")
        self.assertEqual(delete["error"]["kind"], "unexpected_botfather_selection")
        self.assertNotIn(("BotFather", "@synthetic_bot"), self.provider.actions)

    async def test_ambiguous_confirmation_does_not_delete(self):
        token = self.token()
        self.provider.overrides["deletebot"] = (
            "OK, you selected @unrelated_bot. Are you sure? Do not delete @synthetic_bot.")
        result = await self.call("bot_delete", "ambiguous")
        self.assertEqual(result["error"]["kind"], "bot_delete_target_unconfirmed")
        self.assertEqual(self.provider.confirmation_effects, 0)
        self.assertIn(token, self.provider.tokens)

    async def test_negative_terminal_response_not_confirmed_even_if_token_revoked(self):
        token = self.token()
        self.provider.overrides["confirm"] = "Not done. The bot could not be deleted."
        result = await self.call("bot_delete", "negative")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["error"]["kind"], "bot_deletion_unconfirmed")
        self.assertEqual(result["progress"], "delete_confirmation_intent")
        self.assertEqual(self.provider.confirmation_effects, 1)
        self.assertEqual(read_token(self.state / "probe.token"), token)
        self.assertEqual(await self.call("bot_delete", "negative"), result)
        self.assertEqual(self.provider.confirmation_effects, 1)

    async def test_unrelated_terminal_response_not_confirmed(self):
        token = self.token()
        self.provider.overrides["confirm"] = "Success! Name updated. /help"
        result = await self.call("bot_delete", "unrelated-terminal")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["error"]["kind"], "bot_deletion_unconfirmed")
        self.assertEqual(read_token(self.state / "probe.token"), token)
        self.assertEqual(self.provider.confirmation_effects, 1)

    async def test_changed_dialogue_before_inline_confirmation_cannot_delete(self):
        token = self.token()
        self.provider.inline_confirmation = True
        self.provider.changed_dialogue = "confirm"
        result = await self.call("bot_delete", "changed-confirmation")
        self.assertEqual(result["error"]["kind"], "botfather_dialogue_changed")
        self.assertEqual(result["progress"], "deletebot_target_intent")
        self.assertEqual(self.provider.confirmation_effects, 0)
        self.assertIn(token, self.provider.tokens)

    async def test_creation_success_requires_token_in_expected_field(self):
        self.provider.overrides["username"] = (
            "Done! Congratulations on your new bot. You will find it at t.me/synthetic_bot. "
            "Do not use this token to access the HTTP API: " + synthetic_token(123456, "s"))
        result = await self.call("bot_create", "unconfirmed-token-field",
                                 username="synthetic_bot", name="Synthetic")
        self.assertEqual(result["error"]["kind"], "bot_creation_unconfirmed")
        self.assertFalse((self.state / "probe.token").exists())
        self.assertEqual(list(self.state.glob(".telyx-token-*")), [])

    async def test_inline_confirmation_with_explicit_reply(self):
        self.token()
        self.provider.inline_confirmation = True
        self.provider.explicit_reply = True
        result = await self.call("bot_delete", "inline")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.provider.confirmation_effects, 1)
        self.assertIn(("BotFather", "inline confirmation"), self.provider.actions)
        self.assertNotIn(("BotFather", CONFIRM_DELETE), self.provider.actions)

    async def test_explicit_text_confirmation_without_keyboard(self):
        self.token()
        self.provider.text_confirmation = True
        self.provider.omit_selection_keyboard = True
        result = await self.call("bot_delete", "text")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.provider.confirmation_effects, 1)
        self.assertIn(("BotFather", CONFIRM_DELETE), self.provider.actions)

    async def test_current_provider_username_prompt_with_premium_suffix_explanation(self):
        self.provider.overrides["name"] = (
            "Good. Now let's choose a username for your bot. It must end in `bot`. "
            "Like this, for example: TetrisBot or tetris_bot. "
            "With Telegram Premium, it can also end in 'agent', 'ai', 'app' or 'game'.")
        result = await self.call("bot_create", "current-english-prompt",
                                 username="synthetic_bot", name="Synthetic")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["progress"], "creation_verified")

    async def test_username_prompt_for_other_stage_does_not_advance(self):
        self.provider.overrides["name"] = "Could not change the username of this bot."
        result = await self.call("bot_create", "unexpected", username="synthetic_bot", name="Synthetic")
        self.assertEqual(result["error"]["kind"], "unexpected_botfather_username_prompt")
        self.assertEqual(result["progress"], "create_name_intent")
        self.assertEqual(self.provider.actions, [("BotFather", "/newbot"), ("BotFather", "Synthetic")])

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
                                lifecycle_intent("bot_create", req, self.core.accounts["alice"].targets["probe"]),
                                account_only=True)
        self.core.journal.progress("pending", "create_username_intent")
        await self.core.close()
        self.core = self.make_core()
        result = await self.call("operation", "pending")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["progress"], "create_username_intent")
        self.assertEqual(result["intent"]["credential"]["destination"], str(self.state / "probe.token"))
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
        async def slow_prepare(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 1:
                started.set()
                await release.wait()
            return await real_prepare(*args, **kwargs)
        with patch.object(self.core.lifecycle, "prepare", side_effect=slow_prepare):
            delayed = asyncio.create_task(self.call("bot_create", "same", username="synthetic_bot", name="Synthetic"))
            try:
                await asyncio.wait_for(started.wait(), 2)
                first = await self.call("bot_create", "same", username="synthetic_bot", name="Synthetic")
            finally:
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


class BotFatherDeliveryTests(LifecycleFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.core.close()
        path=self.state/"config.json"
        data=json.loads(path.read_text())
        for alias in ("alice","bob"):
            data["accounts"][alias]["targets"]["father"]={"username":"BotFather","bot_id":900}
            data["accounts"][alias]["ai_access"]={"mode":"full_management"}
        private_write(path,data)
        self.core=Core(self.state,adapter=lambda *args: DeliverySession(self.provider,*args))
        self.core.lifecycle.api=self.provider.api
        self.token("other_bot","other.token")

    async def wait_reserved(self,task,op):
        async with asyncio.timeout(2):
            while op not in self.core.mutations:
                if task.done():
                    self.fail(str(task.result()))
                await asyncio.sleep(0)

    async def test_both_delivery_paths_share_real_lifecycle_conversation_lock(self):
        self.provider.release.clear()
        lifecycle=asyncio.create_task(self.call("bot_create","create",username="synthetic_bot",
                                               name="Synthetic"))
        queued=[]
        try:
            await asyncio.wait_for(self.provider.entered.wait(),2)
            for op,extra in (("plain",{}),("native",{"silent":True})):
                task=asyncio.create_task(self.call("send",op,account="bob",target="father",
                                                   text=op,**extra))
                queued.append(task)
                await self.wait_reserved(task,op)
            # A distinct peer remains independently usable while the
            # actor/network's BotFather conversation is occupied.
            other=await asyncio.wait_for(self.call("send","other",target="other",text="unrelated"),2)
            self.assertTrue(other["ok"],other)
            self.assertFalse(any(a[0] in ("ordinary","native") and a[1]==900
                                 for a in self.provider.actions))
        finally:
            self.provider.release.set()
            results=await asyncio.gather(lifecycle,*queued)
        for result in results:
            self.assertTrue(result["ok"],result)
        effects=list(self.provider.actions)
        self.assertGreater(effects.index(("ordinary",900,"plain")),
                           effects.index(("BotFather","synthetic_bot")))
        self.assertGreater(effects.index(("native",900,"native")),
                           effects.index(("BotFather","synthetic_bot")))
        for op,extra in (("plain",{}),("native",{"silent":True})):
            result=await self.call("send",op,account="bob",target="father",text=op,**extra)
            self.assertTrue(result["ok"],result)
        self.assertEqual(self.provider.actions,effects)

    async def test_cancelled_caller_retains_single_durable_delivery(self):
        self.provider.release.clear()
        lifecycle=asyncio.create_task(self.call("bot_create","create",username="synthetic_bot",
                                               name="Synthetic"))
        try:
            await asyncio.wait_for(self.provider.entered.wait(),2)
            delivery=asyncio.create_task(self.call("send","cancelled-caller",account="bob",
                                        target="father",text="queued",silent=True))
            await self.wait_reserved(delivery,"cancelled-caller")
            delivery.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await delivery
            self.assertNotIn(("native",900,"queued"),self.provider.actions)
        finally:
            self.provider.release.set()
            result=await lifecycle
        self.assertTrue(result["ok"],result)
        async with asyncio.timeout(2):
            while "cancelled-caller" in self.core.mutations:
                await asyncio.sleep(0)
        replay=await self.call("send","cancelled-caller",account="bob",target="father",
                               text="queued",silent=True)
        self.assertTrue(replay["ok"],replay)
        self.assertEqual(self.provider.actions.count(("native",900,"queued")),1)

    async def test_native_delivery_wait_revalidates_authority_and_never_repeats(self):
        self.provider.release.clear()
        lifecycle=asyncio.create_task(self.call("bot_create","create",username="synthetic_bot",
                                               name="Synthetic"))
        try:
            await asyncio.wait_for(self.provider.entered.wait(),2)
            delivery=asyncio.create_task(self.call("send","native-revoked",account="bob",
                                        target="father",text="revoked",silent=True))
            await self.wait_reserved(delivery,"native-revoked")
            r=await self.core.dispatch("operator_access_set",{
                "network":"main","account":"bob","expected":{"mode":"full_management"},
                "grant":{"mode":"read_only"}},trusted_caller="operator")
            self.assertTrue(r["ok"],r)
        finally:
            self.provider.release.set()
            created=await lifecycle
        self.assertTrue(created["ok"],created)
        denied=await delivery
        self.assertFalse(denied["ok"],denied)
        self.assertIn("authority_method_denied",json.dumps(denied))
        self.assertNotIn(("native",900,"revoked"),self.provider.actions)
        r=await self.core.dispatch("operator_access_set",{
            "network":"main","account":"bob","expected":{"mode":"read_only"},
            "grant":{"mode":"full_management"}},trusted_caller="operator")
        self.assertTrue(r["ok"],r)
        replay=await self.call("send","native-revoked",account="bob",target="father",
                               text="revoked",silent=True)
        self.assertFalse(replay["ok"],replay)
        self.assertNotIn(("native",900,"revoked"),self.provider.actions)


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
    def test_private_credential_shape_and_contextual_redaction(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "token"
            for token in ("42:synthetic-short", "123456789012:" + "s" * 80):
                with self.subTest(length=len(token)):
                    stage_token(path, token)
                    self.assertEqual(read_token(path), token)
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                    path.unlink()
                    for text in (
                        "Use this token to access the HTTP API:\n" + token,
                        "Your token was replaced with a new one. You can use this token to access HTTP API:\n" + token,
                        "https://api.telegram.org/bot" + token + "/test/getMe",
                        "https://api.telegram.org/bot" + token.replace(":", "%3A") + "/getMe",
                    ):
                        self.assertTrue(contains_token(text))
                        self.assertNotIn(token, redact(text))
                        self.assertNotIn(token.replace(":", "%3A"), redact(text))
            with self.assertRaises(TelyxError):
                stage_token(path, "not-a-credential")
        ordinary = "12:34 UTC; ratio 1:2; account:main; bot token count: 2"
        self.assertFalse(contains_token(ordinary))
        self.assertEqual(redact(ordinary), ordinary)

    def test_identified_values_project_across_fields_and_preserve_ordinary_keys(self):
        token = "42:synthetic-short"
        label = "[redacted bot token]"
        value = {
            token: token.replace(":", "%3a"),
            label: "ordinary data",
            "nested": ["12:34 UTC", "ratio 1:2", "Bot token: " + token,
                       {"echo": token + " / " + token}],
        }
        projected = redact_json(value)
        self.assertNotIn(token, encode(projected))
        self.assertNotIn(token.replace(":", "%3a"), encode(projected))
        self.assertEqual(projected[label], "ordinary data")
        self.assertEqual(projected[label + " #2"], label)
        self.assertEqual(projected["nested"][:2], value["nested"][:2])
        self.assertEqual(projected["nested"][3]["echo"], label + " / " + label)
        self.assertEqual(redact_json(projected), projected)
        self.assertIn(token, value)
        self.assertEqual(redact("Repeated " + token + "; Bot token: " + token),
                         "Repeated " + label + "; Bot token: " + label)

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
