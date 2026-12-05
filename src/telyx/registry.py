# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Live, narrowly scoped target provisioning by the existing Core owner."""
import asyncio
import hashlib
import os
import re
import sqlite3
from dataclasses import replace
from pathlib import Path

from .config import (TelyxError, TargetConfig, AccountConfig, Config, FileLease, load_accounts, load_backend_hooks,
                     publish_registry, registry_bytes, private_stat, validate_registry, load_api_config, session_replacement_matches)
from .bot_api import read_token, sync_directory
from .lifecycle import username_key, token_stage_path, absent
from .operator_credentials import CredentialFiles
from .models import REGISTRY_OPERATIONS, Scope
from .store import binding_scope, digest
from .diagnostic import exception_details

REGISTRY_METHODS = REGISTRY_OPERATIONS | {"target_list", "target_reconcile"}
LOCAL_OPERATIONS = REGISTRY_OPERATIONS


class TargetRegistry:
    def __init__(self, core, config):
        self.core = core
        self.config = config
        self.path = core.state / "config.json"
        self.expected = self.path.read_bytes()
        self.pending_probes = {}

    def list(self, req):
        account = self.core.accounts[req.account]
        return {"ok": True, "result": {
            "effective_authority": self.core.authority.description(req),
            "targets": [{"target": alias, "kind": target.kind,
                         "username": target.username, "peer_id": target.peer_id,
                         "bot_id": target.bot_id, "provision_id": target.provision_id,
                         "provisioning_pending": bool(target.provision_id and not target.bot_id),
                         "managed_token": target.token_file is not None}
                        for alias, target in account.targets.items()
                        if self.core.authority.visible(req, alias)]}}

    def associate(self, req, resolved):
        identity = resolved.identity
        # The provider resolution and effective grant were checked by Core.
        # No await here: reuse/publish against the exact live registry snapshot.
        self.assert_current()
        if identity.representation != "full":
            raise TelyxError("peer_association_unavailable", representation=identity.representation)
        kind = {"basic_group":"group", "supergroup":"group", "gigagroup":"group",
                "broadcast":"channel"}.get(identity.kind, identity.kind)
        if kind not in ("bot", "user", "self", "group", "channel", "community", "monoforum"):
            raise TelyxError("peer_association_unavailable")
        account = self.core.accounts[req.account]
        def result(alias, created):
            return {"ok": True, "result": {"network": req.network, "account": req.account,
                    "target": alias, "marked_id": identity.marked_id,
                    "kind": identity.kind, "created": created}}
        # Keep existing valid stable associations and their evidence. Never
        # trust a username-only unverified entry or repoint an alias.
        for alias, target in account.targets.items():
            pin = target.bot_id if target.kind == "bot" else target.peer_id
            row = self.core.journal.binding(binding_scope(req.network, req.account, ("target", alias)))
            if pin is None and row is not None:
                pin = row[0]
            if (pin == identity.marked_id and target.kind == kind
                    and (row is None or row[0] == pin)):
                # A fresh exact provider identity can reverify an invalidated
                # matching binding. Never repoint an alias with a different
                # historical peer, even if the current selector was edited.
                selector = username_key(target.username)
                if not selector or (selector == username_key(resolved.primary_username)
                                    if kind == "bot" else selector in resolved.active_usernames):
                    sync_directory(self.path.parent)
                    self.core.sessions[req.account].bind(("target", alias), pin)
                    return result(alias, False)
        base = f"peer:{identity.marked_id}"
        alias, suffix = base, 1
        while (alias in account.targets or self.core.journal.binding(
                binding_scope(req.network, req.account, ("target", alias))) is not None):
            suffix += 1
            alias = f"{base}:{suffix}"
        entry = (TargetConfig(kind="bot", bot_id=identity.marked_id) if kind == "bot"
                 else TargetConfig(kind=kind, peer_id=identity.marked_id))
        scope = Scope(network=req.network, account=req.account, target=alias)
        self.publish(scope, entry)
        self.core.sessions[req.account].bind(("target", alias), identity.marked_id)
        return result(alias, True)

    def add_account(self, req):
        """Register a new private local session without replacing Core.

        No native login, credentials in results, or implicit AI grant. There
        is no await between acquisition of the new lease, registry publication
        and installation of the lazy adapter; unrelated owners remain live.
        """
        self.assert_current()
        entry=AccountConfig(network=req.network,api_file=req.api_file,
                            session_file=req.session_file,user_id=req.user_id,targets={})
        def result(changed):
            return {"ok":True,"result":{"network":req.network,"account":req.account,
                    "changed":changed,"basis":"local_registry",
                    "native_identity_verified":False}}
        existing=self.config.accounts.get(req.account)
        if existing is not None:
            if existing!=entry:
                raise TelyxError("account_alias_exists")
            self.core.check_session_file(req.account)
            # Exact replay after a lost response: confirm both publication
            # and the live owner, never replace the existing adapter.
            if req.account not in self.core.sessions:
                raise TelyxError("registry_commit_unconfirmed")
            sync_directory(self.path.parent)
            return result(False)
        if self.registry_digest(self.expected)!=req.expected_registry_sha256:
            raise TelyxError("registry_changed")
        history=self.core.journal.binding(binding_scope(req.network,req.account,"user"))
        if history is not None and req.user_id is not None and history[0]!=req.user_id:
            raise TelyxError("identity_changed")
        candidate=self.config.model_copy(deep=True)
        candidate.accounts[req.account]=entry
        candidate=validate_registry(candidate.registry_data())
        # Resolve and validate only the new account. Existing API/token
        # references belong to their current owners and must not be reloaded.
        account=load_accounts(self.core.state,Config(accounts={req.account:entry}))[req.account]
        info=private_stat(account.session)
        identity=(info.st_dev,info.st_ino)
        if identity in self.core.session_files.values():
            raise TelyxError("duplicate_session")
        lease=FileLease(account.session)
        adopted=False
        try:
            held=os.fstat(lease.fd)
            current=private_stat(account.session)
            if (held.st_dev,held.st_ino)!=identity or (current.st_dev,current.st_ino)!=identity:
                raise TelyxError("identity_configuration_changed")
            adapter=self.core.make_session_adapter(req.account,account)
            # Verify again before publishing, including a changed registry
            # from an independent local editor.
            self.assert_current()
            def install():
                nonlocal adopted
                self.config=candidate
                self.expected=registry_bytes(candidate)
                self.core.accounts[req.account]=account
                self.core.session_files[req.account]=identity
                self.core.leases.append(lease)
                self.core.session_leases[req.account]=lease
                self.core.sessions[req.account]=adapter
                adopted=True
            self.commit_account_change(candidate,install)
            return result(True)
        finally:
            if not adopted:
                lease.close()

    def account_change_candidate(self, req, candidate):
        """Check both ends of an exact local registry transition."""
        self.assert_current()
        if (self.registry_digest(self.expected)!=req.expected_registry_sha256
                or self.registry_digest(registry_bytes(candidate))!=req.desired_registry_sha256):
            raise TelyxError("registry_changed")

    def commit_account_change(self, candidate, install):
        # No await between publication and installation. An fsync failure
        # after replace cannot leave the live owner on the old registry.
        try:
            publish_registry(self.core.state,candidate)
        except OSError:
            if self.path.read_bytes()==registry_bytes(candidate):
                install()
            raise
        install()

    async def remove_account(self, req):
        """Retire exactly one idle local owner; keep all private files/evidence."""
        self.assert_current()
        alias=req.account
        def result(changed):
            return {"ok":True,"result":{"network":req.network,"account":alias,
                    "changed":changed,"basis":"local_registry","remote_logout":False}}
        account=self.config.accounts.get(alias)
        if account is None:
            if (self.registry_digest(self.expected)!=req.desired_registry_sha256
                    or alias in self.core.accounts or alias in self.core.sessions
                    or alias in self.core.session_leases):
                raise TelyxError("registry_changed")
            sync_directory(self.path.parent)
            return result(False)
        if account.network!=req.network:
            raise TelyxError("account_network_mismatch")
        candidate=self.config.model_copy(deep=True)
        del candidate.accounts[alias]
        hooks={name for name,hook in candidate.backend_hooks.items() if hook.account==alias}
        for name in hooks:
            del candidate.backend_hooks[name]
        candidate=validate_registry(candidate.registry_data())
        self.account_change_candidate(req,candidate)
        self.core.require_idle_accounts({alias})
        self.core.changing_accounts.add(alias)
        try:
            # The old lease remains held if native disconnect fails or the
            # request is cancelled. No unrelated session is closed.
            await self.finish_probe(alias)
            await self.core.sessions[alias].close()
            if not self.core.accepting:
                raise TelyxError("core_stopping")
            self.account_change_candidate(req,candidate)
            def install():
                self.config=candidate
                self.expected=registry_bytes(candidate)
                self.core.accounts.pop(alias)
                self.core.sessions.pop(alias)
                self.core.session_files.pop(alias)
                for name in hooks:
                    self.core.backend_hooks.pop(name)
                lease=self.core.session_leases.pop(alias)
                lease.close()
                self.core.leases.remove(lease)
            self.commit_account_change(candidate,install)
            return result(True)
        finally:
            self.core.changing_accounts.discard(alias)

    async def finish_probe(self, alias, *, retain_lease=False):
        """Retain ownership while a provisional disconnect is uncertain."""
        pending = self.pending_probes.get(alias)
        if pending is None:
            return None
        probe, lease = pending
        try:
            await probe.close()
        except Exception as exc:
            details = (dict(exc.details) if isinstance(exc, TelyxError) else
                       {"kind": "session_close_failed", **exception_details(exc)})
            kind = details.pop("kind")
            details["replacement_probe_retained"] = True
            raise TelyxError(kind, **details) from None
        if not retain_lease:
            lease.close()
        self.pending_probes.pop(alias)
        return lease if retain_lease else None

    @staticmethod
    def session_identity(path):
        info = private_stat(path)
        return info.st_dev, info.st_ino

    def check_replacement_lease(self, path, identity, lease):
        held = os.fstat(lease.fd)
        if (self.session_identity(path) != identity or
                (held.st_dev, held.st_ino) != identity):
            raise TelyxError("identity_configuration_changed")

    async def verify_replacement(self, alias, account, identity, history):
        """Verify a distinct candidate without writing the registered identity."""
        from .telegram import provider_error
        lease = FileLease(account.session)
        transferred = False
        try:
            self.check_replacement_lease(account.session, identity, lease)
            actual = None
            def bind(kind, remote_id):
                nonlocal actual
                self.check_replacement_lease(account.session, identity, lease)
                if (kind != "user" or type(remote_id) is not int or remote_id <= 0 or
                        (account.user_id is not None and account.user_id != remote_id) or
                        (history is not None and history[0] != remote_id)):
                    raise TelyxError("identity_changed")
                actual = remote_id
            probe = self.core.adapter(account, bind, lambda *a: None,
                                      lambda *a: None, lambda *a: None)
            self.pending_probes[alias] = (probe, lease)
            try:
                result = await probe.account_identity()
                if actual is None or result.get("user_id") != actual:
                    raise TelyxError("identity_verification_required")
            except (Exception, asyncio.CancelledError) as primary:
                try:
                    await self.finish_probe(alias)
                except (Exception, asyncio.CancelledError) as cleanup:
                    if isinstance(primary, TelyxError):
                        primary.details["cleanup_error"] = (
                            cleanup.details if isinstance(cleanup, TelyxError) else
                            {"kind": "session_cleanup_interrupted",
                             "replacement_probe_retained": True})
                if isinstance(primary, (TelyxError, asyncio.CancelledError)):
                    raise
                details = provider_error(primary)
                details.pop("kind", None)
                details["replacement_probe_retained"] = alias in self.pending_probes
                raise TelyxError("registration_verification_failed", **details) from None
            await self.finish_probe(alias, retain_lease=True)
            transferred = True
            return actual, lease
        finally:
            if not transferred and alias not in self.pending_probes:
                lease.close()

    async def replace_session(self, req):
        """Adopt an authorized same-identity session without stopping Core."""
        self.assert_current()
        alias = req.account
        registered = self.config.accounts.get(alias)
        if registered is None or registered.network != req.network:
            raise TelyxError("account_network_mismatch")
        history = self.core.journal.binding(binding_scope(req.network, alias, "user"))
        def result(changed):
            return {"ok": True, "result": {"network": req.network, "account": alias,
                    "changed": changed, "basis": "local_registry",
                    "native_identity_verified": changed}}
        if session_replacement_matches(self.config, alias, req.network, req.session_file,
                                       req.expected_user_id, req.desired_registry_sha256):
            self.core.check_session_file(alias)
            if history is not None and history[0] != registered.user_id:
                raise TelyxError("identity_changed")
            sync_directory(self.path.parent)
            return result(False)
        if registered.user_id != req.expected_user_id:
            raise TelyxError("registry_changed")
        intended = self.config.model_copy(deep=True)
        intended.accounts[alias].session_file = req.session_file
        intended = validate_registry(intended.registry_data())
        self.account_change_candidate(req, intended)
        old = self.core.accounts[alias]
        path = (self.core.state / Path(req.session_file).expanduser()).absolute()
        if path.suffix != ".session":
            raise TelyxError("session_file_extension")
        identity = self.session_identity(path)
        path = path.resolve()
        if any(identity == value for name, value in self.core.session_files.items() if name != alias):
            raise TelyxError("duplicate_session")
        prior_lease = self.core.session_leases[alias]
        same_file = identity == self.core.session_files[alias]
        self.core.require_idle_accounts({alias})
        self.core.changing_accounts.add(alias)
        lease = None
        adopted = False
        try:
            await self.finish_probe(alias)
            if same_file:
                self.core.check_session_file(alias)
                verified = (await self.core.sessions[alias].account_identity()).get("user_id")
                if (type(verified) is not int or verified <= 0 or
                        (old.user_id is not None and old.user_id != verified) or
                        (history is not None and history[0] != verified)):
                    raise TelyxError("identity_changed")
            else:
                verified, lease = await self.verify_replacement(
                    alias, replace(old, session=path), identity, history)
            candidate = intended.model_copy(deep=True)
            candidate.accounts[alias].user_id = verified
            account = replace(old, session=path, user_id=verified)
            adapter = self.core.make_session_adapter(alias, account)
            await self.core.sessions[alias].close()
            if not self.core.accepting:
                raise TelyxError("core_stopping")
            self.account_change_candidate(req, intended)
            self.check_replacement_lease(path, identity, prior_lease if same_file else lease)
            def install():
                nonlocal adopted
                self.config = candidate
                self.expected = registry_bytes(candidate)
                self.core.accounts[alias] = account
                self.core.sessions[alias] = adapter
                self.core.session_files[alias] = identity
                if not same_file:
                    self.core.session_leases[alias] = lease
                    self.core.leases.append(lease)
                    adopted = True
                    prior_lease.close()
                    self.core.leases.remove(prior_lease)
            self.commit_account_change(candidate, install)
            return result(True)
        finally:
            if lease is not None and not adopted:
                lease.close()
            self.core.changing_accounts.discard(alias)

    def remove_application(self, req):
        self.assert_current()
        if self.registry_digest(self.expected) != req.expected_registry_sha256:
            raise TelyxError("registry_changed")
        try:
            changed = CredentialFiles(self.core.state).remove_application(
                req.application, self.config, identity=(req.device, req.inode),
                expected_recovery=req.expected_recovery)
        except TelyxError as exc:
            if exc.details["kind"] != "application_removal_unconfirmed":
                raise
            return {"ok": False, "outcome": "local_effect_unknown", "error": exc.details}
        return {"ok": True, "result": {"application": req.application,
                "changed": changed, "basis": "local_registry"}}

    async def reassign_applications(self, req):
        """Change local API application references without replacing Core.

        Reuse the exact session leases, targets, grants and journal. A change
        of credentials retires only the affected native adapter. No native
        authentication or provider mutation is performed by this operation.
        """
        self.assert_current()
        aliases={item.account for item in req.assignments}
        selected=[{"network":item.network,"account":item.account} for item in req.assignments]
        def result(changed):
            return {"ok":True,"result":{"accounts":selected,"changed":changed,
                    "basis":"local_registry","native_identity_verified":False}}
        candidate=self.config.model_copy(deep=True)
        for item in req.assignments:
            account=candidate.accounts.get(item.account)
            if account is None or account.network!=item.network:
                raise TelyxError("account_network_mismatch")
            account.api_file=item.api_file
            self.core.check_session_file(item.account)
        candidate=validate_registry(candidate.registry_data())
        desired=registry_bytes(candidate)
        if (self.expected==desired
                and self.registry_digest(desired)==req.desired_registry_sha256):
            sync_directory(self.path.parent)
            return result(False)
        self.account_change_candidate(req,candidate)
        replacements={}
        selected_api={}
        for item in req.assignments:
            old=self.core.accounts[item.account]
            path=(self.core.state/Path(item.api_file).expanduser()).absolute()
            api=load_api_config(path)
            selected_api[path]=api
            if old.api!=api:
                new=replace(old,api=api)
                replacements[item.account]=(new,self.core.make_session_adapter(item.account,new))
        # Unchanged credentials can reuse the live owner even when a different
        # private application file now holds them.
        retiring=set(replacements)
        self.core.require_idle_accounts(retiring)
        self.core.changing_accounts.update(retiring)
        try:
            for alias in replacements:
                await self.core.sessions[alias].close()
            if not self.core.accepting:
                raise TelyxError("core_stopping")
            self.account_change_candidate(req,candidate)
            for alias in aliases:
                self.core.check_session_file(alias)
            if any(load_api_config(path)!=api for path,api in selected_api.items()):
                raise TelyxError("registry_changed")
            def install():
                self.config=candidate
                self.expected=desired
                for alias,(account,adapter) in replacements.items():
                    self.core.accounts[alias]=account
                    self.core.sessions[alias]=adapter
            self.commit_account_change(candidate,install)
            return result(True)
        finally:
            self.core.changing_accounts.difference_update(retiring)

    def set_access(self, req):
        """Operator-only compare-and-set; keep the existing session owner."""
        self.assert_current()
        self.core.check_session_file(req.account)
        current = self.config.accounts[req.account].ai_access
        def result(changed):
            grant = self.config.accounts[req.account].ai_access
            return {"ok": True, "result": {
                "network": req.network, "account": req.account,
                "ai_access": grant.model_dump(exclude_none=True) if grant else None,
                "changed": changed, "basis": "local_registry"}}
        if current == req.grant:
            sync_directory(self.path.parent)
            return result(False)
        if current != req.expected:
            raise TelyxError("registry_changed")
        candidate = self.config.model_copy(deep=True)
        candidate.accounts[req.account].ai_access = req.grant
        candidate = validate_registry(candidate.registry_data())
        def install():
            self.config = candidate
            self.expected = registry_bytes(candidate)
            self.core.accounts[req.account].ai_access = candidate.accounts[req.account].ai_access
        self.commit_account_change(candidate,install)
        return result(True)

    def assert_current(self):
        private_stat(self.path)
        if self.path.read_bytes() != self.expected:
            raise TelyxError("registry_changed")

    def candidate(self, req, entry):
        candidate = self.config.model_copy(deep=True)
        targets = candidate.accounts[req.account].targets
        if entry is None:
            del targets[req.target]
        else:
            targets[req.target] = entry
        return candidate

    def publish(self, req, entry):
        # No await between durable publication and updating shared target
        # dictionaries. Account/session objects and all other targets survive.
        self.assert_current()
        candidate = self.candidate(req, entry)
        loaded = load_accounts(self.core.state, candidate)
        hooks = load_backend_hooks(self.core.state, candidate)
        self.core.check_session_file(req.account)
        try:
            publish_registry(self.core.state, candidate)
        except OSError:
            # replace may have succeeded before the directory fsync failed.
            # Adopt only exact committed bytes, then report the uncertainty.
            if self.path.read_bytes() != registry_bytes(candidate):
                raise
            self.install(req, candidate, loaded, hooks)
            raise
        self.install(req, candidate, loaded, hooks)

    def install(self, req, candidate, loaded, hooks):
        self.config = candidate
        self.expected = registry_bytes(candidate)
        account = self.core.accounts[req.account]
        target = loaded[req.account].targets.get(req.target)
        if target is None:
            account.targets.pop(req.target, None)
        else:
            account.targets[req.target] = target
        session = self.core.sessions[req.account]
        if hasattr(session, "targets"):
            session.targets.pop(req.target, None)
        if hasattr(session, "observation_failures"):
            session.observation_failures.pop(req.target, None)
        self.core.backend_hooks = hooks

    def removed_creation(self, req, scope):
        record = self.core.journal.lookup(req.operation_id, scope)
        intent = (record or {}).get("intent") or {}
        if intent.get("action") != "bot_create" or not intent.get("provision_id"):
            return None
        target = self.core.accounts[req.account].targets.get(req.target)
        if (target is not None and target.kind == "bot" and
                username_key(target.username) == intent["username"] and
                target.token_file == intent.get("credential", {}).get("destination")):
            return None
        self.core.guard_account(req)
        current = self.core.journal.binding(binding_scope(req.network, req.account, "user"))
        if current is None or (record.get("identity") or {}).get("user_id") != current[0]:
            raise TelyxError("identity_configuration_changed")
        return self.core.settle_operation_record(req.operation_id, record)

    def prior(self, req, scope, fingerprint=None):
        record = self.core.journal.lookup(req.operation_id, scope, fingerprint)
        if record is None or (record.get("intent") or {}).get("action") not in LOCAL_OPERATIONS:
            return None
        self.core.guard_account(req)
        identity = record.get("identity") or {}
        current = self.core.journal.binding(binding_scope(req.network, req.account, "user"))
        if current is None or identity.get("user_id") != current[0]:
            raise TelyxError("identity_configuration_changed")
        return record

    @staticmethod
    def registry_digest(raw):
        return hashlib.sha256(raw).hexdigest()

    def registry_version(self):
        info = private_stat(self.path)
        return [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size]

    def transaction_state(self, transaction):
        self.assert_current()
        actual = self.registry_digest(self.expected)
        if actual == transaction.get("after"):
            return "committed"
        if (actual == transaction.get("before") and
                self.registry_version() == transaction.get("before_version")):
            return "not_applied"
        # Identical contents after a later atomic replacement do not prove
        # that the original transaction was never committed.
        return "conflict" if transaction else "unknown"

    def creation_source(self, req, username, operation_id):
        rows = self.core.journal.creation_records(
            req.network, self.core.sessions[req.account].user_id, username,
            operation_id=operation_id)
        if len(rows) != 1 or not rows[0][1]["intent"].get("provision_id"):
            raise TelyxError("credential_operation_required")
        scope, record = rows[0]
        association = record["intent"].get("credential", {})
        path = Path(association.get("destination", ""))
        if (not path.is_absolute() or association.get("staged") !=
                str(token_stage_path(path, operation_id))):
            raise TelyxError("identity_configuration_changed")
        return scope, record, path

    def entry_for(self, req, intent):
        action = intent["action"]
        if action == "target_remove":
            return None
        if action == "target_update":
            return self.config.accounts[req.account].targets[req.target].model_copy(
                update={"username": intent["username"]})
        recovery_id = intent.get("recovery_operation_id")
        if recovery_id is None:
            path = CredentialFiles(self.core.state).planned_bot_token(req.operation_id)
        else:
            _, _, path = self.creation_source(req, intent["username"], recovery_id)
        return TargetConfig(username=intent["username"], provision_id=req.operation_id,
                            token_file=str(path))

    def local_result(self, req, scope, record, *, retry=False):
        if (record["outcome"] not in ("pending", "outcome_unknown")
                and req.operation_id not in self.core.unfinalized):
            return record
        intent = record["intent"]
        transaction = intent.get("registry_transaction") or {}
        prior_failure = record.get("registry_failure")
        if prior_failure is None and record.get("error", {}).get("kind") == "journal_write_failed":
            prior_failure = record["error"]
        if prior_failure is None and req.operation_id in self.core.unfinalized:
            prior_failure = self.core.unfinalized[req.operation_id].get(
                "registry_failure", self.core.unfinalized[req.operation_id]["error"])
        failure = None
        phase = "registry_precondition"
        commit_state = "unknown"

        def remember(exc):
            nonlocal failure, prior_failure
            failure = {"stage": phase, **(exc.details if isinstance(exc, TelyxError)
                       else {"kind": "registry_storage_failed", **exception_details(exc)})}
            if prior_failure is None:
                prior_failure = failure

        confirmed = record.get("progress") == "registry_committed"
        if not confirmed:
            try:
                commit_state = self.transaction_state(transaction)
                if commit_state == "not_applied" and retry:
                    self.core.authority.check(req, intent["action"])
                    phase = "registry_prepare"
                    self.validate_intent(req, scope, intent)
                    entry = self.entry_for(req, intent)
                    if self.registry_digest(registry_bytes(self.candidate(req, entry))) != transaction["after"]:
                        raise TelyxError("registry_transaction_conflict")
                    if intent["action"] == "target_prepare" and not intent.get("recovery_operation_id"):
                        phase = "credential_destination"
                        CredentialFiles(self.core.state).prepare_bot_token(req.operation_id)
                    phase = "registry_publish"
                    self.publish(req, entry)
            except (OSError, TelyxError, sqlite3.Error) as exc:
                remember(exc)

            # Inspect actual bytes again even after an exception: replacement
            # may already have occurred. Do not replay a changed baseline.
            try:
                phase = "registry_readback"
                commit_state = self.transaction_state(transaction)
                if commit_state == "committed":
                    phase = "registry_directory_sync"
                    sync_directory(self.path.parent)
                    # Record proof before finalization. A later intentional
                    # registry edit cannot turn a confirmed commit into a retry.
                    phase = "registry_commit_evidence"
                    self.core.journal.progress(req.operation_id, "registry_committed", reconciliation=True)
                    confirmed = True
            except (OSError, TelyxError, sqlite3.Error) as exc:
                commit_state = "unknown"
                remember(exc)
        if confirmed:
            result = {"ok": True, "outcome": "confirmed", "operation_id": req.operation_id,
                      "result": {"target": req.target,
                                 "provision_id": intent.get("provision_id", req.operation_id),
                                 "local_removed": intent["action"] == "target_remove"}}
            if intent.get("recovery_operation_id"):
                result["result"]["recovery_operation_id"] = intent["recovery_operation_id"]
        else:
            kind = {"not_applied": "registry_commit_not_applied",
                    "conflict": "registry_transaction_conflict"}.get(commit_state, "registry_commit_unconfirmed")
            result = {"ok": False, "outcome": "outcome_unknown", "operation_id": req.operation_id,
                      "error": {"kind": kind, "commit_state": commit_state}}
            if failure is not None or prior_failure is not None:
                result["error"]["recovery_error"] = failure or prior_failure
        if prior_failure is not None:
            result["registry_failure"] = prior_failure
        # Keep historical identity/intent, never stale outcome fields.
        metadata = {key: value for key, value in record.items()
                    if key in ("identity", "identity_basis", "intent", "submitted_at")}
        final = self.core._finalize(req.operation_id, metadata, result)
        if final.get("error", {}).get("kind") == "journal_write_failed":
            if prior_failure is not None:
                self.core.unfinalized[req.operation_id]["registry_failure"] = prior_failure
                final["registry_failure"] = prior_failure
        else:
            self.core.unfinalized.pop(req.operation_id, None)
        return final

    def validate_intent(self, req, scope, intent):
        account = self.core.accounts[req.account]
        current = account.targets.get(req.target)
        binding = self.core.journal.binding(binding_scope(req.network, req.account, ("target", req.target)))
        if intent["action"] == "target_prepare":
            if current is not None:
                raise TelyxError("target_alias_exists")
            username = intent["username"]
            recovery_id = intent.get("recovery_operation_id")
            prior = self.core.lifecycle.unresolved_creation(req, username, managed=True)
            if prior is not None and prior[1]["intent"].get("provision_id") and (
                    prior[1]["operation_id"] != recovery_id):
                raise TelyxError("creation_requires_reconciliation",
                                 operation_id=prior[1]["operation_id"])
            if recovery_id:
                original_scope, _, _ = self.creation_source(req, username, recovery_id)
                if binding is not None and (original_scope != scope or
                        binding[1] not in (None, digest(["bot_username", username]))):
                    raise TelyxError("bot_identity_already_bound")
            elif binding is not None:
                raise TelyxError("bot_identity_already_bound")
            return
        if current is None or current.provision_id != intent["provision_id"]:
            raise TelyxError("target_registration_changed")
        self.core.require_idle_target(scope)
        if intent["action"] == "target_update":
            if current.bot_id is not None or not absent(Path(current.token_file)) or binding is not None:
                raise TelyxError("bot_identity_already_bound")
            self.core.lifecycle.check_prior_creation(req, current)
        elif any(hook.account == req.account and hook.target == req.target
                 for hook in self.config.backend_hooks.values()):
            raise TelyxError("target_has_backend_hooks")

    async def change(self, method, req, session, scope):
        fingerprint = digest([method, req.model_dump()])
        record = self.prior(req, scope, fingerprint)
        if record is not None and record["outcome"] not in ("pending", "outcome_unknown"):
            if req.operation_id not in self.core.unfinalized:
                return record
        await session.account_identity()
        self.core.authority.check(req, method)
        if not self.core.accepting:
            raise TelyxError("core_stopping")
        record = self.prior(req, scope, fingerprint)
        if record is not None:
            return self.local_result(req, scope, record, retry=True)
        self.core.journal.require_new_id(req.operation_id)
        self.core.guard_account(req)
        self.assert_current()
        intent = {"action": method}
        if method in ("target_prepare", "target_update"):
            username = username_key(req.username)
            if not re.fullmatch(r"[A-Za-z0-9_]+", username):
                raise TelyxError("invalid_bot_username")
            intent["username"] = username
        if method == "target_prepare":
            prior = self.core.lifecycle.unresolved_creation(req, username, managed=True)
            if prior is not None and prior[1]["intent"].get("provision_id"):
                # Restore the exact original managed credential association
                # instead of allocating a second destination for the effect.
                intent["recovery_operation_id"] = prior[1]["operation_id"]
        else:
            intent["provision_id"] = req.provision_id
        self.validate_intent(req, scope, intent)
        entry = self.entry_for(req, intent)
        intent["registry_transaction"] = {
            "before": self.registry_digest(self.expected),
            "before_version": self.registry_version(),
            "after": self.registry_digest(registry_bytes(self.candidate(req, entry)))}
        _, record = self.core.journal.begin(req.operation_id, scope, fingerprint, intent, account_only=True)
        return self.local_result(req, scope, record, retry=True)

    def promote(self, req, bot_id):
        target = self.config.accounts[req.account].targets[req.target]
        if target.provision_id is not None:
            self.publish(req, target.model_copy(update={"bot_id": bot_id}))

    async def reconcile(self, req, session, scope):
        target = self.core.accounts[req.account].targets[req.target]
        if target.kind != "bot":
            raise TelyxError("bot_target_required")
        if target.token_file is None:
            raise TelyxError("private_token_file_required")
        self.assert_current()
        self.core.require_idle_target(scope)
        await session.account_identity()
        account_lock, bot_lock = self.core.lifecycle.locks(req, session)
        async with account_lock, bot_lock:
            self.core.authority.check(req, "target_reconcile")
            self.core.require_idle_target(scope)
            return await self.reconcile_locked(req, session, scope, target)

    async def reconcile_locked(self, req, session, scope, target):
        # Normal rotation and existing same-scope operations retain their
        # established lookup contract. A reattached creation can instead
        # resolve the original operation across local aliases, using the
        # verified provider account, username and exact private destination.
        record = None
        if target.provision_id:
            rows = self.core.journal.creation_records(req.network, session.user_id,
                username_key(target.username), operation_id=req.operation_id)
            if rows and rows[0][1]["intent"].get("provision_id"):
                original_scope, candidate = rows[0]
                if original_scope != scope:
                    _, candidate, original_path = self.creation_source(
                        req, username_key(target.username), req.operation_id)
                    if original_path != Path(target.token_file):
                        raise TelyxError("identity_configuration_changed")
                    self.core.guard_evidence(req)
                    record = self.core.settle_operation_record(req.operation_id, candidate)
        if record is None:
            record = self.core.operation_result(req, scope)
        intent = (record or {}).get("intent") or {}
        action = intent.get("action")
        if action not in ("bot_create", "bot_rotate"):
            raise TelyxError("credential_operation_required")
        if record["outcome"] not in ("confirmed", "outcome_unknown", "pending"):
            raise TelyxError("credential_operation_required")
        if record["outcome"] == "pending":
            return record
        path = self.core.lifecycle.token_path(req)
        stage = token_stage_path(path, req.operation_id)
        if intent.get("credential") != {"destination": str(path), "staged": str(stage)}:
            raise TelyxError("identity_configuration_changed")
        identity = record.get("identity") or {}
        if identity.get("user_id") != session.user_id:
            raise TelyxError("identity_configuration_changed")
        managed_progress=record.get("progress")
        if absent(path) and absent(stage):
            if (action!="bot_create" or not intent.get("manager_target")
                    or not isinstance(managed_progress,dict)
                    or managed_progress.get("stage") not in ("managed_create_intent","managed_bot_created","managed_token_staged")):
                raise TelyxError("creation_credential_unavailable")
            manager_scope=Scope(network=req.network,account=req.account,target=intent["manager_target"])
            _,manager_key=self.core.select(manager_scope)
            self.core.hold_scope(manager_key)
            try:
                _,child_id=await self.core.lifecycle.managed_stage(req,session,intent["manager_target"],
                    intent["manager_bot_id"],stage,
                    lambda value:self.core.journal.progress(req.operation_id,value,reconciliation=True),
                    expected_id=managed_progress.get("bot_id"),method="target_reconcile")
                managed_progress={"bot_id":child_id}
            finally:
                self.core.release_scope(manager_key)
        if (action=="bot_rotate" and intent.get("manager_target") and absent(stage)
                and isinstance(managed_progress,dict)
                and managed_progress.get("stage") in ("managed_rotate_intent","managed_replacement_staged")):
            if absent(path):
                raise TelyxError("creation_credential_unavailable")
            old=read_token(path)
            if digest(old)!=intent.get("old_credential_sha256"):
                raise TelyxError("private_token_changed")
            manager_scope=Scope(network=req.network,account=req.account,target=intent["manager_target"])
            _,manager_key=self.core.select(manager_scope)
            self.core.hold_scope(manager_key)
            try:
                expected=identity.get("bot_id")
                if expected is None or managed_progress.get("bot_id")!=expected:
                    raise TelyxError("managed_bot_relationship_unconfirmed")
                await self.core.lifecycle.managed_rotation_stage(req,session,intent["manager_target"],
                    intent["manager_bot_id"],expected,stage,old,
                    lambda value:self.core.journal.progress(req.operation_id,value,reconciliation=True),
                    replace=False,method="target_reconcile")
            finally:
                self.core.release_scope(manager_key)
        staged = not absent(stage)
        previous = None if absent(path) else read_token(path)
        source = stage if staged else path
        # A missing stage is acceptable only after the original operation
        # durably recorded verification, not merely because a current token
        # happens to identify the requested username.
        verified_progress = "creation_verified" if action == "bot_create" else "rotation_verified"
        if not staged and record.get("progress") not in (
                verified_progress, "creation_reconciled" if action == "bot_create" else verified_progress):
            raise TelyxError("creation_credential_unavailable")
        token = read_token(source)
        expected = identity.get("bot_id")
        if action=="bot_create" and intent.get("manager_bot_id") is not None:
            self.core.authority.check(req,"target_reconcile",marked_id=intent["manager_bot_id"])
            expected=await self.core.lifecycle.managed_child(req,session,intent["manager_bot_id"],
                (managed_progress.get("bot_id") if isinstance(managed_progress,dict) else None) or expected)
            self.core.authority.check(req,"target_reconcile",marked_id=expected)
        if action == "bot_rotate":
            if intent.get("manager_target"):
                self.core.authority.check(req,"target_reconcile",marked_id=intent["manager_bot_id"])
                await self.core.lifecycle.managed_child(req,session,intent["manager_bot_id"],expected)
                if staged and (previous is None or (previous!=token and digest(previous)!=intent.get("old_credential_sha256"))):
                    raise TelyxError("private_token_changed")
            if expected is None:
                raise TelyxError("identity_verification_required")
            if staged and previous is not None and previous != token:
                await self.core.lifecycle.rejected_token(self.core.lifecycle.client(previous, req), (401,))
        elif previous is not None and previous != token:
            raise TelyxError("private_token_changed")
        bot = await self.core.lifecycle.verified_bot(self.core.lifecycle.client(token, req), target, expected)
        self.core.authority.check(req, "target_reconcile")
        self.core.require_idle_target(scope)
        self.core.guard_evidence(req)
        self.assert_current()
        if (read_token(source) != token or (None if absent(path) else read_token(path)) != previous
                or (not absent(stage)) != staged):
            raise TelyxError("private_token_changed")
        # The original effect remains historical. Record the verified stage
        # before local publication so a crash after consuming the stage can
        # be reconciled again without asking Telegram to change credentials.
        self.core.journal.progress(req.operation_id, verified_progress, reconciliation=True)
        session.bind(("target", req.target), bot["bot_id"])
        if staged:
            if previous is None:
                os.link(stage, path, follow_symlinks=False)
                stage.unlink()
            elif previous == token:
                stage.unlink()
            else:
                # Only a rotation with the original old token rejected can
                # reach this branch. Never replace unrelated live credentials.
                os.replace(stage, path)
        sync_directory(path.parent)
        if target.provision_id and target.bot_id is None:
            self.promote(req, bot["bot_id"])
        if action == "bot_create":
            self.core.journal.progress(req.operation_id, "creation_reconciled", reconciliation=True)
        return {"ok": True, "operation_id": req.operation_id,
                "result": {**bot, "target": req.target, "reconciled": True,
                           "credential_basis": "current_verified",
                           "original_outcome": record["outcome"]}}
