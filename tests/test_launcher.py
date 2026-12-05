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
from types import SimpleNamespace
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
        (self.root / "runtime").mkdir(mode=0o700)
        (self.venv / "bin").mkdir(parents=True)
        (self.venv / "pyvenv.cfg").touch()
        (self.venv / "bin/python").symlink_to(Path(sys.executable).resolve())
        executable = self.venv / "bin/telyx"
        executable.write_text(
            "#!/usr/bin/python3\n"
            "import json, os, sys\n"
            "print(json.dumps({'uid':os.getuid(),'args':sys.argv[1:],"
            "'home':os.environ['HOME'],'config':os.environ['XDG_CONFIG_HOME'],"
            "'runtime':os.environ['XDG_RUNTIME_DIR'],'bus':os.environ.get('DBUS_SESSION_BUS_ADDRESS')}))\n"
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
        interpreter = sys.executable if os.getuid() == 0 else self.venv / "bin/python"
        launcher.write_launcher(self.local, self.record, os.getuid(), interpreter)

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

    def test_legacy_foreign_runtime_recovers_without_changing_registration(self):
        # A registration made with an inherited administrator runtime must
        # remain usable for updates and dispatch, without rewriting the
        # operator's state, config or registration identity.
        stale = self.root / "unavailable runtime"
        self.record = dict(self.record, runtime=str(stale))
        self.register()
        before = self.local.read_bytes()
        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(stale),
                                     "DBUS_SESSION_BUS_ADDRESS": "unix:path=/foreign/bus"}):
            result, data = self.invoke("status")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(data["runtime"], f"/run/user/{os.getuid()}")
            self.assertEqual(data["config"], self.record["config"])
            self.assertIsNone(data["bus"])
            self.assertEqual(launcher.selected_paths(self.account, None, None), self.record)
        self.assertEqual(self.local.read_bytes(), before)
        stale.mkdir(mode=0o700)
        result, data = self.invoke("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(data["runtime"], str(stale))

    def test_fresh_selection_ignores_unusable_inherited_runtime(self):
        from telyx.tunnel import user_runtime_directory
        valid = self.root / "runtime"
        default = Path("/run/user") / str(os.getuid())
        for value, expected in ((str(valid), valid),
                                (str(self.root / "missing"), default),
                                ("relative", default)):
            with self.subTest(value=value), patch.dict(os.environ, {"XDG_RUNTIME_DIR": value}):
                self.assertEqual(launcher.selection(self.account, self.venv, self.state)["runtime"],
                                 str(expected))
                # Standalone generated launcher and installed app have the
                # same behavior even when the installer precedes the package.
                self.assertEqual(user_runtime_directory(), expected)
        with patch.object(Path, "stat", side_effect=PermissionError(13, "foreign runtime")):
            self.assertEqual(launcher.owner_runtime(self.account, "/foreign"), default)
            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/foreign"}):
                self.assertEqual(user_runtime_directory(), default)

    def test_inherited_foreign_xdg_bases_and_bootstrap_default(self):
        from telyx.config import xdg_base_directory
        foreign = self.root / "foreign owner"
        foreign.mkdir()
        # Model a directory owned by a different principal and inaccessible
        # to the current user, irrespective of the test runner UID.
        original_stat, original_access = Path.stat, os.access
        def foreign_stat(path, *args, **kwargs):
            info = original_stat(path, *args, **kwargs)
            if path == foreign:
                return SimpleNamespace(st_mode=info.st_mode, st_uid=os.getuid()+1)
            return info
        def foreign_access(path, mode, *args, **kwargs):
            return False if path == foreign else original_access(path, mode, *args, **kwargs)
        home = Path(self.account.pw_dir)
        config, data, state = (foreign / name for name in ("config", "data", "state"))
        env = {"HOME":str(foreign), "XDG_CONFIG_HOME":str(config),
               "XDG_DATA_HOME":str(data),"XDG_STATE_HOME":str(state)}
        with patch.dict(os.environ, env), patch.object(Path, "stat", foreign_stat), \
                patch.object(os, "access", foreign_access), \
                patch.object(launcher, "existing_default", side_effect=lambda paths, fallback, *a, **k: fallback):
            selected = launcher.selected_paths(self.account, None, None, use_xdg=True,
                                               default_venv=data / "telyx/venv", private_install=True)
            self.assertEqual(selected["config"], str(home/".config"))
            self.assertEqual(selected["venv"], str(home/".local/share/telyx/venv"))
            self.assertEqual(selected["state"], str(home/".local/state/telyx"))
            self.assertEqual(xdg_base_directory("XDG_CONFIG_HOME",".config"), home/".config")
            self.assertEqual(xdg_base_directory("XDG_STATE_HOME",".local/state"), home/".local/state")
        # Legitimate custom bases need not exist yet or be owned by the
        # user at every ancestor. Do not substitute the default for these.
        custom = self.root / "shared base" / "not yet created"
        with patch.dict(os.environ, {"XDG_CONFIG_HOME":str(custom)}):
            self.assertEqual(xdg_base_directory("XDG_CONFIG_HOME",".config"), custom)
            self.assertEqual(launcher.selection(self.account,self.venv,self.state)["config"],str(custom))
        with patch.dict(os.environ, {"HOME":str(custom),"XDG_CONFIG_HOME":""}):
            self.assertEqual(xdg_base_directory("XDG_CONFIG_HOME",".config"), custom/".config")

    def test_xdg_runtime_with_numeric_uid_without_passwd_record(self):
        from telyx.config import xdg_base_directory
        home = self.root / "numeric home"
        home.mkdir()
        with patch("telyx.private_state.pwd.getpwuid", side_effect=KeyError("no passwd record")), \
                patch.dict(os.environ, {"HOME":str(home),"XDG_CONFIG_HOME":""}):
            self.assertEqual(xdg_base_directory("XDG_CONFIG_HOME",".config"), home/".config")
            with patch.dict(os.environ, {"XDG_CONFIG_HOME":str(home/"custom")}):
                self.assertEqual(xdg_base_directory("XDG_CONFIG_HOME",".config"), home/"custom")

    def test_valid_custom_config_and_runtime_survive_foreign_caller_bus(self):
        self.register()
        with patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/foreign/bus",
                                     "XDG_RUNTIME_DIR": "/foreign",
                                     "XDG_CONFIG_HOME": "/foreign-config"}):
            result, data = self.invoke("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(data["runtime"], self.record["runtime"])
        self.assertEqual(data["config"], self.record["config"])
        self.assertIsNone(data["bus"])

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

    def test_legacy_persistent_and_checkout_selection_before_mutation(self):
        persistent = self.root / "persistent/telyx/venv"
        checkout = self.root / "checkout/.venv"
        canonical_state = self.root / "legacy state"
        canonical_state.mkdir(mode=0o700)
        with patch.object(launcher, "default_paths", return_value=(persistent, canonical_state)):
            # A fresh checkout still chooses its documented local fallback.
            fresh = launcher.selected_paths(self.account, None, None, default_venv=checkout)
            self.assertEqual(fresh["venv"], str(checkout))
            self.assertFalse(checkout.exists())
            # A persistent legacy install must win over a missing checkout
            # environment (including the checkout installer entry point).
            (persistent / "bin").mkdir(parents=True)
            (persistent / "bin/telyx").touch()
            result = launcher.selected_paths(self.account, None, None, default_venv=checkout)
            self.assertEqual(result["venv"], str(persistent))
            self.assertEqual(result["state"], str(canonical_state))
            self.assertFalse(checkout.exists())
            # An unrelated development venv is not stronger evidence than
            # the installed Telyx runtime.
            (checkout / "bin").mkdir(parents=True)
            (checkout / "pyvenv.cfg").touch()
            result = launcher.selected_paths(self.account, None, None, default_venv=checkout)
            self.assertEqual(result["venv"], str(persistent))
            # Both now contain Telyx: no silent primary selection.
            (checkout / "bin/telyx").touch()
            with self.assertRaisesRegex(ValueError, "Multiple applicable.*--venv"):
                launcher.selected_paths(self.account, None, None, default_venv=checkout)
            chosen = launcher.selected_paths(self.account, str(checkout), None, default_venv=checkout)
            self.assertEqual(chosen["venv"], str(checkout))
            # The release bootstrap can discover the caller's applicable
            # checkout even when the bootstrap fallback is persistent.
            with self.assertRaisesRegex(ValueError, "Multiple applicable"):
                launcher.selected_paths(self.account, None, None, default_venv=persistent,
                                        checkout_venv=checkout)
            (persistent / "bin/telyx").unlink()
            chosen = launcher.selected_paths(self.account, None, None, default_venv=persistent,
                                             checkout_venv=checkout)
            self.assertEqual(chosen["venv"], str(checkout))

    def test_owner_launcher_uses_selected_interpreter_not_caller_environment(self):
        if os.getuid() == 0:
            self.skipTest("Owner shell prologue is for non-root installations")
        # The actual launcher interpreter path includes spaces and quotes.
        unrelated = self.root / "unrelated environment/bin"
        unrelated.mkdir(parents=True)
        (unrelated / "python3").symlink_to(Path(sys.executable).resolve())
        self.register()
        generated = self.local.read_text()
        self.assertTrue(generated.startswith("#!/bin/sh\n" + launcher.MARKER))
        before = self.local.stat().st_ino
        with patch.dict(os.environ, {"PATH": str(unrelated), "VIRTUAL_ENV": str(unrelated.parent)}):
            result, data = self.invoke("status")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(data["args"], ["--state", str(self.state), "status"])
        unrelated.rename(self.root / "unused interpreter")
        self.register()
        self.assertEqual(self.local.stat().st_ino, before)
        result, data = self.invoke("fail")
        self.assertEqual(result.returncode, 17)
        self.assertEqual(data["uid"], os.getuid())

    def test_shared_resolution_matches_record_not_only_path(self):
        self.register()
        self.assertIsNone(launcher.command_diagnostic(self.record, str(self.local)))
        self.assertIn("not on PATH", launcher.command_diagnostic(self.record, None))
        self.assertIn("different command", launcher.command_diagnostic(self.record, "/opt/bin/telyx"))
        with patch.object(launcher, "shared_registration", return_value=self.record), \
                patch.object(os, "access", return_value=True):
            self.assertIsNone(launcher.command_diagnostic(self.record, str(self.system)))
        other = dict(self.record, user="another-owner", uid=self.account.pw_uid + 1)
        with patch.object(launcher, "shared_registration", return_value=other):
            self.assertIn("another installation", launcher.command_diagnostic(self.record, str(self.system)))
            self.assertEqual(launcher.selected_paths(self.account, None, None), self.record)
        for failure, message in (
            (launcher.LauncherCollision("Unrelated executable"), "Unrelated executable"),
            (launcher.DamagedRegistration("Damaged Telyx registration"), "Damaged Telyx registration"),
        ):
            with patch.object(launcher, "shared_registration", side_effect=failure):
                self.assertIn(message, launcher.command_diagnostic(self.record, str(self.system)))
                # A known owner-local selection is still valid.
                self.assertEqual(launcher.selected_paths(self.account, None, None), self.record)
        self.local.unlink()
        with patch.object(launcher, "shared_registration",
                          side_effect=launcher.DamagedRegistration("Damaged Telyx registration")):
            with self.assertRaisesRegex(ValueError, "Damaged"):
                launcher.selected_paths(self.account, None, None, default_venv=self.root / "unused")
            explicit = launcher.selected_paths(self.account, str(self.venv), str(self.state))
            self.assertEqual(explicit["venv"], str(self.venv))
            self.assertFalse((self.root / "unused").exists())
        with patch.object(launcher, "shared_registration", return_value=None):
            self.assertIn("missing", launcher.command_diagnostic(self.record, str(self.system)))

    def test_root_legacy_runtime_validation_does_not_accept_new_environment(self):
        # Root is an explicit existing-installation continuity path only.
        root = pwd.getpwuid(0)
        record = launcher.selection(root, self.root / "new root venv", self.root / "root state")
        with self.assertRaisesRegex(ValueError, "Registered environment is missing"):
            launcher.validate_runtime(record)
        self.assertFalse(Path(record["venv"]).exists())
        self.assertFalse(Path(record["state"]).exists())

    def test_other_uid_never_dispatches_application(self):
        other = next((p for p in pwd.getpwall() if p.pw_uid not in (0, os.getuid())), None)
        if other is None:
            self.skipTest("No different local account")
        if os.getuid() == 0:
            self.skipTest("Real root transition is covered by the Linux acceptance check")
        with self.assertRaisesRegex(ValueError, "another user"):
            launcher.dispatch(launcher.selection(other, self.venv, self.state), [])


class DefaultCLITests(unittest.TestCase):
    def test_machine_cli_does_not_import_server_only_dependencies(self):
        result = subprocess.run(
            [sys.executable, "-c",
             "import sys, telyx.cli; print(','.join(m for m in "
             "('mcp', 'uvicorn', 'starlette', 'telyx.core') if m in sys.modules))"],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "")

    def test_help_and_status_do_not_load_typed_registry(self):
        source = """
import contextlib, io, sys, tempfile
from pathlib import Path
from telyx.cli import main
with tempfile.TemporaryDirectory() as directory:
    args = sys.argv[1:]
    sys.argv = ['telyx', '--state', directory, *args]
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        try:
            code = main()
        except SystemExit as exc:
            code = exc.code
    assert code == (1 if args == ['status'] else 0), code
    assert 'telyx.surface' not in sys.modules
    assert 'telyx.models' not in sys.modules
"""
        for args in (("--help",), ("call", "--help"), ("status",)):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, "-c", source, *args],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_call_help_and_unknown_method_use_focused_discovery(self):
        from telyx.surface import PUBLIC_METHODS
        for args, exit_code in ((["--help"], 0), (["not-a-real-method-xyz"], 2),
                                (["operator_session_logout"], 2), (["status"], 2)):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, "-m", "telyx.cli", "call", *args],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, exit_code, result.stderr)
                diagnostic = result.stdout + result.stderr
                self.assertIn("telyx call capabilities", diagnostic)
                self.assertNotIn("account_authorization_revoke,", diagnostic)
                self.assertNotIn("bot_actor_send_media,", diagnostic)
                self.assertIn("METHOD", diagnostic)
        # All public call methods still pass argparse unchanged, including
        # the full catalog entry point; only the separate status is excluded.
        for name in PUBLIC_METHODS.keys() - {"status"}:
            with self.subTest(name=name), patch.object(sys, "argv", ["telyx", "--state", "/selected", "call", name]), \
                    patch("telyx.cli.state_directory", return_value=Path("/selected")), \
                    patch("telyx.cli.json.load", return_value={}), \
                    patch("telyx.cli.request", return_value={"ok": True}) as request, \
                    patch("builtins.print"):
                self.assertEqual(cli.main(), 0)
                request.assert_awaited_once_with(Path("/selected"), name, {})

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
