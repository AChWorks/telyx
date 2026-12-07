# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared human presentation; never used to change a machine result or its outcome."""
from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from .bot_api import redact_json
from .managed_units import ManagedUnits
from .terminal import Terminal

ERRORS = {
    "core_transport_unavailable": "The local Telyx core is not responding. Start it from Core service or check the existing service.",
    "session_owner_active": "A core or session owner is active. Stop that owner before editing the registry. No existing service was stopped.",
    "registry_changed": "Another process changed the registry. Reopen this screen and review the latest settings.",
    "private_state_missing": "The required private file or directory is missing. Check its path.",
    "private_state_permissions": "A private path is not owned by this user, is a symlink, has the wrong type, or grants other users access. Check ownership and permissions (0700 directories, 0600 files).",
    "credential_registration_unconfirmed": "The credential was stored, but its registry update could not be confirmed. Inspect the current target before retrying.",
    "credential_storage_failed": "Could not save the private credential. Check available disk space and owner-only state permissions. Existing credentials were not overwritten.",
    "invalid_private_json": "The selected private JSON file is invalid. Correct the file and try again.",
    "invalid_portable_settings": "The settings file must contain only a valid retention policy. Check its field values.",
    "settings_destination_exists": "The selected settings export path already exists. Choose a new file; nothing was overwritten.",
    "invalid_account_config": "The registry or API credential file does not match the configuration format. Check the account, network, session and API file.",
    "session_file_extension": "Select an existing Telethon SQLite file ending in .session.",
    "duplicate_session": "This physical session file is already registered. Select the existing account or a different session.",
    "account_network_mismatch": "The account does not belong to the selected network. Select the correct configured account.",
    "network_mismatch": "Telegram reported a different network from the selected one. Verify this session's network; no fallback was attempted.",
    "authorized_user_required": "The session is not authorized as a Telegram user. Enroll the intended account in a trusted terminal.",
    "user_identity_mismatch": "The connected user does not match the configured identity. Verify the account; do not reuse its alias for another user.",
    "identity_verification_required": "The stored identity needs verification. Check the selected account and target, then verify identity.",
    "identity_configuration_changed": "The stored identity association differs from the current configuration. Verify the intended account and target.",
    "target_provisioning_pending": "This target is a preparation intent, not a verified bot. Complete bot creation or reconcile the original creation operation.",
    "target_registration_changed": "The selected registration has changed. Refresh target details before removing it.",
    "target_busy": "An operation or scenario is still using this target. Inspect its result, then retry the local change.",
    "account_busy": "An operation, scenario or local lifecycle change is still using this account. Let it finish and retry the selected change.",
    "application_in_use": "The application is referenced by a registered account or active private enrollment.",
    "application_recovery_changed": "Enrollment recovery references changed. Reopen the application and review its current references before confirming removal.",
    "application_changed": "The selected managed application changed. Reopen the current list before removing it.",
    "application_removal_unconfirmed": "Local application removal could not be confirmed. Inspect the selected managed record before retrying.",
    "target_has_backend_hooks": "This target has operator-configured backend hooks. Use local target management to review and remove the registration and its hooks.",
    "creation_requires_reconciliation": "A previous creation is uncertain. Inspect its operation ID and reconcile retained credentials instead of creating again.",
    "credential_operation_required": "Use the original bot_create or bot_rotate operation ID to reconcile its private credentials.",
    "registration_verification_failed": "The proposed registration could not be verified. The previous registry was preserved. Review provider diagnostics.",
    "scenario_sensitive_input": "Scenario definitions must not store credentials. Remove the token or private credential value; use the native private reference workflow.",
    "scenario_plan_changed": "Another terminal changed this plan. Reopen the current definition before editing or removing it.",
    "creation_credential_unavailable": "No private token from the original creation is available. Inspect the original operation and the provider dialog locally.",
    "retention_preview_changed": "Eligible evidence or retention policy changed after the preview. Preview again before applying cleanup.",
    "registry_commit_unconfirmed": "The registry change could not be confirmed. Inspect the original operation and current target list before a new intent.",
    "registry_commit_not_applied": "The original local change was not committed. Retry the same target method and operation ID with its original arguments; do not create a new intent.",
    "registry_transaction_conflict": "The registry changed after the original intent. Inspect the current registration and original operation; no stale change was applied.",
    "invalid_bot_username": "Enter the intended bot username using letters, digits and underscores.",
    "authority_method_denied": "The configured AI access does not permit this method. The local operator can inspect the access settings.",
    "authority_peer_denied": "The verified peer is outside the configured AI access.",
    "account_management_grant_required": "This account has no account-wide AI grant. Configure its access in Accounts & sessions.",
    "peer_association_unavailable": "Telegram did not return a complete usable identity. Resolve this peer again or use an authorized dialog.",
    "membership_semantics_unqualified": "This peer type does not use the supported ordinary membership operation.",
    "basic_group_invite_required": "A basic group requires a native invitation. Ordinary channel join is not applicable.",
    "membership_readback_unavailable": "The request may have reached Telegram. Inspect the original operation and current membership before retrying.",
    "operator_required": "Use the trusted local operator surface for this setting.",
    "unknown_target": "This target is not configured for the selected account. Select or configure a target.",
    "button_identity_changed": "The button no longer matches the observed message or identity. Refresh chat history and choose the current button.",
    "button_not_found": "The button is no longer present. Refresh history before selecting another button.",
    "callback_button_required": "This button is not an ordinary inline callback. The current runtime cannot invoke it.",
    "event_timeout": "No matching event was observed within the selected time. Inspect history and diagnostics; this does not prove an earlier mutation failed.",
    "operation_identity_conflict": "The operation ID is already associated with a different request or scope. Inspect the original operation.",
    "unknown_operation": "No matching operation was found for this scope and ID.",
    "scenario_identity_conflict": "This run ID belongs to a different plan. Use the exact original plan to recover it.",
    "unknown_scenario": "No scenario has been recorded with this run ID.",
    "invalid_request": "The supplied fields are invalid. Review the field details and correct the input.",
    "assertion_failed": "The observed value did not match the expected value.",
    "journal_write_failed": "The operation may have completed, but its journal could not be finalized. Reconcile the original ID; do not repeat the action.",
    "private_token_file_required": "Use Private bot token reference in Targets & bot lifecycle to enter a token or prepare automatic token storage.",
    "private_token_unavailable": "The configured bot token file is unavailable. Check the private path.",
    "provider_rejected": "Telegram rejected this request. Review the provider error and any retry-after value.",
    "story_owner_required": "Select your own account or a channel you are authorized to manage. Verify the selected story owner before continuing.",
    "story_owner_mismatch": "The story owner does not match the selected peer. Select the exact owner and story ID.",
    "story_channel_audience_not_personal": "Use a channel story audience for this channel rather than personal privacy rules.",
    "story_personal_audience_required": "Select the personal story audience explicitly before publishing.",
    "story_video_metadata_required": "Enter the native video metadata for the selected story media.",
    "story_publication_unavailable": "Telegram did not establish that story publication is available. Inspect native story eligibility before publishing.",
    "story_eligibility_unconfirmed": "Story publication eligibility is not confirmed. Check the native eligibility result; do not assume permission.",
    "story_inventory_unavailable": "The selected story inventory could not be read. Check the peer, Telegram response and permissions.",
    "story_interactions_unavailable": "The selected story interactions could not be read. Check story visibility, permissions and provider availability.",
    "guided_artifact_route_unresolved": "This local file needs a resolved route. For a future Scenario thread or route, use inline media or an artifact reference in the resolved route, or enter the exact route now.",
    "artifact_incomplete": "The selected artifact is incomplete. Check its exact reference and upload progress in Evidence & retention.",
    "artifact_integrity_mismatch": "The artifact does not match its expected digest. Verify the source file and exact reference before using it.",
    "artifact_size_mismatch": "The artifact size does not match the reference. Verify the source file and its recorded size.",
    "artifact_offset_mismatch": "The artifact upload offset does not match retained progress. Inspect the original reference before continuing.",
    "artifact_chunk_conflict": "The submitted artifact bytes differ from the retained chunk. Verify the exact file and reference.",
    "bot_actor_paid_media_purchase_not_observed": "No matching purchase was observed in the selected evidence. Inspect captured updates and the selected transaction; this does not prove no purchase occurred.",
    "paid_message_revenue_requires_seller_thread": "Select the seller's user thread in the channel direct-message workflow before reading its revenue.",
    "paid_message_revenue_user_required": "Select the exact user for this revenue read.",
    "native_invoice_message_required": "Select the exact native invoice message in the relevant chat.",
    "native_payment_merchant_mismatch": "The payment form merchant does not match the expected identity. Inspect the original invoice and form; no payment should be repeated.",
    "core_stopping": "The core is shutting down. Reconnect after it is ready.",
    "invalid_recovery_locator": "The private recovery reference is invalid. Check the operation or run ID and local recovery files.",
    "enrollment_cancelled": "Login was interrupted. A private session was retained for inspection before another attempt.",
    "session_close_failed": "The native session did not close cleanly. Inspect the retained session and do not start a competing owner.",
    "enrollment_existing_account_required": "Telegram requires an existing registered user. Create the account in the official client for the selected network before signing in.",
    "enrollment_code_expired": "Telegram reports that the login code expired. No new code was requested. Inspect the retained session before starting another login.",
    "enrollment_restart_required": "Telegram requested a fresh authentication attempt. No new code was requested. Inspect the retained session before starting another login.",
    "enrollment_provider_payment_required": "Telegram returned a payment-required login response. No payment or additional authentication request was made. Inspect the provider requirements.",
    "enrollment_qr_token_unavailable": "Telegram did not return a usable QR login token. Inspect the retained session before another login.",
    "enrollment_qr_migration_unconfirmed": "Telegram QR login migration could not be confirmed. Inspect the retained session.",
    "enrollment_qr_expiry_unavailable": "Telegram did not return a usable QR expiry. No QR was displayed.",
    "enrollment_qr_expired_response": "Telegram returned an already-expired QR token. Inspect the retained session before another login.",
    "enrollment_code_unavailable": "Telegram did not return a usable login-code reference. Inspect the retained session and provider outcome.",
    "enrollment_failed": "Telegram login could not start. Check the API credentials, network access and provider error.",
    "enrollment_recovery_unconfirmed": "The private recovery locator could not be confirmed. No login request was submitted; the session path was retained.",
    "authorization_current_session_unconfirmed": "The current session could not be uniquely verified. No logout was submitted by this check.",
    "authorization_reference_changed": "The session authorization changed. Inspect the current device again before attempting logout.",
    "enrollment_authorization_unconfirmed": "Telegram did not return a usable authorization result. Inspect the retained session before another login.",
    "enrollment_identity_mismatch": "The returned authorization and actual user differ. Inspect the retained session; it was not registered.",
    "enrollment_unconfirmed": "Login may have changed the new session. Inspect the retained private session; do not request another login blindly.",
    "account_alias_exists": "That account alias is already registered. Choose another alias or reuse the existing account.",
    "target_alias_exists": "That target alias is already registered. Choose another alias or edit the existing private registry.",
    "core_stop_pending": "The core is still finishing work. Check its status; it was not force-killed.",
    "core_start_pending": "The previous startup is still in progress. Refresh status instead of creating another owner.",
    "core_start_failed": "The core process stopped before becoming ready. Check the registry, session locks and local service diagnostics.",
    "bot_token_identity_mismatch": "The token identifies a different bot from the configured target. Check the private token file.",
    "botfather_dialogue_changed": "BotFather returned a different conversation state. Inspect the actual chat and original operation before attempting another change.",
    "backend_evidence_unavailable": "The configured product evidence has not been published or is missing. Check the selected backend hook.",
    "backend_evidence_permissions": "The configured backend evidence does not meet private file permissions. Check the publisher.",
    "backend_evidence_invalid": "The product evidence is not a valid snapshot. Check the publisher and expected JSON format.",
    "backend_correlation_missing": "The requested correlation was not found in the product evidence.",
    "backend_evidence_path_missing": "The requested field or list index was not found in the correlated evidence.",
    "journal_unavailable": "The local operation/event journal could not be accessed. Check disk space, ownership and database health.",
    "bot_identity_required": "The configured username did not resolve to a bot. Check the target username and selected network.",
    "bot_username_mismatch": "Telegram resolved a different username from the configured bot. Check the target registration.",
    "bot_identity_mismatch": "The resolved bot ID does not match the recorded or configured bot identity.",
    "bot_identity_already_bound": "This target already has a bot identity. Use its existing registration or a new alias for a different bot.",
    "private_token_already_exists": "The requested token file already exists. Inspect the existing dedicated bot or select an unused private destination.",
    "private_token_changed": "The token file changed during the operation. Reconcile the original operation before attempting a new change.",
    "staged_token_requires_reconciliation": "A prior token operation has retained credential state. Reconcile the recorded operation before changing the token again.",
    "media_message_unavailable": "This attachment message was not found in the selected bot chat. Refresh history and use its actual message ID.",
    "downloadable_media_required": "The selected message does not contain a supported downloadable attachment.",
    "callback_message_mismatch": "The message is not the expected incoming message from this bot. Refresh history and choose its current callback.",
    "backend_hook_unknown": "No operator-configured backend hook has that alias. Check the private registry and scenario.",
    "backend_hook_scope_mismatch": "This backend hook belongs to a different network/account/target. Correct the scenario scope.",
    "scenario_reference_missing": "A prior step did not return the referenced field. Inspect the earlier step result and plan.",
    "socket_path_conflict": "The API socket path is occupied by another file or owner. Inspect it; the script did not delete it.",
    "unsupported_journal_version": "The local journal schema is not supported by this installed version. Preserve the journal and use the matching runtime.",
    "request_unavailable": "The requested operation could not be prepared or read. Review the provider error and local diagnostics.",
    "outcome_unknown": "The result cannot be confirmed. Inspect the original operation and actual history before doing anything again.",
    "tunnel_linger_required": "Persistent operation needs the systemd user manager to remain active after logout.",
    "tunnel_linger_failed": "Could not enable persistent user services. Check local loginctl authorization; no existing tunnel was changed.",
    "tunnel_supervisor_unavailable": "The systemd user manager is unavailable. Check logind and the user service bus.",
    "tunnel_supervisor_failed": "The service manager rejected the action. Check the action, exit code and service status.",
    "tunnel_unit_conflict": "A service with this identity differs from Telyx's managed unit. It was not overwritten or stopped.",
    "tunnel_unit_missing": "A managed service file is missing. Reopen tunnel configuration to inspect or repair it.",
    "tunnel_core_not_ready": "The managed Core did not become ready. Check its private state, ownership and service diagnostics.",
    "tunnel_client_incompatible": "The selected official tunnel-client lacks a required capability. Install a supported version or use the official download.",
    "tunnel_doctor_failed": "Native client configuration checks failed. Review the failing check IDs.",
    "tunnel_control_plane_rejected": "The OpenAI control plane rejected the connection. Verify the tunnel ID, runtime key and tunnel permissions.",
    "tunnel_not_configured": "Configure the optional tunnel before using its service actions.",
    "tunnel_setup_recovery_required": "A previous setup did not finish. Restore its previous configuration from Configure / edit tunnel.",
    "tunnel_start_failed": "The managed tunnel stopped or failed during startup. Check service status and Diagnostics.",
    "tunnel_start_unconfirmed": "Tunnel startup is not confirmed. Check service status and Diagnostics before retrying.",
    "tunnel_stop_unconfirmed": "Tunnel stop is not confirmed. Check service status and Diagnostics before retrying.",
    "tunnel_update_pause_incomplete": "The managed services did not fully stop or disable. The update record was kept; inspect status and rerun the installer.",
    "tunnel_update_restore_incomplete": "The previous running or boot state was not restored. The update record was kept; inspect status and rerun the installer.",
    "tunnel_removal_recovery_required": "A previous local tunnel removal did not finish. Resume it from Configure / edit tunnel.",
    "tunnel_removal_recovery_conflict": "The retained removal no longer matches the local configuration or service state. Nothing unrelated was removed; inspect the conflict before retrying.",
    "tunnel_removal_recovery_invalid": "The private removal recovery record is invalid. Inspect the retained record before retrying.",
    "tunnel_removal_incomplete": "Local tunnel removal is incomplete. The recovery record was kept; check the service status and resume removal.",
    "tunnel_new_connection_unconfirmed": "The changed connection was not confirmed within the setup wait. The previous configuration is restored unless rollback_error is reported.",
    "tunnel_update_pending": "An installer update is incomplete. Rerun the installer; after package verification you can also edit or remove the local tunnel.",
}


