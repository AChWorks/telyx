# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exercise the actual bootstrap against isolated local Git commits, not PyPI."""
import json
import os
from pathlib import Path
import subprocess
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
        self.first = self.commit("first")
        (self.repo / "install.sh").write_text("exit 17\n")
        self.second = self.commit("failed installer")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args], env=self.env, text=True
        ).strip()

    def commit(self, message):
        self.git("add", "install.sh")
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

    def test_exact_older_commit_and_default_environment(self):
        result = self.bootstrap("--revision", self.first, "--no-menu")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.result.read_text()), {
            "args": ["--venv", str(self.root / "data with spaces/telyx/venv"), "--no-menu"],
            "cwd": str(self.root),
        })

    def test_relative_paths_and_repeat(self):
        args = ("--revision", self.first, "--state", "state with spaces",
                "--venv", "existing env", "--no-menu")
        for _ in range(2):
            result = self.bootstrap(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(self.result.read_text())["args"],
                             ["--venv", "existing env", "--state", "state with spaces", "--no-menu"])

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
