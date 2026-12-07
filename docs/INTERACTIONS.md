# Native messages, media, bot actors and observations

All interactions reuse the [shared Core](RUNTIME.md), its [configured authority](RUNTIME.md#configured-authority), verified actor/peer scope and stable operation IDs. Use [capability discovery](RUNTIME.md#capability-discovery) for exact input schemas and [state and recovery](STATE.md) for uncertain outcomes. Provider support and positive live qualification are separate from the existence of a typed contract.

**On this page**

- [Native message content](#native-message-content)
- [Native Stories](#native-stories)
- [Deep links and reply keyboards](#deep-links-and-reply-keyboards)
- [Native Forward and Copy](#native-forward-and-copy)
- [Artifacts and evidence](#artifacts-and-evidence)
- [Native observations and correlation](#native-observations-and-correlation)
- [Interactive test and diagnostics](#interactive-test-and-diagnostics)
- [Media and deletion observations](#media-and-deletion-observations)
- [Native message interactions and Business resources](#native-message-interactions-and-business-resources)
- [Explicit Bot API actor operations](#explicit-bot-api-actor-operations)
- [Bot admission, moderation and advanced keyboards](#bot-admission-moderation-and-advanced-keyboards)
- [Native message delivery controls](#native-message-delivery-controls)
- [Continuous capture and authenticated webhook ingress](#continuous-capture-and-authenticated-webhook-ingress)

## Native message content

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

`history` and `peer_history` count ordinary messages in their requested
limit, continuing across native service messages instead of treating a
service-only page as an empty history. To continue, use the last returned
message ID as the exclusive `before_id` within the same scope. The explicit
`monoforum_history` method retains its native-record cursor and completeness
metadata; an empty message list can still carry a continuation. These reads
are subject to provider visibility and existing related-peer authorization;
they are not a frozen or account-wide export.

Edit and delete preflight the exact outgoing message in the verified peer.
Deletion requires an explicit `revoke` boolean and checks provider acknowledgement
and absence in the acting account's subsequent read. It does not independently
prove removal for every other participant. Uncertain outcomes use the same
journal and reconciliation as sends.


## Native Stories

Stories use the same enrolled MTProto account, registered target, authority,
journal, file sources, artifacts and scenario contracts as ordinary messages.
Select the verified own-account target (Saved Messages) to publish a
personal story, or the verified channel/supergroup target to publish as that
peer. Other user targets support provider-visible story reads and explicit
read/view operations, not publication as those users. Story IDs belong to
the selected story owner, never the ordinary message-ID namespace.

- `story_can_send` performs Telegram's native eligibility check and returns
  the observed number of remaining active slots. It never purchases Premium
  or boosts. Publishing rechecks eligibility; Telegram determines account
  permissions, quota, dimensions, lifetime and other provider conditions.
- `story_active_list`, `story_read`, `story_archive_list` and
  `story_pinned_list` retrieve provider-visible items without marking them
  read or incrementing views. The archive is for the owner/authorized
  channel administrator. Use returned `next_offset_id` for pagination;
  `complete` and `details_complete` distinguish collection coverage from
  skipped/minimal item representations. Top-pinned IDs are reported where
  available; profile pinning is not the separate top-of-profile order.
- `story_views_read` returns available aggregate counts;
  `story_interactions_list` returns personal-story viewers or channel
  reactions, not a claim to a full channel-viewer inventory. Follow
  `next_offset` unchanged. Here `complete` concerns the provider-fetchable
  interaction rows, not all historical viewer identities: an empty complete
  page may coexist with a nonzero view count. Use `story_views_read` for
  aggregate counts and the native `has_viewers` indication when needed.
  Explicit related peers and retained results remain subject to the
  existing account/peer grant.
- `story_send` accepts a photo or video from the existing inline-base64
  or complete scoped artifact source. Supply ordered `privacy_rules`
  explicitly for a personal story. For a channel/supergroup use
  `privacy_rules: []` to select its native audience; personal rules do
  not control a channel story's visibility. Use `caption`, UTF-16
  `entities`, optional `period_seconds`, `pinned` and
  `protect_content` as needed. Video metadata is inferred through the SDK
  when available, or supplied with `video_metadata` (duration_seconds,
  width, height); no fabricated dimensions or added media dependency.
- `story_edit` changes caption and/or the personal audience;
  `story_edit_media` replaces media and accepts the same optional
  caption/audience changes. Omitted fields remain omitted in the native
  request. A changed audience uses the existing complete privacy-snapshot
  and related-peer verification; an unavailable omitted personal audience
  is reported as unverified rather than asserted preserved.
- `story_pin_set` and `story_delete` use the exact story ID and verify the
  native acknowledgement and subsequent state. A successful delete
  verifies absence from the acting account's exact native read, not
  global erasure on every device.
- `story_download_artifact` downloads the selected accessible,
  unprotected native photo/video into the existing scoped private store.
  The returned digest and size describe the downloaded bytes, not a
  promise that Telegram retained the original uploaded bytes.
- `story_mark_read` explicitly advances the selected peer's read pointer
  through an active story. The selected story and observed newly affected
  range must satisfy the existing related-peer grant; missing optional
  details on skipped/minimal stories do not by themselves prevent an
  authorized transition. `story_record_view` is a separate deliberate
  native effect after viewing; its acknowledgement does not establish a
  counter increment. Neither action is implicit in fetching content.

As with other mutations, use an explicit stable `operation_id` and keep
it on retry. Send correlates the native `random_id` to the returned
story ID; edit, pin and delete verify the exact native acknowledgement
and readback. Provider rejection and preparation failure are distinguished
from uncertainty after dispatch. Inspect retained operation evidence before
deciding what to do after an uncertain result. The native story-change,
deletion and read-pointer observations can be used in event/scenario
correlation; they are not ordinary message events.

The [native Stories API](https://core.telegram.org/api/stories) is the
provider reference. Business-bot story posting on behalf of another
user, albums, reposting, interactive areas, live stories and top-of-profile
ordering are distinct workflows, not implied by these contracts.
Offline protocol fixtures verify the implementation, not eligibility of a
particular real account or successful live publication.

## Native content utilities

`message_translate` accepts a nonempty ordered selection of distinct
`message_ids` in a verified target, an explicit `to_lang` (Telegram language
code), and optional `topic_id` or `thread_peer_id`. It requests translation
by native peer/message reference on the owned session, not an external
translation service. Returned `messages` are positionally bound to the
requested IDs with native UTF-16 entities and the entity-offset basis.
Translation custom emoji entities expose an exact decimal-string
`document_id` reusable with `custom_emoji_read`. Historical entity projections
retain their existing numeric representation. Entity spans must have a
nonnegative offset, positive length and valid UTF-16 endpoints; valid
overlapping and nested spans are preserved.
An incomplete positional result is not guessed or silently reassigned.
Language support, translation availability, formatting and provider quota
remain Telegram decisions.

`message_transcribe` takes the exact `message_id`, optional topic or user
thread, and `operation_id`. It initiates native transcription; Telegram can
consume a trial allowance. It uses the existing mutation authority and
operation journal, never purchases anything, and does not automatically
retry submission. `outcome: confirmed` means the provider acknowledged the
operation; `pending: true`, `complete: false` means transcription is not
finished. The initial response may include `trial_remains_num` and
`trial_remains_until_date`. Replaying the same operation ID returns that
recorded response, not a fresh transcription request.

Take a `checkpoint` before submission if observing completion. For a
pending result use `wait_event` or `event_search` on the same target with
an exact match such as
`{"kind":"message_transcription","message_id":71,"transcription_id":"5123456789012345678","complete":true}`,
plus the selected topic or user-thread field when applicable. These are
illustrative IDs; use the actual acknowledgement. Provider updates may
arrive before the acknowledgement and remain discoverable after that
checkpoint. Forum and monoforum observations resolve their actual message
route when needed; missing or unconfirmed route evidence is not relabeled.
A timeout, disconnect or lost acknowledgement does not prove that no
transcription occurred or no allowance was consumed. Inspect `operation`
and existing event evidence rather than creating an automatic replacement
operation. All text uses existing credential redaction.

Account-scoped `sticker_sets_list` reads installed sets with `kind` set to
`stickers`, `masks` or `custom_emoji`. `sticker_set_read` accepts an exact
`short_name` and returns the native set, document metadata, emoji
associations and keywords. `custom_emoji_read` takes explicit `document_ids`
and returns selected native custom emoji documents in requested order.
Use decimal strings for 64-bit document IDs, especially in JavaScript;
exact signed 64-bit integers are also accepted. Set IDs, document IDs,
references, missing IDs and transcription IDs in these methods are decimal
strings, not lossy JSON numbers. Custom emoji rows expose `custom_emoji_id`
for Bot API compatibility. Provider-empty or omitted documents are reported
as incomplete, with unresolved or missing IDs. These are metadata-only
reads: no access hashes, file references, asset downloads, pack installation
or publication. Short names and custom emoji IDs can be passed to the
separate [ach-telegram-emoji](https://github.com/AChWorks/ach-telegram-emoji)
project without introducing a dependency on its pack tooling.

Native contracts: [translation](https://core.telegram.org/api/translation),
[transcription](https://core.telegram.org/api/transcribe),
[stickers](https://core.telegram.org/api/stickers), and
[custom emoji](https://core.telegram.org/api/custom-emoji).

## Deep links and reply keyboards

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
131072) and returns a chunk digest and next_offset. At or near the
end of a sealed artifact, a larger requested length reads only the remaining
bytes (including an empty chunk at EOF). Verify the complete reassembled
size and digest against the reference. artifact_info is a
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
method's current schema via capabilities. For a selected content report, keep
the exact request scope and filters alongside each response and use a private
local destination, for example:

```sh
umask 077
telyx --state /private/telyx call message_search < selected-search.json > page.json
```

Use `next_before_id` with the same search filters to fetch subsequent pages;
retain `complete` and `reason`, including `native_search_partial` when an
empty provider page has an inexact count. For journal evidence, preserve
`event_search`'s `next_after` and `upper_cursor`, and `operation_list`'s
`next_offset`; do not represent changing offset pages as a frozen snapshot.
For native administrative logs and statistics, retain their scope and
completion/availability evidence (see [Management](MANAGEMENT.md)). Use the
verified artifact workflow above for selected attachments. No account-wide
Takeout is required for these scoped reports.

A lost response to a local write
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

## Native observations and correlation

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

## Interactive test and diagnostics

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

## Media and deletion observations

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
| message_moderate_delete | Explicit message_ids in the selected group/channel or Monoforum thread; verify native creator/admin deletion rights (linked broadcast creator or manage_direct_messages for Monoforum), full selection and each transport batch, and readback absence; never infer a purge by sender. After reservation, definite pre-dispatch failures are `not_submitted`; partial effects retain verified deleted IDs separately from native acknowledgements. |
| account_message_effects_list | Native effect catalog, decimal-string effect IDs and Premium eligibility flags; no purchase or automatic upgrade |
| poll_create, poll_vote, poll_close | Create with typed formatted question/answers; vote or retract by native poll ID and option_sha256 references from readback; verify selected options or closure |
| scheduled_list, scheduled_create, scheduled_edit, scheduled_cancel, scheduled_send | Separate scheduled_id namespace; ISO timestamp with timezone, optional repeat period, queue readback; delivery verifies native queue-to-ordinary ID mapping and exact outgoing message readback; optional from_scheduled flag is reported, not required |
| scheduled_create_media, scheduled_edit_media, scheduled_create_payload, scheduled_edit_payload | Native file/caption/entity or contact/location queue creation and replacement; exact scheduled identity, acknowledgement and readback; existing scoped artifacts or inline file input |
| chat_send_as_read, chat_send_as_set | Native eligible identities and stored default; explicit marked peer ID, existing related-peer authority, provider entitlement and stored default readback |
| account_owned_bots_list | Native owned bot inventory, not bot tokens or Managed Bots lifecycle |
| account_entitlements_read, account_premium_options | Verified own Premium status, observed native config flags/limits/features and subscription options; no purchases or eligibility inferred from missing fields |
| account_stars_balance, account_stars_transactions, account_stars_subscriptions | Exact Stars/nanos, directional native pages, receipt digest references, subscription status and continuation; absent vectors are not treated as complete |
| account_stars_topup_options, account_premium_gift_options, account_star_gifts_catalog | Native catalog and prices (currency minor units or Stars); no purchase, redemption or transfer |
| account_star_gifts_inventory | Owned/received gifts, native continuation, receipt or collectible references, hidden/upgrade-refund status and scoped sender metadata; see [gift identity and refund semantics](SCENARIOS.md#seller-side-stars-and-paid-media) |
| paid_message_revenue_read | Exact user or verified seller Monoforum thread; native non-refunded Stars spent, not net settlement |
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
peer grants apply to transaction counterparties, affiliates, subscriptions,
received gift senders and autosave exceptions, including retained scenario evidence. Native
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
rich template/queue construction remain future opportunities; see the [current development roadmap](https://github.com/AChWorks/telyx/issues/29). Suggested post approval confirms the proposal decision,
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
Scheduled/Quick Reply raw observations retain resource IDs and
safe metadata, not template or scheduled bodies. They are observations,
not proof of complete provider delivery; use exact readback/recovery.

These contracts have synthetic native-boundary coverage. Actual provider
acceptance is recorded separately against exact revisions in the owning
Issues/PRs; provider entitlement and real-client qualification must not be
inferred from synthetic acceptance. Offline automated tests do not mutate
actual Telegram accounts. See [release notes](https://github.com/AChWorks/telyx/releases)
for published qualification and the [current development roadmap](https://github.com/AChWorks/telyx/issues/29)
for subsequent evidence and remaining capability-specific gaps.

## Explicit Bot API actor operations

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

## Bot admission, moderation and advanced keyboards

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

## Native message delivery controls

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
chat as a normal bot conversation. Live bot response drafts have a
separate native ID from ordinary messages; send the final message
explicitly to persist it. The current provider defines private-chat drafts
and forum eligibility. Their native typing observations keep the existing
`kind: "typing"` and action name with a decimal-string `native_draft_id`
(the native TL long), `persistent_message: false`, and, for content
updates, observed `can_stop`/`keep_on_stop` flags. Text drafts expose a
UTF-8 `text_sha256`; rich drafts expose the existing
`native_rich_content` block metadata when native content is available.
Stop-draft actions expose the ID, not content. No raw draft text, entities,
media or TL payload is retained by this observer. Same-peer/topic and
sender authority, cursor, retention and replay rules remain unchanged.
A Bot API draft acknowledgement and a received native draft event are
separate evidence. Do not assume the caller's Bot API draft ID equals the
observed native ID, or infer client rendering, formatting fidelity from
a text digest, complete embedded rich media, or persistent delivery.
The user's own cloud composer `draft_changed` observations are unchanged.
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
remain future opportunities; see the [current development roadmap](https://github.com/AChWorks/telyx/issues/29).

For the single-effect interactive Bot API operations (inline/guest,
ephemeral, rich messages, drafts, widgets, topics and live photos), the
durable submission marker is written only when preparation is complete
and all required upload streams have been opened and verified. A definite
failure after reservation but before that marker is `not_submitted`
with `effect_dispatched:false`; a rejected provider preparation read is
`provider_read_rejected`, distinct from a rejected native write. A lost
or inconsistent response after submission remains `outcome_unknown`;
retain the exact acknowledgement evidence if available. Replay the same
operation ID to inspect the retained outcome, not to repeat an uncertain
effect.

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

## Continuous capture and authenticated webhook ingress

The same capture/peek methods accept an optional nonnegative
`wait_seconds` (native long-poll timeout). The transport timeout is
additional. Waiting does not hold ordinary account/bot mutation locks;
queue consumers are serialized within the Core and the identity and
authority are checked again before persistence.

Capture (not peek) also accepts an optional `wait_match` object with the
same exclusive `after` cursor, `match` and/or typed `predicate`, and
finite nonnegative `timeout_seconds` as `wait_event`. The filter applies
to the scoped durable event envelope (kind `bot_update`, `update_kind`,
`update_key`, and the projected `update`). Capture checks already retained
matching evidence before issuing a native request and returns the first
matching event within the original observation deadline as `matched_event`,
with the corresponding single `updates` entry and `update_keys` list.
It does not return an acknowledgement plan for the selected non-prefix row.

If no retained match exists, the same serialized native capture path reads
the visible queue page without advancing offsets or changing subscriptions.
The existing optional `limit` and `wait_seconds` govern page size and native
polling; the native wait is bounded by the remaining observation budget
while an in-flight HTTP request still drains under its separate transport
timeout. A nonmatching retained queue head is not consumed. Native page
visibility is incomplete even on a successful match; a deadline with no
match returns `bot_actor_update_timeout` with incomplete-visibility
diagnostics, distinct from provider errors. In particular, a match beyond
the provider's visible page is not proof of absence. Existing page-only
capture and peek are unchanged. Scenarios retain the original step start
on recovery, preserve cancellation/replay, and can pass the exact key and
native identity to a subsequent bot-side step in the same lane. The CLI can consume pages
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
the current retention epoch and any unresolved exact operation. If preparation
fails before the native offset request, the reserved operation is definitively
`not_submitted` (`effect_dispatched:false`). Its original ID remains immutable.
After resolving the cause, a new capture supplies a fresh stable ID for the
next explicitly requested acknowledgement of that page; the CLI still stops on
the first failure and never retries an offset automatically.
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
Core management or operator sockets. For an already configured webhook,
use scoped `wait_event` with the retained `bot_update` envelope and
`update.capture_transport` predicate, then pass its exact `update_key`
to supported bot-side actions. Matched polling capture can call
`getUpdates` when no retained match exists, so it is not a substitute
for waiting on webhook delivery. See the
[webhook qualification plan](../qualification/README.md#one-call-webhook-coordination).
Native public delivery requires separate deployment/qualification. See
the existing webhook configuration contract and
[Telegram Bot API](https://core.telegram.org/bots/api#getupdates).

The native access setting is an explicit provider operation, not a change
to application authority. Actual Main Network public-webhook delivery was
qualified in [Issue #1](https://github.com/AChWorks/telyx/issues/1); the
original Test Network public dispatch was not established. The private
ingress/polling paths do not establish that missing public path. The
[current development roadmap](https://github.com/AChWorks/telyx/issues/29)
links completed native specialized-content journeys and records the
remaining entitled Business, provider/actor and client-specific paths.