def describe(result):
    result = redact_json(result)
    error = result.get("error") or {}
    kind = error.get("kind")
    if kind:
        text = ERRORS.get(kind)
        if text is None:
            if kind.startswith(("story_", "bot_actor_stars_", "bot_actor_paid_media_", "paid_message_revenue_", "native_invoice_", "native_payment_")) and kind.endswith("_unconfirmed"):
                text = "Telegram evidence did not confirm the requested result. Review the selected identity, provider details and original operation before any new attempt."
            elif kind.startswith("authority_"):
                text = "The current authority does not permit this request. Check the selected account, target and configured access in Accounts & sessions."
            else:
                text = kind.replace("_", " ").capitalize() + ". Review the details below."
        lines = [text, f"Code: {kind}"]
        if error.get("provider_error") or error.get("provider_code") is not None:
            lines.append("Check the selected actor's native rights, eligibility and provider details; a rejection is not confirmation of the requested effect.")
    else:
        # The result may be unfinished or unsuccessful without an error
        # envelope. Never invent a diagnostic code the producer did not emit.
        lines = ["No error code was reported. Review the details below."]
    for key in ("stage", "provider_error", "provider_code", "retry_after", "type", "step_index", "retained_session", "retained_api_file", "application", "credential_unlinked"):
        if key in error:
            lines.append(f"{key.replace('_', ' ').capitalize()}: {error[key]}")
    if error.get("retained_credential_path"):
        lines.append("The new private credential or destination was retained. Check the current registry; the advanced file option can reuse: " +
                     error["retained_credential_path"])
    if error.get("issues"):
        lines.extend(detail_lines(error["issues"], "Invalid fields"))
    if result.get("outcome") in ("pending", "outcome_unknown", "local_effect_unknown"):
        lines.append("Result is not confirmed. Use Diagnostics > Inspect operation with the original ID before any new attempt.")
    if result.get("status") == "running":
        lines.append("Inspect the running scenario with its original run ID.")
    elif result.get("status") in ("interrupted", "outcome_unknown"):
        lines.append("Inspect the run and recover with its exact original plan and run ID.")
    for key in ("operation_id", "run_id", "outcome", "status"):
        if key in result:
            lines.append(f"{key.replace('_', ' ').capitalize()}: {result[key]}")
    return lines


