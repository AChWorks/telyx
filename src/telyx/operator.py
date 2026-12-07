# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Human-oriented terminal client over the existing private API and registry."""
from __future__ import annotations

import asyncio
import base64
from collections import Counter
from copy import deepcopy
from contextlib import contextmanager
import stat
from importlib.metadata import version
import json
import hashlib
import math
import os
from pathlib import Path
import subprocess
import signal
import threading
import sys
import tempfile
import time
from uuid import uuid4

from .artifacts import BUFFER, hash_stream
from .config import FileLease, TelyxError, configure, private_stat, state_directory, registry_bytes, validate_registry, session_replacement_matches
from .local_api import request
from .models import PRIVATE_DURABLE_OPERATIONS
from .operator_credentials import CredentialFiles, hidden_value, secret_entry
from .recovery import Recovery
from .presentation import ERRORS, describe, detail_lines, report_lines, tunnel_lines, tunnel_summary
from .terminal import Back, EndInput, Terminal


def nonempty(value):
    if not value.strip():
        raise ValueError("Enter a nonempty value.")
    return value.strip()


def integer(value, minimum=0):
    try:
        number = int(value)
    except ValueError:
        raise ValueError("Enter a whole number.") from None
    if number < minimum:
        raise ValueError(f"Enter a number of at least {minimum}.")
    return number


def seconds(value):
    try:
        number = float(value)
    except ValueError:
        raise ValueError("Enter a number of seconds.") from None
    if not math.isfinite(number) or number < 0:
        raise ValueError("Enter a finite, non-negative duration in seconds.")
    return number


def json_object(value):
    try:
        result = json.loads(value)
    except ValueError:
        raise ValueError("Enter a valid JSON object.") from None
    if not isinstance(result, dict):
        raise ValueError("Enter a JSON object, not a list or scalar.")
    return result


