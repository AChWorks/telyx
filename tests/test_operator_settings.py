# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Operator forms use the actual Core with synthetic provider boundaries."""
import asyncio
import hashlib
import json
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from telyx.artifacts import BUFFER
from telyx.bot_settings import Features, SETTINGS
from telyx.config import TelyxError
from telyx.core import Core
from telyx.operator import Operator
from telyx.operator_settings import BotSettingsMenu, LABELS
from telyx.terminal import Back
from fixture_core import config, private_write
from fixture_bot_settings import ExtendedProvider
from fixture_lifecycle import LifecycleSession
from fixture_terminal import scripted


class OperatorSettingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        config(self.state)
        self.providers = {net: ExtendedProvider() for net in ("main", "test")}
        data = json.loads((self.state / "config.json").read_text())
        for alias, net in (("alice", "main"), ("bob", "test")):
            target = data["accounts"][alias]["targets"]["probe"]
            target.update(token_file=alias + ".token", webhook_secret_file=alias + ".secret")
            for name, value in ((target["token_file"], self.providers[net].add("synthetic_bot")),
                                (target["webhook_secret_file"], "synthetic_secret_" + net)):
                file = self.state / name
                file.write_text(value)
                file.chmod(0o600)
        private_write(self.state / "config.json", data)
        self.runner = asyncio.Runner()
        self.addCleanup(self.runner.close)
        self.core = Core(self.state, adapter=lambda account, *args:
                         LifecycleSession(self.providers[account.network], account, *args))
        self.core.lifecycle.api = lambda token, network, timeout: self.providers[network].api(token, network, timeout)
        self.addCleanup(self.close_core)
        self.calls = []
        self.op = Operator(self.state, invoke=self.invoke)
        # The provider/owner is already instantiated for these form tests;
        # no second process may be started by the terminal.
        self.op.ready = Mock()

    def close_core(self):
        if self.core is not None:
            self.runner.run(self.core.close())
            self.core = None

    def invoke(self, method, payload):
        self.calls.append((method, payload))
        return self.runner.run(self.core.dispatch(method, payload))

    def menu(self, text, net="main"):
        self.op.scope = {"network": net, "account": "alice" if net == "main" else "bob", "target": "probe"}
        self.op.terminal, out = scripted(text)
        return BotSettingsMenu(self.op), out

    def assert_confirmed(self):
        result = self.invoke("operation", self.op.last_operation)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["outcome"], "confirmed")
        return result

    def test_artifact_staging_retry_and_failure_without_effect(self):
        path = self.state / "fixture.bin"
        path.write_bytes(b"x" * (BUFFER + 10))
        self.menu("")
        original = self.op.stage_local_file(path)
        self.assertEqual(self.op.stage_local_file(path), original)
        path.write_bytes(b"")
        empty = self.op.stage_local_file(path)
        self.assertEqual(empty["size"], 0)
        self.op.terminal, _ = scripted("\n")
        self.op.invoke = Mock(return_value={"ok": False, "error": {"kind": "artifact_integrity_mismatch"}})
        with self.assertRaises(Back):
            self.op.stage_local_file(path)
        self.assertEqual(self.op.invoke.call_count, 1)
        self.assertEqual(self.op.invoke.call_args.args[0], "artifact_put")
        self.assertFalse(self.providers["main"].requests)

    def test_provider_failure_retains_recovery_locator(self):
        provider = self.providers["main"]
        provider.ignore_feature = "can_join_groups"
        names = list(Features.model_fields)
        count = len(names) + 1
        index = names.index("can_join_groups") + 1
        menu, out = self.menu(f"6\n{index}\n2\n{count + 1}\n1\n\n")
        menu.configure()
        self.assertIn("Result is not confirmed", out.getvalue())
        result = self.invoke("operation", self.op.last_operation)
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(len(provider.requests), 1)
        records, invalid = self.op.recovery.records("operation")
        self.assertFalse(invalid)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0][1]["operation_id"], self.op.last_operation["operation_id"])

    def test_setting_family_coverage(self):
        self.assertEqual(set(LABELS), set(SETTINGS))

    def test_webhook_form_both_networks_queue_and_secret_preserved(self):
        # All endpoint and provider behavior is synthetic, not a live test.
        for net in ("main", "test"):
            with self.subTest(network=net):
                menu, out = self.menu("2\nhttps://example.invalid/fixture\n2\n25\n\n3\nmessage, callback_query\n1\n1\n1\n1\n\n", net)
                menu.webhook()
                result = self.assert_confirmed()
                provider = self.providers[net]
                self.assertEqual(provider.requests[-1], ("setWebhook", {
                    "url": "https://example.invalid/fixture", "max_connections": 25,
                    "allowed_updates": ["message", "callback_query"],
                    "drop_pending_updates": False, "secret_token": "synthetic_secret_" + net,
                }))
                self.assertEqual(result["result"]["value"]["pending_update_count"], 2)
                self.assertNotIn("synthetic_secret_", out.getvalue())
                menu, out = self.menu("3\n1\n1\n\n", net)
                menu.webhook()
                self.assertFalse(self.assert_confirmed()["result"]["value"]["configured"])
                self.assertEqual(provider.webhook["pending_update_count"], 2)
        self.assertEqual([len(p.requests) for p in self.providers.values()], [2, 2])

    def test_webhook_diagnostics_cancel_and_explicit_queue_drop(self):
        provider = self.providers["main"]
        provider.webhook.update(last_error_date=1700000000,
                                last_error_message="Synthetic HTTP 503")
        menu, out = self.menu("4\n\n")
        menu.webhook()
        self.assertIn("Synthetic HTTP 503", out.getvalue())
        self.assertIn("pending_update_count", out.getvalue())
        self.assertFalse(provider.requests)
        menu, _ = self.menu("3\n2\n2\n")
        menu.webhook()
        self.assertFalse(provider.requests)
        menu, _ = self.menu("3\n2\n1\n\n")
        menu.webhook()
        self.assert_confirmed()
        self.assertEqual(provider.webhook["pending_update_count"], 0)

    def test_webhook_reference_changes_local_registry_only(self):
        path = self.state / "alternate.secret"
        path.write_text("synthetic_alternate")
        path.chmod(0o600)
        before = json.loads((self.state / "config.json").read_text())
        self.close_core()
        menu, out = self.menu("5\n2\nalternate.secret\n1\n", "test")
        menu.webhook()
        self.assertFalse(self.providers["test"].requests)
        after = json.loads((self.state / "config.json").read_text())
        before["accounts"]["bob"]["targets"]["probe"]["webhook_secret_file"] = str(path)
        self.assertEqual(before, after)
        self.assertTrue(path.is_file())
        self.assertNotIn("synthetic_alternate", out.getvalue())

    def test_token_destination_offline_via_bot_menu(self):
        self.close_core()
        self.op.ready = Mock(side_effect=AssertionError("Reference change requires no active Core"))
        menu, out = self.menu("3\n2\n3\nnew-token-file\n1\n0\n0\n", "test")
        self.op.bots()
        data = json.loads((self.state / "config.json").read_text())
        self.assertEqual(data["accounts"]["bob"]["targets"]["probe"]["token_file"], str(self.state / "new-token-file"))
        self.assertFalse((self.state / "new-token-file").exists())
        self.assertTrue((self.state / "bob.token").exists())
        self.assertIn("Private bot token reference", out.getvalue())
        self.assertFalse(self.providers["test"].requests)

    def test_general_settings_localization_and_guided_commands(self):
        menu, _ = self.menu("1\n\nUpdated name\n1\n\n")
        menu.configure()
        self.assertEqual(self.assert_confirmed()["result"]["value"], "Updated name")
        menu, _ = self.menu("4\nfa\n5\n1\nstart\nStart here\n1\n2\n1\n\n")
        menu.configure()
        result = self.assert_confirmed()["result"]
        self.assertEqual(result["selector"]["scope"], {"type": "chat", "chat_id": 101})
        self.assertEqual(result["language_code"], "fa")
        self.assertEqual(result["value"], [{"command": "start", "description": "Start here"}])
        menu, _ = self.menu("4\nfa\n5\n1\npreview\nPreview privately\n2\n2\n1\n\n")
        menu.configure()
        self.assertEqual(self.assert_confirmed()["result"]["value"],
                         [{"command":"preview","description":"Preview privately","is_ephemeral":True}])

    def test_mini_app_and_native_feature_patch(self):
        menu, _ = self.menu("5\n2\n3\nOpen\nhttps://example.invalid/app\n1\n\n")
        menu.configure()
        self.assertEqual(self.assert_confirmed()["result"]["selector"], {"chat_id": 101})
        provider = self.providers["main"]
        self.assertNotIn(None, provider.menus)
        # One adaptive observed boolean, preserving all other native flags.
        count = len(Features.model_fields)
        menu, _ = self.menu(f"6\n{count + 1}\n2\n{count + 2}\n1\n\n")
        menu.configure()
        self.assert_confirmed()
        self.assertFalse(provider.flags["supports_future_feature"])
        self.assertTrue(provider.flags["can_join_groups"])

    def test_native_feature_nonboolean_inputs_and_profile_remove(self):
        names = list(Features.model_fields)
        mode = names.index("callback_query_mode") + 1
        placeholder = names.index("inline_query_placeholder") + 1
        denominator = names.index("inline_feedback_share_denominator") + 1
        menu, out = self.menu(f"6\n{mode}\n3\n{placeholder}\nSearch\n{denominator}\n-1\n10\n{len(names)+2}\n1\n\n")
        menu.configure()
        result = self.assert_confirmed()
        value = result["result"]["value"]
        self.assertEqual(value["callback_query_mode"], "inline")
        self.assertEqual(value["inline_query_placeholder"], "Search")
        self.assertEqual(value["inline_feedback_share_denominator"], 10)
        self.assertIn("Enter a number of at least 0", out.getvalue())
        path = self.state / "fixture-video.mp4"
        path.write_bytes(b"synthetic-video")
        menu, _ = self.menu(f"8\n2\n{path}\n1.5\n1\n\n")
        menu.configure()
        self.assert_confirmed()
        self.assertEqual(self.providers["main"].file_requests[-1][4]["photo"]["main_frame_timestamp"], 1.5)
        menu, _ = self.menu("8\n3\n1\n\n")
        menu.configure()
        self.assertIsNone(self.assert_confirmed()["result"]["value"]["current"])

    def test_default_rights_patch_preserves_other_rights(self):
        menu, _ = self.menu("7\n1\n2\n1\n5\n1\n\n")
        menu.configure()
        self.assert_confirmed()
        rights = self.providers["main"].rights
        self.assertTrue(rights[False]["can_manage_chat"])
        self.assertTrue(rights[False]["can_future_right"])
        self.assertFalse(rights[False]["is_anonymous"])

    def test_profile_photo_staged_via_artifact_and_verified(self):
        path = self.state / "fixture.jpg"
        path.write_bytes(b"synthetic" * (BUFFER // 9 + 3))
        menu, _ = self.menu(f"8\n1\n{path}\n1\n\n")
        menu.configure()
        result = self.assert_confirmed()
        self.assertEqual(result["result"]["verification"]["profile"], "acknowledged_current_photo_changed")
        uploads = [args for method, args in self.calls if method == "artifact_put"]
        self.assertGreater(len(uploads), 1)
        self.assertEqual(uploads[0]["artifact"], {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                                    "size": path.stat().st_size})
        self.assertEqual(self.providers["main"].file_requests[0][3], path.read_bytes())

    def test_certificate_validation_and_upload(self):
        path = self.state / "certificate.pem"
        path.write_bytes(b"-----BEGIN CERTIFICATE-----\nYWJj\n-----END CERTIFICATE-----\n")
        menu, _ = self.menu(f"2\nhttps://example.invalid/fixture\n1\n2\n2\n{path}\n1\n1\n\n")
        menu.webhook()
        self.assert_confirmed()
        self.assertEqual(self.providers["main"].file_requests[0][0:3], ("setWebhook", "certificate", "certificate.pem"))
        self.assertEqual(self.providers["main"].file_requests[0][3], path.read_bytes())
        path.write_bytes(b"-----BEGIN PRIVATE KEY-----\nYWJj\n-----END PRIVATE KEY-----\n")
        before = len(self.calls)
        menu, _ = self.menu(f"2\nhttps://example.invalid/fixture\n1\n2\n2\n{path}\n1\n1\n")
        with self.assertRaisesRegex(TelyxError, "public_certificate_required"):
            menu.webhook()
        self.assertFalse(any(m == "artifact_put" or m == "bot_configure" for m, _ in self.calls[before:]))

    def test_short_terminal_confirmation_keeps_scope_and_consequence(self):
        self.op.scope = {"network": "test", "account": "bob", "target": "probe"}
        terminal, out = scripted("2\n", tty=True, columns=40, rows=10)
        self.op.terminal = terminal
        for _ in range(10):
            terminal.line("Previous form content")
        self.assertFalse(BotSettingsMenu(self.op).confirm("Discard pending updates?"))
        rendered = " ".join(re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", out.getvalue()).split())
        self.assertIn("Discard pending updates?", rendered)
        self.assertIn("test / bob / probe", rendered)

    def test_scope_and_cancel_no_write(self):
        menu, _ = self.menu("5\n2\n3\nOpen\nhttps://example.invalid/fixture\n2\n", "test")
        menu.configure()
        self.assertFalse(any(method == "bot_configure" for method, _ in self.calls))
        self.assertFalse(self.providers["main"].requests)
        self.assertFalse(self.providers["test"].requests)


class ChatMenuTests(unittest.TestCase):
    def test_reply_edit_delete_payloads_and_cancel(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            config(state)
            t, _ = scripted("2\n2\n17\nA reply\n3\n18\nChanged text\n4\n19\n2\n2\n4\n20\n1\n1\n0\n0\n")
            op = Operator(state, t)
            op.scope = {"network": "test", "account": "bob", "target": "probe"}
            op.snapshot = Mock()
            op.ready = Mock()
            op.perform = Mock()
            op.chat()
            self.assertEqual([(c.args[0], c.args[1]) for c in op.perform.call_args_list], [
                ("send", {"reply_to": 17, "text": "A reply"}),
                ("edit_message", {"message_id": 18, "text": "Changed text"}),
                ("delete_message", {"message_id": 20, "revoke": False}),
            ])
