# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Guided credential entry, storage, persistence and actual terminal concealment."""
import json
import errno
import fcntl
import os
from pathlib import Path
import pty
import select
import subprocess
import struct
import termios
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from telyx.config import TelyxError, load_api_config
from telyx.operator import Operator
from telyx.operator_credentials import CredentialFiles
from telyx.operator_settings import BotSettingsMenu
from telyx.terminal import Back
from fixture_core import private_write
from fixture_terminal import scripted


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.files = CredentialFiles(self.state)

    def operator(self, inputs, secrets=()):
        t, out = scripted(inputs, tty=True, env={"TERM": "dumb"})
        t.secret = Mock(side_effect=secrets)
        invoke = Mock(side_effect=AssertionError("No provider action expected"))
        return Operator(self.state, t, invoke=invoke), out

    def permissions(self, path):
        p = Path(path)
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        for parent in p.parents:
            if parent == self.state:
                break
            self.assertEqual(parent.stat().st_mode & 0o777, 0o700)
            self.assertFalse(parent.is_symlink())

    def configure_account(self):
        api = self.files.create_application("fixture", 123, "synthetic-api")
        session = self.state / "alice.session"
        session.touch(mode=0o600)
        private_write(self.state / "config.json", {"accounts": {"alice": {
            "network": "main", "api_file": api, "session_file": str(session),
            "targets": {"probe": {"username": "synthetic_bot"}}}}})

    def test_create_validate_reuse_without_account_and_restart(self):
        op, out = self.operator("1\nFixture application\ninvalid\n0\n321\n",
                                ["  ", "synthetic-hash-value"])
        path = op.choose_api_file({})
        self.assertEqual(load_api_config(Path(path)).model_dump(),
                         {"api_id": 321, "api_hash": "synthetic-hash-value"})
        self.permissions(path)
        self.permissions(Path(path).parent / "name")
        self.assertIn("Enter a whole number", out.getvalue())
        self.assertIn("Enter a number of at least 1", out.getvalue())
        self.assertIn("Enter a nonempty API Hash", out.getvalue())
        self.assertIn("API application saved securely", out.getvalue())
        self.assertNotIn("synthetic-hash-value", out.getvalue())
        self.assertNotIn("Path to private API JSON", out.getvalue())
        op.invoke.assert_not_called()
        # No registry exists yet (or last account was removed); managed
        # applications are still discoverable by name in a fresh process.
        op, out = self.operator("2\n1\n")
        self.assertEqual(op.choose_api_file({}), path)
        self.assertIn("Fixture application", out.getvalue())
        self.assertNotIn("synthetic-hash-value", out.getvalue())
        op.terminal.secret.assert_not_called()

    def test_duplicate_names_are_distinct_and_account_refs_deduplicated(self):
        a = self.files.create_application("Same", 1, "first-synthetic")
        b = self.files.create_application("Same", 1, "second-synthetic")
        self.assertNotEqual(a, b)
        before = Path(a).read_bytes()
        op, out = self.operator("2\n1\n")
        refs = {"one": {"api_file": a}, "two": {"api_file": a}}
        self.assertIn(op.choose_api_file(refs), (a,b))
        self.assertIn("accounts: one, two", out.getvalue())
        self.assertIn(Path(a).parent.name, out.getvalue())
        self.assertIn(Path(b).parent.name, out.getvalue())
        self.assertEqual(Path(a).read_bytes(), before)
        self.assertNotIn("first-synthetic", out.getvalue())
        self.assertNotIn("second-synthetic", out.getvalue())

    def test_cancel_before_save_and_no_unsafe_directory_traversal(self):
        op, _ = self.operator("1\nAny name\n123\n", [Back()])
        with self.assertRaises(Back):
            op.choose_api_file({})
        self.assertFalse((self.state / "credentials").exists())
        outside = self.state / "outside"
        outside.mkdir(mode=0o700)
        (self.state / "credentials").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(TelyxError):
            self.files.create_application("not a path", 123, "synthetic")
        self.assertEqual(list(outside.iterdir()), [])

    def test_partial_write_not_selectable_and_valid_application_preserved(self):
        first = self.files.create_application("existing", 12, "retain")
        previous = Path(first).read_bytes()
        from telyx.config import atomic_write
        def fail_api(path, data):
            if path.name == "api.json":
                raise OSError("synthetic disk failure")
            return atomic_write(path, data)
        with patch("telyx.operator_credentials.atomic_write", side_effect=fail_api):
            with self.assertRaises(TelyxError) as error:
                self.files.create_application("failed", 13, "hidden-synthetic")
        self.assertEqual(error.exception.details["kind"], "credential_storage_failed")
        self.assertNotIn("hidden-synthetic", json.dumps(error.exception.details))
        apps, invalid = self.files.applications()
        self.assertEqual(list(apps), [first])
        self.assertEqual(invalid, 1)
        self.assertEqual(Path(first).read_bytes(), previous)

    def test_advanced_import_remains_in_place(self):
        path = self.state / "external.json"
        private_write(path, {"api_id": 1, "api_hash": "external-synthetic"})
        before = path.read_bytes()
        op, out = self.operator("2\nexternal.json\n")
        self.assertEqual(op.choose_api_file({}), str(path))
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.state / "credentials").exists())
        op.terminal.secret.assert_not_called()

    def test_unavailable_managed_store_does_not_block_advanced_import(self):
        (self.state / "credentials").mkdir()
        (self.state / "credentials").chmod(0o755)
        path = self.state / "external.json"
        private_write(path, {"api_id": 1, "api_hash": "synthetic-external"})
        op, out = self.operator("2\nexternal.json\n")
        self.assertEqual(op.choose_api_file({}), str(path))
        self.assertIn("Saved application storage is unavailable", out.getvalue())
        op, out = self.operator("2\n1\n")
        self.assertEqual(op.choose_api_file({"old": {"api_file": str(path)}}), str(path))
        self.assertNotIn("synthetic-external", out.getvalue())

    def test_bot_target_automatic_token_storage_and_hidden_entry(self):
        self.configure_account()
        op, out = self.operator("1\nnew\nfuture_bot\n3\n")
        op.add_target()
        target = json.loads((self.state / "config.json").read_text())["accounts"]["alice"]["targets"]["new"]
        path = Path(target["token_file"])
        self.assertFalse(path.exists())
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertTrue(path.is_relative_to(self.state / "credentials"))
        op, out = self.operator("1\nexisting\nexisting_bot\n2\n",
                                ["not_a_token", "12345:synthetic-secret"])
        op.add_target()
        target = json.loads((self.state / "config.json").read_text())["accounts"]["alice"]["targets"]["existing"]
        self.permissions(target["token_file"])
        self.assertEqual(Path(target["token_file"]).read_text().strip(), "12345:synthetic-secret")
        self.assertIn("ID:secret format", out.getvalue())
        self.assertNotIn("12345:synthetic-secret", out.getvalue())
        self.assertNotIn("12345:synthetic-secret", (self.state / "config.json").read_text())

    def test_existing_target_secret_replacement_cancel_keep_remove(self):
        self.configure_account()
        op, out = self.operator("1\n1\n", ["invalid value", "synthetic_webhook"])
        op.scope = {"network": "main", "account": "alice", "target": "probe"}
        BotSettingsMenu(op).reference("webhook_secret_file")
        self.assertIn("letters, digits, underscore or hyphen", out.getvalue())
        self.assertNotIn("synthetic_webhook", out.getvalue())
        def target():
            return json.loads((self.state / "config.json").read_text())["accounts"]["alice"]["targets"]["probe"]
        path = Path(target()["webhook_secret_file"])
        self.permissions(path)
        self.assertEqual(path.read_text().strip(), "synthetic_webhook")
        # Cancel confirmation before allocating or changing anything.
        op.terminal, out = scripted("1\n2\n")
        op.terminal.secret = Mock(return_value="another_synthetic")
        BotSettingsMenu(op).reference("webhook_secret_file")
        self.assertEqual(target()["webhook_secret_file"], str(path))
        self.assertEqual(len(list(path.parent.parent.iterdir())), 1)
        op.terminal, out = scripted("1\n1\n")
        op.terminal.secret = Mock(return_value="replacement_synthetic")
        BotSettingsMenu(op).reference("webhook_secret_file")
        new = Path(target()["webhook_secret_file"])
        self.assertNotEqual(new,path)
        self.assertEqual(new.read_text().strip(), "replacement_synthetic")
        self.assertEqual(path.read_text().strip(), "synthetic_webhook")
        op.terminal, out = scripted("4\n")
        BotSettingsMenu(op).reference("webhook_secret_file")
        self.assertEqual(target()["webhook_secret_file"], str(new))
        op.terminal, out = scripted("3\n1\n")
        BotSettingsMenu(op).reference("webhook_secret_file")
        self.assertNotIn("webhook_secret_file", target())
        self.assertTrue(new.is_file())
        self.assertTrue(path.is_file())

    def test_existing_target_token_hidden_replace_keeps_old(self):
        self.configure_account()
        op, out = self.operator("1\n1\n", ["12345:synthetic-token"])
        op.scope = {"network": "main", "account": "alice", "target": "probe"}
        BotSettingsMenu(op).reference("token_file")
        def path():
            return Path(json.loads((self.state / "config.json").read_text())["accounts"]["alice"]["targets"]["probe"]["token_file"])
        old = path()
        self.permissions(old)
        self.assertNotIn("12345:synthetic-token", out.getvalue())
        op.terminal, out = scripted("1\n1\n")
        op.terminal.secret = Mock(return_value="9876:another-synthetic")
        BotSettingsMenu(op).reference("token_file")
        self.assertNotEqual(path(), old)
        self.assertEqual(old.read_text().strip(), "12345:synthetic-token")
        self.assertEqual(path().read_text().strip(), "9876:another-synthetic")

    def test_registry_conflict_retains_new_credential_and_original_state(self):
        self.configure_account()
        before = (self.state / "config.json").read_bytes()
        op, out = self.operator("1\n1\n", ["12345:synthetic-retained"])
        op.scope = {"network": "main", "account": "alice", "target": "probe"}
        with patch.object(op, "edit_registry", side_effect=TelyxError("registry_changed")):
            with self.assertRaises(TelyxError) as raised:
                BotSettingsMenu(op).reference("token_file")
        self.assertEqual(raised.exception.details["kind"], "registry_changed")
        path = Path(raised.exception.details["retained_credential_path"])
        self.permissions(path)
        self.assertEqual(path.read_text().strip(), "12345:synthetic-retained")
        self.assertEqual((self.state / "config.json").read_bytes(), before)
        self.assertNotIn("12345:synthetic-retained", json.dumps(raised.exception.details))
        op.invoke.assert_not_called()

    def cli_pty(self, command, interactions):
        master, slave = pty.openpty()
        proc = None
        transcript = bytearray()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 110, 0, 0))
            proc = subprocess.Popen(
                [sys.executable, "-m", "telyx.cli", "--state", str(self.state), command],
                stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
                env={**os.environ, "TERM": "xterm-256color", "NO_COLOR": "1"})
            os.close(slave)
            slave = None
            cursor = 0
            for marker, reply in interactions:
                deadline = time.monotonic() + 10
                while transcript.find(marker, cursor) < 0:
                    remaining = deadline - time.monotonic()
                    self.assertGreater(remaining, 0, bytes(transcript))
                    readable, _, _ = select.select([master], [], [], remaining)
                    self.assertTrue(readable, bytes(transcript))
                    transcript.extend(os.read(master, 65536))
                cursor = transcript.index(marker, cursor) + len(marker)
                os.write(master, reply)
            self.assertEqual(proc.wait(timeout=10), 0)
            while True:
                readable, _, _ = select.select([master], [], [], 0)
                if not readable:
                    break
                try:
                    chunk = os.read(master, 65536)
                    if not chunk:
                        break
                    transcript.extend(chunk)
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    break
            self.assertIn(b"\x1b[?1049h", transcript)
            self.assertIn(b"\x1b[?1049l", transcript)
            return transcript
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            os.close(master)
            if slave is not None:
                os.close(slave)

    def test_actual_cli_pty_api_hash_hidden_and_saved_before_login(self):
        secret = b"synthetic-hidden-hash-pty"
        transcript = self.cli_pty("enroll", [
            (b"Select Telegram network", b"1\n1\n"),
            (b"Phone code", b"1\nalice\n1\nPTY app\n12345\n"),
            (b"API Hash (hidden) (Enter to cancel): ", secret + b"\n"),
            (b"Continue with operator login", b"2\n0\n"),
        ])
        self.assertNotIn(secret, transcript)
        apps, invalid = self.files.applications()
        self.assertEqual(invalid, 0)
        self.assertEqual(len(apps), 1)
        path = Path(next(iter(apps)))
        self.permissions(path)
        self.assertEqual(load_api_config(path).api_hash, secret.decode())
        self.assertFalse((self.state / "config.json").exists())
        self.assertFalse(list(self.state.glob("enrolled-*")))

    def test_actual_cli_pty_grant_configuration(self):
        self.configure_account()
        transcript = self.cli_pty("interactive", [
            (b"Accounts & sessions", b"1\n6\n1\n3\n3\n1\n0\n0\n"),
        ])
        self.assertIn(b"Configure AI access", transcript)
        self.assertIn(b"Read Only", transcript)
        self.assertIn(b"including bot creation", transcript)
        self.assertNotIn(b"Change dedicated bot provisioning grant", transcript)
        account = json.loads((self.state / "config.json").read_text())["accounts"]["alice"]
        self.assertEqual(account["ai_access"], {"mode":"read_only"})
        before = (self.state / "config.json").read_bytes()
        self.cli_pty("interactive", [
            (b"Accounts & sessions", b"1\n6\n1\n3\n1\n2\n0\n0\n"),
        ])
        self.assertEqual((self.state / "config.json").read_bytes(), before)

    def test_actual_cli_pty_token_and_webhook_secrets_hidden(self):
        self.configure_account()
        token = b"12345:synthetic-hidden-token"
        secret = b"synthetic_hidden_webhook"
        transcript = self.cli_pty("interactive", [
            (b"Targets & bot lifecycle", b"2\n3\n2\n1\n1\n1\n"),
            (b"Bot Token (hidden) (Enter to cancel): ", token + b"\n"),
            (b"Change local bot token reference only", b"1\n1\n5\n1\n"),
            (b"Webhook Secret (hidden) (Enter to cancel): ", secret + b"\n"),
            (b"Change local webhook secret reference only", b"1\n0\n0\n0\n"),
        ])
        self.assertNotIn(token, transcript)
        self.assertNotIn(secret, transcript)
        data = (self.state / "config.json").read_text()
        target = json.loads(data)["accounts"]["alice"]["targets"]["probe"]
        for field, value in (("token_file", token), ("webhook_secret_file", secret)):
            path = Path(target[field])
            self.permissions(path)
            self.assertEqual(path.read_bytes().strip(), value)
            self.assertNotIn(value.decode(), data)
