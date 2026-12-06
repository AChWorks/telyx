# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Run the real installer against a disposable venv with a synthetic package index/client."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import time
import subprocess
import sys
import tempfile
import unittest

from fixture_terminal import pty_run

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(os.getuid() == 0, "Owner installation fixture requires a non-root account")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        for name in ("install.sh", "pyproject.toml", "README.md", "LICENSE", "NOTICE", "MANIFEST.in"):
            shutil.copyfile(ROOT / name, self.source / name)
        (self.source / "scripts").mkdir()
        shutil.copyfile(ROOT / "scripts/launcher.py", self.source / "scripts/launcher.py")
        pkg = self.source / "src/telyx"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("")
        for name in ("managed_units.py", "private_state.py", "diagnostic.py"):
            shutil.copyfile(ROOT / "src/telyx" / name, pkg / name)
        (pkg / "cli.py").write_text("""
import fcntl, json, os, sys
from pathlib import Path
state = Path(os.environ["FIXTURE_STATE"])
fd = os.open(sys.prefix, os.O_RDONLY | os.O_DIRECTORY)
try:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        pass
    else:
        raise SystemExit("Installer lease was not held during service work")
finally:
    os.close(fd)
with open(os.environ["FIXTURE_LOG"], "a") as f:
    f.write(json.dumps(["cli", *sys.argv[1:]]) + "\\n")
from telyx.managed_units import ManagedUnits
manager = ManagedUnits(state)
if "update-pause" in sys.argv:
    manager.pause_for_install()
elif "update-resume" in sys.argv:
    if os.environ.get("FIXTURE_RESUME_FAIL"):
        print('{"ok":false,"update_pending":true}')
        raise SystemExit(1)
    saved = manager.read_update()
    for i, name in enumerate((manager.core_unit, manager.tunnel_unit)):
        if saved["enabled"][i]:
            manager.ctl("enable", name)
        if saved["active"][i]:
            manager.ctl("start", name)
    manager.update_marker.unlink()
print("{}")
""".lstrip())
        self.venv = self.root / "venv with spaces"
        self.python = self.venv / "bin/python"
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.log = self.root / "calls.jsonl"
        self.env = dict(os.environ, FIXTURE_STATE=str(self.state), FIXTURE_LOG=str(self.log),
                        FIXTURE_SOURCE=str(self.source), PIP_NO_INDEX="1")
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(self.venv)], check=True)
        site = Path(subprocess.check_output([self.python, "-I", "-c",
            "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True).strip())
        pip = site / "pip"
        pip.mkdir()
        (pip / "__init__.py").write_text("")
        (pip / "__main__.py").write_text("""
import fcntl, json, os, shutil, sys
from pathlib import Path
fd = os.open(sys.prefix, os.O_RDONLY | os.O_DIRECTORY)
try:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        pass
    else:
        raise SystemExit("Installer lease was not held during package work")
finally:
    os.close(fd)
args = sys.argv[1:]
with open(os.environ["FIXTURE_LOG"], "a") as f:
    f.write(json.dumps(["pip", *args]) + "\\n")
if args == ["--version"]:
    print("pip fixture")
elif args == ["check"]:
    pass
elif "pip>=26.2" in args:
    if os.environ.get("FIXTURE_TOOLING_FAIL"):
        raise SystemExit(1)
elif args[-1:] == ["."]:
    if os.environ.get("FIXTURE_PACKAGE_FAIL"):
        (Path(__file__).parents[1] / "telyx/cli.py").unlink(missing_ok=True)
        raise SystemExit(1)
    shutil.copytree(Path(os.environ["FIXTURE_SOURCE"]) / "src/telyx",
                    Path(__file__).parents[1] / "telyx", dirs_exist_ok=True)
else:
    raise SystemExit("Unexpected fixture invocation")
""".lstrip())

        self.site = site
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.unit_dir = self.root / "config/systemd/user"
        self.unit_dir.mkdir(parents=True)
        runtime = self.root / "runtime"
        runtime.mkdir(mode=0o700)
        self.supervisor = self.root / "supervisor.json"
        self.env.update(PATH=str(self.bin) + os.pathsep + self.env["PATH"],
                        XDG_CONFIG_HOME=str(self.root / "config"), XDG_RUNTIME_DIR=str(runtime),
                        FIXTURE_SUPERVISOR=str(self.supervisor), FIXTURE_UNITS=str(self.unit_dir),
                        FIXTURE_PIP=str(pip), FIXTURE_READY=str(self.root / "ready"),
                        FIXTURE_RELEASE=str(self.root / "release"))
        ctl = self.bin / "systemctl"
        ctl.write_text("#!" + sys.executable + "\n" + """
import json, os, sys
from pathlib import Path
path = Path(os.environ["FIXTURE_SUPERVISOR"])
state = json.loads(path.read_text())
assert sys.argv[1] == "--user"
action, name = sys.argv[2:4]
unit = state[name]
with open(os.environ["FIXTURE_LOG"], "a") as f:
    f.write(json.dumps(["systemctl", action, name]) + "\\n")
if action == "show":
    print("LoadState=loaded")
    print("ActiveState=" + ("active" if unit["active"] else "inactive"))
    print("UnitFileState=" + ("enabled" if unit["enabled"] else "disabled"))
    print("FragmentPath=" + str(Path(os.environ["FIXTURE_UNITS"]) / name))
    print("DropInPaths=" + unit.get("dropins", ""))
elif action in ("start", "stop", "enable", "disable"):
    unit["active" if action in ("start", "stop") else "enabled"] = action in ("start", "enable")
    path.write_text(json.dumps(state))
else:
    raise SystemExit("Unexpected supervisor invocation")
""".lstrip())
        ctl.chmod(0o700)
        py = self.bin / "python3"
        py.write_text("#!" + sys.executable + "\n" + """
import os, shutil, subprocess, sys, time
from pathlib import Path
if sys.argv[1:3] == ["-m", "venv"]:
    dest = Path(sys.argv[3])
    if os.environ.get("FIXTURE_INIT_PAUSE"):
        (dest / "pyvenv.cfg").write_text("interrupted fixture")
        Path(os.environ["FIXTURE_READY"]).touch()
        while not Path(os.environ["FIXTURE_RELEASE"]).exists():
            time.sleep(0.01)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(dest)], check=True)
    site = subprocess.check_output([dest / "bin/python", "-I", "-c",
        "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True).strip()
    shutil.copytree(os.environ["FIXTURE_PIP"], Path(site) / "pip", dirs_exist_ok=True)
else:
    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
""".lstrip())
        py.chmod(0o700)

    def command(self):
        return ["bash", str(self.source / "install.sh"), "--no-menu",
                "--no-launcher", "--venv", str(self.venv), "--state", str(self.state)]

    def install(self, **extra):
        return subprocess.run(self.command(), env={**self.env, **extra},
                              capture_output=True, text=True, timeout=30)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def managed(self):
        from telyx.managed_units import ManagedUnits
        manager = ManagedUnits(self.state, python=self.python, unit_dir=self.unit_dir)
        manager.root.mkdir(mode=0o700)
        key = "key-" + "1" * 32
        (manager.root / key).write_text("fixture key")
        (manager.root / key).chmod(0o600)
        manager.settings.write_text(json.dumps({"tunnel_id":"fixture", "key_file":key,
                                                 "client":"/fixture/client"}))
        manager.settings.chmod(0o600)
        for name, content in manager.unit_contents().items():
            path = self.unit_dir / name
            path.write_text(content)
            path.chmod(0o600)
        self.original_units = {
            manager.core_unit: {"active":True,"enabled":False},
            manager.tunnel_unit: {"active":True,"enabled":True}}
        self.supervisor.write_text(json.dumps(self.original_units))
        (self.state / "session.sentinel").write_bytes(b"unchanged private state")
        return manager

    def paused_initialization(self):
        self.venv = self.root / "new environment"
        proc = subprocess.Popen(self.command(), env={**self.env,"FIXTURE_INIT_PAUSE":"1"},
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True)
        def cleanup():
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate(timeout=10)
        self.addCleanup(cleanup)
        deadline = time.monotonic() + 10
        while not (self.root / "ready").exists():
            if proc.poll() is not None:
                self.fail(str(proc.communicate()))
            if time.monotonic() >= deadline:
                self.fail("Initialization did not reach the fixture boundary")
            time.sleep(0.01)
        self.assertTrue((self.venv / ".telyx-initializing").is_file())
        return proc

    def test_two_installers_cannot_observe_unleased_initialization(self):
        first = self.paused_initialization()
        second = self.install()
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("Another installer", second.stderr)
        (self.root / "release").touch()
        out, err = first.communicate(timeout=30)
        self.assertEqual(first.returncode, 0, out + err)
        self.assertFalse((self.venv / ".telyx-initializing").exists())
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(list(self.root.glob(".telyx-init.*")), [])

    def test_concurrent_publication_never_replaces_the_winner(self):
        # Both installers choose the same absent path. Pause one immediately
        # before publication while the other installs into that path.
        self.venv = self.root / "publication target"
        real_mv = shutil.which("mv")
        wrapper = self.bin / "mv"
        wrapper.write_text("#!" + sys.executable + "\n" + """
import os, sys, time
from pathlib import Path
if os.environ.get("FIXTURE_PUBLISH_PAUSE") and "--no-clobber" in sys.argv:
    Path(os.environ["FIXTURE_READY"]).touch()
    while not Path(os.environ["FIXTURE_RELEASE"]).exists():
        time.sleep(0.01)
os.execv(os.environ["FIXTURE_REAL_MV"], [os.environ["FIXTURE_REAL_MV"], *sys.argv[1:]])
""".lstrip())
        wrapper.chmod(0o700)
        self.env["FIXTURE_REAL_MV"] = real_mv
        first = subprocess.Popen(self.command(), env={**self.env,"FIXTURE_PUBLISH_PAUSE":"1"},
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 start_new_session=True)
        try:
            deadline = time.monotonic() + 10
            while not (self.root / "ready").exists():
                self.assertIsNone(first.poll())
                if time.monotonic() >= deadline:
                    self.fail("Publication did not reach the fixture boundary")
                time.sleep(0.01)
            self.assertFalse(self.venv.exists())
            winner = self.install()
            self.assertEqual(winner.returncode, 0, winner.stdout + winner.stderr)
            inode = self.venv.stat().st_ino
            stamp = (self.venv / ".telyx-install-fingerprint").read_bytes()
            (self.root / "release").touch()
            out, err = first.communicate(timeout=30)
            self.assertNotEqual(first.returncode, 0, out + err)
            self.assertIn("won environment creation", err)
            self.assertEqual(self.venv.stat().st_ino, inode)
            self.assertEqual((self.venv / ".telyx-install-fingerprint").read_bytes(), stamp)
            self.assertEqual(list(self.root.glob(".telyx-init.*")), [])
            self.assertIn("Nothing to install", self.install().stdout)
        finally:
            if first.poll() is None:
                os.killpg(first.pid, signal.SIGKILL)
                first.communicate(timeout=10)

    def test_interrupted_owned_initialization_can_resume(self):
        first = self.paused_initialization()
        os.killpg(first.pid, signal.SIGKILL)
        first.communicate(timeout=10)
        self.assertNotEqual(first.returncode, 0)
        self.assertTrue((self.venv / ".telyx-initializing").exists())
        recovered = self.install()
        self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
        self.assertFalse((self.venv / ".telyx-initializing").exists())
        self.assertIn("Nothing to install", self.install().stdout)

    def test_unrelated_or_invalid_initialization_is_preserved(self):
        self.venv = self.root / "unrelated"
        self.venv.mkdir()
        sentinel = self.venv / "sentinel"
        sentinel.write_bytes(b"preserve")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a normal virtual environment", result.stderr)
        marker = self.venv / ".telyx-initializing"
        marker.write_text("unrelated")
        marker.chmod(0o600)
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid environment initialization", result.stderr)
        self.assertEqual(sentinel.read_bytes(), b"preserve")
        self.assertEqual(marker.read_text(), "unrelated")
        self.assertEqual(self.calls(), [])

    def test_install_lease_prevents_concurrent_replacement_then_releases(self):
        fd = os.open(self.venv, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.install()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Another installer", result.stderr)
            self.assertEqual(self.calls(), [])
        finally:
            os.close(fd)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.install().returncode, 0)

    def test_tooling_check_only_when_package_changes_and_respects_offline_fallback(self):
        result = self.install(FIXTURE_TOOLING_FAIL="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Continuing with the existing usable pip", result.stderr)
        calls = self.calls()
        self.assertEqual(sum("pip>=26.2" in c for c in calls), 1)
        self.assertEqual(sum(c[:2] == ["pip", "install"] and c[-1] == "." for c in calls), 1)
        self.assertLess(next(i for i,c in enumerate(calls) if "pip>=26.2" in c),
                        next(i for i,c in enumerate(calls) if c[:2] == ["pip","install"] and c[-1] == "."))
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Nothing to install", result.stdout)
        self.assertEqual(sum(c[:2] == ["pip","install"] for c in self.calls()), 2)

    def test_verified_package_retries_only_service_recovery(self):
        initial = self.install()
        self.assertEqual(initial.returncode, 0, initial.stderr)
        cli = self.source / "src/telyx/cli.py"
        cli.write_text(cli.read_text() + "\n# changed source\n")
        self.log.unlink()
        self.managed()
        failed = self.install(FIXTURE_RESUME_FAIL="1")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("local service recovery is incomplete", failed.stderr)
        self.assertTrue((self.state / "tunnel/update.json").exists())
        stamp = (self.venv / ".telyx-install-fingerprint").read_bytes()
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Nothing to install", result.stdout)
        self.assertFalse((self.state / "tunnel/update.json").exists())
        self.assertEqual((self.venv / ".telyx-install-fingerprint").read_bytes(), stamp)
        calls = self.calls()
        self.assertEqual(sum(c[:2] == ["pip", "install"] for c in calls), 2)
        self.assertEqual(sum("update-pause" in c for c in calls), 1)
        self.assertEqual(sum("update-resume" in c for c in calls), 2)

    def test_tty_update_renders_captured_recovery_without_repeating_action(self):
        self.assertEqual(self.install().returncode, 0)
        self.log.unlink()
        manager = self.managed()
        renderer = self.source / "src/telyx/presentation.py"
        renderer.write_text(
            'def write_cli_report(result, command, *, action=None):\n'
            '    assert command == "tunnel" and action == "update-resume"\n'
            '    print("Fixture recovery report:", result.get("update_pending", False))\n')
        env = {**self.env, "TERM": "xterm", "NO_COLOR": ""}
        code, output = pty_run(self.command(), env={**env, "FIXTURE_RESUME_FAIL": "1"}, timeout=30)
        self.assertNotEqual(code, 0, output)
        self.assertIn("Fixture recovery report: True", output)
        self.assertTrue(manager.update_marker.exists())
        self.assertEqual(sum("update-resume" in c for c in self.calls()), 1)
        code, output = pty_run(self.command(), env=env, timeout=30)
        self.assertEqual(code, 0, output)
        self.assertIn("Fixture recovery report: False", output)
        resumes = [c for c in self.calls() if "update-resume" in c]
        self.assertEqual(len(resumes), 2)
        self.assertTrue(all("--json" in c for c in resumes))
        self.assertFalse(manager.update_marker.exists())
        self.assertEqual(json.loads(self.supervisor.read_text()), self.original_units)
        self.assertEqual((self.state / "session.sentinel").read_bytes(), b"unchanged private state")

    def test_failed_managed_update_preserves_recovery_and_retry(self):
        initial = self.install()
        self.assertEqual(initial.returncode, 0, initial.stderr)
        previous_stamp = (self.venv / ".telyx-install-fingerprint").read_bytes()
        cli = self.source / "src/telyx/cli.py"
        cli.write_text(cli.read_text() + "\n# changed source\n")
        self.log.unlink()
        self.managed()
        failed = self.install(FIXTURE_PACKAGE_FAIL="1")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("environment may be partly updated", failed.stderr)
        self.assertEqual(json.loads((self.state / "tunnel/update.json").read_text()),
                         {"active":[True,True], "enabled":[False,True]})
        self.assertFalse((self.site / "telyx/cli.py").exists())
        self.assertTrue(all(not u["active"] and not u["enabled"]
                            for u in json.loads(self.supervisor.read_text()).values()))
        self.assertFalse(any("update-resume" in c for c in self.calls()))
        self.assertEqual((self.venv / ".telyx-install-fingerprint").read_bytes(), previous_stamp)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.state / "tunnel/update.json").exists())
        self.assertTrue((self.venv / ".telyx-install-fingerprint").is_file())
        self.assertEqual((self.state / "session.sentinel").read_bytes(), b"unchanged private state")
        calls = self.calls()
        self.assertEqual(sum("update-pause" in c for c in calls), 1)
        self.assertEqual(json.loads(self.supervisor.read_text()), self.original_units)
        self.assertEqual(sum("update-resume" in c for c in calls), 1)
        self.assertLess(next(i for i,c in enumerate(calls) if "pip>=26.2" in c),
                        next(i for i,c in enumerate(calls) if "update-pause" in c))

    def test_retained_repair_refuses_conflicting_units_or_invalid_record(self):
        self.assertEqual(self.install().returncode, 0)
        manager = self.managed()
        cli = self.source / "src/telyx/cli.py"
        cli.write_text(cli.read_text() + "\n# changed")
        failed = self.install(FIXTURE_PACKAGE_FAIL="1")
        self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
        saved = manager.update_marker.read_bytes()
        before = self.supervisor.read_bytes()
        conflict = json.loads(before)
        conflict[manager.core_unit]["dropins"] = "/fixture/conflict.conf"
        self.supervisor.write_text(json.dumps(conflict))
        self.log.unlink()
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tunnel_unit_conflict", result.stderr)
        self.assertEqual(manager.update_marker.read_bytes(), saved)
        self.assertFalse(any(c[0] == "systemctl" and c[1] != "show" for c in self.calls()))
        self.supervisor.write_bytes(before)
        manager.update_marker.write_text("{}")
        self.log.unlink()
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tunnel_update_state_invalid", result.stderr)
        self.assertEqual(self.supervisor.read_bytes(), before)
        self.assertFalse(any(c[0] == "systemctl" and c[1] != "show" for c in self.calls()))
        self.assertFalse((self.site / "telyx/cli.py").exists())


if __name__ == "__main__":
    unittest.main()
