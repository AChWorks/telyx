# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

from contextlib import closing
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from telethon import errors

from telyx.config import TelyxError, configure
from telyx.enrollment import enroll_main
from telyx.operator import Operator
from telyx.recovery import Recovery
from telyx.terminal import Back, Terminal, safe_text, wrap, cell_width
from test_core import private_write


class TTY(io.StringIO):
    def isatty(self):
        return True


def scripted(text, *, tty=False, columns=80, rows=24, env=None):
    stream = TTY if tty else io.StringIO
    output = stream()
    terminal = Terminal(stream(text), output,
                        env={"TERM": "xterm-256color"} if env is None else env,
                        size=lambda: os.terminal_size((columns, rows)))
    return terminal, output


class TerminalTests(unittest.TestCase):
    def test_input_recovery_and_screen_restore(self):
        t, output = scripted("wrong\n99\n2\n", tty=True)
        with t.screen():
            t.clear()
            self.assertEqual(t.choice(["One", "Two"]), 1)
        rendered = output.getvalue()
        self.assertEqual(rendered.count("Invalid choice"), 2)
        self.assertIn("\x1b[?1049h\x1b[2J\x1b[H", rendered)
        self.assertTrue(rendered.endswith("\x1b[0m\x1b[?1049l"))
        self.assertIn("\x1b[31m", rendered)

    def test_plain_no_color_safe_rendering_and_wrap(self):
        t, output = scripted("\n", tty=False, columns=18)
        malicious = "provider\x1b[2J\x9b31m\r\u202e text\n123456:abcdefghijklmnopqrstuvwxyz123456"
        with t.screen():
            t.show("Results", [malicious])
        rendered = output.getvalue()
        self.assertNotIn("\x1b", rendered)
        self.assertNotIn("\x9b", rendered)
        self.assertNotIn("\u202e", rendered)
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz123456", rendered)
        self.assertTrue(all(sum(map(cell_width, line)) <= 17 for line in wrap("Hello 世界 long sentence", 17)))
        t, output = scripted("0\n", tty=True, env={"TERM": "xterm", "NO_COLOR": ""})
        with t.screen():
            with self.assertRaises(Back):
                t.choice(["One"])
        self.assertNotIn("\x1b[1;36m", output.getvalue())
        self.assertIn("\x1b[?1049l", output.getvalue())

    def test_short_terminal_pages_and_previous_preserve_indices(self):
        t, output = scripted("n\np\n7\n", tty=True, columns=42, rows=12)
        def header():
            t.clear()
            t.line("Telyx | Main menu", "title")
            t.line("Core: Stopped")
            t.line("No target selected")
        with t.screen():
            header()
            self.assertEqual(t.choice([f"Action {i}" for i in range(1, 8)], redraw=header), 6)
        rendered = output.getvalue()
        self.assertIn("Showing 1-", rendered)
        self.assertGreaterEqual(rendered.count("Telyx | Main menu"), 3)

    def test_secret_entry_requires_a_tty(self):
        t, _ = scripted("do-not-echo\n")
        with self.assertRaisesRegex(ValueError, "trusted interactive terminal"):
            t.secret("Password")


class OperatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        private_write(self.state / "api.json", {"api_id": 1, "api_hash": "synthetic"})
        (self.state / "alice.session").touch(mode=0o600)

    def test_adoption_invalid_input_recovers_and_target_saved_offline(self):
        t, out = scripted(
            "bad\n1\n1\n1\nalice\n9\n1\nmissing.json\napi.json\napi.json\nalice.session\n"
            "0\n2\n1\n1\nprobe\nsynthetic_bot\n\n0\n7\n1\n1\n0\n")
        invoke = Mock(side_effect=AssertionError("Unexpected network or API invocation"))
        op = Operator(self.state, t, invoke=invoke)
        self.assertEqual(op.run(), 0)
        invoke.assert_not_called()
        registry = json.loads((self.state / "config.json").read_text())
        self.assertEqual(registry["accounts"]["alice"]["targets"], {"probe": {"username": "synthetic_bot"}})
        self.assertEqual(op.scope, {"network": "main", "account": "alice", "target": "probe"})
        self.assertIn("Invalid choice", out.getvalue())
        self.assertIn("required private file", out.getvalue())
        self.assertIn("ending in .session", out.getvalue())
        self.assertIn("Registry saved", out.getvalue())
        self.assertEqual((self.state / "alice.session").read_bytes(), b"")
        self.assertEqual(list(self.state.glob(".operator-config-*")), [])

    def test_registry_compare_and_swap_prevents_stale_replacement(self):
        registry = self.state / "config.json"
        private_write(registry, {"accounts": {}})
        old = registry.read_bytes()
        changed = {"accounts": {"alice": {"network": "main", "api_file": "api.json",
                        "session_file": "alice.session", "targets": {}}}}
        private_write(registry, changed)
        proposed = self.state / "proposal.json"
        private_write(proposed, {"accounts": {}})
        with self.assertRaisesRegex(TelyxError, "registry_changed"):
            configure(self.state, proposed, expected_config=old)
        self.assertEqual(json.loads(registry.read_text()), changed)

    def test_chat_scope_verbatim_send_callback_and_unknown_outcome(self):
        registry = {"accounts": {"alice": {"network": "main", "api_file": "api.json",
                            "session_file": "alice.session", "targets": {"probe": {"username": "synthetic_bot"}}}}}
        private_write(self.state / "config.json", registry)
        (self.state / "api.sock").touch()  # Synthetic service discovery only.
        scope = {"network": "main", "account": "alice", "target": "probe"}
        seen = []
        def invoke(method, payload):
            seen.append((method, payload))
            if method == "status":
                return {"ok": True, "accounts": {"alice": {"network": "main", "targets": ["probe"]}}}
            if method == "diagnostics":
                return {"ok": True, "result": {"connection": {"transport_connected": True}, "association": "historical"}}
            if method == "history":
                return {"ok": True, "result": [{"message_id": 12, "outgoing": False,
                        "text": "synthetic\x1b[2J", "buttons": [[{"row": 0, "column": 0,
                        "text": "Confirm", "callback_key": "v2:synthetic"}]]}]}
            if method == "capabilities":
                return {"ok": True, "result": {"replay": {"new_id_prefix": ""}}}
            if method == "send":
                return {"ok": False, "outcome": "outcome_unknown", "operation_id": payload["operation_id"],
                        "error": {"kind": "core_transport_unavailable"}}
            if method == "click":
                return {"ok": True, "outcome": "confirmed", "operation_id": payload["operation_id"]}
            raise AssertionError(method)
        t, out = scripted("7\n1\n1\n3\n2\n  /start  \n\n3\nnot-a-number\n0\n2\n9\n1\n\n0\n0\n")
        op = Operator(self.state, t, invoke=invoke)
        self.assertEqual(op.run(), 0)
        sends = [p for m,p in seen if m == "send"]
        clicks = [p for m,p in seen if m == "click"]
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0]["text"], "  /start  ")
        self.assertEqual(len(clicks), 1)
        self.assertEqual(clicks[0]["callback_key"], "v2:synthetic")
        self.assertEqual(clicks[0]["message_id"], 12)
        self.assertNotEqual(clicks[0]["operation_id"], sends[0]["operation_id"])
        for payload in sends + clicks:
            self.assertEqual({k: payload[k] for k in scope}, scope)
        rendered = out.getvalue()
        self.assertIn("Result is not confirmed", rendered)
        self.assertIn(sends[0]["operation_id"], rendered)
        self.assertIn("Enter a whole number", rendered)
        self.assertIn("Enter a number of at least 1", rendered)
        self.assertIn("Invalid choice", rendered)
        self.assertNotIn("\x1b", rendered)
        # The uncertain send does not prevent an independent confirmed
        # click, whose acknowledged result clears only its own reference.
        entries, invalid = Recovery(self.state).records("operation")
        self.assertEqual(invalid, 0)
        self.assertEqual([record for _, record in entries],
                         [{"kind": "operation", **scope, "operation_id": sends[0]["operation_id"]}])

    def test_real_menu_owned_core_scenario_and_cleanup(self):
        plan = self.state / "plan.json"
        plan.write_text(json.dumps({"run_id": "offline", "steps": [
            {"id": "check", "action": "assert", "args": {"actual": True, "equals": True}}
        ]}))
        t, out = scripted(f"6\n1\n4\n1\n{plan}\n\n0\n")
        op = Operator(self.state, t)
        self.assertEqual(op.run(), 0)
        self.assertIn("Private core started", out.getvalue())
        self.assertIn("Completed successfully", out.getvalue())
        self.assertFalse((self.state / "api.sock").exists())
        self.assertIsNone(op.owned)
        self.assertEqual(Recovery(self.state).records("scenario"), ([], 0))
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT status FROM scenario_runs WHERE id='offline'").fetchone(), ("passed",))

    def test_external_owner_is_not_stopped_or_edited(self):
        private_write(self.state / "config.json", {"accounts": {}})
        (self.state / "api.sock").touch()
        op = Operator(self.state, scripted("")[0], invoke=lambda m,p: {"ok": True, "accounts": {}})
        with self.assertRaisesRegex(TelyxError, "session_owner_active"):
            op.edit_registry(lambda data: data.clear())
        self.assertEqual(json.loads((self.state / "config.json").read_text()), {"accounts": {}})
        op.stop_owned()
        self.assertTrue((self.state / "api.sock").exists())


class EnrollmentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.api = self.state / "api.json"
        private_write(self.api, {"api_id": 1, "api_hash": "private-api-hash"})
        self.client = AsyncMock()
        self.client.return_value = SimpleNamespace(test_mode=False)
        self.client.get_me.return_value = SimpleNamespace(id=101, bot=False)
        self.client.send_code_request.return_value = SimpleNamespace(phone_code_hash="private-hash")
        self.factory = Mock(return_value=self.client)

    async def test_operator_entered_code_and_2fa_correction_no_resend(self):
        t = Mock()
        t.secret.side_effect = ["invalid", "+10000000000", "synthetic-wrong", "synthetic-code",
                                "synthetic-password-wrong", "synthetic-password"]
        self.client.sign_in.side_effect = [
            errors.PhoneCodeInvalidError(request=None), errors.SessionPasswordNeededError(request=None),
            errors.PasswordHashInvalidError(request=None), None]
        session, user = await enroll_main(self.state, self.api, t, factory=self.factory)
        self.assertEqual(user, 101)
        self.assertEqual(Path(session).stat().st_mode & 0o777, 0o600)
        self.assertEqual(Path(session).parent.stat().st_mode & 0o777, 0o700)
        self.client.send_code_request.assert_awaited_once()
        self.assertEqual(self.client.sign_in.await_count, 4)
        self.client.disconnect.assert_awaited_once()
        for value in ("synthetic-code", "synthetic-password", "private-api-hash", "10000000000"):
            self.assertNotIn(value, str(t.line.call_args_list))
        self.assertEqual(self.factory.call_args.kwargs["request_retries"], 0)

    async def test_network_mismatch_before_code_request_and_cleanup(self):
        self.client.return_value = SimpleNamespace(test_mode=True)
        t = Mock()
        t.secret.return_value = "+10000000000"
        with self.assertRaisesRegex(TelyxError, "network_mismatch"):
            await enroll_main(self.state, self.api, t, factory=self.factory)
        self.client.send_code_request.assert_not_awaited()
        self.client.sign_in.assert_not_awaited()
        self.assertEqual(list(self.state.glob("enrolled-*")), [])

    async def test_operator_cancel_after_code_submission_retains_session_path(self):
        t = Mock()
        t.secret.side_effect = ["+10000000000", "synthetic-code", Back()]
        self.client.sign_in.side_effect = errors.SessionPasswordNeededError(request=None)
        with self.assertRaisesRegex(TelyxError, "enrollment_cancelled") as caught:
            await enroll_main(self.state, self.api, t, factory=self.factory)
        self.assertTrue(Path(caught.exception.details["retained_session"]).is_file())
        self.client.sign_in.assert_awaited_once()
        self.client.disconnect.assert_awaited_once()

    async def test_native_sqlite_session_can_initialize_private_new_file(self):
        from telethon.sessions import SQLiteSession
        def factory(path, *args, **kwargs):
            local = SQLiteSession(path)
            local.close()
            return self.client
        t = Mock()
        t.secret.side_effect = ["+10000000000", "synthetic-code"]
        session, _ = await enroll_main(self.state, self.api, t, factory=factory)
        self.assertEqual(Path(session).stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(session)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    async def test_unknown_login_preserves_only_new_private_session(self):
        t = Mock()
        t.secret.side_effect = ["+10000000000", "synthetic-code"]
        self.client.sign_in.side_effect = OSError("private code must not appear")
        with self.assertRaisesRegex(TelyxError, "enrollment_unconfirmed") as caught:
            await enroll_main(self.state, self.api, t, factory=self.factory)
        self.assertTrue(Path(caught.exception.details["retained_session"]).is_file())
        self.assertNotIn("private code", str(caught.exception.details))
        self.client.sign_in.assert_awaited_once()
        self.client.send_code_request.assert_awaited_once()
