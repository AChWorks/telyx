# Shared-core runtime

The installable runtime owns already-enrolled Telegram user sessions
and offers machine-readable text, media and inline-callback interaction with
explicitly configured bots, users, Saved Messages, groups and channels. Python 3.11+ follows the official MCP SDK requirement. Telethon
1.45.0 and the MCP Python SDK 2.3.0 are the qualified integration versions.

## Install and configure

On a Linux host, use the [one-line release installer](../README.md#install-or-update-on-linux)
or run the [operator installer and terminal menu](TERMINAL.md) from a complete
source checkout. Both manage the local environment without routine upgrades:

```sh
bash install.sh
```

For existing automation, the machine-oriented installation remains:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
```

Use an operator-enrolled Telethon SQLite session for each account. Enrollment
and bot lifecycle qualification are described in [the fixture guide](../qualification/README.md)
and [Issue #1](https://github.com/AChWorks/telyx/issues/1). The shared core and API/MCP do not enroll accounts, copy sessions or log in
using chat-supplied secrets. The optional operator terminal provides
guided local phone-code or QR login to an existing Main or Test Network user account, or
adoption of an already authorized session on the selected network. Existing authorized sessions can be used in place.
A running Core can register a new independent account through its private
operator transport, using the exact registry snapshot and a newly acquired
session lease. This does not sign in, stop Core, grant account-wide AI access,
or replace any existing session owner. Local registration is distinct from
native identity verification. Exact committed registrations can be
reconciled after a lost local response without another login. Local
account removal, application reassignment and verified session replacement
also preserve the running Core and unrelated session owners. See the
[lifecycle guide](LIFECYCLE.md) for the ownership and recovery contract.
Other registry edits remain subject to their existing ownership workflow.
QR login uses the official native export/update/import protocol with a
provider-derived expiry, network-verified DC migration, shared private
password entry and the same session lease and recovery locator as phone login.
Both login paths retain the canonical private application-file reference
alongside the session locator before submitting authentication; no API
hash, code, password, or session contents are written to the locator.
Legacy session-only locators remain readable without inventing an
application association. Recovery snapshots preserve and rebase both
local references; external applications remain explicit dependencies.
The QR is rendered only in the trusted operator terminal; no login tokens,
URLs, images or authorization materials are persisted in application evidence
or exposed by the API/MCP. See the [terminal guide](TERMINAL.md#use-the-menu)
for scan and cancellation instructions. Actual fresh QR login requires the
operator and an already signed-in official Telegram client; synthetic
qualification does not establish live authentication.
Use the [account configuration and bot lifecycle guide](LIFECYCLE.md)
for atomic registry updates, targetless identity checks and managed bots. Keep configuration,
API credentials and sessions owner-only (directories 0700, files 0600).
Example structure (all values below are illustrative, not real credentials):

```json
{
  "accounts": {
    "test-user": {
      "network": "main",
      "api_file": "/private/state/api-main.json",
      "session_file": "/private/state/user-main.session",
      "targets": {
        "qualification": {"username": "YourDedicatedBot"}
      }
    }
  }
}
```

Save as `config.json` under the private state directory. The referenced API
JSON holds the Telegram `api_id` and `api_hash`. The interactive terminal
creates and reuses private API application files and bot/webhook credentials
without requiring hand-written files; existing private-file references remain
supported. See [guided setup](TERMINAL.md#use-the-menu).
Optional `user_id` and target `bot_id` pin a known remote identity; otherwise
the first verified identity is durably bound in the journal. Reconfiguration
must preserve account/target identity semantics; use a new alias for a different
identity. The journal associates each verified binding with the local session
path/file identity or normalized bot username. Changed configurations or
conflicting pins cannot retrieve/replay evidence under the old alias until
the same remote identity is verified again; detected identity mismatches
remain invalid across restarts. A verified operator session-file replacement retires only the affected
native owner; Core and unrelated accounts remain running. Local association checks are not
proof of current remote identity, and routine historical reconciliation
does not contact Telegram. Each account explicitly selects main or test and uses a separate
session. Both networks need the application API ID/hash for Telethon;
multiple accounts may reference the same operator-owned application JSON.
Create a Test Network user account in an official Telegram client before
using guided Test login. Telyx does not register new Telegram users. The
core verifies the actual network and keeps native DC discovery separate
for Main and Test; it never switches to another network implicitly.
Optional operator-configured [backend assertion hooks](SCENARIOS.md#backend-assertion-hooks)
use the same private registry and existing scenario transports. No new
listener or execution capability is required.

```sh
.venv/bin/telyx --state /private/telyx serve
```

The core holds advisory Linux locks on its private state and the actual session
file(s). This prevents competing Telyx owners, not unrelated Telegram clients
that ignore these locks. Stop other software using those files before startup.
The local HTTP API uses an owner-only Unix socket `api.sock`; there is no TCP
listener. The same Core also provides the private OS-owner Terminal path
through `operator.sock`. The delegated CLI/API/MCP path uses `api.sock`.
Run the process in the foreground, via an existing service supervisor
(e.g. the Agent's service/job tools), or use the optional
[persistent Secure MCP Tunnel setup](TERMINAL.md#optional-persistent-mcp-tunnel)
for the operator's own systemd-managed Core and private native stdio adapter.
Local and Agent use do not require the optional tunnel or a second Agent
connection. The CLI is a thin local API client:

```sh
.venv/bin/telyx --state /private/telyx status
printf '%s\n' '{"network":"main","account":"test-user","target":"qualification"}' |
  .venv/bin/telyx --state /private/telyx call identity
```

The installer registers the native `telyx` command, with the selected private
state as its default. No subcommand opens the terminal menu; explicit CLI,
API and MCP workflows remain machine-oriented. See
[shared launcher registration](TERMINAL.md#shared-command-from-root-and-the-installation-owner)
for the root/owner command. A root invocation of that command runs as the
selected owner and accesses the same Core, not a second privileged runtime.
Existing automation may continue calling the virtual environment's console
entry point and passing an explicit `--state`.

For a headless first-use check with no enrolled accounts, create an owner-only
configuration and state directory (choose new private paths, not existing
qualification state). In one terminal:

```sh
umask 077
STATE=$(mktemp -d)
printf '%s\n' '{"accounts":{}}' > "$STATE/config.json"
printf 'State: %s\n' "$STATE"
telyx --state "$STATE" serve
```

In another terminal use the installed launcher and the printed state path
(replace PATH below; for a checkout use its launcher instead):

```sh
"${XDG_DATA_HOME:-$HOME/.local/share}/telyx/venv/bin/telyx" --state PATH status
```

Expect `{"ok":true,"accounts":{}}`. Use Ctrl+C in the serving terminal to
stop the Core. This is a local startup/API check, not live Telegram proof.
For actual use, adopt an authorized session and select the intended network
and target as above or through the interactive menu. Do not run a second
session owner for the same private session.

With the Core running, a software client can call the same API via curl
(illustrative scope; replace the aliases and state path with your own):

```sh
curl --unix-socket /private/telyx/api.sock http://localhost/v1/status
curl --unix-socket /private/telyx/api.sock \
  -H 'Content-Type: application/json' \
  -d '{"network":"main","account":"test-user","target":"qualification"}' \
  http://localhost/v1/identity
```

All calls except status use a JSON object on stdin and return a JSON object.
Exit 0 means the application result has `ok:true`; otherwise exit 1.
The local API exposes GET `/v1/status` and POST `/v1/{method}` using the same
JSON request/result. CLI and API operations:

| Method | Additional arguments (all scoped calls require network/account/target) |
| --- | --- |
| capabilities | optional scope object, exact method name, task-word query, include_schema (default false), provider_types category; installed runtime, typed contracts and SDK discovery without a Telegram request |
| account_profile | network/account; verified native own profile and Premium flag, without phone or credentials |
| account_profile_update | network/account, operation_id and explicit first_name, last_name and/or about; omitted fields preserved |
| profile_color_catalog, profile_background_emojis | network/account; catalog adds kind (message/profile); provider palette IDs, optional light/dark colors, hidden status, boost metadata and suggested custom emoji IDs |
| account_profile_appearance_read, chat_profile_appearance_read | exact own account or registered channel/supergroup; native message/profile palette, emoji status and main tab |
| account_profile_color_set, chat_profile_color_set | operation_id, kind (message/profile), explicit value (color_id/background_emoji_id, or null for default); verified replacement, not a partial patch |
| account_profile_tab_set, chat_profile_tab_set | operation_id, native tab (posts/gifts/media/files/music/voice/links/gifs); verified selected main tab, provider decides eligibility |
| account_profile_music_list | network/account, optional offset/limit; ordered own profile audio document IDs and metadata, native continuation |
| account_profile_music_source | network/account, source (marked_id, message_id, optional saved_peer_id for exact saved/thread context); source audio identity and metadata, not file credentials |
| account_profile_music_set | network/account, operation_id, document_id, present; optional source for a song not yet saved, after_document_id for ordering; omit anchor to put first; remove selects only document ID |
| account_authorizations_list | network/account, kind (session/web/passkey); native inventory, scoped authorization_ref, no raw selectors, IP addresses or credential data |
| account_authorization_set | network/account, operation_id, session authorization_ref and explicit confirmed=true / encrypted_requests_disabled / call_requests_disabled patch; native readback |
| account_authorization_revoke | network/account, operation_id, kind, exact authorization_ref; revoke one other session, web login or passkey and verify absence |
| account_security_read | network/account; two-step verification and recovery status, no password, email address, hint or SRP material |
| account_content_policy_read | network/account; native sensitive-content state and provider change eligibility (inspection only) |
| account_terms_read | network/account; pending native terms, expiry, text, projected entities, age/popup metadata and digest reference; never accepts terms or deletes an account |
| account_paid_reaction_privacy_read | network/account; actual native default/anonymous/explicit peer privacy, scoped by effective grant; no Stars transfer |
| contacts_ids_read | network/account; native contact ID vector aggregated by marked ID, explicit zero/unresolved count; no phone resolution |
| contacts_statuses_read | network/account; native accessible contact statuses, privacy-preserving approximate or unknown states and exact native timestamps when available |
| contact_requirements_read | network/account, explicit distinct positive peer_ids; position-correlated native none/Premium/paid-message requirement; does not send or prove delivery |
| account_privacy_read | network/account, key; ordered native rule vector and exact marked peer exceptions, completeness |
| account_privacy_set | network/account, operation_id, key, rules (complete ordered vector of kind and peer_ids where applicable); verified replacement, not a merge |
| account_global_privacy_read, account_global_privacy_set | network/account; set adds operation_id and explicit native field patches (including nested disallowed_gifts and noncontact_peers_paid_stars) |
| account_notification_read, account_notification_set | network/account, category (users/chats/broadcasts); set adds operation_id and value (native notification patch) |
| account_notification_exceptions | network/account, optional category, compare_sound and compare_stories (default true); native peer/topic exceptions with scoped authority and completeness |
| account_default_reaction_read, account_default_reaction_set | network/account; native quick reaction from provider configuration (null if not supplied); set adds operation_id and explicit reaction (emoji or custom_emoji) |
| account_reaction_notifications_read, account_reaction_notifications_set | network/account; message, story and non-anonymous poll-vote audiences, previews and sound; set adds operation_id and explicit value patch (messages/stories/poll_votes: all/contacts/off; show_previews; sound: default/none/native ringtone document ID) |
| top_peers_read | network/account, category, optional offset/limit; provider page, enabled state and completeness, filtered by effective peer grant |
| saved_dialogs_list | network/account, optional offset/limit, pinned_only; native Saved Messages source buckets and pinned order |
| saved_dialog_read, saved_history | network/account, exact saved_peer_id; history adds limit/before_id |
| saved_search | network/account, saved_peer_id, optional query/filter/tags, limit/before_id; search within one saved bucket |
| saved_dialog_pin, saved_dialog_order | network/account, operation_id; pin uses saved_peer_id and pinned; order uses full current pinned peer_ids |
| saved_dialog_clear | network/account, operation_id, saved_peer_id, optional max_id (omitted anchors to observed top); delete saved copies only |
| saved_tags_read, saved_tag_recommendations | network/account, optional saved_peer_id for tag inventory; native tag names/counts or recommended reactions |
| saved_tag_title_set, saved_message_tags_set | network/account, operation_id; title uses reaction and title (null/empty clears), message tags use saved_peer_id, message_id and exact emoji/custom-emoji tags |
| top_peers_set, top_peer_reset | network/account, operation_id; set accepts enabled boolean; reset accepts category and exact marked_id, verifies zero or absence in a complete native inventory |
| account_autodownload_read, account_autodownload_set | network/account; native low/medium/high client presets; set adds operation_id, preset and explicit typed value patch |
| account_status_read, account_status_set | network/account; transient own presence representation and native timestamps; set adds operation_id and offline boolean |
| account_preference_read, account_preference_set | network/account, field (contact_signup_silent, default_history_ttl_seconds, account_ttl_days, authorization_ttl_days); set adds operation_id and typed value |
| account_usernames_read | network/account; editable username, collectible usernames, active order |
| account_username_check | network/account, username; native availability, not acquisition |
| account_username_set | network/account, operation_id, username (empty removes editable username) |
| account_username_toggle | network/account, operation_id, associated collectible username, active |
| account_username_order | network/account, operation_id, order (exact complete active username inventory) |
| close_friends_read, close_friends_set | network/account; read contact flags; set adds operation_id and explicit peer_ids (complete replacement, empty clears) |
| folder_list | network/account; native custom/shared folder IDs, order, tags and permitted explicit peers |
| folder_set | network/account, operation_id, positive folder_id, explicit title/title_entities, peer lists, filters, icon/color and title animation options; create or patch |
| folder_delete | network/account, operation_id, folder_id; delete filter only, not chats |
| folder_order | network/account, operation_id, ordered folder_ids, including provider default ID 0 when present |
| folder_tags_set | network/account, operation_id, enabled |
| folder_invites_list | network/account, folder_id; native exported invitation metadata and digest references |
| folder_invite_link | network/account, folder_id, invite_ref; explicit private-link retrieval, direct only |
| folder_invite_inspect | network/account, invite_slug (native slug or Telegram addlist link); available/already imported peers |
| folder_invite_export | network/account, operation_id, folder_id, title (optional), peer_ids; native export may migrate selected basic groups |
| folder_invite_edit, folder_invite_delete | network/account, operation_id, folder_id, invite_ref; edit explicit title and/or peer_ids, or revoke exact link |
| folder_invite_join | network/account, operation_id, invite_slug, explicit peer_ids; import folder and selected memberships |
| folder_invite_join_reference | network/account, operation_id, source_account, source_folder_id, invite_ref, explicit peer_ids; same-network import using an authorized source invite |
| folder_updates_read | network/account, folder_id; native pending additions |
| folder_updates_join, folder_updates_hide | network/account, operation_id, folder_id; join explicit peer_ids or dismiss pending additions without joining |
| folder_leave_suggestions | network/account, folder_id; native suggested peers to leave, no effect |
| folder_leave | network/account, operation_id, folder_id, explicit peer_ids; delete imported folder and leave only specified peers (empty keeps memberships) |
| block_list | network/account, kind (main/stories), optional offset/limit; native blocklist page and completeness |
| block_read | network/account, kind (main/stories), exact marked_id; actual selected-peer block state |
| block_set | network/account, operation_id, kind (main/stories), exact marked_id, blocked boolean; verified single-peer block/unblock |
| contacts_list | network/account; verified contact snapshot with explicit completeness |
| contact_add, contact_remove | network/account, operation_id, exact positive marked_id; add/rename requires first_name, optional last_name, without phone import |
| contact_note_read, contact_note_set | network/account, exact positive marked_id; private formatted note; set adds operation_id, text (empty clears), optional typed UTF-16 entities (omitted means no explicit formatting), requires an existing contact |
| invite_inspect, invite_join | network/account, invite_hash (private hash or Telegram invite link); join additionally requires operation_id |
| invite_join_reference | network/account, operation_id, source_account, source_target, invite_ref and optional admin_id; use exact native invitation from an authorized chat on the same network without handling the private link manually |
| account_operation, account_operation_list | network/account; original operation_id or optional outcome/action/time/offset/limit filters |
| peer_history | network/account, exact marked_id, optional limit and before_id; read without registering a target |
| target_list | explicit network/account; configured target metadata and effective account authority |
| peer_discover | explicit network/account, optional folder, limit, query and after; enumerate actual native dialogs under an opted-in grant |
| peer_resolve | network/account, exactly one marked_id or public username; verify the native peer, no local change |
| peer_associate | network/account, exact marked_id; reuse or create its stable local association, no provider mutation |
| target_prepare, target_update, target_remove | live dedicated target registration transactions with stable operation IDs; see [lifecycle](LIFECYCLE.md#ai-assisted-dedicated-target-provisioning) |
| target_reconcile | original creation/rotation operation ID; verify retained credentials without repeating a provider mutation |
| identity | none; connects/reuses the session and resolves the selected peer |
| history | optional positive limit, before_id and topic_id (native forum thread) |
| dialog_peer_settings_read | native action-bar/trust metadata, private call/voice/privacy and protection origin, TTL and translation-popup preference |
| dialog_private_configure | operation_id, field (translations_disabled or ttl_period), typed value; exact native private-dialog readback |
| dialog_contact_bar_dismiss | operation_id; dismiss report/contact action bar explicitly; no report/block/add/share; verifies disappearance of contact-bar flags |
| dialog_read | native scoped dialog state, notifications, read pointers and draft; Community returns its own pin and notification state |
| dialog_configure | operation_id, field (archived/pinned/unread_mark/notifications), boolean or explicit notification patch |
| dialog_read_history | operation_id, optional max_id; mark through at most the observed latest message, verify read pointer |
| dialog_draft_set | operation_id, text (empty clears), optional entities, same-peer reply_to, no_webpage; replace native text draft |
| membership_read | read the selected account's actual group/channel/Community membership and role; unknown is not absence |
| membership_join, membership_leave | operation_id; ordinary verified channel/supergroup join or channel/group leave; durable result and actual readback |
| chat_create | network/account, operation_id, kind (basic_group/supergroup/broadcast/forum), title; about for non-basic creation, explicit initial_member_ids for basic groups |
| chat_inspect | exact native group/channel metadata and creator/forum evidence |
| chat_configure | operation_id, field, typed value; see native chat settings below |
| chat_usernames_read / chat_username_check | Editable/collectible native channel/supergroup username inventory; check exact requested name without assigning it |
| chat_username_toggle / chat_username_order | operation_id, username and active boolean or exact active username order; verify native inventory while preserving omitted aliases |
| chat_photo_read / chat_photo_history | Current native photo/video ID, or ordinary group/channel photo service messages with limit and before_id |
| chat_photo_upload | operation_id, filename, content_base64 or same-peer scoped artifact, kind (photo/video), optional video_start_ts for video |
| chat_photo_select | operation_id, exact same-chat historical photo service message_id; reselect that native photo, not an arbitrary file reference; returns source and current photo IDs, which may differ |
| chat_photo_clear | operation_id, optional exact current photo_id compare-and-clear; does not delete historical photo messages |
| chat_reactions_set | operation_id, optional policy (none/all/some), reactions_limit and paid_enabled; patch explicit fields |
| chat_convert | operation_id, kind (supergroup/gigagroup); one-way native conversion with exact destination identity |
| chat_links | native marked peer references for discussion, migration, Community and monoforum relations |
| chat_discussion_set | operation_id, group_id (marked supergroup ID or null to unlink); verify both endpoints and former counterparts |
| chat_direct_messages_read | verified direct-message availability, linked monoforum and configured price |
| chat_direct_messages_set | operation_id, enabled, price_stars; configure the broadcast channel's direct messages, not a Stars purchase |
| monoforum_list | optional offset/limit; native monoforum user-thread dialogs |
| monoforum_read | exact thread_peer_id (positive user ID); native dialog state |
| monoforum_history | thread_peer_id, optional limit/before_id; exact saved-peer message history and continuation |
| monoforum_read_history | operation_id, thread_peer_id, optional max_id; verify inbound read pointer |
| monoforum_draft_set | operation_id, thread_peer_id, text, optional reply_to and entities; verify native draft, empty text clears it |
| monoforum_unread_set | operation_id, thread_peer_id, unread; verify native unread mark |
| community_list | account scope; actual joined Communities and completeness |
| community_inspect | native Community metadata, role, linked peers and visibility |
| community_create | operation_id, title, optional about/hidden; create Community around the selected chat, verify new peer |
| community_collapsed_set | operation_id, collapsed; account-local display state |
| community_configure | operation_id, field (title/about/manage_linked_peers_admin_only), typed value; preserve other native restrictions |
| community_participant_ban_set | operation_id, participant_id, banned; verify native moderation, detached creator chats and removed memberships; unban does not restore those effects |
| community_requests_decide | operation_id, approve; decide the verified initial pending-link snapshot, retain per-peer outcomes, do not decide later arrivals |
| community_link_requests | optional offset/limit; exact pending peer-link request inventory |
| community_link_set | operation_id, marked_id, state (visible/hidden/deleted); native link effect or pending approval |
| community_request_decide | operation_id, marked_id, approve; verify exact pending request decision |
| community_participant_chats | participant_id (marked peer ID); native created/joined chats for that participant |
| Community photos | The same chat_photo_read/upload/clear contracts use the exact Community snapshot; ordinary message-history selection is not a Community operation |
| topic_list | optional query, offset and limit; native topic pagination |
| topic_read | exact topic_id; active/deleted state and available account-specific read pointers, notifications and draft scoped to the selected peer |
| topic_create | operation_id, title, optional icon_color/icon_emoji_id; verified native topic ID |
| topic_edit | operation_id, topic_id; explicit title/icon_emoji_id/closed/hidden patch |
| topic_pin | operation_id, topic_id, pinned boolean |
| topic_notifications_set | operation_id, topic_id, typed notifications patch (same fields as dialog_configure notifications) |
| topic_draft_set | operation_id, topic_id, text, optional entities/reply_to/no_webpage; empty text without explicit reply clears the text draft |
| topic_read_history | operation_id, topic_id, optional max_id; advance the inbound read pointer through at most the observed topic top |
| topic_delete | operation_id, topic_id; explicitly delete topic and history, verified deleted state |
| invite_admin_owners | native administrators with active and revoked invite counts |
| invite_admin_list | optional admin_id (default self), revoked, offset, limit; verified metadata and digest references |
| invite_admin_importers | invite_ref, optional admin_id/revoked, mode (joined/pending/expired_subscription), offset/limit; exact native invite importer history |
| invite_admin_link | invite_ref, optional admin_id/revoked; explicitly return the matching private link without operation or scenario evidence |
| invite_admin_create | operation_id; optional title/request_needed/usage_limit/expires_at (timezone-aware timestamp or never) |
| invite_admin_edit | operation_id, invite_ref, optional admin_id/revoked and explicit settings; verify readback |
| invite_admin_revoke | operation_id, invite_ref, optional admin_id/revoked; verify revocation and provider replacement if any |
| invite_admin_delete | operation_id, exact revoked invite_ref and optional admin_id; verify absence from revoked inventory |
| invite_admin_clear_revoked | operation_id, optional admin_id; delete all revoked invites of that administrator and verify empty revoked inventory |
| participant_request_list | optional offset/limit; native pending requests |
| participant_request_decide | operation_id, positive participant_id, approve; verify request absence and actual membership |
| participant_invite | operation_id, positive participant_id, optional basic-group history_limit; verify membership |
| participant_remove | operation_id, positive participant_id; verify removal without intentional permanent ban or history revocation |
| participant_restrictions_set | operation_id, marked participant_id, rights patch, optional until_date (timezone-aware timestamp or forever); verified individual restrictions |
| participant_read | participant_id (exact marked identity); native membership, role and rights |
| participant_list | optional mode (recent/admins/search/restricted/kicked), query, offset and limit; provider pagination and explicit partial evidence |
| participant_admin_set | operation_id, positive participant_id, is_admin; optional native rights patch and rank for channels/supergroups; readback compares effective MTProto rights (implied `other`), all concrete rights and exact rank |
| checkpoint | none; resolve the target and return the current scoped event cursor |
| wait_event | after (exclusive cursor), match and/or predicate, finite nonnegative timeout_seconds |
| diagnostics | none; read local session/cache, historical association, cursor and observation-failure evidence without connecting |
| events | optional after (sequence cursor), positive limit; local peer observations |
| account_checkpoint | network/account; verify account and return local account event cursor |
| account_events, account_event_search | network/account, after/limit; search additionally accepts match/predicate and returns continuation |
| account_wait_event | network/account, after, match and/or predicate, timeout_seconds; wait in own-account stream |
| observation_recover, account_observation_recover | selected peer or network/account respectively; request native SDK difference catch-up, return local cursor before/after and explicit incomplete status |
| account_diagnostics | network/account; local connection, verified binding status, cursor and safe observation failures |
| send | caller-generated operation_id, text, optional reply_to, entities and topic_id |
| forward_messages | operation_id, source_target, ordered distinct message_ids, optional mode (forward or copy), source_topic_id and destination topic_id; exact native acknowledgement and destination readback |
| edit_message | operation_id, message_id, text, optional entities; exact outgoing message |
| delete_message | operation_id, message_id, explicit revoke boolean; exact outgoing message |
| send_media | operation_id, filename, exactly one of content_base64 or artifact; optional caption, entities, force_document, reply_to, voice_note, video_note, supports_streaming, mime_type, expected_kind, audio_metadata, topic_id |
| send_album | operation_id, files (ordered media items with filename and content_base64 or artifact and optional caption/entities/expected_kind), optional force_document, reply_to, supports_streaming, topic_id |
| send_payload | operation_id, typed contact, location, venue, live_location or dice payload; optional reply_to and topic_id; exact request-button reference for contact/static location |
| live_location_edit / live_location_stop | exact outgoing message and existing peer/topic/thread route, explicit coordinates for edit, verified native readback |
| download_media | message_id, optional include_content (default true), topic_id or thread_peer_id; actual bytes or digest-only evidence |
| download_artifact | message_id, optional topic_id or thread_peer_id; exact native download to private scoped storage, metadata and artifact reference |
| artifact_put | artifact reference, offset, content_base64 chunk, optional topic_id or thread_peer_id; resume or replay exact bytes |
| artifact_info | artifact reference, optional topic_id or thread_peer_id; sealed/partial/missing status, received size |
| artifact_read | artifact reference, optional offset/length and topic_id or thread_peer_id; chunk, digest, next_offset, eof |
| artifact_list | optional after, limit, modified_before and topic_id or thread_peer_id; page of scoped local artifact metadata |
| artifact_delete | artifact reference, optional topic_id or thread_peer_id; explicitly remove local bytes only |
| event_search | after, limit, optional exact match and/or typed predicate; paginated historical observations |
| operation_list | optional outcome, action, updated_before, offset/limit; durable operation summaries |
| click | operation_id, message_id, row, column, exactly one current callback_key or button_key, optional topic_id or thread_peer_id |
| operation | operation_id; inspect a previous result without sending |

Editable username changes continue through `chat_configure(field="username")`
and compare the editable alias rather than the first active collectible alias.
Account/chat username operations share the verified inventory and preserve
omitted aliases. Photo uploads share scoped artifact and native file handling.
Verify the exact returned photo against the full current chat/Community
snapshot; retain the acknowledged ID and source digest for recovery.
Clearing the current photo does not delete historical service messages.
Historical selection uses a native same-chat service message, not an arbitrary
file reference. The native setter may copy a historical photo to a new ID.
Selection proves the exact request, acknowledged current ID and fresh snapshot,
not byte identity with the source; source_message_id, source_photo_id and
identity_preserved distinguish this case. Community current-photo operations use its distinct snapshot;
the ordinary history path does not apply to a Community.

Native bot deep links use Telegram's StartBot operation rather than
simulating a typed command. For a group, select the group and an explicit
configured source bot (the ordinary membership workflow is separate).
The native acknowledgement and exact sender message readback establish the
command. Telegram may return only /start without echoing the parameter;
parameter_echoed and parameter_verification distinguish the actual
sender-side evidence. bot_receipt_verified is false unless a separate
bot-side observation is obtained; no claim about the bot's handling. Use synthetic start
parameters for testing: ordinary message history and scenario fixtures
can contain the actual command even though operation evidence uses its digest.

Reply-keyboard sends use the native Bot API reply markup. The returned
message does not echo a reply keyboard; inspect the recipient's native
history for the actual button and its exact button_key. To share peers,
explicitly choose existing marked identities and use the observed request
button, including its message ID, row and column. Native quantity/type
criteria apply; Telegram decides the remaining membership and administrator
eligibility. Requesting admin rights can affect the selected chat; the
operation never independently changes rights or automatically creates bots.
A confirmed selection proves the service message, not arbitrary subsequent
bot access. Peer selections and service observations use existing authority
for every selected ID.

Previously resolved configured targets receive peer observations. Call identity
to establish observation; history and mutations also connect/resolve as needed.
The same Event Journal stores normal message/edit/correlated deletion evidence,
and an explicit native Raw observer for participant/role/rights changes, join
requests, read pointers and contents, dialog pin/unread/folder, notifications,
draft change, reaction/poll aggregates, typing, peer changes and service-message
metadata. Topic and saved-peer thread identifiers are retained when native.
Unscoped poll/read receipts are not guessed by numeric message/poll IDs.
Ordinary messages are not duplicated by the Raw observer. Privacy updates,
new authorization notices, own profile changes, account notification defaults,
folder/order invalidations and exposed gap signals are recorded on a separate
account scope in the same journal, without raw privacy exception lists, phone
numbers, authorization hashes, invitation secrets or raw service payloads.
Account observations use the selected enrolled actor, never another target.
Native request-peer service observations retain the request ID and exact selected marked IDs under the same peer grants; names/photos from the service payload are not exported.
The same cursor, retention, predicate, timeout and durable scenario machinery
serves both streams. Existing peer grants apply to explicit participant/thread
and migration/Community identities in returned events and retained scenario evidence.
Event pages continue across filtered entries; a provider cursor is metadata,
not the local sequence or a completeness claim.
Callback correlation keys
include the verified network, user, bot/chat, message ID, position, label and
callback data. They are correlation values, not authorization tokens; obtain
a fresh key from history when a previously observed keyboard is stale.
After reconnect, use actual history and relevant authoritative state reads to reconcile missing/uncertain events. observation_recover/account_observation_recover explicitly request Telethon's native catch_up; the SDK queues a difference fetch, so the returned before/after local cursors and complete=false are not proof that all provider updates have arrived. Native gap signals are retained if delivered by the SDK; absence of such a signal does not establish a gap-free stream.
An actual incompatible network, user or bot identity detected during
verification invalidates its durable binding immediately, before any
asynchronous cleanup. Historical evidence for that association requires
verification of the original identity again; mere disconnection or transport
failure does not invalidate it. If native disconnect also fails, the original
verification error is retained with a separate cleanup error. The unverified
client is detached from live observation; another native client for the same
session is not opened until the previous disconnect completes. A subsequent
live request can finish or retry that cleanup (not a Telegram mutation).
Ordinary inline callbacks and plain-text reply keyboard buttons are actionable.
Contact/location request buttons can be answered using explicitly supplied
synthetic data with send_payload and an exact current button reference.
Other keyboard kinds may expose metadata but are not automatically activated;
the unsupported action returns a structured failure. URL/Mini App activation
belongs to an explicit browser/client workflow, not click. Live enrollment, expanded message/media actions and multi-account
network qualification require
separate actual provider evidence.

### Native reaction preferences, frequent peers and contact notes

The default quick reaction uses Telegram's `help.getConfig` and
`messages.setDefaultReaction` ([native reaction documentation](https://core.telegram.org/api/reactions)).
Missing configuration is not a guessed default. Reaction notifications use
`account.getReactionsNotifySettings` / `account.setReactionsNotifySettings`
([native schema](https://core.telegram.org/constructor/reactionsNotifySettings)).
Only the supplied fields are patched; omitted audiences and platform-local
sound data remain unchanged. Native sound and audience fingerprints provide
readback evidence without exporting opaque sound payloads. `account_config_changed`
is an invalidation signal, not proof of a particular reaction setting.

Frequent-peer categories and rating state use Telegram's
[contacts top-peer methods](https://core.telegram.org/api/top-rating).
Pagination follows provider count and offset, not the number of rows visible
under a narrower grant. An unavailable category or incomplete page is not
proof of absence. Reset targets one exact peer/category; disabling ratings
is an account-wide action and can discard previous ratings, not an ordinary
reversible fixture change. The methods do not remove contacts or history.

Private contact notes use [Telegram's native contact note API](https://core.telegram.org/api/contacts).
Explicit reads return the selected authorized note and formatted entities.
Updates replace or clear the note, never implicitly add a contact or share
phone details. Mutation intent, acknowledgement and outcome retain hashes,
entity count and affected peer IDs rather than note text. Scenario inputs
and results, if explicitly used with these methods, remain subject to the
existing private scenario storage and retention contract. Readback compares
the native text and explicit formatting; scoped related identity and
same-operation replay checks apply. A native acknowledgement without matching
readback remains outcome_unknown.


### Native account privacy and contact admission

The native contact-ID vector distinguishes zero (unresolved, which can mean
no Telegram account or a hidden association) from a known marked user ID.
Repeated known IDs are counted, not treated as distinct users. Contact
status reads cover only provider-accessible contacts; approximate or unknown
statuses are not converted into precise activity. Custom peer grants filter
the returned identity rows and indicate partial selection.

For explicit known users, the native requirements vector is correlated to
the original input order. It distinguishes no reported admission requirement,
Premium and paid-message requirements, without sending a message, importing
a contact or authorizing a charge. A result of none is not proof that a send
will succeed. Native account consent/content-policy and default paid-reaction
privacy are read-only observations; missing native privacy updates are not
interpreted as default. Terms are never accepted implicitly.

Private dialog reads use a verified full-user snapshot; group/channel action
bars use the exact native peer request. Provider protection ownership flags
are separate, as are blocked/voice/call/read-date/trust flags. Private
management links, phone-derived data and unrelated join-request names are
not returned. Native translation-popup preference is not translation
execution. Private history TTL is in seconds; a change affects the provider's
future automatic expiration behavior, not a bulk deletion request. Dismissing
a report/contact bar is explicit, may not be reversible and does not submit
a report, block, add a contact or share phone information. Native safety
notices remain distinct.

Account/contact/peer-setting and paid-reaction privacy update events
invalidate snapshots without including raw URLs, phone values or selected
identities outside a peer grant. In accordance with Telegram's native
[content protection](https://core.telegram.org/api/content-protection),
protected attachment downloads (including digest-only downloads and artifact
captures) and new profile-music publication from protected messages are
rejected before obtaining bytes or submitting a save. Message flags, fresh
group/channel flags and full-user private-chat protection flags are checked;
metadata reads do not acquire file bytes. Telegram does not support
chat-wide private protection with bots or self, but their protected
message-level flags still apply. Existing profile music can still be
reordered or removed from its native inventory.

### Native profile appearance and music

The [accent color catalog](https://core.telegram.org/api/colors) supplies
palette IDs, not RGB values for use as IDs. Missing light/dark palette
vectors remain absent (including provider-defined default palettes); no
invented colors, fixed boost table or Premium purchase. A color setter
replaces only the selected message/profile palette and background emoji.
Null selects the provider default. Collectible profile status and a
custom profile pattern are mutually exclusive in Telegram: replacing a
collectible status with a custom profile color can remove that status.
The result reports the previous status and actual readback when it
changes. Existing emoji-status methods handle collectible selection.
Read the current appearance before selecting a replacement. All palette
and tab eligibility remains with Telegram. A missing main_tab is not an
explicitly selected tab; the native setter accepts a concrete tab only.

[Profile music](https://core.telegram.org/api/profile#music) is an ordered
list of native audio documents, not voice messages, local filenames or
arbitrary upload URLs. Inspect an exact existing authorized source
message to obtain its document_id. Add that document using the same
source selection, or move/remove an already saved song by document ID.
The source peer and, when applicable, Saved Messages/Monoforum context
must match and satisfy the existing peer grant. Native InputDocument
credentials are resolved inside the enrolled session, never returned.
An explicit after_document_id must already be in the profile inventory;
omitting it places the song first. Both Main and Test acknowledged a
new song with a native after_id without inserting it. For a new anchored
song the operation first adds it at the top, verifies the complete
intermediate order, then moves that existing song after the anchor and
verifies the final order. Both transitions share one operation ID and
retain phase evidence; a later rejection cannot undo the verified first
effect or trigger blind replay. The operation preserves unrelated songs
and never deletes the original message. Provider acknowledgements alone do not establish effect.
An incomplete or moving native inventory is not used as proof of order.
Profile visibility continues to follow the existing saved_music native
privacy rules. A source song can be made available to people who can view
that profile; select only content intended for that purpose.

For single native media files, including scheduled and Quick Reply media,
optional audio_metadata supplies known duration (integer seconds) and
optional title/performer as DocumentAttributeAudio. It works without an
optional media metadata parser and does not change previous requests
when omitted. The supplied fields and actual audio/voice kind are
verified against provider readback; a mismatch is not a confirmed send.
It is not a transcoder or automatic audio metadata detector.

### Saved Messages organization

[Native Saved Messages](https://core.telegram.org/api/saved-messages)
use the verified account as the parent of stored copies and the separate
`saved_peer_id` as the source-bucket identity. They are not Monoforum
topics or the original dialog. Direct-to-self and documented legacy
forward-source derivation are distinguished from the explicit native
saved-peer field; Telegram's anonymous-source bucket is not a recovered
original identity. Native peer references are resolved through the
enrolled session, without guessing access hashes.

List pinned order separately from unpinned date/ID/peer pagination.
`offset` counts native rows including any rows hidden by Custom Access;
`next_offset` is a native traversal position, not visible-row count.
Incomplete/moving inventories are reported as incomplete, and the
existing peer grant filters returned bucket identities. Exact history
and search verify the saved parent and source independently; a message
from a different bucket or Monoforum is not accepted as evidence.
`saved_dialog_order` reorders the complete currently pinned inventory;
pin/unpin uses its own explicit operation. Neither affects original
dialog pins. All readback and retained effects reuse the shared
account operation journal and effective authority.

`saved_dialog_clear` deletes only saved copies through a fixed upper
message ID (the observed top if omitted, or the smaller explicit bound).
Native continuation acknowledgements are retained and bounded absence
must be verified; an interrupted partial deletion is not retried using a
new operation ID or reported as rejected-with-no-effect. Original chat
history is not modified. Use explicit exact-message deletion on an
ordinary self target when deleting only one selected saved copy.
Do not use bulk clear to remove unrelated test history.

Tags are native reactions with the provider's `reactions_as_tags`
flag, not legacy ordinary reactions. The tagged-message setter does not
implicitly clear legacy reactions; use an explicit ordinary reaction
clear before converting such a message. Premium eligibility and
provider limits are decided by Telegram; no purchase is initiated.
Tag-name mutations verify the requested title and retain its digest
rather than title text in the direct operation record. Native
`saved_dialog_pin_changed`, `saved_dialog_order_changed` and
`saved_reaction_tags_changed` observations invalidate the relevant
inventory but do not prove a mutation. Query exact current state.
The ordinary configured self target and all existing native
Forward/Copy contracts remain available.

## Configured authority

Each account may optionally have an `ai_access` object with
`mode` equal to `full_management`, `custom_access`, or `read_only`.
Omitting it preserves the existing registered-target/provisioning model.
Custom access takes an explicit `methods` array of supported public
method names and optional `peer_ids` array of marked Telegram identities.
Omitting peer_ids (or null) means account-wide; an empty array selects
no peers. For example, in an authorized account's private configuration:

```json
"ai_access": {"mode":"custom_access","methods":["history","identity","forward_messages"],"peer_ids":[123456,-1001234567891]}
```

These are synthetic IDs. Telyx checks the same effective grant in
Core for delegated CLI/API/MCP requests and each scoped scenario step.
For Forward/Copy both peers must be authorized. Read-only authority permits
read contracts and read-only scenarios, not provider mutations. The local
operator transport is separate from delegated requests but shares the
session owner and registry. A request body cannot select a trusted caller
role. A process able to execute arbitrary code as the state-directory owner
has administrative OS access; these application grants do not sandbox that
process. Protect the owner and its sockets, and expose only the intended
delegated transport to external clients.

A grant change takes effect for pending read results and undispatched
effects, including operations waiting for a resource lock or preparing
provider content. Multi-page event reads and searches restart from the
requested cursor within their original upper cursor if the effective
grant changes while scanning. Direct and nested observation waits recheck
current scope and method at the child-task result handoff, including
timeout diagnostics, and recheck related authority for matching events
without restarting the original wait budget. New backend assertion results
and nested scenario reads are reauthorized before becoming durable evidence;
already recorded scenario evidence retains its historical-access contract.
Multi-step BotFather conversations recheck the grant before sending
their next request. User message mutations targeting the resolved
BotFather chat, including native delivery options, share its verified
actor/network conversation lock; unrelated chats remain independent. An effect already submitted to Telegram
cannot be revoked locally: retain its acknowledgement/readback and durable
operation identity. A stopped partial conversation or a reserved operation
without a confirmed effect follows the existing uncertain-outcome contract;
restoring access does not implicitly repeat that operation.

`peer_discover` enumerates verified native identities and handles mixed
Dialog/Community pages. It filters selected peer IDs, returns `complete`
explicitly and reports verified partial results when no valid native
continuation can be established. An optional limit bounds the caller's
requested results, not the total provider traversal. It does not join,
register or imply access to a discovered peer. Search matches visible identity/name/username/type. Continue using the
returned `next_after` marked identity with the same filter and account;
the next request traverses the current provider dialogs, not a frozen
snapshot. A missing cursor or unavailable native continuation is explicit
incomplete evidence, not an empty complete page.

Use `peer_resolve` for an exact ID or public username, then
`peer_associate` with the verified numeric ID, including for a previously
unregistered user, bot or chat. The existing registry reuses a matching
identity or automatically assigns a stable local alias. Repeat that exact
ID after an uncertain local response; no implicit join, credential
allocation or provider mutation occurs. Private access hashes are never
returned. ID-only bot associations are unmanaged and have no Bot API token.

Account settings use the authenticated selected actor and exact native readback.
Session, Web Login and passkey inventories expose scoped authorization_ref
values derived from native selectors in the selected account/network context.
The current session can use a zero selector on different authorizations;
its opaque reference also binds the actual native authorization identifier
and owned physical session file. Refresh the inventory after replacement
or relocation; a reference to a previous current session must not address
the new session. The raw native identifier/key material is never returned.
These references are selectors, not credentials or authority. A mutation
resolves the reference again against the complete current native inventory.
Session confirmation and call/encrypted-chat flags patch only requested fields.
Exact other-session, web-login and passkey revocations verify removal using
the original connection. Current-session logout is a distinct lifecycle
that must reconcile local enrollment; revocation does not silently log out
the active Core. Missing references do not establish a previously confirmed
revocation: recover the original operation ID. Web Login related bot IDs use
the existing peer grant on live reads, mutations and retained evidence.
Two-step verification inspection projects configuration flags and pending reset
date only, never password/SRP challenge data, hint or email pattern. Passkey
enrollment/authentication requires an official Telegram client; the provider
currently requires the telegram.org relying-party identity and does not
support unofficial app passkeys ([provider documentation](https://core.telegram.org/api/passkeys)).
The private Core current-session logout lifecycle is documented in
[LIFECYCLE.md](LIFECYCLE.md#current-session-logout). It is not a delegated
MCP/CLI/scenario action, and guided Terminal integration is not yet enabled.
Password/recovery change and other human authentication journeys remain
separate workflows; the provider's native restrictions apply.
Privacy rules preserve rule-vector order; user exceptions use positive IDs and
chat-participant exceptions use exact marked chat/channel IDs. Supported keys
are status_timestamp, chat_invite, phone_call, phone_p2p, forwards,
profile_photo, phone_number, added_by_phone, voice_messages, about, birthday,
star_gifts_auto_save, no_paid_messages and saved_music. Use capabilities for
the typed rule schema. A filtered or incomplete inventory is not a complete
replacement vector; the native response must resolve every chat exception
unambiguously before replacement. The existing peer grant must cover both
added and removed exceptions. Global privacy and notification changes patch
explicit fields and retain omitted values; category notifications use the same
typed notification patch as dialogs and forum topics. Notification exceptions
return exact marked peer/topic identities, filtered by the configured peer grant.
The native [media autodownload presets](https://core.telegram.org/method/account.getAutoDownloadSettings)
are account-synced client preferences, not limits on Telyx's file transfers.
Patch one low/medium/high preset and verify the selected preset and preservation
of the others. Own presence is transient: read the provider status/timestamp,
request online or offline, and verify the native representation. It is not
the Core connection state or a guarantee about future client activity.
For notification, presence and autodownload mutations, an accepted native
acknowledgement is retained in journal progress even if the subsequent
readback fails. Inspect the same operation and compare the current state with
the retained request, prior state or sound/preset fingerprints. A provider
rate-limit error includes its retry delay where available; retry the readback
after that delay, not the original write. An explicit default sound and an
inherited sound are not assumed equivalent, even if the provider normalizes
the requested value. A mismatch remains an unconfirmed effect.
Account preference durations are native
provider values: default_history_ttl_seconds applies to new chats, whereas
account_ttl_days and authorization_ttl_days concern account/session retention.
These setters do not reset individual sessions. Username availability may be
invalid, occupied or purchase_available, not just a boolean. Editable and
collectible usernames are distinct; activation/order uses an existing associated
collectible or the exact active inventory, without any purchase. Close Friends
replaces the full selected native contact flag set. Both privacy and Close
Friends changes retain affected peer IDs for recovery. The provider decides
entitlement, duration, and other native eligibility.

Ordinary channel/supergroup join and basic-group/channel leave use the
native selected-account membership API with readback and durable operation
IDs. An already-achieved state is a verified no-op; a submitted join request
is `state: pending_approval` with unknown current membership, not a confirmed
join. Inspect membership and the same operation after lost acknowledgement;
do not repeat with a new operation ID merely because delivery is uncertain.
Private invitations are account-scoped: inspect using `invite_inspect`,
then submit `invite_join` with a stable operation ID. A preview is not
proof of membership; a pending approval is not a joined peer. A successful
join requires native readback, and an already-joined result is a verified
no-op. A peer-restricted grant can authorize an invite only when the
provider exposes an allowed exact peer identity. Paid subscription invites
are reported separately; these methods do not purchase subscriptions.
The normalized invite hash is not returned or retained in journal evidence;
only its digest identifies the submitted intent. An interrupted account
operation can be inspected by `account_operation` without a target alias.

Account-scoped profile patches preserve omitted fields (an explicit empty
string is distinct from omission). Contact add/rename and remove use exact
native user identity; they do not import phone numbers or change phone
visibility. Contact absence requires a complete native snapshot.
The main and Stories blocklists are distinct native resources. Use block_list
with next_offset for provider paging, block_read for one exact marked peer,
and block_set for an explicit block/unblock in one list. A partial, repeated
or inconsistent inventory cannot establish absence. These operations use
existing account/peer grants and do not change group moderation rights,
contact membership or the other blocklist. No total-list quota is imposed.
Read-only clients can use `peer_history` with an authorized marked ID without creating
a local association. These reads do not establish a live observation target.

Participant read/list uses native role and rights evidence. For channels
and supergroups the native request window is 200, not a total traversal
cap; use the returned next_offset with the same filter. Basic groups use
their native participant snapshot and support recent/admins listing.
Both the chat and selected participant must be within the effective grant.
Administrator changes preserve unspecified channel rights and rank,
read back actual state, and do not transfer ownership. Basic groups expose
the native boolean admin role rather than a fabricated granular rights
model. Individual invitation/removal and restriction changes use native
member identity and actual readback. A channel kick is two provider effects:
ban, then restore prior individual restrictions. The journal retains
restoration evidence if the second effect is uncertain. Existing bans on
nonmembers are preserved; permanent ban and lifting restrictions are
explicit rights changes. A pending request decision first verifies the exact
request, then checks its absence and resulting membership; unknown snapshots
cannot prove absence.

Group/channel/forum creation is account-scoped. It requires a verified
creation service update and creator/full-chat readback, reports missing
initial invitees separately, and retains the new marked identity if later
readback fails. It does not assume a title uniquely identifies a chat.
Use peer_associate on the verified marked ID before scoped operations.
Chat configuration accepts typed native fields:
- Text: title, about, username (empty username removes the primary username).
- Booleans: no_forwards, join_to_send, join_request, hidden_prehistory,
  participants_hidden, antispam, autotranslation, view_forum_as_messages,
  translations_disabled.
- Seconds: slowmode_seconds and ttl_period (zero disables).
- Count: boosts_unrestrict (provider determines permitted values).
- Boolean patches: signatures (enabled/profiles), forum (enabled/tabs),
  default_restrictions (native ChatBannedRights flags, true restricts).
  Omitted flags are preserved; native dependent flags follow their parent.
The applicable peer and actual provider permissions determine availability;
the tool does not invent allowable slow-mode/TTL choices or membership-size
thresholds. Each setting verifies actual readback.

Reaction settings support the native none/all/some policy, including ordinary
emoji and custom emoji document IDs, an explicit reaction limit and paid-reaction
availability. Omitted settings are preserved; no payment is made. Conversion
uses fresh native migration pointers and reciprocal identity verification:
basic group to supergroup produces a new marked ID, whereas gigagroup conversion
retains the existing marked ID. Neither changes the local association silently.
Use peer_associate for the verified new ID. Conversion is one-way. Discussion
link changes verify both selected peers and displaced counterparts. The existing
peer grant must cover affected peers; uncertain effects retain their evidence.

Community management uses native Community types, joined inventory, collapsed
state, links, pending link requests and participant chat inventory. It does not
pretend a Community is an ordinary group. Community creation is correlated to
the returned native identity and initial linked peer. If the generic SDK
channel lookup fails for an exact marked ID, resolve against the account's
verified native joined-Community inventory; never infer from numeric shape or
title. A pending peer-link
request is distinct from confirmed membership/linkage. Provider pagination
continues without a fixed total cap; missing/repeated continuation evidence is
explicitly partial. Related identities and retained evidence respect configured
grants. Community title/about and linked-peer administration settings retain
other native rights. Participant read/list and admin changes reuse the native
channel participant APIs for Community roles; Community join/leave is not
equated with ordinary chat membership. Native ban/unban uses Community's own
moderation method, checks associated creator/joined chats and verifies the
resulting link/membership effects. Unban does not implicitly restore removed
links or memberships. Bulk approval/decline operates on a verified initial
pending snapshot, records each confirmed effect and leaves new arrivals
untouched. A partial result retains the original operation ID and must not be
blindly resubmitted. Bot and channel link changes verify reciprocal identities
including displaced Communities. Community dialogs expose native pin and
notifications; ordinary independent history/draft/archive/unread settings are
not fabricated for Community. Provider eligibility and authenticated-client
qualification remain subject to native availability.

Channel direct messages use a distinct monoforum entity. Configure or inspect
availability and price through the broadcast channel; verify its reciprocal
monoforum link. A disabled direct-message channel has no applicable price in
the result. No Stars are spent by these configuration methods. For administrator
user-thread operations, select the verified monoforum association and an
exact thread_peer_id. Native thread identity is the user's saved_peer_id,
not a forum topic/message ID. An ordinary participant has its own user thread
and uses the normal dialog and history RPCs; administrator thread operations
use the parent peer and the selected user. Both roles verify native readback
and honor the configured grants. Native send/reply, media/album/payload,
forward/copy (including source_thread_peer_id), edit/delete, draft, unread,
history, interaction and scheduled creation share the verified route.
Thread read-through is limited to the observed top message, not an arbitrary
future ID. Use send_as_id on send, send_payload, send_media, send_album,
forward_messages, poll_create or scheduled_create for an explicitly eligible
native sender. The exact sender and route are verified. Telegram itself may
persist the explicit choice as the chat default (observed live). Telyx does
not issue an implicit save/restore RPC. Use chat_send_as_read to observe the
stored default and chat_send_as_set for an intentional change; reactions and
poll votes use that native default. Omitting send_as_id leaves sender
selection to Telegram.
Attachment download/capture and current keyboard actions use the same verified
topic or user-thread route. Explicit topic/thread artifact namespaces remain
distinct. An ordinary Monoforum participant's omitted thread resolves to
that participant's own native thread; an administrator selects the exact
user thread. Free suggested posts use the same Monoforum route; see the
interaction contracts below. Actual provider and real-client qualification,
paid effects and remaining rich content are tracked in Issue #22.

Forum topic operations work with native group forums and supported private
bot forums. Use topic_list and topic_read, then topic_create, topic_edit,
topic_pin or topic_delete. The provider's random ID mapping correlates
creation to the exact topic; readback verifies the requested peer and fields.
The provider's documented standalone close/reopen request is handled
automatically inside a single durable topic_edit with per-phase evidence.
Only the native General topic supports hidden/unhidden. Topic deletion
can require multiple provider batches; progress and final deleted state are
recorded. Uncertain operations retain their original identity and are not
blindly repeated. Topic count, pin entitlement and emoji availability are
determined by Telegram, not fixed local quotas. Existing send,
send_payload, send_media, send_album, edit_message, delete_message, history and forward_messages accept optional topic_id;
forward_messages also accepts source_topic_id. The Core verifies native
topic identity before using it, uses the correct reply header (including
the top message ID on nested replies), and verifies exact destination
thread and message. General (ID 1) uses ordinary send semantics.
Positive native thread observations are projected as topic_id; ordinary
non-forum replies are not inferred as topics. Acknowledged message IDs
survive uncertain readback. Omission preserves existing request and
journal fingerprints. Media sends use the installed SDK's upload/attribute
conversion and native SendMedia/SendMultiMedia with the exact topic reply
header. Albums follow the SDK's native batches of ten, without a total
file-count cap; a final singleton uses SendMedia. Every acknowledged ID
is retained across batches and independently verified against the destination
thread, sender, reply, media and caption before confirmation.

The full topic snapshot includes account-specific read pointers, unread
counts, notifications and draft. A native short snapshot explicitly marks
account state unavailable. topic_notifications_set preserves unselected
notification settings, topic_draft_set replaces/clears a text draft using
the thread's routing anchor (separate from an explicit reply), and
topic_read_history advances the inbound read pointer only through the
observed top or requested earlier ID. These share the dialog validation
and durable operation model. Other specialized topic actions and actual
Telegram provider qualification remain tracked.

Dialog and custom folder management use the same selected account and
durable operation model. dialog_configure changes archive, pin, manual
unread marker or explicit notification fields (show_previews, silent,
stories_muted, stories_hide_sender, mute_until as off/forever/aware
timestamp, sound and stories_sound). Sound choices are `default`, `none`,
`inherit` (request omission/inheritance), or a native nonzero saved ringtone
document ID. All three category/peer/topic surfaces use the same native
[notification contract](https://core.telegram.org/api/ringtones). Readback
reports actual per-platform sound kinds, ringtone IDs and fingerprints, never
local platform payloads. Native input has one message and one story sound;
it does not promise independent iOS/Android settings or audible playback.
Verify the requested other-platform choice, including absence for inherit,
and preserve omitted families/flags; explicit provider fanout to the same
requested choice is reported. An unsupported or unconfirmed effect is not
reported as success. Archive is the native
peer-folder 0/1 distinction, not a custom dialog filter. dialog_read_history
updates the inbound read pointer through at most the observed latest
message, not the outbound pointer or unrelated future messages.
dialog_draft_set explicitly replaces the text draft, including any
previous media/effect; empty text without reply clears it. Existing
non-text draft presence is reported; no arbitrary native draft media
editing is claimed. Other mutations do not retain unrelated draft text.

Custom folder methods manage the provider's native filter IDs and
order. folder_set creates or patches an explicit ID, preserving omitted
fields and native shared-filter type. Peer list arguments
(pinned_peer_ids/include_peer_ids/exclude_peer_ids) replace the specified
list; omitted lists are untouched. Existing custom-access peer grants
filter returned references and apply to explicitly selected or removed
peers; a partial projection is indicated. Folder deletion removes
configuration only; it does not delete chats or leave them. Provider
entitlements and quota errors determine actual availability of folder
tags, colors and filter settings; no guessed local count cap.

Shared folders support native invitation export, inventory, explicit title/peer
patch and revoke; normalized invite slugs are represented by SHA-256 references
in results and durable intent, not raw private links. Use folder_invite_link
only for explicit direct retrieval; it is not a Scenario action. Telegram may
convert a selected basic group to a supergroup during export. The original
basic-chat ID and reciprocal migration pointer are verified; the new marked
ID is reported without implicitly rebinding local associations or changing
grants. Provider limits, eligible peers and entitlement determine availability.
folder_invite_inspect distinguishes a new invitation from an already-imported
folder. folder_invite_join imports only the explicit selected peers and verifies
native folder identity, inclusion and actual membership. To automate two-account
setup without copying the private link, use folder_invite_join_reference with
the same-network source_account, source_folder_id, invite_ref and selected
peer_ids. Source identity and grant are checked as well as destination identity
and grant; the private link stays transient in the Core. Import, pending additions
and leave retain their exact related peer evidence for replay and recovery.
folder_updates_read/join/hide expose native pending additions without background
polling. folder_leave_suggestions is informational; folder_leave requires an
explicit peer list, verifies removal and selected membership changes, and does
not request leaving any omitted peers. An empty list removes only the folder.
Uncertain effects are not blindly repeated. Directly supplied private invitation
inputs in Scenario plans follow the existing private local plan storage;
the reference-based workflow avoids retaining the private slug in the plan.
Actual authenticated provider qualification remains separate.

Invite administration uses the selected chat and own or explicitly selected
administrator. List, create, edit and revoke return metadata and SHA-256
references to normalized native links; the links themselves are not stored
as operation or scenario evidence. Use invite_admin_link explicitly to
retrieve a matching private link. Treat that response as private; do not
publish it to shared logs. Link retrieval is a direct method rather than a
durable scenario step. Provider-created replacement links are reported by
reference after verification. Pagination sizes are transport windows, not
total result caps. invite_admin_owners discovers native invite owners;
invite_admin_importers reads the joined/pending/expired-subscription list
for a verified digest reference and returns provider paging evidence without
retaining the raw link. Custom Access filters participant and admin identities
using the existing configured peer grant; an out-of-grant approver is omitted.
A paid subscription invite can be observed; these operations do not purchase
subscriptions. invite_admin_delete removes one exact revoked link;
invite_admin_clear_revoked is the native all-revoked cleanup for the selected
administrator. Active invitations are not revoked or removed implicitly.
The native acknowledgement and verified absence/empty inventory are required
for confirmation; uncertain effects retain the original operation ID.

For a multi-account join, pass the returned invite_ref, source_account
and source_target directly to invite_join_reference on the joining account.
The Core resolves the exact private link in memory and uses the same
native invite import/readback path. Full Management needs no extra
confirmation; Custom Access uses the existing source link-read and
destination action/peer grants. Verified source identity can establish
the exact allowed destination even when a normal invite preview omits
its peer ID. Both accounts must be on the selected network. Pending,
paid and uncertain outcomes remain distinct; no payment is performed.
Neither the link nor its hash text is retained in scenario or operation
evidence (the digest is retained).

Remaining Community lifecycle and linked-chat actions, monoforum interactions,
account/session security and other native capabilities are tracked in Issue #22.

In the trusted local Terminal account editor, choose Full Management,
Custom Access, Read Only, or remove the account-wide grant (registered peers only).
The local operator may change grants against a current registry snapshot
without restarting a running Core; the operator-only compare-and-set route
is not an advertised delegated method. New delegated admissions and
mutation preparation use the current grant; already submitted effects are
not undone. The remaining complete account-wide management and real-network
qualification are tracked in Issue #22, not implied by these contracts.
Full Management includes dedicated bot provisioning; Custom Access selects
the exact operations (including target_prepare, target_update, bot_create,
target_reconcile and target_remove); Read Only does not permit these writes.
A custom fixed peer selection cannot authorize an as-yet unknown new peer.
The private operator remains separate from delegated access.

## Scoped peers

The existing bot target shape remains valid. Register an already accessible,
authorized group or channel explicitly in the same account's targets object.
Use the native marked peer ID (negative basic-group ID or marked channel ID),
with optional username for resolution. For example (illustrative IDs):

```json
{
  "test-group": {"kind":"group","peer_id":-123456},
  "test-supergroup": {"kind":"group","peer_id":-1001234567890},
  "test-channel": {"kind":"channel","peer_id":-1001234567891},
  "test-user": {"kind":"user","peer_id":123456},
  "saved": {"kind":"self","peer_id":654321}
}
```

The resolved native entity must match both the configured ID and kind.
The selected account must be the actual actor for Saved Messages. A positive
ID alone does not establish bot identity. This does not join or create chats. Results distinguish
peer namespace and actual sender identity; existing bot results retain bot_id.
Channel/supergroup deletion events use their native channel namespace.
Peerless basic-group deletion requires prior unambiguous association. Edit
or delete requires an owned outgoing message; ambiguous anonymous/channel
senders need an exact confirmed previous send by this scoped account.
Telegram's channel deletion always revokes for everyone, so an explicit
revoke:false is not silently converted into a remote revoke. Bot lifecycle
methods still require a bot target. Group/channel live qualification is separate
from local synthetic tests. Registration is via private JSON; the existing
interactive menu remains bot-oriented.

## Native Forward and Copy

Use `forward_messages` with a destination scope, a configured source
target on the same selected account/network, distinct positive message IDs,
and a stable operation ID. Forward preserves provider-origin semantics;
copy requests the provider's native drop-author behavior. Protected content
is not circumvented. The Core verifies both peer identities and uses
provider random-ID acknowledgement mappings to verify exact destination
history. Results record native forward headers where observed, with
hidden/unspecified origin distinguished from a known sender. Content
verification compares text, typed entities and native media metadata;
it is not proof of byte-level media equality. Group partition comparison
does not assume identical album IDs. Partial or uncorrelated acknowledgement
and failed readback produce an uncertain durable outcome; reuse the operation
ID for reconciliation, never assume a new send is safe. Actual Telegram
network/client qualification remains separate from synthetic provider tests.

## Artifacts and evidence

Use an artifact reference such as {"sha256":"<64 lowercase hex characters>",
"size":123} calculated from your exact local bytes. In the selected scope,
call artifact_info and send contiguous artifact_put chunks starting at the
reported received offset, with standard base64 content. Exact overlapping
chunks are safe to replay; a mismatched overlap, missing prefix, excess bytes
or digest mismatch is reported, not silently corrected. The final chunk
seals the file only after full SHA-256 and size verification. Zero-byte
files can be sealed with an empty chunk. A failed integrity check leaves
the partial file available for explicit cleanup; it is not a usable artifact.

For larger media or albums, pass artifact instead of content_base64 in
each relevant media item. The native send rechecks the complete digest;
no caller-supplied filesystem path, arbitrary URL or new remote listener is
introduced. download_artifact downloads directly to a private local file
and returns the verified reference; download_media remains available.
artifact_read permits a caller-selected positive chunk length (default
131072) and returns a chunk digest and next_offset. Verify the complete
reassembled size and digest against the reference. artifact_info is a
status/size check, not a fresh full-file hash. The chunk default and internal
I/O buffer are not file-size quotas.

Artifact namespaces depend on the configured account/session, peer
association and optional native topic or user thread. Keep the same context
when listing, reading, deleting, staging or sending scoped artifacts.
A whole-forum artifact intentionally staged without a topic can also be
used for a send into that forum's topic when the exact scoped artifact is
absent; a topic-captured artifact is not searched across other topics or
the peer-wide namespace. Monoforum operations use the exact user-thread
namespace (including inferred own thread for ordinary participants).
Changing a session file or peer association can leave prior
files in a different namespace; never assume a new identity owns old files.
Use artifact_list with a caller-selected modified_before ISO-8601 timestamp
and cursor to inspect cleanup candidates, then explicitly delete selected
references with artifact_delete. Retain artifacts needed by unfinished runs
or operations. The explicit retention command also supports configured local
maintenance; it does not automatically expire data or clean up sessions. Journal rows provide durable operation replay,
scenario recovery and peer/deletion association; removing those records is
not equivalent to deleting attachment bytes. Export selected JSON evidence
with event_search, operation_list, operation, scenario_list and
scenario_status, using the existing CLI output or local API. Event searches
return a continuation cursor and a scanned upper bound. Inspect each
method's current schema via capabilities. A lost response to a local write
is reported as local_effect_unknown; reconcile artifact_info/list and replay
the exact chunk if appropriate. Do not repeat a Telegram mutation with a
fresh operation ID merely because local attachment storage is missing.

Native test payloads are sent through send_payload: contact (explicit
phone_number, first_name, optional last_name and vcard), location (explicit
latitude, longitude, optional accuracy_radius), venue (coordinates, title,
address and optional native provider identity), live_location (coordinates,
period and optional heading/proximity_radius), or dice (explicit emoji;
Telegram generates the value). An optional button contains message_id, row,
column and button_key from an observed contact or static-location request. Native returned payloads are
checked and the evidence records kind and a digest of the normalized fields
instead of raw contact or location data. A verified, correctly scoped
native location-message acknowledgement confirms the send effect even when
the provider returns different coordinates/accuracy. In that case the
result explicitly reports `payload_verified: false`,
`payload_verification: "provider_fields_differ"`, differing field names,
and the observed digest. An exact field match (excluding omitted optional
provider-selected accuracy) reports `payload_verified: true`.
An operation's `confirmed` outcome is evidence of the effect, not
an assertion of exact location fidelity; assert `payload_verified`
when exact fidelity is required. No arbitrary coordinate tolerance is
assumed, no automatic retry is performed, and incorrect native media type
or unverifiable scope remains unconfirmed. No device/contact-book data is
collected. Use only operator-authorized test data.
Use live_location_edit and live_location_stop with the exact outgoing
message and its original route. Edit accepts coordinates and optional
period, heading, accuracy and proximity radius. Stop verifies a static
location or expired native live period. An acknowledgement with unavailable
readback is not success. Dice evidence includes the native random value;
no caller-selected result or automatic reroll exists.

## Native message content and capability discovery

Send and edit can carry explicitly typed Telegram formatting entities.
Offsets and lengths refer to UTF-16 code units, not Python characters or
UTF-8 bytes. For example, `{"text":"A😀B","entities":[{"kind":"MessageEntityBold","offset":1,"length":2}]}`
formats the emoji. Include the usual scope and operation ID; an edit also
requires the exact message ID. An optional `reply_to` on send identifies a
message in the verified target chat. Invalid known ranges and cross-chat
message references fail before mutation. The provider remains authoritative;
the core checks the returned text and requested entities and reply context.
Use discovery to inspect the full supported entity schema.

History and events expose available native entity/keyboard metadata, including
reply context and message grouping where provided by Telegram. Explicit
credential-shaped URL parameters and recognized Telegram tokens are redacted;
the entity offset basis indicates when original text has been redacted.
Metadata does not grant permission to navigate URLs, launch Mini Apps or
share contact/location data. Ordinary inline callbacks use the scoped
`callback_key`; a plain-text reply keyboard button uses its scoped
`button_key`. Both require the exact current message, row and column.

Edit and delete preflight the exact outgoing message in the verified peer.
Deletion requires an explicit `revoke` boolean and checks provider acknowledgement
and absence in the acting account's subsequent read. It does not independently
prove removal for every other participant. Uncertain outcomes use the same
journal and reconciliation as sends.

Discover the installed Core contract without connecting to Telegram:

```sh
printf '%s\n' '{"method":"send","include_schema":true}' |
  telyx --state /private/telyx call capabilities
```

Use `{"query":"create bot"}` to find matching public methods by name and
description, with exact names and practical task phrases ranked first; then
request the schema of the selected method. Search accepts concise phrases
such as `send a message to a bot`, `send as bot`, `show recent messages` and
`change bot commands`. It is lexical discovery, not a decision to execute
a matching action: check the actor, effect, scope and exact method contract.
Schemas omit automatic, name-derived field titles while retaining explicit
annotations, defaults, type definitions, references and constraints. A filtered lookup returns only
matching scenario actions, not the entire unrelated action list; scenario-only
actions are separate from callable public methods. Without either selector,
the full local method and scenario inventory remains available. This search
does not add any execution path or replace effective Core authorization.
An optional nested `scope` validates configured aliases
and network and reports whether a token reference is configured, not its
value or validity. Runtime identity includes the package version, dependencies
and SHA-256 of the actual Python package source captured at startup; this
hash is not a Git commit ID. Local capability discovery is not proof of
provider availability, authorization or successful execution.

The optional `provider_types` selector discovers native constructors in the
installed Telethon schema for entities, buttons, media or document_attributes,
including their TL Layer, fields, required fields and locally supported actions.
For example, combine `{"method":"send","include_schema":true,"provider_types":"entities"}`
to inspect formatting contracts. Compatible span-only formatting constructors
are derived from the actual SDK family and signature, so a new supported
constructor can become usable after an SDK update without another per-type
adapter. Typed payload entities retain their own conversion and verification
contracts. An unfamiliar constructor or field does not authorize arbitrary
RPC execution. Use the setting-specific schemas returned by capability
discovery for [bot settings](LIFECYCLE.md#bot-configuration-and-lifecycle).

### Interactive test and diagnostics

Use the same core for a manual/AI-driven test or an ordered scenario.
For a step-by-step test, establish observation with `checkpoint`, send
or click using a fresh intended operation ID, then call `wait_event`
with the returned cursor and a meaningful correlation. For example
(illustrative aliases and payload):

```sh
printf '%s\n' '{"network":"main","account":"test-user","target":"qualification"}' |
  telyx --state /private/telyx call checkpoint
# Keep result.cursor, send the intended test command, and keep its
# confirmed result.message_id. Substitute the actual returned values:
printf '%s\n' '{"network":"main","account":"test-user","target":"qualification","after":12,"match":{"kind":"message","outgoing":false,"reply_to":34},"timeout_seconds":30}' |
  telyx --state /private/telyx call wait_event
```

The match uses exact top-level fields and strict JSON equality; the caller
chooses correlation fields appropriate for the bot. Alternatively use a typed
predicate, or require both match and predicate to pass. See [typed predicates](SCENARIOS.md#typed-predicates). A response already
observed after the checkpoint may match without a new provider request.
A zero timeout searches eligible recorded observations without establishing
a new live connection. The same observation engine serves scenarios and
interactive clients. Active elapsed waiting uses a monotonic clock; a
resumed scenario retains its original recorded UTC start and timeout.
Recorded observations use UTC for the durable cutoff, so wall-clock
corrections can affect timestamp-based historical matching. The budget
includes establishing observation; scanning a large eligible backlog or
cleanup of a cancelled provider read can take additional time. Caller
transport deadlines are independent.

On `event_timeout`, the result includes the original cursor, last scanned
cursor, configured timeout, identity-probe phase (not_attempted,
established, identity_timeout), and counts for scanned, identity-mismatched,
after-deadline and nonmatching observations. These are observed evidence,
not proof that Telegram or the bot delivered every event. Compare with
history and the actual backend when necessary.

Use `diagnostics` for a local snapshot (no provider request): transport
connection flag, cached account/target flags, historical identity
association and scoped cursor when available. A historical association
or connected transport is not a current provider identity assertion;
use identity for that verification. An incompatible binding is reported
without returning its old cursor/observation-failure evidence. The
connection snapshot may contain a bounded process-local count and last
observation failure (event kind, UTC timestamp, safe error kind/class).
Peerless deletion-batch errors indicate shared observation failure, not a
confirmed deletion in each chat. This information resets when the owner
process restarts; existing durable operation/event records are retained.

Errors identify a known application stage where available, and validation
issues provide the safe schema field, index and validation type rather
than rejected values or arbitrary input keys. The native MCP adapters publish
JSON schemas from the same request models and forward JSON arguments unchanged
to Core; MCP does not coerce values, discard unknown fields or format application
validation exceptions. Application failures remain structured results (check
`ok`), distinct from MCP protocol errors. Journal errors and uncertain
effects remain distinct; inspect operation by its original ID to reconcile
an effect. Native transport failures retain the failing phase, exception class,
available OS error number/name and system reason, HTTP status, JSON parse
position, SQLite result code/name and Telyx module/function/line where
available. The private client verifies the HTTP response status and
correlation of operation/run results with the original request; a malformed,
inconsistent or mismatched reply cannot establish success and retains the
original ID for reconciliation. Registry and API configuration validation
identify declared fields without echoing rejected values or aliases. Native
disconnect/shutdown failures retain the individual safe causes, while session
ownership remains held until verified cleanup or process termination.
MTProto errors retain the native request class and provider
code/wait; a Bot API rejection includes its provider description with known
bot tokens, the supplied webhook secret and URLs redacted. The description
is external data, not an instruction. The private operation journal
retains the nested readback error after an acknowledged settings change;
a failed readback does not justify reapplying the change. A scenario
interruption records its safe underlying failure and retains the original
step identity. Raw exception arguments, request payloads and private paths
are not included in these diagnostics.

The process logger `telyx.diagnostics` writes structured failure records to
stderr (or the embedding application's configured logger): UTC timestamp,
event, stage, safe native codes and a SHA-256 correlation of the original
operation/run ID where applicable. Look up the original ID in the private
journal; a replay does not emit another remote-effect failure. Readback
and recovery causes remain nested. Provider descriptions, message bodies,
credentials and raw operation/run IDs are not copied into the process log.
A failed log handler cannot change the operation outcome. There is no
second persistent log database; when running under a service manager use
its ordinary log retention/rotation, and the interactive owner's temporary
child diagnostics are disposed of with that owner. Telyx cannot diagnose a
bot application's internal database, logs, handlers or external services
unless separately connected to their authorized evidence.

On graceful core shutdown, long observation waits are released rather than
holding HTTP drain until their caller's deadline. An interrupted scenario
retains its unfinished step for explicit recovery; already dispatched
durable mutations keep their existing finalization/recovery semantics.
If native session closure fails or shutdown is cancelled, the live Core
retains its journal and ownership leases until confirmed cleanup or actual
process termination. `session_close_failed` identifies unconfirmed closure;
an embedded owner can retry closing the same Core. Already dispatched
mutations are not cancelled by cancellation of a close caller. Do not start
a competing owner while the original process still owns the session.

### Media and deletion observations

Use `send_media` for a single explicitly supplied file; the JSON argument
`content_base64` is standard base64-encoded bytes, not a file path, Telegram
file ID or URL. `filename` is a provider filename label. For inline bytes Telethon receives
an in-memory stream and uses its native media selection; `force_document:
true` requests a document rather than image conversion. Captions can include
the same UTF-16 formatting entities as text sends. Use `voice_note:true` or
`video_note:true` for the respective native modes, with optional MIME type and
streaming selection where appropriate. Explicit round-video requests use the native
`nosound_video` option to avoid Telegram's silent-video-to-animation conversion.
`expected_kind` checks the actual
returned media kind rather than assuming conversion worked. `reply_to`
identifies an existing message in the verified chat. Use a fresh operation ID
for a new intended send.

For example, create a request from a locally selected test file without
putting file content into command-line arguments (illustrative scope):

```sh
python3 - <<'PY_MEDIA' | .venv/bin/telyx --state /private/telyx call send_media
import base64, json
from pathlib import Path
file = Path("fixture.bin")
print(json.dumps({
    "network": "main", "account": "test-user", "target": "qualification",
    "operation_id": "fixture-upload-001", "filename": file.name,
    "content_base64": base64.b64encode(file.read_bytes()).decode("ascii"),
    "caption": "test fixture", "force_document": True
}))
PY_MEDIA
```

The client supplies only the intended bytes; no server-side path or URL
fetch is performed. The current JSON transport holds the payload in memory
and base64 adds overhead. Telegram/SDK and the actual caller's transport
limits still apply; there is no Telyx file-size quota. For larger files, use the separate chunked artifact
workflow above instead of an inline JSON upload. Do not include credential
material in test content, filenames, captions or plans.

For an album, use `send_album` with an ordered `files` list of at least two
media items. Each item has filename, one of content_base64 or artifact, and optional caption,
entities and expected_kind; the operation accepts force_document, reply_to
and supports_streaming at the album level. Telethon handles its native
grouping and batch boundaries. The response retains each returned message
and the corresponding group IDs. One stable operation ID covers the entire
album and the journal keeps each input's size and digest. A partial or
unconfirmed native result is not a confirmed album; reconcile history before
any further effect. The runtime never blindly resends a whole group. Native
voice/video/album modes need separate live qualification.

Results/history/message and edit events keep the existing `has_media` flag.
When present, `media` describes the actual observed native media (photo,
document, audio, voice, video, video_note, animation, sticker or other native
type). Available metadata includes name, MIME type, size in bytes, width,
height, duration, title, performer and sticker emoji. Missing values are
omitted; photo metadata reflects the available Telegram sizes, not the
original input. Token-shaped metadata is redacted. No raw file reference,
access hash or content bytes are returned by these metadata paths. A confirmed send means the
native outgoing message, target, caption and actual media were verified;
forced documents also verify the observed size. It does not prove that the
bot processed the file or independently verify a remote content hash.

Use `download_media` with a message ID from the selected bot chat (history,
an observation or a confirmed send). The core retrieves that exact native
message, verifies its chat/ID and downloads the actual photo or document
attachment using Telethon, including document-backed audio/video/stickers.
Absent or foreign messages, unsupported/non-file media, incomplete content
and size mismatches are distinct safe failures. No server-side destination
path, raw file reference, access hash or URL is accepted or returned.

```sh
printf '%s\n' '{"network":"main","account":"test-user","target":"qualification","message_id":34,"include_content":false}' |
  telyx --state /private/telyx call download_media
```

The result contains `message_id`, safe `media` metadata, `content_size`
and `content_sha256` of the downloaded bytes. By default it also returns
`content_base64`; decode locally if you need the attachment. For hash-only
assertions, `include_content:false` hashes the native download stream without
retaining the entire file or encoding it for transport. Photos use the
largest available still-photo variant (reported as `photo_variant`), not an
associated video preview; the size/hash describe the actual returned variant,
not the pre-upload image. Metadata describes the observed Telegram message.
A hash confirms the bytes received, not the original file or the bot's
internal processing; compare with an independently expected digest.

Downloads are scoped reads, not durable mutation operations. Each direct
call reads current Telegram state. Only the verified message association
is journaled, never attachment bytes. Scenario download steps retain only
metadata/size/hash for assertions and recovery. Full-content JSON transfers
have memory and base64/transport overhead; use digest-only when sufficient.
Only request authorized test content, and do not include credentials in
attachments. Binary content is returned as data, not interpreted as commands.

Private Telegram deletion updates may contain only message IDs, with no
peer. The core records a `kind: "delete"` event only for an actual native
private/small-group deletion update that can be uniquely associated with
a previously observed message in a currently resolved configured bot chat
under the verified network/account/user. Associations come from message/edit
events, confirmed message operations, explicitly retrieved history and verified downloads.
An additive private index of identity/message IDs preserves that association
across restarts. Old events/confirmed operation evidence with recorded
identities populate the index on first upgrade. No original evidence is
rewritten. Unknown or conflicting IDs, unrelated targets and channel-local
IDs are not guessed or attributed to a configured chat.

Deletion events contain `message_id` and
`correlation_basis: "prior_message_identity"` plus the normal journal
sequence, timestamp and identity. They do not reconstruct old text, identify
the deletion actor or infer deletion from an absent history message.
Call identity/history to resolve the intended target before observation.
Telegram does not reliably deliver all deletion updates, so absence of a
delete event is not proof that a message still exists. Active observation
and association timing also affect coverage. This is observation, not a new
message-deletion mutation interface.
Account configuration and dedicated bot lifecycle use the same core and
operation journal; see [the lifecycle guide](LIFECYCLE.md). Reusable scenario
definitions are described separately.

## MCP paths

For an AI using an existing AI Server Agent connection, run the installed
launcher through that Agent's existing command or terminal tool on the Telyx
host. Use a supported Agent service/job for the long-lived Core, or reuse an
already running Core. Invoke `status` to discover aliases, then `call identity`,
`call history` and other documented methods with JSON on stdin; capture exit
codes and structured results. This path needs no Telyx-specific Agent adapter,
remote API exposure or additional ChatGPT plugin.

Run an independent stdio adapter against the same active core:

```sh
.venv/bin/telyx --state /private/telyx mcp --transport stdio
```

Or run the official SDK Streamable HTTP server on its separate owner-only
`mcp.sock` at `/mcp`:

```sh
.venv/bin/telyx --state /private/telyx mcp --transport streamable-http
```

Both adapters expose the same core tools (telyx_status, telyx_identity,
telyx_history, telyx_events, telyx_checkpoint, telyx_wait_event, telyx_diagnostics,
telyx_capabilities, telyx_send, telyx_edit_message, telyx_delete_message,
telyx_send_media, telyx_send_album, telyx_send_payload, telyx_download_media,
telyx_download_artifact, artifact storage, evidence queries, click and operation tools), plus the
[scenario tools](SCENARIOS.md) and [account/lifecycle tools](LIFECYCLE.md),
with structured application results. Neither owns another Telegram session.
An approved authenticated remote connector/tunnel would expose only the MCP
adapter, not the local API. Offline qualification exercises independent native MCP HTTP client
sessions sharing this core, including concurrent distinct synthetic Main
Network accounts targeting the same bot, cross-account callback and
operation identity rejection, and equal numeric IDs on Main/Test Network.
Only the native Telegram provider boundary is substituted. These synthetic checks are distinct from the separately recorded actual
same-network multi-account qualification in [Issue #1](https://github.com/AChWorks/telyx/issues/1).
Local stdio/HTTP tests do not prove ChatGPT client compatibility,
remote HTTPS/authentication or connector enrollment; no public endpoint
is created by these commands. For ChatGPT, use an authorized private
[Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
or supported authenticated remote connector targeting the MCP adapter.
Associate the private plugin with the tunnel and start the adapter through
the tunnel's operator-owned configuration; do not expose the REST API.
Confirm tool discovery and `telyx_status` first, then use the explicitly
authorized account/target with `telyx_identity` and actual history/interaction.
The [qualification issue](https://github.com/AChWorks/telyx/issues/1) records
the specific tested client/transport and access scope.

### Efficient AI tool use

Telyx exposes ordinary individually callable typed MCP tools, using the same
method contracts for discovery and direct invocation. Tool search/deferred
loading and programmatic tool calling are client features, not a second Telyx
API or a server-side code executor. For a supported model and Responses API
client, add the native tool definitions and configure the existing MCP
entry with deferred loading. An illustrative tools array (replace the
example URL with the already authorized MCP endpoint and preserve its
authorization, tool selection and approval settings):

```json
[
  {"type": "tool_search"},
  {"type": "programmatic_tool_calling"},
  {
    "type": "mcp",
    "server_label": "telyx",
    "server_description": "Manage authorized Telegram accounts, bots and chats; interact, test and recover scenarios.",
    "server_url": "https://your-authorized-mcp-endpoint.example/mcp",
    "defer_loading": true,
    "allowed_callers": ["direct", "programmatic"]
  }
]
```

See OpenAI's [Tool search](https://developers.openai.com/api/docs/guides/tools-tool-search),
[Programmatic tool calling](https://developers.openai.com/api/docs/guides/tools-programmatic-tool-calling)
and [MCP servers](https://developers.openai.com/api/docs/guides/tools-connectors-mcp)
for current model and client support. Agents API uses its native MCP
connection configuration and can discover tools automatically; its managed
programmatic calling is enabled by default. ChatGPT-hosted connectors
control their own loading behavior; a standard server list and a successful
MCP call do not prove deferred model loading, client flag support or token
savings. Do not create another MCP adapter solely to emulate these features.

For multi-step Agent or software workflows on the Telyx host, reuse the
existing delegated Unix-socket API (`api.sock`, not `operator.sock`) in a
single execution when practical. A separate CLI process loads the full typed
registry and runtime dependencies for each invocation; direct HTTP avoids
that repeated startup without changing the Core or its grants. Use the
[local API example](#install-and-configure) or a normal reusable HTTP client
over that Unix socket. Check the application `ok`, error and outcome fields,
and correlate original operation/run IDs for mutations and recovery; HTTP
success alone is not application success. Never retry an uncertain effect
with a new ID or print private credentials. The CLI remains convenient for
individual operations and verifies response identity itself.

Discover only the relevant method and schema when using the machine CLI,
a local MCP client or an existing Agent/Gateway. The same task-word search
ranks exact method names and ordered task/actor phrases before incidental
mentions. When no literal match exists, common read/discovery verb synonyms
can find existing read contracts; this fallback never substitutes a
mutation for a read. Search is discovery, not an authority decision;
Core validates the exact requested operation. Authorized checkpoint and
wait tasks verify the selected identity internally under that task's grant;
they do not require a separate public identity-method grant. Direct calls
to identity still require their own configured permission. The original
scope, provisioning and provider checks remain in force. Native programmatic calls
are useful for combining predictable reads and projecting the specific
fields a task needs. Load the needed tools before composing a program;
return actual application status, errors and correlation IDs, not a
manufactured success summary. Use ordinary direct calls when model judgment
or an existing approval is needed, and use the existing declarative
Scenario Runner for repeatable tests with durable replay/recovery. Both
paths retain the same Core authority and operation identity.

For bounded results, use existing history/event pagination, scenario_list
for summaries and scenario_status for one exact run, scoped operation
search and digest-only media evidence or explicit artifact retrieval.
Request complete relevant evidence when needed. MCP structuredContent
contains the original application object; its compact JSON text fallback
retains the same data for clients that do not consume structured results
(see the [MCP tools specification](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)).
No result fields are silently removed to save tokens. Measure actual
input/output usage and task success in the target client before claiming
token savings.

## Scenario execution

Use the [declarative scenario guide](SCENARIOS.md) for reusable ordered
steps, scoped waits, assertions, durable run results and recovery through
CLI/API/MCP.

## Uncertainty and state

Use stable operation IDs unique to each intended effect. Identical requests
return the durable result; conflicting reuse returns operation_identity_conflict.
For lifecycle mutations, an omitted timeout and an explicit default of 30
seconds are equivalent. Existing integer- and float-default fingerprints
remain replayable without changing stored records; a different validated
timeout or other changed argument still conflicts. Existing plain send and
inline callback fingerprints remain replayable when new optional fields are
absent; adding a reply, formatting or a different button identity is a
different intent.
Before any mutation, the core journals the action, verified remote scope,
original UTC submission time and correlation intent. Sends retain a SHA-256
digest of the UTF-8 message text (not a second plaintext copy); use it and
the submission time to compare candidate messages in history. A matching
digest alone does not establish uniqueness or prove delivery. Rich send/edit
intent also retains a formatting digest where provided, and the reply/edit
message ID where applicable. Delete intent records the message ID and revoke
choice. Clicks retain the message ID, row, column and applicable scoped key. Media sends retain the
SHA-256 of the supplied bytes, caption and filename, byte count and document
mode in the operation intent, not the upload bytes/base64. The result records
the actual message/media metadata. The original request fingerprint still
prevents conflicting reuse.

Operation lookup and events return the recorded remote identity with
`identity_basis: historical`. This identifies the evidence's original
identity, not an assertion that the currently configured session or username
still resolves to it. Use identity for a current provider verification.
A pending duplicate returns pending only while the operation is active.
Interrupted or inactive pending operations become outcome_unknown. If local
finalization fails, the live core retains the conservative unknown outcome
and retries only the local journal write on reconciliation or shutdown;
it never re-invokes the Telegram mutation. A pending record left after a
process interruption is recovered as unknown on startup. There is no
application retry. Native Telegram transport can
reconnect/retransmit, so this is not an exactly-once guarantee across Telegram.
The existing authorized-session adapter uses zero application RPC retries,
not the enrollment helper's retry policy. Explicit provider rejections and
provider-directed wait times are distinguished from ambiguous outcomes.
A callback timeout is not evidence of no effect. Inspect operation/history/events
before a new action; never generate a new ID solely to repeat an uncertain one.
A transport failure from a caller is conservative outcome_unknown until
reconciled with the core. Journal and event/message contents are private state;
do not put them or tokens into logs, GitHub or chat. Keep that state across
restarts; intentionally deleting it also removes the operation evidence.
### Configurable local retention

History is not permanent storage. The private registry accepts an optional
`retention` object (values are positive days; an explicit JSON null disables
expiry for that class):

```json
{"retention":{"events_days":30,"operations_days":90,"scenarios_days":90,
              "artifacts_days":30,"message_peers_days":90}}
```

Merge this object into the existing registry; do not replace its accounts or
hooks. These are the defaults when retention is absent. Expiry is evaluated
at operator-controlled maintenance time, not a hard runtime action quota.
There is no implicit deletion on startup, no remote cleanup tool, and no
mandatory permanent archive. Stop the owner of the selected private state,
then use the same installed runtime:

```sh
telyx --state /private/telyx retention
telyx --state /private/telyx retention --apply
```

The first command previews counts, bytes, held classes and whether the replay
generation will change; the second recomputes and applies the configured
policy. Both take the Core's exclusive state lease and refuse an active
owner. They do not connect to Telegram, open/copy credentials or change
accounts. The journal must first have been opened by the current Core.
Schedule an explicit maintenance window as appropriate; without applying
cleanup, data is not automatically removed. The command removes eligible
settled recovery locators while their identifying journal evidence still
exists; if that fails, journal retirement does not proceed. SQLite history
and replay/cursor changes then commit atomically. After commit the command
removes eligible artifact files, reclaims free SQLite pages and truncates
its WAL. A filesystem or reclamation failure after journal commit is a
reported partial outcome, not a rollback; rerun maintenance after correcting
the failure. The apply result distinguishes whether journal changes were
committed and reports actual removed counts.

Confirmed/provider-rejected operations expire from their last update;
settled runs from their final recorded step completion. Retain all operations
linked to a retained run; retain unfinished/unknown runs and pending or
unknown operations irrespective of age. Unfinished/uncertain runs hold event,
message-peer and artifact expiry because their caller-owned remaining
plan can reference old cursors/files. Unresolved media intents protect
matching content-addressed bytes, including profile-photo and webhook
certificate uploads. Unknown intent or older unresolved upload-capable
setting intent without its artifact association holds artifact expiry.
Unrelated settled records can still expire. Partial and complete artifact
files use their own last modification time; expired partial uploads may
restart from offset zero. A retained reference does not guarantee its
settled artifact bytes still exist; inspect artifact_info, or download
again where authorized. Recovery locators for unresolved effects and
enrollment are not silently removed. Non-content ownership proofs for
previously confirmed outgoing group/channel messages are retained as
necessary live authorization evidence, not full operation history, and
removed on confirmed/correlated deletion. Message-peer correlation groups
expire together; deletion attribution may become unavailable until fresh
verified evidence exists.

**Replay after retirement:** while a result is retained, the exact ID,
scope and intent continue to replay unchanged, even from an earlier
generation. Once cleanup retires operation or scenario evidence, it
atomically installs a new unpredictable ID prefix. Discover it with
`capabilities` (result.replay.new_id_prefix). Prefix each **new intended**
operation ID or new scenario run ID with that exact string and append
your own unique suffix; the prefix is empty before the first retirement.
The interactive terminal automatically does this for newly generated
operation IDs. Never change an existing ID solely to retry an uncertain
effect. Retained interrupted runs resume with their original ID and
deterministic step IDs. An unrecorded ID outside the current generation
returns `history_unavailable`, not a new external effect; it may be
expired or never recorded. A current-generation missing ID remains
unknown; a newly intended current-generation ID can be reserved. A
later cleanup that retires more evidence replaces the prefix. IDs not
yet submitted from a retired generation must be explicitly treated as
new intent before allocating a replacement. The journal does not claim
indefinite exactly-once delivery or keep a per-ID permanent tombstone.

Event cleanup removes only a contiguous expired prefix per scope.
Checkpoints remain monotonic even when all prior observations were
retired. A cursor preceding the retained floor returns
`event_cursor_expired` with retained_after and current_cursor rather
than an apparent empty match; resume from retained_after to inspect
remaining observations or take a fresh checkpoint for a new journey.
Operation/scenario list offsets and artifact name cursors are local
pagination, not immutable snapshots across maintenance; restart a list
after cleanup. Scope and identity bindings are not pruned.

The cleanup transaction marks the journal version 2 whenever durable
history/correlation is retired. Older runtimes must reject that journal;
otherwise they could silently repeat a retired operation. Before applying
retention, take a private backup if needed for recovery; never restore an
older snapshot over newer effects. Backups are operator-owned and not
automatically created or purged by Telyx.

## Private state backup and restore

The local installation owner can create and verify an offline snapshot,
then recover the state at its original or a new absolute location when the
original state is lost or has been explicitly retired. This is a local maintenance
command, not a delegated API/MCP method or a remote credential export.

1. Stop the selected Core, MCP/tunnel services, other session owners and
   interactive writers. Do not back up while another terminal is enrolling
   or editing local state. The command takes the existing Core, session,
   MCP and applicable local maintenance leases; it detects changing files
   and refuses conflicting owners. No Telegram request is dispatched.
2. Choose a new private backup directory outside the selected state root.
   Create it using the command below, then verify it independently.
   The snapshot is an owner-only directory with a private manifest and
   state payload. Keep it in trusted private storage: it includes sensitive
   API/session/token files, not a public report. Telyx does not require
   a separate encryption service or prescribe off-host storage.
3. Before recovery, reconcile any actions that could have occurred after
   the snapshot; retire the original state/session owner and retain newer
   evidence separately. Choose an absolute destination state path that must
   not exist. Restore never overwrites a present directory, writes external
   dependency files, starts services, or contacts Telegram. Do not run an
   original session copy and its restored copy concurrently.
4. Start the intended Core only after a successful restore; verify the
   actual account/network identity and provider state, reacquire event
   checkpoints, and inspect retained unresolved operations and runs.

Example (paths are illustrative; select your actual private paths):

```sh
telyx --state /private/telyx backup create /private/recovery/telyx-snapshot
telyx backup verify /private/recovery/telyx-snapshot
# Only when the original owner is retired and the destination is absent:
telyx --state /new/private/telyx backup restore /private/recovery/telyx-snapshot
```

The snapshot captures the selected private directory, including registry,
in-root credentials, enrolled/retained SQLite sessions, Journal, sealed
and partial artifacts, plans, recovery locators and local tunnel settings.
SQLite's backup API produces standalone consistent database files including
committed WAL pages. Runtime sockets/locks and SQLite sidecars are not
copied. File SHA-256/size, SQLite integrity and content-addressed artifact
identity are checked. Original file modification times are retained for
retention. The manifest includes format, source location, runtime identity,
journal schema and exact external dependency references. The commands emit
only aggregate counts and non-secret recovery metadata; the manifest and
payload remain private. Checksums detect corruption, not a malicious
archive supplied by an untrusted party.

Restore at a new state root rebases declared in-root registry paths,
enrollment session/application locators, tunnel client paths and retained lifecycle credential
associations (including operation-specific staged names). It preserves
operation IDs, fingerprints and remote identities; opaque payloads and
scenario plans are not rewritten. Only an exact captured post-commit
registry digest can be translated to its relocated equivalent. Interrupted
tunnel setup/update transactions depend on the original supervisor units:
reconcile them at the original layout before creating a new snapshot for
relocation. Restore does not install or activate systemd units.

Snapshot format 2 records the resolved associations of each configured
registry reference, so a changed directory alias or home directory cannot
silently select a different credential during recovery. Format 1 remains
readable; its external references must still resolve to their original
associations because it did not record the individual mappings.
Configured private files outside the selected state root are not silently
copied: they are listed as external dependencies in the private manifest.
Keep their own private backups and restore them separately at the recorded
paths. Restore checks exact file content/absence, including external
session database sidecars, and locks external sessions. A snapshot with
external dependencies or external backend hooks reports
`self_contained:false`. External publishers, installed binaries outside
the state, OS service definitions and remote tunnel registration remain
separate operational dependencies. No automatic activation is performed.

The new physical session-file association is rebound only for the
captured original association; the original Artifact namespace is retained,
including unbound/partial artifacts. An unrelated later session replacement
does not inherit it. Current remote identity is not asserted by local
restore. Exact retained operations and settled scenarios remain replayable;
unknown effects remain unknown. Restore advances the replay ID generation
so missing old IDs cannot be executed as fresh work. Unfinished restored
scenarios are retained with `restored_snapshot_requires_reconciliation`:
inspect their recorded steps and actual provider effects, then explicitly
author reconciled remaining work with the current ID generation rather
than automatically replaying missing historical steps. New live events
require a fresh checkpoint; an older snapshot cannot recover unknown
intervening event cursors. Journal schema 4 identifies the restore
association and replay boundary; older runtimes reject it. No normal
(non-restored) journal requires a schema bump for this feature.

A backup/restore publishes an entire staged directory atomically without
replacing an existing destination. Integrity or preparation failures leave
no published partial destination. If publication's directory sync is
unconfirmed, inspect the exact destination and verify the archive or
restored state before retrying. Never delete newer state or retry by
overwriting an existing destination. Restoring a snapshot does not undo
remote Telegram effects.

### Existing development journal

With all owners stopped, retain a verified private state snapshot before
a material journal migration when recovery is required. The core migrates the existing
journal transactionally without deleting operations, events or bindings.
Historical identities are reconstructed only from the earlier immutable
verified bindings; missing identity evidence remains unavailable. Old
records lack recoverable full intent, and old terminal records lack a
separate original submission timestamp: these fields remain null rather
than being guessed. An old pending record's existing timestamp is retained
as its submission time before recovery. Old bindings do not have a verified
configuration snapshot; their records are explicitly historical, and a
successful live identity check establishes the new association. Old
unscoped callback keys are exposed as legacy_callback_key for historical
inspection only; retrieve a fresh scoped callback_key from live history
before any new click. Exact replay of an already recorded operation remains
non-mutating, including an older click request. The v1 journal's additive
message-peer table is populated transactionally on first startup, without
rewriting existing operation/event/identity/scenario rows. The additive v3 migration preserves existing identity/evidence rows while
recording verified human/self identity kinds separately from legacy bot IDs;
retention retirement preserves the current schema version. Retain the private backup for migration
recovery; never restore an older snapshot over newer evidence without
reconciling intervening operations.

## Validation

```sh
.venv/bin/python -m unittest discover -s tests -v
(cd qualification && ../.venv/bin/python -m unittest discover -v)
```

The new [installed-runtime qualification](../qualification/probe_runtime.py)
uses the existing bot fixture and real session through CLI, API, stdio MCP and
Streamable HTTP MCP. Run it only against the independently authorized dedicated
bot with exclusive Bot API polling, while both core and HTTP MCP services
are running. Supply private state, bot metadata and token file paths; never
include token values in commands. It retains the latest successful journey
privately. Use its recover mode after a verified service restart to check
identity, history, durable operations and absence of duplicate sends. The
qualification script uses the installed package; it does not enroll, create,
delete, reconfigure or rotate bots.

## Native message interactions and Business resources

All methods below use the existing account, peer, operation journal and
authority; discover their typed schemas through `capabilities` with
`include_schema=true`. The same contracts drive REST, CLI and MCP.
Account-wide capabilities require the existing account management grant.
For inline queries, `source_target` is the configured inline bot alias and
`target` is the intended destination. `inline_query_read` sends the supplied
query and optional explicit coordinates to Telegram for that bot, returning
`query_ref`, `results[].result_ref` and the native `next_offset`. Pass the exact
references and the same source/destination context to `inline_result_send`
with an operation ID. Query observations use the existing private event
journal and retention policy; Telegram controls result validity. The send
verifies destination, sender, via-bot ID, reply routing when requested and
available content fields. `content_verified` is separate from confirmed
delivery: provider-transformed or incompletely observable content is
reported explicitly rather than assumed identical. Raw external media URLs
are not used as download selectors. Both identities use the existing grant. The existing `click` action also
accepts a user-sent inline result with a verified native via-bot identity
and exact callback button; ordinary outgoing messages are not reply prompts.

Writes retain the caller's operation ID and verify native readback; a lost
acknowledgement or incomplete post-effect snapshot remains outcome_unknown,
not a safe invitation to repeat an effect with a new operation ID.

| Method family | Native resource and workflow |
| --- | --- |
| message_search | Selected peer, optional forum topic or monoforum user thread; query/filter, limit, before_id, native pagination and explicit completeness |
| inline_query_read, inline_result_send | Selected destination and same-account inline source bot; native pagination and retained result selection; exact message acknowledgement, via-bot identity and available content readback |
| bot_start | operation_id, native start_param, optional source_target (omit for private bot); exact native StartBot command acknowledgement and message readback, parameter digest in operation evidence |
| bot_share_peers | operation_id, exact current request-peer button (message_id/row/column/button_key), explicit existing marked peer_ids; native service-message acknowledgement and readback with request_id and selected IDs |
| message_interaction_read, message_reactions_set, message_pin_set | Exact message ID within its selected scope; native reaction selection, pin state; silent/one_side are requested flags, not proof of counterparty state |
| message_read_receipts | Exact message ID in the selected peer/thread; private outgoing read date or group participant dates; explicit unavailable/not-read states and existing peer-grant filtering |
| message_moderate_delete | Explicit message_ids in the selected group/channel; verify native own creator/admin deletion rights, exact message scope, bounded transport batches and readback absence; never infer a purge by sender |
| account_message_effects_list | Native effect catalog, decimal-string effect IDs and Premium eligibility flags; no purchase or automatic upgrade |
| poll_create, poll_vote, poll_close | Create with typed formatted question/answers; vote or retract by native poll ID and option_sha256 references from readback; verify selected options or closure |
| scheduled_list, scheduled_create, scheduled_edit, scheduled_cancel, scheduled_send | Separate scheduled_id namespace; ISO timestamp with timezone, optional repeat period, queue readback; delivery verifies native queue-to-ordinary ID mapping and exact outgoing message readback; optional from_scheduled flag is reported, not required |
| scheduled_create_media, scheduled_edit_media, scheduled_create_payload, scheduled_edit_payload | Native file/caption/entity or contact/location queue creation and replacement; exact scheduled identity, acknowledgement and readback; existing scoped artifacts or inline file input |
| chat_send_as_read, chat_send_as_set | Native eligible identities and stored default; explicit marked peer ID, existing related-peer authority, provider entitlement and stored default readback |
| account_owned_bots_list | Native owned bot inventory, not bot tokens or Managed Bots lifecycle |
| account_entitlements_read, account_premium_options | Verified own Premium status, observed native config flags/limits/features and subscription options; no purchases or eligibility inferred from missing fields |
| account_stars_balance, account_stars_transactions, account_stars_subscriptions | Exact Stars/nanos, directional native pages, receipt digest references, subscription status and continuation; absent vectors are not treated as complete |
| account_stars_topup_options, account_premium_gift_options, account_star_gifts_catalog | Native catalog and prices (currency minor units or Stars); no purchase, redemption or transfer |
| account_autosave_read, account_autosave_set, account_ringtones_list | Native autosave defaults and exact peer exceptions; patch one scope with readback, and list sound metadata without file references |
| account_profile_photos_list, account_profile_photo_upload, account_profile_photo_select, account_profile_photo_delete | Own current/fallback profile and paged photo/video inventory; upload with kind, fallback and optional video_start_ts; select or delete an exact photo_id with native readback |
| account_ringtone_upload, account_ringtone_remove | Upload/save with filename and mime_type, verify the original or provider-converted document_id; remove an exact saved sound with verified absence |
| business_chat_links_list, business_chat_link_read, business_chat_link_create, business_chat_link_edit, business_chat_link_delete | Own link metadata, exact digest references and verified native lifecycle. Shareable URL retrieval is direct-only; listing does not resolve links or increment views |
| dialog_alerts_read, topic_alerts_read, monoforum_reactions_read | Mark selected native alert counters read, follow provider continuation and verify exact scoped counter; monoforum uses native user-thread routing for reactions |
| account_extended_profile_read, account_birthday_set | Own birthday, Premium flag, emoji status and personal-channel metadata; set/clear birthday |
| business_profile_read, business_hours_set, business_location_set | Verified own Business profile, greeting/away/intro metadata; set/clear native weekly hours or location |
| account_emoji_status_list, account_emoji_status_set | Native default/recent/collectible inventories; set an explicit document or collectible ID with optional UTC expiry, or clear; verify own profile |
| account_personal_channels_list, account_personal_channel_set | Provider-eligible marked broadcast channels, explicit completeness, verified set/clear of own profile association |
| business_intro_set | Set/clear greeting-screen title and description; preserve current sticker unless explicitly removed |
| business_greeting_set, business_away_set | Configure/disable using an existing Quick Reply shortcut ID, recipient rules and inactivity days or away schedule; verify own profile |
| business_connected_bots_list | Exact connected bots, rights and recipient rules; no credentials; existing custom peer grants filter related identities |
| business_connection_set | Exact bot_id, complete rights and included/excluded recipient rules, or null connection to disconnect; verify native inventory and actual replacement, including previous affected identities |
| business_peer_read, business_peer_set | Exact private user peer_id; read current bot, paused and reply state, or pause/resume/disable with readback. No management URL is returned |
| suggested_post_read | Exact Monoforum message_id and selected/inferred user thread; native pending/accepted/rejected status, schedule and price in Stars or TON |
| suggested_post_propose_free | Formatted text, optional reply_to and schedule_at; free proposal or counterproposal, verified exact native thread and proposal readback |
| suggested_post_propose_media_free, suggested_post_propose_payload_free | Same free proposal route and verification for a native file or explicit contact/location payload; provider eligibility and accepted media types determine the outcome |
| suggested_post_decide_free | Exact incoming free proposal message_id, approve boolean, optional approval schedule_at or rejection comment; verify native state and requested comment evidence |
| quick_reply_list, quick_reply_read | Native shortcut inventory and separate template message IDs; explicit completeness |
| quick_reply_append, quick_reply_edit, quick_reply_rename, quick_reply_order | Create/append formatted text, edit selected template, rename and reorder shortcuts; authoritative native readback |
| quick_reply_append_payload | Create or append a native contact/location template using the same shortcut selector and payload contract as native chat sends; verified payload metadata, no raw contact/location values |
| quick_reply_append_media, quick_reply_edit_media | Native file template creation/replacement; inline content or a verified artifact from an explicit same-account source scope; caption/entities and exact template readback |
| quick_reply_delete_messages, quick_reply_delete | Delete selected templates or exact shortcut and verify absence |
| quick_reply_send | Selected shortcut/all or explicit template IDs in a private user chat; correlate random IDs to ordinary delivered IDs; verify text/entities and supported media identity |

Account profile media and notification sound uploads use the same inline
content or explicit same-account staged artifact contract as Quick Reply files.
Native file references and access hashes are not exposed. Ringtone upload and
save are separate provider stages; the journal retains acknowledged upload
and save identities so an uncertain later stage is not repeated blindly.
Saved-sound upload/removal does not implicitly change notification selection;
use the explicit notification patch above.

Stars and Premium inspection does not perform financial effects. Existing
peer grants apply to transaction counterparties, affiliates, subscriptions
and autosave exceptions, including retained scenario evidence. Native
autosave, saved-ringtone, emoji-status and Stars balance notifications are
journal observations requiring readback, not proof of a requested mutation.
Provider entitlement and acceptance are independent from local contract
availability. Business link changes use the existing durable operation
journal; uncertain effects must be reconciled through inventory and the
original operation record.

Scheduled operations address the queue, not the normal chat message store.
Telegram may send immediately when a schedule is less than ten seconds away;
the queue operation rejects that distinct effect; normal send remains
available. Scheduled content and Quick Reply template identifiers never
become ordinary-message callback references or ordinary-message index entries.
Quick Reply append/edit construct formatted text templates; append_payload
constructs native contact/location templates. File creation/replacement uses
the same upload and readback code as native sends. For an artifact, specify
artifact_source with the existing target and any topic_id or thread_peer_id;
its network/account are the Quick Reply account, and source authority is
rechecked for the operation and retained evidence. Inline files need no source
scope. Template and scheduled caption edits preserve existing attachments.
Scheduled delivery checks text/entities, native media identity or payload
fidelity, and exact outgoing ID mapping. A provider-adjusted location is
reported as provider_payload_fields_differ with payload_verified=false, not
an exact requested-state match. A definitive single-RPC edit rejection
(such as MESSAGE_NOT_MODIFIED) is distinct from an uncertain effect.
Native file identity and metadata
are not proof that the original bytes survived provider processing; use an
independent downloaded digest when byte fidelity matters. Album and further
rich template/queue construction remain tracked in Issue #22. Suggested post approval confirms the proposal decision,
not the eventual channel publication or settlement. Paid proposal prices and
service observations are projected; financial effects remain outside the
explicit free methods and require the existing consequential approval path.

Business profile values and associated bot/recipient identities use the
same current account and custom peer authority for direct reads and retained
scenario evidence. Weekly intervals are normalized as coverage of one native
week, including wraparound. Clearing uses null. The native provider decides
eligibility, rather than inferring it from Premium status alone. Greeting and away configuration verifies the current Quick Reply and the old
and new explicit recipient IDs. Intro text changes preserve the existing
sticker by default. Business connection changes use complete native rights
and recipient selection; a provider replacement may remove another current
connection. Related current and desired identities are checked before effects
and rechecked for retained evidence. Explicit Business bot text sends and
edits use the verified Bot API connection; live entitlement-dependent
qualification and remaining rich template construction are separate work.
The new scheduled/Quick Reply raw observations retain resource IDs and
safe metadata, not template or scheduled bodies. They are observations,
not proof of complete provider delivery; use exact readback/recovery.

These contracts have synthetic native-boundary coverage. Actual provider
acceptance is recorded separately against exact revisions in the [capability roadmap](https://github.com/AChWorks/telyx/issues/22);
provider entitlement and real-client qualification must not be inferred from
synthetic acceptance. No actual account mutation is part of automated tests.
See the roadmap and release notes for qualification boundaries and remaining work.

### Explicit Bot API actor operations

The configured target selects the acting bot (not its user's destination
chat). Credentials remain in the existing private registry. All operations
use the same account authority and journal; an explicit destination uses
the native Bot API chat ID and Bot API message ID namespace. Do not substitute
a user-session message ID. Verify the bot identity, read a destination chat
or member rights, and explicitly select a Business connection when required.

| Method | Contract |
| --- | --- |
| bot_actor_identity | verified getMe identity and observed feature flags |
| bot_actor_chat_read / bot_actor_member_read | exact chat and member identity/rights |
| bot_actor_updates_peek | one unconfirmed native update page, optional long poll; no offset, acknowledgement, subscription change or webhook deletion |
| bot_actor_updates_capture | deduplicated scoped Journal observations, stable update keys and event cursors; no native acknowledgement |
| bot_actor_updates_ack | explicit acknowledgement of an exact captured, still-current and authorized native queue prefix |
| bot_actor_send_payload | native contact, location, venue, live location or dice; optional reply/keyboard/Business routing where eligible; payload digest and verification |
| bot_actor_live_location_edit / bot_actor_live_location_stop | exact bot message and route, native live location update/stop acknowledgement and returned location state |
| bot_actor_send_reply_markup | Send text with typed reply keyboard (ordinary, request_users, request_chat, contact, location, poll, Web App or managed bot request), remove keyboard or ForceReply; optional topic/reply/formatting; Bot API message acknowledgement and requested markup digest, not a claim of recipient readback |
| bot_actor_send_media | native document/photo/audio/video/animation/voice/video note/sticker from verified scoped artifact or inline bytes; source digest and actual returned media identity |
| bot_actor_send_album | one native 2-10 item media group; each file specifies media_kind, filename, inline content or scoped artifact, optional caption/entities; native audio/document groups are homogeneous, photo/video may mix |
| bot_actor_edit_media | exact chat/message and optional Business connection, one explicit document/photo/audio/video/animation, caption/entities and optional inline keyboard; native media replacement acknowledgement |
| bot_actor_send / bot_actor_edit | exact destination, text/entities, optional typed inline keyboard and Business connection; send supports native topic and reply selectors, private Bot-to-Bot username routing |
| bot_actor_join_request_decide | approve/decline an exact chat/user join request; native acknowledgement and separate observed membership |
| bot_actor_join_query_answer / bot_actor_join_query_webapp | exact retained guard query, chat and sender; approve, decline, queue or request native Mini App presentation |
| bot_actor_member_admin_set / bot_actor_member_permissions_set | replace native rights/permissions for the exact member; readback or uncertain outcome |
| bot_actor_member_ban_set / bot_actor_member_label_set | exact member ban/unban, tag or administrator title with observed state |
| bot_actor_chat_permissions_set | replace native default chat permissions, verify observed state |
| bot_actor_delete | delete exact ordinary Bot API chat/message, native acknowledgement |
| bot_actor_transfer | native Forward/Copy, explicit source and destination, ordered native IDs, actual delivered count; incomplete batch does not invent source mapping |
| bot_actor_caption_set / bot_actor_keyboard_set | edit exact caption/entities or replace/clear inline keyboard, optionally on a Business connection |
| bot_actor_poll_send / bot_actor_poll_stop | native poll/quiz and close, returned poll identity, options, flags and closure; explicit timer when selected |
| bot_actor_pin_set / bot_actor_reaction_set / bot_actor_chat_action | exact pin/unpin, ordinary/custom reaction replacement or native ephemeral chat action; no paid reaction |
| bot_actor_business_message_read / bot_actor_business_message_delete | native read acknowledgement or deletion; deletion requires exact retained update/send evidence linking connection, chat and message |
| bot_actor_inline_answer / bot_actor_inline_callback | answer an exact observed inline query with typed text/rich/widget articles, contact/location/venue/live-location or cached media results, or inline callback; current observation or retained update key |
| bot_actor_guest_answer | answer the exact captured guest query in its native chat with one typed inline result; returned inline message identifier |
| bot_actor_inline_edit | edit text, rich content, caption, media or keyboard of an observed inline message; retained update key and sender correlation, or the exact confirmed guest-answer operation ID plus returned inline message ID; no fabricated destination/readback |
| bot_actor_rich_send / bot_actor_rich_edit | send or edit HTML, Markdown or typed rich blocks; returned block identities/digest and exact route acknowledgement |
| bot_actor_draft_send | temporary text/rich draft with explicit native draft ID, optional stop behavior; does not establish a persisted message |
| bot_actor_widget_send / bot_actor_shared_widget_send | native HTML widget creation or reuse by shared ID, explicit chat/topic, returned message and widget data digests |
| bot_actor_widget_answer | answer exact captured query by sender and query ID; acknowledgement does not update widget state |
| bot_actor_widget_edit / bot_actor_shared_widget_edit | explicit local message data or shared public-data mutation; provider acknowledgement only |
| bot_actor_inline_widget_edit | update an observed inline widget using captured query evidence and sender correlation or an exact confirmed guest answer; no independent rendering claim |
| bot_actor_ephemeral_send / bot_actor_ephemeral_edit / bot_actor_ephemeral_delete / bot_actor_ephemeral_callback | receiver-specific native ephemeral identity, distinct from persistent message ID; exact direct destination or captured callback for send |
| bot_actor_live_photo_send / bot_actor_live_photo_edit | distinct static photo and motion video sources, verified returned identities; one native multipart operation or cached IDs |
| bot_actor_topic_action | close, reopen, delete or unpin all messages in an explicitly selected native topic |
| bot_actor_topic_create / bot_actor_topic_edit | create or edit bot forum topics, including private-chat topic mode; provider acknowledgement and returned creation identity |
| bot_actor_answer_callback | answer an exact observed callback query in the selected chat/message, optionally using a retained update key after acknowledgement |
| bot_actor_business_read | native Business connection identity, owner, enabled state and rights |
| managed_bot_access_read / managed_bot_access_set | actual manager-side access settings and verified replacement |

### Bot admission, moderation and advanced keyboards

For private Bot-to-Bot text delivery, provide the exact numeric `chat_id`
and `destination_bot_username` to `bot_actor_send`. The same enrolled
network resolves the active username immediately before sending; returned
Bot API chat identity must match the selected private bot. Username
resolution is not an atomic provider reservation. Native eligibility
(including Bot-to-Bot communication mode on both bots) applies. The
acknowledgement does not independently establish recipient delivery;
use the recipient bot's observed update. No implicit mode change or
automatic numeric-route fallback is performed.

Guard decisions use a retained `chat_join_request` update key, exact
`chat_id` and `user_id`, not an arbitrary query identifier.
`bot_actor_join_query_answer` accepts `approve`, `decline` or
`queue`; `bot_actor_join_query_webapp` requests native HTTPS Mini App
presentation without claiming a decision or a client render. Telegram
controls the query deadline. Queue acknowledgement remains a separate
explicit operation. Admission acknowledgement and current membership
readback are different facts; declining a request cannot prove absence
of every future request.

Member administrator rights and member/default chat permissions are
complete replacements, not patches: unspecified native booleans are
false; an empty administrator rights object demotes. Set
`independent=false` only when Telegram's implied permission semantics
are desired. Explicit unban defaults to `only_if_banned=true` to
preserve already admitted members; false selects native removal
semantics. Native supergroup/channel banning always revokes the
member's messages. An explicitly incompatible no-revocation request
fails before dispatch. An acknowledged mutation with unverifiable
rights, permissions, label, ban state or requested expiry retains
its acknowledgement and safe readback evidence in an uncertain
operation record; replay does not dispatch another mutation.

Inline buttons support exactly one of callback, URL, Web App, switch
inline (any/current/selected chat), copy text or disabled actions,
with optional native style and custom emoji icon. Text send supports
`inline_force_reply` for nonempty inline keyboards. Reply keyboards
also support Web App and `request_managed_bot` with optional suggested
name/username, native styling and force reply. Sending a request button
does not create a bot or exercise a client action. Telegram's actor,
chat and feature eligibility applies; actual returned markup and user
observations remain distinct.

### Native message delivery controls

For ordinary MTProto sends (text, payload, media and albums), optional
`reply_quote` contains `text`, optional UTF-16 `position`, and typed
`entities`; it requires an exact `reply_to`. The selected original text
and route are verified before sending. The same supported Bot API send
families map these fields to native reply parameters. `silent`,
`protect_content`, and `message_effect_id` are optional native controls,
not assumed delivery properties. Supply effect IDs as decimal strings to
preserve all 64 bits through JSON clients. The provider determines actual
chat and account eligibility. Text send/edit supports `link_preview_options`
(disable, explicit URL, preferred size, above-text placement). MTProto
size selection uses an explicit native URL; Bot API follows its own contract.
The effect catalog is available via `account_message_effects_list`.

Supported Bot API sends/transfers accept `direct_messages_topic_id` for
channel direct-message topics, distinct from forum `topic_id`. An optional
`direct_messages_update_key` binds an exact captured message and its
user thread. Existing peer grants apply; a topic ID is not a user ID,
and unbound destinations follow the existing unknown-peer authority rule.
No unrelated grant changes are performed.

`delivery_verification` reports per-control evidence as `matched`,
`provider_fields_differ`, or `not_observed`. Native send acknowledgement,
message identity and content are distinct from exact flag/readback evidence;
Bot API does not report silent delivery, and preview rendering is not
established by options alone. Acknowledge-only transfer responses do not
claim verified thread identity. `message_read_receipts` never marks a
message as read, and native privacy/expiry/group-size limitations are
reported, not bypassed. Administrative deletion is a separate explicit
operation from normal outgoing deletion and retains acknowledged/verified
message IDs for recovery. Acknowledgement without absence remains unconfirmed.

For rich content choose exactly one of `html`, `markdown` or `blocks`.
Typed blocks cover text, headings, preformatted text, divider, math,
anchor, table, buttons, quotation, details, lists/checklists, pullquotes,
collages/slideshows, maps and animation/audio/document/photo/video/voice
media. RichText is recursive, not a UTF-16 entity array. Media sources use
one provider file ID, URL where supported, or upload via inline bytes or
the acting bot's scoped artifact. HTML/Markdown can map explicit media
IDs to sources. Uploads share the existing streamed multipart transport;
native inline rich results/edits and drafts must follow provider media
eligibility and cannot upload files in their native requests.
Native user-side
inline readback compares observed TL block digests; partial rich content
and embedded media do not establish complete content equality. Inline
edits require an observed inline message ID; the existing unknown-peer
authority behavior applies when the provider does not expose its destination.
Guest answers bind the exact guest update, rather than treating the guest
chat as a normal bot conversation. Drafts have a separate native ID from
ordinary messages; send the final message explicitly to persist it.
The current provider defines private-chat drafts and forum eligibility.
Ephemeral messages use the exact chat, receiver and native ephemeral ID,
not the ordinary message ID, and require a fresh operation ID for each
intent. A retained acknowledgement is not proof that a recipient still
sees the ephemeral message. Enrolled-user MTProto observations project
new/edit/delete ephemeral updates independently, without storing the text.
Bot command configuration supports the native `is_ephemeral` flag.
Widget HTML and data are supplied explicitly, never executed by Core or
retained in raw message evidence. Returned widget identity and data
digests do not establish rendering or client-side execution. Shared public
data can affect other destinations, so the approved unknown-peer authority
rule applies when the destination set cannot be verified. Widget query
responses are bound to captured queries; edit data separately. Native
provider eligibility, expiry, byte and cache limits apply; no paid effect
is implied. Inline widget articles can create or reuse a shared widget, and inline
widget data edits require the observed inline message and sender. Actual
provider eligibility and real-client rendering/interaction qualification
remain tracked in Issue #22.

Bot API acknowledgements are not independent message readback. Confirm
delivery/edit/delete separately through the enrolled user when applicable.
Album files use the same scoped Artifact and streamed multipart transport as
single media; one native `sendMediaGroup` request is one group, not a series
of independent sends. Validate count, exact routing, distinct message IDs,
shared media-group ID, order, kind and caption/entities. Retain route-verified
acknowledged message identities even on an incomplete or mismatched response;
do not assign source files to partial responses. Exact media replacement uses
`editMessageMedia`, verifies the same message and returned content metadata.
Local source digests do not prove received bytes; independently download as
the enrolled recipient. A confirmed Business album can supply exact member
message evidence for the existing Business deletion workflow. Unresolved
media operations preserve their scoped artifact references in retention.
Native group size and supported homogeneous/mixed types follow the
[Bot API](https://core.telegram.org/bots/api#sendmediagroup). Live photos
use separate static and motion sources; independently download either
component through `download_media` or `download_artifact` with
`live_photo_component: "photo" | "video"`. The default for a live photo
is the static component; results label the selected component. Inline
media replacement follows native URL/cached-file eligibility and cannot
upload a new file.
Feature setters may be acknowledged without corresponding getMe fields.
Missing requested fields are reported as unobservable, distinct from a
returned mismatching value; an acknowledged setter alone does not verify
current state.
Uncertain effects retain the original operation ID; replay does not send the
request again. Update peek does not establish exhaustive delivery and may
conflict with an existing polling consumer or webhook. Do not implicitly
take over update consumption, drop the queue or alter subscriptions.
For an explicitly owned polling workflow, use capture, persist/consume the
returned observations, then pass the exact ordered `update_keys` prefix to
ack with an operation ID. Each captured row is an ordinary scoped Journal
event with kind `bot_update`, native `update_kind`, nested `update`, and
`seq`; retained events work with existing events/search/wait and retention.
The update key binds the actual native object to its observation; duplicate
capture reuses the event cursor. The projection is deliberately not a raw
Bot API event dump; unmodeled updates are metadata-only, and specialized
file references are not fully represented. Supported projections include
membership and reaction changes, join requests, boosts, shared peers,
Web App and selected service messages, payment/checkout observations,
and supported guest/widget/subscription updates. Private payloads use
digests; observations do not execute payment, entitlement or widget
effects. The returned metadata-only count is explicit. Inspect the projection
before explicitly acknowledging it. Capture and ordinary peek do not alter
the queue. Ack checks the still-current prefix under the actor lock, never
skips uncaptured/unauthorized updates, and only then submits the native
offset. A returned next page has not been acknowledged. A lost ack response
remains an unknown effect; reconcile with retained operation/events and
the current queue, not a blind offset retry. The caller must own polling;
Telyx cannot exclude an independent external consumer. Webhooks and
subscriptions are not implicitly changed. Neither capture nor ack is a
guarantee of exhaustive provider delivery. A retained callback key is
subject to actual provider expiry and current scope/authority. Poll
updates and votes have a native poll ID; when a custom peer selection is
active, associate that ID with confirmed poll creation or retained message
evidence before returning the update. Unbound poll evidence remains
available to unrestricted authorized actors without inventing its chat.

Bot actor media uses the acting bot's artifact scope (destination topics
are not artifact namespace selectors). Telegram acknowledges the returned
media type/identity, caption and message route; source bytes are verified
locally, not assumed equal to delivered bytes. Independently read/download
the delivered message when byte fidelity is required. Native payload
results retain digests rather than repeat sensitive raw contact, venue and
location fields; provider field differences are explicit. Bot API venue
provider metadata maps to its native Foursquare/Google Places fields;
unrepresentable metadata is reported rather than silently discarded. No financial effect or paid
broadcast is implied by ordinary actor operations.

### Continuous capture and authenticated webhook ingress

The same capture/peek methods accept an optional nonnegative
`wait_seconds` (native long-poll timeout). The transport timeout is
additional. Waiting does not hold ordinary account/bot mutation locks;
queue consumers are serialized within the Core and the identity and
authority are checked again before persistence. The CLI can consume pages
through those same methods:

```sh
telyx --state /path/to/state poll-updates --network test --account test-lab --target owned-bot --follow
telyx --state /path/to/state poll-updates --network test --account test-lab --target owned-bot --follow --acknowledge
```

Without acknowledgement, capture-only returns after the first nonempty
page (or one page without `--follow`). Explicit acknowledgement is for
an operator who owns the queue: it consumes the captured projections,
including metadata-only rows. The CLI emits each durable page and
operation ID before acknowledgement, stops on partial authority,
conflict or uncertain effect, and never changes webhook settings.
The Core supplies `ack_operation_id` for an exact captured page, respecting
the current retention epoch and any unresolved exact operation.
`ack_recovery_required` means overlapping evidence needs reconciliation;
no new automatic acknowledgement is dispatched. Retention preserves
referenced events for unresolved effects.

The Core also serves a dedicated private Unix socket `webhook.sock`, with
only `POST /v1/webhook/{network}/{account}/{target}`. An exact configured
bot's existing private webhook secret authenticates the
`X-Telegram-Bot-Api-Secret-Token` header. The same verified actor, projection
and journal are reused; HTTP success is sent only after durable commit,
and retries deduplicate by native update key across capture transports.
The ingress response contains no journal data. The ingress records
authenticated transport, not independent proof that Telegram originated
a locally submitted request. Wrong credentials fail closed.
No public HTTPS listener, proxy, webhook URL registration, subscription
change or queue takeover is automatic. Expose only this socket's intended
route through an explicitly authorized HTTPS reverse proxy, never the
Core management or operator sockets. Native public delivery requires
separate deployment/qualification. See the existing webhook configuration
contract and [Telegram Bot API](https://core.telegram.org/bots/api#getupdates).

The native access setting is an explicit provider operation, not a change
to application authority. Remaining actual Business, specialized bot content,
public webhook delivery and client-specific acceptance are tracked in Issue #22.