def scalar(value):
    """Readable scalar text, preserving false, zero, null and empty text."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        if not value:
            return '"" (empty text)'
        if value in ("true", "false", "null"):
            return '"' + value + '" (text)'
    return str(value)


def _detail_lines(value, label, indent):
    """Render JSON-shaped evidence without syntax noise or discarded fields.

    Use exact keys and numbered list items: these are data, not translated
    captions. Distinguish empty objects/lists and keep multiline values.
    Terminal.line/show performs terminal-control sanitization and wrapping.
    """
    prefix = " " * indent
    caption = None if label is None else str(label).replace("\r", r"\r").replace("\n", r"\n")
    if isinstance(value, (dict, list)):
        if not value:
            yield prefix + (caption + ": " if caption is not None else "") + (
                "{} (empty object)" if isinstance(value, dict) else "[] (empty list)")
            return
        if caption is not None:
            yield prefix + caption + (f" ({len(value)} item{'s' if len(value) != 1 else ''})" if isinstance(value, list) else "") + ":"
            indent += 2
        items = value.items() if isinstance(value, dict) else enumerate(value, 1)
        for key, child in items:
            name = key if isinstance(value, dict) else f"[{key}]"
            yield from _detail_lines(child, name, indent)
    else:
        text = scalar(value).replace("\r\n", "\n").split("\n")
        yield prefix + (caption + ": " if caption is not None else "") + text[0]
        for line in text[1:]:
            yield prefix + "  " + line


def detail_lines(value, label=None, *, indent=0):
    """Redact the complete value before displaying any part of it."""
    return list(_detail_lines(redact_json(value), label, indent))


UNCERTAIN = ("pending", "outcome_unknown", "local_effect_unknown")
SCENARIO_SUMMARIES = {
    "running": ("Scenario running. Inspect progress with the original run ID.", "warning"),
    "interrupted": ("Scenario interrupted. Inspect retained evidence; recover with the exact original plan and run ID.", "warning"),
    "cancelled": ("Scenario cancelled. Inspect retained step results.", "warning"),
    "failed": ("Scenario failed. Inspect the step results.", "error"),
    "passed": ("Completed successfully. Scenario passed.", "success"),
    "outcome_unknown": ("Scenario outcome is not confirmed. Inspect retained evidence and the original run ID.", "warning"),
}


def report_lines(result, *, command=None, action=None, verbose=False):
    """Summary followed by complete readable, redacted result evidence."""
    result = redact_json(result)
    role = ("success" if result.get("ok") else
            "warning" if result.get("outcome") in UNCERTAIN else "error")
    state = result.get("result")
    lifecycle = SCENARIO_SUMMARIES.get(result.get("status"))
    # ScenarioRunner.status uses ok to mean *passed*, not a successful
    # status read. Interpret its lifecycle separately from that boolean.
    if isinstance(result.get("steps"), list) and (lifecycle or result.get("run_id")):
        label, role = lifecycle or ("Scenario status is unknown. Inspect retained evidence.", "warning")
        summary = [label]
        if result.get("cancel_requested") and result.get("status") in ("running", "interrupted"):
            summary.append("Cancellation requested; inspect the retained progress before any retry.")
        if result.get("error"):
            summary.extend(describe(result))
    elif result.get("outcome") in UNCERTAIN:
        summary = ["Result is not confirmed or is still in progress. Use Diagnostics > Inspect operation with the original ID."]
        if result.get("error"):
            summary.extend(describe(result))
        role = "warning"
    elif result.get("ok"):
        summary = ["Completed successfully."]
        if command == "status":
            summary = ["Core responded. Account and target discovery (not a live Telegram login check)."]
        elif command == "configure":
            summary = ["Private registry saved."]
        elif command == "retention" and isinstance(state, dict) and state.get("applied") is False:
            summary = ["Retention preview only. No cleanup applied."]
            role = "muted"
        elif command == "backup":
            summary = [{"create": "Private snapshot created.", "verify": "Snapshot verification completed.",
                        "restore": "Local snapshot restored. Verify the actual account connection before use.",
                        "export-settings": "Portable settings exported.",
                        "import-settings": "Portable settings saved. No retention cleanup was performed."
                        }.get(action, "Backup action completed.")]
        if isinstance(state, dict) and state.get("basis") == "local_runtime" and isinstance(state.get("connection"), dict):
            connection = state["connection"]
            summary = ["Local diagnostic snapshot (not a new Telegram identity check).",
                       "Transport: " + ("Connected" if connection.get("transport_connected") is True
                                         else "Not connected" if connection.get("transport_connected") is False
                                         else "Unknown")]
            if state.get("association") == "verification_required":
                summary.append("Identity verification required.")
            if connection.get("transport_connected") is not True or state.get("association") == "verification_required":
                role = "warning"
        if isinstance(state, dict):
            basis = state.get("basis", "")
            if basis == "native_bot_api_paid_media_acknowledgement":
                summary = ["Telegram acknowledged the priced media message.",
                           "Purchase and settlement are not verified by this acknowledgement."]
                role = "warning"
            elif basis == "native_bot_api_invoice_acknowledgement":
                summary = ["Telegram acknowledged the invoice message. Payment is not verified."]
                role = "warning"
            elif isinstance(basis, str) and basis.endswith("_acknowledgement"):
                summary = ["Provider acknowledgement observed. Review the details for any separately verified effect."]
                role = "warning"
            if state.get("settlement_verified") is False and basis != "native_bot_api_paid_media_acknowledgement":
                summary = [line for line in summary if line != "Completed successfully."]
                summary.append("Settlement is not verified by this evidence.")
                role = "warning"
        if isinstance(state, dict) and (state.get("status") == "partial" or state.get("complete") is False):
            summary = [line for line in summary if line != "Completed successfully."]
            summary.append("Partial result. More records or unavailable evidence may remain.")
            role = "warning"
        if isinstance(state, dict) and state.get("state") == "pending_approval":
            summary, role = ["Join request submitted. Membership is awaiting approval."], "warning"
        if isinstance(state, dict) and state.get("basis") == "native_logout_acknowledgement" and state.get("remote_logout_acknowledged") is True:
            summary = ["Telegram acknowledged logout of the selected session.",
                       "Local disconnect: " + ("confirmed" if state.get("local_disconnect_confirmed") else "unconfirmed"),
                       "Local identity invalidation: " + ("confirmed" if state.get("identity_invalidated") else "unconfirmed"),
                       "Local session file and registry retained. Verify enrollment or replacement with the same actor before reuse."]
            role = "success" if state.get("local_disconnect_confirmed") and state.get("identity_invalidated") else "warning"
    else:
        summary = describe(result)
    for key in ("outcome", "status", "operation_id", "run_id"):
        if key in result:
            line = f"{key.replace('_', ' ').capitalize()}: {result[key]}"
            if line not in summary:
                summary.append(line)
    lines = [(line, role) for line in dict.fromkeys(summary)]
    if result.get("run_id") and isinstance(result.get("steps"), list):
        # Reuse the runner's failure predicate; a matched expected error is
        # not a failed test, and skipped steps are not failed effects.
        from .scenario import scenario_step_failed
        steps = result["steps"]
        lines += ["", ("Steps", "title")]
        for step in steps:
            if not isinstance(step, dict):
                continue
            response = step.get("response")
            expectation = step.get("expectation") or {}
            if step.get("disposition") == "skipped":
                status, color = "Skipped", "muted"
            elif not isinstance(response, dict):
                status, color = "Not completed", "warning"
            elif response.get("outcome") in UNCERTAIN:
                status, color = "Unconfirmed", "warning"
            elif scenario_step_failed(step):
                status, color = "Failed", "error"
            elif expectation.get("matched") is True and not response.get("ok"):
                status, color = "Expected error matched", "success"
            else:
                status, color = "Passed", "success"
            reason = None
            if status == "Failed" and expectation.get("matched") is False:
                reason = "Expectation mismatch"
            elif status in ("Failed", "Expected error matched", "Unconfirmed") and isinstance(response, dict):
                reason = (response.get("error") or {}).get("kind") or response.get("outcome")
            suffix = f" ({reason})" if reason else ""
            lines.append((f"{step.get('id', '?')} | {step.get('action', '?')} | {status}{suffix}", color))
    if command in ("status", "configure") and result.get("ok") and isinstance(result.get("accounts"), dict):
        accounts = result["accounts"]
        lines += ["", (f"Accounts ({len(accounts)})", "title")]
        if not accounts:
            lines.append("No accounts returned.")
        for alias, account in accounts.items():
            if not isinstance(account, dict):
                lines.extend(detail_lines(account, alias))
                continue
            # Aliases are identifiers, not captions to translate. Account
            # grants describe application authority, not provider permission.
            lines.append((f"{alias} | {account.get('network', 'unknown').title()} Network", "title"))
            if "targets" in account:
                lines.extend(detail_lines(account["targets"], "Targets", indent=2))
            if "ai_access" in account:
                lines.extend(detail_lines(account["ai_access"], "Configured AI access", indent=2))
            other = {key: value for key, value in account.items() if key not in ("network", "targets", "ai_access")}
            if other:
                lines.extend(detail_lines(other, "Additional fields", indent=2))
        other = {key: value for key, value in result.items() if key not in ("ok", "accounts")}
        if other:
            lines.extend(detail_lines(other, "Additional fields"))
        if not verbose:
            return lines
    elif command == "retention" and isinstance(state, dict):
        if state.get("artifact_cleanup_held") is True:
            lines.append(("Artifact cleanup held while unresolved work remains.", "warning"))
        if state.get("storage_reclamation") == "incomplete":
            lines.append(("Storage reclamation incomplete. Inspect the committed cleanup evidence.", "warning"))
    return lines + ["", ("Details", "title")] + detail_lines(result)


def _rejection(result):
    from .tunnel import connection_rejection
    return (connection_rejection(result) or
            (result.get("connection_error") or {}).get("http_status"))


def _service(value):
    """Present the supervisor's service states, not a second lifecycle policy."""
    state = value.get("ActiveState")
    sub = value.get("SubState")
    if value.get("LoadState") == "not-found":
        label, role = "Unavailable (unit not found)", "warning"
    elif state == "failed":
        label, role = "Failed", "error"
    elif ManagedUnits.running_service(value):
        label, role = ("Running" if sub in (None, "running") else "Active"), "success"
    elif ManagedUnits.stopped_service(value):
        label, role = "Stopped", "muted"
    elif state in ("activating", "reloading", "deactivating", "refreshing"):
        label = {"activating": "Starting", "reloading": "Reloading",
                 "deactivating": "Stopping", "refreshing": "Refreshing"}[state]
        role = "warning"
    elif state:
        label, role = f"Unknown ({state})", "warning"
    else:
        label, role = "Unknown", "warning"
    if sub and sub != state and (label, sub) not in (("Running", "running"), ("Stopped", "dead")):
        label += f" ({sub})"
    return label, role


