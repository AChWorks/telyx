# Account configuration and dedicated bot lifecycle

The [project specification](PROJECT-SPEC.md) defines scope; [release notes](https://github.com/AChWorks/telyx/releases) link revision-bound qualification evidence. Use only operator-authorized dedicated accounts/bots.
The shared API/MCP never handles login codes or passwords. The optional
[operator terminal](TERMINAL.md) supports direct local login and adoption.

**On this page**

- [Adopt and manage enrolled sessions](#adopt-and-manage-enrolled-sessions)
- [Current-session logout](#current-session-logout)
- [AI-assisted dedicated target provisioning](#ai-assisted-dedicated-target-provisioning)
- [Bot configuration and lifecycle](#bot-configuration-and-lifecycle)
- [Recover a lifecycle operation](#recover-a-lifecycle-operation)
- [Read-only installed qualification](#read-only-installed-qualification)

## Adopt and manage enrolled sessions

The existing private configuration is the single registry. Managed unused
API applications can be removed by the private operator through the live
Core (or under the offline registry lease), without pausing unrelated
accounts. The existing removal confirmation includes known enrollment
recovery dependencies. An active enrollment holds a shared lease on its
application file; removal requires exclusive ownership and a fresh
registry/recovery snapshot. Intentional removal of an unregistered
application remains possible after reviewing retained references. It does
not discard any enrollment locator or session. If the credential unlink
committed but label cleanup was interrupted, exact reconciliation can
finish local cleanup without unlinking another credential.

The operator menu provides Add account (login/adoption with optional reuse of an
existing API application) and Remove account (local registration and
dependent registry references only, without deleting sessions or evidence).
While Core is running, removing a local account disconnects only its idle
native owner before publishing the registry and releasing that session's
lease; it does not log out of Telegram. In-flight requests, scenarios and
shielded effects retain their owner until completion. Changing the API
application of one or several selected accounts also uses the live registry:
unchanged credentials retain the adapter; changed credentials retire only
the affected idle adapters and reuse their existing session leases. Grants,
targets, other accounts, backend references and evidence remain unchanged
(except the removed account's registry references). Local changes are bound
to exact before/after registry snapshots; uncertain publication is reconciled
only against the exact desired state. Re-adopt a retained session with the
original alias only for the same native identity. Replacing an authorized
session verifies the candidate on the selected network before retiring the
prior owner, with a separate lease for a distinct physical file and no
changes to the registered identity on verification failure. The historical
or configured actor must match; if neither exists, verification establishes
the first pin as in offline adoption. The previous session file is retained.
A failed provisional disconnect retains ownership for retry or shutdown.
After adoption, native verification of the same actor under the new session
association restores normal access to historical evidence. These private
operator actions do not change grants or log out of Telegram.
For machine-oriented changes, prepare a
mode-0600 JSON candidate using the [runtime configuration format](RUNTIME.md).
An account may have an empty targets object. Add/remove aliases or update
references by editing this candidate; the command does not delete sessions,
tokens, journal evidence or remote accounts. Paths are relative to the state
directory, not the candidate file.

With the core stopped, validate and atomically install the configuration:

```sh
telyx --state /private/telyx configure /private/candidate.json
telyx --state /private/telyx serve
```

The configuration and session leases are shared with the normal core. A
session must be operator-enrolled on the intended network beforehand.
Telethon uses an application API ID/hash on both networks; separate accounts
can share the operator-owned application credentials but not a session. Reuse
the existing session in place; the runtime does not export, copy, revoke or
re-authenticate it. Authenticate a new account directly in a trusted operator
terminal using a supported native Telethon workflow, never by sending a login
code or session credential to an AI. The [Telethon test-server guide](https://docs.telethon.dev/en/stable/developing/test-servers.html)
describes separate Test DC sessions; the live Test Network provisioning gate
is independent of Main Network. Guided login and session adoption support
both explicitly selected networks. Register a new Test user in an official
Telegram client first; Telyx signs in to existing users only. See the
[terminal guide](TERMINAL.md#use-the-menu).

```sh
printf '%s\n' '{"network":"main","account":"test-user"}' |
  telyx --state /private/telyx call account_identity
```

This connects/reuses the selected account through the shared owner and checks
its user/network identity even when there are no bot targets. The underlying
session reconnect and historical identity guards remain those of the core.
Operator-owned account, session and credential-reference changes use the
exclusive offline configuration transaction. Dedicated target provisioning
uses the live Core registry transaction below. Do not edit active sessions
or credentials concurrently from another client.


## Current-session logout

The private Core has a separate owner-only lifecycle for explicitly approved
logout of its selected current native session. The ordinary
`account_authorization_revoke` action continues to handle other authorizations
and must not silently log out the acting session. The trusted Terminal exposes this action under **Accounts & sessions > Sessions & security > Log out current Telyx session**. See the [operator guide](TERMINAL.md#use-the-menu).

The private owner socket accepts `operator_session_logout` with `network`,
`account`, `operation_id` and the freshly observed current
`authorization_ref` from `account_authorizations_list`. It is not registered
in public capabilities, the delegated API/MCP/CLI or scenario actions.
The caller must select the exact enrolled actor and session and explicitly
authorize the consequential native effect before invoking it. The selected
idle account is reserved during submission and retirement; unrelated accounts
remain available. The intent and native acknowledgement use the existing
durable operation journal.

The lifecycle uses [auth.logOut](https://core.telegram.org/method/auth.logOut)
and requires the native `auth.LoggedOut` response. The Telethon high-level
logout helper deletes the local SQLite file, so this lifecycle instead retires
the native connection using the ordinary adapter retirement mechanism.
Local registration, grants, session file, and historical evidence are retained.
The result separates positive remote acknowledgement from confirmation of
local identity invalidation and disconnect; a failed disconnect retains
native ownership for recovery. Returned future-auth tokens are not retained,
exposed or used to bypass the existing private human enrollment flows.

An ambiguous provider outcome is not proof of logout. The original operation
ID can be replayed on the private socket, or inspected via private
`account_operation` while the account is registered. A durable exact native
acknowledgement permits journal-only recovery even after an interrupted
final write or layout restore. If both acknowledgement and final writes fail,
the still-running Core retains its sanitized receipt in the existing
unfinalized recovery state until a successful journal write; after process
loss without durable evidence, the outcome remains unknown.
If the cleanup result was not retained, it
remains unconfirmed; the evidence does not describe the authorization state
of a later replacement session. Do not repeat the native request for recovery.
To resume native work, use the existing verified same-actor session replacement
or private enrollment/adoption flow. Actual logout on an authorized live
account and authenticated recovery must be qualified separately.


## AI-assisted dedicated target provisioning

In the trusted terminal, configure the selected account under
**Accounts & sessions > Edit account / AI access > Configure AI access**.
Full Management includes dedicated bot preparation, creation, management and
reconciliation without a separate switch. Custom Access selects the needed
methods and peer scope; Read Only cannot provision or change bots. The local
operator retains its separate trusted surface. These grants never confer
Telegram ownership, bypass native eligibility or authorize unrelated accounts.
Revocation is evaluated by the same authority as other delegated actions;
already submitted effects are not undone. See the
[unified authority contract](RUNTIME.md#configured-authority).

Use `target_list` with network/account to discover registrations, even
when the account has zero targets. Through the same CLI/API/MCP contracts:

| Method | Additional fields and effect |
| --- | --- |
| target_prepare | target alias, operation_id, intended username; creates a pending registration with private token storage or reattaches a retained creation intent |
| target_update | target, operation_id, provision_id, corrected username; changes a prepared intent before an uncertain/confirmed creation effect |
| bot_create | target, operation_id, username, name, optional manager_target; creates the dedicated bot and verifies its retained token before enabling interaction |
| target_reconcile | target, original bot_create or bot_rotate operation_id, optional timeout_seconds; verifies retained credential state without repeating BotFather |
| target_remove | target, operation_id, exact provision_id; removes only the managed local registration, retaining remote bot, credentials and evidence |

Supply explicit network/account on every request. Obtain the current replay
prefix from capabilities for new IDs. The preparation operation ID is the
returned provision_id, not a Bot Token. A pending target cannot be used to
interact with a pre-existing peer matching its intended name. For example
(illustrative IDs; choose unused IDs and authorized dedicated aliases):

```json
{"network":"test","account":"lab","target":"probe","operation_id":"prepare-1","username":"YourDedicatedBot"}
```

Pass that object to `target_prepare`, then call `bot_create` with the
same network/account/target, matching username, display name and a new
operation ID. The Core owns the single registry, automatic token storage,
identity binding, atomic publication and exact local operation replay.
Live target changes do not restart the Core or other sessions.
A target in active operation/scenario use is not removed or edited
mid-flight. Operator-defined backend hooks remain under local management.
A local removal is not bot deletion. An uncertain managed creation is
associated with the verified Telegram user, network and canonical username,
not just its registration alias or token destination. If that registration
is removed, inspect its original operation with the original scope and ID.
Preparing the same username under an authorized account for that same
verified user and network returns `recovery_operation_id` and reattaches
the original private destination, even under a different alias. Use
`target_reconcile` with the newly prepared scope and that original creation
operation ID; do not dispatch a second creation. If neither retained token
file exists, the uncertainty requires private operator inspection of the
original BotFather interaction, not another creation request. The original
outcome remains historical after reconciliation.

For local registry changes, `registry_commit_not_applied` means the original
registry file and contents are unchanged. Retry the same method with the
original arguments and operation ID (for example, send the original JSON
to `telyx --state /private/telyx call target_prepare` on stdin). The Core
revalidates authorization and current preconditions before finishing the
local transaction. The `operation` method only inspects/reconciles
persisted state; it does not retry an unapplied mutation.
`registry_transaction_conflict` indicates that the original baseline
cannot be established; inspect the current registry before deciding on
a new intent. `registry_commit_unconfirmed` indicates unresolved storage
or durability evidence. The original observed failure is retained in
`registry_failure` when available, even after successful recovery. Once
the exact committed state is verified and durably recorded, subsequent
intentional registry edits do not cause historical operations to reapply.
These recovery paths do not dispatch Telegram effects.

## Bot configuration and lifecycle

For a dedicated managed target, add an optional token reference to its
existing configuration. Example fragment (illustrative names/paths only):

```json
{
  "qualification": {
    "username": "YourDedicatedBot",
    "token_file": "/private/state/dedicated.token"
  }
}
```

The token directory must be private/owner-only; an existing token file must
be owner-only and regular. Existing tokens can be referenced in place, without
export. For creation, configure the intended username with no bot ID pin or
previous target binding and a token file that does not yet exist. Use a new
alias for a different remote bot identity.

Use the same JSON contracts through CLI (`call METHOD`), private HTTP
(`POST /v1/METHOD`) and MCP (`telyx_METHOD`). All bot calls require explicit
network/account/target; mutations also require an operation ID unique to the
intended action.

| Method | Additional arguments and result |
| --- | --- |
| account_identity | account/network only; verified user ID |
| target_list | account/network only; target metadata and effective account authority, no credential paths |
| bot_inspect | optional setting and its selectors; token getMe matched with the native user-client bot identity; without setting, returns the original name, description, short_description and default-scope commands |
| bot_create | username matching the configured target, name, optional manager_target; verified bot ID and username, token retained locally |
| bot_configure | setting, typed value and applicable selectors; provider acknowledgement and actual readback |
| bot_rotate | replacement token must resolve the same bot and old token must be rejected; new token replaces the old file atomically |
| bot_delete | irreversible deletion of the exact confirmed dedicated bot; after provider acknowledgement and old-token rejection, remove the now-invalid token file |

The optional positive timeout_seconds (default 30, from the qualified
conversation window) is a per-provider-call/conversation-step timeout, not a
total operation duration or a usage cap. Provider limits and language support
are native. Discover the installed per-setting contracts rather than guessing
arguments:

```sh
printf '%s\n' '{"method":"bot_configure","include_schema":true}' |
  telyx --state /private/telyx call capabilities
```

| Setting | Value and selectors |
| --- | --- |
| name, description, short_description | String; optional language_code. |
| commands | List of command/description objects; optional language_code and audience: default, all_private_chats, all_group_chats, all_chat_administrators, account_chat. |
| menu_button | Native default, commands or web_app object; audience default or account_chat. |
| admin_rights | Boolean-field patch of the bot's suggested default administrator rights; optional for_channels. Existing unrequested rights are retained. |
| features | Typed patch of native bot settings; inspect first for observed fields and adaptive_boolean_candidates. |
| webhook | Native endpoint/delivery options; empty url removes the endpoint; optional explicit drop_pending_updates, use_configured_secret and certificate artifact. |
| profile_photo | Native static/animated/remove operation; uploaded media uses a scoped artifact reference. |

For account_chat the provider receives the verified acting user's chat ID,
not an arbitrary ID supplied in the request. Default administrator rights are
suggested settings, not a grant of privileges in an actual group/channel.
For features the [native setMySettings](https://core.telegram.org/bots/api#setmysettings)
contract is used. A future Boolean capability field can use this same
setter when actually observed in the verified bot's getMe response; a
discovered field is not proof that the provider accepts changing it. Missing
or mismatched readback is unconfirmed. No arbitrary Bot API method proxy.

For example, use the existing scope and a new operation ID with
`{"setting":"commands","audience":"account_chat","language_code":"en","value":[{"command":"start","description":"Start test"}]}`.
Inspect that setting with identical selectors to verify its value.
If a reserved configuration operation fails before the native setter is
submitted, its outcome is `not_submitted` with `effect_dispatched:false`.
Resolve the preparation failure and use a new operation ID for an explicit
new attempt. A setter acknowledgement followed by failed readback remains
uncertain; do not repeat it under a new ID merely to obtain confirmation.

Webhook configuration is an explicit remote effect; changing/removing the
endpoint can interrupt delivery, and dropping pending updates is destructive.
Inspect and obtain authority for the intended endpoint and queue action.
Supply only an authorized non-secret endpoint in the request; existing
provider endpoints may contain secret path/query data. Readback returns
endpoint origin and digest rather than the full endpoint, with available
delivery metadata. For native secret_token, configure the target's optional
`webhook_secret_file` as an owner-only regular local file in a private
directory; set `use_configured_secret:true` in the typed webhook value.
The secret never crosses the CLI/API/MCP request. Telegram does not return
that secret; the result distinguishes setter acknowledgement from endpoint
readback. A confirmed configuration is not confirmation of delivery: inspect
`pending_update_count`, `last_error_date`, `last_error_message` and
`last_synchronization_error_date` when available, and independently correlate
actual receipt at the configured endpoint. Zero pending updates or absence of
an error alone does not prove that a particular update was received. A requested queue drop is not independently counted, and an empty
allowed_updates list requests the provider's effective default. See
[setWebhook](https://core.telegram.org/bots/api#setwebhook).
A public PEM certificate can be provided as a verified artifact reference
in the webhook value. Private keys are not accepted as certificates. The
readback confirms the provider's custom-certificate flag, not the exact
certificate bytes. Profile photo operations use the same scoped artifacts:
inspect profile_photo and discover its schema before selecting a static
or animated upload or removal. Telegram may transform image/video bytes;
a changed current photo identity or confirmed removal is read back, not
a hash match to the uploaded source bytes. An unchanged identity does
not establish a successful change. Chat-specific selectors beyond the
selected account remain separate from bot configuration. Provider
mutations in new setting families require actual qualification on dedicated
targets.

Ordinary creation, rotation and deletion use the verified BotFather identity on the
selected network and the English command flow established by the earlier
provider-feasibility experiments. Main Network retains the verified-account
requirement. On the provider-confirmed Test Network, native fresh resolution
of the canonical BotFather username must identify the matching bot user
(not deleted, scam or fake); the production verified badge is not required
there. No fixed numeric service ID is assumed. Each stage checks the
expected action-specific prompt, not generic keywords. When Telegram supplies a reply reference, it
must identify the particular preceding message; before advancing, the latest
dialogue message must still match the accepted prompt and keyboard. Target
selection checks the requested username and any provided options; deletion
requires an unambiguous target-bearing confirmation and a recognized positive
terminal response. Provider success is separately reconciled against Bot API
identity and credential rejection where applicable. Unexpected or intervening
messages stop the sequence as uncertain, preserving the last durable stage and
safe message correlation where available; no automatic cancel or retry occurs.
A later unthreaded message with indistinguishable content or an external
client changing the dialogue after the read-only check cannot be ruled out
by Telegram's conversational protocol. See the [release evidence](https://github.com/AChWorks/telyx/releases)
for operation- and network-specific live qualification; other prompt variants
remain unqualified. The shared owner serializes lifecycle
dialogs by verified user/network and token/settings operations by target
network/username, including direct send/click to a configured BotFather
target. Other external clients or independent cores ignoring these local
coordination rules can still interfere. Do not use them concurrently for
BotFather administration. No extra Telegram client/session or automatic
application retry is created.

Rotation and deletion affect real Telegram credentials/bot state: invoke
only with explicit authorization for that exact dedicated target. Do not
use an operational bot as a qualification target. Never put token values in
requests, arguments, logs, scenario plans or GitHub. Known credential fields
and private token adoption share the same structural
check without guessed numeric ID or secret-length limits. Native Bot API
identity confirmation is authoritative. Creation and rotation independently
confirm the action-specific success and unique explicit credential field.
All occurrences of credentials identified in explicit contexts or already
known to the lifecycle operation are redacted within the same message
projection or lifecycle result before persistence. Unstructured text also uses a conservative
token-like heuristic, not an authorization check. Do not supply arbitrary
secrets as general message/scenario data. Raw BotFather prompts and
token-bearing provider URLs are never returned by the lifecycle adapter.

## Recover a lifecycle operation

Lifecycle operations share the existing durable operation IDs, journal,
identity guards and terminal replay. The journal records the verified user
and intended target before creation; bot_id is null in that historical
submission identity until the separate confirmed result identifies the new
bot. Existing-bot mutations retain the verified user/bot IDs. Configuration
values are fingerprinted in the intent, not duplicated in plaintext.
Before dispatch, the journal also captures the original non-secret absolute
credential destination as `intent.credential.destination` and, for creation
or rotation, `intent.credential.staged`. These are historical file associations,
not token values. Use ordinary non-secret paths (never a token in a filename).
An older development record without this association remains historical; do
not infer its original path from a newer configuration.

Inspect `operation` using the same scope and ID. A pending record is active
only while the core owns its task. The progress field records the last
durable stage/next intended effect, not proof that the following effect
happened. A failed later step, disconnect or local write failure can leave
a genuine remote effect; no automatic resume or repeat is attempted. An
explicit rejection of the single configuration setter differs from an
unconfirmed readback after a successful setter.

A newly returned token is first retained in an exclusive mode-0600 staged
file in the configured token directory, before remote identity verification.
Its name is `.telyx-token-` followed by the SHA-256 of the canonical JSON
array [absolute configured token path, operation_id] (UTF-8, compact
separators, no ASCII escaping, as in telyx.store.digest). A failure may leave
this file or an already-published final token. Retrieve the original locator
from the operation intent even if the configured token reference has since
changed. Never overwrite or delete these files to make a retry possible.
Privately inspect the stage, actual BotFather dialog and native identity;
do not paste tokens into a chat. Use target_reconcile for the exact retained creation or rotation
operation; it checks the current private files, original association and
native token identity without repeating BotFather. For rotation, a retained
old token must be rejected before replacing it. The original operation
outcome remains historical; a later verified recovery is not retroactive
proof of its original acknowledgement. Operator-owned relocation remains
available offline when the original association has changed. An operation ID still replays the historical outcome and
original association, not the new location. A confirmed result with
`token_retained: true` and `credential_basis: historical` describes the original
publication, not present file availability; it does not rewrite history or
prevent legitimate registry edits.
Use a new operation only for a newly authorized intended effect after
reconciliation, not as a retry of an unknown outcome.

The verified deletion result does not erase historical operations, events
or scenario evidence; the now-deleted target's cached entity is discarded.
The old alias remains bound to its historical identity. Do not reuse it for
a different bot. No schema rewrite or new dependency is required.

## Read-only installed qualification

With the private core and HTTP MCP services running and an existing
authorized target with its token reference configured, run
`qualification/probe_runtime.py lifecycle-inspect` using the same arguments
as in the runtime qualification guide. This mode verifies account/bot
identity, the four original/default settings and matching results through CLI,
local API, stdio and Streamable HTTP MCP. It does not create, configure,
rotate or delete anything, and it does not print identity values or secrets.
It is not a substitute for live qualification of the new mutation paths.

### Native Managed Bots

Prepare the dedicated child target using the existing registry flow, then use
`bot_create` with its username, display name, and `manager_target` naming an
existing verified manager bot in the same enrolled account. Omit the manager
selector to retain ordinary BotFather creation. The selected manager must
have the native management capability enabled. The user session checks the
username and calls the native creation method; the manager retrieves the
child credential with the non-rotating token getter. Verify actual owner
inventory, the child's native manager relationship and its token identity
before publishing the private credential and promoting the target. Reuse the
existing operation and credential stage; no token is returned in API/MCP
output. If the creation response or token retrieval was interrupted, use
`target_reconcile` with the original operation ID. The native child and its
manager must match the recorded intent before retrieving the token; do not
send another creation request. A confirmed prior remote effect remains
historical, and successful reconciliation is separately recorded. The
existing owner-authorized BotFather rotation/deletion flow remains separate.
Use `bot_rotate` with the explicit `manager_target` to replace a managed
child credential using its native manager. The Core verifies manager,
child identity, native relationship and current credential, stages the
replacement privately, checks the new identity and rejection of the old
credential before replacing the local file. On an uncertain response,
`target_reconcile` uses the non-rotating native getter and verifies the
same original intent instead of repeating replacement. No token is
returned. Native client creation requests remain separately qualified. See [native Managed Bots](https://core.telegram.org/api/bots/managed-bots).
