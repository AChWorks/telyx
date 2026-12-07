# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Private reusable plans and exact recovery inputs for the shared runner."""
from pathlib import Path
import json
from uuid import uuid4

from pydantic import ValidationError

from .config import FileLease, TelyxError, private_directory, private_stat, read_private_json, atomic_write
from .operator_values import GuidedValues
from .scenario import ScenarioRun, ScenarioMatrix, SCENARIO_ACTIONS, ARGUMENTS, step_model, validate_literals, plan_fingerprint
from .store import digest
from .bot_api import contains_token, redact_json
from .recovery import sync_directory
from .presentation import detail_lines
from .terminal import Back
from .operator import nonempty, integer, seconds
from .surface import search_methods
from .diagnostic import validation_issues


class ScenarioFiles:
    """Plan inputs only; results and status always come from the Core journal."""
    def __init__(self, state):
        self.state = state

    def root(self, kind, *, create=False):
        root = self.state / kind
        if create:
            private_directory(root)
            sync_directory(self.state)
        elif not root.exists() and not root.is_symlink():
            return None
        private_stat(root, directory=True)
        return root

    def records(self, kind):
        root = self.root(kind)
        if root is None:
            return []
        items = []
        for path in sorted(root.glob("*.json")):
            try:
                value = read_private_json(path)
                if kind == "scenario-plans":
                    if not isinstance(value.get("name"), str) or not value["name"]:
                        raise ValueError()
                    validate_plan({"run_id":"draft", **value["plan"]})
                else:
                    ScenarioRun.model_validate(value)
                items.append((path, value))
            except (TelyxError, KeyError, TypeError, AttributeError, ValueError):
                # Keep malformed files; do not turn them into executable plans.
                items.append((path, None))
        return items

    def save(self, name, plan, path=None, *, expected=None):
        validate_plan({"run_id":"draft", **plan})
        if contains_token({"name":name, "plan":plan}):
            raise TelyxError("scenario_sensitive_input")
        root = self.root("scenario-plans", create=True)
        if path is None:
            path = root / (uuid4().hex + ".json")
        if path.parent != root:
            raise TelyxError("invalid_scenario_file")
        lease = FileLease(root / ".plans.lock", create=True)
        try:
            if expected is not None and read_private_json(path) != expected:
                raise TelyxError("scenario_plan_changed")
            atomic_write(path, (json.dumps({"name":name,"plan":plan},ensure_ascii=False,indent=2)+"\n").encode())
            sync_directory(root)
        finally:
            lease.close()
        return path

    def remove(self, path, expected):
        lease = FileLease(path.parent / ".plans.lock", create=True)
        try:
            if read_private_json(path) != expected:
                raise TelyxError("scenario_plan_changed")
            path.unlink()
            sync_directory(path.parent)
        finally:
            lease.close()

    def retain_run(self, payload):
        plan = ScenarioRun.model_validate(payload)
        if contains_token(payload):
            raise TelyxError("scenario_sensitive_input")
        root = self.root("scenario-run-plans", create=True)
        path = root / (digest(payload["run_id"]) + ".json")
        # An exact plan is immutable once it has a run ID. Two terminals
        # racing on the same ID must never overwrite each other's inputs.
        import tempfile, os
        fd, raw = tempfile.mkstemp(prefix=".plan-", dir=root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(raw, path, follow_symlinks=False)
            except FileExistsError:
                existing = ScenarioRun.model_validate(read_private_json(path))
                if existing.run_id != plan.run_id or plan_fingerprint(existing) != plan_fingerprint(plan):
                    raise TelyxError("scenario_identity_conflict") from None
            # An existing exact link may be the result of a previously
            # interrupted directory fsync. Establish durability on both paths.
            sync_directory(root)
        finally:
            Path(raw).unlink(missing_ok=True)
        return path

    def original(self, run_id):
        root = self.root("scenario-run-plans")
        if root is None:
            return None
        path = root / (digest(run_id) + ".json")
        if not path.exists() and not path.is_symlink():
            return None
        payload = read_private_json(path)
        if payload.get("run_id") != run_id:
            raise TelyxError("scenario_identity_conflict")
        return payload


def validate_plan(payload):
    try:
        model = ScenarioRun.model_validate(payload)
        for step in model.steps:
            validate_literals(step, model.run_id)
        return model
    except ValidationError as exc:
        raise TelyxError("invalid_scenario_plan", issues=validation_issues(exc, ScenarioRun)) from None
    except ValueError:
        raise TelyxError("invalid_scenario_plan") from None


def display_plan(plan):
    # Preserve the exact private recovery input on disk; review/inspection
    # screens must not echo an invitation credential.
    value = json.loads(json.dumps(plan,ensure_ascii=False))
    for step in value.get("steps",[]):
        if step.get("action") in ("invite_inspect","invite_join") and "invite_hash" in step.get("args",{}):
            step["args"]["invite_hash"] = "[private invitation input]"
        if step.get("action") in ("folder_invite_inspect","folder_invite_join") and "invite_slug" in step.get("args",{}):
            step["args"]["invite_slug"] = "[private invitation input]"
    return redact_json(value)


# These are shortcuts for frequent jobs, not an alternate action catalog.
COMMON_ACTIONS = (
    ("Send a message", "send"),
    ("Wait for a response", "wait_event"),
    ("Start observation", "checkpoint"),
    ("Click an observed button", "click"),
    ("Read message history", "history"),
    ("Assert an expected value", "assert"),
    ("Check backend evidence", "backend_assert"),
    ("Provide fixture data", "fixture"),
)


def quick_bot_plan(scope, text, expected_text, timeout, *, reply, button=None, context=None):
    """Build an ordinary recoverable scenario from a simple test form."""
    context = dict(context or {})
    match = {"kind": "message", "outgoing": False, **context}
    if expected_text is not None:
        match["text"] = expected_text
    if reply:
        match["reply_to"] = {"$ref": "send", "path": ["result", "message_id"]}
    wait = {"after": {"$ref": "before", "path": ["result", "cursor"]},
            "match": match, "timeout_seconds": timeout}
    if button is not None:
        row, column, label = button
        wait["predicate"] = {"op": "equals", "path": ["buttons", row, column, "text"],
                             "value": label}
    if expected_text is None and button is None:
        raise TelyxError("invalid_scenario_plan")
    plan = {"steps": [
        {"id": "before", "action": "checkpoint", "scope": dict(scope)},
        {"id": "send", "action": "send", "scope": dict(scope),
         "args": {"text": text, **context}},
        {"id": "response", "action": "wait_event", "scope": dict(scope), "args": wait},
    ]}
    validate_plan({"run_id": "draft", **plan})
    return plan


class ScenarioMenu:
    def __init__(self, op):
        self.op, self.t = op, op.terminal
        self.files = ScenarioFiles(op.state)

    def execute(self, payload, *, retain=True):
        op, t = self.op, self.t
        if "cases" in payload:
            try:
                matrix=ScenarioMatrix.model_validate(payload)
            except ValidationError as exc:
                raise TelyxError("invalid_scenario_plan",issues=validation_issues(exc,ScenarioMatrix)) from None
            plans=matrix.plans()
            for plan in plans:
                self.files.retain_run(plan.model_dump(mode="json"))
            t.line("Matrix case inputs retained for exact individual recovery.","muted")
            result=op.call("scenario_matrix_run",payload)
            op.report(result)
            return result
        try:
            ScenarioRun.model_validate(payload)
        except ValidationError as exc:
            raise TelyxError("invalid_scenario_plan", issues=validation_issues(exc, ScenarioRun)) from None
        if retain:
            self.files.retain_run(payload)
        run_id = payload["run_id"]
        entries, _ = op.recovery.records("scenario")
        locator = next((p for p, record in entries if record["run_id"] == run_id), None)
        if locator is None:
            locator = op.recovery.remember("scenario", run_id=run_id)
        t.line(f"Run ID: {run_id}", "muted")
        try:
            t.line("Running scenario. Ctrl+C stops waiting; inspect the same run ID before retrying.", "warning")
            result = op.call("scenario_run", payload)
            if op.report(result) and op.resolved({"kind":"scenario","run_id":run_id},result):
                op.recovery.forget(locator)
            return result
        except KeyboardInterrupt:
            op.notice = ("Wait interrupted. Inspect the original run ID; do not repeat with a new ID.", "warning")
            raise Back() from None

    def new_run(self, plan, *, confirm=True):
        op, t = self.op, self.t
        op.ready()
        discovery = op.call("capabilities", {"method": "scenario_run"})
        if not discovery.get("ok"):
            op.report(discovery)
            return
        run_id = discovery["result"]["replay"]["new_id_prefix"] + str(uuid4())
        payload = {"run_id":run_id, **plan}
        validate_plan(payload)
        if not confirm or t.choice(["Run new scenario", "Cancel"], prompt=f"{len(plan['steps'])} steps | New run {run_id}") == 0:
            return self.execute(payload)

    def quick_test(self):
        op, t = self.op, self.t
        scope = dict(op.scoped())
        context = op.topic_arguments(scope)
        t.line(f"Quick bot test | {scope['network']} / {scope['account']} / {scope['target']}", "title")
        for key, value in context.items():
            t.line(f"{key}: {value}")
        text = t.ask("Message to send")
        while True:
            expected = t.ask("Exact expected response text (empty for button-only test)", allow_empty=True, cancel=False)
            label = t.ask("Expected button text (optional)", allow_empty=True, cancel=False)
            if expected or label:
                break
            t.line("Enter response text or a button to verify.", "warning")
        button = None
        if label:
            row = t.ask("Button row (1-based; default 1)", lambda v: integer(v or "1", 1), allow_empty=True, cancel=False)
            column = t.ask("Button column (1-based; default 1)", lambda v: integer(v or "1", 1), allow_empty=True, cancel=False)
            button = (row-1, column-1, label)
        reply = t.choice(["Match an exact reply to this message",
                          "Match incoming text/button after observation (unthreaded)"],
                         prompt="Response correlation") == 0
        if not reply:
            t.line("An unthreaded match is not proof that the sent message caused it. Use a unique test response when chats are concurrent.", "warning")
        timeout = t.ask("Timeout seconds (default 30)", lambda v: seconds(v or "30"), allow_empty=True, cancel=False)
        plan = quick_bot_plan(scope, text, expected or None, timeout, reply=reply,
                              button=button, context=context)
        selection = t.choice(["Run once", "Save reusable definition and run", "Cancel"],
                             prompt=f"Send to {scope['target']} and verify response?")
        if selection == 2:
            return
        if selection == 1:
            self.files.save(t.ask("Plan name", nonempty), plan)
            t.line("Reusable plan saved privately.", "success")
        return self.new_run(plan, confirm=False)

    def choose_action(self):
        t = self.t
        shortcuts = [(label, action) for label, action in COMMON_ACTIONS if action in SCENARIO_ACTIONS]
        while True:
            selected = t.choice([label for label, _ in shortcuts] + ["Find an action", "Browse all actions"],
                                prompt="Scenario action")
            if selected < len(shortcuts):
                return shortcuts[selected][1]
            try:
                if selected == len(shortcuts):
                    query = t.ask("Find an action (name or task words)")
                    actions = search_methods(query, scenario=True)
                    if not actions:
                        t.line("No matching actions. Try shorter task words or browse all actions.", "warning")
                        continue
                else:
                    actions = sorted(SCENARIO_ACTIONS)
                return actions[t.choice(actions, prompt="Matching scenario actions" if selected == len(shortcuts)
                                        else "All scenario actions")]
            except Back:
                continue

    def step(self, prior):
        op, t = self.op, self.t
        action = self.choose_action()
        step_id = op.alias_input("Step ID", [s["id"] for s in prior])
        scope = None
        from .models import CORE_METHODS, Scope
        if action not in ("assert","fixture"):
            spec = CORE_METHODS.get(action)
            if spec is not None and not issubclass(spec.model, Scope):
                alias, account = op.select_account()
                scope = {"network": account["network"], "account": alias}
            else:
                sources = [item for item in prior if item["action"] == "peer_associate"
                           and isinstance(item.get("scope"), dict)]
                if sources and action != "backend_assert":
                    mode = t.choice(["Use configured target", "Use a prior peer association"])
                else:
                    mode = 0
                if mode == 1:
                    source = sources[t.choice([f"{item['id']} | {item['scope']['account']} / {item['scope']['network']}"
                                               for item in sources])]
                    scope = {**source["scope"], "target_from": source["id"]}
                elif op.scope and t.choice(["Use active target", "Select target for this step"]) == 0:
                    scope = dict(op.scope)
                else:
                    scope = dict(op.select_target())
        # The authored step has its own exact scope, independent of
        # the active peer or conversation selected in the main menu.
        t.context = (" / ".join(scope[k] for k in ("network","account","target") if k in scope)
                     + (f" / Target from step {scope['target_from']}" if "target_from" in scope else "")) if scope else ""
        model = step_model(action)
        schema = model.model_json_schema()
        required, optional = ARGUMENTS[action]
        names = [name for name in schema["properties"] if name in required or name in optional]
        def stage(path, draft):
            op.ready()
            return op.stage_guided_artifact(path,draft,method=action,scope=scope)
        editor = GuidedValues(t,schema,references=[s["id"] for s in prior] if action != "fixture" else (),
                              artifact=stage if scope and "target" in scope else None)
        def draft(args):
            step = {"id":step_id,"action":action,"args":args}
            if scope is not None:
                step["scope"] = scope
            return step
        def validate(args):
            validate_plan({"run_id":"draft","steps":[*prior,draft(args)]})
        args = editor.fields(names, required, title=f"{action} optional fields", validate=validate)
        return draft(args)

    def author(self, record=None):
        t, op = self.t, self.op
        name = record[1]["name"] if record else t.ask("Plan name",nonempty)
        steps = list(record[1]["plan"]["steps"]) if record else []
        # Normalize named scopes from imported definitions without adding
        # another interpretation of the scenario format.
        if record and record[1]["plan"].get("scopes"):
            normalized = validate_plan({"run_id":"draft",**record[1]["plan"]})
            steps = [step.model_dump(exclude_none=True) for step in normalized.steps]
        while True:
            t.line(f"{name} | {len(steps)} steps", "title")
            for step in steps:
                t.line(f"{step['id']} | {step['action']}")
            choices = ["Add step"]
            if steps:
                choices += ["Edit / remove step", "Review and save", "Save and run"]
            action = t.choice(choices,prompt="Reusable scenario")
            if action == 0:
                try:
                    steps.append(self.step(steps))
                except Back:
                    pass
                except TelyxError as exc:
                    op.report({"ok":False,"error":exc.details})
                continue
            if action == 1:
                index = t.choice([f"{s['id']} | {s['action']}" for s in steps])
                edit = t.choice(["Replace step", "Remove step", "Cancel", "Set expected error / success"])
                if edit == 2:
                    continue
                try:
                    if edit == 3:
                        step = dict(steps[index])
                        if t.choice(["Expect success", "Expect an exact error"]) == 0:
                            step.pop("expect_error", None)
                        else:
                            kind = t.ask("Expected Telyx error kind", nonempty)
                            provider = t.ask("Provider error class (optional)", allow_empty=True, cancel=False).strip()
                            step["expect_error"] = {"kind": kind, **({"provider_error": provider} if provider else {})}
                        updated = steps[:index] + [step] + steps[index+1:]
                    else:
                        updated = steps[:index] + ([self.step(steps[:index])] if edit == 0 else []) + steps[index+1:]
                    if updated:
                        validate_plan({"run_id":"draft","steps":updated})
                    steps = updated
                except Back:
                    pass
                except TelyxError as exc:
                    op.report({"ok":False,"error":exc.details}, "Invalid step change - previous plan kept")
                continue
            plan = {"steps":steps}
            if not t.show("Review scenario plan",detail_lines(display_plan(plan))):
                continue
            self.files.save(name, plan, record[0] if record else None,
                            expected=record[1] if record else None)
            t.line("Reusable plan saved privately.", "success")
            if action == 3:
                self.new_run(plan)
            return

    def plans(self):
        t = self.t
        all_records = self.files.records("scenario-plans")
        if any(value is None for _,value in all_records):
            t.line("Invalid saved plan files were retained; inspect them locally.", "warning")
        records = [(path,value) for path,value in all_records if value is not None]
        selected = t.choice([value["name"] for _,value in records],prompt="Saved reusable plans")
        path, value = records[selected]
        action = t.choice(["Run as new scenario", "Edit plan", "Inspect plan", "Remove local plan"])
        if action == 0:
            self.new_run(value["plan"])
        elif action == 1:
            self.author((path,value))
        elif action == 2:
            t.show(value["name"],detail_lines(display_plan(value["plan"])))
        else:
            if t.choice(["Remove reusable definition only", "Cancel"]) == 0:
                self.files.remove(path, value)
                t.line("Definition removed; run inputs and journal retained.", "success")
                t.pause()

    def saved_runs(self):
        op,t = self.op,self.t
        op.ready()
        offset = 0
        while True:
            response = op.call("scenario_list",{"offset":offset})
            if not response.get("ok"):
                op.report(response)
                return
            page = response["result"]
            rows = page["runs"]
            labels = [f"{r['run_id']} | {r['status']} | {r['finished_steps']}/{r['started_steps']}" for r in rows]
            if page.get("next_offset") is not None:
                labels.append("Next page")
            if offset:
                labels.append("First page")
            choice = t.choice(labels,prompt="Recorded scenario runs")
            if choice >= len(rows):
                offset = page["next_offset"] if choice == len(rows) and page.get("next_offset") is not None else 0
                continue
            run = rows[choice]["run_id"]
            status = op.call("scenario_status",{"run_id":run})
            if not op.report(status,"Scenario run"):
                return
            from .operator_evidence import EvidenceMenu
            if t.choice(["Return to run actions", "Export run evidence"]) == 1:
                EvidenceMenu(op).export_json(status, "scenario-run.json")
            original = self.files.original(run)
            if original and status.get("status") in ("interrupted","outcome_unknown"):
                if t.choice(["Recover exact saved plan", "Keep for later"]) == 0:
                    self.execute(original)
            return

    def recover(self):
        op,t = self.op,self.t
        records = [(path,value) for path,value in self.files.records("scenario-run-plans") if value is not None]
        selected = t.choice([value["run_id"] for _,value in records],prompt="Exact saved run plans")
        path,payload = records[selected]
        op.ready()
        status = op.call("scenario_status",{"run_id":payload["run_id"]})
        if not op.report(status,"Original run status"):
            return
        action = t.choice(["Execute / reconcile original run ID", "Remove saved input only", "Keep for later"])
        if action == 0:
            self.execute(payload)
        elif action == 1:
            if t.choice(["Remove exact local input (journal retained)", "Cancel"],
                        prompt="Without this file, recovery requires your original plan.") == 0:
                private_stat(path)
                path.unlink()
                sync_directory(path.parent)
                t.line("Saved input removed; journal and recovery reference retained.", "success")
                t.pause()