def _connection_summary(result, *, compact=False):
    """Use the exact observed service state before interpreting health."""
    core = result.get("core_service") or {}
    tunnel = result.get("tunnel_service") or {}
    health = result.get("health") or {}
    control = health.get("control_plane") or {}
    tunnel_label, tunnel_role = _service(tunnel)
    core_label, core_role = _service(core)
    if not ManagedUnits.running_service(tunnel):
        label = f"Tunnel service: {tunnel_label}."
        # An inactive tunnel is normal, but should not obscure another
        # unavailable/failed/transitional managed service.
        if core_role in ("warning", "error"):
            label += f" Core service: {core_label}."
            if tunnel_role == "muted" or core_role == "error":
                tunnel_role = core_role
        return label, tunnel_role
    if not ManagedUnits.running_service(core):
        return f"Tunnel service: {tunnel_label}. Core service: {core_label}. Connection not verified.", (
            "error" if core_role == "error" else "warning")
    if (all(service.get("SubState") in (None, "running") for service in (core, tunnel))
            and health.get("live") is not False and health.get("ready") is True
            and control.get("poll_success_observed") is True
            and result.get("connection_confirmed") is not False):
        return (("Ready; polling observed" if compact else
                 "Ready; successful OpenAI polling observed. Verify actual ChatGPT calls."), "success")
    if tunnel_label != "Running" or core_label != "Running":
        return f"Tunnel service: {tunnel_label}. Core service: {core_label}. Connection not verified.", "warning"
    return "Service running; connection not yet verified. Check Diagnostics.", "warning"


