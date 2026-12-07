# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared session owner and durable mutation/observation semantics."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sqlite3
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from weakref import WeakValueDictionary

from pydantic import ValidationError

from .config import (FileLease, TelyxError, load_accounts, load_backend_hooks,
                     load_config, state_directory, private_stat)
from .models import INTERACTION_READS, INTERACTION_MUTATIONS, INTERACTION_ACTIONS, REQUESTS, LIFECYCLE_MUTATIONS, MESSAGE_MUTATIONS, MUTATIONS, ACCOUNT_MUTATIONS, MEMBERSHIP_MUTATIONS, PARTICIPANT_MUTATIONS, CHAT_MUTATIONS, Scope, AccountScope, AccountAccessChange, OperatorAccountAdd, OperatorAccountRemove, OperatorApplicationsReassign, OperatorApplicationRemove, OperatorSessionReplace, OperatorSessionLogout, InviteAdminReference, FolderInviteReference, FolderInviteJoin, normalize_folder_invite, normalize_invite, validation_issues
from .bot_api import redact, redact_json
from .bot_actor import BotActor, ACK_SUBMISSION_STAGE, COMMERCE_MUTATIONS, COMMERCE_SUBMISSION_STAGE, INTERACTIVE_MUTATIONS, INTERACTIVE_SUBMISSION_STAGE
from .models import BOT_ACTOR_METHODS, BOT_ACTOR_MUTATIONS, PEER_FILE_MUTATIONS, ACCOUNT_FILE_MUTATIONS, ScopedArtifact, STORY_READS, STORY_MUTATIONS
from .models import AccountOperation, PRIVATE_PHONEBOOK_METHODS, PRIVATE_PHONEBOOK_MUTATIONS, PRIVATE_DURABLE_OPERATIONS
from .native_phonebook import read_export
from .native_folders import visible_folders, PEER_LISTS
from .native_account_settings import SETTINGS_READS
from .native_content_utilities import TRANSCRIPTION_SUBMISSION_STAGE
from .native_interactions import MODERATION_SUBMISSION_STAGE
from .native_stories import STORY_SUBMISSION_STAGE
from .native_appearance import APPEARANCE_MUTATIONS, DIALOG_APPEARANCE_MUTATIONS, APPEARANCE_SUBMISSION_STAGE
from .native_authorizations import is_logout_acknowledgement, logout_acknowledgement_result
from .diagnostic import exception_details, failure_log
from .artifacts import ArtifactStore, ArtifactRef, disk_io
from .native_payload import comparable_payload
from .native_participants import InviteNotAccepted, ADMIN_SUBMISSION_STAGE
from .peers import identity_peer
from .store import Journal, binding_scope, digest, encode
from .telegram import TelegramAccount, provider_error
from .scenario import (ScenarioRunner, ScenarioRunRequest, ScenarioStatusRequest,
                       ScenarioStatus, ScenarioList, ScenarioMatrixRequest)
from .observations import Observations
from .surface import describe_methods, runtime_identity
from .lifecycle import ConfigurationRejected, Lifecycle, username_key, CONFIGURATION_SUBMISSION_STAGE
from .registry import TargetRegistry, REGISTRY_METHODS
from .authority import EffectiveAuthority, caller, is_operator, has_related_route_evidence


def session_binding_key(path, session_file):
    return digest(["session", str(path), *session_file])


def binding_config(account, kind, session_file):
    if kind == "user":
        return session_binding_key(account.session,session_file)
    target = account.targets[kind[1]]
    if target.kind == "bot":
        if target.username is None:
            return digest(["native_bot", target.bot_id])
        return digest(["bot_username", target.username.lstrip("@").casefold()])
    return digest(["native_peer", target.kind, target.peer_id])


def binding_pin(account, kind):
    if kind == "user":
        return account.user_id
    target = account.targets[kind[1]]
    return target.bot_id if target.kind == "bot" else target.peer_id


def media_intent(item):
    ref = item.content_ref
    result = {"content_sha256": ref.sha256, "content_size": ref.size,
              "filename_sha256": hashlib.sha256(item.filename.encode()).hexdigest()}
    if getattr(item,"caption",None) is not None:
        result["caption_sha256"] = hashlib.sha256(item.caption.encode()).hexdigest()
    if getattr(item,"entities",None) is not None:
        result["entities_sha256"] = digest([entity.model_dump() for entity in item.entities])
    if getattr(item,"expected_kind",None) is not None:
        result["expected_kind"] = redact(item.expected_kind)
    if getattr(item,"audio_metadata",None) is not None:
        result["audio_metadata_sha256"] = digest(item.audio_metadata.model_dump())
    return result


def delivery_intent(req):
    from .message_content import DELIVERY_FIELDS
    values={k:v for k,v in req.model_dump(mode="json").items() if k in DELIVERY_FIELDS and v is not None}
    return {"delivery_sha256":digest(values)} if values else {}


def operation_intent(method, req):
    if method in STORY_MUTATIONS:
        return {"action":method,
                **{key:getattr(req,key) for key in ("story_id","max_story_id") if getattr(req,key,None) is not None},
                **(media_intent(req) if method in PEER_FILE_MUTATIONS else {}),
                "affected_peer_ids":sorted({mid for rule in (getattr(req,"privacy_rules",None) or []) for mid in (rule.peer_ids or [])}),
                "parameters_sha256":digest(req.model_dump(mode="json",exclude={"operation_id"}))}
    if method in INTERACTION_MUTATIONS:
        return {"action":method,
                **{key:getattr(req,key) for key in ("message_id","message_ids","scheduled_id","poll_id","topic_id","thread_peer_id","send_as_id","shortcut_id")
                   if getattr(req,key,None) is not None},
                **(media_intent(req) if method in PEER_FILE_MUTATIONS else {}),
                "parameters_sha256":digest(req.model_dump(mode="json",exclude={"operation_id"}))}
    if method in ("send", "edit_message"):
        # Match a candidate in actual history without duplicating text or links.
        intent = {"action": method, "text_sha256": hashlib.sha256(req.text.encode()).hexdigest(),**delivery_intent(req)}
        if req.entities is not None:
            intent["entities_sha256"] = digest([entity.model_dump() for entity in req.entities])
        if method == "edit_message":
            intent["message_id"] = req.message_id
        elif req.reply_to is not None:
            intent["reply_to"] = req.reply_to
        for key in ("topic_id","thread_peer_id","send_as_id"):
            value=getattr(req,key,None)
            if value is not None:
                intent[key]=value
        return intent
    if method in ("membership_join", "membership_leave"):
        return {"action":method}
    if method in ("chat_configure","dialog_configure"):
        return {"action":method,"field":req.field,"value_sha256":digest(req.value)}
    if method in ("dialog_alerts_read","topic_alerts_read"):
        return {"action":method,"kind":req.kind,
                **({"topic_id":req.topic_id} if method=="topic_alerts_read" else {})}
    if method=="dialog_read_history":
        return {"action":method,"max_id":req.max_id}
    if method=="dialog_draft_set":
        return {"action":method,"text_sha256":digest(req.text),
                "entities_sha256":digest(req.entities) if req.entities is None else
                    digest([entity.model_dump() for entity in req.entities]),
                "reply_to":req.reply_to,"no_webpage":req.no_webpage}
    if method=="chat_discussion_set":
        return {"action":method,"group_id":req.group_id,
                "affected_peer_ids":[] if req.group_id is None else [req.group_id]}
    if method=="community_participant_ban_set":
        return {"action":method,"participant_id":req.participant_id,"affected_peer_ids":[req.participant_id],"banned":req.banned}
    if method in ("community_link_set","community_request_decide"):
        return {"action":method,"affected_peer_ids":[req.marked_id],
                "parameters_sha256":digest(req.model_dump(exclude={"operation_id"}))}
    if method=="monoforum_read_history":
        return {"action":method,"thread_peer_id":req.thread_peer_id,"max_id":req.max_id}
    if method.startswith("monoforum_"):
        return {"action":method,"thread_peer_id":req.thread_peer_id,
                "parameters_sha256":digest(req.model_dump(exclude={"operation_id"}))}
    if method in CHAT_MUTATIONS:
        return {"action":method,**(media_intent(req) if method in PEER_FILE_MUTATIONS else {}),
                "admin_id":getattr(req,"admin_id",None),
                "invite_ref":getattr(req,"invite_ref",None),
                "topic_id":getattr(req,"topic_id",None),
                "parameters_sha256":digest(req.model_dump(exclude={"operation_id"}))}
    if method == "participant_admin_set":
        return {"action":method,"participant_id":req.participant_id,"is_admin":req.is_admin,
                "rights":req.rights,"rank_sha256":digest(req.rank) if req.rank is not None else None}
    if method in PARTICIPANT_MUTATIONS:
        return {"action":method,"participant_id":req.participant_id,
                "parameters_sha256":digest(req.model_dump(exclude={"operation_id"}))}
    if method == "forward_messages":
        return {"action":method, "source_target":req.source_target,
                "message_ids":req.message_ids, "mode":req.mode,
                **{key:getattr(req,key) for key in ("source_topic_id","source_thread_peer_id","topic_id","thread_peer_id","send_as_id")
                   if getattr(req,key) is not None}}
    if method == "send_payload":
        intent = {"action":method, "payload_kind":req.payload.kind,
                  "fields_sha256":digest(comparable_payload(req.payload)),**delivery_intent(req)}
        for key in ("topic_id","thread_peer_id","send_as_id"):
            if getattr(req,key,None) is not None:
                intent[key]=getattr(req,key)
        if req.button is not None:
            intent["button"] = req.button.model_dump()
        if req.reply_to is not None:
            intent["reply_to"] = req.reply_to
        return intent
    if method == "delete_message":
        return {"action": method, "message_id": req.message_id, "revoke": req.revoke,
                **{k:getattr(req,k) for k in ("topic_id","thread_peer_id") if getattr(req,k,None) is not None}}
    if method in ("send_media", "send_album"):
        intent = {"action": method, "force_document": req.force_document,**delivery_intent(req)}
        if method == "send_media":
            intent.update(media_intent(req))
            for key in ("voice_note", "video_note", "mime_type"):
                value = getattr(req, key)
                if value is not None and value is not False:
                    intent[key] = redact(value)
        else:
            intent["files"] = [media_intent(item) for item in req.files]
        for key in ("reply_to", "supports_streaming", "topic_id", "thread_peer_id", "send_as_id"):
            value = getattr(req, key)
            if value is not None:
                intent[key] = value
        return intent
    if method == "click":
        key = {"callback_key": req.callback_key} if req.callback_key is not None else {"button_key": req.button_key}
        return {"action": method, "message_id": req.message_id, "row": req.row,
                "column": req.column, **key,
                **{k:getattr(req,k) for k in ("topic_id","thread_peer_id") if getattr(req,k) is not None}}
    raise TelyxError("unknown_message_action")


