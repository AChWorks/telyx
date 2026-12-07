# Declarative scenario execution

Telyx runs ordered steps through the same session owner, operation journal
and event journal as ordinary CLI/API/MCP calls. A scenario is not a second
Telegram client, a simulator or a shell script. Product-owned backend
evidence is asserted only through explicitly configured read-only hooks.

**On this page**

- [Practical bot QA recipes](#practical-bot-qa-recipes)
- [Definition](#definition)
- [Composed plans](#composed-plans)
- [Typed predicates](#typed-predicates)
- [Backend assertion hooks](#backend-assertion-hooks)
- [Invoke and reconcile](#invoke-and-reconcile)
- [Selective scenario results](#selective-scenario-results)
- [Qualification](#qualification)
- [Retention and scenario recovery](#retention-and-scenario-recovery)

## Practical bot QA recipes

Start with the application's expected behavior, not the size of the Telegram
method catalog. Use the selected dedicated test account and bot, and save the
original plan privately before submitting it. The following routes share the
same runner and recovery semantics:

- **Test an independently running bot:** use the
  [start and callback example](#dynamic-peers-and-negative-tests). After
  the button action, observe the exact next message or edit, send the
  application's expected input when prompted, and assert its correlated
  response. The [menu/input regression](../tests/test_backend.py) includes
  input and callback evidence from an independent synthetic publisher.
  For invalid input, assert the application's actual rejection message and,
  where it exports evidence, the unchanged business state. An application
  rejection is not a Telegram transport error.
- **Test a dedicated bot transport fixture:** the
  [one-call polling and webhook plans](../qualification/README.md#one-call-hosted-coordination)
  coordinate user and bot actors without an external orchestration loop.
  Do not use those plans as a substitute for an independently running
  application's own response or business logic.
- **Test distinct roles:** reuse the
  [multi-role example](#multi-role-application-journeys) with independent
  same-network accounts and the product's own scoped exports.

### Read-only target regression and matrix diagnosis

Before an effectful bot test, a reusable identity check can compare the
selected native peer with the independently known expected bot ID. If the
same Core also owns that dedicated Bot API actor, verify the two identities
agree. The following illustrative matrix does not send messages or change
bot settings. Replace the scope, numeric expected bot ID, and both run IDs
with your authorized fixture values; use the current replay prefix from
capabilities. The second case deliberately substitutes an incorrect
expected ID to exercise diagnostic handling, not a real provider failure.
Ensure that substituted ID differs from the correct one.

```json
{
  "scopes": {"bot":{"network":"test","account":"tester","target":"demo"}},
  "steps": [
    {"id":"expected","action":"fixture","args":{"value":123456789}},
    {"id":"user_identity","action":"identity","scope":"bot"},
    {"id":"actor_identity","action":"bot_actor_identity","scope":"bot"},
    {"id":"expected_target","action":"assert","args":{
      "actual":{"$ref":"user_identity","path":["result","bot_id"]},
      "equals":{"$ref":"expected","path":["result"]}}},
    {"id":"actor_matches","action":"assert","args":{
      "actual":{"$ref":"actor_identity","path":["result","bot_id"]},
      "equals":{"$ref":"user_identity","path":["result","bot_id"]}}},
    {"id":"is_bot","action":"assert","args":{
      "actual":{"$ref":"actor_identity","path":["result","is_bot"]},
      "equals":true}}
  ],
  "cases": [
    {"run_id":"example-target-ok"},
    {"run_id":"example-target-mismatch","fixtures":{"expected":1}}
  ],
  "result_view":{"mode":"selected","step_ids":["expected_target","actor_matches"]}
}
```

Submit the file with `telyx call scenario_matrix_run < plan.json` or the
corresponding authorized MCP method. With correctly configured identities
the first case passes all six steps. The deliberate mismatch fails
`expected_target` with `assertion_failed`; the later steps are not
recorded. An intentionally failing case makes the matrix unsuccessful
(and the CLI exits nonzero); do not interpret that as a transport failure.
For an ordinary positive regression, omit the deliberate mismatch case.
If a consumer bot has no configured Bot API actor, use the user-side
identity and expected-target assertions without actor-specific steps.

For routine runs use `result_view: {"mode":"summary"}` when the outcome
and diagnostics are enough, or selected evidence when the needed IDs are
known. On failure, read the original run's exact records with
`scenario_status`; do not resubmit effects with a fresh ID for diagnosis.
Use full results when comparing all evidence, especially for small runs.
Compare normalized expected business outcomes, exact actor/correlation
and observed state across *distinct intended* regression runs; timestamps,
run IDs and native message IDs need not be equal. A replay under the same
ID checks retained evidence rather than rerunning the application. See
[selective results](#selective-scenario-results).

## Definition

The terminal **Scenarios** menu authors reusable definitions from the same
typed contracts, selects explicit scopes and earlier-step references, and
saves original run inputs privately for exact recovery. Common step
shortcuts and task-word search do not remove access to the full action
inventory. Quick bot test builds a normal checkpoint/send/wait scenario,
optionally with exact reply-to correlation and button-text evidence.
Reusable and one-time tests use the same run-ID and recovery machinery.
A running, skipped or pre-submission failed step does not invent a durable
operation intent. Status and listing preserve that distinction. Retained
provider evidence is rechecked against current configured authority,
including the verified source association of a Forward/Copy, before
disclosure or replay. Advanced JSON plans use the same runner. See [terminal workflows](TERMINAL.md#use-the-menu).

Submit a JSON object with a stable, caller-chosen `run_id` and an ordered
`steps` array. Each step has a unique `id`, an `action`, and `args`.
Each Telegram-related step has an explicit `scope`: account actions use
network/account; peer actions use network/account/target or a verified
earlier peer association as described below.
The local assertion has no scope. Backend assertions also require
an explicit scope matching the configured hook. Different steps may select
different configured accounts or targets, including different explicit
networks; one network's result is not evidence for another.

Selected supported actions (usage examples, not an exhaustive inventory).
Use [capabilities](RUNTIME.md#capability-discovery) for the exact installed
scenario action list and argument schemas:

| Action | Arguments and result |
| --- | --- |
| account_identity | Verify the selected enrolled account (account scope). |
| account_profile, account_profile_update | Read own native profile or patch explicit first_name/last_name/about fields (account scope). |
| account_authorizations_list, account_authorization_set, account_authorization_revoke | Account scope; kind session/web/passkey for inventory/revoke, exact authorization_ref from inventory for session patch or exact selected revocation. |
| account_security_read | Account scope; native two-step/recovery configuration flags without credentials. |
| account_checkpoint, account_wait_event | Account scope; same local cursor and original wait budget as peer observation; own-account native update evidence. |
| account_observation_recover, observation_recover | Account/peer scope respectively; request SDK difference catch-up, not a complete provider stream or verified mutation. |
| account_privacy_read, account_privacy_set | Account scope; native key and exact ordered rules for replacement, including marked peer exceptions. |
| account_global_privacy_read, account_global_privacy_set | Account scope; explicit native field patches including gift settings, preserve omitted fields. |
| account_notification_read, account_notification_set | Account scope; category users/chats/broadcasts, explicit flags and message/story sound patch for set (default/none/inherit or native ringtone ID). |
| account_notification_exceptions | Account scope; optional category and native compare_sound/compare_stories flags, scoped peer/topic exception inventory. |
| account_autodownload_read, account_autodownload_set | Account scope; native client presets, patch one low/medium/high preset without changing omitted fields/other presets. |
| account_status_read, account_status_set | Account scope; transient native own presence, explicit offline boolean for set. |
| account_preference_read, account_preference_set | Account scope; native preference field and typed value, including signup notification and retention durations. |
| account_usernames_read, account_username_check, account_username_set, account_username_toggle, account_username_order | Account scope; inventory, availability, editable username, associated collectible activation or active order; no purchase. |
| close_friends_read, close_friends_set | Account scope; native contact flags or exact replacement peer_ids; retained related effect evidence. |
| folder_list, folder_set, folder_delete, folder_order, folder_tags_set | Account scope; native filters and explicit field/peer-list patches, ID, order or tag state. |
| folder_invites_list, folder_invite_inspect | Account scope; folder_id inventory or private invite_slug inspection; digest references and native peer identities, not links. |
| folder_invite_export, folder_invite_edit, folder_invite_delete | Account scope; folder_id, explicit peer_ids/title for export, digest reference for edit/revoke; native migration evidence if export converts a basic group. |
| folder_invite_join | Account scope, private invite_slug and explicit peer_ids; verified imported folder and selected memberships. |
| folder_invite_join_reference | Joining account scope, source_account, source_folder_id, invite_ref and explicit peer_ids; resolve the private shared-folder link in Core from a same-network authorized account (e.g. reference export's result.invite.invite_ref). |
| folder_updates_read, folder_updates_join, folder_updates_hide | Account scope, folder_id and explicit peer_ids for join; native pending additions, selected membership or dismiss. |
| folder_leave_suggestions, folder_leave | Account scope, folder_id, explicit peer_ids for leave; empty keeps memberships while removing folder. |
| contacts_list, contact_add, contact_remove | Account scope; contact snapshot, exact marked_id and explicit names for add/rename, or exact marked_id for remove. |
| block_list, block_read, block_set | Account scope; kind main/stories, native paging or exact marked_id and explicit blocked state; verify native blocklist without changing chat moderation. |
| invite_inspect, invite_join | Account scope, private invite_hash; inspection or durable join with verified/pending/unknown outcome. |
| invite_join_reference | Joining account scope, source_account/source_target and invite_ref from an earlier invite administration result; optional admin_id. Core resolves the private link automatically, preserving the same-network source/destination grants and durable outcome. |
| peer_history | Account scope, exact marked_id, optional limit/before_id; no target registration. |
| peer_discover | Account scope, optional query, folder, limit and after; native visible dialog identities. |
| peer_resolve | Account scope, exact marked_id or public username; verify one peer. |
| peer_associate | Account scope, exact marked_id; associate or reuse a stable local peer. |
| checkpoint | No arguments. Verify the selected identity, establish observation and return the latest local event sequence as `result.cursor`. |
| identity | Same identity verification as the direct core method. |
| history | Optional limit, before_id, topic_id; same as direct Core method. |
| account_entitlements_read, account_premium_options, account_stars_balance, account_stars_transactions, account_stars_subscriptions | Account scope; native flags, options, exact balance and scoped paged metadata, no purchase. |
| account_stars_topup_options, account_premium_gift_options, account_star_gifts_catalog | Account scope; native option and gift catalogs, no financial effect. |
| account_star_gifts_inventory | Account scope; received/owned gifts, native offset/limit and next_offset, exact receipt references where supplied. |
| paid_message_revenue_read | Exact user target or monoforum plus selected thread_peer_id; non-refunded Stars spent, not net revenue. |
| account_autosave_read, account_autosave_set, account_ringtones_list | Account scope; defaults and peer exceptions, exact category/peer patch, native sound inventory. |
| account_profile_photos_list, account_profile_photo_upload, account_profile_photo_select, account_profile_photo_delete | Account scope; native pagination, current/fallback photo or video, upload from inline bytes or explicit same-account artifact source, select/delete exact photo_id. |
| account_ringtone_upload, account_ringtone_remove | Account scope; upload and save with mime_type and native document_id readback (including provider conversion), remove exact saved document_id. |
| business_chat_links_list, business_chat_link_create, business_chat_link_edit, business_chat_link_delete | Account scope; own inventory and durable native link lifecycle by link_ref; actual URL retrieval remains direct-only. |
| dialog_alerts_read, topic_alerts_read, monoforum_reactions_read | Exact peer, forum topic or user thread; verify selected unread counter after native continuation. Ordinary peers/topics select mentions, reactions or poll_votes. |
| dialog_read, dialog_configure, dialog_read_history, dialog_draft_set | Peer scope; scoped dialog read, native setting patch, read-through pointer or replacement text draft. |
| membership_read | Read actual group/channel membership and role of the selected account. |
| membership_join, membership_leave | Native ordinary membership change on a peer scope; runner derives its durable operation ID and preserves actual outcome. |
| chat_create | Account scope, kind/title, optional about and explicit initial_member_ids; verified creation and marked_id for a later peer association. |
| chat_inspect, chat_configure, chat_reactions_set | Peer scope; native metadata, typed setting or explicit reaction policy patch; see [management contracts](MANAGEMENT.md#membership-and-chat-management). |
| chat_statistics_read, message_statistics_read | Peer scope; native eligibility, selected graph_names, load_async, zoom_points, dark; message method requires exact message_id; retained leader evidence reauthorized. See [native statistics](MANAGEMENT.md#native-chat-and-message-statistics). |
| chat_usernames_read, chat_username_check, chat_username_toggle, chat_username_order | Channel/supergroup scope; explicit native editable/collectible inventory and verified patch/order. |
| chat_photo_read, chat_photo_history, chat_photo_upload, chat_photo_select, chat_photo_clear | Native current/photo service history; exact scoped bytes or artifact; select by retained message_id or compare-and-clear by returned current_photo_id. Community supports current-photo operations, not ordinary photo history. |
| chat_convert, chat_links, chat_discussion_set | Peer scope; native conversion/link inventory or exact discussion link change. Conversion returns destination_marked_id for a later peer association. |
| chat_direct_messages_read, chat_direct_messages_set | Broadcast scope; verified availability, linked monoforum and configured Stars price; set requires enabled and price_stars; no payment. |
| monoforum_list, monoforum_read, monoforum_history, monoforum_read_history, monoforum_draft_set, monoforum_unread_set | Monoforum scope; user-thread pagination, exact thread_peer_id, verified history/read pointer, native draft and unread mark. |
| Message routing and sender selection | Send/reply/media/album/payload, forward/copy and edit/delete can select a thread_peer_id instead of topic_id. Forward can select source_thread_peer_id. Explicit eligible send_as_id is supported on creation/forward methods, not edits or votes. Telegram may persist it as the default; inspect or set that separately. |
| community_list | Account scope; joined native Communities. |
| community_inspect, community_create, community_collapsed_set, community_configure | Peer scope; exact Community metadata, creation, account-local collapse or typed title/about/linked-peer administration setting. |
| community_link_requests, community_link_set, community_request_decide, community_participant_chats | Community scope; native link-request pages, exact related marked identity or selected participant. Distinguish pending approval from verified linkage. |
| community_participant_ban_set | Community scope; exact participant_id, banned, verify related link/membership effects without automatic restoration. |
| community_requests_decide | Community scope; approve boolean; decide initial pending snapshot and retain per-peer verified outcomes if partial. |
| topic_list, topic_read | Peer scope; native topic pages or one topic_id with available account-specific state. |
| topic_create, topic_edit, topic_pin, topic_delete | Peer scope; verified creation returns topic_id for later references; edit/pin/delete use exact ID and explicit typed fields. |
| topic_notifications_set, topic_draft_set, topic_read_history | Peer scope; exact topic_id plus notification patch, replacement text draft or optional max_id respectively; verify native account-specific state. |
| invite_admin_owners, invite_admin_list, invite_admin_importers | Peer scope; native invite owners, scoped digest references and exact importer pages with mode/offset/limit. |
| invite_admin_create, invite_admin_edit, invite_admin_revoke, invite_admin_delete, invite_admin_clear_revoked | Peer scope; explicit settings or exact revoked-link cleanup and selected admin where applicable. Link retrieval is direct, not scenario evidence. |
| participant_request_list, participant_request_decide | Peer scope, offset/limit or exact participant_id and approve; verified pending requests and decision outcome. |
| participant_invite, participant_remove, participant_restrictions_set | Peer scope; exact participant_id, native invitation/removal or explicit rights/expiry patch. |
| participant_read, participant_list | Peer scope, exact participant_id or native mode/query/offset/limit; actual participant role and rights. |
| participant_admin_set | Peer scope, exact positive participant_id, is_admin, optional rights patch and rank; durable native admin role change. |
| send | text, optional reply_to, entities, topic_id; Core returns recorded send operation. |
| forward_messages | Literal `source_target` in the destination account/network, ordered `message_ids`, optional mode (forward or copy), source_topic_id and destination topic_id; native acknowledgement and readback. |
| edit_message | `message_id`, `text`, optional `entities`; exact outgoing message. |
| delete_message | `message_id`, explicit `revoke`; exact outgoing message. |
| send_media | `filename`, exactly one of `content_base64` or `artifact`, and optional caption/entities, document, voice/video, reply, topic_id and streaming options; same as the [runtime media method](INTERACTIONS.md#media-and-deletion-observations). |
| send_album | Ordered `files` and optional topic_id and album options; same as the runtime media method. |
| fixture | Local, unscoped literal JSON `value`; returns it as result for reuse by later references. |
| download_media | `message_id`, optional `topic_id` or `thread_peer_id`; read the actual attachment and retain metadata, size and SHA-256 (not the attachment bytes). Compare the returned digest/size with an expected value using `assert`. |
| download_artifact | `message_id`, optional `topic_id` or `thread_peer_id`; verified stored reference usable by a later scoped send; keep bytes until recovery is complete. |
| send_payload | Explicit typed contact/location, optional exact request-button reference, reply_to and topic_id. |
| bot_start | Selected destination, native start_param, optional same-account source_target for group start; exact command message and digest. |
| bot_actor_send_reply_markup | Bot actor and chat_id; text/entities and typed reply_markup (keyboard/remove/force_reply), optional topic_id/reply_to. Recipient history is independent evidence. |
| account_message_effects_list | Read provider effect identifiers as decimal strings and native Premium eligibility. |
| message_translate | Translate explicit ordered messages on their verified peer/topic/thread route; retain native positional evidence. |
| message_transcribe | Initiate a journaled native transcription; may consume trial allowance. Observe pending completion through `wait_event` using exact acknowledgement identifiers. |
| sticker_sets_list, sticker_set_read, custom_emoji_read | Account-scoped metadata reads; exact decimal document/set IDs and explicit missing/partial results. See [content utilities](INTERACTIONS.md#native-content-utilities). |
| message_read_receipts | Read exact private outgoing or group message receipts; distinguish unavailable/partial observations. |
| message_moderate_delete | Explicit exact message IDs and native admin rights; verify absence; never a broad history purge. |
| bot_share_peers | Private bot scope, explicit existing peer_ids and current button reference; native request_id, shared_peer_ids and service message ID. |
| click | `message_id`, `row`, `column`, exactly one `callback_key` or `button_key`, optional `topic_id` or `thread_peer_id`; recorded action on the exact keyboard. |
| wait_event | `after` (exclusive event sequence), nonempty exact-field `match` and/or typed `predicate`, finite nonnegative `timeout_seconds`. Returns the first matching recorded event. |
| assert | `actual`, exactly one of `equals` or `predicate`. |
| backend_assert | Literal `hook` alias; `correlation`, `path`, exactly one of `equals` or `predicate`; comparison of explicitly exported backend evidence. See [Backend assertion hooks](#backend-assertion-hooks). |

Arguments may contain references to earlier step responses (including a matched
expected error):
`{"$ref":"step-id","path":["result","message_id"]}`.
String path components select object keys; nonnegative integer components
select array positions. A reference resolves to a JSON value, never to
executable code or a second interpreted reference. Scopes and actions are
explicit; delegated account, action and peer grants apply to every scoped
step, including both source and destination for Forward/Copy. The source
selector is a literal so its authority can be checked before earlier effects.
A top-level `scopes` object can name reusable literal scope objects
and a step can refer to one by its string alias. A fixture step has no scope
and returns its JSON value without evaluating any embedded references.
Use it for test inputs and expected values, not credential material or
binary artifact storage. Private invitation arguments belong in the explicit
invite_hash input. Guided review hides that input; an exact locally saved
plan using a raw private invite is private credential-bearing material.
For an invite created by an authorized account, prefer a direct reference
to the invite_ref returned by invite_admin_create or invite_admin_list;
the joining step can use invite_join_reference without the raw link. A pending
join request must be asserted as pending_approval, not as membership. Known fixture references are checked before
external steps when their arguments are resolvable. Aliases resolve into the
same scoped action contract and plan fingerprint. The definition is checked
before execution, including
literal field validation; values dependent on previous results are validated
when resolved. There is no arbitrary step-count or timeout cap imposed by
the runner; actual storage, SDK and provider limits still apply.

### Dynamic peers and negative tests

A peer action may use a scope like
`{"network":"main","account":"tester","target_from":"associate"}`,
where the earlier named step is a successful `peer_associate` on that
same network and account. Its result supplies an exact verified local
alias and marked identity; the runner rechecks the association and grant
before executing and retains the actual selected scope in the run.
A fixture, unrelated account or arbitrary result object cannot supply a
dynamic peer scope. Backend assertions and Forward/Copy source selectors
retain their explicit scope requirements.

A step can declare `"expect_error":{"kind":"provider_rejected","provider_error":"ChannelPrivateError"}`
(the provider error class is optional). A matching definitive error passes
that step, retains the real unsuccessful response and records the matched
expectation. An unexpected success or nonmatching error fails the test.
A recorded `not_submitted` failure is also definitive;
its error kind must match the expectation. Pending and uncertain effects
never satisfy an expected negative outcome;
inspect the same operation and actual state. A confirmed request for
membership approval is a successful request, not a completed join.

Example (illustrative aliases and expected text; adapt to an authorized bot's
actual behavior and use a new run ID for each new intended test):

```json
{
  "run_id": "example-001",
  "steps": [
    {"id":"before","action":"checkpoint","scope":{"network":"main","account":"tester","target":"demo"}},
    {"id":"send","action":"send","scope":{"network":"main","account":"tester","target":"demo"},"args":{"text":"/start"}},
    {"id":"reply","action":"wait_event","scope":{"network":"main","account":"tester","target":"demo"},
     "args":{"after":{"$ref":"before","path":["result","cursor"]},
             "match":{"kind":"message","outgoing":false,"text":"Ready",
                      "reply_to":{"$ref":"send","path":["result","message_id"]}},
             "timeout_seconds":30}},
    {"id":"click","action":"click","scope":{"network":"main","account":"tester","target":"demo"},
     "args":{"message_id":{"$ref":"reply","path":["result","message_id"]},
             "row":0,"column":0,
             "callback_key":{"$ref":"reply","path":["result","buttons",0,0,"callback_key"]}}},
    {"id":"ack","action":"assert","args":{"actual":{"$ref":"click","path":["result","callback_acknowledged"]},"equals":true}}
  ]
}
```

The actual fixture also waits for and correlates the edited message.
Use a fresh challenge or other meaningful application-specific correlation
where more than one concurrent message could satisfy a generic filter.
Use a wait match such as `{"kind":"delete","message_id":{"$ref":"upload","path":["result","message_id"]}}`
after a media/text send to correlate a real observed deletion. An explicit
delete_message step can request deletion of an exact outgoing message; a
wait step never performs deletion or synthesizes an event when a message is
absent from history. Media metadata can be referenced and
asserted like other result values.

## Composed plans

The same runner supports optional step fields `phase`, `parallel_group`,
`parallel_lane` and `when` in imported JSON. Default phase is `main`. Order phases as
`setup`, `main`, `compensation`, `teardown`; any can be omitted.
A false `when` assertion skips that step without resolving its effect
arguments; use the same `actual` and `equals` or `predicate` syntax as
an assert, including references to earlier results. A skipped step is
reported distinctly and is not an effect or a failed assertion.

Consecutive steps with the same explicit `parallel_group` run concurrently
within a single phase. Without a lane, every member is independent:
references must select completed earlier groups/steps, not siblings.
An optional nonempty `parallel_lane` names a sequential chain within the
group. Steps in the same named lane execute in plan order and may reference
its earlier steps, including conditions and dynamic peer associations.
Different lanes and unnamed members run concurrently; cross-lane references
inside the group are invalid. Lane names are local to their group; they
do not create a new executor or alter scopes. A group is still a barrier:
subsequent groups can refer to completed steps from all its lanes. The
Core's existing account, actor and queue locks continue to apply.
The runner drains in-flight work and retains per-step outcomes in plan order.

Use this for time-sensitive bot exchanges: prepare the exact reply and
button in earlier steps, then place the user click and independent user
observation in one lane and matching native callback capture, exact answer
and edit in another. The bot lane can reference its captured update key
without another client round trip. See [matched capture](INTERACTIONS.md#continuous-capture-and-authenticated-webhook-ingress)
for its observation contract and the [hosted qualification plan](../qualification/README.md#one-call-hosted-coordination)
for a complete example.

A definite failure stops new setup/main work after the current group and
invokes the explicitly declared compensation phase, then teardown. Within
a named setup/main lane, a definite failed step skips the later steps of
that lane; independent lanes drain their own chains (so a response already
needed by a sibling is not abandoned solely because another lane failed).
An uncertain effect or interrupted journal prevents further unsubmitted
steps across lanes or independent parallel members. On resuming either kind
of group, reconcile already submitted IDs before starting fresh work.

If a retained outcome cannot be retrieved (for example because its
source identity needs verification), the run remains interrupted with
`operation_recovery_unavailable`. The original step remains unfinished;
other accessible submitted IDs can reconcile, but no new sibling or
cleanup work starts. Inspect the original operation through the applicable
authorized lookup, restore the valid recovery prerequisites, and resume
with the same plan and run ID. A lookup failure is not a provider outcome.

Teardown also runs after success or cooperative cancellation; compensation
is skipped on success.
Cleanup must name its exact intended resources and use conditions to avoid
acting on skipped or failed setup. Unknown/pending external effects are
not automatically compensated: reconcile already submitted operations
before further work. This is not a transactional rollback. A failed main
step remains a failed run even if compensation succeeds.

Call `scenario_cancel` with the exact run ID to persist a cooperative
stop request. This does not interrupt a dispatched Telegram effect.
Read-only event waits and matched captures are cooperatively cancelled;
an already dispatched native polling request drains before releasing its
queue lock. A cancellation prevents new setup/main lane steps. Already
dispatched effects drain, then declared compensation/teardown runs if
effects are settled. A
cancelled run is terminal and is not replayed as a new execution.
After an interruption, provide the original plan and run ID to recover
any outstanding effect/cleanup, including a recorded cancellation.
The operator or an appropriately scoped delegate controls the run.

### Parameterized matrix

Use `scenario_matrix_run` with one `steps` template, optional shared named
`scopes`, explicit `cases` (each with its own distinct stable `run_id`,
optional named scope overrides, and `fixtures` mapping fixture step IDs
to replacement JSON values), and optional `parallel: true`. Each case is
expanded and preflighted before any case begins, including the saved
backend-source bindings of unfinished runs. A preflight rejection identifies
the zero-based `case_index` when the expanded case is known. Cases are independent,
use the same scenario-run authority, journal and operation IDs, and retain
separate outcomes. Each case rechecks preflight at execution; a later change
can still reject an independent case. There is no second matrix journal,
implicit retry, automatic Cartesian expansion or cross-case rollback. A
repeated request uses the same case IDs; inspect/recover/cancel individual
runs as needed. If the transport cannot correlate a nested result to its
requested run, reconcile the original `case_run_ids` rather than resubmitting
under new IDs.
Import the same JSON through the Terminal to retain each expanded input.

## Typed predicates

The same declarative evaluator serves assertions, backend evidence and
event matching. A field predicate uses an optional `path` (default empty
for the whole document). String components select object keys; nonnegative
integers select array positions. The following operators are supported:

- `equals` with `value`: strict JSON equality (including types).
- `exists`: true for an existing field including JSON null, false for missing.
- `type` with `value`: null, boolean, integer, number, string, array, object.
- `contains` with `value`: substring, exact array member or object key.
- `gt`, `gte`, `lt`, `lte` with numeric `value`: numbers only, not booleans.
- `glob` with `pattern`: case-sensitive string glob (not a regex).
- `all` / `any` with nonempty `conditions`; `not` with one `condition`.

Missing values do not equal null or pass field comparisons. Negation follows
ordinary boolean logic. There is no expression execution or provider call.
For example, wait for an incoming message with matching text and a button:

```json
{"match":{"kind":"message","outgoing":false},
 "predicate":{"op":"all","conditions":[
   {"op":"glob","path":["text"],"pattern":"Ready*"},
   {"op":"exists","path":["buttons",0,0]}
 ]}}
```

When both filters are supplied, both must pass. Add the required cursor,
timeout and scope to an actual wait. In an assert step, the predicate is
relative to `actual`; in a backend assertion it is relative to the selected
evidence value. Known predicate parts are validated before effects;
references are resolved and validated when their values become available.
Legacy equals/match requests and completed journal results remain valid.

## Backend assertion hooks

The product under test owns the evidence and its meaning. Telyx does not
execute product commands, query arbitrary databases or assume that a
Telegram reply proves a backend effect. The initial source kind is a
read-only JSON file; additional source kinds can be evaluated against
the same scoped, explicit contract when a real consumer needs them.

In the private runtime registry (`config.json`), add an optional
`backend_hooks` mapping alongside `accounts`:

```json
{
  "backend_hooks": {
    "order_probe": {
      "kind": "json_file",
      "network": "main",
      "account": "tester",
      "target": "demo",
      "path": "/private/test-product/evidence.json"
    }
  }
}
```

This is an illustrative registry fragment, not a complete configuration.
Use the existing offline `configure` workflow described in
[LIFECYCLE.md](LIFECYCLE.md) and restart the core to change mappings.
The aliases must identify an existing configured account/target on the
specified network. A relative path is resolved against the Telyx state
directory. The containing directory must already exist; it and the
regular evidence file must be operator-owned and private (e.g. 0700/0600).
The file can be published later. At configuration load the containing
directory is canonicalized. At read time every component of that canonical
directory path is opened relative to its parent without following symlinks;
a redirected ancestor, parent or evidence-file symlink cannot substitute
another source. Only the containing directory and regular evidence file
need private ownership/permissions; ordinary searchable ancestors work.
The publisher may atomically replace the regular file without changing the
configured source binding. Special files are not read as evidence.
Only the operator chooses the source; a scenario cannot
supply a filesystem path, URL, command, query or credentials.

The product publishes a complete UTF-8 JSON snapshot by atomic replacement
of its configured file (write a temporary private file, flush/fsync, rename
and fsync the directory). The publisher owns concurrency and retention;
Telyx does not edit, truncate or delete the file. Version 1 has exactly
two top-level fields:

```json
{
  "version": 1,
  "records": {
    "challenge-unique-to-this-journey": {
      "state": "callback_accepted",
      "callback_count": 1
    }
  }
}
```

The record key is an exact application correlation string, not a path,
pattern or query. Export only evidence authorized for this hook and its
scope; never export tokens, session material, customer data or unrelated
private records. Use a fresh unique correlation for each new intended
journey and publish the relevant state before the product response or
other synchronization point that the scenario waits for. Telyx verifies
the selected record, not its age or the publisher's claims about
application correctness. It does not automatically wait, poll, execute
a hook, or infer a missing record from a Telegram response.

For example, after observing a correlated reply or edit, append:

```json
{
  "id": "backend-confirmation",
  "action": "backend_assert",
  "scope": {"network":"main","account":"tester","target":"demo"},
  "args": {
    "hook": "order_probe",
    "correlation": "challenge-unique-to-this-journey",
    "path": ["callback_count"],
    "equals": 1
  }
}
```

`hook` is a literal alias. Other arguments can reference earlier step
responses, as for other scenario actions. `path` selects object keys
and nonnegative array indices within the chosen record; an empty list
selects the whole exported record. Equality is strict JSON equality; a typed
predicate evaluates the selected value using the shared rules above.
A completed response contains the hook alias, correlation, selected path,
source kind and configuration fingerprint, actual value and expected
value (or the applied predicate). The fingerprint identifies the configured source, not a content
hash or a signature. A backend assertion uses local association guards,
not live Telegram identity verification. Only the selected evidence is
retained, not the source document or the filesystem location.
Known token-shaped input/evidence is rejected before retention or reuse;
the exporter must exclude other secrets by design.

Unknown aliases, incompatible scope and invalid literal arguments fail
preflight before scenario reservation or earlier steps execute. This
includes invalid literal components of a mixed literal/reference path
and invalid container shapes. For every typed scenario action, an enclosing
list or object cannot stand for a scalar merely because it contains a
reference; only a direct reference can defer validation of the entire
value. Nested references remain valid inside JSON-valued fields such as
a wait match. Only actual reference-dependent constraints are deferred
until execution. Exact terminal replays and completed step evidence are
not revalidated against newer argument rules; existing scope and identity
guards still apply. Missing files, unreadable/private
state failures, malformed documents (including duplicate JSON keys and
non-finite numbers), missing correlation/path and sensitive evidence are
distinct structured failures. A value mismatch is `assertion_failed`.
All stop later steps; a successful read alone is not a passed assertion.

The journal binds each hook step to its configured source before execution.
An unfinished run cannot silently switch its hook source on resubmission
(`backend_hook_configuration_changed`); restore the original mapping and
reconcile the same run. A completed assertion is historical evidence and
is never re-read during terminal replay or recovery. An unfinished read
can be repeated on explicit resume, because it has no external mutation;
it observes the then-current snapshot for the same correlation and
configured source. Missing/unavailable evidence is a recorded terminal
failure, not a retry instruction. Reconcile any earlier Telegram effects
before starting a new intended scenario.

The dedicated fixture can publish independent application evidence with
[`--evidence-file`](../qualification/README.md#optional-product-side-evidence).
That fixture demonstrates the contract without a consumer-specific DB
or changes to the underlying Telegram session primitives.

### Multi-role application journeys

For a workflow shared by a customer and an administrator, use distinct
enrolled accounts on the same network, with a verified association to the
product's bot for each account. Give the two exact scopes descriptive
names in `scopes`; configure a separate, appropriately scoped hook
alias and product-owned evidence export for each role. The product's
role checks and state transitions are independent of Telyx's account
delegation: a successfully delivered customer command can legitimately
receive a denial from the application. Assert the correlated denial
message and unchanged application state, not a Telyx transport error.

A useful sequence is: customer creates a synthetic request and observes
its reply; customer attempts the restricted action and verifies the
denial and unchanged approval count; administrator selects the same
application correlation and clicks the button observed in that
administrator's own chat; administrator checks the independently exported
approval state; customer reads back the final state. Take role-specific
checkpoints, use each message's exact reply-to or observed button key,
and assert the original correlation in the appropriate hook. Do not
assume message IDs or cursors from one account identify the other
account's conversation.

Reuse one template with distinct caller-owned case IDs and fresh
correlations in fixture overrides. Cases may be submitted in one
`scenario_matrix_run` call when their application resources are independent.
If a later assertion fails, inspect the original case/run and operation
IDs; a terminal replay does not issue the earlier commands again. A scope
override is not a hook override: the literal hook alias must still match
the resolved scope. The operator owns the configured evidence mapping.

The [offline role-workflow regression](../tests/test_backend_roles.py)
is a concrete example using two synthetic same-network identities, a
shared application fixture with separate role exports, a positive
approval journey, an intentionally failing backend assertion and exact
retained replay through the private API. It proves the composition at
the synthetic application/provider boundary, not the actual role policy,
UI, database or live Telegram behavior of any consumer bot.

## Invoke and reconcile

With the same core running, use the existing local API/CLI or either MCP
transport. For CLI, keep the plan in a private file if it contains test data.

```sh
telyx --state /private/telyx call scenario_run < scenario.json
printf '%s\n' '{"run_id":"example-001"}' |
  telyx --state /private/telyx call scenario_status
```

Discover retained runs without a new Telegram connection:

```sh
printf '%s\n' '{"status":"passed","limit":20}' |
  telyx --state /private/telyx call scenario_list
```

The list returns summaries and next_offset (or null); an optional scope
filters started steps by their explicit association. Unavailable or
incompatible historical identities are skipped. Pagination describes the
current local journal, not a frozen snapshot. Use scenario_status for the
full retained result and save the JSON locally when an export is needed.

REST: POST `/v1/scenario_run` with the definition,
POST `/v1/scenario_status` with the run ID, or POST `/v1/scenario_list`
with the filter object. MCP tools use the same names with the `telyx_`
prefix. No new socket, credential or network exposure is required.

Results contain the run ID, status, creation timestamp, ordered started
steps, step timestamps, recorded identity and response. Newly completed steps
also record `completed_at` (UTC) and `attempt_duration_ms` (monotonic
duration of the completing attempt, not the total elapsed time across
interruption and recovery). Earlier records are not rewritten. The recorded
identity is historical evidence, not current live identity verification.
The same scope guards as the underlying core apply to stored results.
For `scenario_run` and `scenario_status`, CLI exit 0 means the run passed,
not merely that a status lookup succeeded. `scenario_cancel` acknowledges
the stop request; inspect the actual run status to confirm settlement.

- `passed`: all required step expectations succeeded; conditional or
  unneeded compensation steps may be skipped. An identical submission
  returns the stored result without any additional step execution.
- `failed`: a step reported an assertion failure, observation timeout,
  invalid dynamic argument, provider failure/unknown effect or another
  structured error. New setup/main work stops according to the
  [composed-plan rules](#composed-plans). Already dispatched work drains;
  declared compensation/teardown may run after a definite failure. Unsettled
  effects block additional unsubmitted steps, including cleanup. A repeated
  identical submission returns the same terminal result.
- `running`: a run with this ID is active. A duplicate submission returns
  its progress rather than starting a second run.
- `interrupted`: the run did not reach a terminal step result. Inspect the
  recorded steps and underlying operation IDs. Explicit submission of the
  exact original plan and run ID resumes at the first unfinished step;
  completed steps are not re-executed. No run is automatically resumed on
  startup. A restored snapshot has a distinct reconciliation boundary; see
  [state recovery](STATE.md#private-state-backup-and-restore) before
  attempting to continue restored unfinished work.
- `cancelled`: a cooperative stop settled without a failed step expectation
  or unresolved effect. Already dispatched effects and applicable declared cleanup may
  have run; inspect retained steps and outcomes. An identical submission
  returns the terminal result, not a new execution.
- `outcome_unknown`: the caller or runner could not obtain a reliable
  run state. Reconcile by run ID before doing anything further.

### Selective scenario results

By default, `scenario_run`, `scenario_matrix_run` and `scenario_status` still
return the full recorded step evidence. Machine callers can opt into a
response-only selection by adding a top-level `result_view` object:

- `{"mode":"full"}` (or omit `result_view`): unchanged complete result.
- `{"mode":"summary"}`: original run identity, status, ok, timestamps,
  error and cancellation fields, plus `step_counts` and `diagnostics`.
  Counts distinguish passed, failed, skipped and unfinished *recorded*
  steps (not a guessed total plan length). Matched negative expectations
  count as passed, and an unexpected success counts as failed. All
  failed and unfinished steps and unsettled effects are represented,
  including available scope, expectation mismatch, error, outcome and
  original operation ID. An unfinished durable step may have a derived
  operation ID before submission: it is not proof that the operation
  was submitted or pending. Inspect that exact operation if needed.
- `{"mode":"selected","step_ids":["check","send"]}`: the same summary
  with `selected_steps` in request order. Each entry identifies `step_id`,
  `availability` ("retained" or "not_recorded"), and `record` (the exact
  redacted full step record, or null). A retained unfinished step has
  `response:null`; `not_recorded` means there is no started record for that
  ID, which may be unstarted or unknown. The journal does not retain a
  second plan definition from which to distinguish those cases.

Compact results explicitly report `result_view`, omit the full `steps`
array, and do not silently truncate diagnostics or selected records.
Matrix applies the requested view independently to every case while
retaining the outer case IDs and statuses; a rejected or unknown case
without retained evidence still returns its original error envelope.
A selection changes neither the immutable plan/fingerprint nor the
execution, operation IDs, authority, cancellation, replay, retention,
or saved evidence. Selection by original step ID precedes redaction;
returned IDs/records retain the full evidence's redaction. A durable
recovery locator must have the existing scenario operation-ID format
(`scenario:` followed by a lowercase SHA256 hexadecimal digest).
For a redacted step ID, the format alone does not establish exact
correlation with its hidden original; selected evidence can be checked
against the original requested ID. If a transport cannot verify a
redacted identity, reconcile the original run rather than substituting
a new ID. Current scope and related-evidence
checks still apply to all retained steps, not just the selected subset.

For a failed test, inspect the summary first, then retrieve the exact
step records needed for diagnosis, without replaying the run:

```sh
printf '%s\n' '{"run_id":"existing-run","result_view":{"mode":"summary"}}' | telyx call scenario_status
printf '%s\n' '{"run_id":"existing-run","result_view":{"mode":"selected","step_ids":["check","send"]}}' | telyx call scenario_status
```

Use the same fields on the authorized MCP tools or private REST calls.
A missing/expired or inaccessible run still returns the ordinary
rejection, not an empty successful summary. The guided Terminal keeps
its full-evidence workflow; its imported plans are execution intent,
not response-view requests. For exact recovery preserve the original
plan and run ID.

### Immutable intent and recovery

The immutable plan fingerprint prevents changing the plan under an
existing run ID. Preserve the definition separately; the journal stores
the fingerprint, started steps, outcome evidence and timestamps, not a
second copy of the complete plan. Step snapshots preserve what was
observed for scenario assertions/recovery. The core operation journal is
the authoritative record of Telegram mutations. Each durable scenario
operation uses a stable operation ID derived from run ID and step ID. If a remote result
was recorded but scenario-step persistence failed, resume reconciles the
same operation instead of sending again. File bytes are not duplicated into
the operation or scenario journal; retain the original private definition
and its exact payload for recovery. The guided terminal publishes the
immutable plan before execution and synchronizes its directory on both
initial publication and exact-input reuse. A conflicting input or failed
directory synchronization does not start the scenario. A completed download step retains only
metadata, size and digest of the actual downloaded representation; terminal
replay uses that evidence without downloading again. Use only appropriate test data.
A pending mutation cannot advance
the scenario until its result is known; unknown outcomes stop execution.

Historical scenario responses, including nested assertion values, use the
same token-shaped text redaction as other results. The original private
journal rows and completed step outcomes are retained, and terminal replay
does not re-evaluate a stored assertion. If recovery would resolve a
credential-bearing value from an earlier step, the unfinished step fails
with `scenario_sensitive_reference` rather than forwarding the secret or
substituting a placeholder as a new operation/assertion input. Non-sensitive
references (including scoped callback keys) continue to work. If an earlier
remote effect was already attempted, its durable operation remains
inspectable; this error is not evidence that no previous effect occurred.

Do not generate another run ID just to repeat an uncertain effect.

A checkpoint and the original wait start time survive interruptions.
Scenario waits reuse the [interactive observation engine](INTERACTIONS.md#interactive-test-and-diagnostics),
including its timeout diagnostics and monotonic active-wait budget.
A resumed wait retains its original recorded UTC start and deadline.
Observation timeout is not proof that the bot did not act. History is the
separate provider reconciliation path. The runner does not infer missing
events or claim universal exactly-once delivery. On graceful core
shutdown, a waiting scenario is interrupted, not marked as a failed test.

Scenario tables, including source bindings for backend assertions, are part
of the same private SQLite journal. Follow the [journal migration and
recovery rules](STATE.md#journal-migration-and-recovery) and
[backup/restore rules](STATE.md#private-state-backup-and-restore). Older
runtimes may reject newer journal versions, registry fields or actions;
removing a hook field does not establish downgrade compatibility. Preserve
the private journal across upgrades and do not restore an older snapshot
over newer evidence without reconciling intervening operations.
Scenario step evidence can contain message content; protect it like the
core journal, never put secrets or private results into GitHub or general
logs. No automatic data deletion.

## Qualification

The existing private fixture guide and runtime qualification script are
reused. In `qualification/probe_runtime.py`, mode `scenario` exercises the
actual installed runner against the authorized dedicated bot via native
Streamable HTTP MCP, verifies the CLI/local API/stdio MCP results and
checks real provider history. Mode `scenario-recover` compares the stored
run after core restart without new effects. The latest scenario evidence is
kept separately from the earlier single-operation journey. The script
does not enroll accounts or provision/rotate/delete bots.

Offline tests exercise the independently published backend fixture,
strict assertion results, configuration and recovery, and the same
CLI/REST/native MCP paths. Offline evidence alone does not establish live
Telegram qualification. Actual installed/hosted callback coordination and
independently correlated application-fixture evidence are recorded in
[Issue #28](https://github.com/AChWorks/telyx/issues/28); representative
installed and remote ChatGPT acceptance is recorded in
[Issue #27](https://github.com/AChWorks/telyx/issues/27). See the
[release evidence](https://github.com/AChWorks/telyx/releases) for published
versions and the [roadmap](https://github.com/AChWorks/telyx/issues/29) for
subsequent integrated evidence and remaining paths. These specific native
journeys do not establish every provider variant, real multi-human
workflow, consumer application or graphical client behavior.


## Retention and scenario recovery

Use the [local retention policy](STATE.md#configurable-local-retention).
A retained terminal run returns its exact recorded result; a retained
interrupted run can resume its original plan and ID, including deterministic
operation identities from earlier replay generations. Unfinished or
uncertain runs and linked operation evidence are not aged out. Settled
runs and their linked results become eligible according to their independent
configured lifetimes and the maintenance-time cutoff. Do not expect
indefinite artifact bytes, event observations or terminal results.
An expired/unrecorded old run ID returns `history_unavailable` without
executing steps. Obtain result.replay.new_id_prefix through capabilities
before allocating a new run ID and append a unique caller suffix; do not
replace the ID of an unresolved journey to rerun it. A wait with an expired
event cursor reports that fact rather than asserting absence of an event.

### Native interaction and Quick Reply journeys

Account-scoped profile actions also expose emoji-status inventory/set/clear,
personal-channel inventory/set/clear and Business intro, greeting and away
configuration. Greeting/away can reference the shortcut ID of an earlier
Quick Reply creation step; use explicit recipient rules and a native
schedule. Account-wide grants and related-peer authority are rechecked for
stored evidence. Provider entitlement is not inferred from synthetic tests.


The same scenario engine can connect search, pin/reaction, poll creation,
voting, scheduled queue operations and assertions. Use scheduled_create_media
or scheduled_create_payload for typed content, scheduled_edit_media or
scheduled_edit_payload for replacement, and the returned scheduled_id for
read/cancel/send. The returned ordinary message ID after delivery belongs to
a different namespace. Reference native IDs from
prior results rather than guessing them. In a poll vote, an element of
`option_sha256` can reference a prior poll result; the literal elements of
typed arrays still validate during preflight, and all resolved values validate
again before any effect.

Account-scoped Quick Reply creation (formatted text,
`quick_reply_append_payload` with native contact/location, or
`quick_reply_append_media` with native file content) yields `shortcut_id`
and `shortcut_message_id`. Use both IDs for quick_reply_edit_media. For an
existing file artifact, artifact_source identifies its original target and
optional topic/thread within this account; the artifact reference and scope
can be typed prior-step references. Inline content needs no artifact source.
Business connection and peer-state methods use
the same durable scenario path, with related identities checked for live
and retained evidence. Free suggested-post scenarios can propose, read and
decide on the exact native user thread; file and contact/location proposals
use suggested_post_propose_media_free and suggested_post_propose_payload_free; use separate authorized actors and
explicit operation inputs. A confirmed proposal decision is not evidence of
publication or payment. Scoped artifact references need the same topic or
thread fields on later storage/read/send steps. A following peer-scoped `quick_reply_send` may use
these references, including a reference within the optional
`shortcut_message_ids` array. Its result contains ordinary delivered
`message_id` values separately. Delete the template in an explicit teardown
step if the scenario requires it. A stable run ID reuses recorded completed
effects; unknown delivery is not silently retried. Use dedicated test
resources with explicit authority; the included synthetic journeys do not
connect to a real Telegram account.

### Native inline result journeys

Use `inline_query_read` in the intended destination scope with the inline
bot alias as `source_target`. Select the returned `query_ref` and one
`results[index].result_ref` via scenario references in `inline_result_send`.
The exact query/result and destination association are retained; an expired
result requires a fresh native query and explicit selection. Confirmed
delivery does not imply exact rich-content equality: assert
`content_verified` when the expected content is fully observable. The same
source identity and existing authority checks apply to retained results.

### Bot actor actions

Use `bot_actor_identity`, `bot_actor_chat_read`, `bot_actor_member_read`,
`bot_actor_updates_peek`, `bot_actor_updates_capture`, `bot_actor_updates_ack`,
`bot_actor_send`, `bot_actor_send_payload`, `bot_actor_live_location_edit`,
`bot_actor_live_location_stop`, `bot_actor_send_media`,
`bot_actor_send_album`, `bot_actor_edit_media`, `bot_actor_edit`,
`bot_actor_delete`, `bot_actor_answer_callback`,
`bot_actor_business_read`, `bot_actor_transfer`, `bot_actor_caption_set`,
`bot_actor_keyboard_set`, `bot_actor_poll_send`, `bot_actor_poll_stop`,
`bot_actor_pin_set`, `bot_actor_reaction_set`, `bot_actor_chat_action`,
`bot_actor_business_message_read`, `bot_actor_business_message_delete`,
`bot_actor_inline_answer`, `bot_actor_inline_callback`, `bot_actor_inline_edit`,
`bot_actor_guest_answer`, `bot_actor_rich_send`, `bot_actor_rich_edit`,
`bot_actor_draft_send`, `bot_actor_topic_create`, `bot_actor_topic_edit`,
`bot_actor_widget_send`, `bot_actor_shared_widget_send`, `bot_actor_widget_answer`,
`bot_actor_widget_edit`, `bot_actor_shared_widget_edit`, `bot_actor_inline_widget_edit`,
`bot_actor_ephemeral_send`, `bot_actor_ephemeral_edit`, `bot_actor_ephemeral_delete`,
`bot_actor_ephemeral_callback`, `bot_actor_live_photo_send`, `bot_actor_live_photo_edit`,
`bot_actor_topic_action`, `bot_actor_join_request_decide`,
`bot_actor_join_query_answer`, `bot_actor_join_query_webapp`,
`bot_actor_member_admin_set`, `bot_actor_member_permissions_set`,
`bot_actor_member_ban_set`, `bot_actor_member_label_set`,
`bot_actor_chat_permissions_set`,
`managed_bot_access_read` and
`managed_bot_access_set` in typed scenarios. The scope selects the acting
bot; destination IDs are explicit action arguments. Reference the returned
Bot API message ID for later bot-side edits or deletion. User-session
history and clicks have their own native IDs. Album results expose ordered
`message_ids` and per-message source/metadata; reference an exact member
for media replacement, independent recipient readback or explicit cleanup. Related identities, including
the Business owner and access-setting recipients, remain subject to
authority at execution and retained evidence readback. Update peek does not
acknowledge or guarantee delivery of any queued event. Capture and peek accept optional native long-poll `wait_seconds` without holding ordinary actor mutation locks. To process a page,
capture it and use a reference such as
`{"$ref":"capture","path":["result","update_keys"]}` as the explicit
acknowledgement argument only after consuming the selected observations.
Reference a captured callback's `update_key` to answer it after queue
acknowledgement. Guest answers and inline edits similarly reference exact
captured update keys. Alternatively use the confirmed guest answer
operation ID as `source_operation_id` and its returned `inline_message_id`
for an inline edit. Use the returned topic ID for a subsequent private
topic message or draft. A draft acknowledgement does not imply a persisted
message. Widget workflows can reference the returned `widget.id` to
resend or update shared widgets, and captured update keys to answer
widget queries. Widget rendering needs independent real-client evidence.
Rich media accepts staged scoped artifacts, including nested references
to an earlier fixture's artifact ID/size; use the same acting-bot scope.
Inline edits require captured inline-message or confirmed guest-answer
evidence and native eligible media sources. The same unknown-destination
authority applies to either reference. For ephemeral follow-ups, reference the returned
`ephemeral_message_id`, `chat_id` and `receiver_user_id` rather than a
persistent message ID. Recipient ephemeral observations are distinct
from history and may expire. Use `live_photo_component` on download
actions to verify photo and motion bytes separately. Provider
acknowledgements never substitute for independent client observations.
The typed inline answer accepts either the existing `articles`
or `results` (rich/text/widget articles, contact/location/venue/live location
or cached media). Use `send_payload` or `bot_actor_send_payload` for native
venue/dice/live-location messages. Reference the exact send result and
original route for `live_location_edit`, `live_location_stop` or their
bot_actor equivalents. Assert `payload_verified` separately from the
operation outcome when exact location fidelity is required.
Use the ordinary durable operation IDs and recovery
semantics; a failed precondition with `effect_dispatched:false` is distinct
from an unknown acknowledgement effect. Do not resume uncertain effects
by blindly creating a new operation. For media, the nested `media` object
can contain a scoped artifact reference or inline bytes, with the explicit
`media_kind`. User-side history/download verifies actual delivery separately.

### Native invoice and checkout actions

`bot_actor_stars_invoice_send` sends one native one-time XTR invoice with
an explicit integer Stars amount, price label and non-secret order
correlation (`invoice_payload`). One-time means non-recurring, not necessarily
single-use; forwarded invoice copies may allow additional payments. The
application remains responsible for commercial order uniqueness. Use its
durable operation ID and native bot-side message ID for replay and cleanup.
The acknowledgement verifies
invoice metadata, not buyer delivery, payload readback or payment.
`invoice_form_read` independently reads the exact user-side invoice
message ID and native form; it reports the merchant, currency, prices,
test flag and metadata match, or an existing receipt reference. It does
not submit payment and never returns saved credentials or form IDs.

Use the existing bot update capture mechanism to observe the exact
`pre_checkout_query`. `bot_actor_pre_checkout_answer` requires its
retained `update_key`, sender, currency, total amount and canonical
`invoice_payload_sha256`, plus an explicit `ok` decision (and an error
message for rejection). Check all fields against the independently known
order. Telegram requires a response within its native ten-second window;
use an already prepared workflow rather than a delayed interactive
approval. A definitive preparation failure after reservation is recorded
as `not_submitted` for invoice sending and checkout answers; a lost native
response is still uncertain. Replay the same ID to inspect its retained
outcome. Queue acknowledgement is separate. A positive checkout answer
can enable a payment, but never proves one. Only a matching native
`successful_payment` service update is evidence that the provider
reported payment; compare sender/order/amount/currency and retain the
charge identity digest. Do not assume successful settlement from an
invoice or checkout acknowledgement. This contract does not automate
buyer charges, refunds, subscriptions or external-provider credentials.

### Seller-side Stars and paid media

Use `bot_actor_stars_balance` and `bot_actor_stars_transactions` on the
configured bot actor. Stars and nanostar components are integers. Native
incoming/outgoing direction is independent of the amount; the original
transaction and a refund can share the same digest reference. An explicit
empty offset page ends the observed traversal; a missing vector does not.
Advance by `next_offset` (including rows hidden by the existing peer grant),
not by the visible count. Pagination is not a frozen ledger snapshot.

`bot_actor_paid_media_send` uses the ordinary durable operation ID, exact
chat/topic/Business route, explicit native `star_count`, and a typed
`media` list of photo/video items with `source` (file_id, URL, or scoped
upload). For example, the following is a synthetic argument illustration,
not authorization to send anything:

```json
{"operation_id":"seller-order-42","chat_id":101,"star_count":3,
 "payload":"order-42","media":[{"type":"photo","source":{"file_id":"fixture"}}]}
```

Use a non-secret, preferably order-distinct payload when purchase
correlation matters. A zero-length or omitted payload is valid, but
Telegram does not emit the private purchase update for an empty payload.
The acknowledgement verifies observed price, route, item count, caption
and available media types; previews cannot establish the original type or
media bytes. A lost response is uncertain, not permission to send again.
No paid-broadcast option or purchase/checkout/refund action is implied.

Capture `purchased_paid_media` through the existing bot update journal,
then select the incoming transaction reference from seller history.
`bot_actor_paid_media_purchase_read` compares that exact `update_key`,
`transaction_ref`, buyer and payload digest against a selected offset
page. `purchase_observed` and `transaction_match` are separate.
The native purchase update lacks a message/transaction ID and price:
even a correlation match does not prove an exact original message,
payload uniqueness, final settlement or the absence of a subsequent refund.
The same-reference outbound flag only reports visible evidence on this page;
there is no direct native purchase-update-to-transaction identity link.
For channel posts, proceeds accrue to the channel; do not infer bot
balance or a private purchase event from a channel send.

`paid_message_revenue_read` returns the provider's total non-refunded
Stars spent by the selected sender in the private conversation or the
verified seller's monoforum thread; it is not the net credited amount
after commission. Reuse `contact_requirements_read` and existing dialog
or direct-message price/eligibility reads. `account_star_gifts_inventory`
uses the native received/owned gift inventory (saved and unsaved;
not externally hosted collectibles). Continue with the native offset;
catalog IDs alone are not individual receipt identities. A native
`message:` or `saved:` reference identifies a receipt in this account;
a fallback `collectible:` reference identifies the unique collectible
instance, not a particular receipt or historical financial event. The
native `refunded` flag denotes a refunded collectible upgrade and
reversion to a regular gift; it does not establish a refund of the
original gift purchase.

These methods share existing authority, artifacts, journal and scenario
contracts. Funded native checkout/purchase/withdrawal is not implied by
synthetic boundary verification. See [Bot API](https://core.telegram.org/bots/api#sendpaidmedia),
[paid media](https://core.telegram.org/api/paid-media),
[paid messages](https://core.telegram.org/api/paid-messages) and
[gifts](https://core.telegram.org/api/gifts).

Use only an explicitly authorized dedicated test environment for payment
qualification; see [qualification guidance](../qualification/README.md#invoice-and-payment-qualification).

### Restored snapshot recovery

An offline state restore preserves exact plans, step records and settled
results but cannot establish effects after the snapshot. Unfinished restored
runs require reconciliation before new work; use the current replay ID
generation for explicitly authored remaining actions. See the
[private backup and restore contract](STATE.md#private-state-backup-and-restore).


### Delivery and receipt evidence

Use the existing send/edit/media/payload/album actions and supported Bot API
send actions for typed quote, preview, silent/protected delivery and native
message effects. Quote fields and preview fields may be resolved from
previous step references; resolved arguments are validated before execution.
Use retained update keys to bind Bot API direct-message topics to their
actual user thread. Assert requested `delivery_verification` fields
separately from a confirmed send, and inspect `complete` and `read_state`
for receipts. Administrative delete steps must name exact message IDs and
verify `absence_confirmed`; preserve operation IDs on recovery.

Bot admission and moderation steps use the same durable operation IDs
and exact bot/chat/user scope. Guard query steps reference a captured
update key rather than guessing a native query identifier; an answer
does not acknowledge that queue. Administrator and permission objects
are complete replacements and may use boolean step references.
Private Bot-to-Bot text sends can select `destination_bot_username`
alongside the exact numeric destination; independently capture the
recipient update to establish delivery. An uncertain readback is
not permission to repeat a mutation with a different operation ID.
