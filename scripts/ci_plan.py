# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Select offline validation from the exact Git trees; unknown impact is full."""
import argparse
import ast
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tokenize
import tomllib

WORKFLOW = ".github/workflows/validation.yml"
VERSIONS = ["3.11", "3.13"]
INSTALLER = {"install.sh", "bootstrap.sh", "scripts/launcher.py", "scripts/build-release-installer.sh"}
INSTALLER_TESTS = {"tests/test_bootstrap.py", "tests/test_installer.py", "tests/test_launcher.py"}
# The version-only release path still installs the real distribution on both
# supported validation interpreters. Check the metadata, its direct consumers
# and the existing installer; changes to any other package input stay full.
VERSION_TESTS = INSTALLER_TESTS | {
    "tests/test_release_metadata.py", "tests/test_provider_catalog.py",
    "tests/test_backup.py", "tests/test_presentation.py", "tests/test_operator.py",
}
RELEASE_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")
SHA = re.compile(r"[0-9a-f]{40}")
RUN_NAME = "Telyx validation "
PLAN_RECORD = "TELYX_VALIDATION_PLAN "


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE)


def full(reason):
    return {"mode": "full", "versions": VERSIONS, "main": [], "qualification": [], "reason": reason}


def none(reason):
    return {**full(reason), "mode": "none"}


def changes(base, head):
    rows = git("diff", "--raw", "-z", "--no-renames", "--no-abbrev", base, head, "--").split(b"\0")
    if rows[-1:] != [b""] or len(rows) % 2 != 1:
        raise ValueError("invalid Git diff")
    for i in range(0, len(rows) - 1, 2):
        old_mode, new_mode, old, new, status = rows[i].decode("ascii").split()
        yield os.fsdecode(rows[i + 1]), old_mode.removeprefix(":"), new_mode, old, new, status


def documentation(path, status):
    if path in {"README.md", "qualification/README.md"}:
        return status == "M"  # README is also package metadata; don't ignore its removal.
    return path.startswith("docs/") and path.endswith(".md")


def header_comments(source):
    source.decode("utf-8")
    if b"\0" in source:
        raise ValueError("non-text configuration input")
    lines = source.splitlines(keepends=True)
    # Keep an executable shebang exactly; only remove leading ordinary
    # comments/blank lines before the first statement.
    shebang = lines.pop(0) if lines and lines[0].startswith(b"#!") else b""
    while lines and (not lines[0].strip() or lines[0].lstrip().startswith(b"#")):
        lines.pop(0)
    return shebang, lines


def package_change(old, new):
    """Recognize only equivalent TOML or an ordinary static release version."""
    a, b = (tomllib.loads(git("cat-file", "blob", x).decode("utf-8")) for x in (old, new))
    # JSON comparison distinguishes bool/int/float; Python equality alone
    # would treat e.g. true and 1 as equal. Unknown TOML types fall back full.
    def canonical(value):
        return json.dumps(value, sort_keys=True, allow_nan=False)
    if canonical(a) == canonical(b):
        return "comment"
    if any(x.get("build-system", {}).get("build-backend") != "setuptools.build_meta"
           or x["build-system"].get("backend-path") or not isinstance(x.get("project"), dict)
           or x["project"].get("dynamic")
           or any(x.get("tool", {}).get("setuptools", {}).get(key) for key in ("dynamic", "cmdclass"))
           for x in (a, b)):
        return None
    av, bv = (x["project"].pop("version", None) for x in (a, b))
    if (isinstance(av, str) and isinstance(bv, str) and av != bv
            and RELEASE_VERSION.fullmatch(av) and RELEASE_VERSION.fullmatch(bv)
            and canonical(a) == canonical(b)):
        return "version"
    return None


def tree(source, path):
    # ast.parse alone accepts some invalid constructs, e.g. a top-level return.
    compile(source, path, "exec")
    return ast.parse(source, filename=path, type_comments=True, feature_version=(3, 11))


def presentation_file(path):
    return path in {"src/telyx/terminal.py", "src/telyx/presentation.py"} or bool(re.fullmatch(r"src/telyx/operator(?:_[a-z_]+)?\.py", path))


def dotted_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else None
    return None


def code_tokens(source):
    # Exact significant token spelling matters across Python versions (e.g.
    # equivalent ASTs can use syntax only accepted by a newer interpreter).
    return [(t.type, t.string) for t in tokenize.tokenize(io.BytesIO(source).readline)
            if t.type not in {tokenize.COMMENT, tokenize.NL}]


