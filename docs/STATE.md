# Private state, evidence retention and recovery

The [shared Core](RUNTIME.md) is the single session and journal owner. The following guidance covers actual operation outcomes, retention, offline snapshots and migration. For scoped observations and artifact use see [interactions](INTERACTIONS.md); for enrollment and credential/lifecycle recovery see [lifecycle](LIFECYCLE.md).

**On this page**

- [Uncertainty and state](#uncertainty-and-state)
- [Configurable local retention](#configurable-local-retention)
- [Portable settings backup and restore](#portable-settings-backup-and-restore)
- [Private state backup and restore](#private-state-backup-and-restore)
- [Journal migration and recovery](#journal-migration-and-recovery)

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
## Configurable local retention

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

Confirmed, provider-rejected and known not-submitted operations expire from their last update;
settled runs from their latest recorded step completion (including parallel steps).
Retain all operations linked to a retained run; retain unfinished/unknown runs and pending or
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
`capabilities` with `{"method":"capabilities"}` (result.replay.new_id_prefix;
no full inventory is needed). Prefix each **new intended**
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

## Portable settings backup and restore

For another independent installation, export the basic local settings rather
than the enrolled state. The current portable setting is the effective
[retention policy](#configurable-local-retention), including default lifetimes
and explicit null values. The file is ordinary JSON with a single
`retention` object, using the same field names and validation as the private
registry.

```sh
telyx backup export-settings settings.json
# Transfer only this file to the destination installation.
telyx backup import-settings settings.json
```

The export creates an owner-only file at a new path; it never overwrites an
existing file. Export can read the effective policy while the Core runs.
On the destination, stop the selected Core/session owner before importing,
just as for `configure`. The imported file must be owner-only (0600), and
the CLI can initialize a fresh private state before account enrollment.
Use `--state` before `backup` to select another state directory.

Import replaces only the local retention policy (omitted lifetime fields
use their ordinary defaults). Existing accounts, targets, grants, hooks,
Sessions, credentials, journal, artifacts and service settings are preserved.
It does not enroll accounts, start services or apply retention cleanup.
The operator enrolls accounts and configures local references separately
when needed. The full private snapshot below remains available for local
state recovery; these two commands do not change that format or behavior.

## Private state backup and restore

The local installation owner can create and verify an offline snapshot,
then recover the state at its original or a new absolute location when the
original state is lost or has been explicitly retired. This is a local maintenance
command, not a delegated API/MCP method or a remote credential export.

This existing full private snapshot is not a portable settings-only export.
For independent installations, Session migration is not a product requirement;
see [PROJECT-SPEC](PROJECT-SPEC.md#reliability-recovery-and-delivery).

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

## Journal migration and recovery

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
