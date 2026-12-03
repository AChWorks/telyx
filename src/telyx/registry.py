# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Live, narrowly scoped target provisioning by the existing Core owner."""
import os
import re
from pathlib import Path

from .config import (TelyxError, TargetConfig, load_accounts, load_backend_hooks,
                     publish_registry, registry_bytes, private_stat)
from .bot_api import read_token, sync_directory
from .lifecycle import username_key, token_stage_path, absent
from .operator_credentials import CredentialFiles
from .models import REGISTRY_OPERATIONS
from .store import binding_scope, digest

REGISTRY_METHODS = REGISTRY_OPERATIONS | {"target_list", "target_reconcile"}
LOCAL_OPERATIONS = REGISTRY_OPERATIONS


class TargetRegistry:
    def __init__(self, core, config):
        self.core = core
        self.config = config
        self.path = core.state / "config.json"
        self.expected = self.path.read_bytes()

    def list(self, req):
        account = self.core.accounts[req.account]
        return {"ok": True, "result": {
            "allow_provisioning": account.allow_provisioning,
            "targets": [{"target": alias, "kind": target.kind,
                         "username": target.username, "peer_id": target.peer_id,
                         "bot_id": target.bot_id, "provision_id": target.provision_id,
                         "provisioning_pending": bool(target.provision_id and not target.bot_id),
                         "managed_token": target.token_file is not None}
                        for alias, target in account.targets.items()]}}

    def assert_current(self):
        private_stat(self.path)
        if self.path.read_bytes() != self.expected:
            raise TelyxError("registry_changed")

    def publish(self, req, entry):
        # No await between durable publication and updating shared target
        # dictionaries. Account/session objects and all other targets survive.
        self.assert_current()
        candidate = self.config.model_copy(deep=True)
        targets = candidate.accounts[req.account].targets
        if entry is None:
            del targets[req.target]
        else:
            targets[req.target] = entry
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

    def local_result(self, req, scope, record):
        if (record["outcome"] not in ("pending", "outcome_unknown")
                and req.operation_id not in self.core.unfinalized):
            return record
        intent = record["intent"]
        target = self.core.accounts[req.account].targets.get(req.target)
        # Reconcile only the exact local intent, never replay a remote effect.
        confirmed = (intent["action"] in ("target_prepare", "target_update") and target is not None
                     and target.provision_id == intent.get("provision_id", req.operation_id)
                     and username_key(target.username) == intent["username"]) or (
                     intent["action"] == "target_remove" and target is None)
        if confirmed:
            try:
                self.assert_current()
                sync_directory(self.path.parent)
            except (OSError, TelyxError):
                confirmed = False
        result = ({"ok": True, "outcome": "confirmed", "operation_id": req.operation_id,
                   "result": {"target": req.target, "provision_id": intent.get("provision_id", req.operation_id),
                              "local_removed": intent["action"] == "target_remove"}}
                  if confirmed else {"ok": False, "outcome": "outcome_unknown",
                     "operation_id": req.operation_id, "error": {"kind": "registry_commit_unconfirmed"}})
        # Keep historical identity/intent metadata, not stale outcome fields
        # from an uncertain earlier local commit.
        metadata = {key: value for key, value in record.items()
                    if key not in ("result", "error")}
        final = self.core._finalize(req.operation_id, metadata, result)
        if final.get("error", {}).get("kind") != "journal_write_failed":
            self.core.unfinalized.pop(req.operation_id, None)
        return final

    async def change(self, method, req, session, scope):
        fingerprint = digest([method, req.model_dump()])
        record = self.prior(req, scope, fingerprint)
        if record is not None:
            return self.local_result(req, scope, record)
        account = self.core.accounts[req.account]
        if not account.allow_provisioning:
            raise TelyxError("provisioning_not_authorized")
        await session.account_identity()
        if not self.core.accepting:
            raise TelyxError("core_stopping")
        record = self.prior(req, scope, fingerprint)
        if record is not None:
            return self.local_result(req, scope, record)
        self.core.journal.require_new_id(req.operation_id)
        self.core.guard_account(req)
        self.assert_current()
        current = account.targets.get(req.target)
        if method in ("target_prepare", "target_update"):
            username = username_key(req.username)
            if not re.fullmatch(r"[A-Za-z0-9_]+", username):
                raise TelyxError("invalid_bot_username")
        if method == "target_prepare":
            if current is not None:
                raise TelyxError("target_alias_exists")
            if self.core.journal.binding(binding_scope(req.network, req.account, ("target", req.target))):
                raise TelyxError("bot_identity_already_bound")
            intent = {"action": method, "username": username}
        else:
            if current is None or current.provision_id != req.provision_id:
                raise TelyxError("target_registration_changed")
            self.core.require_idle_target(scope)
            intent = {"action": method, "provision_id": req.provision_id}
            if method == "target_update":
                if current.bot_id is not None or not absent(Path(current.token_file)):
                    raise TelyxError("bot_identity_already_bound")
                if self.core.journal.binding(binding_scope(req.network, req.account, ("target", req.target))):
                    raise TelyxError("bot_identity_already_bound")
                # Any retained creation request may already have reached the
                # provider. Keep that username/credential association intact.
                self.core.lifecycle.check_prior_creation(req, Path(current.token_file))
                intent["username"] = username
            else:
                # Backend hooks are operator-defined. Do not silently remove them.
                if any(hook.account == req.account and hook.target == req.target
                       for hook in self.config.backend_hooks.values()):
                    raise TelyxError("target_has_backend_hooks")
        _, record = self.core.journal.begin(req.operation_id, scope, fingerprint, intent, account_only=True)
        try:
            entry = None
            if method == "target_prepare":
                entry = TargetConfig(username=username, provision_id=req.operation_id,
                                     token_file=CredentialFiles(self.core.state).secret_path("token_file"))
            elif method == "target_update":
                entry = self.config.accounts[req.account].targets[req.target].model_copy(update={"username": username})
            self.publish(req, entry)
        except (OSError, TelyxError):
            # The exact registry and journal remain the recovery authority.
            return self.local_result(req, scope, record)
        return self.local_result(req, scope, record)

    def promote(self, req, bot_id):
        target = self.config.accounts[req.account].targets[req.target]
        if target.provision_id is not None:
            self.publish(req, target.model_copy(update={"bot_id": bot_id}))

    async def reconcile(self, req, session, scope):
        target = self.core.accounts[req.account].targets[req.target]
        if target.kind != "bot":
            raise TelyxError("bot_target_required")
        if target.provision_id and not target.bot_id and not self.core.accounts[req.account].allow_provisioning:
            raise TelyxError("provisioning_not_authorized")
        self.assert_current()
        self.core.require_idle_target(scope)
        await session.account_identity()
        account_lock, bot_lock = self.core.lifecycle.locks(req, session)
        async with account_lock, bot_lock:
            self.core.require_idle_target(scope)
            return await self.reconcile_locked(req, session, scope, target)

    async def reconcile_locked(self, req, session, scope, target):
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
        if absent(path) and absent(stage):
            raise TelyxError("creation_credential_unavailable")
        staged = not absent(stage)
        previous = None if absent(path) else read_token(path)
        source = stage if staged else path
        # A missing stage is acceptable only after the original operation
        # durably recorded verification, not merely because a current token
        # happens to identify the requested username.
        verified_progress = "creation_verified" if action == "bot_create" else "rotation_verified"
        if not staged and record.get("progress") != verified_progress:
            raise TelyxError("creation_credential_unavailable")
        token = read_token(source)
        expected = identity.get("bot_id")
        if action == "bot_rotate":
            if expected is None:
                raise TelyxError("identity_verification_required")
            if staged and previous is not None and previous != token:
                await self.core.lifecycle.rejected_token(self.core.lifecycle.client(previous, req), (401,))
        elif previous is not None and previous != token:
            raise TelyxError("private_token_changed")
        bot = await self.core.lifecycle.verified_bot(self.core.lifecycle.client(token, req), target, expected)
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
        return {"ok": True, "operation_id": req.operation_id,
                "result": {**bot, "target": req.target, "reconciled": True,
                           "credential_basis": "current_verified",
                           "original_outcome": record["outcome"]}}