def literal(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(node.value.strip())


class DisplayCopy(ast.NodeTransformer):
    """Only static text at audited Terminal rendering sites, not arbitrary strings."""
    def __init__(self, path):
        self.path = path
        self.receivers = (set() if path == "src/telyx/presentation.py" else
                          {"self"} if path == "src/telyx/terminal.py" else
                          {"t", "self.t", "self.terminal"})
        self.choices = []

    def visit_Module(self, node):
        # These existing tables map literal operator labels to unchanged
        # action IDs/keys. Search, pagination and rendered copy still need
        # presentation tests. Never mask keys, method IDs or table structure.
        maps = {"src/telyx/presentation.py": {"ERRORS"},
                "src/telyx/operator_settings.py": {"LABELS", "AUDIENCES"},
                "src/telyx/operator_tasks.py": {"CONSEQUENCES"}}
        groups = {"PROFILE", "CONTACTS", "FOLDERS", "SECURITY", "BUSINESS",
                  "CHAT_SETTINGS", "PARTICIPANTS", "INVITATIONS", "COMMUNITY",
                  "TOPICS", "INTERACTIONS", "DIALOG", "TOPIC_DIALOG",
                  "THREAD_DIALOG", "BOT_ACTOR"}
        for item in node.body:
            if not isinstance(item, ast.Assign) or len(item.targets) != 1:
                continue
            name = dotted_name(item.targets[0])
            value = item.value
            if name in maps.get(self.path, ()) and isinstance(value, ast.Dict):
                if all(map(literal, value.keys)) and all(map(literal, value.values)):
                    labels = [v.value for v in value.values]
                    if len(set(labels)) == len(labels):
                        self.choices.append(labels)
                        value.values = [ast.Constant(value="<display copy>") for _ in labels]
            elif (self.path == "src/telyx/presentation.py" and name == "SCENARIO_SUMMARIES"
                  and isinstance(value, ast.Dict) and all(map(literal, value.keys))):
                # Preserve status keys, role/color and all tuple structure.
                if all(isinstance(pair, ast.Tuple) and len(pair.elts) == 2
                       and all(map(literal, pair.elts)) for pair in value.values):
                    for pair in value.values:
                        pair.elts[0] = ast.Constant(value="<display copy>")
            elif (self.path == "src/telyx/operator_tasks.py" and name in groups
                  and isinstance(value, ast.Tuple)):
                if all(isinstance(pair, ast.Tuple) and len(pair.elts) == 2
                       and all(map(literal, pair.elts)) for pair in value.elts):
                    labels = [pair.elts[0].value for pair in value.elts]
                    if len(set(labels)) == len(labels):
                        self.choices.append(labels)
                        for pair in value.elts:
                            pair.elts[0] = ast.Constant(value="<display copy>")
        return self.generic_visit(node)

    def visit_Call(self, node):
        self.generic_visit(node)
        func = node.func
        if not isinstance(func, ast.Attribute) or dotted_name(func.value) not in self.receivers:
            return node
        if func.attr in {"line", "ask", "read", "secret", "show"} and node.args and literal(node.args[0]):
            node.args[0] = ast.Constant(value="<display copy>")
        if func.attr == "choice":
            if node.args and isinstance(node.args[0], (ast.List, ast.Tuple)):
                values = node.args[0].elts
                if all(map(literal, values)) and len({v.value for v in values}) == len(values):
                    self.choices.append([v.value for v in values])
                    node.args[0].elts = [ast.Constant(value="<choice label>") for _ in values]
            for kw in node.keywords:
                if kw.arg in {"prompt", "back"} and literal(kw.value):
                    kw.value = ast.Constant(value="<display copy>")
        return node


def python_copy(path, old, new):
    old, new = git("cat-file", "blob", old), git("cat-file", "blob", new)
    a, b = tree(old, path), tree(new, path)
    if ast.dump(a) == ast.dump(b) and code_tokens(old) == code_tokens(new):
        return "comment"
    if presentation_file(path):
        before, after = DisplayCopy(path), DisplayCopy(path)
        if ast.dump(before.visit(a)) == ast.dump(after.visit(b)) and len(before.choices) == len(after.choices):
            # Moving an existing option to a new index changes its meaning.
            if all(all(label not in right or right.index(label) == i for i, label in enumerate(left))
                   for left, right in zip(before.choices, after.choices)):
                return "display"
    return None


def test_file(path):
    return bool(re.fullmatch(r"(?:tests|qualification)/test_[a-zA-Z0-9_]+\.py", path))


def support_file(path):
    return bool(re.fullmatch(r"tests/fixture_[a-zA-Z0-9_]+\.py", path)
                or re.fullmatch(r"qualification/(?:probe_[a-zA-Z0-9_]+|[a-zA-Z0-9_]+_plan)\.py", path))


def selected_tests(head, seeds, presentation):
    files = [os.fsdecode(p) for p in git("ls-tree", "-r", "-z", "--name-only", head, "tests", "qualification").split(b"\0") if p]
    modules = [p for p in files if test_file(p) or support_file(p)]
    # Test modules deliberately share fixtures via bare imports and the
    # qualification namespace. Include reverse transitive dependencies.
    names = {}
    for path in modules:
        p = PurePosixPath(path)
        for key in (p.stem, f"{p.parent}.{p.stem}"):
            if key in names and names[key] != path:
                raise ValueError("ambiguous test module name")
            names[key] = path
    dependencies = {}
    display_consumers = set()
    for path in modules:
        src = git("show", f"{head}:{path}")
        parsed = ast.parse(src, filename=path)
        imported = set()
        for node in ast.walk(parsed):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    raise ValueError("relative test import needs full validation")
                module = node.module or ""
                imported.add(module)
                imported.update(f"{module}.{alias.name}" for alias in node.names)
            elif isinstance(node, ast.Call) and dotted_name(node.func) in {"__import__", "importlib.import_module"}:
                if not node.args or not literal(node.args[0]):
                    raise ValueError("dynamic test import needs full validation")
                imported.add(node.args[0].value)
        dependencies[path] = {names[name] for name in imported if name in names}
        # The direct consumer may be a shared helper, not a collected
        # test. Follow the same reverse dependency closure for presentation.
        if presentation and (
                any(name.startswith(("telyx.operator", "telyx.terminal"))
                    or ("src/telyx/presentation.py" in presentation and name == "telyx.presentation")
                    for name in imported)
                or b"pty.openpty" in src or (b"telyx.cli" in src and b"interactive" in src)):
            display_consumers.add(path)
    if not seeds <= set(modules):
        raise ValueError("missing selected test or fixture")
    affected = seeds | display_consumers
    while True:
        added = {p for p, deps in dependencies.items() if deps & affected} - affected
        if not added:
            break
        affected.update(added)
    result = sorted(p for p in affected if test_file(p))
    # A mixed change must not hide an untested support seed merely because
    # another seed selected a test. Prove each seed reaches a test.
    covered = set(result)
    while True:
        added = {dep for path in covered for dep in dependencies[path]} - covered
        if not added:
            break
        covered.update(added)
    if not result or not seeds <= covered:
        raise ValueError("missing affected tests for a changed input")
    return {"main": [p for p in result if p.startswith("tests/")],
            "qualification": [p for p in result if p.startswith("qualification/")]}


def plan(base, head):
    if not base or not SHA.fullmatch(base) or not SHA.fullmatch(head) or base == "0" * 40:
        return full("missing or unsupported comparison base")
    try:
        git("merge-base", "--is-ancestor", base, head)
        seeds = set()
        presentation = set()
        for path, old_mode, new_mode, old, new, status in changes(base, head):
            if (old_mode, new_mode) not in {("100644", "100644"), ("000000", "100644"), ("100644", "000000"), ("100755", "100755")}:
                return full("file type or mode changed")
            if documentation(path, status) and (old_mode != "100755" and new_mode != "100755"):
                if new_mode != "000000":
                    data = git("cat-file", "blob", new).decode("utf-8")
                    if "\x00" in data:
                        return full("non-text Markdown input")
                continue
            if status == "M" and path == "pyproject.toml":
                kind = package_change(old, new)
                if kind == "comment":
                    continue
                if kind == "version":
                    if git("ls-tree", "--name-only", head, "setup.py", "setup.cfg"):
                        return full("additional package build inputs")
                    seeds.update(VERSION_TESTS)
                    continue
                return full("package dependency, build or other metadata changed")
            if status == "M" and (path in INSTALLER and path.endswith(".sh")
                                  or path in {WORKFLOW, "achworks.yaml", "MANIFEST.in"}):
                if header_comments(git("cat-file", "blob", old)) == header_comments(git("cat-file", "blob", new)):
                    continue
            if status == "M" and path.endswith(".py") and path.startswith(("src/telyx/", "tests/", "qualification/", "scripts/")) and old_mode == new_mode == "100644":
                copy = python_copy(path, old, new)
                if copy == "comment":
                    continue
                if copy == "display":
                    presentation.add(path)
                    continue
            if status in {"M", "A"} and (test_file(path) or support_file(path)):
                seeds.add(path)
            elif status == "M" and path in INSTALLER:
                seeds.update(INSTALLER_TESTS)
            else:
                return full(f"shared, packaging, CI or unclassified input: {path}")
        if not seeds and not presentation:
            return none("only documentation or unchanged Python semantics")
        versions = ["3.13"] if presentation and not seeds else VERSIONS
        return {**selected_tests(head, seeds, presentation), "mode": "targeted",
                "versions": versions, "reason": "affected tests, transitive support users, static version metadata and/or presentation"}
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError, SyntaxError, UnicodeError, tokenize.TokenError):
        return full("comparison or dependency analysis unavailable")


