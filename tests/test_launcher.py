# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native command selection and CLI regressions, without modifying the host."""
import importlib.util
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from telyx import cli

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("native_launcher", ROOT / "scripts/launcher.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.account = pwd.getpwuid(os.getuid())
        self.local = self.root / "bin/telyx"
        self.system = self.root / "system/telyx"
        self.venv = self.root / "venv with 'quotes'"
        self.state = self.root / "private state"
        self.state.mkdir(mode=0o700)
        (self.venv / "bin").mkdir(parents=True)
        (self.venv / "pyvenv.cfg").touch()
        executable = self.venv / "bin/telyx"
        executable.write_text(
            "#!/usr/bin/python3\n"
            "import json, os, sys\n"
            "print(json.dumps({'uid':os.getuid(),'args':sys.argv[1:],"
            "'home':os.environ['HOME'],'config':os.environ['XDG_CONFIG_HOME'],"
            "'runtime':os.environ['XDG_RUNTIME_DIR']}))\n"
            "sys.exit(17 if 'fail' in sys.argv else 0)\n"
        )
        executable.chmod(0o700)
        self.record = launcher.selection(self.account, self.venv, self.state,
                                         self.root / "custom config", self.root / "runtime")
        for name, value in (("SYSTEM", self.system), ("local_path", lambda _: self.local)):
            self.addCleanup(patch.stopall)
            patch.object(launcher, name, value).start()
        # The test fixture lives in a temporary directory, not a system prefix.
        # Actual protected system registration is separately exercised on Linux.
        if os.getuid() == 0:
            self.local.parent.mkdir()
            patch.object(launcher, "protected_parent").start()

    def register(self):
        launcher.write_launcher(self.local, self.record, os.getuid(), sys.executable)

    def invoke(self, *args):
        result = subprocess.run([str(self.local), *args], capture_output=True, text=True)
        return result, json.loads(result.stdout)

    def test_actual_generated_command_preserves_selected_state_and_machine_args(self):
        self.register()
        for args, expected in [((), ["interactive"]),
                               (("interactive",), ["interactive"]),
                               (("--help",), ["--help"]),
                               (("status",), ["status"]),
                               (("--state", "other path", "status"), ["--state", "other path", "status"]),
                               (("fail",), ["fail"])]:
            with self.subTest(args=args):
                result, data = self.invoke(*args)
                self.assertEqual(result.returncode, 17 if args == ("fail",) else 0, result.stderr)
                self.assertEqual(data["uid"], os.getuid())
                self.assertEqual(data["args"], ["--state", str(self.state), *expected])
                self.assertEqual(data["config"], self.record["config"])
                self.assertEqual(data["runtime"], self.record["runtime"])

    def test_update_and_noop_preserve_registration_and_custom_paths(self):
        self.register()
        before = self.local.stat().st_ino
        self.register()
        self.assertEqual(self.local.stat().st_ino, before)
        self.assertEqual(launcher.selected_paths(self.account, None, None, use_xdg=True,
                                                 default_venv=self.root / "unused"), self.record)
        with self.assertRaisesRegex(ValueError, "differ from the registered"):
            launcher.selected_paths(self.account, str(self.root / "another"), None)
        separate = launcher.selected_paths(self.account, str(self.root / "another"),
                                           str(self.root / "other state"), private_install=True)
        self.assertEqual(separate["venv"], str(self.root / "another"))
        self.assertFalse((self.root / "another").exists())

    def test_unrelated_and_symlink_collisions_are_not_overwritten(self):
        self.local.parent.mkdir(exist_ok=True)
        self.local.write_text("#!/bin/sh\necho unrelated\n")
        with self.assertRaisesRegex(ValueError, "Unrelated executable"):
            self.register()
        self.assertIn("unrelated", self.local.read_text())
        self.local.unlink()
        target = self.root / "unrelated"
        target.write_text("preserve")
        self.local.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "collision"):
            self.register()
        self.assertEqual(target.read_text(), "preserve")

    def test_conflicting_and_damaged_selection_does_not_create_state(self):
        self.register()
        altered = dict(self.record, state=str(self.root / "another"))
        with self.assertRaisesRegex(ValueError, "Different installation"):
            launcher.write_launcher(self.local, altered, os.getuid(), sys.executable)
        self.assertFalse((self.root / "another").exists())
        self.local.write_text("#!/usr/bin/python3 -I\n" + launcher.MARKER + "REGISTRATION = broken\n")
        with self.assertRaisesRegex(ValueError, "Damaged or obsolete"):
            launcher.selected_paths(self.account, None, None)

    def test_missing_runtime_and_insecure_state_fail_with_recovery_guidance(self):
        self.register()
        self.state.chmod(0o755)
        result = subprocess.run([str(self.local), "status"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ownership or permissions", result.stderr)
        self.state.chmod(0o700)
        (self.venv / "bin/telyx").unlink()
        result = subprocess.run([str(self.local), "status"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Rerun the installer", result.stderr)

    def test_other_uid_never_dispatches_application(self):
        other = next((p for p in pwd.getpwall() if p.pw_uid not in (0, os.getuid())), None)
        if other is None:
            self.skipTest("No different local account")
        if os.getuid() == 0:
            self.skipTest("Real root transition is covered by the Linux acceptance check")
        with self.assertRaisesRegex(ValueError, "another user"):
            launcher.dispatch(launcher.selection(other, self.venv, self.state), [])


class DefaultCLITests(unittest.TestCase):
    def test_empty_and_state_only_open_existing_menu(self):
        for args in ([], ["--state", "/selected"], ["interactive"]):
            with self.subTest(args=args), patch.object(sys, "argv", ["telyx", *args]), \
                    patch("telyx.operator.interactive", return_value=23) as menu:
                self.assertEqual(cli.main(), 23)
                menu.assert_called_once()
                if args[:1] == ["--state"]:
                    self.assertEqual(menu.call_args.args[0], Path("/selected"))

    def test_explicit_machine_command_does_not_open_menu(self):
        with patch.object(sys, "argv", ["telyx", "--state", "/selected", "status"]), \
                patch("telyx.cli.state_directory", return_value=Path("/selected")), \
                patch("telyx.cli.request", return_value={"ok": True}) as request, \
                patch("telyx.operator.interactive") as menu:
            self.assertEqual(cli.main(), 0)
            request.assert_awaited_once_with(Path("/selected"), "status")
            menu.assert_not_called()
