# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exercise the actual bootstrap against isolated local Git commits, not PyPI."""
import json
import os
from pathlib import Path
import subprocess
import shutil
from fixture_terminal import pty_run
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://github.com/AChWorks/telyx.git"


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "origin"
        self.repo.mkdir()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        self.result = self.root / "result.json"
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{self.repo.as_uri()}.insteadOf",
            "GIT_CONFIG_VALUE_0": ORIGIN,
            "GIT_AUTHOR_NAME": "Bootstrap Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Bootstrap Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "TMPDIR": str(self.scratch),
            "XDG_DATA_HOME": str(self.root / "data with spaces"),
            "RESULT": str(self.result),
        }
        self.git("init", "--quiet")
        (self.repo / "install.sh").write_text(
            "#!/usr/bin/env bash\n"
            "python3 - \"$@\" <<'PY_RESULT'\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "Path(os.environ['RESULT']).write_text(json.dumps("
            "{'args': sys.argv[1:], 'cwd': os.getcwd()}))\n"
            "PY_RESULT\n"
        )
        (self.repo / "bootstrap.sh").write_bytes((ROOT / "bootstrap.sh").read_bytes())
        self.first = self.commit("first")
        (self.repo / "install.sh").write_text("exit 17\n")
        self.second = self.commit("failed installer")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args], env=self.env, text=True
        ).strip()

    def commit(self, message):
        self.git("add", "install.sh", "bootstrap.sh")
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

    def bootstrap(self, *args):
        result = subprocess.run(
            ["bash", str(ROOT / "bootstrap.sh"), *args],
            env=self.env, cwd=self.root, capture_output=True, text=True,
        )
        self.assertEqual(list(self.scratch.iterdir()), [],
                         "bootstrap must remove its temporary checkout")
        return result

    @unittest.skipIf(os.getuid() == 0, "Fake PATH fixture requires a non-root account")
    def test_missing_git_consent_failure_success_and_reuse(self):
        # Only isolated executable doubles are on PATH. No actual APT/sudo.
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        for name in ("bash", "python3", "mktemp", "rm", "ln", "git-upload-pack"):
            (bin_dir / name).symlink_to(shutil.which(name))
        apt_log = self.root / "apt.log"
        env = {**self.env, "PATH": str(bin_dir), "APT_LOG": str(apt_log),
               "REAL_GIT": shutil.which("git"), "FAKE_BIN": str(bin_dir)}
        def executable(name, source):
            path = bin_dir / name
            path.write_text("#!/bin/bash\n" + source)
            path.chmod(0o700)
        executable("sudo", 'exec "$@"\n')
        executable("dpkg-query", 'if [[ "${GIT_INSTALLED:-}" == 1 ]]; then printf "install ok installed"; else exit 1; fi\n')
        executable("apt-get", 'printf "%s\\n" "$@" > "$APT_LOG"\n'
                   '[[ "${APT_FAIL:-}" != 1 ]] || exit 7\n'
                   'ln -s "$REAL_GIT" "$FAKE_BIN/git"\n')
        cmd = ["/bin/bash", str(ROOT / "bootstrap.sh"), "--revision", self.first, "--no-menu"]
        # Headless cannot elevate, installed-but-unusable must not reinstall.
        headless = subprocess.run(cmd, env=env, capture_output=True, text=True)
        self.assertNotEqual(headless.returncode, 0)
        self.assertIn("No system changes", headless.stderr)
        status, out = pty_run(cmd, env={**env, "GIT_INSTALLED": "1"}, input_text="y\n")
        self.assertNotEqual(status, 0)
        self.assertIn("installed but unavailable", out)
        status, out = pty_run(cmd, env=env, input_text="n\n")
        self.assertNotEqual(status, 0)
        self.assertIn("no system packages changed", out)
        self.assertFalse(apt_log.exists())
        status, out = pty_run(cmd, env={**env, "APT_FAIL": "1"}, input_text="y\n")
        self.assertNotEqual(status, 0)
        self.assertIn("APT could not install Git", out)
        self.assertEqual(apt_log.read_text().splitlines(), ["install", "--no-install-recommends", "--no-upgrade", "git"])
        self.assertFalse(self.result.exists())
        apt_log.unlink()
        status, out = pty_run(cmd, env=env, input_text="y\n")
        self.assertEqual(status, 0, out)
        self.assertTrue(self.result.exists())
        self.assertEqual(apt_log.read_text().splitlines(), ["install", "--no-install-recommends", "--no-upgrade", "git"])
        apt_log.unlink()
        status, out = pty_run(cmd, env=env, input_text="n\n")
        self.assertEqual(status, 0, out)
        self.assertFalse(apt_log.exists())
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_exact_older_commit_and_default_environment(self):
        result = self.bootstrap("--revision", self.first, "--no-menu")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.result.read_text()), {
            "args": ["--venv", str(self.root / "data with spaces/telyx/venv"), "--no-menu"],
            "cwd": str(self.root),
        })

    def test_release_asset_installs_its_exact_commit_without_revision_argument(self):
        builder = ROOT / "scripts/build-release-installer.sh"
        self.git("tag", "-a", "v0.1.0", self.first, "-m", "fixture release")
        result = subprocess.run(["bash", str(builder), "v0.1.0"], cwd=self.repo,
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = self.git("show", f"{self.first}:bootstrap.sh").replace(
            'revision=""', f'revision="{self.first}"', 1) + "\n"
        self.assertEqual(result.stdout, expected)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.second)
        # The release asset is executed using the same invocation shape as
        # README's command substitution, preserving stdin and arguments.
        installed = subprocess.run(["bash", "-c", result.stdout, "telyx", "--no-menu"],
                                   cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(json.loads(self.result.read_text())["args"],
                         ["--venv", str(self.root / "data with spaces/telyx/venv"), "--no-menu"])
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertIn(f"Fetching Telyx source {self.first}", installed.stdout)
        help_result = subprocess.run(["bash", "-c", result.stdout, "telyx", "--help"],
                                     cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertIn(f"Release source commit: {self.first}", help_result.stdout)

    def test_release_builder_rejects_missing_commit_or_ambiguous_marker(self):
        builder = ROOT / "scripts/build-release-installer.sh"
        path = self.repo / "bootstrap.sh"
        path.write_text(path.read_text() + '\nrevision=""\n')
        ambiguous = self.commit("ambiguous bootstrap")
        for rev in ("0" * 40, ambiguous):
            result = subprocess.run(["bash", str(builder), rev], cwd=self.repo,
                                    env=self.env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")

    def test_inherited_repository_environment_isolated_from_caller(self):
        caller = self.root / "caller"
        caller.mkdir()
        def git(*args):
            return subprocess.check_output(["git", "-C", str(caller), *args],
                                           env=self.env, text=True).strip()
        git("init", "--quiet")
        (caller / "sentinel").write_text("caller data")
        git("add", "sentinel")
        git("commit", "--quiet", "-m", "unrelated caller")
        head = git("rev-parse", "HEAD")
        config = (caller / ".git/config").read_bytes()
        index = (caller / ".git/index").read_bytes()
        self.env.update(GIT_DIR=str(caller / ".git"), GIT_WORK_TREE=str(caller),
                        GIT_INDEX_FILE=str(caller / ".git/index"))
        result = self.bootstrap("--revision", self.first, "--no-menu")
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            self.env.pop(key)
        self.assertEqual((caller / ".git/config").read_bytes(), config)
        self.assertEqual((caller / ".git/index").read_bytes(), index)
        self.assertEqual(git("rev-parse", "HEAD"), head)
        self.assertEqual(git("status", "--porcelain"), "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.result.exists())

    def test_relative_paths_and_repeat(self):
        args = ("--revision", self.first, "--state", "state with spaces",
                "--venv", "existing env", "--no-menu")
        for _ in range(2):
            result = self.bootstrap(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(self.result.read_text())["args"],
                             ["--venv", "existing env", "--state", "state with spaces", "--no-menu"])

    def test_new_revision_preserves_default_as_fallback_and_registration_selection(self):
        self.git("checkout", "--quiet", "--detach", self.first)
        scripts = self.repo / "scripts"
        scripts.mkdir()
        (scripts / "launcher.py").write_text("# registration capability")
        self.git("add", "scripts/launcher.py")
        self.git("commit", "--quiet", "-m", "native registration")
        rev = self.git("rev-parse", "HEAD")
        self.assertEqual(self.bootstrap("--revision", rev, "--no-menu").returncode, 0)
        self.assertEqual(json.loads(self.result.read_text())["args"],
                         ["--default-venv", str(self.root / "data with spaces/telyx/venv"), "--no-menu"])
        self.assertEqual(self.bootstrap("--revision", rev, "--register-owner", "selected",
                                        "--state", "/chosen", "--venv", "/env").returncode, 0)
        self.assertEqual(json.loads(self.result.read_text())["args"],
                         ["--venv", "/env", "--state", "/chosen", "--register-owner", "selected"])

    def test_fetch_failure_preserves_existing_environment(self):
        sentinel = self.root / "existing env"
        sentinel.mkdir()
        (sentinel / "sentinel").write_text("unchanged")
        result = self.bootstrap("--revision", "0" * 40, "--venv", str(sentinel))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("existing environment and account state were not touched", result.stderr)
        self.assertEqual((sentinel / "sentinel").read_text(), "unchanged")
        self.assertFalse(self.result.exists())

    def test_invalid_ref_and_missing_argument(self):
        for args in [("--revision", "main"), ("--revision",), ("--state",)]:
            with self.subTest(args=args):
                result = self.bootstrap(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.result.exists())

    def test_installer_failure_propagates_and_next_run_recovers(self):
        self.assertEqual(self.bootstrap("--revision", self.second).returncode, 17)
        self.assertFalse(self.result.exists())
        self.assertEqual(self.bootstrap("--revision", self.first).returncode, 0)
        self.assertTrue(self.result.exists())


if __name__ == "__main__":
    unittest.main()