def gh_get(path):
    return json.loads(subprocess.check_output(["gh", "api", path], stderr=subprocess.PIPE, timeout=15))


def gh_log(path):
    # Read only the small planner job. Do not emit raw logs or escape sequences.
    return subprocess.check_output(["gh", "api", "--allow-escape-sequences", path],
                                   stderr=subprocess.PIPE, timeout=15).decode("utf-8")


def executed_plan(log):
    records = []
    for line in log.splitlines():
        # GitHub prepends a UTC timestamp to each log line.
        match = re.fullmatch(r"(?:[0-9TZ:.+-]+ )?" + PLAN_RECORD + r"(\{.*\})", line)
        if match:
            records.append(json.loads(match.group(1)))
    return records[0] if len(records) == 1 else None


def covers(required, executed):
    if not isinstance(executed, dict):
        return False
    # Compare the executed coverage, not a success status or reason. A full
    # run covers targeted tests only on the required Python versions.
    if executed.get("mode") not in {"full", "targeted"}:
        return False
    versions = executed.get("versions")
    if not isinstance(versions, list) or not all(isinstance(v, str) for v in versions):
        return False
    if not set(required["versions"]) <= set(versions):
        return False
    if executed["mode"] == "full":
        return executed.get("main") == [] and executed.get("qualification") == []
    if required["mode"] != "targeted":
        return False
    for key in ("main", "qualification"):
        paths = executed.get(key)
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            return False
        if not set(required[key]) <= set(paths):
            return False
    return True