def _tunnel_summary(result, *, compact=False, action=None):
    """Separate local action completion from current connection readiness."""
    if not result.get("ok"):
        return describe(result)[0], "warning" if result.get("outcome") in UNCERTAIN else "error"
    if action == "update-pause" and result.get("update_pending") is True:
        return "Managed services paused for package update. Recovery record retained.", "success"
    if "checks" in result:
        warning = any(str(c.get("status", "")).lower() != "pass" for c in result["checks"])
        return ("Local configuration checks completed. Remote authentication is not verified.",
                "warning" if warning else "success")
    if result.get("update_pending"):
        label = ("Service recovery incomplete. Rerun the installer or use Configure / edit tunnel."
                 if result.get("update_phase") == "restoring_services"
                 else "Package update incomplete. Rerun the installer.")
        if action == "stop":
            label = "Stop completed. " + label
        elif action == "recover":
            label = "Local recovery action completed. " + label
        return label, "warning"
    if result.get("configured") is False:
        if action == "remove":
            return "Local tunnel removal completed. Tunnel is not configured.", "success"
        if action == "recover":
            return "Local recovery action completed. Tunnel is not configured.", "success"
        return ("Not configured" if compact else "Tunnel is not configured."), "muted"
    rejection = _rejection(result)
    if rejection is not None:
        label, role = ((f"Connection rejected (HTTP {rejection})" if compact else
                       f"OpenAI rejected the connection (HTTP {rejection}). Check Configure / edit tunnel."), "warning")
    elif "health" not in result and "tunnel_service" not in result:
        if result.get("update_pending") is False:
            return "No pending package update.", "success"
        return "Local tunnel action completed.", "success"
    else:
        label, role = _connection_summary(result, compact=compact)
    if result.get("local_services_restored") is True:
        # This flag is emitted only after the producer verifies the saved
        # running/boot intent. A deliberately stopped tunnel is not a fault.
        return "Local services restored to intended running and boot state. " + label, (
            "success" if role == "muted" else role)
    if action == "stop":
        # The producer has already verified stopped_service (which includes
        # failed units). Preserve the observed failure state if present.
        return "Stop completed. " + label, "success" if role == "muted" else role
    if action in ("start", "restart"):
        return "Local service " + ("startup" if action == "start" else "restart") + " completed. " + label, role
    if action in ("enable", "disable"):
        return "Auto-start setting saved. " + label, "success" if role == "muted" else role
    if action == "recover":
        return "Local recovery action completed. " + label, "success" if role == "muted" else role
    if action == "configure" and not result.get("cleanup_error"):
        return "Configuration committed. " + label, role
    return label, role


