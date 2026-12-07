# Native account, peer and chat management

These contracts operate on the explicitly selected enrolled account and actual provider identity. Use [configured authority](RUNTIME.md#configured-authority) and [capability discovery](RUNTIME.md#capability-discovery) to select the exact operation and typed input. For private enrollment, registry ownership and bot provisioning see [account and bot lifecycle](LIFECYCLE.md). For message delivery and evidence see [interactions](INTERACTIONS.md).

**On this page**

- [Account security and preferences](#account-security-and-preferences)
- [Peer discovery and association](#peer-discovery-and-association)
- [Scoped peers](#scoped-peers)
- [Membership and chat management](#membership-and-chat-management)
- [Native usernames and chat photos](#native-usernames-and-chat-photos)

## Account security and preferences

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
MCP/CLI/scenario action. In the trusted terminal, use **Accounts & sessions > Sessions & security > Log out current Telyx session**; see the [operator workflow](TERMINAL.md#use-the-menu).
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


### Native content policy and appearance

Read the account's native sensitive-content preference and reported ability to
change it via account_content_policy_read. Set an explicit boolean with
account_content_policy_set. A reported capability is informational; the
Telegram provider decides the actual permitted effect. No consent, content
request or bypass is implicit. Acknowledgement and independent readback are
separate; a lost response is not permission to repeat the write.
For these appearance mutations, a failure definitely before the native
sender is recorded as not_submitted, with operation_prepare and
effect_dispatched=false. Preliminary provider rejection is distinct from
rejection of the actual write. Correct the request using a new operation ID;
the original ID retains its exact historical result and rejects changed
input. Once submission starts, uncertain delivery or unconfirmed readback
remains outcome_unknown. A submission milestone is not proof of delivery.
An unrepresentable or oversized native write is rejected before the sender
using the installed SDK's actual encoding and individual-request capacity,
including its automatic wrapper; there is no separate field-length quota.

The [cloud theme API](https://core.telegram.org/api/themes) keeps a list of
themes for a particular native client format. Supply that format, rather than
assuming a platform. List, save or remove a selected theme by its observed
inventory ID or explicit native slug. The native [wallpaper API](https://core.telegram.org/api/wallpapers)
likewise lists cloud wallpapers (including preinstalled entries). Save/remove
an exact selected entry and optionally patch its settings. Omitted fields
retain the native baseline; explicit null clears a TL optional field.
The second background color and rotation share one native flag: setting
a new second color defaults rotation to zero unless specified or already
observed, clearing either alone clears both, and explicitly contradictory
pairs are not representable. Other native settings remain unchanged. Fill
wallpapers are client-local globally, but can be used for native chat wallpaper
changes. Saving a cloud item does not prove installation or rendering in a
particular client. Raw access hashes and file references remain internal.

Use chat_themes_list to discover the provider's free chat emoji themes and
available wallpaper variants. Use dialog_appearance_read for the exact
registered peer state, dialog_theme_set with a native emoticon (null clears),
and dialog_wallpaper_set to select a known native wallpaper ID/slug or a
custom fill (id 0, native color settings). Clear selects no custom wallpaper;
revert restores a provider-side override, not arbitrary prior history.
The wallpaper_observable flag distinguishes peer representations without a
wallpaper field. Changes can emit native service messages. Telegram decides
peer/boost/entitlement and format eligibility; no Telyx allowlist, artificial
usage limit or extra access mode is introduced. Ordinary explicit settings
changes do not purchase or move a collectible gift, or override the other
participant's wallpaper. Readback reports actual native state rather than
claiming official-client visual behavior.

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
will succeed. Native account consent and default paid-reaction privacy are read-only
observations; missing native privacy updates are not interpreted as default.
Terms are never accepted implicitly. Content policy is independently managed
through the explicit account setting described above.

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

## Peer discovery and association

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
methods still require a bot target. Group/channel live qualification is separate from local synthetic tests. Register a verified peer through the terminal or private configuration, or use the authorized association workflow above.

## Membership and chat management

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

### Private native phonebook management

The account owner's explicit phonebook workflow is separate from ordinary
Telegram-ID contacts and delegated AI grants. It uses the existing private
owner Unix socket and the machine CLI command `operator-call`, with JSON
on stdin. These owner methods and their retained operations are not
exposed by public `call`, MCP discovery, or scenario actions. Existing
`contacts_list`, `contact_add`, `contact_remove`, notes and their grants are
unchanged. A raw phonebook entry may not have a verified Telegram identity;
do not treat it as an authorized peer or use this workflow to enumerate
numbers. Only explicitly supplied contacts are imported or removed.

| Private method | Arguments in addition to network/account |
| --- | --- |
| `operator_contacts_import` | `operation_id`, `contacts`: explicit array of `phone`, `first_name`, optional `last_name` and optional `note` (text and typed UTF-16 entities) |
| `operator_contacts_remove_by_phone` | `operation_id`, `phones`: explicit array of selected international numbers |
| `operator_contacts_export` | `operation_id`; contacts-only native saved-phonebook export |
| `operator_contacts_export_abort` | new `operation_id`, original `export_operation_id`; recover an exact owned Takeout |
| `operator_contacts_export_read` | `artifact` from the export or its retained progress, with exact `sha256` and `size` |
| `operator_contacts_export_delete` | exact `artifact`; remove private local export bytes only |

Import uses [contacts.importContacts](https://core.telegram.org/method/contacts.importContacts):
it uploads the supplied phonebook records to Telegram and may add mapped
users to the account's contacts. Supply international digits with an
optional leading plus; the request normalizes the leading plus and
rejects duplicate numbers for unambiguous input-index correlation. There
is no locally invented total-contact quota. The complete prepared native
request is serialization-checked before operation reservation or submission.
Import and removal also check the effective serialized request against
the installed SDK's single-request packing capacity, including its actual
wrapper and message overhead. Unrepresentable or oversized requests return
a local rejection without logging private records or creating uncertain
remote-effect evidence. For an oversized request the error gives the
serialized size and the available native capacity in bytes; select a
smaller batch and resubmit the intended operation ID. No fixed contact
quota, automatic splitting or automatic retry is introduced.
Import reports each original zero-based index as `mapped` with the native
marked ID, `retry_required` when the provider explicitly requests a retry,
or `unresolved`. A mapped
row is native acknowledgement, not independent saved-contact readback.
An unresolved row does not establish whether a number has an account
or whether it was saved. A partial result is a confirmed acknowledgement
of that exact submitted request, not confirmation of every desired contact.
No automatic repeat, device sync, invite, phone-resolution request or
account-wide reset is performed.

Removal uses [contacts.deleteByPhones](https://core.telegram.org/method/contacts.deleteByPhones)
with only the explicit numbers. Its successful boolean acknowledgement is
not proof of independent absence; both mutation methods distinguish
`provider_acknowledged` from `readback_verified`. When appropriate, use a
separately authorized export to inspect the actual saved phonebook.

Export invokes the [Telegram Takeout API](https://core.telegram.org/api/takeout)
with only the contacts flag, then `contacts.getSaved` and the wrapped
finish request. It uses the existing selected session/primary connection;
an already active unrelated Takeout is not adopted or reset. A provider
initialization delay is returned with retry information, without automatic
waiting/retry. The export is a private UTF-8 JSON artifact, with
`format: "telyx.phonebook.v1"` and a `contacts` array containing the
native phone, first/last names and saved date (or null). These are the
provider's saved entries, not an assertion that every entry has an account.
No messages, media, access hashes or unsupported saved-note fields are
exported. To reimport selected records, pass their phone and name fields
and any explicitly supplied note; the saved date is historical evidence,
not a new import argument.

The operation response and journal retain only correlation, evidence and
the private artifact reference, never the raw phonebook or native Takeout
ID. Do not put private contact data in operation IDs or ordinary logs.
Use the separate verified artifact read to obtain the actual records.
The artifact namespace is tied to the exact account/session association
and native identity; an exact backup restore preserves it, not an
unrelated session replacement. The existing private backup and configurable
retention handle these files. An unresolved export's referenced artifact
is retained for recovery; explicitly delete a no-longer-needed private
artifact when desired.

Example using a private JSON input file supplied by the operator:

```sh
umask 077
telyx --state /private/telyx operator-call operator_contacts_import < selected-contacts.json
printf '%s\n' '{"network":"test","account":"lab","operation_id":"phonebook-export-1"}' |
  telyx --state /private/telyx operator-call operator_contacts_export > export-result.json
```

Use the actual selected account alias/network and a valid unique operation
ID (including the current replay prefix, when configured). Obtain the
artifact reference from the successful result or retained progress and
supply it explicitly to `operator_contacts_export_read`. Its private
response contains the raw records; direct output to a private file rather
than a shared terminal/chat. The same private socket supports
`account_operation` and `account_operation_list` through `operator-call`.

If a Takeout is interrupted, inspect the original operation and progress.
A failed read before finish attempts an abort of only the known owned
Takeout; an uncertain finish is never automatically repeated. A sealed
artifact may be available even if native finalization is unknown. For
a retained exact owned Takeout, submit `operator_contacts_export_abort`
with a distinct operation ID and the original export ID. The recovery
checks the existing authorization, durable ownership reference and
actual current session/connection. It aborts the exact known session or
clears a stale local ID after verified native finalization/invalid-ID
evidence. The exact SDK Takeout ID is retained until terminal evidence
for the owning export and the recovery attempt (when applicable) has
been durably recorded. If that write fails, a later explicit recovery
can use the retained ID or the already recorded terminal evidence.
It does not convert the original unknown export into a confirmed one. If
the initial native ID or ownership cannot be recovered, the operation
reports that uncertainty; inspect the selected session/provider
with the private operator before deciding how to continue. Do not clear
SDK state blindly or retry an uncertain import/removal with a new ID.

### Native recent administrative actions

Use `chat_admin_log_list` for the [native Admin Log](https://core.telegram.org/api/recent-actions)
of a selected supergroup or broadcast channel. The actual provider account
and permissions determine availability; an application grant does not
make the account an administrator. Basic groups are not this native
resource. No mutation or implicit association is performed.

Supply optional `query`, `filters` (native flag names from capabilities),
`admin_ids` (exact user IDs), exclusive `before_id` / `after_id` event
bounds, and `limit`. Event IDs are distinct from message IDs. Native
request windows do not cap total traversal. Use `next_before_id` with
the same filters and lower bound until `complete` is true. If exactly
the requested number of events is returned, another page may be needed.
Unknown, duplicate, out-of-range or inconsistent native page identities
are not certified as successful coverage. The
`admin_log_page_unconfirmed` error distinguishes duplicate events,
unhonored before/after bounds, actor-filter mismatch and an exceeded
native request window; it does not silently discard those rows or claim
that the requested interval is complete.

Each event contains the native action kind, event ID, provider date,
actor ID, related peer IDs and projected details. Before/after settings,
roles, invite digest references, topic and historical message snapshots
are returned where native evidence is available. `detail_status`
describes the supported projection, not a promise of all raw TL fields;
unavailable/partial details are explicit. Historical edited or deleted
messages contain provider-supplied text, formatting, metadata and
identity evidence where available. They are not live messages, callback
handles, downloadable media or a content-protection bypass. No raw
access hashes, file references or native private invite links are
returned. A missing historical snapshot is not an empty message.
Explicit private invitation URLs and named URL credentials are redacted
in projected historical text and URL entities even when the invitation
event is not in the selected page. Ordinary public links and unrelated
URL parameters are preserved; redacted text retains its original-offset
diagnostic. No credential index is retained across requests.

Custom Access applies to the selected chat, requested admins and every
projected related identity. Events involving out-of-grant peers are
omitted with `peer_selection_partial=true`; the provider cursor is
preserved even if an entire page is hidden. `complete` describes native
range exhaustion, not completeness of a filtered view or all Telegram
history. Retained scenario results are reauthorized against the current
method and related-peer grants. The method does not persist new local
observation events; scenario evidence uses the existing retention model.

### Native chat and message statistics

Use `chat_statistics_read` for a selected broadcast channel or
supergroup and `message_statistics_read` with an exact ordinary message ID
in that peer. Both are read-only. The verified account and
[Telegram's native statistics eligibility](https://core.telegram.org/api/stats)
determine availability, not a fixed local member count or assumed
administrator role. Statistics requests and their graph loads go to the
provider-reported Stats DC through the same account's SDK connection
lifecycle. A native STATS_MIGRATE response can identify a new statistics
route for the initial read; repeated or invalid routes fail explicitly.
Both primary and exported routes pin the existing SDK sender and verify
the selected DC and resolved channel identity before submission and
after native awaits. Generic SDK migration errors are not allowed to
switch the primary session or retry scoped graph requests. Graph tokens
are used only on the DC that supplied them. The result's
`request_dc` identifies the DC that actually returned statistics; the
`stats_dc` field preserves the verified ChannelFull value. The method
does not move the account's primary session, change a role, mark a
message read, or create another session owner.

A result distinguishes `status=available`, `partial`, and `unavailable`.
Native `can_view_stats` and `stats_dc` are reported. An unavailable
statistics resource has no fabricated zero aggregates. When available,
chat results provide the native period and current/previous metrics,
broadcast notification part/total and recent message interaction counters,
or supergroup leader rows with exact participant IDs and counts. The
provider chooses the period. No client-side inferred percentages, growth
periods or extrapolated counts replace these values. Story-specific
metrics, public-forward discovery, revenue and poll/story statistics are
outside this contract.

By default, all supported graphs for the actual resource are selected.
Use `graph_names` to select a subset (an empty list requests only the
nongraph data), `dark` for the provider's dark-theme palette, and
`load_async=false` to defer async graph loads. Graph names and request
shapes are discoverable in the method schemas. Every selected graph and requested zoom must apply to the actual
resource, including when graph_names is omitted. Incompatible
selections are rejected before the statistics request. Each selected chart returns ordered numerical
series with native column ID and type, labels/colors where supplied,
and documented modifiers/subchart metadata. The native x axis uses
provider values (commonly UNIX milliseconds); do not convert it to a
guessed date unit. Zero and an empty series are distinguishable from
missing or malformed data.

For detailed graph points supply `zoom_points`, e.g.
`[{"graph":"growth_graph","x":1767225600000}]`. Select exact native x
coordinates of a selected graph. The operation loads its own fresh
native statistics/async graph, resolves requested zooms in the same
invocation and DC, and never requires or exposes provider async/zoom
tokens. A requested zoom may trigger its async graph load even when
`load_async=false`. Per-graph/zoom rejection, malformed data or deferred
status is explicit; successful aggregates and other graph results are
preserved. Transport/context/authority failures are not treated as
verified partial data. Graph-error descriptions are not raw provider
payloads or credentials. Known graph credentials echoed in chart labels
are redacted within the invocation. If this would change a native series
identity or type, that chart is explicitly unavailable rather than
silently relabeled as verified data.

`complete` describes the requested projection and current authorized
view, not all Telegram analytics or the history of the chat. Custom
Access filters supergroup leader identities with the existing related
peer grant; an omitted row makes the result partial. Retained scenario
results recheck both the method and each related peer under current
authority. No graph token, raw user vector, or new persistent graph
cache is retained by the method. As with other reads, Scenario evidence
uses the existing retention contract. Positive provider eligibility and
actual graph availability depend on the selected Telegram account and
resource; a successful schema or offline test is not live availability.

### Group and channel lifecycle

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

### Communities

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

### Channel direct messages and monoforums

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
interaction contracts below. For actual native qualification and remaining
provider/client, paid-effect and rich-content gaps, see the
[current development roadmap](https://github.com/AChWorks/telyx/issues/29).

### Topics

Forum topic operations work with native group forums and supported private
bot forums. Use topic_list and topic_read, then topic_create, topic_edit,
topic_pin or topic_delete. Topic lists return at most the requested logical
limit even when a native page returns extra topics; follow next_offset for
the next page. Each offset read scans the current native ordering, not a
frozen snapshot. The provider's random ID mapping correlates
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

### Dialogs and folders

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

### Shared folders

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

### Invitations and join requests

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

For specialized capabilities not covered by these contracts, consult the [current development roadmap](https://github.com/AChWorks/telyx/issues/29). It is a reference for future packages, not a guarantee of provider support.

## Native usernames and chat photos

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
