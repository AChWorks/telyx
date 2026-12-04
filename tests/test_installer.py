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
import subprocess
import sys
import tempfile
import unittest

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
if "update-pause" in sys.argv:
    (state / "tunnel/update.json").write_text("retained")
elif "update-resume" in sys.argv:
    if os.environ.get("FIXTURE_RESUME_FAIL"):
        print('{"ok":false,"update_pending":true}')
        raise SystemExit(1)
    (state / "tunnel/update.json").unlink()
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
        raise SystemExit(1)
    shutil.copytree(Path(os.environ["FIXTURE_SOURCE"]) / "src/telyx",
                    Path(__file__).parents[1] / "telyx", dirs_exist_ok=True)
else:
    raise SystemExit("Unexpected fixture invocation")
""".lstrip())

    def install(self, **extra):
        return subprocess.run(["bash", str(self.source / "install.sh"), "--no-menu",
                               "--no-launcher", "--venv", str(self.venv), "--state", str(self.state)],
                              env={**self.env, **extra}, capture_output=True, text=True, timeout=30)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def managed(self):
        (self.state / "tunnel").mkdir(mode=0o700)
        (self.state / "tunnel/settings.json").write_text("fixture")
        (self.state / "session.sentinel").write_bytes(b"unchanged private state")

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
        self.assertEqual((self.state / "tunnel/update.json").read_text(), "retained")
        self.assertFalse(any("update-resume" in c for c in self.calls()))
        self.assertEqual((self.venv / ".telyx-install-fingerprint").read_bytes(), previous_stamp)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.state / "tunnel/update.json").exists())
        self.assertTrue((self.venv / ".telyx-install-fingerprint").is_file())
        self.assertEqual((self.state / "session.sentinel").read_bytes(), b"unchanged private state")
        calls = self.calls()
        self.assertEqual(sum("update-pause" in c for c in calls), 2)
        self.assertEqual(sum("update-resume" in c for c in calls), 1)
        self.assertLess(next(i for i,c in enumerate(calls) if "pip>=26.2" in c),
                        next(i for i,c in enumerate(calls) if "update-pause" in c))


if __name__ == "__main__":
    unittest.main()
