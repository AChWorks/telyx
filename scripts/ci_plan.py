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

WORKFLOW = ".github/workflows/validation.yml"
VERSIONS = ["3.11", "3.13"]
INSTALLER = {"install.sh", "bootstrap.sh", "scripts/launcher.py", "scripts/build-release-installer.sh"}
INSTALLER_TESTS = {"tests/test_bootstrap.py", "tests/test_installer.py", "tests/test_launcher.py"}
SHA = re.compile(r"[0-9a-f]{40}")
RUN_NAME = "Telyx validation "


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


def tree(source, path):
    # ast.parse alone accepts some invalid constructs, e.g. a top-level return.
    compile(source, path, "exec")
    return ast.parse(source, filename=path, type_comments=True, feature_version=(3, 11))


def presentation_file(path):
    return path == "src/telyx/terminal.py" or bool(re.fullmatch(r"src/telyx/operator(?:_[a-z_]+)?\.py", path))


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
        self.receivers = {"t", "self.t", "self.terminal"} if path != "src/telyx/terminal.py" else {"self"}
        self.choices = []

    def visit_Call(self, node):
        self.generic_visit(node)
        func = node.func
        if not isinstance(func, ast.Attribute) or dotted_name(func.value) not in self.receivers:
            return node
        if func.attr == "line" and node.args and literal(node.args[0]):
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


def probe_file(path):
    return bool(re.fullmatch(r"qualification/probe_[a-zA-Z0-9_]+\.py", path))


def selected_tests(head, seeds, presentation):
    files = [os.fsdecode(p) for p in git("ls-tree", "-r", "-z", "--name-only", head, "tests", "qualification").split(b"\0") if p]
    modules = [p for p in files if test_file(p) or probe_file(p)]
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
        if presentation and test_file(path) and (any(name.startswith(("telyx.operator", "telyx.terminal")) for name in imported)
                or b"telyx.cli" in src or b"pty.openpty" in src):
            seeds.add(path)
    if not seeds <= set(modules):
        raise ValueError("missing selected test or fixture")
    affected = set(seeds)
    while True:
        added = {p for p, deps in dependencies.items() if deps & affected} - affected
        if not added:
            break
        affected.update(added)
    result = sorted(p for p in affected if test_file(p))
    if not result:
        raise ValueError("no affected tests found")
    return {"main": [p for p in result if p.startswith("tests/")],
            "qualification": [p for p in result if p.startswith("qualification/")]}


def plan(base, head):
    if not base or not SHA.fullmatch(base) or not SHA.fullmatch(head) or base == "0" * 40:
        return full("missing or unsupported comparison base")
    try:
        git("merge-base", "--is-ancestor", base, head)
        seeds = set()
        presentation = False
        for path, old_mode, new_mode, old, new, status in changes(base, head):
            if (old_mode, new_mode) not in {("100644", "100644"), ("000000", "100644"), ("100644", "000000"), ("100755", "100755")}:
                return full("file type or mode changed")
            if documentation(path, status) and (old_mode != "100755" and new_mode != "100755"):
                if new_mode != "000000":
                    data = git("cat-file", "blob", new).decode("utf-8")
                    if "\x00" in data:
                        return full("non-text Markdown input")
                continue
            if status == "M" and path.endswith(".py") and path.startswith(("src/telyx/", "tests/", "qualification/")) and old_mode == new_mode == "100644":
                copy = python_copy(path, old, new)
                if copy == "comment":
                    continue
                if copy == "display":
                    presentation = True
                    continue
            if status in {"M", "A"} and (test_file(path) or probe_file(path)):
                seeds.add(path)
            elif status == "M" and path in INSTALLER:
                seeds.update(INSTALLER_TESTS)
            else:
                return full(f"shared, packaging, CI or unclassified input: {path}")
        if not seeds and not presentation:
            return none("only documentation or unchanged Python semantics")
        versions = ["3.13"] if presentation and not seeds else VERSIONS
        return {**selected_tests(head, seeds, presentation), "mode": "targeted",
                "versions": versions, "reason": "affected tests, transitive fixture users and/or terminal presentation"}
    except (OSError, subprocess.SubprocessError, ValueError, SyntaxError, UnicodeError, tokenize.TokenError):
        return full("comparison or dependency analysis unavailable")


def gh_get(path):
    return json.loads(subprocess.check_output(["gh", "api", path], stderr=subprocess.PIPE, timeout=15))


def prior_pr_validation(repo, base, head, versions, get=gh_get):
    """Reuse only a successful PR run on the same tested tree AND parents."""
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
            required = {"plan": "Select validation from actual change",
                        **{f"python ({v})": "Run selected offline tests" for v in versions}}
            # A green workflow alone is insufficient if a necessary job or
            # its test step was skipped, absent, or not actually successful.
            for name, step in required.items():
                matching = [j for j in jobs if j.get("name") == name]
                if len(matching) != 1 or matching[0].get("conclusion") != "success":
                    return None
                steps = [s for s in matching[0].get("steps", []) if s.get("name") == step]
                if len(steps) != 1 or steps[0].get("conclusion") != "success":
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
            run = prior_pr_validation(os.environ["GITHUB_REPOSITORY"], base, head, result["versions"])
            if run is not None:
                return none(f"identical successful PR validation run {run}; exact tree and parents verified")
        return result
    return full("manual, merge queue or other explicit validation")


def run_tests(value):
    if value["mode"] == "full":
        for directory in ("tests", "qualification"):
            subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", directory, "-q"], check=True)
    elif value["mode"] == "targeted":
        count = 0
        for field, directory in (("main", "tests"), ("qualification", "qualification")):
            paths = value[field]
            if any(not test_file(p) or PurePosixPath(p).parent.name != directory or not Path(p).is_file() for p in paths):
                raise ValueError("invalid selected test path")
            if paths:
                env = dict(os.environ)
                env["PYTHONPATH"] = os.pathsep.join((str(Path(directory).resolve()), env.get("PYTHONPATH", "")))
                subprocess.run([sys.executable, "-m", "unittest", "-q", *(PurePosixPath(p).stem for p in paths)], env=env, check=True)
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
    args = parser.parse_args()
    if args.command == "run":
        run_tests(json.loads(args.plan))
        return
    value = github_plan() if args.command == "github" else plan(args.base, args.head)
    serialized = json.dumps(value, separators=(",", ":"))
    print(serialized)
    if args.command == "github":
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"mode={value['mode']}", f"versions={json.dumps(value['versions'])}", f"plan={serialized}", sep="\n", file=output)


if __name__ == "__main__":
    main()