def operation_fingerprints(method, req):
    payload = req.model_dump(mode="json") if method in INTERACTION_MUTATIONS else req.model_dump()
    fingerprint = digest([method, payload])
    # Earlier Core/CLI requests with the omitted lifecycle timeout stored the
    # unvalidated integer default; explicit values (including old MCP defaults)
    # were floats. Recognize only this historical equivalent, without changing
    # the rest of the request or rewriting an existing journal record.
    equivalent = None
    if method=="bot_actor_answer_callback" and req.update_key is None:
        equivalent=digest([method,{k:v for k,v in payload.items() if k!="update_key"}])
    elif method in LIFECYCLE_MUTATIONS and payload["timeout_seconds"] == 30.0:
        equivalent = digest([method, {**payload, "timeout_seconds": 30}])
    elif method == "send" and req.reply_to is None and req.entities is None:
        equivalent = digest([method, {k: v for k, v in payload.items() if k not in ("reply_to", "entities")}])
    elif method == "click" and req.button_key is None:
        equivalent = digest([method, {k: v for k, v in payload.items() if k != "button_key"}])
    return fingerprint, equivalent


class Core:
    def __init__(self, state: Path, *, adapter=TelegramAccount):
        self.state = state_directory(state)
        self.runtime_identity = runtime_identity()
        self.leases = []
        self.journal = None
        self.sessions = {}
        self.adapter = adapter
        self.session_files = {}
        self.session_leases = {}
        self.changing_accounts = set()
        self.mutations = {}
        self._resource_locks = WeakValueDictionary()
        self.scope_activity = Counter()
        self.unfinalized = {}
        self.accepting = True
        self._close_lock = asyncio.Lock()
        self._artifact_lock = asyncio.Lock()
        self._closed = False
        try:
            self.leases.append(FileLease(self.state / "core.lock", create=True))
            config = load_config(self.state / "config.json")
            self.accounts = load_accounts(self.state, config)
            self.backend_hooks = load_backend_hooks(self.state, config)
            for alias, account in self.accounts.items():
                lease = FileLease(account.session)
                self.leases.append(lease)
                info = os.fstat(lease.fd)
                self.session_files[alias] = (info.st_dev, info.st_ino)
                self.session_leases[alias] = lease
            old_umask = os.umask(0o077)
            try:
                self.journal = Journal(self.state / "journal.sqlite3")
            finally:
                os.umask(old_umask)
            for alias, account in self.accounts.items():
                self.sessions[alias] = self.make_session_adapter(alias,account)
            self.observations = Observations(self)
            self.scenarios = ScenarioRunner(self)
            self.lifecycle = Lifecycle(self)
            self.bot_actor = BotActor(self.lifecycle)
            self.registry = TargetRegistry(self, config)
            self.authority = EffectiveAuthority(self)
        except BaseException:
            if self.journal is not None:
                self.journal.close()
            for lease in reversed(self.leases):
                lease.close()
            raise

    def make_session_adapter(self, alias, account):
        """Construct the same lazy native owner for startup and live add."""
        def current_owner():
            # A late callback from a disconnected/replaced adapter must
            # never bind or invalidate the new owner's historical scope.
            if self.accounts.get(alias) is not account:
                raise TelyxError("account_identity_changed")
        def invalidate(kind, alias=alias, account=account):
            current_owner()
            self.journal.invalidate(binding_scope(account.network, alias, kind))
        def bind(kind, remote_id, alias=alias, account=account, invalidate=invalidate):
            current_owner()
            self.check_session_file(alias)
            key = binding_scope(account.network, alias, kind)
            pin = binding_pin(account, kind)
            if pin is not None and pin != remote_id:
                invalidate(kind)
                raise TelyxError("user_identity_mismatch" if kind == "user" else
                                 "bot_identity_mismatch" if account.targets[kind[1]].kind == "bot" else "peer_identity_mismatch")
            # The existing journal projection remains unchanged for
            # old bot/group/channel bindings. Persist human/self kind
            # only when established by the exact configured peer.
            peer_kind = None if kind == "user" else account.targets[kind[1]].kind
            self.journal.bind_identity(key, remote_id,
                binding_config(account, kind, self.session_files[alias]),
                peer_kind=peer_kind if peer_kind in ("user", "self") else None)
        def observe(target, payload, alias=alias, account=account):
            current_owner()
            if target is None:
                self.guard_account(AccountScope(network=account.network,account=alias))
            else:
                self.guard_evidence(Scope(network=account.network, account=alias, target=target))
            self.journal.observe(encode([account.network, alias, target]), payload,account_only=target is None)
        def deleted(user_id, targets, message_ids, alias=alias, account=account):
            current_owner()
            verified = {}
            for target, bot_id in targets.items():
                req = Scope(network=account.network, account=alias, target=target)
                scope = encode([account.network, alias, target])
                try:
                    self.guard_evidence(req)
                    identity = self.journal.recorded_identity(scope, verified=True)
                except TelyxError:
                    continue
                if identity["user_id"] == user_id and identity_peer(identity) == bot_id:
                    verified[target] = bot_id
            self.journal.observe_deletions(account.network, alias, user_id, verified, message_ids)
        return self.adapter(account, bind, observe, deleted, invalidate)

    def status(self):
        from .models import AccountScope
        result = {}
        for name, account in self.accounts.items():
            scope = AccountScope(network=account.network, account=name)
            info = {"network": account.network,
                    "targets": [alias for alias in account.targets
                                if self.authority.visible(scope, alias)]}
            if account.ai_access is not None:
                info["ai_access"] = self.authority.description(scope)
            result[name] = info
        return {"ok": True, "accounts": result}

    def select_account(self, req):
        account = self.accounts.get(req.account)
        if account is None or account.network != req.network:
            raise TelyxError("account_network_mismatch")
        if req.account in self.changing_accounts:
            raise TelyxError("account_busy")
        self.check_session_file(req.account)
        return self.sessions[req.account]

    def select(self, req):
        session = self.select_account(req)
        if req.target not in self.accounts[req.account].targets:
            raise TelyxError("unknown_target")
        return session, encode([req.network, req.account, req.target])

    async def verify_identity(self, req, method):
        """Establish the selected identity under the authorized task contract.

        Internal observation prerequisites are not separately delegated
        public identity calls. Recheck the same task after provider I/O.
        """
        try:
            if not self.accepting:
                raise TelyxError("core_stopping",stage="shutdown")
            self.authority.check(req,method)
            if isinstance(req,Scope):
                session,_=self.select(req)
                target=self.accounts[req.account].targets[req.target]
                if target.provision_id and not target.bot_id:
                    raise TelyxError("target_provisioning_pending")
                result=await session.identity(req.target)
                self.guard_evidence(req)
            else:
                session=self.select_account(req)
                result=await session.account_identity()
                self.guard_account(req)
            self.authority.check(req,method)
            return {"ok":True,"result":result}
        except Exception as exc:
            return self.request_failure(exc,method,method)

    def check_session_file(self, alias):
        info = private_stat(self.accounts[alias].session)
        if (info.st_dev, info.st_ino) != self.session_files[alias]:
            raise TelyxError("identity_configuration_changed")

    def guard_account(self, req):
        account = self.accounts[req.account]
        self.check_session_file(req.account)
        row = self.journal.binding(binding_scope(req.network, req.account, "user"))
        if row is not None:
            remote_id, config_key, invalid = row
            if invalid or (account.user_id is not None and account.user_id != remote_id):
                raise TelyxError("identity_verification_required")
            if config_key is not None and config_key != binding_config(account, "user", self.session_files[req.account]):
                raise TelyxError("identity_configuration_changed")

    def hold_scope(self, key):
        self.scope_activity[key] += 1

    def release_scope(self, key):
        self.scope_activity[key] -= 1
        if self.scope_activity[key] <= 0:
            self.scope_activity.pop(key, None)

    def require_idle_target(self, key):
        # One reference belongs to the current registry request. Shielded
        # mutation/scenario owners hold their own reference until completion.
        if self.scope_activity[key] > 1:
            raise TelyxError("target_busy")

    def require_idle_accounts(self, aliases):
        # Includes ordinary requests, shielded mutations, webhook ingress
        # and every declared account/peer in an active scenario.
        if any(json.loads(key)[1] in aliases for key in self.scope_activity):
            raise TelyxError("account_busy")

    def guard_evidence(self, req):
        # This is a local association check, not a live identity assertion.
        # Legacy bindings have no config snapshot. Returned records explicitly
        # describe historical remote identities, never the current remote user.
        account = self.accounts[req.account]
        self.check_session_file(req.account)
        for kind in ("user", ("target", req.target)):
            row = self.journal.binding(binding_scope(req.network, req.account, kind))
            if row is None:
                continue
            remote_id, config_key, invalid = row
            pin = binding_pin(account, kind)
            if invalid or (pin is not None and pin != remote_id):
                raise TelyxError("identity_verification_required")
            if config_key is not None and config_key != binding_config(account, kind, self.session_files[req.account]):
                raise TelyxError("identity_configuration_changed")

    def artifact_namespace(self, req, scope):
        self.guard_evidence(req)
        account = self.accounts[req.account]
        physical_key=binding_config(account,"user",self.session_files[req.account])
        anchor=self.journal.session_artifact_key(binding_scope(req.network,req.account,"user"),physical_key)
        parts = [scope, anchor,
                 binding_config(account, ("target", req.target), self.session_files[req.account])]
        context = {k:getattr(req,k,None) for k in ("topic_id","thread_peer_id")
                   if getattr(req,k,None) is not None}
        if context:
            parts.append(context)
        return digest(parts)

    def artifacts(self,req,scope):
        return ArtifactStore(self.state,self.artifact_namespace(req,scope))

    def phonebook_session_key(self, req):
        # The owner/account/session association survives an exact backup
        # restore, but does not follow an unrelated adopted session.
        self.guard_account(req)
        account = self.accounts[req.account]
        scope = encode([req.network, req.account, None])
        identity = self.journal.recorded_identity(scope, verified=True, account_only=True)
        physical_key = binding_config(account, "user", self.session_files[req.account])
        anchor = self.journal.session_artifact_key(binding_scope(req.network, req.account, "user"), physical_key)
        return digest(["private_phonebook", scope, identity["user_id"], anchor])

    def phonebook_artifacts(self, req):
        return ArtifactStore(self.state, self.phonebook_session_key(req))

    def route_authorizer(self,req,method):
        def authorize(mid=None):
            self.guard_evidence(req)
            self.authority.check(req,method)
            for subject in (getattr(req,"thread_peer_id",None),mid):
                if subject is not None:
                    self.authority.check(req,method,marked_id=subject)
        return authorize

    async def artifact_scope(self,session,req,method):
        # An explicit local namespace remains usable for retained evidence
        # even when the provider or its topic is no longer available.
        # Never address a monoforum's unscoped namespace: when omitted,
        # resolve the ordinary participant's own native thread.
        kind=self.accounts[req.account].targets[req.target].kind
        if kind=="monoforum" and req.thread_peer_id is None:
            context=await session.attachment_context(req,self.route_authorizer(req,method))
            return req.model_copy(update={"thread_peer_id":context[0].thread_peer_id})
        return req

    async def dispatch(self, method, payload, *, scenario_run_id=None, trusted_caller=None, scenario_step_stamp=None):
        # Only local transport code supplies trusted_caller, never an input
        # model. Nested scenario calls inherit the originating context.
        context = caller.set(trusted_caller) if trusted_caller is not None else None
        keys = set()
        if (method not in ("operator_account_remove","operator_account_replace_session","operator_session_logout") and isinstance(payload, dict)
                and all(isinstance(payload.get(k), str) for k in ("network", "account"))):
            target=payload.get("target")
            keys.add(encode([payload["network"],payload["account"],
                             target if isinstance(target,str) else None]))
            if method in ("bot_create","bot_rotate") and isinstance(payload.get("manager_target"),str):
                keys.add(encode([payload["network"],payload["account"],payload["manager_target"]]))
            if method in ("forward_messages","inline_query_read","inline_result_send","bot_start") and isinstance(payload.get("source_target"), str):
                keys.add(encode([payload["network"], payload["account"], payload["source_target"]]))
        if (method in ACCOUNT_FILE_MUTATIONS and isinstance(payload,dict)
                and all(isinstance(payload.get(k),str) for k in ("network","account"))):
            source=payload.get("artifact_source")
            if isinstance(source,dict) and isinstance(source.get("target"),str):
                keys.add(encode([payload["network"],payload["account"],source["target"]]))
        if (method=="invite_join_reference" and isinstance(payload,dict)
                and all(isinstance(payload.get(k),str) for k in ("network","source_account","source_target"))):
            keys.add(encode([payload["network"],payload["source_account"],payload["source_target"]]))
        if (method=="folder_invite_join_reference" and isinstance(payload,dict)
                and all(isinstance(payload.get(k),str) for k in ("network","source_account"))):
            keys.add(encode([payload["network"],payload["source_account"],None]))
        if any(json.loads(key)[1] in self.changing_accounts for key in keys):
            if context is not None:
                caller.reset(context)
            return {"ok":False,"error":{"kind":"account_busy","stage":"account_lifecycle"}}
        for key in keys:
            self.hold_scope(key)
        try:
            return await self._dispatch(method, payload, scenario_run_id=scenario_run_id, scenario_step_stamp=scenario_step_stamp)
        finally:
            for key in keys:
                self.release_scope(key)
            if context is not None:
                caller.reset(context)

    async def _dispatch(self, method, payload, *, scenario_run_id=None, scenario_step_stamp=None):
        model = None
        stage = "validation"
        fields = payload if isinstance(payload, dict) else {}
        correlation = fields.get("operation_id") or fields.get("run_id")
        try:
            if not self.accepting:
                raise TelyxError("core_stopping", stage="shutdown")
            if method == "status":
                return self.status()
            if method == "operator_account_add":
                if not is_operator():
                    raise TelyxError("operator_required")
                model = OperatorAccountAdd
                req = model.model_validate(payload)
                stage = "registry_account_add"
                try:
                    return self.registry.add_account(req)
                except OSError as exc:
                    return {"ok": False, "outcome": "local_effect_unknown",
                            "error": {"kind": "registry_commit_unconfirmed",
                                      **exception_details(exc)}}
            if method in ("operator_account_remove","operator_applications_reassign",
                          "operator_account_replace_session","operator_application_remove"):
                if not is_operator():
                    raise TelyxError("operator_required")
                model = {"operator_account_remove":OperatorAccountRemove,
                         "operator_applications_reassign":OperatorApplicationsReassign,
                         "operator_account_replace_session":OperatorSessionReplace,
                         "operator_application_remove":OperatorApplicationRemove}[method]
                req = model.model_validate(payload)
                stage = "registry_account_lifecycle"
                try:
                    async with self._close_lock:
                        if not self.accepting:
                            raise TelyxError("core_stopping")
                        if method=="operator_application_remove":
                            return self.registry.remove_application(req)
                        if method=="operator_account_remove":
                            return await self.registry.remove_account(req)
                        if method=="operator_account_replace_session":
                            return await self.registry.replace_session(req)
                        return await self.registry.reassign_applications(req)
                except OSError as exc:
                    return {"ok": False, "outcome": "local_effect_unknown",
                            "error": {"kind": "registry_commit_unconfirmed",
                                      **exception_details(exc)}}
            if method == "operator_session_logout":
                if not is_operator():
                    raise TelyxError("operator_required")
                model=OperatorSessionLogout
                req=model.model_validate(payload)
                stage="session_logout"
                return await self.logout_session(req)
            if method in PRIVATE_PHONEBOOK_METHODS:
                if not is_operator():
                    raise TelyxError("operator_required")
                model = PRIVATE_PHONEBOOK_METHODS[method].model
                req = model.model_validate(payload)
                session = self.select_account(req)
                scope = encode([req.network, req.account, None])
                stage = method
                if method in PRIVATE_PHONEBOOK_MUTATIONS:
                    return await self.mutate(method, req, session, scope)
                async with self._artifact_lock:
                    store = self.phonebook_artifacts(req)
                    if method == "operator_contacts_export_read":
                        result = await disk_io(read_export, store, req.artifact)
                    else:
                        result = await disk_io(store.delete, req.artifact)
                    self.guard_account(req)
                return {"ok": True, "result": result}
            if method == "operator_access_set":
                if not is_operator():
                    raise TelyxError("operator_required")
                model = AccountAccessChange
                req = model.model_validate(payload)
                stage = "registry_access"
                self.select_account(req)
                try:
                    return self.registry.set_access(req)
                except OSError as exc:
                    return {"ok": False, "outcome": "local_effect_unknown",
                            "error": {"kind": "registry_commit_unconfirmed",
                                      **exception_details(exc)}}
            if method == "scenario_run":
                model = ScenarioRunRequest
                req = model.model_validate(payload)
                stage = "scenario_run"
                return await self.scenarios.run(req.execution_plan(), result_view=req.result_view)
            if method=="scenario_matrix_run":
                model=ScenarioMatrixRequest
                req=model.model_validate(payload)
                stage="scenario_matrix"
                return await self.scenarios.matrix(req, result_view=req.result_view)
            if method == "scenario_status":
                model = ScenarioStatusRequest
                req = model.model_validate(payload)
                stage = "scenario_status"
                return self.scenarios.status(req.run_id, result_view=req.result_view)
            if method=="scenario_cancel":
                model=ScenarioStatus
                req=model.model_validate(payload)
                stage="scenario_cancel"
                return self.scenarios.cancel(req.run_id)
            if method == "scenario_list":
                model = ScenarioList
                req = model.model_validate(payload)
                stage = "scenario_list"
                return self.scenarios.list_runs(req)
            model = REQUESTS.get(method)
            if model is None:
                raise TelyxError("unknown_method")
            req = model.model_validate(payload)
            stage = "scope_selection"
            if method == "capabilities":
                target = None
                if req.scope is not None:
                    self.authority.check(req.scope, "capabilities")
                    self.select(req.scope)
                    target = self.accounts[req.scope.account].targets[req.scope.target]
                result = describe_methods(req, self.runtime_identity,
                    token_reference=target.token_file is not None if target else None,
                    target_kind=target.kind if target else None)
                result["replay"] = self.journal.replay_policy()
                if req.scope is not None:
                    result["effective_authority"] = self.authority.description(req.scope)
                    for action in result["actions"]:
                        action["configured_authority"] = self.authority.permits(req.scope, action["method"])
                return {"ok": True, "result": result}
            self.authority.check(req, method)
            for field in ("thread_peer_id","source_thread_peer_id","send_as_id"):
                mid=getattr(req,field,None)
                if mid is not None:
                    self.authority.check(req,method,marked_id=mid)
            if method in ("forward_messages","inline_query_read","inline_result_send","bot_start"):
                self.authority.check(req, method, target=req.source_target or req.target)
            if method=="bot_share_peers":
                for mid in req.peer_ids:
                    self.authority.check(req,method,marked_id=mid)
            if method in ("participant_read","community_participant_chats") or method in PARTICIPANT_MUTATIONS:
                self.authority.check(req,method,marked_id=req.participant_id)
            if method in ("community_link_set","community_request_decide"):
                self.authority.check(req,method,marked_id=req.marked_id)
            if method.startswith("invite_admin_") and getattr(req,"admin_id",None) is not None:
                self.authority.check(req,method,marked_id=req.admin_id)
            if method == "account_identity":
                return await self.verify_identity(req,method)
            if method in ("account_checkpoint","account_wait_event","account_events",
                          "account_event_search","account_diagnostics","account_observation_recover"):
                if method=="account_checkpoint":
                    return await self.observations.checkpoint(req)
                if method=="account_wait_event":
                    return await self.observations.wait(AccountScope(network=req.network,account=req.account),req)
                if method=="account_event_search":
                    return await self.observations.search(req)
                if method=="account_diagnostics":
                    return {"ok":True,"result":self.observations.diagnostics(req)}
                if method=="account_observation_recover":
                    return await self.observations.recover(req,method)
                return {"ok":True,"result":await self.observations.page(req,method)}
            if method in ("account_owned_bots_list", "account_profile", "contacts_list", "folder_list", "community_list", "invite_inspect", "peer_history",
                          "folder_invites_list","folder_invite_link","folder_invite_inspect",
                          "folder_updates_read","folder_leave_suggestions","block_list","block_read",
                          "account_operation", "account_operation_list") or method in ACCOUNT_MUTATIONS or method in SETTINGS_READS:
                session = self.select_account(req)
                stage = method
                scope = encode([req.network, req.account, None])
                if method in ACCOUNT_MUTATIONS:
                    return await self.mutate(method, req, session, scope, scenario_run_id=scenario_run_id)
                if method == "account_operation":
                    result = self.operation_result(req, scope, access_method=method)
                    if result is None:
                        self.journal.require_new_id(req.operation_id)
                        raise TelyxError("unknown_operation")
                    return result
                if method == "account_operation_list":
                    self.guard_account(req)
                    def visible(intent, response):
                        try:
                            self.authority.check_related_evidence(req, method, intent.get("action"),
                                                                  response.get("result"), intent,response.get("progress"))
                            return True
                        except TelyxError:
                            return False
                    return {"ok":True,"result":self.journal.list_operations(
                        scope, req, None, visible_record=visible,
                        excluded_actions=() if is_operator() else PRIVATE_DURABLE_OPERATIONS)}
                if method=="folder_list":
                    result=await session.folder_list()
                    visible_folders(result,lambda mid:self.authority.check(req,method,marked_id=mid))
                elif method in ("folder_invites_list","folder_invite_link","folder_invite_inspect",
                                 "folder_updates_read","folder_leave_suggestions"):
                    def authorize_related(mid):
                        self.guard_account(req)
                        self.authority.check(req,method,marked_id=mid)
                    # Account context is verified by the adapter before
                    # related-identity checks are used to project results.
                    result=await session.folder_shared_read(method,req,authorize_related)
                    if "peers" in result:
                        visible=self.authority.filter_rows(req,method,result["peers"],"marked_id")
                        if len(visible)!=len(result["peers"]):
                            result["peer_selection_partial"]=True
                        result["peers"]=visible
                    if method=="folder_invites_list":
                        for invite in result["invites"]:
                            visible=self.authority.filter_rows(req,method,
                                [{"marked_id":mid} for mid in invite["peer_ids"]],"marked_id")
                            if len(visible)!=len(invite["peer_ids"]):
                                invite["peer_selection_partial"]=True
                            invite["peer_ids"]=[row["marked_id"] for row in visible]
                elif method in ("block_list","block_read"):
                    if method=="block_read":
                        self.authority.check(req,method,marked_id=req.marked_id)
                    result=await session.blocklist_read(method,req)
                    if method=="block_list":
                        visible=self.authority.filter_rows(req,method,result["peers"],"marked_id")
                        if len(visible)!=len(result["peers"]):
                            result["peer_selection_partial"]=True
                        result["peers"]=visible
                elif method in SETTINGS_READS:
                    if method=="contact_requirements_read":
                        for mid in req.peer_ids:
                            self.authority.check(req,method,marked_id=mid)
                    if method=="business_peer_read":
                        self.authority.check(req,method,marked_id=req.peer_id)
                    if method=="account_profile_music_source":
                        from .native_profile import source_ids
                        for mid in source_ids(req.source):
                            self.authority.check(req,method,marked_id=mid)
                    if method=="contact_note_read":
                        self.authority.check(req,method,marked_id=req.marked_id)
                    if method.startswith("saved_") and getattr(req,"saved_peer_id",None) is not None:
                        self.authority.check(req,method,marked_id=req.saved_peer_id)
                    result=await session.account_setting(method,req)
                    if method=="account_authorizations_list" and req.kind=="web":
                        visible=self.authority.filter_rows(req,method,result["authorizations"],"marked_id")
                        if len(visible)!=len(result["authorizations"]):
                            result["peer_selection_partial"]=True
                        result["authorizations"]=visible
                    if method in ("account_stars_transactions","account_stars_subscriptions","account_star_gifts_inventory","account_autosave_read","account_notification_exceptions"):
                        result=self.authority.project_account_rows(req,method,result)
                    if method=="account_privacy_read":
                        for rule in result["rules"]:
                            if "peer_ids" in rule:
                                visible=self.authority.filter_rows(req,method,
                                    [{"marked_id":mid} for mid in rule["peer_ids"]],"marked_id")
                                if len(visible)!=len(rule["peer_ids"]):
                                    result["peer_selection_partial"]=True
                                rule["peer_ids"]=[row["marked_id"] for row in visible]
                    if method in ("business_profile_read","business_connected_bots_list","account_extended_profile_read"):
                        result=self.authority.project_business(req,method,result)
                    if method in ("close_friends_read","account_personal_channels_list","top_peers_read","saved_dialogs_list","contacts_ids_read","contacts_statuses_read"):
                        visible=self.authority.filter_rows(req,method,result["peers"],"marked_id")
                        if len(visible)!=len(result["peers"]):
                            result["peer_selection_partial"]=True
                        result["peers"]=visible
                elif method == "account_profile":
                    result = await session.account_profile()
                elif method == "account_owned_bots_list":
                    result=await session.account_owned_bots_list()
                    visible=self.authority.filter_rows(req,method,result["peers"],"marked_id")
                    if len(visible)!=len(result["peers"]):
                        result["peer_selection_partial"]=True
                    result["peers"]=visible
                elif method == "community_list":
                    result=await session.community_list()
                    visible=self.authority.filter_rows(req,method,result["peers"],"marked_id")
                    if len(visible)!=len(result["peers"]):
                        result["peer_selection_partial"]=True
                    result["peers"]=visible
                elif method == "contacts_list":
                    result = await session.contacts_list()
                    visible = []
                    for peer in result["peers"]:
                        try:
                            self.authority.check(req, method, marked_id=peer["marked_id"])
                        except TelyxError as exc:
                            if exc.details["kind"] != "authority_peer_denied":
                                raise
                        else:
                            visible.append(peer)
                    result["peers"] = visible
                elif method == "invite_inspect":
                    result = asdict(await session.inspect_invite(req.invite_hash))
                else:
                    self.authority.check(req, method, marked_id=req.marked_id)
                    result = await session.read_peer_history(req.marked_id, req.limit, req.before_id)
                    rows=result["messages"]
                    result["messages"]=[row for row in rows if self.authority.event_visible(req,method,row)]
                    if len(rows)!=len(result["messages"]):
                        result["peer_selection_partial"]=True
                self.guard_account(req)
                self.authority.check(req, method)
                self.authority.check_related_evidence(req, method, method, result)
                return {"ok":True,"result":result}
            if method == "peer_discover":
                session = self.select_account(req)
                stage = "peer_discover"
                peers = []
                complete = True
                cursor_found = req.after is None
                if req.after is not None:
                    self.authority.check(req, method, marked_id=req.after)
                query = req.query.casefold() if req.query else None
                try:
                    async for identity in session.iter_peer_identities(folder=req.folder):
                        try:
                            self.authority.check(req, method, marked_id=identity.marked_id)
                        except TelyxError as exc:
                            if exc.details["kind"] != "authority_peer_denied":
                                raise
                            continue
                        if not cursor_found:
                            if identity.marked_id == req.after:
                                cursor_found = True
                            continue
                        if query is not None:
                            values = (str(identity.marked_id), identity.kind,
                                      getattr(identity, "label", None),
                                      getattr(identity, "username", None))
                            if not any(query in value.casefold() for value in values if value):
                                continue
                        if req.limit is not None and len(peers) >= req.limit:
                            complete = False
                            break
                        peers.append(asdict(identity))
                except TelyxError as exc:
                    if exc.details["kind"] != "native_dialog_pagination_incomplete":
                        raise
                    # Preserve verified partial results without disclosing a
                    # failed, potentially out-of-grant provider peer reference.
                    self.guard_account(req)
                    self.authority.check(req, method)
                    for peer in peers:
                        self.authority.check(req, method, marked_id=peer["marked_id"])
                    complete = False
                    return {"ok": True, "result": {"peers": peers, "complete": complete,
                        "reason": exc.details["reason"], "basis": "native_dialogs_partial"}}
                self.guard_account(req)
                self.authority.check(req, method)
                for peer in peers:
                    self.authority.check(req, method, marked_id=peer["marked_id"])
                if not cursor_found:
                    return {"ok": True, "result": {"peers": [], "complete": False,
                        "reason": "cursor_unavailable", "basis": "native_dialogs_partial"}}
                return {"ok": True, "result": {"peers": peers, "complete": complete,
                    "next_after": peers[-1]["marked_id"] if not complete and peers else None,
                    "basis": "native_dialogs"}}
            if method in ("peer_resolve", "peer_associate"):
                session = self.select_account(req)
                if req.marked_id is not None:
                    self.authority.check(req, method, marked_id=req.marked_id)
                stage = method
                resolved = await session.resolve_native_peer(marked_id=req.marked_id, username=getattr(req, "username", None))
                identity = resolved.identity
                self.authority.check(req, method, marked_id=identity.marked_id)
                self.guard_account(req)
                if method == "peer_resolve":
                    return {"ok": True, "result": {**asdict(identity), "username": resolved.primary_username}}
                if not self.accepting:
                    raise TelyxError("core_stopping")
                try:
                    return self.registry.associate(req, resolved)
                except (OSError, sqlite3.Error) as exc:
                    return {"ok": False, "outcome": "local_effect_unknown",
                            "error": {"kind": "registry_commit_unconfirmed",
                                      **exception_details(exc)}}
            if method in REGISTRY_METHODS:
                session = self.select_account(req)
                if method == "target_list":
                    return self.registry.list(req)
                scope = encode([req.network, req.account, req.target])
                if method == "target_reconcile":
                    self.select(req)
                    return await self.registry.reconcile(req, session, scope)
                return await self.registry.change(method, req, session, scope)
            if method == "operation":
                self.select_account(req)
                scope = encode([req.network, req.account, req.target])
                record = self.registry.prior(req, scope)
                if record is not None:
                    return self.registry.local_result(req, scope, record)
                record = self.registry.removed_creation(req, scope)
                if record is not None:
                    return record
            session, scope = self.select(req)
            stage = method
            target = self.accounts[req.account].targets[req.target]
            if target.provision_id and not target.bot_id and method not in (
                    "bot_create", "operation", "operation_list", "diagnostics"):
                raise TelyxError("target_provisioning_pending")
            if (method == "bot_inspect" or method in LIFECYCLE_MUTATIONS or method in BOT_ACTOR_METHODS) and target.kind != "bot":
                raise TelyxError("bot_target_required")
            if method == "observation_recover":
                return await self.observations.recover(req,method)
            if method == "checkpoint":
                return await self.observations.checkpoint(req)
            if method == "wait_event":
                return await self.observations.wait(Scope(network=req.network, account=req.account,
                                                           target=req.target), req)
            if method == "diagnostics":
                return {"ok": True, "result": self.observations.diagnostics(req)}
            if method == "identity":
                return await self.verify_identity(req,method)
            if method in ("chat_statistics_read", "message_statistics_read"):
                authorize = self.route_authorizer(req, method)
                result = await session.native_statistics_read(req, authorize)
                authorize()
                for key, rows in result.get("leaders", {}).items():
                    visible = self.authority.filter_rows(req, method, rows, "participant_id")
                    if len(visible) != len(rows):
                        result["peer_selection_partial"] = True
                        result["complete"] = False
                        result["status"] = "partial"
                    result["leaders"][key] = visible
                self.authority.check_related_evidence(req, method, method, result)
                return {"ok": True, "result": result}
            if method == "chat_admin_log_list":
                authorize = self.route_authorizer(req, method)
                for mid in req.admin_ids or []:
                    authorize(mid)
                result = await session.chat_admin_log_list(req, authorize)
                authorize()
                visible = []
                for row in result["events"]:
                    try:
                        for mid in row["related_peer_ids"]:
                            authorize(mid)
                    except TelyxError as exc:
                        if exc.details["kind"] != "authority_peer_denied":
                            raise
                    else:
                        visible.append(row)
                if len(visible) != len(result["events"]):
                    result["peer_selection_partial"] = True
                result["events"] = visible
                self.authority.check_related_evidence(req, method, method, result)
                return {"ok": True, "result": result}
            if method in ("invite_admin_list","invite_admin_link","invite_admin_owners","invite_admin_importers"):
                result=await session.invite_admin_read(method,req)
                self.guard_evidence(req)
                self.authority.check(req,method)
                if method=="invite_admin_owners":
                    result["administrators"]=self.authority.filter_rows(req,method,result["administrators"],"admin_id")
                elif method=="invite_admin_importers":
                    result["participants"]=self.authority.filter_rows(req,method,result["participants"],"participant_id")
                    for row in result["participants"]:
                        if row.get("approved_by") is not None:
                            try:
                                self.authority.check(req,method,marked_id=row["approved_by"])
                            except TelyxError as exc:
                                if exc.details["kind"]!="authority_peer_denied":
                                    raise
                                row.pop("approved_by")
                                row["approver_outside_grant"]=True
                self.authority.check_related_evidence(req,method,method,result)
                return {"ok":True,"result":result}
            if method in ("monoforum_list","monoforum_read","monoforum_history"):
                if method!="monoforum_list":
                    self.authority.check(req,method,marked_id=req.thread_peer_id)
                result=await session.monoforum_read(method,req)
                self.guard_evidence(req)
                self.authority.check(req,method)
                if method=="monoforum_list":
                    visible=self.authority.filter_rows(req,method,result["peers"],"marked_id")
                    if len(visible)!=len(result["peers"]):
                        result["peer_selection_partial"]=True
                    result["peers"]=visible
                self.authority.check_related_evidence(req,method,method,result)
                return {"ok":True,"result":result}
            if method in ("community_inspect","community_link_requests","community_participant_chats"):
                def authorize_related(mid):
                    self.guard_evidence(req)
                    self.authority.check(req,method)
                    self.authority.check(req,method,marked_id=mid)
                result=await session.community_read(method,req,authorize_related)
                self.guard_evidence(req)
                self.authority.check(req,method)
                visible=self.authority.filter_rows(req,method,result["peers"],"marked_id")
                if len(visible)!=len(result["peers"]):
                    result["peer_selection_partial"]=True
                result["peers"]=visible
                for row in visible:
                    if row.get("requested_by") is not None:
                        try:
                            authorize_related(row["requested_by"])
                        except TelyxError as exc:
                            if exc.details["kind"]!="authority_peer_denied":
                                raise
                            row.pop("requested_by")
                            row["requester_outside_grant"]=True
                self.authority.check_related_evidence(req,method,method,result)
                return {"ok":True,"result":result}
            if method in ("chat_inspect","chat_links","chat_direct_messages_read","topic_read","topic_list","dialog_read",
                          "dialog_peer_settings_read","dialog_appearance_read","chat_profile_appearance_read","chat_usernames_read","chat_username_check","chat_photo_read","chat_photo_history"):
                result=await getattr(session,method)(req)
                self.guard_evidence(req)
                self.authority.check(req,method)
                if method=="chat_links":
                    visible=self.authority.filter_rows(req,method,result["peers"],"marked_id")
                    if len(visible)!=len(result["peers"]):
                        result["peer_selection_partial"]=True
                    result["peers"]=visible
                return {"ok":True,"result":result}
            if method in ("participant_read","participant_list","participant_request_list"):
                result = await getattr(session,method)(req)
                self.guard_evidence(req)
                self.authority.check(req,method)
                if method in ("participant_list","participant_request_list"):
                    result["participants"]=self.authority.filter_rows(req,method,result["participants"],"participant_id")
                self.authority.check_related_evidence(req,method,method,result)
                return {"ok":True,"result":result}
            if method == "membership_read":
                result = await session.read_registered_membership(req.target)
                self.route_authorizer(req,method)()
                return {"ok": True, "result": asdict(result)}
            if method=="inline_query_read":
                source=Scope(network=req.network,account=req.account,target=req.source_target)
                _,source_key=self.select(source)
                destination_authorize=self.route_authorizer(req,method)
                def authorize_inline(mid=None):
                    destination_authorize(mid)
                    self.guard_evidence(source)
                    self.authority.check(source,method)
                result=await session.inline_query_read(req,authorize_inline)
                authorize_inline()
                result["source_identity"]=self.journal.recorded_identity(source_key,verified=True)
                self.authority.check_related_evidence(req,method,method,result)
                self.journal.observe(scope,result)
                return {"ok":True,"result":redact_json(result)}
            if method == "story_download_artifact":
                await session.identity(req.target)
                authorize=self.route_authorizer(req,method)
                authorize()
                store=self.artifacts(req,scope)
                with store.capture() as stream:
                    result=await session.download_story_artifact(req,authorize,artifact_stream=stream)
                    authorize()
                    self.authority.check_related_evidence(req,method,method,result)
                    ref=ArtifactRef(sha256=result["content_sha256"],size=result["content_size"])
                    async with self._artifact_lock:
                        authorize()
                        self.authority.check_related_evidence(req,method,method,result)
                        await disk_io(store.publish,stream,ref)
                    authorize()
                return {"ok":True,"result":{**result,"artifact":ref.model_dump()}}
            if method in INTERACTION_READS:
                result=await (session.interaction_read(method,req,authorize=self.route_authorizer(req,method))
                              if method in STORY_READS or method in ("suggested_post_read","message_read_receipts","message_translate","invoice_form_read","paid_message_revenue_read") else session.interaction_read(method,req))
                self.guard_evidence(req)
                self.authority.check(req,method)
                if method=="message_read_receipts" and "participants" in result:
                    visible=self.authority.filter_rows(req,method,result["participants"],"participant_id")
                    if len(visible)!=len(result["participants"]):
                        result["peer_selection_partial"]=True
                        result["complete"]=False
                    result["participants"]=visible
                if method=="chat_send_as_read":
                    visible=self.authority.filter_rows(req,method,result["peers"],"marked_id")
                    if len(visible)!=len(result["peers"]):
                        result["peer_selection_partial"]=True
                    result["peers"]=visible
                    default=result.get("stored_default_send_as_id")
                    if default is not None:
                        try:
                            self.authority.check(req,method,marked_id=default)
                        except TelyxError as exc:
                            if exc.details["kind"]!="authority_peer_denied":
                                raise
                            result.pop("stored_default_send_as_id")
                            result["default_outside_grant"]=True
                self.authority.check_related_evidence(req,method,method,result)
                if method=="message_search":
                    self.journal.remember_history(scope,result["messages"])
                return {"ok":True,"result":result}
            if method == "history":
                messages = (await session.history_monoforum_thread(req) if req.thread_peer_id is not None
                            else await session.history_forum_topic(req) if req.topic_id is not None
                            else await session.history(req.target,req.limit,req.before_id))
                self.route_authorizer(req,method)()
                messages=[row for row in messages if self.authority.event_visible(req,method,row)]
                self.journal.remember_history(scope, messages)
                return {"ok": True, "result": messages}
            if method == "download_media":
                if req.topic_id is not None or req.thread_peer_id is not None or target.kind=="monoforum":
                    authorize=self.route_authorizer(req,method)
                    context=await session.attachment_context(req,authorize)
                    result=await session.download_context_media(req,req.include_content,context,authorize)
                    context[0].authorize(authorize)
                else:
                    result = await session.download_media(req.target, req.message_id, req.include_content,
                        **({"live_photo_component":req.live_photo_component} if req.live_photo_component is not None else {}))
                self.route_authorizer(req,method)()
                self.authority.check_related_evidence(req,method,method,result)
                # Record only the verified message association, never file bytes.
                self.journal.remember_history(scope, [result])
                return {"ok": True, "result": result}
            if method.startswith("artifact_"):
                artifact_req=await self.artifact_scope(session,req,method)
                authorize=self.route_authorizer(artifact_req,method)
                async with self._artifact_lock:
                    authorize()
                    store = self.artifacts(artifact_req, scope)
                    if method == "artifact_list":
                        result = await disk_io(store.list, req.after, req.limit, req.modified_before)
                    elif method == "artifact_info":
                        result = await disk_io(store.info, req.artifact)
                    elif method == "artifact_put":
                        result = await disk_io(store.put, req.artifact, req.offset, req.chunk)
                    elif method == "artifact_read":
                        chunk = await disk_io(store.read, req.artifact, req.offset, req.length)
                        result = {"artifact": req.artifact.model_dump(), "offset": req.offset,
                                  "content_base64": base64.b64encode(chunk).decode("ascii"),
                                  "chunk_sha256": hashlib.sha256(chunk).hexdigest(),
                                  "next_offset": req.offset + len(chunk),
                                  "eof": req.offset + len(chunk) == req.artifact.size}
                    else:
                        result = await disk_io(store.delete, req.artifact)
                    authorize()
                return {"ok": True, "result": result}
            if method == "download_artifact":
                authorize=self.route_authorizer(req,method)
                context=None
                artifact_req=req
                if req.topic_id is not None or req.thread_peer_id is not None or target.kind=="monoforum":
                    context=await session.attachment_context(req,authorize)
                    artifact_req=req.model_copy(update=context[0].fields())
                authorize=self.route_authorizer(artifact_req,method)
                store = self.artifacts(artifact_req, scope)
                with store.capture() as stream:
                    if context is None:
                        result=await session.download_media(req.target,req.message_id,False,artifact_stream=stream,
                            **({"live_photo_component":req.live_photo_component} if req.live_photo_component is not None else {}))
                    else:
                        result=await session.download_context_media(req,False,context,authorize,artifact_stream=stream)
                    authorize()
                    self.authority.check_related_evidence(req,method,method,result)
                    ref = ArtifactRef(sha256=result["content_sha256"], size=result["content_size"])
                    async with self._artifact_lock:
                        authorize()
                        await disk_io(store.publish, stream, ref)
                    authorize()
                self.journal.remember_history(scope, [result])
                return {"ok": True, "result": {**result, "artifact": ref.model_dump()}}
            if method == "operation_list":
                self.guard_evidence(req)
                def visible_record(intent,response):
                    try:
                        self.authority.check_related_evidence(req,method,intent["action"],
                            response.get("result"),intent,response.get("progress"))
                        return True
                    except TelyxError:
                        return False
                return {"ok": True, "result": self.journal.list_operations(
                    scope, req, username_key(target.username) if target.kind == "bot" else None,
                    visible_record=visible_record)}
            if method == "event_search":
                return await self.observations.search(req)
            if method == "events":
                return {"ok": True, "result": await self.observations.page(req,method)}
            if method == "operation":
                result = self.operation_result(req, scope)
                if result is None:
                    self.journal.require_new_id(req.operation_id)
                    raise TelyxError("unknown_operation")
                return result
            if method in BOT_ACTOR_METHODS-BOT_ACTOR_MUTATIONS:
                return {"ok":True,"result":await self.bot_actor.read(method,req,session,stamp=scenario_step_stamp)}
            if method == "bot_inspect":
                result=await self.lifecycle.inspect(req, session)
                self.route_authorizer(req,method)()
                return {"ok": True, "result": result}
            if method in MUTATIONS:
                stage = "operation_prepare_or_replay"
                return await self.mutate(method, req, session, scope, scenario_run_id=scenario_run_id)
            raise TelyxError("unknown_method")
        except ValidationError as exc:
            return {"ok": False, "error": {"kind": "invalid_request", "stage": stage,
                    "issues": validation_issues(exc, model) if model is not None else []}}
        except Exception as exc:
            return self.request_failure(exc,stage,method,correlation)

    @staticmethod
    def request_failure(exc, stage, method, correlation=None):
        if isinstance(exc,TelyxError):
            error={"stage":stage,**exc.details}
            log=any(key in error for key in ("error_type","provider_code","provider_error","cleanup_error"))
        elif isinstance(exc,sqlite3.Error):
            error={"kind":"journal_unavailable","stage":stage,**exception_details(exc)}
            log=True
        else:
            error=provider_error(exc,story_effect=method.startswith("story_"))
            error.update(kind="request_unavailable",stage=stage)
            log=True
        if log:
            failure_log("request_failed",error,method=method if method in REQUESTS else None,
                        correlation=correlation)
        return {"ok":False,"error":error}

    @staticmethod
    def _terminal(record, response):
        return {**record, **response}

    def _finalize(self, op_id, record, response):
        try:
            response = self.journal.finish(op_id, response)
            return self._terminal(record, response)
        except Exception as exc:
            # Never repeat a remote effect to repair a local write failure.
            unknown = {"ok": False, "operation_id": op_id, "outcome": "outcome_unknown",
                       "error": {"kind": "journal_write_failed", "stage": "journal_finalize",
                                 **exception_details(exc)}}
            intent=record.get("intent") or {}
            # The private logout receipt proves an effect that no longer
            # has an authenticated connection for readback. Retain its
            # sanitized result in the existing volatile recovery record;
            # still report unknown until the journal confirms durability.
            if (intent.get("action")=="operator_session_logout"
                    and response.get("outcome")=="confirmed"
                    and is_logout_acknowledgement(response.get("result"),intent.get("authorization_ref"))):
                self.unfinalized[op_id]={**unknown,"logout_receipt":response["result"]}
            else:
                self.unfinalized[op_id] = unknown
            failure_log("operation_finalize_failed", unknown["error"], correlation=op_id)
            return self._terminal(record, unknown)

    async def logout_session(self,req):
        """Own-session effect under the private operator and exact journal."""
        scope=encode([req.network,req.account,None])
        method="operator_session_logout"
        fingerprint,_=operation_fingerprints(method,req)
        # Exact private replay is historical evidence, not a claim that the
        # retired session remains authorized. It also works after removal.
        existing=self.journal.lookup(req.operation_id,scope,fingerprint)
        if existing is not None:
            return self.settle_logout_record(req.operation_id,existing)
        async with self._close_lock:
            if not self.accepting:
                raise TelyxError("core_stopping")
            existing=self.journal.lookup(req.operation_id,scope,fingerprint)
            if existing is not None:
                return self.settle_logout_record(req.operation_id,existing)
            self.journal.require_new_id(req.operation_id)
            session=self.select_account(req)
            alias=req.account
            self.require_idle_accounts({alias})
            self.changing_accounts.add(alias)
            started=False
            try:
                def guard():
                    self.registry.assert_current()
                    if self.sessions.get(alias) is not session:
                        raise TelyxError("account_identity_changed")
                    self.guard_account(req)
                invoke,intent=await session.prepare_session_logout(req,guard,
                    lambda value:self.journal.progress(req.operation_id,value))
                guard()
                if not self.accepting:
                    raise TelyxError("core_stopping")
                created,record=self.journal.begin(req.operation_id,scope,fingerprint,
                                                 intent,account_only=True)
                if not created:
                    return self.settle_logout_record(req.operation_id,record)
                self.hold_scope(scope)
                task=asyncio.create_task(self._run_mutation(req.operation_id,record,invoke,method))
                self.mutations[req.operation_id]=task
                started=True
                def done(_):
                    self.mutations.pop(req.operation_id,None)
                    self.release_scope(scope)
                    self.changing_accounts.discard(alias)
                task.add_done_callback(done)
            finally:
                if not started:
                    self.changing_accounts.discard(alias)
        # Do not hold the shutdown lock while waiting for the shielded
        # effect. Core.close drains mutations; scope ownership remains
        # held until completion even if the transport caller disconnects.
        return await asyncio.shield(task)

    def settle_logout_record(self,op_id,record):
        # Reconcile only an exact native ack from this private operation,
        # retained durably or in this process's unfinalized receipt.
        # A submitted intent, disconnect, invalid session or
        # missing authorization is not itself proof of logout.
        task=self.mutations.get(op_id)
        if task is not None and not task.done():
            return record
        if record["outcome"]=="confirmed" and op_id not in self.unfinalized:
            return record
        progress=record.get("progress") or {}
        intent=record.get("intent") or {}
        ref=intent.get("authorization_ref")
        committed=record.get("result") if record["outcome"]=="confirmed" else None
        volatile=self.unfinalized.get(op_id,{}).get("logout_receipt")
        committed_ack=is_logout_acknowledgement(committed,ref)
        volatile_ack=is_logout_acknowledgement(volatile,ref)
        durable_ack=(progress.get("stage")=="native_logout_acknowledged"
                     and progress.get("authorization_ref")==ref)
        if (intent.get("action")=="operator_session_logout" and isinstance(ref,str)
                and record["outcome"] in ("pending","outcome_unknown","confirmed")
                and (durable_ack or committed_ack or volatile_ack)):
            # The retired connection may no longer exist; never infer its
            # cleanup state from the current/replacement session. Preserve a
            # complete committed result when available, otherwise only ack.
            result=committed if committed_ack else volatile if volatile_ack else None
            if result is None:
                result=logout_acknowledgement_result(ref)
                result["recovered_from"]="durable_native_ack"
                result["local_cleanup_requires_inspection"]=True
            original={k:v for k,v in record.items() if k not in ("error","result")}
            response={"ok":True,"operation_id":op_id,"outcome":"confirmed","result":result}
            settled=self._finalize(op_id,original,response)
            if settled["ok"]:
                self.unfinalized.pop(op_id,None)
            return settled
        return self.settle_operation_record(op_id,record)

    def operation_result(self, req, scope, fingerprint=None, *, equivalent_fingerprint=None, access_method="operation"):
        op_id = req.operation_id
        record = self.journal.lookup(op_id, scope, fingerprint,
                                     equivalent_fingerprint=equivalent_fingerprint)
        if record is None:
            return None
        intent = record.get("intent") or {}
        if intent.get("action")=="operator_session_logout":
            if not is_operator() or isinstance(req,Scope):
                raise TelyxError("operator_required")
            # Logout can invalidate the very binding normally used by
            # account_operation. The private historical record is exact.
            return self.settle_logout_record(op_id,record)
        if not isinstance(req, Scope):
            self.guard_account(req)
            if self.journal.recorded_identity(scope, verified=True, account_only=True) != record.get("identity"):
                raise TelyxError("identity_configuration_changed")
            self.authority.check_related_evidence(req, access_method, intent.get("action"),
                                                  record.get("result"), intent,record.get("progress"))
            return self.settle_operation_record(op_id, record)
        self.guard_evidence(req)
        if intent.get("manager_bot_id") is not None or intent.get("action") in PARTICIPANT_MUTATIONS | CHAT_MUTATIONS | INTERACTION_MUTATIONS | BOT_ACTOR_MUTATIONS | {"click","forward_messages"} or has_related_route_evidence(intent,record.get("result"),record.get("progress")):
            self.authority.check_related_evidence(req,access_method,intent["action"],
                                                  record.get("result"),intent,record.get("progress"))
        if intent.get("action") in LIFECYCLE_MUTATIONS:
            target = self.accounts[req.account].targets[req.target]
            if target.kind != "bot" or intent["username"] != username_key(target.username):
                raise TelyxError("identity_configuration_changed")
        return self.settle_operation_record(op_id, record)

    def settle_operation_record(self, op_id, record):
        # Authorization/scope must be verified by the caller. Reuse terminal
        # journal recovery when a credential intent is explicitly reattached.
        if op_id in self.unfinalized:
            unknown = self.unfinalized[op_id]
            try:
                unknown = self.journal.finish(op_id, unknown)
            except Exception:
                pass
            else:
                self.unfinalized.pop(op_id, None)
            # A write may have committed before raising. Do not keep a stale
            # confirmed result when the authoritative local outcome is unknown.
            record.pop("result", None)
            return self._terminal(record, unknown)
        task = self.mutations.get(op_id)
        if record["outcome"] == "pending" and (task is None or task.done()):
            unknown = {"ok": False, "operation_id": op_id, "outcome": "outcome_unknown",
                       "error": {"kind": "interrupted_operation"}}
            return self._finalize(op_id, record, unknown)
        return record

    async def mutate(self, method, req, session, scope, *, scenario_run_id=None):
        fingerprint, equivalent = operation_fingerprints(method, req)
        # Do not reconcile a journal-only replay under an incompatible current
        # configuration; new requests may verify a relocated/renamed identity.
        existing = self.operation_result(req, scope, fingerprint, equivalent_fingerprint=equivalent, access_method=method)
        if existing is not None:
            return existing
        # Only the internal runner of a retained, unfinished scenario can
        # reserve deterministic step IDs from a retired generation.
        if scenario_run_id is None:
            self.journal.require_new_id(req.operation_id)
        else:
            row = self.scenarios.store.run(scenario_run_id)
            if row is None or row[2] != "running":
                raise TelyxError("scenario_not_active")
        source_scope = None
        source_key = None
        account_only = method in ACCOUNT_MUTATIONS | PRIVATE_PHONEBOOK_MUTATIONS
        guard = self.guard_account if account_only else self.guard_evidence
        source_method=method
        source_session=None
        refresh_botfather = None
        # These paths publish their native submission intent immediately
        # before the first effect. State-dependent preparation may fail
        # after reservation, but before any native write was attempted.
        submission_stage, preparation_kind = None, None
        if method in APPEARANCE_MUTATIONS | DIALOG_APPEARANCE_MUTATIONS:
            submission_stage, preparation_kind = APPEARANCE_SUBMISSION_STAGE, "appearance_preparation"
        elif method == "bot_actor_updates_ack":
            submission_stage, preparation_kind = ACK_SUBMISSION_STAGE, "bot_actor_queue_preparation"
        elif method == "bot_configure":
            submission_stage, preparation_kind = CONFIGURATION_SUBMISSION_STAGE, "bot_configuration_preparation"
        elif method == "message_transcribe":
            submission_stage, preparation_kind = TRANSCRIPTION_SUBMISSION_STAGE, "transcription_preparation"
        elif method in COMMERCE_MUTATIONS:
            submission_stage, preparation_kind = COMMERCE_SUBMISSION_STAGE, "bot_actor_commerce_preparation"
        elif method in INTERACTIVE_MUTATIONS:
            submission_stage, preparation_kind = INTERACTIVE_SUBMISSION_STAGE, "bot_actor_interactive_preparation"
        elif method in STORY_MUTATIONS:
            submission_stage, preparation_kind = STORY_SUBMISSION_STAGE, "story_preparation"
        elif method == "message_moderate_delete":
            submission_stage, preparation_kind = MODERATION_SUBMISSION_STAGE, "moderation_delete_preparation"
        elif method == "participant_admin_set":
            submission_stage, preparation_kind = ADMIN_SUBMISSION_STAGE, "participant_admin_preparation"
        submitted = False

        def operation_progress(value):
            nonlocal submitted
            self.journal.progress(req.operation_id, value)
            stage = value.get("stage") if isinstance(value, dict) else value
            if submission_stage is not None and stage == submission_stage:
                submitted = True
        if method in ("bot_create","bot_rotate") and req.manager_target is not None:
            source_scope=Scope(network=req.network,account=req.account,target=req.manager_target)
            _,source_key=self.select(source_scope)
            self.authority.check(source_scope,method)
        if method in ("forward_messages","inline_result_send","bot_start"):
            source_scope = Scope(network=req.network, account=req.account, target=req.source_target or req.target)
            _, source_key = self.select(source_scope)
        elif method=="invite_join_reference":
            source_scope=InviteAdminReference(network=req.network,account=req.source_account,
                target=req.source_target,invite_ref=req.invite_ref,admin_id=req.admin_id)
            source_method="invite_admin_link"
            self.authority.check(source_scope,source_method)
            if req.admin_id is not None:
                self.authority.check(source_scope,source_method,marked_id=req.admin_id)
            source_session,source_key=self.select(source_scope)
        elif method=="folder_invite_join_reference":
            source_scope=FolderInviteReference(network=req.network,account=req.source_account,
                folder_id=req.source_folder_id,invite_ref=req.invite_ref)
            source_method="folder_invite_link"
            self.authority.check(source_scope,source_method)
            source_session=self.select_account(source_scope)
            source_key=encode([req.network,req.source_account,None])
        try:
            if method in ACCOUNT_FILE_MUTATIONS and req.artifact is not None:
                source_scope=ScopedArtifact(network=req.network,account=req.account,artifact=req.artifact,
                                           **req.artifact_source.model_dump())
                source_session,source_key=self.select(source_scope)
                self.route_authorizer(source_scope,method)()
                source_scope=await self.artifact_scope(source_session,source_scope,method)
                self.route_authorizer(source_scope,method)()
                selected=self.artifacts(source_scope,source_key)
                if source_scope.topic_id is not None and selected.info(req.artifact)["status"]=="missing":
                    source_scope=source_scope.model_copy(update={"topic_id":None})
                    selected=self.artifacts(source_scope,source_key)
                req.attach_store(selected)
                source_namespace=self.artifact_namespace(source_scope,source_key)
            if method in PEER_FILE_MUTATIONS:
                if method=="chat_photo_upload" and self.accounts[req.account].targets[req.target].kind=="monoforum":
                    raise TelyxError("chat_management_semantics_unavailable",peer_kind="monoforum")
                items=req.files if method=="send_album" else [req]
                if any(item.artifact is not None for item in items):
                    artifact_req=await self.artifact_scope(session,req,method)
                    self.route_authorizer(artifact_req,method)()
                    store=self.artifacts(artifact_req,scope)
                    for item in items:
                        selected=store
                        # Existing whole-forum staging is a legitimate source
                        # for sends into any of its topics. Never search a
                        # different topic or an unscoped monoforum namespace.
                        if (item.artifact is not None and getattr(artifact_req,"topic_id",None) is not None
                                and store.info(item.artifact)["status"]=="missing"):
                            selected=self.artifacts(artifact_req.model_copy(update={"topic_id":None}),scope)
                        item.attach_store(selected)
            if account_only:
                def check_account_authority(marked_id):
                    guard(req)
                    if method in ("invite_join","invite_join_reference","chat_create"):
                        self.authority.check_peer_result(req, method, marked_id)
                    else:
                        self.authority.check(req, method, marked_id=marked_id)
                    if method in ACCOUNT_FILE_MUTATIONS and source_scope is not None:
                        self.select(source_scope)
                        self.route_authorizer(source_scope,method)()
                        if self.artifact_namespace(source_scope,source_key)!=source_namespace:
                            raise TelyxError("identity_configuration_changed")
                    if method=="invite_join_reference":
                        self.select(source_scope)
                        self.guard_evidence(source_scope)
                        self.authority.check(source_scope,source_method)
                        if req.admin_id is not None:
                            self.authority.check(source_scope,source_method,marked_id=req.admin_id)
                        if self.journal.recorded_identity(source_key,verified=True)!=source_identity:
                            raise TelyxError("identity_configuration_changed")
                    elif method=="folder_invite_join_reference":
                        self.select_account(source_scope)
                        self.guard_account(source_scope)
                        self.authority.check(source_scope,source_method)
                        for mid in source_peer_ids:
                            self.authority.check(source_scope,source_method,marked_id=mid)
                        if self.journal.recorded_identity(source_key,verified=True,account_only=True)!=source_identity:
                            raise TelyxError("identity_configuration_changed")
                if method=="invite_join_reference":
                    link=await source_session.invite_admin_read(source_method,source_scope)
                    self.guard_evidence(source_scope)
                    source_identity=self.journal.recorded_identity(source_key,verified=True)
                    marked_id=identity_peer(source_identity)
                    check_account_authority(marked_id)
                    invite_hash=normalize_invite(link["link"])
                    if (link.get("invite_ref")!=req.invite_ref
                            or hashlib.sha256(invite_hash.encode()).hexdigest()!=req.invite_ref):
                        raise TelyxError("exported_invite_identity_unconfirmed")
                    invoke,intent=await session.prepare_invite_join(invite_hash,check_account_authority,
                                                                  expected_peer=marked_id)
                    intent.update(action=method,source_account=req.source_account,
                                  source_target=req.source_target,source_identity=source_identity,
                                  admin_id=req.admin_id)
                elif method=="folder_invite_join_reference":
                    def authorize_source(mid):
                        self.guard_account(source_scope)
                        self.authority.check(source_scope,source_method,marked_id=mid)
                    link=await source_session.folder_shared_read(source_method,source_scope,authorize_source)
                    self.guard_account(source_scope)
                    source_identity=self.journal.recorded_identity(source_key,verified=True,account_only=True)
                    source_peer_ids=link["peer_ids"]
                    slug=normalize_folder_invite(link["link"])
                    if (link.get("folder_id")!=req.source_folder_id or link.get("invite_ref")!=req.invite_ref
                            or hashlib.sha256(slug.encode()).hexdigest()!=req.invite_ref):
                        raise TelyxError("shared_folder_invite_identity_mismatch")
                    if not set(req.peer_ids)<=set(source_peer_ids):
                        raise TelyxError("shared_folder_peer_not_in_invite")
                    resolved=FolderInviteJoin(network=req.network,account=req.account,
                        operation_id=req.operation_id,invite_slug=slug,peer_ids=req.peer_ids)
                    invoke,intent=await session.prepare_account("folder_invite_join",resolved,
                        check_account_authority,progress=lambda value:self.journal.progress(req.operation_id,value))
                    intent.update(action=method,source_account=req.source_account,
                                  source_folder_id=req.source_folder_id,source_identity=source_identity,
                                  source_peer_ids=source_peer_ids)
                elif method in PRIVATE_PHONEBOOK_MUTATIONS:
                    async def publish(ref, content):
                        async with self._artifact_lock:
                            check_account_authority(None)
                            store = self.phonebook_artifacts(req)
                            await disk_io(store.put, ref, 0, content)
                            check_account_authority(None)

                    def previous():
                        parent = AccountOperation(network=req.network, account=req.account,
                                                  operation_id=req.export_operation_id)
                        result = self.operation_result(parent, scope, access_method=method)
                        if result is None:
                            raise TelyxError("unknown_operation")
                        return result

                    invoke, intent = await session.prepare_phonebook(method, req, check_account_authority,
                        progress=lambda value:self.journal.progress(req.operation_id,value),
                        publish=publish, previous=previous,
                        session_key=lambda:self.phonebook_session_key(req),
                        parent_progress=lambda value:self.journal.progress(req.export_operation_id,value,reconciliation=True))
                else:
                    invoke, intent = await session.prepare_account(method, req, check_account_authority,
                        progress=operation_progress)
                    if method in ACCOUNT_FILE_MUTATIONS:
                        intent.update(media_intent(req))
                        if source_scope is not None:
                            intent.update(artifact_source=source_scope.model_dump(
                                exclude={"network","account","artifact"},exclude_none=True),
                                source_namespace=source_namespace)
            elif method in INTERACTION_MUTATIONS:
                def authorize_interaction(marked_id=None):
                    guard(req)
                    self.authority.check(req,method)
                    for mid in (getattr(req,"thread_peer_id",None),getattr(req,"send_as_id",None),marked_id):
                        if mid is not None:
                            self.authority.check(req,method,marked_id=mid)
                intent=operation_intent(method,req)
                if method in STORY_MUTATIONS:
                    for mid in intent["affected_peer_ids"]:
                        authorize_interaction(mid)
                progress=operation_progress
                if method=="bot_start":
                    self.authority.check(source_scope,method)
                    def authorize_start(mid=None):
                        authorize_interaction(mid)
                        self.guard_evidence(source_scope)
                        self.authority.check(source_scope,method)
                    invoke,fields=await session.prepare_bot_start(req,authorize_start,progress=progress)
                    intent.update(fields,source_identity=self.journal.recorded_identity(source_key,verified=True))
                elif method=="bot_share_peers":
                    invoke,fields=await session.prepare_bot_share(req,authorize_interaction,progress=progress)
                    intent.update(fields)
                elif method=="inline_result_send":
                    observation=self.journal.inline_query(scope,req.query_ref)
                    if observation is None:
                        raise TelyxError("inline_query_not_observed")
                    self.authority.check_related_evidence(req,method,"inline_query_read",observation)
                    intent.update({k:observation[k] for k in (
                        "source_target","source_identity","source_marked_id","destination_marked_id")})
                    intent.update(query_ref=req.query_ref,result_ref=req.result_ref)
                    def authorize_inline(mid=None):
                        authorize_interaction(mid)
                        self.guard_evidence(source_scope)
                        self.authority.check(source_scope,method)
                    invoke=await session.prepare_inline_result(req,observation,authorize_inline,progress=progress)
                else:
                    invoke=await session.prepare_interaction(method,req,authorize_interaction,progress=progress)
            elif method in CHAT_MUTATIONS:
                def authorize_chat(marked_id=None):
                    guard(req)
                    self.authority.check(req,method)
                    if marked_id is not None:
                        self.authority.check(req,method,marked_id=marked_id)
                    if getattr(req,"admin_id",None) is not None:
                        self.authority.check(req,method,marked_id=req.admin_id)
                    if method=="community_create":
                        self.authority.check_peer_result(req,method,None)
                if method.startswith(("chat_","community_","monoforum_")):
                    if method=="community_create":
                        authorize_chat()
                    if method.startswith("monoforum_"):
                        authorize_chat(req.thread_peer_id)
                    if method=="community_participant_ban_set":
                        authorize_chat(req.participant_id)
                    if method=="chat_discussion_set" and req.group_id is not None:
                        authorize_chat(req.group_id)
                    invoke = await session.prepare_chat_management(method,req,authorize_chat,
                        progress=lambda value:self.journal.progress(req.operation_id,value))
                elif method.startswith("dialog_"):
                    invoke = await session.prepare_dialog(method,req,authorize_chat,
                        progress=operation_progress)
                elif method.startswith("topic_"):
                    invoke = await session.prepare_topic(method,req,authorize_chat,
                        progress=lambda value:self.journal.progress(req.operation_id,value))
                else:
                    invoke = await session.prepare_invite_admin(method,req,authorize_chat,
                        progress=lambda value:self.journal.progress(req.operation_id,value))
                intent = operation_intent(method,req)
            elif method in PARTICIPANT_MUTATIONS:
                def check_subject_authority():
                    guard(req)
                    self.authority.check(req,method)
                    self.authority.check(req,method,marked_id=req.participant_id)
                invoke = await session.prepare_participant(method, req, check_subject_authority,
                    progress=operation_progress)
                intent = operation_intent(method, req)
            elif method=="click":
                authorize_click=self.route_authorizer(req,method)
                progress_click=lambda value:self.journal.progress(req.operation_id,value)
                invoke,fields=await session.prepare_context_click(req,authorize_click,progress=progress_click)
                intent={**operation_intent(method,req),**fields}
                async def refresh_botfather():
                    action,current=await session.prepare_context_click(req,authorize_click,progress=progress_click)
                    if current!=fields:
                        raise TelyxError("button_identity_changed")
                    return action
            elif method in ("send","send_payload","send_media","send_album","edit_message","delete_message") and (
                    any(getattr(req,k,None) is not None for k in ("topic_id","thread_peer_id","send_as_id",
                        "reply_quote","message_effect_id","silent","protect_content","link_preview_options"))
                    or self.accounts[req.account].targets[req.target].kind=="monoforum"):
                def authorize_topic_send(mid=None):
                    guard(req)
                    self.authority.check(req,method)
                    if mid is not None:
                        self.authority.check(req,method,marked_id=mid)
                if method in ("edit_message","delete_message"):
                    await session.identity(req.target)
                    guard(req)
                    req._recorded_send=self.journal.has_confirmed_send(scope,req.message_id)
                    prepare=session.prepare_context_edit_delete
                else:
                    prepare=session.prepare_topic_send
                invoke=await prepare(method,req,authorize_topic_send,
                    progress=lambda value:self.journal.progress(req.operation_id,value))
                intent=operation_intent(method,req)
            elif method=="forward_messages" and (any(getattr(req,k,None) is not None
                    for k in ("thread_peer_id","source_thread_peer_id","send_as_id"))
                    or any(self.accounts[req.account].targets[t].kind=="monoforum"
                           for t in (req.target,req.source_target))):
                def authorize_forward(mid=None):
                    guard(req)
                    self.guard_evidence(source_scope)
                    self.authority.check(req,method)
                    self.authority.check(source_scope,method)
                    if mid is not None:
                        self.authority.check(req,method,marked_id=mid)
                invoke=await session.prepare_context_forward(req,authorize_forward,
                    progress=lambda value:self.journal.progress(req.operation_id,value))
                intent=operation_intent(method,req)
                self.guard_evidence(source_scope)
                intent["source_identity"]=self.journal.recorded_identity(source_key,verified=True)
            elif method in BOT_ACTOR_MUTATIONS:
                invoke,intent=await self.bot_actor.prepare(method,req,session,progress=operation_progress)
            elif method in LIFECYCLE_MUTATIONS:
                invoke, intent = await self.lifecycle.prepare(method, req, session, progress=operation_progress)
            else:
                target = self.accounts[req.account].targets[req.target]
                if method in ("edit_message","delete_message") and target.kind != "bot":
                    await session.identity(req.target)
                    self.guard_evidence(req)
                    req._recorded_send = self.journal.has_confirmed_send(scope,req.message_id)
                invoke = await session.prepare(method, req, authorize=self.route_authorizer(req,method))
                intent = operation_intent(method, req)
                if source_scope is not None:
                    self.guard_evidence(source_scope)
                    intent["source_identity"] = self.journal.recorded_identity(source_key, verified=True)
                async def refresh_botfather():
                    return await session.prepare(method, req, authorize=self.route_authorizer(req,method))
        except Exception:
            # A concurrent identical request may have completed while this
            # preflight was awaiting the provider. Prefer its durable outcome.
            existing = self.operation_result(req, scope, fingerprint, equivalent_fingerprint=equivalent, access_method=method)
            if existing is not None:
                return existing
            raise
        if not self.accepting:
            raise TelyxError("core_stopping")
        def authorize_effect():
            # Use the same current grant/association at reservation and at
            # the actual task boundary, including after a resource-lock wait.
            # Already dispatched effects retain their existing recovery path.
            self.authority.check(req, method)
            for field in ("thread_peer_id","source_thread_peer_id","send_as_id"):
                mid=getattr(req,field,None)
                if mid is not None:
                    self.authority.check(req,method,marked_id=mid)
            if source_scope is not None:
                self.authority.check(source_scope, source_method)
            guard(req)
            if account_only:
                check_account_authority(intent.get("marked_id"))
                for mid in intent.get("affected_peer_ids",[]):
                    check_account_authority(mid)
            elif method in INTERACTION_MUTATIONS:
                authorize_interaction()
                if method in STORY_MUTATIONS:
                    for mid in intent["affected_peer_ids"]:
                        authorize_interaction(mid)
            elif method in CHAT_MUTATIONS:
                authorize_chat()
                if method in PARTICIPANT_MUTATIONS:
                    authorize_chat(req.participant_id)
            elif method in PARTICIPANT_MUTATIONS:
                check_subject_authority()
        authorize_effect()
        created, record = self.journal.begin(req.operation_id, scope, fingerprint,
                                             intent, account_only=account_only or method == "bot_create",
                                             equivalent_fingerprint=equivalent)
        if not created:
            return self.operation_result(req, scope, fingerprint, equivalent_fingerprint=equivalent, access_method=method)
        # Every user-message effect into the resolved BotFather chat shares
        # the lifecycle's actor/network lock, regardless of delivery route.
        # Lifecycle effects acquire it themselves; Bot API actor methods use
        # a different provider actor. Do not serialize unrelated chats.
        if method in MESSAGE_MUTATIONS and not account_only:
            target = self.accounts[req.account].targets[req.target]
            resolved = getattr(session, "targets", {}).get(req.target)
            if target.kind == "bot" and "botfather" in (
                    username_key(target.username), username_key(getattr(resolved, "username", None))):
                account_lock = self.lifecycle.account_lock(req, session)
                async def botfather_effect(invoke=invoke):
                    async with account_lock:
                        authorize_effect()
                        action = await refresh_botfather() if refresh_botfather is not None else invoke
                        authorize_effect()
                        return await action()
                invoke = botfather_effect
        if account_only or method in MEMBERSHIP_MUTATIONS or method in INTERACTION_MUTATIONS:
            # Different session aliases may represent the same provider actor.
            # Serialize related account/peer transitions by verified native identity.
            identity = self.journal.recorded_identity(scope, verified=True, account_only=account_only)
            resource = (intent.get("marked_id") or ("invite", intent["invite_sha256"])
                        if method in ("invite_join","invite_join_reference") else
                        "contacts" if method in PRIVATE_PHONEBOOK_MUTATIONS or method in ("contact_add","contact_remove","close_friends_set","contact_note_set") else
                        ("blocklist",req.kind) if method=="block_set" else
                        "chat_create" if method=="chat_create" else
                        "folders" if method.startswith("folder_") else
                        "profile" if account_only else
                        "chat_discussion" if method=="chat_discussion_set" else
                        "community_relationships" if (method.startswith("community_") or
                            (method in PARTICIPANT_MUTATIONS and self.accounts[req.account].targets[req.target].kind=="community")) else
                        ("participant",identity_peer(identity),req.participant_id) if method in PARTICIPANT_MUTATIONS
                        else identity_peer(identity))
            key = (req.network, identity["user_id"], resource)
            lock = self._resource_locks.setdefault(key, asyncio.Lock())
            async def serialized(invoke=invoke, lock=lock):
                async with lock:
                    authorize_effect()
                    return await invoke()
            invoke = serialized
        else:
            async def authorized(invoke=invoke):
                authorize_effect()
                return await invoke()
            invoke = authorized
        held = {scope} if source_key is None else {scope, source_key}
        for key in held:
            self.hold_scope(key)
        task = asyncio.create_task(self._run_mutation(req.operation_id, record, invoke, method,
            before_submission=(lambda: not submitted) if submission_stage is not None else None,
            preparation_kind=preparation_kind))
        self.mutations[req.operation_id] = task
        def done(_):
            self.mutations.pop(req.operation_id, None)
            for key in held:
                self.release_scope(key)
        task.add_done_callback(done)
        return await asyncio.shield(task)

    async def _run_mutation(self, op_id, record, invoke, method, *, before_submission=None,
                            preparation_kind=None):
        response = {"ok": False, "operation_id": op_id, "outcome": "outcome_unknown"}
        try:
            value = await invoke()
            response.update(ok=True, outcome="confirmed", result=value)
        except asyncio.CancelledError:
            response["error"] = {"kind": "interrupted_operation"}
            if before_submission is not None and before_submission():
                response.update(outcome="not_submitted",
                                error={"kind": preparation_kind + "_interrupted", "stage": "operation_prepare",
                                       "effect_dispatched": False})
            self._finalize(op_id, record, response)
            raise
        except (ConfigurationRejected,InviteNotAccepted) as exc:
            response.update(outcome="provider_rejected", error={"stage": "operation_effect", **exc.details})
        except TelyxError as exc:
            response["error"] = {"stage": "operation_effect", **exc.details}
        except Exception as exc:
            error = {"stage": "operation_effect", **provider_error(
                exc, membership_effect=method in MEMBERSHIP_MUTATIONS or method.startswith("folder_") or
                method in ("invite_join","invite_join_reference","chat_create"),
                profile_effect=method == "account_profile_update" or method.startswith("account_username_"),
                appearance_effect=method in APPEARANCE_MUTATIONS | DIALOG_APPEARANCE_MUTATIONS or method in ("account_profile_color_set","chat_profile_color_set","account_profile_tab_set","chat_profile_tab_set","account_profile_music_set"),
                contact_effect=method in ("contact_add","contact_remove","block_set","contact_note_set"),
                phonebook_effect=method in PRIVATE_PHONEBOOK_MUTATIONS,
                authorization_effect=method in ("account_authorization_set","account_authorization_revoke"),
                story_effect=method in STORY_MUTATIONS,
                interaction_effect=method in INTERACTION_MUTATIONS or method.startswith("quick_reply_") or method in ("account_default_reaction_set","saved_message_tags_set","saved_tag_title_set"))}
            # A rejected later BotFather/album group says nothing conclusive
            # about earlier accepted effects in the same logical operation.
            response.update(outcome="outcome_unknown" if method in LIFECYCLE_MUTATIONS or method == "send_album"
                            else error["kind"], error=error)
        if not response["ok"]:
            if before_submission is not None and before_submission():
                error = response["error"]
                if error["kind"] == "provider_rejected":
                    error["kind"] = "provider_read_rejected"
                elif error["kind"] == "outcome_unknown":
                    error["kind"] = preparation_kind + "_unavailable"
                error.update(stage="operation_prepare", effect_dispatched=False)
                response["outcome"] = "not_submitted"
            failure_log("operation_failed", response["error"], method=method, correlation=op_id)
        return self._finalize(op_id, record, response)

    def begin_shutdown(self):
        self.accepting = False
        self.observations.stop()

    async def close(self):
        self.begin_shutdown()
        # Closing can be retried in the same live process. Do not release
        # ownership or repeat completed shutdown work on concurrent callers.
        async with self._close_lock:
            if self._closed:
                return
            await self.scenarios.close()
            await self.observations.close()
            if self.mutations:
                # Cancellation of a close caller must not cancel an already
                # dispatched mutation. The next close can await the same task.
                await asyncio.gather(*(asyncio.shield(task) for task in list(self.mutations.values())),
                                     return_exceptions=True)
            results = await asyncio.gather(*(session.close() for session in self.sessions.values()),
                                           return_exceptions=True)
            # Best effort local reconciliation on shutdown; unresolved pending
            # records are conservatively recovered at the next startup.
            for op_id, unknown in list(self.unfinalized.items()):
                try:
                    # A durable private logout receipt may already exist
                    # even when its final write response failed. Do not
                    # overwrite that exact native acknowledgement at shutdown.
                    row=self.journal.db.execute(
                        "SELECT scope FROM operations WHERE id=? AND json_extract(intent,'$.action')='operator_session_logout'",
                        (op_id,)).fetchone()
                    if row is not None:
                        record=self.journal.lookup(op_id,row[0])
                        self.settle_logout_record(op_id,record)
                        continue
                    self.journal.finish(op_id, unknown)
                except Exception:
                    pass
                else:
                    self.unfinalized.pop(op_id, None)
            failures = {}
            for alias, result in zip(self.sessions, results):
                if isinstance(result, BaseException):
                    error = (result.details if isinstance(result, TelyxError) else
                             {"kind": "session_close_failed", **exception_details(result)})
                    failures[alias] = error
                    failure_log("session_close_failed", error, correlation=alias)
            for alias in list(self.registry.pending_probes):
                try:
                    await self.registry.finish_probe(alias)
                except Exception as exc:
                    error=(exc.details if isinstance(exc,TelyxError) else
                           {"kind":"session_close_failed",**exception_details(exc)})
                    failures[f"{alias}:replacement_probe"]=error
                    failure_log("session_close_failed",error,correlation=alias)
            if failures:
                # Keep ownership until native disconnect succeeds or actual
                # process termination releases it. Preserve each cause.
                raise TelyxError("session_close_failed", stage="core_shutdown",
                                 accounts=list(failures), failures=failures)
            self.journal.close()
            for lease in reversed(self.leases):
                lease.close()
            self._closed = True