def tunnel_summary(result, *, compact=False, action=None):
    label, role = _tunnel_summary(result, compact=compact, action=action)
    if result.get("cleanup_error"):
        # The only top-level tunnel cleanup_error is emitted after the
        # configuration commits. Do not turn it into an operation failure.
        label = "Configuration committed; previous runtime key cleanup failed. " + label
        if role != "error":
            role = "warning"
    return label, role


def tunnel_lines(result, *, verbose=False, action=None):
    result = redact_json(result)
    label, role = tunnel_summary(result, action=action)
    lines = [(label, role)]
    if not result.get("ok"):
        lines += [(line, role) for line in describe(result)[1:]]
    if result.get("cleanup_error"):
        lines.extend(detail_lines(result["cleanup_error"], "Cleanup error"))
    if "checks" in result:
        lines += ["", ("Local configuration checks", "title")]
        for check in result["checks"]:
            status = str(check.get("status", "unknown")).lower()
            lines.append((f"{check.get('id', '?')}: {status.upper()}",
                          "success" if status == "pass" else "error" if status == "fail" else "warning"))
        if "client_version" in result:
            lines.append(f"Client version: {result['client_version']}")
        if "exit_code" in result:
            lines.append(f"Exit code: {result['exit_code']}")
        lines.append(("These checks are local configuration evidence, not proof of remote authentication.", "muted"))
    if any(key in result for key in ("core_service", "tunnel_service", "auto_start", "linger")):
        lines += ["", ("Services", "title")]
        for key, title in (("core_service", "Core service"), ("tunnel_service", "Tunnel service")):
            if key in result:
                service = result[key]
                text, color = _service(service)
                lines.append((f"{title}: {text}", color))
                if "UnitFileState" in service:
                    lines.append(f"  Boot unit: {service['UnitFileState']}")
                if color != "success":
                    for field, caption in (("LoadState", "Load state"), ("Result", "Service result"),
                                           ("ExecMainStatus", "Exit status")):
                        if field in service:
                            lines.append(f"  {caption}: {service[field]}")
        for key, title in (("auto_start", "Auto-start"), ("linger", "User linger")):
            if key in result:
                lines.append(f"{title}: " + ("Enabled" if result[key] is True else "Disabled" if result[key] is False else "Unknown"))
    health = result.get("health")
    if isinstance(health, dict):
        control = health.get("control_plane") or {}
        poll = control.get("poll_observations") or {}
        mcp = health.get("mcp") or {}
        lines += ["", ("Connection", "title")]
        ready = health.get("ready")
        label = "Ready" if ready is True else "Not ready" if ready is False else "Unknown"
        if "ready_http_status" in health:
            label += f" (HTTP {health['ready_http_status']})"
        tunnel_state = result.get("tunnel_service") or {}
        stopped = (ManagedUnits.stopped_service(tunnel_state)
                   and tunnel_state.get("LoadState") == "loaded"
                   and tunnel_state.get("ActiveState") != "failed")
        # current_status emits live=false/ready=false without a health
        # probe when the tunnel is not active. A confirmed stopped
        # service is not evidence of an active connection failure.
        if stopped and ready is False:
            label += " (tunnel stopped)"
        lines.append((f"Local readiness: {label}", "success" if ready is True else "muted" if stopped else "warning"))
        observed = control.get("poll_success_observed")
        rejected = _rejection(result)
        label = (f"Rejected (HTTP {rejected})" if rejected is not None else
                 "Successful" if observed is True else "Not confirmed" if observed is False else "Not observed")
        polling_role = ("success" if rejected is None and observed is True else
                        "muted" if stopped and rejected is None and observed is None else "warning")
        lines.append((f"OpenAI polling: {label}", polling_role))
        for key, title in (("state", "Control plane state"), ("reason_code", "Control plane reason")):
            if key in control:
                lines.append(f"{title}: {control[key]}")
        if "consecutive_failures" in poll:
            count = poll["consecutive_failures"]
            lines.append((f"Consecutive failures: {count}", "success" if count == 0 else "warning"))
        mcp_state = mcp.get("state", "not_observed")
        mcp_status = mcp.get("status", "unknown")
        lines.append(("MCP verification: Not observed" if mcp_state == "not_observed" else
                      f"MCP observation: {mcp_state} ({mcp_status})",
                      "muted" if mcp_state == "not_observed" else "warning" if mcp_status != "ok" else "success"))
        if "catalog_matches" in mcp:
            lines.append(f"Tool catalog matches: {scalar(mcp['catalog_matches'])}")
        if "discovered_tools" in mcp:
            lines.append(f"Discovered tools: {mcp['discovered_tools']}")
        if "reason_code" in mcp:
            lines.append(f"MCP reason: {mcp['reason_code']}")
        if health.get("error"):
            lines.extend(detail_lines(health["error"], "Health error"))
        process = []
        for key, title in (("core_service", "Core PID"), ("tunnel_service", "Tunnel PID")):
            pid = (result.get(key) or {}).get("MainPID")
            if pid is not None:
                process.append(f"{title}: {pid}")
        for key, title in (("configured_wait_seconds", "Configured poll wait"),
                           ("effective_wait_seconds", "Effective poll wait"),
                           ("deadline_seconds", "Poll deadline"),
                           ("current_poll_age_seconds", "Current poll age")):
            if key in poll:
                value = poll[key]
                process.append(f"{title}: {value:.3g} s" if isinstance(value, float) else f"{title}: {value} s")
        if process:
            lines += ["", ("Process details", "title"), *process]
    if any(key in result for key in ("update_pending", "local_services_restored", "connection_confirmed", "connection_error")):
        lines += ["", ("Recovery and confirmation", "title")]
        for key, title in (("update_pending", "Update pending"), ("update_phase", "Update phase"),
                           ("local_services_restored", "Local services restored"),
                           ("connection_confirmed", "Connection confirmed")):
            if key in result:
                lines.append(f"{title}: {scalar(result[key])}")
        if "connection_error" in result:
            lines.extend(detail_lines(result["connection_error"], "Connection error"))
    if verbose or not result.get("ok"):
        lines += ["", ("Details", "title"), *detail_lines(result)]
    elif "doctor" in result:
        lines += ["", ("Configuration checks", "title"), *detail_lines(result["doctor"])]
    if "health" in result and result.get("configured") is not False:
        lines += ["", ("Diagnostics: telyx tunnel doctor | Full detail: --verbose | JSON: --json", "muted")]
    return lines


