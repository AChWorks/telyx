# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Trusted local operator management; never exposed as a credential API."""
from contextlib import closing
from pathlib import Path
import json
import os
import asyncio
import sqlite3

from .config import FileLease, TelyxError, atomic_write, private_stat
from .operator import nonempty, integer
from .operator_credentials import CredentialFiles, hidden_value
from .recovery import sync_directory
from .terminal import Back
from .telegram import TelegramAccount, provider_error
from .core import binding_pin
from .store import binding_scope


class ManagementMenu:
    def __init__(self, op):
        self.op, self.t = op, op.terminal
        self.files = CredentialFiles(op.state)

    def verify_registration(self, alias, target=None):
        """Verify the proposed identity with the existing native session owner.

        configure holds the core and all candidate session leases. A rejected
        candidate must not invalidate the previously registered identity.
        """
        def verify(config, accounts):
            account = accounts[alias]
            history = {}
            path = self.op.state / "journal.sqlite3"
            if path.exists() or path.is_symlink():
                private_stat(path)
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                    kinds = ["user"] + ([("target", target)] if target is not None else [])
                    for kind in kinds:
                        row = db.execute("SELECT remote_id FROM identities WHERE scope=?",
                                         (binding_scope(account.network, alias, kind),)).fetchone()
                        if row:
                            history[kind] = row[0]
            actual = {}
            def bind(kind, remote_id):
                pin = binding_pin(account, kind)
                if ((pin is not None and pin != remote_id) or
                        (kind in history and history[kind] != remote_id)):
                    raise TelyxError("identity_changed")
                actual[kind] = remote_id
            async def probe():
                session = TelegramAccount(account, bind, lambda *a: None,
                                          lambda *a: None, lambda *a: None)
                try:
                    if target is None:
                        await session.account_identity()
                    else:
                        await session.identity(target)
                finally:
                    await session.close()
            try:
                asyncio.run(probe())
            except TelyxError:
                raise
            except Exception as exc:
                raise TelyxError("registration_verification_failed", **{
                    k:v for k,v in provider_error(exc).items() if k != "kind"}) from None
            config.accounts[alias].user_id = actual["user"]
            if target is not None and account.targets[target].kind == "bot":
                config.accounts[alias].targets[target].bot_id = actual[("target", target)]
        return verify

    def select_account(self, baseline):
        accounts = baseline[0]["accounts"]
        names = list(accounts)
        alias = names[self.t.choice([f"{name} ({accounts[name]['network']})"
                                     for name in names], prompt="Select account")]
        return alias, accounts[alias]

    def applications(self):
        t, op = self.t, self.op
        while True:
            op.header("API applications")
            baseline = op.read_registry()
            managed, invalid = self.files.applications()
            refs = {}
            for alias, account in baseline[0]["accounts"].items():
                path = str((op.state / Path(account["api_file"]).expanduser()).resolve())
                refs.setdefault(path, []).append(alias)
            paths = list(dict.fromkeys([*managed, *refs]))
            if invalid:
                t.line(f"{invalid} incomplete application record(s) retained.", "warning")
            labels = [f"{managed.get(path, 'Imported application')} | {', '.join(refs.get(path, [])) or 'Unused'}"
                      for path in paths]
            action = t.choice(["Add application", *labels], prompt="Select API application")
            if action == 0:
                self.new_application()
                continue
            path = Path(paths[action - 1])
            t.line("Accounts: " + (", ".join(refs.get(str(path), [])) or "None"), "muted")
            choices = ["Replace credentials / reassign accounts"]
            if str(path) in managed:
                choices += ["Rename saved application", "Remove unused saved application"]
            selected = t.choice(choices)
            if selected == 0:
                replacement = self.new_application()
                affected = refs.get(str(path), [])
                if affected and t.choice(["Use new application for " + ", ".join(affected),
                                          "Keep both applications without changing accounts"]) == 0:
                    def mutate(data):
                        for alias in affected:
                            data["accounts"][alias]["api_file"] = replacement
                    op.edit_credential_registry(mutate, baseline=baseline, retained_path=replacement)
                t.line("Previous credentials retained; the old application can be removed when unused.", "success")
                t.pause()
            elif selected == 1:
                self.files.group("api-applications")
                private_stat(path.parent, directory=True)
                atomic_write(path.parent / "name", t.ask("Application name", nonempty).encode())
                sync_directory(path.parent)
            else:
                if refs.get(str(path)):
                    t.line("Application is in use. Reassign its accounts before removing it.", "warning")
                    t.pause()
                    continue
                if t.choice(["Remove this unused local application", "Cancel"]) != 0:
                    continue
                # Recheck references under the same ownership as configure.
                with op.offline_owner():
                    lease = FileLease(op.state / "core.lock", create=True)
                    try:
                        accounts = op.read_registry()[0]["accounts"]
                        if any((op.state / Path(a["api_file"]).expanduser()).resolve() == path.resolve()
                               for a in accounts.values()):
                            raise TelyxError("registry_changed")
                        current, _ = self.files.applications()
                        if str(path) not in current:
                            raise TelyxError("registry_changed")
                        private_stat(path.parent, directory=True)
                        if set(p.name for p in path.parent.iterdir()) != {"name", "api.json"}:
                            raise TelyxError("credential_storage_failed")
                        for item in (path, path.parent / "name"):
                            private_stat(item)
                        path.unlink()
                        (path.parent / "name").unlink()
                        path.parent.rmdir()
                        sync_directory(path.parent.parent)
                    finally:
                        lease.close()
                t.line("Unused application removed locally.", "success")
                t.pause()

    def new_application(self):
        t = self.t
        t.line("Enter your own Telegram API application details.", "muted")
        name = t.ask("Application name", nonempty)
        api_id = t.ask("API ID", lambda raw: integer(raw, 1))
        api_hash = hidden_value(t, "API Hash (hidden)", bool, "Enter a nonempty API Hash.")
        path = self.files.create_application(name, api_id, api_hash)
        t.line("API application saved privately.", "success")
        return path

    def account(self):
        op, t = self.op, self.t
        baseline = op.read_registry()
        alias, account = self.select_account(baseline)
        t.line(f"Account: {alias} ({account['network']})", "title")
        t.line("Dedicated bot provisioning: " + ("Granted" if account.get("allow_provisioning") else "Not granted"))
        grant = account.get("ai_access")
        t.line("AI access: " + (grant["mode"].replace("_", " ").title() if grant
                                 else "Existing registered peers (legacy)"))
        action = t.choice(["Change API application", "Adopt replacement authorized session",
                           "Change dedicated bot provisioning grant", "Configure AI access"])
        if action == 3:
            self.access(alias, account, baseline)
            return
        updates = {}
        if action == 0:
            updates["api_file"] = op.choose_api_file(baseline[0]["accounts"])
        elif action == 1:
            t.line("Use only a session for this same account and network. Existing session is retained.", "warning")
            updates["session_file"] = t.ask("Path to authorized session", op.session_path)
        else:
            t.line("Grant permits AI to prepare and manage new dedicated bot intents on this account; existing target access is unchanged.")
            grant = t.choice(["Grant dedicated bot provisioning", "Revoke future provisioning"]) == 0
            updates["allow_provisioning"] = grant
        if all(account.get(key) == value for key, value in updates.items()):
            return
        if t.choice(["Save account changes", "Cancel"]) != 0:
            return
        op.edit_registry(lambda data: data["accounts"][alias].update(updates), baseline=baseline,
                         verify=self.verify_registration(alias) if action == 1 else None)

    def access(self, alias, account, baseline):
        from .surface import PUBLIC_METHODS
        from .config import AccountAccess
        op, t = self.op, self.t
        scope = {"network": account["network"], "account": alias}
        previous = account.get("ai_access")
        t.line("The local operator remains separate from delegated AI access.", "muted")
        choice = t.choice(["Full Management - all supported delegated methods on this account",
                           "Custom Access - choose methods and peers",
                           "Read Only - no delegated write or mutation",
                           "Existing registered peers - remove account-wide grant"])
        if choice == 3:
            grant = None
        elif choice != 1:
            grant = {"mode": "full_management" if choice == 0 else "read_only"}
        else:
            methods = sorted(set(PUBLIC_METHODS) | {"backend_assert"})
            selected = set(previous.get("methods") or []) if previous else set()
            def redraw():
                t.clear()
                t.line(f"Custom methods | {alias} / {account['network']}", "title")
                t.line(f"{len(selected)} of {len(methods)} selected", "muted")
            while True:
                redraw()
                index = t.choice(["Done", "Select all", "Clear selection"] +
                                 [f"[{'x' if m in selected else ' '}] {m}" for m in methods],
                                 redraw=redraw)
                if index == 0:
                    break
                if index == 1:
                    selected = set(methods)
                elif index == 2:
                    selected.clear()
                else:
                    method = methods[index - 3]
                    selected.symmetric_difference_update({method})
            def parse_ids(value):
                try:
                    ids = [int(part.strip()) for part in value.split(",") if part.strip()]
                except ValueError:
                    raise ValueError("Enter comma-separated signed Telegram peer IDs.") from None
                if 0 in ids or len(ids) != len(set(ids)):
                    raise ValueError("Use distinct nonzero marked peer IDs.")
                return ids
            t.line("Choose which native identities the selected methods may access.")
            peers = None
            if t.choice(["All peers on this account", "Specific peer IDs only"]) == 1:
                current = previous.get("peer_ids") if previous else None
                if current is not None:
                    t.line("Current IDs: " + ", ".join(map(str, current)), "muted")
                peers = t.ask("Marked peer IDs, comma separated (blank = none)",
                              parse_ids, allow_empty=True, cancel=False)
            grant = {"mode": "custom_access", "methods": sorted(selected), "peer_ids": peers}
        normalized = AccountAccess.model_validate(grant).model_dump(exclude_none=True) if grant is not None else None
        t.line(f"Account: {alias} / {account['network']}", "title")
        t.line("Requested: " + (normalized["mode"].replace("_", " ").title() if normalized else
                                 "Existing registered peers (legacy)"))
        if grant and grant["mode"] == "custom_access":
            t.line("Methods: " + (", ".join(grant["methods"]) or "None"))
            t.line("Peers: " + ("All" if grant["peer_ids"] is None else
                               ", ".join(map(str, grant["peer_ids"])) or "None"))
        t.line("Already submitted Telegram operations are not undone by an access change.", "muted")
        if t.choice(["Save access", "Cancel"]) != 0:
            return
        op.snapshot()
        if op.running:
            op.report(op.call("operator_access_set", {**scope, "expected": previous, "grant": grant}),
                      "AI access")
        else:
            op.edit_registry(lambda data: data["accounts"][alias].update(ai_access=grant), baseline=baseline)
        op.snapshot()

    def targets(self):
        op, t = self.op, self.t
        while True:
            op.header("Target registrations")
            action = t.choice(["Add existing bot target", "Register group / channel",
                               "Edit local target", "Remove local target",
                               "Prepare new dedicated bot", "Reconcile retained credentials"])
            if action == 0:
                op.add_target()
                continue
            if action == 1:
                self.add_context()
                continue
            if action == 4:
                self.prepare_bot()
                continue
            if action == 5:
                op.scoped()
                op.report(op.call("target_reconcile", {**op.scope,
                    "operation_id": t.ask("Original bot_create / bot_rotate operation ID")}))
                continue
            baseline = op.read_registry()
            alias, account = self.select_account(baseline)
            names = list(account["targets"])
            target = names[t.choice([f"{name} | {account['targets'][name].get('kind','bot')} | "
                                     f"{account['targets'][name].get('username') or account['targets'][name].get('peer_id') or account['targets'][name].get('bot_id')}"
                                     for name in names], prompt="Select local registration")]
            entry = account["targets"][target]
            scope = {"network":account["network"],"account":alias,"target":target}
            if action == 2:
                # Keep the alias and pinned identity; changes to the selector
                # are checked against the journal on actual verification.
                t.line("The original identity remains bound. For a different peer use a new alias.", "warning")
                if entry.get("provision_id") and not entry.get("bot_id"):
                    if account.get("allow_provisioning"):
                        username = t.ask("Correct intended bot username", nonempty)
                        if t.choice(["Save prepared username", "Cancel"]) == 0:
                            op.ready()
                            op.scope = scope
                            op.perform("target_update", {"provision_id":entry["provision_id"],"username":username})
                    else:
                        t.line("Pending creation: restore the provisioning grant or remove this registration locally.", "warning")
                        t.pause()
                    continue
                name = t.ask("New username (blank keeps numeric peer selector)",
                             allow_empty=True, cancel=False)
                if entry.get("kind", "bot") == "bot" and not name.strip():
                    t.line("Bot username is required.", "error")
                    t.pause()
                    continue
                if t.choice(["Save selector", "Cancel"]) == 0:
                    def mutate(data):
                        current = data["accounts"][alias]["targets"][target]
                        if name:
                            current["username"] = name
                        else:
                            current.pop("username", None)
                    op.edit_registry(mutate, baseline=baseline,
                                     verify=self.verify_registration(alias, target))
                continue
            hooks = [name for name, hook in baseline[0].get("backend_hooks", {}).items()
                     if (hook["account"], hook["target"]) == (alias, target)]
            t.line(f"Remove {alias} / {target} locally? {len(hooks)} associated backend hook(s).", "warning")
            t.line("Telegram peer, bot, token files and journal evidence are retained.")
            if t.choice(["Remove local registration", "Cancel"]) != 0:
                continue
            if entry.get("provision_id") and account.get("allow_provisioning") and not hooks:
                op.ready()
                op.scope = scope
                op.perform("target_remove", {"provision_id":entry["provision_id"]})
            else:
                def mutate(data):
                    del data["accounts"][alias]["targets"][target]
                    for name in hooks:
                        del data["backend_hooks"][name]
                op.edit_registry(mutate, baseline=baseline)
            op.snapshot()

    def add_context(self):
        op, t = self.op, self.t
        baseline = op.read_registry()
        alias, account = self.select_account(baseline)
        kind = ("group", "channel")[t.choice(["Group / supergroup", "Channel"])]
        name = op.alias_input("Target alias", account["targets"])
        def marked(raw):
            value = int(raw)
            if value >= 0:
                raise ValueError("Enter the negative Telegram marked peer ID.")
            return value
        peer_id = t.ask("Telegram marked peer ID", marked)
        username = t.ask("Username (optional)", allow_empty=True, cancel=False)
        entry = {"kind":kind, "peer_id":peer_id}
        if username:
            entry["username"] = username
        t.line("Telyx will verify the actual peer using the selected account and network. No message is sent.")
        if t.choice(["Register and verify", "Cancel"]) != 0:
            return
        op.edit_registry(lambda data: data["accounts"][alias]["targets"].update({name:entry}),
                         baseline=baseline, verify=self.verify_registration(alias, name))

    def prepare_bot(self):
        op, t = self.op, self.t
        baseline = op.read_registry()
        alias, account = self.select_account(baseline)
        target = op.alias_input("New target alias", account["targets"])
        username = t.ask("Intended bot username", nonempty)
        scope = {"network":account["network"],"account":alias,"target":target}
        if not account.get("allow_provisioning"):
            t.line("The selected account has no provisioning grant. Set it in Edit account / provisioning authority.", "warning")
            t.pause()
            raise Back()
        op.ready()
        op.scope = scope
        result = op.perform("target_prepare", {"username":username})
        if result and result.get("ok"):
            op.snapshot()
            return scope, username
        raise Back()

    def create_bot(self):
        op, t = self.op, self.t
        action = t.choice(["Create from prepared target", "Prepare and create new dedicated bot"])
        if action == 0:
            scope = op.scoped()
            account = op.read_registry()[0]["accounts"][scope["account"]]
            username = account["targets"][scope["target"]].get("username")
            if not username:
                raise TelyxError("bot_target_required")
        else:
            scope, username = self.prepare_bot()
        name = t.ask("New bot display name", nonempty)
        if t.choice(["Create " + username + " on " + scope["network"], "Cancel"]) == 0:
            op.perform("bot_create", {"username":username,"name":name})
