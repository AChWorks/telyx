# Account configuration and dedicated bot lifecycle

Development interface; see [the specification](PROJECT-SPEC.md) and
[Issue #1](https://github.com/AChWorks/telyx/issues/1) for scope and live
qualification status. Use only operator-authorized dedicated accounts/bots.
The shared API/MCP never handles login codes or passwords. The optional
[operator terminal](TERMINAL.md) supports direct local login and adoption.

## Adopt and manage enrolled sessions

The existing private configuration is the single registry. Prepare a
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
session must be operator-enrolled on the intended network beforehand. Reuse
the existing session in place; the runtime does not export, copy, revoke or
re-authenticate it. Authenticate a new account directly in a trusted operator
terminal using a supported native Telethon workflow, never by sending a login
code or session credential to an AI. The [Telethon test-server guide](https://docs.telethon.dev/en/stable/developing/test-servers.html)
describes separate Test DC sessions; the live Test Network provisioning gate
is independent of Main Network. The local terminal can adopt such a session;
native guided login is initially for an existing Main Network user.

```sh
printf '%s\n' '{"network":"main","account":"test-user"}' |
  telyx --state /private/telyx call account_identity
```

This connects/reuses the selected account through the shared owner and checks
its user/network identity even when there are no bot targets. The underlying
session reconnect and historical identity guards remain those of the core.
Changes to the registry require stopping/restarting the owner; do not edit
the active session or token file concurrently from another client.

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
| bot_inspect | optional language_code; token getMe matched with the native user-client bot identity; name, description, short_description and default-scope commands |
| bot_create | username matching the configured target, name; verified bot ID and username, token retained locally |
| bot_configure | setting (name, description, short_description, commands), value (string or list of command/description objects), optional language_code; exact provider readback |
| bot_rotate | replacement token must resolve the same bot and old token must be rejected; new token replaces the old file atomically |
| bot_delete | irreversible deletion of the exact confirmed dedicated bot; after provider acknowledgement and old-token rejection, remove the now-invalid token file |

The optional positive timeout_seconds (default 30, from the qualified
conversation window) is a per-provider-call/conversation-step timeout, not a
total operation duration or a usage cap. Provider limits and language support
are native. Commands currently use the Bot API default scope; profile photos,
other configuration methods and Managed Bots are not implemented by this
slice. See the [native configuration methods](https://core.telegram.org/bots/api#setmycommands).
No generic arbitrary Bot API proxy is added.

Creation, rotation and deletion use the verified BotFather identity on the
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
by Telegram's conversational protocol. See [Issue #1](https://github.com/AChWorks/telyx/issues/1)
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
do not paste tokens into a chat. If the operator verifies the staged token
is the correct current credential, reconcile or relocate the file with the
core stopped, then use bot_inspect after restart to verify the current
configuration. An operation ID still replays the historical outcome and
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
identity, all four supported settings and matching results through CLI,
local API, stdio and Streamable HTTP MCP. It does not create, configure,
rotate or delete anything, and it does not print identity values or secrets.
It is not a substitute for live qualification of the new mutation paths.