def write_cli_report(result, command, *, action=None, verbose=False):
    """Write a one-shot report, never enter the alternate terminal screen."""
    terminal = Terminal()
    # CLI stdout may be a terminal even when stdin was redirected (installer
    # recovery is a common example). The interactive menu keeps its stricter
    # trusted input/output TTY rule for fullscreen and credential input.
    terminal.color = (terminal.stdout.isatty() and terminal.env.get("TERM", "dumb") != "dumb"
                      and "NO_COLOR" not in terminal.env)
    try:
        installed = version("telyx")
    except PackageNotFoundError:
        installed = "version unavailable"
    title = {"status": "Core status", "configure": "Private registry",
             "tunnel": "MCP Tunnel", "backup": "Backup", "retention": "Retention"}.get(command, command)
    if action:
        title += " | " + action.replace("-", " ").capitalize()
    try:
        lines = (tunnel_lines(result, verbose=verbose, action=action) if command == "tunnel" else
                 report_lines(result, command=command, action=action, verbose=verbose))
    except (AttributeError, KeyError, TypeError, ValueError):
        # A newer or unexpected result shape must not turn a completed
        # operation into a reported failure or invite a duplicate attempt.
        lines = [("Summary unavailable for this result shape. Inspect the details.", "warning"),
                 ("Details", "title"), *detail_lines(result)]
    terminal.line(f"Telyx {installed} | {title}", "title")
    terminal.line("-" * min(terminal.width, 72), "muted")
    for item in lines:
        if isinstance(item, tuple):
            terminal.line(*item)
        else:
            terminal.line(item)