def successful_job(jobs, name, required_steps):
    """Return the unique completed job only with successful required steps."""
    matching = [j for j in jobs if j.get("name") == name]
    if len(matching) != 1:
        return None
    job = matching[0]
    if job.get("status") != "completed" or job.get("conclusion") != "success":
        return None
    for name in required_steps:
        steps = [s for s in job.get("steps", []) if s.get("name") == name]
        if (len(steps) != 1 or steps[0].get("status") != "completed"
                or steps[0].get("conclusion") != "success"):
            return None
    return job


def prior_pr_validation(repo, base, head, required_plan, get=gh_get, log=gh_log):
    """Reuse only proven coverage on the exact tested tree and parents."""
    try:
        parents, target_tree = git("show", "-s", "--format=%P%n%T", head).decode().splitlines()
        parents = parents.split()
        if len(parents) != 2 or parents[0] != base:
            return None
        candidate = parents[1]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            return None
        runs = get(f"repos/{repo}/actions/workflows/validation.yml/runs?event=pull_request&head_sha={candidate}&per_page=30")["workflow_runs"]
        for run in sorted(runs, key=lambda row: row.get("run_number", 0), reverse=True):
            title = run.get("display_title", "")
            tested = title.removeprefix(RUN_NAME)
            if not title.startswith(RUN_NAME) or not SHA.fullmatch(tested):
                continue
            if (run.get("event") != "pull_request" or run.get("head_sha") != candidate
                    or run.get("path") != WORKFLOW or (run.get("head_repository") or {}).get("full_name") != repo):
                continue
            commit = get(f"repos/{repo}/git/commits/{tested}")
            if (commit.get("sha") != tested or commit.get("tree", {}).get("sha") != target_tree
                    or [p.get("sha") for p in commit.get("parents", [])] != parents):
                continue
            # Do not reuse an older matching success if the latest matching run is not successful.
            if run.get("status") != "completed" or run.get("conclusion") != "success":
                return None
            run_id, attempt = run["id"], run["run_attempt"]
            if type(run_id) is not int or run_id < 1 or type(attempt) is not int or attempt < 1:
                return None
            jobs = get(f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
            planner = successful_job(jobs, "plan", ("Select validation from actual change",))
            if planner is None:
                return None
            job_id = planner["id"]
            if type(job_id) is not int or job_id < 1:
                return None
            actual = executed_plan(log(f"repos/{repo}/actions/jobs/{job_id}/logs"))
            if not covers(required_plan, actual):
                return None
            # Verify the validation steps of the executed plan, not just the
            # required subset. A full run must also prove its CLI smoke check
            # even when it is reused for targeted requirements.
            steps = ("Run python -m pip install .", "Run python -m pip check",
                     "Run selected offline tests")
            if actual["mode"] == "full":
                steps += ("Run telyx --help",)
            for version in actual["versions"]:
                if successful_job(jobs, f"python ({version})", steps) is None:
                    return None
            return run_id
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
        return None
    return None


def github_plan():
    event = os.environ["GITHUB_EVENT_NAME"]
    head = os.environ["GITHUB_SHA"]
    if git("rev-parse", "HEAD").decode().strip() != head:
        raise SystemExit("checkout does not match the event SHA")
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    if event == "pull_request":
        parents = git("show", "-s", "--format=%P", head).decode().split()
        pr = payload["pull_request"]
        if parents != [pr["base"]["sha"], pr["head"]["sha"]]:
            return full("PR checkout parent identity differs from event")
        return plan(parents[0], head)
    if event == "push":
        base = payload.get("before")
        result = plan(base, head)
        if result["mode"] != "none" and base and SHA.fullmatch(base):
            run = prior_pr_validation(os.environ["GITHUB_REPOSITORY"], base, head, result)
            if run is not None:
                return none(f"matching successful PR validation run {run}; exact tree, parents and coverage verified")
        return result
    return full("manual, merge queue or other explicit validation")


def run_suite(directory, paths):
    """Load and execute once, proving selected modules actually contain tests."""
    import importlib
    import unittest

    root = Path.cwd()
    directory = Path(directory)
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(directory.resolve()))
    loader = unittest.TestLoader()
    if paths:
        suite = unittest.TestSuite()
        for path in paths:
            path = Path(path)
            if not test_file(path.as_posix()) or path.parent != directory or not path.is_file():
                raise ValueError(f"invalid selected test path: {path}")
            module = importlib.import_module(path.stem)
            if Path(module.__file__).resolve() != path.resolve():
                raise ValueError(f"selected test module resolved to another file: {path}")
            selected = loader.loadTestsFromModule(module)
            if not selected.countTestCases():
                raise ValueError(f"selected test module collected zero tests: {path}")
            suite.addTests(selected)
    else:
        suite = loader.discover(str(directory))
    if loader.errors:
        raise ValueError("test discovery failed: " + "\n".join(loader.errors))
    if not suite.countTestCases():
        raise ValueError(f"test suite collected zero tests: {directory}")
    if not unittest.TextTestRunner(verbosity=0, buffer=True,
                                   warnings="default" if not sys.warnoptions else None).run(suite).wasSuccessful():
        raise SystemExit(1)


