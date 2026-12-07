# Selected method reference

This is a usage-oriented reference for selected methods, not a complete or independently versioned API schema. Discover the exact installed method, effect and required/optional arguments with [capabilities](RUNTIME.md#capability-discovery). Account-scoped operations require the selected network and account; peer-scoped operations also require the exact target. Explicit mutation intents require a stable operation ID where specified. Some rows group related methods; consult each exact schema before invoking it.

See [native management](MANAGEMENT.md), [interaction contracts](INTERACTIONS.md), [bot lifecycle](LIFECYCLE.md), [scenarios](SCENARIOS.md) and [state and recovery](STATE.md) for semantic and recovery details.

**On this page**

- [Discovery and account management](#discovery-and-account-management)
- [Folders, contacts and invitations](#folders-contacts-and-invitations)
- [Peers, targets and dialogs](#peers-targets-and-dialogs)
- [Chats, membership and topics](#chats-membership-and-topics)
- [Observations and diagnostics](#observations-and-diagnostics)
- [Messages, media, artifacts and operation recovery](#messages-media-artifacts-and-operation-recovery)

## Discovery and account management

| Method | Scope and selected argument / behavior notes |
| --- | --- |
| capabilities | optional scope object, exact method name, task-word query, include_schema (default false), provider_types category; installed runtime, typed contracts and SDK discovery without a Telegram request |
| sticker_sets_list | account scope, kind: stickers/masks/custom_emoji; native installed set metadata |
| sticker_set_read | account scope, short_name; native set/document metadata, associations and completeness |
| custom_emoji_read | account scope, distinct document_ids (decimal strings preserve full precision); requested-order metadata and missing IDs |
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
| account_content_policy_read, account_content_policy_set | network/account; read native sensitive-content state and reported eligibility; set adds operation_id and explicit sensitive_enabled boolean; provider decides whether the change is permitted |
| account_themes_list, account_theme_set | network/account, native client format; set adds operation_id, theme (exact inventory id or slug) and saved boolean; verifies membership in the native cloud inventory, not local appearance |
| account_wallpapers_list, account_wallpaper_set | network/account; set adds operation_id, wallpaper (exact inventory id or slug), saved boolean and optional native settings patch; verifies selected membership and settings |
| chat_themes_list | network/account; free chat theme catalog including native emoji choices, appearance variants and wallpaper IDs/settings |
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

## Folders, contacts and invitations

| Method | Scope and selected argument / behavior notes |
| --- | --- |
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

The separate [private native phonebook workflow](MANAGEMENT.md#private-native-phonebook-management)
uses the owner socket and `operator-call` for explicit import, selected phone
removal, contacts-only export, private artifact retrieval/removal and Takeout
recovery. Its raw data and operations are not delegated methods.

## Peers, targets and dialogs

| Method | Scope and selected argument / behavior notes |
| --- | --- |
| peer_history | network/account, exact marked_id, optional limit and before_id; read without registering a target |
| target_list | explicit network/account; configured target metadata and effective account authority |
| peer_discover | explicit network/account, optional folder, limit, query and after; enumerate actual native dialogs under an opted-in grant |
| peer_resolve | network/account, exactly one marked_id or public username; verify the native peer, no local change |
| peer_associate | network/account, exact marked_id; reuse or create its stable local association, no provider mutation |
| target_prepare, target_update, target_remove | live dedicated target registration transactions with stable operation IDs; see [lifecycle](LIFECYCLE.md#ai-assisted-dedicated-target-provisioning) |
| target_reconcile | original creation/rotation operation ID; verify retained credentials without repeating a provider mutation |
| identity | none; connects/reuses the session and resolves the selected peer |
| history | optional positive limit, before_id and topic_id (native forum thread) |
| dialog_appearance_read | exact native selected peer theme and wallpaper state, including observable/override metadata |
| dialog_theme_set | operation_id, emoticon (native emoji or null to clear); exact native readback, may emit a service message |
| dialog_wallpaper_set | operation_id, action (set/clear/revert); set requires wallpaper (exact known id, slug or id=0 for a custom fill) and optional settings patch; revert clears an existing native override, not a generic history undo |
| dialog_peer_settings_read | native action-bar/trust metadata, private call/voice/privacy and protection origin, TTL and translation-popup preference |
| dialog_private_configure | operation_id, field (translations_disabled or ttl_period), typed value; exact native private-dialog readback |
| dialog_contact_bar_dismiss | operation_id; dismiss report/contact action bar explicitly; no report/block/add/share; verifies disappearance of contact-bar flags |
| dialog_read | native scoped dialog state, notifications, read pointers and draft; Community returns its own pin and notification state |
| dialog_configure | operation_id, field (archived/pinned/unread_mark/notifications), boolean or explicit notification patch |
| dialog_read_history | operation_id, optional max_id; mark through at most the observed latest message, verify read pointer |
| dialog_draft_set | operation_id, text (empty clears), optional entities, same-peer reply_to, no_webpage; replace native text draft |

## Chats, membership and topics

| Method | Scope and selected argument / behavior notes |
| --- | --- |
| membership_read | read the selected account's actual group/channel/Community membership and role; unknown is not absence |
| membership_join, membership_leave | operation_id; ordinary verified channel/supergroup join or channel/group leave; durable result and actual readback |
| chat_create | network/account, operation_id, kind (basic_group/supergroup/broadcast/forum), title; about for non-basic creation, explicit initial_member_ids for basic groups |
| chat_inspect | exact native group/channel metadata and creator/forum evidence |
| chat_admin_log_list | native recent channel/supergroup actions; query, filters, admin_ids, exclusive before_id/after_id, limit; historical settings, participant and message evidence |
| chat_statistics_read / message_statistics_read | native selected chat or exact message statistics; graph_names, load_async, dark, zoom_points; eligibility, aggregates, scoped graphs and explicit partial/unavailable evidence |
| chat_configure | operation_id, field, typed value; see [native chat management](MANAGEMENT.md#membership-and-chat-management) |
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
| participant_admin_set | operation_id, positive participant_id, is_admin; optional native rights patch and rank for channels/supergroups; readback compares effective MTProto rights (implied `other`), all concrete rights and exact rank. An explicitly selected, verified bot absent from a broadcast can be admitted directly as an administrator with explicit rights; Telegram does not permit ordinary bot membership there. A recorded definitive preparation failure is `not_submitted`; a lost native effect or readback remains uncertain. |

## Observations and diagnostics

| Method | Scope and selected argument / behavior notes |
| --- | --- |
| checkpoint | none; resolve the target and return the current scoped event cursor |
| wait_event | after (exclusive cursor), match and/or predicate, finite nonnegative timeout_seconds |
| diagnostics | none; read local session/cache, historical association, cursor and observation-failure evidence without connecting |
| events | optional after (sequence cursor), positive limit; local peer observations |
| account_checkpoint | network/account; verify account and return local account event cursor |
| account_events, account_event_search | network/account, after/limit; search additionally accepts match/predicate and returns continuation |
| account_wait_event | network/account, after, match and/or predicate, timeout_seconds; wait in own-account stream |
| observation_recover, account_observation_recover | selected peer or network/account respectively; request native SDK difference catch-up, return local cursor before/after and explicit incomplete status |
| account_diagnostics | network/account; local connection, verified binding status, cursor and safe observation failures |

## Messages, media, artifacts and operation recovery

| Method | Scope and selected argument / behavior notes |
| --- | --- |
| send | caller-generated operation_id, text, optional reply_to, entities and topic_id |
| forward_messages | operation_id, source_target, ordered distinct message_ids, optional mode (forward or copy), source_topic_id and destination topic_id; exact native acknowledgement and destination readback |
| edit_message | operation_id, message_id, text, optional entities; exact outgoing message |
| delete_message | operation_id, message_id, explicit revoke boolean; exact outgoing message |
| send_media | operation_id, filename, exactly one of content_base64 or artifact; optional caption, entities, force_document, reply_to, voice_note, video_note, supports_streaming, mime_type, expected_kind, audio_metadata, topic_id |
| send_album | operation_id, files (ordered media items with filename and content_base64 or artifact and optional caption/entities/expected_kind), optional force_document, reply_to, supports_streaming, topic_id |
| send_payload | operation_id, typed contact, location, venue, live_location or dice payload; optional reply_to and topic_id; exact request-button reference for contact/static location |
| live_location_edit / live_location_stop | exact outgoing message and existing peer/topic/thread route, explicit coordinates for edit, verified native readback |
| message_translate | ordered message_ids, to_lang, optional topic_id or thread_peer_id; native text and UTF-16 entities |
| message_transcribe | operation_id, exact message_id, optional topic_id or thread_peer_id; native acknowledgement may consume trial allowance, pending completion via scoped events; see [content utilities](INTERACTIONS.md#native-content-utilities) |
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
