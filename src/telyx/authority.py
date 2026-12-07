# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Effective application authority; never infer a caller from request JSON.

The private operator transport is an OS-owner administrative surface. The
delegated transport is shared by CLI/Agent, REST, MCP and nested scenarios.
It is not a sandbox against arbitrary code running as the state owner.
"""
from contextvars import ContextVar

from .config import TelyxError
from .models import INTERACTION_ACTIONS, INTERACTION_MUTATIONS, CORE_METHODS, PARTICIPANT_MUTATIONS, CHAT_MUTATIONS, Scope, ArtifactList, ACCOUNT_FILE_MUTATIONS
from .models import PRIVATE_DURABLE_OPERATIONS
from .store import binding_scope
from .native_folders import PEER_LISTS

caller = ContextVar("telyx_caller", default="delegated")

_METADATA = frozenset({"status", "capabilities"})
_READ_WORKFLOWS = frozenset({"scenario_run", "scenario_status", "scenario_list", "backend_assert"})


def is_operator():
    return caller.get() == "operator"


def method_allowed(grant, method):
    if is_operator() or grant is None or grant.mode == "full_management":
        return True
    if method in _METADATA:
        return True
    if grant.mode == "read_only":
        spec = CORE_METHODS.get(method)
        return method in _READ_WORKFLOWS or (spec is not None and spec.effect == "read")
    return method in grant.methods


def has_related_route_evidence(*values):
    """Whether retained evidence contains an explicitly selected route peer."""
    return any(isinstance(value,dict) and any(
        key in value for key in ("thread_peer_id","source_thread_peer_id","send_as_id"))
        for value in values)


class EffectiveAuthority:
    def __init__(self, core):
        self.core = core

    def account(self, req):
        account = self.core.accounts.get(req.account)
        if account is None or account.network != req.network:
            raise TelyxError("account_network_mismatch")
        return account

    def known_peer(self, req, target):
        account = self.account(req)
        entry = account.targets.get(target)
        if entry is None:
            return None
        if entry.peer_id is not None:
            return entry.peer_id
        if entry.bot_id is not None:
            return entry.bot_id
        row = self.core.journal.binding(binding_scope(req.network, req.account, ("target", target)))
        if row is None or row[2]:
            return None
        # A historical username binding is not authority after a selector
        # change. Use the existing association guard before trusting it.
        from .models import Scope
        try:
            self.core.guard_evidence(Scope(network=req.network, account=req.account, target=target))
        except TelyxError:
            return None
        return row[0]

    def visible(self, req, target):
        grant = self.account(req).ai_access
        if is_operator() or grant is None or grant.mode != "custom_access" or grant.peer_ids is None:
            return True
        return self.known_peer(req, target) in grant.peer_ids

    def check(self, req, method, *, target=None, marked_id=None):
        account = self.account(req)
        if is_operator():
            return
        grant = account.ai_access
        if not method_allowed(grant, method):
            raise TelyxError("authority_method_denied", method=method)
        if grant is None:
            spec = CORE_METHODS.get(method)
            entry = account.targets.get(target if target is not None else getattr(req, "target", None))
            pending_bot = entry is not None and entry.provision_id and not entry.bot_id
            if (spec is not None and spec.account_wide) or (
                    pending_bot and method in ("bot_create", "target_reconcile")):
                raise TelyxError("account_management_grant_required", method=method)
            return
        if grant.mode != "custom_access" or grant.peer_ids is None:
            return
        selected = target if target is not None else getattr(req, "target", None)
        if marked_id is None and selected is not None:
            marked_id = self.known_peer(req, selected)
            if marked_id is None:
                raise TelyxError("authority_peer_unverified")
        if marked_id is not None and marked_id not in grant.peer_ids:
            raise TelyxError("authority_peer_denied")

    def check_peer_result(self, req, method, marked_id):
        # An invite preview can omit the actual peer. An explicitly
        # peer-restricted grant cannot establish authority over that peer.
        grant = self.account(req).ai_access
        self.check(req, method, marked_id=marked_id)
        if (marked_id is None and not is_operator() and grant is not None
                and grant.mode == "custom_access" and grant.peer_ids is not None):
            raise TelyxError("authority_peer_unverified")

    def project_business(self,req,method,result):
        # Keep the visible account-level fields while applying the same
        # custom-peer selection to explicit linked/recipient identities.
        def filter_recipients(row):
            recipients=row.get("recipients")
            if not isinstance(recipients,dict):
                return
            for key in ("recipient_peer_ids","excluded_peer_ids"):
                if key in recipients:
                    selected=[{"marked_id":mid} for mid in recipients[key]]
                    visible=self.filter_rows(req,method,selected,"marked_id")
                    if len(selected)!=len(visible):
                        recipients["peer_selection_partial"]=True
                    recipients[key]=[item["marked_id"] for item in visible]
        if method=="business_connected_bots_list":
            visible=self.filter_rows(req,method,result["peers"],"marked_id")
            if len(visible)!=len(result["peers"]):
                result["peer_selection_partial"]=True
            result["peers"]=visible
            for row in visible:
                filter_recipients(row)
        elif method=="business_profile_read":
            for name in ("greeting","away"):
                if isinstance(result.get(name),dict):
                    filter_recipients(result[name])
        elif method=="account_extended_profile_read":
            mid=result.get("personal_channel_id")
            if mid is not None:
                try:
                    self.check(req,method,marked_id=mid)
                except TelyxError as exc:
                    if exc.details["kind"]!="authority_peer_denied":
                        raise
                    result.pop("personal_channel_id",None)
                    result.pop("personal_channel_message_id",None)
                    result["personal_channel_outside_grant"]=True
        return result

    def project_account_rows(self,req,method,result):
        key={"account_stars_transactions":"transactions","account_stars_subscriptions":"subscriptions",
             "account_star_gifts_inventory":"gifts","account_autosave_read":"exceptions","account_notification_exceptions":"exceptions"}[method]
        rows=result[key]
        visible=[]
        for row in rows:
            try:
                for field in ("marked_id","affiliate_marked_id"):
                    if field in row:
                        self.check(req,method,marked_id=row[field])
            except TelyxError as exc:
                if exc.details["kind"]!="authority_peer_denied":
                    raise
            else:
                visible.append(row)
        if len(visible)!=len(rows):
            result["peer_selection_partial"]=True
        result[key]=visible
        return result

    def check_related_evidence(self, req, method, action, result, intent=None, progress=None):
        if action in PRIVATE_DURABLE_OPERATIONS and not is_operator():
            raise TelyxError("operator_required")
        spec = CORE_METHODS.get(action)
        if spec is not None and spec.account_wide and self.account(req).ai_access is None:
            self.check(req, action)
        result = result if isinstance(result, dict) else {}
        intent = intent or {}
        progress = progress if isinstance(progress,dict) else {}
        if action in ("invite_inspect", "invite_join","invite_join_reference"):
            peer = result.get("peer") or {}
            selected = peer.get("marked_id", intent.get("marked_id"))
            self.check_peer_result(req, method, selected)
        if action in ACCOUNT_FILE_MUTATIONS and intent.get("artifact_source") is not None:
            source=ArtifactList(network=req.network,account=req.account,**intent["artifact_source"])
            self.core.route_authorizer(source,method)()
            _,key=self.core.select(source)
            if self.core.artifact_namespace(source,key)!=intent["source_namespace"]:
                raise TelyxError("identity_configuration_changed")
        if action == "forward_messages" and intent:
            source = Scope(network=req.network, account=req.account, target=intent["source_target"])
            self.check(source, method)
            _, key = self.core.select(source)
            self.core.guard_evidence(source)
            if self.core.journal.recorded_identity(key, verified=True) != intent.get("source_identity"):
                raise TelyxError("identity_configuration_changed")
        if action in ("inline_query_read","inline_result_send","bot_start"):
            evidence=intent if "source_identity" in intent else result
            # A failed read/preflight has no source observation to reveal.
            if evidence.get("source_identity") is not None:
                source=Scope(network=req.network,account=req.account,target=evidence["source_target"])
                self.check(source,method)
                _,key=self.core.select(source)
                self.core.guard_evidence(source)
                if self.core.journal.recorded_identity(key,verified=True)!=evidence["source_identity"]:
                    raise TelyxError("identity_configuration_changed")
                for field in ("source_marked_id","destination_marked_id"):
                    self.check(req,method,marked_id=evidence[field])
        if action=="invite_join_reference":
            source=Scope(network=req.network,account=intent["source_account"],
                         target=intent["source_target"])
            source_method="invite_admin_link" if method=="invite_join_reference" else method
            self.check(source,source_method)
            if intent.get("admin_id") is not None:
                self.check(source,source_method,marked_id=intent["admin_id"])
            _,key=self.core.select(source)
            self.core.guard_evidence(source)
            if self.core.journal.recorded_identity(key,verified=True)!=intent["source_identity"]:
                raise TelyxError("identity_configuration_changed")
        if action=="folder_invite_join_reference":
            from .models import AccountScope
            source=AccountScope(network=req.network,account=intent["source_account"])
            source_method="folder_invite_link" if method=="folder_invite_join_reference" else method
            self.check(source,source_method)
            for mid in intent["source_peer_ids"]:
                self.check(source,source_method,marked_id=mid)
            self.core.select_account(source)
            self.core.guard_account(source)
            from .store import encode
            key=encode([source.network,source.account,None])
            if self.core.journal.recorded_identity(key,verified=True,account_only=True)!=intent["source_identity"]:
                raise TelyxError("identity_configuration_changed")
        if action=="invoice_form_read" and result.get("merchant_bot_id") is not None:
            self.check(req,method,marked_id=result["merchant_bot_id"])
        if action in ("chat_statistics_read", "message_statistics_read"):
            self.check(req, action)
            for rows in result.get("leaders", {}).values():
                for row in rows:
                    self.check(req, method, marked_id=row["participant_id"])
        if action == "chat_admin_log_list":
            # Retained scenario data is not a new authority grant. Recheck
            # the actual method as well as every projected related identity.
            self.check(req, action)
            for mid in result.get("selected_admin_ids", []):
                self.check(req, method, marked_id=mid)
            for row in result.get("events", []):
                for mid in row["related_peer_ids"]:
                    self.check(req, method, marked_id=mid)
        if action and action.startswith("invite_admin_"):
            selected=result.get("selected_admin_id",intent.get("admin_id"))
            if selected is not None:
                self.check(req,method,marked_id=selected)
        if action in ("contact_requirements_read","account_paid_reaction_privacy_read","top_peer_reset","contact_note_read","contact_note_set","chat_discussion_set","account_privacy_set","close_friends_set", "account_authorization_set","account_authorization_revoke","business_greeting_set","business_away_set",
                      "account_personal_channel_set","business_connection_set","business_peer_set") or (action and action.startswith(("folder_","community_","saved_","account_profile_music_"))):
            for identifier in (set(intent.get("affected_peer_ids",[]))|set(result.get("affected_peer_ids",[]))|
                               set((progress or {}).get("affected_peer_ids",[]))):
                self.check(req,method,marked_id=identifier)
        if action and action.startswith("story_"):
            for mid in set(intent.get("affected_peer_ids",[]))|set(result.get("affected_peer_ids",[]))|set(progress.get("affected_peer_ids",[])):
                self.check(req,method,marked_id=mid)
        if action in ("bot_actor_updates_capture","bot_actor_updates_peek"):
            from .bot_actor import update_related_peers
            for row in result.get("updates",[]):
                related=update_related_peers(row)
                if not related:
                    self.check_peer_result(req,method,None)
                for mid in related:
                    self.check(req,method,marked_id=mid)
        if action in ("bot_actor_inline_edit","bot_actor_inline_widget_edit","bot_actor_shared_widget_edit") or (
                action=="bot_actor_widget_edit" and intent.get("shared_public_data_effect_possible")):
            self.check_peer_result(req,method,None)
        if action and action.startswith("bot_actor_") and intent.get("direct_messages_topic_id") is not None:
            self.check_peer_result(req,method,intent.get("direct_topic_thread_peer_id"))
        if action=="bot_actor_stars_transactions":
            from .bot_commerce import transaction_peer_unverified
            for row in result.get("transactions",[]):
                if transaction_peer_unverified(row):
                    self.check_peer_result(req,method,None)
        if action and action.startswith(("bot_actor_","managed_bot_access_")):
            for mid in set(intent.get("affected_peer_ids",[]))|set(result.get("affected_peer_ids",[]))|set((progress or {}).get("affected_peer_ids",[])):
                self.check(req,method,marked_id=mid)
        if action in ("bot_create","bot_rotate") and intent.get("manager_bot_id") is not None:
            self.check(req,method,marked_id=intent["manager_bot_id"])
        if action=="business_peer_read":
            for mid in (result.get("peer_id"),result.get("bot_id")):
                if mid is not None:
                    self.check(req,method,marked_id=mid)
        if action=="account_authorizations_list" and result.get("kind")=="web":
            for row in result.get("authorizations",[]):
                self.check(req,method,marked_id=row["marked_id"])
        if action in ("account_stars_transactions","account_stars_subscriptions","account_star_gifts_inventory","account_autosave_read","account_notification_exceptions"):
            key={"account_stars_transactions":"transactions","account_stars_subscriptions":"subscriptions",
                 "account_star_gifts_inventory":"gifts","account_autosave_read":"exceptions","account_notification_exceptions":"exceptions"}[action]
            for row in result.get(key,[]):
                for field in ("marked_id","affiliate_marked_id"):
                    if field in row:
                        self.check(req,method,marked_id=row[field])
        if action=="paid_message_revenue_read":
            for mid in result.get("affected_peer_ids",[]):
                self.check(req,method,marked_id=mid)
        if action=="account_autosave_set":
            for mid in intent.get("affected_peer_ids",[]):
                self.check(req,method,marked_id=mid)
        if action in ("account_privacy_read","account_privacy_set"):
            for rule in result.get("rules",[]):
                for identifier in rule.get("peer_ids",[]):
                    self.check(req,method,marked_id=identifier)
        if action and action.startswith("folder_"):
            # A verified migration reference is evidence of the selected
            # source's native effect, not an implicit grant to its new ID.
            migrated={row["destination_marked_id"]:row["source_marked_id"]
                      for row in result.get("migrations",[])}
            invites=list(result.get("invites",[]))
            if isinstance(result.get("invite"),dict):
                invites.append(result["invite"])
            for invite in invites:
                for identifier in invite.get("peer_ids",[]):
                    self.check(req,method,marked_id=migrated.get(identifier,identifier))
            for identifier in result.get("peer_ids",[]):
                self.check(req,method,marked_id=identifier)
            for folder in result.get("folders",[]):
                for field in PEER_LISTS:
                    for identifier in folder.get(field,[]):
                        self.check(req,method,marked_id=identifier)
        if action=="community_create":
            observed=result.get("marked_id",(progress or {}).get("marked_id"))
            if observed is not None:
                self.check(req,method,marked_id=observed)
        if action=="bot_share_peers":
            for mid in set(intent.get("affected_peer_ids",[]))|set(result.get("shared_peer_ids",[]))|set(progress.get("affected_peer_ids",[])):
                self.check(req,method,marked_id=mid)
        if action=="click":
            for mid in {v.get("via_bot_id") for v in (result,intent,progress)}-{None}:
                self.check(req,method,marked_id=mid)
        for field in ("thread_peer_id","source_thread_peer_id","send_as_id"):
            for mid in {v.get(field) for v in (result,intent,progress or {})}-{None}:
                self.check(req,method,marked_id=mid)
        if action in ("chat_send_as_read","chat_send_as_set"):
            mid=result.get("send_as_id",result.get("stored_default_send_as_id",intent.get("send_as_id")))
            if mid is not None:
                self.check(req,method,marked_id=mid)
        if action in ("business_profile_read","business_connected_bots_list"):
            rows=([result.get(name) for name in ("greeting","away")] if action=="business_profile_read"
                  else result.get("peers",[]))
            for row in rows:
                if isinstance(row,dict):
                    for key in ("recipient_peer_ids","excluded_peer_ids"):
                        for mid in row.get("recipients",{}).get(key,[]):
                            self.check(req,method,marked_id=mid)
        if action=="account_personal_channels_list":
            for row in result.get("peers",[]):
                self.check(req,method,marked_id=row["marked_id"])
        if action=="account_extended_profile_read" and result.get("personal_channel_id") is not None:
            self.check(req,method,marked_id=result["personal_channel_id"])
        if action=="community_participant_chats":
            self.check(req,method,marked_id=result.get("participant_id"))
        if action=="community_link_requests":
            for row in result.get("peers",[]):
                if row.get("requested_by") is not None:
                    self.check(req,method,marked_id=row["requested_by"])
        if action == "chat_create":
            for identifier in intent.get("initial_member_ids",[]):
                self.check(req,method,marked_id=identifier)
            self.check_peer_result(req,method,result.get("marked_id"))
            for member in result.get("initial_members",[]):
                self.check(req,method,marked_id=member["participant_id"])
        if action in ("contact_add","contact_remove","block_set") and type(intent.get("marked_id")) is int:
            self.check(req,method,marked_id=intent["marked_id"])
        for message in result.get("messages",[]):
            if isinstance(message,dict):
                self.check_event(req,method,message)
        for marked_id in ([result["marked_id"]] if type(result.get("marked_id")) is int else []):
            self.check(req, method, marked_id=marked_id)
        for peer in result.get("peers", []):
            if isinstance(peer, dict) and type(peer.get("marked_id")) is int:
                self.check(req, method, marked_id=peer["marked_id"])
        if action=="participant_read" or action in PARTICIPANT_MUTATIONS:
            subject = result.get("participant_id",intent.get("participant_id"))
            if subject is not None:
                self.check(req, method, marked_id=subject)
        if action=="message_read_receipts":
            for row in result.get("participants",[]):
                self.check(req,method,marked_id=row["participant_id"])
        if action in ("participant_list","participant_request_list","invite_admin_importers"):
            for participant in result.get("participants",[]):
                self.check(req,method,marked_id=participant["participant_id"])
                if action=="invite_admin_importers" and participant.get("approved_by") is not None:
                    self.check(req,method,marked_id=participant["approved_by"])
        if action=="invite_admin_owners":
            for admin in result.get("administrators",[]):
                self.check(req,method,marked_id=admin["admin_id"])

    def check_event(self,req,method,event):
        # Thread and explicit participant subresources use the same marked
        # peer grant as monoforum_history/participant_read. Ordinary sender
        # metadata remains evidence of the selected chat as before.
        for field in ("thread_peer_id","saved_peer_id","participant_id","source_marked_id","destination_marked_id","community_marked_id"):
            mid=event.get(field)
            if type(mid) is int:
                self.check(req,method,marked_id=mid)
        if event.get("kind") in ("ephemeral_message_new","ephemeral_message_edit","ephemeral_messages_deleted"):
            if event.get("marked_id") is None:
                self.check_peer_result(req,method,None)
            # The enrolled receiver itself is not an additional selected peer.
            # An explicitly different receiver must satisfy the existing grant.
            mid=event.get("receiver_user_id")
            if type(mid) is int and not event.get("receiver_is_observer"):
                self.check(req,method,marked_id=mid)
        if event.get("kind")=="inline_query_results":
            # Historical results from a removed/rebound source must not
            # block observation of unrelated events in the destination.
            try:
                self.check_related_evidence(req,method,"inline_query_read",event)
            except TelyxError as exc:
                if exc.details["kind"] in ("unknown_target","identity_configuration_changed","identity_verification_required"):
                    raise TelyxError("authority_peer_unverified") from None
                raise
        if event.get("kind")=="bot_update":
            # Bot API events are not MTProto target messages. Check the
            # account-wide actor contract and all actual related identities.
            if self.account(req).ai_access is None:
                self.check(req,"bot_actor_updates_capture")
            from .bot_actor import update_related_peers
            related=sorted(set(event.get("related_peer_ids",[]))|
                           set(update_related_peers(event.get("update",{}))))
            if not related:
                self.check_peer_result(req,method,None)
            for mid in related:
                self.check(req,method,marked_id=mid)
        for mid in [*event.get("participant_ids",[]),*event.get("shared_peer_ids",[])]:
            self.check(req,method,marked_id=mid)

    def event_visible(self,req,method,event):
        try:
            self.check_event(req,method,event)
            return True
        except TelyxError as exc:
            if exc.details["kind"] not in ("authority_peer_denied","authority_peer_unverified","account_management_grant_required"):
                raise
            return False

    def filter_rows(self, req, method, rows, field):
        # Preserve provider paging/offset evidence while returning only
        # identities inside the configured peer grant.
        visible=[]
        for row in rows:
            try:
                self.check(req,method,marked_id=row[field])
            except TelyxError as exc:
                if exc.details["kind"]!="authority_peer_denied":
                    raise
            else:
                visible.append(row)
        return visible

    def permits(self, req, method):
        try:
            self.check(req, method)
            return True
        except TelyxError:
            return False

    def description(self, req):
        grant = self.account(req).ai_access
        return {"mode": "operator" if is_operator() else
                        "registered_peers" if grant is None else grant.mode,
                "methods": None if grant is None or is_operator() else grant.methods,
                "peer_ids": None if grant is None or is_operator() else grant.peer_ids,
                "basis": "configured_application_authority_not_provider_permission"}