def run_tests(value):
    # Separate processes preserve unittest discovery isolation between the
    # main and qualification trees (including their sys.path/module caches).
    command = [sys.executable, str(Path(__file__).resolve()), "suite"]
    if value["mode"] == "full":
        for directory in ("tests", "qualification"):
            subprocess.run([*command, directory], check=True)
    elif value["mode"] == "targeted":
        count = 0
        for field, directory in (("main", "tests"), ("qualification", "qualification")):
            paths = value[field]
            if any(not test_file(p) or PurePosixPath(p).parent.name != directory or not Path(p).is_file() for p in paths):
                raise ValueError("invalid selected test path")
            if paths:
                env = dict(os.environ)
                env["PYTHONPATH"] = os.pathsep.join((str(Path(directory).resolve()), env.get("PYTHONPATH", "")))
                subprocess.run([*command, directory, *paths], env=env, check=True)
                count += len(paths)
        if count == 0:
            raise ValueError("empty targeted plan")
    else:
        raise ValueError("test job received a non-test plan")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    local = sub.add_parser("plan")
    local.add_argument("base")
    local.add_argument("head")
    sub.add_parser("github")
    runner = sub.add_parser("run")
    runner.add_argument("plan")
    suite = sub.add_parser("suite", help="Run one isolated unittest tree or selected modules")
    suite.add_argument("directory", choices=("tests", "qualification"))
    suite.add_argument("paths", nargs="*")
    args = parser.parse_args()
    if args.command == "suite":
        run_suite(args.directory, args.paths)
        return
    if args.command == "run":
        run_tests(json.loads(args.plan))
        return
    value = github_plan() if args.command == "github" else plan(args.base, args.head)
    serialized = json.dumps(value, separators=(",", ":"))
    print(PLAN_RECORD + serialized if args.command == "github" else serialized)
    if args.command == "github":
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"mode={value['mode']}", f"versions={json.dumps(value['versions'])}", f"plan={serialized}", sep="\n", file=output)


if __name__ == "__main__":
    main()
