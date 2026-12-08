# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exercise impact and reuse against actual Git objects without GitHub or Telegram."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import ci_plan as ci


class ValidationPlanTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(tmp))
        self.enterContext(patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "CI fixture", "GIT_AUTHOR_EMAIL": "ci@example.invalid",
            "GIT_COMMITTER_NAME": "CI fixture", "GIT_COMMITTER_EMAIL": "ci@example.invalid",
        }))
        self.git("init", "--quiet")
        files = {
            "README.md": "# Project\n", "docs/Guide.md": "# Guide\n", "qualification/README.md": "# Probe\n",
            "pyproject.toml": "[build-system]\nrequires=['setuptools']\nbuild-backend='setuptools.build_meta'\n[project]\nname='demo'\nversion='1.2.3'\ndependencies=['example>=1']\n", "MANIFEST.in": "include README.md\n",
            ci.WORKFLOW: "name: Validation\n", "scripts/ci_plan.py": "pass\n",
            "install.sh": "echo install\n", "bootstrap.sh": "echo bootstrap\n",
            "scripts/launcher.py": "print('launcher')\n", "scripts/build-release-installer.sh": "echo release\n",
            "src/telyx/core.py": "def execute():\n    return 'native'\n",
            "src/telyx/models.py": "x = 1\n",
            "src/telyx/operator.py": "def render(t):\n    t.line('Title', 'title')\n    return t.choice(['One', 'Two'], prompt='Choose')\n",
            "src/telyx/presentation.py": "ERRORS = {'failed': 'Failure'}\nSCENARIO_SUMMARIES = {'passed': ('Done', 'success')}\n",
            "src/telyx/operator_tasks.py": "PROFILE = (('Read profile', 'account_profile'), ('Edit profile', 'account_profile_update'))\n",
            "src/telyx/operator_settings.py": "LABELS = {'name': 'Name', 'commands': 'Commands'}\n",
            "tests/fixture_core.py": "def fixture():\n    return 1\n",
            "tests/test_core.py": "from fixture_core import fixture\n",
            "tests/test_shared.py": "from fixture_core import fixture\n",
            "tests/test_consumer.py": "def test():\n    from test_shared import fixture\n",
            "tests/test_leaf.py": "def test():\n    assert True\n",
            "tests/test_operator.py": "from telyx.operator import render\n",
            "tests/test_bootstrap.py": "pass\n", "tests/test_installer.py": "pass\n", "tests/test_launcher.py": "pass\n",
            "tests/test_release_metadata.py": "pass\n",
            "tests/test_provider_catalog.py": "pass\n",
            "tests/test_backup.py": "pass\n",
            "tests/test_presentation.py": "from telyx.presentation import ERRORS\n",
            "tests/test_backend.py": "from qualification.probe_bot import publish\nfrom qualification.hosted_plan import reference\n",
            "tests/test_adapters.py": "from test_backend import publish\n",
            "qualification/probe_bot.py": "def publish():\n    return 1\n",
            "qualification/probe_runtime.py": "from probe_bot import publish\n",
            "qualification/test_probe_bot.py": "from probe_bot import publish\n",
            "qualification/test_probe_runtime.py": "from probe_runtime import publish\nfrom hosted_plan import reference\n",
            "qualification/hosted_plan.py": "def reference():\n    return 1\n",
            "qualification/media_plan.py": "from hosted_plan import reference\n",
            "qualification/transient_plan.py": "from hosted_plan import reference\n",
            "qualification/test_media_plan.py": "from media_plan import reference\n",
            "qualification/test_transient_plan.py": "from transient_plan import reference\n",
        }
        for path, value in files.items():
            self.write(path, value)
        self.base = self.commit("baseline")

    def git(self, *args):
        return subprocess.check_output(["git", *args], stderr=subprocess.PIPE, text=True).strip()

    def write(self, path, text):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            path.unlink()
        elif isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

    def change(self, changes):
        self.git("reset", "--hard", self.base)
        for path, value in changes.items():
            self.write(path, value)
        return self.commit("candidate")

    def mode(self, changes):
        return ci.plan(self.base, self.change(changes))

    def test_documentation_and_comment_only(self):
        for changes in ({"README.md": "# Updated\n"}, {"docs/New.md": "# New\n"},
                        {"qualification/README.md": "# New\n"}, {"docs/Guide.md": None},
                        {"src/telyx/core.py": "# More context\ndef execute():\n    # Explain\n    return 'native'\n"},
                        {"tests/test_leaf.py": "# Comment\ndef test():\n    assert True\n"},
                        {"scripts/launcher.py": "# Comment\nprint('launcher')\n"},
                        {"scripts/ci_plan.py": "# Comment\npass\n"},
                        {"install.sh": "# Header comment\necho install\n"},
                        {ci.WORKFLOW: "# Header comment\nname: Validation\n"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.mode(changes)["mode"], "none")
        self.assertEqual(self.mode({"README.md": b"\xff"})["mode"], "full")
        self.assertEqual(self.mode({"README.md": None})["mode"], "full")

    def test_display_copy_preserves_structural_behavior(self):
        old = Path("src/telyx/operator.py").read_text()
        for new in (old.replace("Title", "New title"), old.replace("One", "First"), old.replace("Choose", "Select")):
            result = self.mode({"src/telyx/operator.py": new})
            self.assertEqual(result["mode"], "targeted")
            self.assertEqual(result["versions"], ["3.13"])
            self.assertEqual(result["main"], ["tests/test_operator.py"])
        for new in (old.replace("'One', 'Two'", "'Two', 'One'"), old.replace("'One', 'Two'", "'One', 'Two', 'Three'"),
                    old.replace("'title'", "'warning'"), old.replace("return t.choice", "t.choice")):
            self.assertEqual(self.mode({"src/telyx/operator.py": new})["mode"], "full")

    def test_audited_menu_labels_preserve_action_ids_and_keys(self):
        tasks = Path("src/telyx/operator_tasks.py").read_text()
        settings = Path("src/telyx/operator_settings.py").read_text()
        self.assertEqual(self.mode({"src/telyx/operator_tasks.py": tasks.replace("Read profile", "View profile")})["mode"], "targeted")
        self.assertEqual(self.mode({"src/telyx/operator_settings.py": settings.replace("'Name'", "'Bot name'")})["mode"], "targeted")
        self.assertEqual(self.mode({"src/telyx/operator_tasks.py": tasks.replace("'account_profile'", "'account_identity'")})["mode"], "full")
        self.assertEqual(self.mode({"src/telyx/operator_settings.py": settings.replace("'name':", "'description':")})["mode"], "full")

    def test_functional_mixed_dependency_config_ci_unknown(self):
        for changes in ({"src/telyx/core.py": "def execute():\n    return 'different'\n"},
                        {"src/telyx/core.py": "return\n"}, {"src/telyx/models.py": "x = 2\n"},
                        {"pyproject.toml": "[project]\nname='other'\n"}, {"MANIFEST.in": "include LICENSE\n"},
                        {ci.WORKFLOW: "name: Other\n"}, {"scripts/ci_plan.py": "x=2\n"},
                        {"docs/Guide.md": "# Changed\n", "src/telyx/models.py": "x = 3\n"},
                        {"qualification/miniapp/index.html": "<html></html>"},
                        {"tests/test_leaf.py": None}, {"new-config.json": "{}"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.mode(changes)["mode"], "full")

    def test_shared_test_fixture_and_qualification_dependencies(self):
        leaf = self.mode({"tests/test_leaf.py": "def test():\n    assert 2\n"})
        self.assertEqual(leaf["mode"], "targeted")
        self.assertEqual(leaf["main"], ["tests/test_leaf.py"])
        shared = self.mode({"tests/fixture_core.py": "def fixture():\n    return 2\n"})
        self.assertEqual(shared["main"], ["tests/test_consumer.py", "tests/test_core.py", "tests/test_shared.py"])
        isolated = self.mode({"tests/test_core.py": "from fixture_core import fixture\ndef test():\n    assert 2\n"})
        self.assertEqual(isolated["main"], ["tests/test_core.py"])
        probe = self.mode({"qualification/probe_bot.py": "def publish():\n    return 2\n"})
        self.assertEqual(probe["main"], ["tests/test_adapters.py", "tests/test_backend.py"])
        self.assertEqual(probe["qualification"], ["qualification/test_probe_bot.py", "qualification/test_probe_runtime.py"])
        self.assertEqual(self.mode({"tests/test_leaf.py": "def test():\n    assert 2\n",
                                    "tests/fixture_core.py": "def fixture():\n    return 2\n"})["main"],
                         ["tests/test_consumer.py", "tests/test_core.py", "tests/test_leaf.py", "tests/test_shared.py"])
        self.assertEqual(self.mode({"tests/test_new.py": "from test_leaf import test\n"})["main"], ["tests/test_new.py"])

    def test_static_version_metadata_and_mixed_changes(self):
        old = Path("pyproject.toml").read_text()
        version = old.replace("1.2.3", "1.2.4")
        self.assertEqual(self.mode({"pyproject.toml": old.replace("name='demo'", "name = 'demo' # note")})["mode"], "none")
        result = self.mode({"pyproject.toml": version})
        self.assertEqual(result["mode"], "targeted")
        self.assertEqual(result["versions"], ci.VERSIONS)
        self.assertEqual(set(result["main"]), ci.VERSION_TESTS)
        result = self.mode({"pyproject.toml": version, "tests/test_leaf.py": "def test(): pass\n"})
        self.assertEqual(set(result["main"]), ci.VERSION_TESTS | {"tests/test_leaf.py"})
        for changes in (
                {"pyproject.toml": version.replace("example>=1", "example>=2")},
                {"pyproject.toml": version + "dynamic=['readme']\n"},
                {"pyproject.toml": version.replace("setuptools.build_meta", "custom.backend")},
                {"pyproject.toml": old.replace("1.2.3", "1.2.4rc1")},
                {"pyproject.toml": version, "setup.py": "pass\n"},
                {"pyproject.toml": version, "src/telyx/core.py": "x = 1\n"},
                {"pyproject.toml": version, ci.WORKFLOW: "name: Changed\n"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.mode(changes)["mode"], "full")

    def test_qualification_plan_transitive_consumers_and_uncovered_support(self):
        result = self.mode({"qualification/hosted_plan.py": "def reference():\n    return 2\n"})
        self.assertEqual(result["mode"], "targeted")
        self.assertEqual(result["main"], ["tests/test_adapters.py", "tests/test_backend.py"])
        self.assertEqual(result["qualification"], ["qualification/test_media_plan.py",
                                                   "qualification/test_probe_runtime.py",
                                                   "qualification/test_transient_plan.py"])
        for name in ("media", "transient"):
            result = self.mode({f"qualification/{name}_plan.py": "from hosted_plan import reference\nx=1\n"})
            self.assertEqual(result["main"], [])
            self.assertEqual(result["qualification"], [f"qualification/test_{name}_plan.py"])
        for path in ("qualification/orphan_plan.py", "tests/fixture_orphan.py"):
            self.assertEqual(self.mode({path: "pass\n"})["mode"], "full")
            self.assertEqual(self.mode({path: "pass\n", "tests/test_leaf.py": "def test(): pass\n"})["mode"], "full")

    def test_presentation_copy_and_role_changes(self):
        old = Path("src/telyx/presentation.py").read_text()
        for new in (old.replace("Failure", "Not completed"), old.replace("Done", "Passed")):
            result = self.mode({"src/telyx/presentation.py": new})
            self.assertEqual(result["mode"], "targeted")
            self.assertEqual(result["versions"], ["3.13"])
            self.assertEqual(result["main"], ["tests/test_operator.py", "tests/test_presentation.py"])
        for new in (old.replace("'failed'", "'other'"), old.replace("'success'", "'warning'"),
                    old.replace("'Failure'", "dynamic_text()")):
            self.assertEqual(self.mode({"src/telyx/presentation.py": new})["mode"], "full")

    def test_display_consumers_through_shared_helpers(self):
        old = Path("src/telyx/presentation.py").read_text()
        result = self.mode({
            "src/telyx/presentation.py": old.replace("Failure", "Not completed"),
            "tests/fixture_report.py": "from telyx.presentation import ERRORS\n",
            "tests/fixture_report_outer.py": "from fixture_report import ERRORS\n",
            "tests/test_report_consumer.py": "from fixture_report_outer import ERRORS\n",
        })
        self.assertEqual(result["mode"], "targeted")
        self.assertIn("tests/test_report_consumer.py", result["main"])
        # Existing helper chain, only a presentation change. A mixed-change
        # result alone would not prove reverse propagation of display seeds.
        established = self.change({
            "tests/fixture_report.py": "from telyx.presentation import ERRORS\n",
            "tests/fixture_report_outer.py": "from fixture_report import ERRORS\n",
            "tests/test_report_consumer.py": "from fixture_report_outer import ERRORS\n",
        })
        self.write("src/telyx/presentation.py", old.replace("Failure", "Not completed"))
        candidate = self.commit("display only")
        result = ci.plan(established, candidate)
        self.assertEqual(result["mode"], "targeted")
        self.assertEqual(result["versions"], ["3.13"])
        self.assertEqual(result["main"], ["tests/test_operator.py", "tests/test_presentation.py",
                                          "tests/test_report_consumer.py"])

    def test_installer_and_unknown_dynamic_dependency(self):
        value = self.mode({"install.sh": "echo update\n"})
        self.assertEqual(value["mode"], "targeted")
        self.assertEqual(set(value["main"]), ci.INSTALLER_TESTS)
        self.assertEqual(self.mode({"tests/test_leaf.py": "__import__(name)\n"})["mode"], "full")
        # A # line inside a shell heredoc may be data, not a comment.
        self.assertEqual(self.mode({"install.sh": "cat <<'EOF'\n# data\nEOF\n"})["mode"], "targeted")
        self.assertEqual(self.mode({"scripts/launcher.py": "print('changed')\n"})["mode"], "targeted")

    def test_missing_base_and_file_type_changes(self):
        head = self.change({"README.md": "# Updated\n"})
        for base in (None, "0" * 40, "1" * 40, "invalid"):
            self.assertEqual(ci.plan(base, head)["mode"], "full")
        self.git("reset", "--hard", self.base)
        Path("docs/Guide.md").unlink()
        Path("docs/Guide.md").symlink_to("../README.md")
        head = self.commit("replace regular file with symlink")
        self.assertEqual(ci.plan(self.base, head)["mode"], "full")

    def test_only_identical_successful_pr_tree_and_parents_are_reusable(self):
        candidate = self.change({"src/telyx/models.py": "x = 2\n"})
        tree = self.git("rev-parse", "HEAD^{tree}")
        merged = self.git("commit-tree", tree, "-p", self.base, "-p", candidate, "-m", "merged")
        tested = self.git("commit-tree", tree, "-p", self.base, "-p", candidate, "-m", "tested")
        repo = "Owner/project"
        run = {"id": 12, "run_attempt": 1, "run_number": 9, "display_title": ci.RUN_NAME + tested,
               "event": "pull_request", "head_sha": candidate, "path": ci.WORKFLOW,
               "head_repository": {"full_name": repo}, "status": "completed", "conclusion": "success"}
        commit = {"sha": tested, "tree": {"sha": tree}, "parents": [{"sha": self.base}, {"sha": candidate}]}
        matrix_steps = ("Run python -m pip install .", "Run python -m pip check",
                        "Run selected offline tests", "Run telyx --help")
        jobs = [{"id": index + 1, "name": name, "status": "completed", "conclusion": "success",
                 "steps": [{"name": step, "status": "completed", "conclusion": "success"} for step in steps]}
                for index, (name, steps) in enumerate((("plan", ("Select validation from actual change",)),
                                   ("python (3.11)", matrix_steps),
                                   ("python (3.13)", matrix_steps)))]
        def lookup(path):
            if "/runs?" in path:
                return {"workflow_runs": [run]}
            if "/jobs?" in path:
                return {"jobs": jobs}
            return commit
        required = ci.full("required")
        actual = ci.full("executed")
        def read_log(path):
            self.assertEqual(path, f"repos/{repo}/actions/jobs/1/logs")
            return "2026-12-05T00:00:00.000Z " + ci.PLAN_RECORD + json.dumps(actual)
        self.assertEqual(ci.prior_pr_validation(repo, self.base, merged, required, lookup, read_log), 12)
        for field, value in (("conclusion", "failure"), ("status", "in_progress"), ("head_sha", self.base),
                             ("display_title", "unbound title"), ("head_repository", {"full_name": "Fork/project"})):
            with self.subTest(field=field), patch.dict(run, {field: value}):
                self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, lookup, read_log))
        with patch.dict(commit, {"tree": {"sha": "1" * 40}}):
            self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, lookup, read_log))
        with patch.dict(commit, {"parents": [{"sha": candidate}, {"sha": self.base}]}):
            self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, lookup, read_log))
        self.assertIsNone(ci.prior_pr_validation(repo, candidate, merged, required, lookup, read_log))
        self.assertIsNone(ci.prior_pr_validation(repo, self.base, candidate, required, lookup, read_log))
        self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, lambda _: {}, read_log))
        with patch.dict(jobs[1], {"conclusion": "skipped"}):
            self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, lookup, read_log))
        # Even an overall successful job is not proof of its required steps.
        for job in jobs:
            for step in job["steps"]:
                for changes in ({"conclusion": "skipped"}, {"conclusion": "failure"},
                                {"status": "in_progress"}, {"conclusion": None}):
                    with self.subTest(job=job["name"], step=step["name"], changes=changes), patch.dict(step, changes):
                        self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, lookup, read_log))
                for altered in ([s for s in job["steps"] if s is not step], job["steps"] + [step]):
                    with self.subTest(job=job["name"], step=step["name"], count=len(altered)), patch.dict(job, {"steps": altered}):
                        self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, lookup, read_log))
            with self.subTest(job=job["name"], status="in_progress"), patch.dict(job, {"status": "in_progress"}):
                self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, lookup, read_log))
        # Full evidence can satisfy targeted requirements, but its claimed
        # full smoke checks must still be proven, including other versions.
        targeted = {"mode": "targeted", "versions": ["3.13"],
                    "main": ["tests/test_leaf.py"], "qualification": []}
        self.assertEqual(ci.prior_pr_validation(repo, self.base, merged, targeted, lookup, read_log), 12)
        with patch.dict(jobs[1]["steps"][-1], {"conclusion": "skipped"}):
            self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, targeted, lookup, read_log))
        # A real targeted run has no required full-only smoke check.
        with patch.dict(actual, targeted), patch.dict(jobs[2], {"steps": jobs[2]["steps"][:-1]}):
            targeted_jobs = [jobs[0], jobs[2]]
            def targeted_lookup(path):
                return {"jobs": targeted_jobs} if "/jobs?" in path else lookup(path)
            self.assertEqual(ci.prior_pr_validation(repo, self.base, merged, targeted, targeted_lookup, read_log), 12)
            with patch.dict(jobs[2]["steps"][0], {"conclusion": "failure"}):
                self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, targeted, targeted_lookup, read_log))
            # GitHub may also return the inapplicable conditional step as skipped.
            with patch.dict(jobs[2], {"steps": jobs[2]["steps"] + [{"name": matrix_steps[-1], "status": "completed", "conclusion": "skipped"}]}):
                self.assertEqual(ci.prior_pr_validation(repo, self.base, merged, targeted, targeted_lookup, read_log), 12)
        self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required,
                          lambda path: {"jobs": jobs[:2]} if "/jobs?" in path else lookup(path), read_log))
        # A targeted success on both versions cannot prove full coverage.
        with patch.dict(actual, {"mode": "targeted", "main": ["tests/test_leaf.py"]}):
            self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, lookup, read_log))
        for raw in ("", "unstructured success", ci.PLAN_RECORD + "{bad JSON",
                    ci.PLAN_RECORD + "{}\n" + ci.PLAN_RECORD + "{}"):
            with self.subTest(raw=raw):
                self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, lookup, lambda _: raw))
        with patch.dict(actual, {"versions": ["3.13"]}):
            self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, lookup, read_log))
        def latest_failed(path):
            return {"workflow_runs": [run, {**run, "run_number": 10, "conclusion": "failure"}]} if "/runs?" in path else commit
        self.assertIsNone(ci.prior_pr_validation(repo, self.base, merged, required, latest_failed, read_log))


    def test_targeted_coverage_matches_actual_modules(self):
        required = {"mode": "targeted", "versions": ["3.13"],
                    "main": ["tests/test_leaf.py"], "qualification": ["qualification/test_probe_bot.py"]}
        self.assertTrue(ci.covers(required, ci.full("full")))
        self.assertTrue(ci.covers(required, dict(required)))
        self.assertFalse(ci.covers(required, {**required, "main": ["tests/test_core.py"]}))
        self.assertFalse(ci.covers(required, {**required, "qualification": []}))
        self.assertFalse(ci.covers(required, {**required, "versions": ["3.11"]}))
        self.assertFalse(ci.covers(required, ci.none("skipped")))

    def test_event_comparison_and_safe_fallback(self):
        candidate = self.change({"README.md": "# Updated\n"})
        tree = self.git("rev-parse", "HEAD^{tree}")
        merged = self.git("commit-tree", tree, "-p", self.base, "-p", candidate, "-m", "merge")
        self.git("reset", "--hard", merged)
        event = Path("event.json").absolute()
        event.write_text(json.dumps({"pull_request": {"base": {"sha": self.base}, "head": {"sha": candidate}},
                                    "before": self.base}))
        env = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_SHA": merged,
               "GITHUB_EVENT_PATH": str(event), "GITHUB_REPOSITORY": "Owner/project"}
        with patch.dict(os.environ, env):
            self.assertEqual(ci.github_plan()["mode"], "none")
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
                self.assertEqual(ci.github_plan()["mode"], "full")
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "merge_group"}):
                self.assertEqual(ci.github_plan()["mode"], "full")
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "push"}):
                self.assertEqual(ci.github_plan()["mode"], "none")
            with patch.dict(os.environ, {"GITHUB_SHA": candidate}):
                with self.assertRaises(SystemExit):
                    ci.github_plan()
            event.write_text(json.dumps({"pull_request": {"base": {"sha": candidate},
                                                          "head": {"sha": self.base}}}))
            self.assertEqual(ci.github_plan()["mode"], "full")

    def test_non_ancestor_comparison_is_full(self):
        first = self.change({"README.md": "# First\n"})
        second = self.change({"README.md": "# Second\n"})
        self.assertEqual(ci.plan(first, second)["mode"], "full")

    def test_runner_executes_only_selected_modules(self):
        self.write("tests/test_leaf.py", "import unittest\nclass T(unittest.TestCase):\n"
                   "    def test_selected(self):\n        open('selected', 'w').close()\n")
        self.write("tests/test_consumer.py", "raise RuntimeError('unselected')\n")
        ci.run_tests({"mode": "targeted", "main": ["tests/test_leaf.py"], "qualification": []})
        self.assertTrue(Path("selected").exists())
        with self.assertRaises(ValueError):
            ci.run_tests({"mode": "targeted", "main": [], "qualification": []})

    def test_runner_rejects_zero_test_modules_and_empty_suites(self):
        self.write("tests/test_empty.py", "pass\n")
        self.write("tests/test_leaf.py", "import unittest\nclass T(unittest.TestCase):\n"
                   "    def test_real(self): pass\n")
        def run(plan):
            return subprocess.run([sys.executable, str(Path(ci.__file__).resolve()),
                                   "run", json.dumps(plan)], capture_output=True, text=True)
        for paths in (["tests/test_empty.py"], ["tests/test_leaf.py", "tests/test_empty.py"]):
            with self.subTest(paths=paths):
                result = run({"mode": "targeted", "main": paths, "qualification": []})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("selected test module collected zero tests: tests/test_empty.py", result.stderr)
        # Full-mode discovery on Python 3.11 can exit successfully for an
        # empty suite. Neither validation interpreter may report it as PASS.
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            self.write("tests/test_real.py", "import unittest\nclass T(unittest.TestCase):\n"
                       "    def test_real(self): pass\n")
            self.write("qualification/test_empty.py", "pass\n")
            result = run(ci.full("fixture"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("test suite collected zero tests: qualification", result.stderr)

if __name__ == "__main__":
    unittest.main()