class Operator:
    def __init__(self, state, terminal=None, *, invoke=None, process_factory=None, tunnel_manager=None):
        self.state = state
        self.terminal = terminal or Terminal()
        self.invoke = invoke or self.local_invoke
        self.process_factory = process_factory or subprocess.Popen
        self.owned = None
        self.service_log = None
        self.scope = None
        self.topic_context = None
        self.active_account = None
        self.notice = None
        self.recovery = Recovery(state)
        self.last_operation = None
        self.registry = {"accounts": {}}
        self.running = False
        self.connection = "Not verified"
        self.version = version("telyx")
        if tunnel_manager is None:
            from .tunnel import TunnelManager
            tunnel_manager = TunnelManager(state)
        self.tunnel = tunnel_manager

    def local_invoke(self, method, payload):
        async def invoke():
            if method in ("status", "diagnostics"):
                try:
                    return await asyncio.wait_for(request(self.state, method, payload, operator=True), timeout=5)
                except TimeoutError:
                    return {"ok": False, "error": {"kind": "core_transport_unavailable", "stage": "local_health"}}
            return await request(self.state, method, payload, operator=True)
        return asyncio.run(invoke())

    def call(self, method, payload=None):
        return self.invoke(method, {} if payload is None else payload)

    def registry_bytes(self):
        path = self.state / "config.json"
        if path.exists() or path.is_symlink():
            private_stat(path)
            return path.read_bytes()
        return None

    def read_registry(self):
        raw = self.registry_bytes()
        if raw is None:
            return {"accounts": {}}, None
        from .config import validate_registry
        from .diagnostic import exception_details
        try:
            value = json.loads(raw)
        except (UnicodeError, ValueError) as exc:
            raise TelyxError("invalid_private_json", **exception_details(exc)) from None
        return validate_registry(value).registry_data(), raw

    def snapshot(self):
        try:
            self.registry, _ = self.read_registry()
        except (TelyxError, OSError) as exc:
            self.registry = {"accounts": {}}
            details = exc.details if isinstance(exc, TelyxError) else {"kind": "private_state_missing", "type": type(exc).__name__}
            self.notice = (describe({"error": details})[0], "error")
        # Status is local, not a login or a Telegram probe.
        status = self.call("status") if (self.state / "api.sock").exists() or self.owned else None
        self.running = bool(status and status.get("ok"))
        if self.running:
            self.registry = {"accounts": status["accounts"]}
        accounts = self.registry["accounts"]
        if self.scope:
            account = accounts.get(self.scope["account"])
            if (account is None or account["network"] != self.scope["network"] or
                    self.scope["target"] not in account["targets"]):
                self.scope = None
                self.topic_context = None
        self.connection = "Not verified" if self.running else "Core stopped / unavailable"
        if self.scope and self.running:
            value = self.call("diagnostics", self.scope)
            if value.get("ok"):
                connection = value["result"]["connection"]
                self.connection = ("Transport connected" if connection["transport_connected"]
                                   else "Not connected")
                if value["result"].get("association") == "verification_required":
                    self.connection += " / identity verification required"

    def header(self, section):
        self.terminal.clear()
        t = self.terminal
        t.context = (" / ".join(self.scope[k] for k in ("network", "account", "target"))
                     if self.scope else "Setup: Add account" if not self.registry["accounts"]
                     else "No target selected")
        compact = t.fullscreen and (t.size().lines <= 14 or t.width <= 42)
        t.line(section if compact else f"Telyx  {self.version}  |  {section}", "title")
        if t.size().lines >= 18:
            t.line("Telegram management, development & testing toolkit", "muted")
        if not compact:
            t.line("github.com/AChWorks/telyx", "muted")
        core_label = ("Running (menu-owned)" if self.owned is not None and self.owned.poll() is None
                      else "Running (existing service)") if self.running else "Stopped / unavailable"
        t.line(f"Core: {core_label}", "success" if self.running else "warning")
        if compact and self.scope:
            t.line(t.context, "muted")
        elif self.scope:
            t.line(f"Network: {self.scope['network']}  |  Account: {self.scope['account']}")
            t.line(f"Target: {self.scope['target']}  |  {self.connection}",
                   "success" if self.connection == "Transport connected" else "warning")
        else:
            t.line(f"Accounts: {len(self.registry['accounts'])}  |  No target selected", "muted")
            if not self.registry["accounts"]:
                t.line("Setup: Add account" if compact else "First setup: Accounts & sessions > Add account", "warning")
        if not compact:
            t.line("-" * min(t.width, 72), "muted")
        if self.notice:
            t.line(*self.notice)
            self.notice = None

    def report(self, result, title="Result", *, command=None, action=None):
        try:
            return self.terminal.show(title, report_lines(result, command=command, action=action))
        except Back:
            return False

    def ready(self):
        self.snapshot()
        if not self.running:
            self.start_core()
            self.snapshot()
        if not self.running:
            self.notice = (ERRORS["core_transport_unavailable"], "warning")
            raise Back()

    def select_account(self):
        self.snapshot()
        accounts = self.registry["accounts"]
        if not accounts:
            self.notice = ("No account configured. Use Accounts & sessions to adopt or enroll a session.", "warning")
            raise Back()
        aliases = list(accounts)
        alias = aliases[self.terminal.choice([f"{name} ({accounts[name]['network']})" for name in aliases],
                                             prompt="Select an account")]
        self.terminal.context = f"{accounts[alias]['network']} / {alias}"
        return alias, accounts[alias]

    def select_target(self):
        alias, account = self.select_account()
        targets = list(account["targets"])
        if not targets:
            self.notice = ("No targets for this account. Add a target in Targets & bot lifecycle.", "warning")
            raise Back()
        target = targets[self.terminal.choice(targets, prompt="Select a target")]
        self.scope = {"network": account["network"], "account": alias, "target": target}
        if self.topic_context and self.topic_context[0]!=self.scope:
            self.topic_context=None
        self.active_account=alias
        self.terminal.context = " / ".join(self.scope[k] for k in ("network","account","target"))
        return self.scope

    def scoped(self):
        self.ready()
        return self.scope or self.select_target()

    def account_scope(self, *, choose=False):
        self.ready()
        if not choose:
            alias=self.scope["account"] if self.scope else self.active_account
            account=self.registry["accounts"].get(alias)
            if account is not None:
                self.active_account=alias
                return {"network":account["network"],"account":alias}
        alias,account=self.select_account()
        self.active_account=alias
        return {"network":account["network"],"account":alias}

    def target_kind(self,scope):
        try:
            registry,_=self.read_registry()
            return registry["accounts"][scope["account"]]["targets"][scope["target"]].get("kind","bot")
        except (OSError,TelyxError,KeyError):
            return None

    def topic_arguments(self, scope=None):
        scope=self.scope if scope is None else scope
        if self.topic_context is not None and scope==self.topic_context[0]:
            return dict(self.topic_context[1])
        return {}

    def select_topic(self):
        t=self.terminal
        scope=dict(self.scoped())
        if self.target_kind(scope)=="monoforum":
            self.select_user_thread(scope)
            return
        mode=t.choice(["Entire chat","Select forum topic by ID","Browse forum topics"],
                      prompt="Chat context | "+"/".join(scope.values()))
        if mode==0:
            self.topic_context=None
            return
        if mode==1:
            topic_id=t.ask("Forum topic ID",lambda v:integer(v,1))
        else:
            query=t.ask("Topic search (blank for all)",allow_empty=True,cancel=False)
            offset=0
            previous=[]
            while True:
                response=self.call("topic_list",{**scope,"offset":offset,"limit":20,**({"query":query} if query else {})})
                if not response.get("ok"):
                    self.report(response,"Forum topics")
                    return
                page=response["result"]
                rows=[row for row in page["topics"] if row.get("state")=="active"]
                actions=[(f"{row['title']} | #{row['topic_id']}",row["topic_id"]) for row in rows]
                if page.get("next_offset") is not None:
                    actions.append(("Next provider page","next"))
                if previous:
                    actions.append(("Previous provider page","previous"))
                if not page.get("complete"):
                    t.line("Provider results are incomplete or paged.","warning")
                if not actions:
                    t.line("No active topics on this page.","muted")
                    t.pause()
                    return
                selected=actions[t.choice([label for label,_ in actions],prompt="Choose topic")][1]
                if selected=="next":
                    previous.append(offset);offset=page["next_offset"]
                elif selected=="previous":
                    offset=previous.pop()
                else:
                    topic_id=selected
                    break
        verified=self.call("topic_read",{**scope,"topic_id":topic_id})
        if not verified.get("ok") or verified.get("result",{}).get("state")!="active":
            self.report(verified if not verified.get("ok") else {"ok":False,"error":{"kind":"forum_topic_unavailable"}})
            return
        self.topic_context=(scope,{"topic_id":topic_id})
        t.line(f"Selected topic #{topic_id}","success")
        t.pause()

    def select_user_thread(self,scope):
        t=self.terminal
        mode=t.choice(["Entire chat","Select user thread by ID","Browse user threads"],
                      prompt="Chat context | "+"/".join(scope.values()))
        if mode==0:
            self.topic_context=None
            return
        if mode==1:
            uid=t.ask("User thread ID",lambda v:integer(v,1))
        else:
            offset=0
            previous=[]
            while True:
                response=self.call("monoforum_list",{**scope,"offset":offset,"limit":20})
                if not response.get("ok"):
                    self.report(response,"User threads")
                    return
                page=response["result"]
                actions=[(f"User #{row['marked_id']} | {row['unread_count']} unread",row["marked_id"]) for row in page["peers"]]
                if page.get("next_offset") is not None:
                    actions.append(("Next provider page","next"))
                if previous:
                    actions.append(("Previous provider page","previous"))
                if not page.get("complete"):
                    t.line("Provider results are incomplete or paged.","warning")
                if not actions:
                    t.line("No user threads on this page.","muted")
                    t.pause()
                    return
                selected=actions[t.choice([label for label,_ in actions],prompt="Choose user thread")][1]
                if selected=="next":
                    previous.append(offset);offset=page["next_offset"]
                elif selected=="previous":
                    offset=previous.pop()
                else:
                    uid=selected
                    break
        verified=self.call("monoforum_read",{**scope,"thread_peer_id":uid})
        if not verified.get("ok") or verified.get("result",{}).get("thread_peer_id")!=uid:
            self.report(verified if not verified.get("ok") else {"ok":False,"error":{"kind":"monoforum_thread_identity_unconfirmed"}})
            return
        self.topic_context=(scope,{"thread_peer_id":uid})
        t.line(f"Selected user thread #{uid}","success")
        t.pause()

    def verify_topic_message(self, message_id):
        topic=self.topic_arguments()
        if topic:
            result=self.call("message_interaction_read",{**self.scope,**topic,"message_id":message_id})
            if not result.get("ok"):
                self.report(result,"Message in selected conversation")
                raise Back()


    def recovery_records(self, kind=None):
        entries, invalid = self.recovery.records(kind)
        if invalid:
            self.terminal.line(f"{invalid} invalid or unreadable recovery file(s). They were left untouched.", "warning")
        return entries

    @staticmethod
    def recovery_label(record):
        if record["kind"] == "operation":
            return (f"Operation {record['operation_id']} | "
                    f"{record['network']} / {record['account']} / {record.get('target', 'account scope')}")
        if record["kind"] == "scenario":
            return f"Scenario run {record['run_id']}"
        label = f"Session for verification/adoption ({record['network']}): {record['session']}"
        if record.get("api_file"):
            label += f" | API application: {record['api_file']}"
        return label

    def choose_recovery(self, kind):
        entries = self.recovery_records(kind)
        if not entries:
            return None
        index = self.terminal.choice([self.recovery_label(record) for _, record in entries]
                                     + ["Enter ID manually"], prompt="Select a saved reference")
        return entries[index] if index < len(entries) else None

    @staticmethod
    def resolved(record, result):
        if record["kind"] == "operation":
            return (result.get("operation_id") == record["operation_id"]
                    and result.get("outcome") in ("confirmed", "provider_rejected", "not_submitted"))
        return (result.get("run_id") == record["run_id"]
                and result.get("status") == "passed" and result.get("ok") is True)

    def inspect_recovery(self, entry):
        path, record = entry
        method = (("operation" if "target" in record else "account_operation")
                  if record["kind"] == "operation" else "scenario_status")
        result = self.call(method, {key: value for key, value in record.items() if key != "kind"})
        if self.report(result):
            if self.resolved(record, result):
                self.recovery.forget(path)
            else:
                self.terminal.line("The reference is not confirmed. Keep it for later reconciliation or explicitly remove only the reference.", "warning")
                if self.terminal.choice(["Keep reference", "Remove reference (journal and evidence unchanged)"]) == 1:
                    self.recovery.forget(path)

    def perform(self, method, payload, *, scope=None):
        scope = self.scope if scope is None else scope
        # The replay prefix is public metadata; private durable methods must
        # not be added to the public capability registry to allocate an ID.
        discovery = self.call("capabilities", {"method": "capabilities" if method in PRIVATE_DURABLE_OPERATIONS else method})
        if not discovery.get("ok"):
            self.report(discovery)
            return
        op = discovery["result"].get("replay", {}).get("new_id_prefix", "") + str(uuid4())
        self.last_operation = {**scope, "operation_id": op}
        # Persist the exact locator before dispatch, without duplicating
        # arguments, results or credentials from the core journal.
        path = self.recovery.remember("operation", **self.last_operation)
        self.terminal.line(f"Operation ID: {op}", "muted")
        self.terminal.line("Request in progress. Ctrl+C stops waiting, not necessarily the operation.", "warning")
        try:
            result = self.call(method, {**scope, **payload, "operation_id": op})
        except KeyboardInterrupt:
            self.notice = (f"Wait interrupted. Inspect operation {op}; do not repeat blindly.", "warning")
            raise Back() from None
        if self.report(result) and self.resolved({"kind": "operation", **self.last_operation}, result):
            self.recovery.forget(path)
        return result

    def stop_owned(self):
        if self.owned is None:
            return
        proc = self.owned
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                # Never force-kill an owner that may be finalizing a mutation.
                raise TelyxError("core_stop_pending") from None
        if self.service_log is not None:
            self.service_log.close()
            self.service_log = None
        self.owned = None

    def start_core(self):
        self.snapshot()
        if self.running:
            self.notice = ("Reusing the already running core.", "success")
            return
        self.tunnel.require_no_pending()
        if self.tunnel.configured():
            self.tunnel.start_core()
            self.notice = ("Persistent private core started.", "success")
            return
        if self.owned is not None:
            if self.owned.poll() is None:
                raise TelyxError("core_start_pending")
            self.stop_owned()
        if not (self.state / "config.json").exists():
            self.edit_registry(lambda data: None, start_after=False)
        self.terminal.line("Starting private local core...", "muted")
        # Keep child diagnostics private and independent of the alternate screen.
        self.service_log = tempfile.TemporaryFile(mode="w+", encoding="utf-8", dir=self.state)
        try:
            self.owned = self.process_factory(
                [sys.executable, "-m", "telyx.cli", "--state", str(self.state), "serve"],
                stdin=subprocess.DEVNULL, stdout=self.service_log, stderr=self.service_log,
                start_new_session=True)
        except BaseException:
            self.service_log.close()
            self.service_log = None
            raise
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.owned.poll() is not None:
                self.service_log.seek(0)
                value = self.service_log.read()
                self.stop_owned()
                try:
                    details = json.loads(value.splitlines()[-1])
                except (ValueError, IndexError):
                    details = {"error": {"kind": "core_start_failed"}}
                self.report(details, "Core could not start")
                return
            if (self.state / "api.sock").exists() and self.call("status").get("ok"):
                self.notice = ("Private core started.", "success")
                return
            time.sleep(.05)
        self.notice = ("Core startup is still unconfirmed. Check Core service; no second owner was started.", "warning")

    @contextmanager
    def offline_owner(self, *, start_after=True):
        """Temporarily pause only the owner this terminal can manage."""
        self.snapshot()
        restart = self.owned is not None and self.owned.poll() is None
        self.tunnel.require_no_pending()
        managed = self.tunnel.configured()
        managed_restart = managed and self.tunnel.core_owned()
        if self.running and not (restart or managed_restart):
            raise TelyxError("session_owner_active")
        previous = None
        resumed = None
        update = None
        if managed:
            update = self.tunnel.verified_update()
            if managed_restart or self.tunnel.active(self.tunnel.core_unit):
                previous = (self.tunnel.active(self.tunnel.core_unit),
                            self.tunnel.active(self.tunnel.tunnel_unit))
        if restart:
            self.terminal.line("Pausing the core started by this menu.", "muted")
            self.stop_owned()
        try:
            if previous is not None:
                self.terminal.line("Pausing the Telyx-managed services.", "muted")
                self.tunnel.pause_core()
            yield
        finally:
            primary = sys.exception()
            if previous is not None and start_after:
                try:
                    resumed = self.tunnel.resume_core(previous, updating=update is not None)
                    self.snapshot()
                except TelyxError as restore:
                    if primary is None:
                        raise
                    resumed = {"ok": False, "error": restore.details}
                if primary is not None and resumed is not None and not resumed["ok"]:
                    if isinstance(primary, TelyxError):
                        primary.details["restore_error"] = resumed["error"]
                    self.terminal.line("Managed service restoration is incomplete. " +
                                       describe(resumed)[0], "warning")
            elif restart and start_after:
                self.start_core()
                self.snapshot()
        if (restart or managed_restart) and start_after and not self.running:
            self.notice = ("Local work completed, but the core did not restart. Check Core service.", "warning")
        elif resumed is not None and not resumed["ok"]:
            self.notice = ("Local work completed, but tunnel restoration is incomplete. " + describe(resumed)[0], "warning")

    def edit_registry(self, mutate, *, start_after=True, baseline=None, verify=None):
        data, expected = self.read_registry() if baseline is None else baseline
        mutate(data)
        with self.offline_owner(start_after=start_after):
            fd, name = tempfile.mkstemp(prefix=".operator-config-", dir=self.state)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(data, stream, ensure_ascii=False)
                configure(self.state, Path(name), expected_config=expected, verify=verify)
            finally:
                Path(name).unlink(missing_ok=True)
        if self.notice and self.notice[1] == "warning" and self.notice[0].startswith("Local work completed,"):
            self.notice = (self.notice[0].replace("Local work completed,", "Registry saved,", 1), "warning")
        else:
            self.notice = ("Registry saved. Existing session and evidence files were preserved.", "success")

    def edit_credential_registry(self, mutate, *, baseline, retained_path=None):
        try:
            self.edit_registry(mutate, baseline=baseline)
        except TelyxError as exc:
            if retained_path is None:
                raise
            # A registry commit or service restoration may already have
            # occurred. Do not delete a credential that might now be used.
            details = dict(exc.details)
            kind = details.pop("kind")
            raise TelyxError(kind, **details, retained_credential_path=retained_path) from None
        except (OSError, ValueError, KeyboardInterrupt) as exc:
            if retained_path is None:
                raise
            raise TelyxError("credential_registration_unconfirmed",
                             type=type(exc).__name__, retained_credential_path=retained_path) from None

    def private_path(self, value, *, existing=True):
        path = (self.state / Path(value).expanduser()).absolute()
        if existing:
            try:
                private_stat(path)
            except TelyxError as exc:
                raise ValueError(describe({"error": exc.details})[0]) from None
        else:
            try:
                private_stat(path.parent, directory=True)
            except TelyxError as exc:
                raise ValueError(describe({"error": exc.details})[0]) from None
        return str(path)

    def alias_input(self, prompt, names):
        def validate(value):
            if not value.strip():
                raise ValueError("Enter a nonempty alias.")
            if value in names:
                raise ValueError("That alias already exists. Enter a different alias.")
            return value
        return self.terminal.ask(prompt, validate)

    def api_path(self, value):
        from .config import load_api_config
        path = self.private_path(value)
        try:
            load_api_config(Path(path))
        except (TelyxError, ValueError):
            raise ValueError("The private API file must contain a positive api_id and nonempty api_hash.") from None
        return path

    def choose_api_file(self, accounts):
        t = self.terminal
        files = CredentialFiles(self.state)
        try:
            managed, invalid = files.applications()
        except (TelyxError, OSError):
            # A damaged managed store must not hide usable existing external
            # application references or prevent an explicit advanced import.
            managed, invalid = {}, 0
            t.line("Saved application storage is unavailable. Check private state permissions; existing API files can still be selected.", "warning")
        existing = {path: [] for path in managed}
        for alias, account in accounts.items():
            try:
                path = self.api_path(account["api_file"])
            except ValueError:
                continue
            existing.setdefault(path, []).append(alias)
        if invalid:
            t.line(f"{invalid} incomplete or invalid saved API application(s); existing files were kept.", "warning")
        actions = [("new", "Add new API application")]
        if existing:
            actions.append(("reuse", "Reuse existing API application"))
        actions.append(("import", "Import existing API JSON file (advanced)"))
        action = actions[t.choice([label for _, label in actions], prompt="Telegram API Application")][0]
        if action == "new":
            t.line("Get your application's API ID and API Hash from my.telegram.org.", "muted")
            name = t.ask("Application name", nonempty)
            api_id = t.ask("API ID", lambda value: integer(value, 1))
            api_hash = hidden_value(t, "API Hash (hidden)", bool, "Enter a nonempty API Hash.")
            path = files.create_application(name, api_id, api_hash)
            t.line("API application saved securely. Reuse it for another account.", "success")
            return path
        if action == "reuse":
            paths = list(existing)
            labels = []
            counts = Counter(managed.values())
            for path in paths:
                accounts_label = ", ".join(existing[path])
                if path in managed:
                    label = managed[path]
                    # Disambiguate independently saved apps with equal names
                    # and API IDs without revealing their credential values.
                    if counts[label] > 1:
                        label += f" [{Path(path).parent.name}]"
                    if accounts_label:
                        label += f" — accounts: {accounts_label}"
                else:
                    label = "API application for " + accounts_label
                labels.append(label)
            return paths[t.choice(labels, prompt="Choose saved API application")]
        return t.ask("Path to private API JSON (api_id, api_hash)", self.api_path)

    def credential_path(self, field, *, allow_destination=False):
        def validate(raw):
            candidate = (self.state / Path(raw).expanduser()).absolute()
            return self.private_path(raw, existing=(
                not allow_destination or candidate.exists() or candidate.is_symlink()))
        return self.terminal.ask("Private bot token file or destination" if field == "token_file"
                                 else "Private webhook secret file", validate)

    def session_path(self, value):
        path = self.private_path(value)
        if Path(path).suffix != ".session":
            raise ValueError("Select a Telethon SQLite file ending in .session.")
        return path

    def add_account(self, alias, network, api, session, user_id=None, *, baseline=None):
        def mutate(data):
            if alias in data["accounts"]:
                raise TelyxError("account_alias_exists")
            entry = {"network": network, "api_file": api, "session_file": session, "targets": {}}
            if user_id is not None:
                entry["user_id"] = user_id
            data["accounts"][alias] = entry
        baseline=self.read_registry() if baseline is None else baseline
        self.snapshot()
        if self.running and baseline[1] is not None:
            payload={
                "network":network,"account":alias,"api_file":api,"session_file":session,
                "user_id":user_id,
                "expected_registry_sha256":hashlib.sha256(baseline[1]).hexdigest()}
            response=self.call("operator_account_add",payload)
            if response.get("outcome")=="local_effect_unknown":
                # Inspect the durable exact entry before confirming the live
                # registration. Only a matching committed registration can
                # be reconciled; never request another login or replace a
                # conflicting account after a lost local response.
                try:
                    current,_=self.read_registry()
                    expected_entry={"network":network,"api_file":api,
                                    "session_file":session,"targets":{}}
                    if user_id is not None:
                        expected_entry["user_id"]=user_id
                    matches=current["accounts"].get(alias)==expected_entry
                except (OSError,TelyxError):
                    matches=False
                if matches:
                    response=self.call("operator_account_add",payload)
            if not response.get("ok"):
                error=dict(response.get("error") or {"kind":"registry_commit_unconfirmed"})
                kind=error.pop("kind")
                raise TelyxError(kind,**error)
            self.notice=("Registry saved. Existing session and evidence files were preserved.","success")
            self.snapshot()
        else:
            self.edit_registry(mutate, baseline=baseline)
        # Adoption alone does not prove the retained login.
        # A fresh login has already verified both actual network and user.
        if user_id is not None:
            self.recovery.forget_session(network, Path(session).resolve())

    def verify_account(self):
        self.ready()
        alias, account = self.select_account()
        registry, expected = self.read_registry()
        entry = registry["accounts"].get(alias)
        result = self.call("account_identity", {"network": account["network"], "account": alias})
        user_id = result.get("result", {}).get("user_id") if result.get("ok") else None
        if (type(user_id) is int and user_id > 0 and entry is not None
                and entry["network"] == account["network"]
                and entry.get("user_id", user_id) == user_id
                and self.registry_bytes() == expected):
            session = (self.state / Path(entry["session_file"]).expanduser()).resolve()
            self.recovery.forget_session(account["network"], session)
        self.report(result)

    def adopt(self, network):
        self.header("Adopt enrolled account")
        t = self.terminal
        t.line(f"Selected network: {network.title()} Network.", "muted")
        t.line("Use an already authorized Telethon user session and select its Telegram API application.")
        t.line("No login code, session export or credential copying is required.", "muted")
        t.line("Add or reuse your API application; existing private files can also be imported.", "muted")
        baseline = self.read_registry()
        alias = self.alias_input("Account alias", baseline[0]["accounts"])
        for _, record in self.recovery_records("enrollment"):
            if record["network"] == network:
                t.line(self.recovery_label(record), "warning")
        api = self.choose_api_file(baseline[0]["accounts"])
        session = t.ask("Path to existing .session file", self.session_path)
        self.add_account(alias, network, api, session, baseline=baseline)

    def enroll_account(self):
        self.header("Add account")
        t = self.terminal
        t.line("Use an existing authorized session or sign in directly in this trusted terminal.", "muted")
        network = ("main", "test")[t.choice(["Main Network", "Test Network"], prompt="Select Telegram network")]
        action = t.choice(["Sign in to existing account", "Adopt existing authorized session"])
        if action == 1:
            self.adopt(network)
            return
        method=("phone","qr")[t.choice(["Phone code","QR code"],prompt="Sign in to existing account")]
        # New sessions have independent private leases. The existing Core
        # can register one via its operator-only live path after login.
        self.snapshot()
        baseline = self.read_registry()
        alias = self.alias_input("New account alias", baseline[0]["accounts"])
        api = self.choose_api_file(baseline[0]["accounts"])
        t.line(f"Selected network: {network.title()} Network.", "muted")
        if network == "test":
            t.line("Create your Test Network account in an official Telegram client first. Telyx signs in to existing accounts only.", "warning")
            t.line("iOS: tap Settings 10 times > Accounts > Login to another account > Test.", "muted")
        if method=="qr":
            t.line("Scan and approve the QR code in an already signed-in Telegram app on the selected network.", "muted")
            t.line("The two-step password remains hidden. Enter or Ctrl+C cancels QR login.", "muted")
        else:
            t.line("Phone and login code are visible while you type in this trusted terminal; the two-step password remains hidden.", "muted")
        t.line("Never share authentication inputs or record the login terminal.", "warning")
        if t.choice(["Continue with operator login", "Cancel"]) != 0:
            return
        from .enrollment import enroll_existing
        try:
            session, user_id = asyncio.run(enroll_existing(self.state, api, t, network=network,method=method))
        except ValueError as exc:
            self.notice = (str(exc), "error")
            return
        try:
            self.add_account(alias, network, api, session, user_id, baseline=baseline)
        except (Back, KeyboardInterrupt):
            raise TelyxError("enrollment_cancelled", retained_session=session) from None
        except (TelyxError, OSError) as exc:
            # A verified session is useful even if another owner changed the
            # registry during the human login. Never overwrite or remove it.
            details = exc.details if isinstance(exc, TelyxError) else {"kind": "local_failure", "type": type(exc).__name__}
            self.report({"ok": False, "error": {**details, "retained_session": session}},
                        "Login complete; registration not confirmed")

    def live_registry_transition(self, method, payload, desired, *, matches=None):
        response=self.call(method,payload)
        if response.get("outcome")=="local_effect_unknown":
            # Only an exact durable desired state permits response recovery.
            # Never fall back to stopping Core or replay an uncommitted change.
            try:
                current=self.registry_bytes()
                committed=(current==desired if matches is None else matches(current))
            except (OSError,TelyxError,ValueError):
                committed=False
            if committed:
                response=self.call(method,payload)
        if not response.get("ok"):
            error=dict(response.get("error") or {"kind":"registry_commit_unconfirmed"})
            kind=error.pop("kind")
            raise TelyxError(kind,**error)
        self.notice=("Registry saved. Existing session and evidence files were preserved.","success")
        self.snapshot()

    def remove_application(self, name, identity, *, baseline, expected_recovery):
        self.snapshot()
        if self.running and baseline[1] is not None:
            payload = {"application": name, "device": identity[0], "inode": identity[1],
                       "expected_registry_sha256": hashlib.sha256(baseline[1]).hexdigest(),
                       "expected_recovery": expected_recovery}
            result = self.call("operator_application_remove", payload)
            if result.get("outcome") == "local_effect_unknown":
                # Exact committed absence allows confirmation/label cleanup,
                # never another destructive attempt against a retained file.
                directory = CredentialFiles(self.state).application_directory(name)
                path = directory / "api.json"
                if not path.exists() and not path.is_symlink():
                    result = self.call("operator_application_remove", payload)
            if not result.get("ok"):
                error = dict(result.get("error") or {"kind": "application_removal_unconfirmed"})
                kind = error.pop("kind")
                raise TelyxError(kind, **error)
            return
        # No need to pause unrelated services to remove a credential.
        lease = FileLease(self.state / "core.lock", create=True)
        try:
            current, raw = self.read_registry()
            if raw != baseline[1]:
                raise TelyxError("registry_changed")
            CredentialFiles(self.state).remove_application(
                name, validate_registry(current), identity=identity,
                expected_recovery=expected_recovery)
        finally:
            lease.close()

    def reassign_applications(self, assignments, *, baseline, retained_path=None):
        def mutate(data):
            for alias,api in assignments.items():
                data["accounts"][alias]["api_file"]=api
        self.snapshot()
        if self.running and baseline[1] is not None:
            candidate=deepcopy(baseline[0])
            mutate(candidate)
            desired=registry_bytes(validate_registry(candidate))
            payload={"assignments":[{"network":baseline[0]["accounts"][alias]["network"],
                                     "account":alias,"api_file":api}
                                    for alias,api in assignments.items()],
                     "expected_registry_sha256":hashlib.sha256(baseline[1]).hexdigest(),
                     "desired_registry_sha256":hashlib.sha256(desired).hexdigest()}
            try:
                self.live_registry_transition("operator_applications_reassign",payload,desired)
            except TelyxError as exc:
                if retained_path is None:
                    raise
                details=dict(exc.details)
                kind=details.pop("kind")
                raise TelyxError(kind,**details,retained_credential_path=retained_path) from None
        elif retained_path is not None:
            self.edit_credential_registry(mutate,baseline=baseline,retained_path=retained_path)
        else:
            self.edit_registry(mutate,baseline=baseline)

    def replace_account_session(self, alias, session_file, *, baseline, verify):
        self.snapshot()
        if self.running and baseline[1] is not None:
            candidate=deepcopy(baseline[0])
            account=candidate["accounts"][alias]
            account["session_file"]=session_file
            desired=registry_bytes(validate_registry(candidate))
            payload={"network":account["network"],"account":alias,
                     "session_file":session_file,"expected_user_id":account.get("user_id"),
                     "expected_registry_sha256":hashlib.sha256(baseline[1]).hexdigest(),
                     "desired_registry_sha256":hashlib.sha256(desired).hexdigest()}
            def matches(raw):
                return raw is not None and session_replacement_matches(
                    validate_registry(json.loads(raw)),alias,account["network"],session_file,
                    payload["expected_user_id"],payload["desired_registry_sha256"])
            self.live_registry_transition("operator_account_replace_session",payload,desired,matches=matches)
        else:
            self.edit_registry(lambda data: data["accounts"][alias].update(session_file=session_file),
                               baseline=baseline,verify=verify)
        self.recovery.forget_session(baseline[0]["accounts"][alias]["network"],
                                     (self.state / Path(session_file).expanduser()).resolve())

    def remove_account(self):
        baseline = self.read_registry()
        data = baseline[0]
        accounts = data["accounts"]
        if not accounts:
            self.notice = ("No account configured.", "warning")
            return
        aliases = list(accounts)
        t = self.terminal
        alias = aliases[t.choice([f"{name} ({accounts[name]['network']})" for name in aliases],
                                  prompt="Select account to remove")]
        account = accounts[alias]
        hooks = [name for name, hook in data.get("backend_hooks", {}).items()
                 if hook["account"] == alias]
        t.line(f"Remove local account {alias} ({account['network']})?", "warning")
        t.line(f"Removes {len(account['targets'])} target reference(s) and {len(hooks)} backend hook reference(s).")
        t.line("Your Telegram account, session, API/token files and saved evidence are kept.")
        if t.choice(["Remove local account", "Keep account"]) != 0:
            return
        def mutate(registry):
            del registry["accounts"][alias]
            for name in hooks:
                del registry["backend_hooks"][name]
            if not registry.get("backend_hooks"):
                registry.pop("backend_hooks", None)
        self.snapshot()
        if self.running and baseline[1] is not None:
            candidate=deepcopy(data)
            mutate(candidate)
            desired=registry_bytes(validate_registry(candidate))
            self.live_registry_transition("operator_account_remove",
                {"network":account["network"],"account":alias,
                 "expected_registry_sha256":hashlib.sha256(baseline[1]).hexdigest(),
                 "desired_registry_sha256":hashlib.sha256(desired).hexdigest()},desired)
        else:
            self.edit_registry(mutate, baseline=baseline)
            self.snapshot()

    def add_target(self):
        baseline = self.read_registry()
        accounts = baseline[0]["accounts"]
        t = self.terminal
        if not accounts:
            self.notice = ("First enroll or adopt an account in Accounts & sessions.", "warning")
            raise Back()
        aliases = list(accounts)
        alias = aliases[t.choice([f"{name} ({accounts[name]['network']})" for name in aliases],
                                 prompt="Select the account for this bot")]
        account = accounts[alias]
        name = self.alias_input("Target alias", account["targets"])
        username = t.ask("Telegram bot username", nonempty)
        action = t.choice(["No token (unmanaged target)", "Enter existing Bot Token (hidden)",
                           "Prepare token storage for a new dedicated bot",
                           "Use existing private file or destination (advanced)"],
                          prompt="Bot token setup")
        files = CredentialFiles(self.state)
        entry = {"username": username}
        if action == 1:
            entry["token_file"] = files.secret_path("token_file", secret_entry(t, "token_file"))
        elif action == 2:
            entry["token_file"] = files.secret_path("token_file")
        elif action == 3:
            entry["token_file"] = self.credential_path("token_file", allow_destination=True)
        def mutate(data):
            targets = data["accounts"][alias]["targets"]
            if name in targets:
                raise TelyxError("target_alias_exists")
            targets[name] = entry
        self.edit_credential_registry(mutate, baseline=baseline,
                                      retained_path=entry.get("token_file") if action in (1, 2) else None)

    def accounts(self):
        while True:
            self.snapshot()
            self.header("Accounts & sessions")
            for name, account in self.registry["accounts"].items():
                self.terminal.line(f"{name}  |  {account['network']}  |  {len(account['targets'])} targets")
            try:
                action = self.terminal.choice(["Add account", "Verify account identity",
                                               "Select active account and target", "Apply private registry JSON (advanced)",
                                               "Remove account", "Edit account / AI access",
                                               "API applications", "Account profile & preferences",
                                               "Contacts & folders", "Sessions & security", "Business & Quick Replies",
                                               "Change active management account"],
                                              prompt="Accounts & sessions | Choose an option",
                                              redraw=lambda: self.header("Accounts & sessions"))
            except Back:
                return
            try:
                if action == 0:
                    self.enroll_account()
                elif action == 1:
                    self.verify_account()
                elif action == 2:
                    self.select_target()
                elif action == 4:
                    self.remove_account()
                elif action in (5, 6):
                    from .operator_management import ManagementMenu
                    menu = ManagementMenu(self)
                    (menu.account if action == 5 else menu.applications)()
                elif action >= 7:
                    from .operator_tasks import TaskMenu,PROFILE,CONTACTS,FOLDERS,SECURITY,BUSINESS
                    scope=self.account_scope(choose=action==11)
                    if action==11:
                        if self.scope and self.scope["account"]!=scope["account"]:
                            self.scope=None
                            self.topic_context=None
                        continue
                    menu=TaskMenu(self)
                    if action==8:
                        menu.group("Contacts & folders",scope,(
                            ("Contacts / Close Friends / blocklists",lambda:menu.group("Contacts",scope,CONTACTS)),
                            ("Folders & shared invitations",lambda:menu.group("Folders",scope,FOLDERS))))
                    else:
                        title,entries={7:("Account profile & preferences",PROFILE),9:("Sessions & security",SECURITY),
                                       10:("Business & Quick Replies",BUSINESS)}[action]
                        if action==9:
                            entries=(*entries,("Log out current Telyx session",lambda:menu.logout_current_session(scope)))
                        menu.group(title,scope,entries)
                else:
                    # Allow a complete, validated replacement to repair a
                    # malformed private registry; still compare exact bytes.
                    baseline = ({}, self.registry_bytes())
                    path = Path(self.terminal.ask("Path to private registry JSON", self.private_path))
                    from .config import load_config
                    config = load_config(path).registry_data()
                    self.terminal.line("Apply the selected registry? Existing session and journal files will not be deleted.", "warning")
                    if self.terminal.choice(["Apply registry", "Keep current registry"]) == 0:
                        self.edit_registry(lambda data: (data.clear(), data.update(config)), baseline=baseline)
            except Back:
                continue
            except TelyxError as exc:
                self.report({"ok": False, "error": exc.details})

    def peers(self):
        from .operator_peers import PeerMenu
        PeerMenu(self).run()

    def bots(self):
        from .operator_tasks import TaskMenu
        from .operator_settings import BotSettingsMenu
        from .operator_management import ManagementMenu
        t=self.terminal
        menu=TaskMenu(self)
        settings=BotSettingsMenu(self)
        management=ManagementMenu(self)
        def selected_action(action):
            # Local references can be prepared offline; remote settings need Core.
            if action in ("webhook","reference"):
                self.scope=self.scope or self.select_target()
                (settings.webhook if action=="webhook" else lambda:settings.reference("token_file"))()
            else:
                scope=self.scoped()
                if action=="inspect":
                    settings.inspect()
                elif action=="configure":
                    settings.configure()
                else:
                    t.line(f"{'Rotate token for' if action in ('rotate','rotate_managed') else 'Permanently delete'}: {scope['target']}","warning")
                    t.line(f"Account: {scope['account']} / Network: {scope['network']}","warning")
                    if t.ask("Type the exact target alias to confirm")!=scope["target"]:
                        self.notice=("Target confirmation did not match. Nothing was changed.","warning")
                        return
                    extra={"manager_target":management.manager_target(scope)} if action=="rotate_managed" else {}
                    self.perform("bot_rotate" if action in ("rotate","rotate_managed") else "bot_delete",extra)
        def owned():
            menu.execute("account_owned_bots_list",self.account_scope(),label="Owned native bots")
        def actor_operations():
            from .operator_tasks import BOT_ACTOR
            scope=self.scoped()
            menu.group("Bot actor operations",scope,BOT_ACTOR)
        def registrations():
            self.snapshot()
            menu.group("Inventory",lambda:self.scope or {},(
                ("Add bot target",self.add_target),("Select bot target",self.select_target),
                ("Manage target registrations",management.targets),("Owned native bots",owned)))
        while True:
            self.snapshot()
            self.header("Targets & bot lifecycle")
            try:
                action=t.choice(["Inventory","Settings","Integrations","Lifecycle"],
                                redraw=lambda:self.header("Targets & bot lifecycle"))
            except Back:
                return
            try:
                if action==0:
                    registrations()
                elif action==1:
                    menu.group("Settings",lambda:self.scope or {},(("Inspect bot",lambda:selected_action("inspect")),
                        ("Configure bot setting",lambda:selected_action("configure"))))
                elif action==2:
                    menu.group("Integrations",lambda:self.scope or {},(("Webhook Management",lambda:selected_action("webhook")),
                        ("Private bot token reference",lambda:selected_action("reference")),("Bot actor operations",actor_operations)))
                else:
                    menu.group("Lifecycle",lambda:self.scope or {},(("Create dedicated bot",management.create_bot),
                        ("Rotate dedicated bot token",lambda:selected_action("rotate")),
                        ("Delete dedicated bot",lambda:selected_action("delete")),
                        ("Manage prepared target / reconcile creation",management.targets),("Create managed bot",lambda:management.create_bot(managed=True)),
                        ("Rotate managed bot token",lambda:selected_action("rotate_managed"))))
            except Back:
                continue
            except TelyxError as exc:
                self.report({"ok":False,"error":exc.details})

    def stage_guided_artifact(self, path, draft, *, method, scope):
        """Use the final draft's native route, not an unrelated active selection."""
        from .models import BOT_ACTOR_METHODS, PEER_FILE_MUTATIONS, MessageRouteFields
        from pydantic import ValidationError
        from .diagnostic import validation_issues
        context = {}
        if method not in BOT_ACTOR_METHODS:
            context = {key: draft[key] for key in ("topic_id", "thread_peer_id")
                       if draft.get(key) is not None}
            # A future thread ID cannot be resolved during authoring. A
            # whole-forum source, however, is an existing supported Core
            # fallback for peer-file sends into a later resolved topic.
            if isinstance(context.get("topic_id"), dict) and "$ref" in context["topic_id"]:
                if (method in PEER_FILE_MUTATIONS and "thread_peer_id" not in context
                        and self.target_kind(scope) == "group"):
                    context.pop("topic_id")
            if any(isinstance(value, dict) and "$ref" in value for value in context.values()):
                raise TelyxError("guided_artifact_route_unresolved")
            try:
                MessageRouteFields.model_validate(context)
            except ValidationError as exc:
                raise TelyxError("invalid_request", issues=validation_issues(exc, MessageRouteFields)) from None
        return self.stage_local_file(path, scope=scope, context=context)

    def stage_local_file(self, path, *, validator=None, context=None, scope=None):
        """Stage an explicitly selected regular file using the scoped artifact API."""
        selected = dict(self.scope if scope is None else scope)
        try:
            try:
                path = Path(path).expanduser()
            except RuntimeError:
                raise ValueError("Could not resolve the local file home directory.") from None
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError("regular file required")
                if validator is not None:
                    validator(stream)
                ref = hash_stream(stream).model_dump()
                offset = 0
                while True:
                    chunk = stream.read(BUFFER)
                    if not chunk and offset:
                        break
                    result = self.call("artifact_put", {
                        **selected, **(context or {}), "artifact": ref, "offset": offset,
                        "content_base64": base64.b64encode(chunk).decode("ascii"),
                    })
                    if not result.get("ok"):
                        self.report(result, "Artifact upload")
                        raise Back()
                    offset += len(chunk)
                    if not chunk:
                        break
                if (offset != ref["size"] or result["result"].get("status") != "complete"
                        or result["result"].get("artifact") != ref):
                    raise TelyxError("artifact_incomplete")
                return ref
        except (OSError, ValueError) as exc:
            self.terminal.show("Artifact upload", [
                (f"Could not stage the selected regular file ({type(exc).__name__}).", "error"),
                "Check the path, home directory, readability and file type."])
            raise Back() from None

    def chat(self):
        from .operator_tasks import TaskMenu,INTERACTIONS,DIALOG,TOPIC_DIALOG,THREAD_DIALOG
        t=self.terminal
        self.scoped()
        menu=TaskMenu(self)
        def old_actions(items):
            return tuple((label,lambda action=action:self.chat_action(action)) for label,action in items)
        while True:
            self.snapshot()
            if not self.scope:
                return
            scope=dict(self.scope)
            menu.heading("Interactive chat",scope)
            try:
                selector="Select entire chat / user thread" if self.target_kind(scope)=="monoforum" else "Select entire chat / forum topic"
                action=t.choice(["History & search","Send / reply / media","Forward / Copy",
                                 "Draft / read / notifications","Native interactions",
                                 selector,"Change active target",
                                 "Observation & operation evidence"],
                                redraw=lambda:menu.heading("Interactive chat",scope))
            except Back:
                return
            try:
                if action==0:
                    menu.group("History & search",scope,old_actions((("Read chat history",0),("Use observed button",2),
                        ("Inspect attachment digest",7)))+(("Search messages","message_search"),))
                elif action==1:
                    menu.group("Send / reply / media",scope,old_actions((("Send text / bot command",1),("Reply to message",9),
                        ("Edit outgoing message",10),("Delete outgoing message",11),("Send media file",6),
                        ("Formatted text / reply / edit",12),("Native media / albums / notes",13),("Native payload test data",14)))+
                        (("Send text with native options","send"),("Send attachment with native options","send_media"),
                         ("Send album with native options","send_album")))
                elif action==2:
                    menu.execute("forward_messages",scope,label="Native Forward / Copy")
                elif action==3:
                    context=self.topic_arguments(scope)
                    menu.group("Draft / read / notifications",scope,THREAD_DIALOG if "thread_peer_id" in context
                               else TOPIC_DIALOG if "topic_id" in context else DIALOG)
                elif action==4:
                    menu.group("Native interactions",scope,INTERACTIONS)
                elif action==5:
                    self.select_topic()
                elif action==6:
                    self.select_target()
                else:
                    menu.group("Observation & operation evidence (entire chat)",scope,old_actions((
                        ("Read observed events",3),("Wait for matching event",4),("Inspect operation",5))))
            except Back:
                continue
            except TelyxError as exc:
                self.report({"ok":False,"error":exc.details})
            except KeyboardInterrupt:
                self.notice=("Wait cancelled. Check the previous operation before retrying.","warning")

    def chat_action(self, action):
        t=self.terminal
        scope = self.scoped()
        if action in (0, 2):
            count = t.ask("Number of recent messages", lambda s: integer(s, 1))
            result = self.call("history", {**scope, **self.topic_arguments(scope), "limit": count})
            if not result.get("ok"):
                self.report(result)
                return
            messages = result["result"]
            if action == 0:
                lines = []
                for message in messages:
                    lines.append(f"#{message['message_id']}  {'You' if message.get('outgoing') else 'Peer'}")
                    lines.append(message.get("text", ""))
                    if message.get("media"):
                        lines.extend(detail_lines(message["media"], "Attachment"))
                    for row in message.get("buttons", []):
                        lines.append("  " + " | ".join(button["text"] for button in row))
                    lines.append("")
                t.show("Chat history (newest first)", lines)
            else:
                from .operator_content import ContentMenu
                ContentMenu(self).buttons(messages)
        elif action == 1:
            self.perform("send", {**self.topic_arguments(scope),"text": t.ask("Message (bot commands are sent verbatim)")})
        elif action == 3:
            after = t.ask("Read events after sequence number (0 for first)", integer)
            self.report(self.call("events", {**scope, "after": after}))
        elif action == 4:
            from .operator_content import ContentMenu
            ContentMenu(self).wait()
        elif action == 5:
            self.inspect_operation()
        elif action == 6:
            path = Path(t.ask("Local file path")).expanduser()
            caption = t.ask("Caption (optional)", allow_empty=True, cancel=False)
            document = t.choice(["Use provider media detection", "Send as document"]) == 1
            artifact = self.stage_local_file(path,context=self.topic_arguments(scope))
            self.perform("send_media", {"filename": path.name, "artifact": artifact,
                                        "caption": caption, "force_document": document, **self.topic_arguments(scope)})
        elif action == 7:
            msg = t.ask("Attachment message ID", lambda s: integer(s, 1))
            self.report(self.call("download_media", {**scope,**self.topic_arguments(scope), "message_id": msg, "include_content": False}))
        elif action in (9, 10, 11):
            msg = t.ask("Message ID in the selected chat", lambda s: integer(s, 1))
            if action == 9:
                self.perform("send", {**self.topic_arguments(scope),"reply_to": msg, "text": t.ask("Reply text")})
            elif action == 10:
                self.verify_topic_message(msg)
                self.perform("edit_message", {**self.topic_arguments(scope),"message_id": msg, "text": t.ask("Replacement text")})
            else:
                self.verify_topic_message(msg)
                revoke = t.choice(["Delete for me", "Delete for everyone"], prompt=f"Delete outgoing message #{msg}") == 1
                selected = f"{scope['network']} / {scope['account']} / {scope['target']}"
                audience = "for everyone" if revoke else "for me"
                if t.choice(["Confirm deletion", "Cancel"],
                            prompt=f"Delete message #{msg} {audience}? {selected}") == 0:
                    self.perform("delete_message", {**self.topic_arguments(scope),"message_id": msg, "revoke": revoke})
        elif action in (12,13,14):
            from .operator_content import ContentMenu
            menu = ContentMenu(self)
            (menu.text, menu.media, menu.payload)[action - 12]()

    def inspect_operation(self, *, scope=None):
        self.ready()
        entry = self.choose_recovery("operation")
        if entry is not None:
            self.inspect_recovery(entry)
            return
        scope = scope or self.scope or self.select_target()
        t = self.terminal
        if self.last_operation and all(self.last_operation.get(key) == value for key,value in scope.items()):
            t.line(f"Last operation: {self.last_operation['operation_id']}", "muted")
        op = t.ask("Operation ID")
        self.report(self.call("operation" if "target" in scope else "account_operation",
                              {**scope, "operation_id": op}))

    def scenarios(self):
        from .operator_scenarios import ScenarioMenu
        menu = ScenarioMenu(self)
        self.header("Scenarios")
        t = self.terminal
        action = t.choice(["Execute or recover plan from JSON file", "Inspect saved run",
                           "Build reusable scenario", "Saved scenario definitions",
                           "Browse recorded runs", "Recover exact saved plan", "Request cooperative cancellation",
                           "Quick bot test"])
        if action == 0:
            self.ready()
            path = Path(t.ask("Scenario JSON path")).expanduser()
            try:
                if not path.is_file():
                    raise ValueError()
                payload = json_object(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, UnicodeError):
                t.line("Could not read a valid scenario JSON object. Check the file.", "error")
                t.pause()
                return
            menu.execute(payload)
        elif action == 1:
            self.ready()
            entry = self.choose_recovery("scenario")
            if entry is not None:
                self.inspect_recovery(entry)
            else:
                self.report(self.call("scenario_status", {"run_id": t.ask("Run ID")}))
        elif action == 7:
            menu.quick_test()
        elif action==6:
            self.ready()
            run_id=t.ask("Exact run ID")
            self.report(self.call("scenario_status",{"run_id":run_id}))
            if t.choice(["Request cancellation; drain in-flight work", "Back"])==0:
                self.report(self.call("scenario_cancel",{"run_id":run_id}))
        else:
            (menu.author,menu.plans,menu.saved_runs,menu.recover)[action - 2]()

    def evidence(self):
        from .operator_evidence import EvidenceMenu
        EvidenceMenu(self).menu()

    def service(self):
        self.snapshot()
        self.header("Core service")
        stop_label = ("Stop Telyx-managed Core (and tunnel)" if self.tunnel.configured()
                      else "Stop core started by this menu")
        action = self.terminal.choice(["Start / reuse local core", stop_label, "Refresh status"])
        if action == 0:
            self.start_core()
        elif action == 1:
            if self.tunnel.configured():
                self.tunnel.pause_core()
                self.notice = ("Telyx-managed services stopped.", "success")
            elif self.owned is None:
                self.notice = ("No menu-owned core. Existing external service was not stopped.", "warning")
            else:
                self.stop_owned()
                self.notice = ("Menu-owned core stopped.", "success")

    def tunnel_result(self, result, title="MCP Tunnel", *, action=None):
        # Diagnostics may read a later snapshot. Always preserve the exact
        # original action evidence in the existing paginated report.
        return self.terminal.show(title, tunnel_lines(result, verbose=True, action=action))

    def configure_tunnel(self):
        t = self.terminal
        self.header("MCP Tunnel Setup")
        t.line("Use the official OpenAI Secure MCP Tunnel. No inbound/public MCP listener is opened.")
        t.line("Create or select a tunnel and a runtime key with Tunnels Read + Use in OpenAI Platform.")
        t.line("https://platform.openai.com/settings/organization/tunnels", "muted")
        t.line("Only configure a tunnel for the selected private registry and authorized workspace. Its configured accounts/targets will be available to authorized callers.", "warning")
        pending = self.tunnel.pending_operation()
        if pending:
            if pending == "remove":
                t.line("An interrupted local tunnel removal has retained its cleanup record.", "warning")
                action = "Finish removing local tunnel configuration"
            else:
                t.line("An interrupted setup has retained the prior private settings and service state.", "warning")
                action = "Restore previous settings"
            if t.choice([action, "Keep for later recovery"]) == 0:
                self.tunnel_result(self.tunnel.action("recover"), action="recover")
            return
        old = self.tunnel.load() if self.tunnel.configured() else None
        if old:
            action = t.choice(["Edit connection", "Remove local tunnel configuration (keep Telegram state and remote tunnel)"])
            if action == 1:
                if t.choice(["Keep configuration", "Stop managed Core and tunnel; remove local tunnel configuration"]) == 1:
                    self.tunnel_result(self.tunnel.action("remove"), action="remove")
                return
        tunnel_id = t.ask("Tunnel ID" + (" (blank keeps current)" if old else ""),
                          lambda x: nonempty(x) if x else old["tunnel_id"],
                          allow_empty=old is not None, cancel=old is None)
        keep = old is not None and t.choice(["Keep existing private runtime key", "Replace runtime key"]) == 0
        key = None if keep else t.secret("Runtime API Key (hidden)")
        auto_start = t.choice(["Start automatically after reboot", "Start now; no automatic boot start"]) == 0
        allow_linger = False
        if not self.tunnel.linger():
            t.line("Systemd linger keeps this user's services running after logout and permits boot startup. Other enabled user services may also start.", "warning")
            allow_linger = t.choice(["Enable linger for this user", "Cancel setup"]) == 0
            if not allow_linger:
                return
        self.snapshot()
        if self.running and self.owned is None and not self.tunnel.core_owned():
            raise TelyxError("session_owner_active")
        if not (self.state / "config.json").exists():
            self.edit_registry(lambda data: None, start_after=False)
        owned = self.owned is not None and self.owned.poll() is None
        if owned:
            self.stop_owned()
        try:
            t.line("Validating the native client and configuring persistent services...", "muted")
            result = self.tunnel.configure(tunnel_id, key, auto_start=auto_start, allow_linger=allow_linger)
        except BaseException:
            if owned and not self.tunnel.configured():
                self.start_core()
            raise
        finally:
            key = None
        self.tunnel_result(result, action="configure")

    def tunnel_menu(self):
        t = self.terminal
        while True:
            self.header("MCP Tunnel Management")
            try:
                state = self.tunnel.status()
                label, role = tunnel_summary(state, compact=True)
                t.line(label, role)
                if "auto_start" in state:
                    t.line("Auto-start: " + ("Enabled" if state["auto_start"] else "Disabled"), "muted")
            except TelyxError as exc:
                t.line(describe({"error": exc.details})[0], "warning")
            try:
                action = t.choice(["Connection status", "Configure / edit tunnel", "Start tunnel", "Stop tunnel",
                                   "Restart tunnel", "Diagnostics", "Auto-start settings"])
            except Back:
                return
            try:
                if action == 1:
                    self.configure_tunnel()
                elif action == 5:
                    self.tunnel_result(self.tunnel.status(), "Tunnel status", action="status")
                    self.tunnel_result(self.tunnel.action("doctor"), "Native configuration diagnostics", action="doctor")
                elif action == 6:
                    enabled = t.choice(["Enable automatic startup", "Disable automatic startup"]) == 0
                    operation = "enable" if enabled else "disable"
                    self.tunnel_result(self.tunnel.action(operation), action=operation)
                else:
                    operation = {0: "status", 2: "start", 3: "stop", 4: "restart"}[action]
                    self.tunnel_result(self.tunnel.action(operation), action=operation)
            except Back:
                continue
            except TelyxError as exc:
                self.report({"ok": False, "error": exc.details})
            except KeyboardInterrupt:
                self.notice = ("Action interrupted. Refresh tunnel status before retrying.", "warning")

    def diagnostics(self):
        self.header("Diagnostics")
        action = self.terminal.choice(["Core status", "Selected account and target", "Inspect operation"])
        if action == 0:
            self.report(self.call("status"), "Core status", command="status")
        elif action == 1:
            self.report(self.call("diagnostics", self.scoped()))
        else:
            self.inspect_operation()

    def run(self, *, enroll=False, offer_tunnel=False):
        t = self.terminal
        exit_notice = None
        handlers = {}
        def terminate(_signal, _frame):
            raise EndInput()
        # Restore the terminal and release only the child owned by this menu
        # on normal process termination, including an SSH hangup.
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGHUP):
                handlers[sig] = signal.signal(sig, terminate)
        try:
            with t.screen():
                return self.menu(enroll=enroll, offer_tunnel=offer_tunnel)
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
            try:
                self.stop_owned()
            except TelyxError:
                exit_notice = "Core is still finishing work; it was not force-killed. Check its status before restarting."
            if exit_notice:
                t.line(exit_notice, "warning")
            try:
                for _, record in self.recovery_records():
                    t.line("Saved recovery reference: " + self.recovery_label(record), "warning")
            except (OSError, TelyxError):
                t.line("Could not read private recovery references. Inspect the operator-recovery directory.", "warning")

    def menu(self, *, enroll=False, offer_tunnel=False):
        t = self.terminal
        try:
            try:
                entries = self.recovery_records()
                if entries:
                    self.notice = (f"{len(entries)} saved recovery reference(s). Inspect operations in Diagnostics, runs in Scenarios, or adopt sessions in Accounts & sessions.", "warning")
            except (OSError, TelyxError):
                self.notice = ("Could not read private recovery references. Check operator-recovery permissions.", "warning")
            if offer_tunnel and (not self.tunnel.configured() or self.tunnel.recovery_required()):
                try:
                    self.header("Optional MCP Tunnel Setup")
                    if t.choice(["Configure OpenAI Secure MCP Tunnel", "Skip; use Telyx locally or through AI Server Agent"]) == 0:
                        self.configure_tunnel()
                except Back:
                    pass
                except (TelyxError, OSError) as exc:
                    self.report({"ok": False, "error": exc.details if isinstance(exc, TelyxError) else
                                 {"kind": "tunnel_configuration_failed", "type": type(exc).__name__}})
            if enroll:
                self.snapshot()
                try:
                    self.enroll_account()
                except Back:
                    pass
                except TelyxError as exc:
                    self.report({"ok": False, "error": exc.details})
            while True:
                self.snapshot()
                self.header("Main menu")
                try:
                    action = t.choice(["Accounts & sessions", "Targets & bot lifecycle", "Interactive chat",
                                       "Scenarios", "Evidence & retention", "Diagnostics",
                                       "Core service", "Select active target", "MCP Tunnel Management", "Peers & membership"],
                                      back="Exit", prompt="Main menu | Choose an option",
                                      redraw=lambda: self.header("Main menu"))
                except Back:
                    return 0
                try:
                    (self.accounts, self.bots, self.chat, self.scenarios, self.evidence, self.diagnostics,
                     self.service, self.select_target, self.tunnel_menu, self.peers)[action]()
                except Back:
                    continue
                except TelyxError as exc:
                    self.report({"ok": False, "error": exc.details})
                except KeyboardInterrupt:
                    self.notice = ("Action cancelled. Inspect any pending operation before retrying.", "warning")
                except (OSError, ValueError, UnicodeError) as exc:
                    self.notice = (f"Action could not complete ({type(exc).__name__}). Check the input and local files.", "error")
        except EndInput:
            return 0
        except Back:
            return 0

def interactive(state, *, enroll=False, offer_tunnel=False):
    terminal = Terminal()
    try:
        path = state_directory(state, create=True)
    except (TelyxError, OSError) as exc:
        details = exc.details if isinstance(exc, TelyxError) else {"kind": "local_failure", "type": type(exc).__name__}
        for line in describe({"error": details}):
            terminal.line(line, "error")
        return 1
    return Operator(path, terminal).run(enroll=enroll, offer_tunnel=offer_tunnel)
