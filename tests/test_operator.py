# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

from contextlib import closing
import json
import os
import pty
import select
import subprocess
import sys
import time
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, call

from telethon import errors

from telyx.config import FileLease, TelyxError, configure
from telyx.enrollment import enroll_existing, TEST_DC
from telyx.operator import Operator
from telyx.recovery import Recovery
from telyx.terminal import Back, Terminal, safe_text, wrap, cell_width
from fixture_core import private_write


from fixture_terminal import TTY, scripted, pty_run, interactive_script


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

    def test_narrow_frames_keep_scope_and_consequential_preview(self):
        # Inspect actual terminal rendering at three dimensions, not just
        # menu data. The smallest screen uses the shared paged confirmation.
        for cols,rows in ((80,24),(42,12),(26,8)):
            t,out=scripted("0\n",tty=True,columns=cols,rows=rows,
                           env={"TERM":"xterm","NO_COLOR":"1"})
            t.context="main / alice / bot"
            with self.assertRaises(Back):
                t.choice(["Action "+str(n) for n in range(20)],prompt="Native tasks")
            for frame in out.getvalue().split("\x1b[2J\x1b[H"):
                if frame:
                    self.assertLessEqual(len(frame.splitlines()),rows,repr(frame))
                    self.assertIn(t.context,frame)
                    self.assertIn("0 Back" if cols<=42 else "0. Back",frame)
        t,out=scripted("0\n",tty=True,columns=26,rows=8)
        t.context="main / alice / bot"
        self.assertFalse(t.confirm("Send media | "+t.context,[
            ("Destination chat ID: 101 | Price: 3 Stars | Media items: 2","warning"),
            ("Acknowledgement does not confirm purchase or settlement.","warning")]))
        self.assertIn("Review action",out.getvalue())
        self.assertNotIn("1. Apply",out.getvalue())
        # Real PTY for the compact, no-color navigation path.
        script=("from telyx.terminal import Terminal,Back; "
                "t=Terminal(); t.context='main / alice / bot'; "
                "t.choice(['Action '+str(n) for n in range(20)],prompt='Native tasks')")
        status,render=pty_run([sys.executable,"-c",script],columns=42,rows=12,
                              env={**os.environ,"TERM":"xterm","NO_COLOR":"1"},input_text="n\n1\n")
        self.assertEqual(status,0,render)
        self.assertIn("Showing",render)
        self.assertIn("main / alice / bot",render)
        self.assertNotIn("\x1b[1;36m",render)

    def test_oversized_context_and_choice_are_paged_without_alias_limits(self):
        t,out,frames=interactive_script(["1"],columns=26,rows=8)
        t.context="main / alice / " + "long-alias-" * 25
        label="Choose the exact target " + "long-target-" * 20
        self.assertEqual(t.choice([label,"Other"],prompt="A long menu title " * 7),0)
        self.assertTrue(any("Menu context" in frame for frame in frames))
        self.assertTrue(any("Review option" in frame for frame in frames))
        self.assertIn("Reviewed option",frames[-1])
        self.assertNotIn("\x1b[1;36m",out.getvalue())

    def test_secret_entry_requires_a_tty(self):
        for echo in (False, True):
            with self.subTest(echo=echo):
                t, out = scripted("do-not-echo\n")
                with self.assertRaisesRegex(ValueError, "trusted interactive terminal"):
                    t.secret("Private input", echo=echo)
                self.assertNotIn("do-not-echo", out.getvalue())

    def test_visible_private_input_is_tty_echo_only(self):
        t, out = scripted("synthetic-input\n", tty=True)
        self.assertEqual(t.secret("Phone", echo=True), "synthetic-input")
        self.assertNotIn("synthetic-input", out.getvalue())
        with self.assertRaises(Back):
            scripted("\n", tty=True)[0].secret("Login code", echo=True)

    def test_actual_terminal_echo_for_visible_input_and_hidden_password(self):
        master, slave = pty.openpty()
        proc = None
        transcript = bytearray()
        try:
            proc = subprocess.Popen([sys.executable, "-c",
                "from telyx.terminal import Terminal; t=Terminal(); "
                "assert t.secret('Visible input', echo=True)=='synthetic-visible'; "
                "assert t.secret('Hidden input')=='synthetic-hidden'; print('COMPLETE', flush=True)"],
                stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
            os.close(slave)
            slave = None
            def wait_for(marker):
                deadline = time.monotonic() + 5
                while marker not in transcript:
                    remaining = deadline - time.monotonic()
                    self.assertGreater(remaining, 0, bytes(transcript))
                    readable, _, _ = select.select([master], [], [], remaining)
                    self.assertTrue(readable, bytes(transcript))
                    transcript.extend(os.read(master, 65536))
            wait_for(b"Visible input")
            os.write(master, b"synthetic-visible\n")
            wait_for(b"Hidden input")
            os.write(master, b"synthetic-hidden\n")
            wait_for(b"COMPLETE")
            self.assertEqual(proc.wait(timeout=5), 0)
            self.assertIn(b"synthetic-visible", transcript)
            self.assertNotIn(b"synthetic-hidden", transcript)
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            os.close(master)
            if slave is not None:
                os.close(slave)


class OperatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        private_write(self.state / "api.json", {"api_id": 1, "api_hash": "synthetic"})
        (self.state / "alice.session").touch(mode=0o600)

    def test_adoption_invalid_input_recovers_and_target_saved_offline(self):
        t, out = scripted(
            "bad\n1\n1\n9\n1\n2\nalice\n2\nmissing.json\napi.json\napi.json\nalice.session\n"
            "0\n2\n1\n1\n1\nprobe\nsynthetic_bot\n1\n0\n0\n8\n1\n1\n0\n")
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

    def test_add_account_reuses_application_and_separate_session(self):
        private_write(self.state / "config.json", {"accounts": {"alice": {
            "network": "main", "api_file": "api.json", "session_file": "alice.session", "targets": {}}}})
        (self.state / "bob.session").touch(mode=0o600)
        t, out = scripted("1\n1\n1\n2\nbob\n2\n1\nbob.session\n0\n0\n")
        invoke = Mock(side_effect=AssertionError("No remote operation expected"))
        op = Operator(self.state, t, invoke=invoke)
        self.assertEqual(op.run(), 0)
        invoke.assert_not_called()
        accounts = json.loads((self.state / "config.json").read_text())["accounts"]
        self.assertEqual(set(accounts), {"alice", "bob"})
        self.assertEqual(Path(accounts["bob"]["api_file"]), self.state / "api.json")
        self.assertEqual(Path(accounts["bob"]["session_file"]), self.state / "bob.session")
        self.assertIn("API application for alice", out.getvalue())
        self.assertNotIn("Path to private API JSON", out.getvalue())

    def test_api_choice_deduplicates_references_and_allows_another_app(self):
        private_write(self.state / "other.json", {"api_id": 2, "api_hash": "synthetic-other"})
        accounts = {"alice": {"api_file": "api.json"},
                    "bob": {"api_file": str(self.state / "api.json")},
                    "invalid": {"api_file": "missing.json"}}
        t, out = scripted("3\nother.json\n")
        op = Operator(self.state, t)
        self.assertEqual(op.choose_api_file(accounts), str(self.state / "other.json"))
        op.terminal, out = scripted("2\n1\n")
        self.assertEqual(op.choose_api_file(accounts), str(self.state / "api.json"))
        self.assertIn("API application for alice, bob", out.getvalue())
        self.assertNotIn("API application for invalid", out.getvalue())

    def test_remove_account_only_removes_selected_registry_references(self):
        (self.state / "bob.session").touch(mode=0o600)
        private_write(self.state / "evidence.json", {"synthetic": "retain"})
        private_write(self.state / "journal-example.json", {"synthetic": "retain"})
        private_write(self.state / "token.json", {"synthetic": "retain"})
        accounts = {name: {"network": "main", "api_file": "api.json",
                    "session_file": f"{name}.session",
                    "targets": {"probe": {"username": "synthetic_bot", "token_file": "token.json"}}}
                    for name in ("alice", "bob")}
        hooks = {name: {"kind": "json_file", "account": name, "network": "main",
                        "target": "probe", "path": "evidence.json"} for name in accounts}
        registry = self.state / "config.json"
        private_write(registry, {"accounts": accounts, "backend_hooks": hooks})
        files = {p: p.read_bytes() for p in self.state.iterdir()}
        invoke = Mock(side_effect=AssertionError("No remote operation expected"))
        # Cancel a removal, then confirm the same local removal from the menu.
        t, out = scripted("1\n5\n2\n2\n0\n0\n")
        self.assertEqual(Operator(self.state, t, invoke=invoke).run(), 0)
        self.assertEqual(registry.read_bytes(), files[registry])
        t, out = scripted("1\n5\n2\n1\n0\n0\n")
        op = Operator(self.state, t, invoke=invoke)
        op.scope = {"network": "main", "account": "bob", "target": "probe"}
        self.assertEqual(op.run(), 0)
        invoke.assert_not_called()
        result = json.loads(registry.read_text())
        self.assertEqual(result, {"accounts": {"alice": accounts["alice"]},
                                  "backend_hooks": {"alice": hooks["alice"]}})
        self.assertIsNone(op.scope)
        for p, before in files.items():
            if p != registry:
                self.assertEqual(p.read_bytes(), before)
        self.assertIn("Removes 1 target reference(s) and 1 backend hook reference(s).", out.getvalue())
        self.assertIn("Telegram account, session, API/token files and saved evidence are kept.", out.getvalue())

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
        t, out = scripted("8\n1\n1\n3\n2\n1\n  /start  \n\n0\n1\n2\nnot-a-number\n0\n2\n9\n1\n\n0\n0\n0\n")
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
        t, out = scripted(f"7\n1\n4\n1\n{plan}\n\n0\n")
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
        self.client.session = Mock()
        self.factory = Mock(return_value=self.client)

    async def test_operator_entered_code_and_2fa_correction_no_resend(self):
        t = Mock()
        t.secret.side_effect = ["invalid", "+10000000000", "synthetic-wrong", "synthetic-code",
                                "synthetic-password-wrong", "synthetic-password"]
        self.client.sign_in.side_effect = [
            errors.PhoneCodeInvalidError(request=None), errors.SessionPasswordNeededError(request=None),
            errors.PasswordHashInvalidError(request=None), None]
        session, user = await enroll_existing(self.state, self.api, t, network="main", factory=self.factory)
        self.assertEqual(user, 101)
        self.assertEqual(Path(session).stat().st_mode & 0o777, 0o600)
        self.assertEqual(Path(session).parent.stat().st_mode & 0o777, 0o700)
        self.client.send_code_request.assert_awaited_once()
        self.assertEqual(self.client.sign_in.await_count, 4)
        self.assertEqual(t.secret.call_args_list, [
            call("Existing Telegram user's international phone number", echo=True),
            call("Existing Telegram user's international phone number", echo=True),
            call("Telegram login code", echo=True),
            call("Telegram login code", echo=True),
            call("Telegram two-step verification password"),
            call("Telegram two-step verification password")])
        self.client.disconnect.assert_awaited_once()
        for value in ("synthetic-code", "synthetic-password", "private-api-hash", "10000000000"):
            self.assertNotIn(value, str(t.line.call_args_list))
        self.assertEqual(self.factory.call_args.kwargs["request_retries"], 0)

    async def test_network_mismatch_before_code_request_and_cleanup(self):
        self.client.return_value = SimpleNamespace(test_mode=True)
        t = Mock()
        t.secret.return_value = "+10000000000"
        with self.assertRaisesRegex(TelyxError, "network_mismatch"):
            await enroll_existing(self.state, self.api, t, network="main", factory=self.factory)
        self.client.send_code_request.assert_not_awaited()
        self.client.sign_in.assert_not_awaited()
        self.assertEqual(list(self.state.glob("enrolled-*")), [])

    async def test_operator_cancel_after_code_submission_retains_session_path(self):
        t = Mock()
        t.secret.side_effect = ["+10000000000", "synthetic-code", Back()]
        self.client.sign_in.side_effect = errors.SessionPasswordNeededError(request=None)
        with self.assertRaisesRegex(TelyxError, "enrollment_cancelled") as caught:
            await enroll_existing(self.state, self.api, t, network="main", factory=self.factory)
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
        session, _ = await enroll_existing(self.state, self.api, t, network="main", factory=factory)
        self.assertEqual(Path(session).stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(session)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    async def test_unknown_login_preserves_only_new_private_session(self):
        t = Mock()
        t.secret.side_effect = ["+10000000000", "synthetic-code"]
        self.client.sign_in.side_effect = OSError("private code must not appear")
        with self.assertRaisesRegex(TelyxError, "enrollment_unconfirmed") as caught:
            await enroll_existing(self.state, self.api, t, network="main", factory=self.factory)
        self.assertTrue(Path(caught.exception.details["retained_session"]).is_file())
        self.assertNotIn("private code", str(caught.exception.details))
        self.client.sign_in.assert_awaited_once()
        self.client.send_code_request.assert_awaited_once()


    async def test_test_network_bootstrap_and_recovery_are_network_specific(self):
        self.client.return_value = SimpleNamespace(test_mode=True)
        t = Mock()
        t.secret.side_effect = ["+10000000000", "synthetic-code"]
        # Keep the native SQLite DC and save contract even with synthetic I/O.
        from telethon.sessions import SQLiteSession
        def factory(path, *args, **kwargs):
            self.client.session = SQLiteSession(path)
            self.client.disconnect.side_effect = lambda: self.client.session.close()
            return self.client
        session, user = await enroll_existing(self.state, self.api, t, network="test", factory=factory)
        self.assertEqual(user, 101)
        native = SQLiteSession(session)
        try:
            self.assertEqual((native.dc_id, native.server_address, native.port), TEST_DC)
            self.assertFalse(native.auth_key and native.auth_key.key)
        finally:
            native.close()
        self.client.send_code_request.assert_awaited_once()
        self.client.sign_in.assert_awaited_once()
        self.assertEqual(self.client.await_count, 2)
        [(path, record)], invalid = Recovery(self.state).records("enrollment")
        self.assertEqual(invalid, 0)
        self.assertEqual(record, {"kind": "enrollment", "network": "test", "session": session,
                                  "api_file": str(Path(self.api).resolve())})

    async def test_test_network_mismatch_before_and_after_auth(self):
        for after in (False, True):
            with self.subTest(after=after):
                self.client.reset_mock()
                self.client.side_effect = ([SimpleNamespace(test_mode=True), SimpleNamespace(test_mode=False)]
                                           if after else [SimpleNamespace(test_mode=False)])
                t = Mock()
                t.secret.side_effect = ["+10000000000", "synthetic-code"]
                with self.assertRaisesRegex(TelyxError, "network_mismatch") as caught:
                    await enroll_existing(self.state, self.api, t, network="test", factory=self.factory)
                self.assertEqual(self.client.send_code_request.await_count, int(after))
                self.assertEqual(self.client.sign_in.await_count, int(after))
                self.assertEqual("retained_session" in caught.exception.details, after)
        self.client.side_effect = None

    async def test_expired_code_unregistered_user_and_restart_have_explicit_diagnostics(self):
        for error_type, kind, stage in (
                (errors.PhoneCodeExpiredError, "enrollment_code_expired", "sign_in"),
                (errors.PhoneNumberUnoccupiedError, "enrollment_existing_account_required", "sign_in"),
                (errors.AuthRestartError, "enrollment_restart_required", "send_code_request")):
            with self.subTest(kind=kind):
                self.client.reset_mock()
                member = getattr(self.client, stage)
                member.side_effect = error_type(request=None)
                t = Mock()
                t.secret.side_effect = ["+10000000000", "synthetic-code"]
                with self.assertRaisesRegex(TelyxError, kind) as caught:
                    await enroll_existing(self.state, self.api, t, network="main", factory=self.factory)
                self.assertTrue(Path(caught.exception.details["retained_session"]).is_file())
                self.client.send_code_request.assert_awaited_once()
                self.assertEqual(self.client.sign_in.await_count, int(stage == "sign_in"))
                member.side_effect = None

    async def test_blank_code_is_not_submitted(self):
        t = Mock()
        t.secret.side_effect = ["+10000000000", "  ", "synthetic-code"]
        await enroll_existing(self.state, self.api, t, network="main", factory=self.factory)
        self.client.send_code_request.assert_awaited_once()
        self.client.sign_in.assert_awaited_once_with(phone="10000000000", code="synthetic-code",
                                                    phone_code_hash="private-hash")


    async def test_lease_held_during_authentication_and_disconnect(self):
        t = Mock()
        t.secret.side_effect = ["+10000000000", "synthetic-code"]
        checked = []
        def assert_leased(*args, **kwargs):
            [(path, record)], invalid = Recovery(self.state).records("enrollment")
            self.assertEqual(invalid, 0)
            with self.assertRaisesRegex(TelyxError, "session_owner_active"):
                FileLease(Path(record["session"]))
            checked.append(record["session"])
        self.client.sign_in.side_effect = assert_leased
        self.client.disconnect.side_effect = assert_leased
        session, _ = await enroll_existing(self.state, self.api, t, network="main", factory=self.factory)
        self.assertEqual(checked, [session, session])
        FileLease(Path(session)).close()
