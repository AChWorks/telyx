# Shared-core runtime (development candidate)

This initial installable slice owns already-enrolled Telegram user sessions and
offers machine-readable text and inline-callback interaction with explicitly
configured bots. Python 3.11+ follows the official MCP SDK requirement. Telethon
1.45.0 and the MCP Python SDK 2.3.0 are the qualified integration versions.
This is a development package, not a released product or finalized public UX.

## Install and configure

On an isolated Linux host, from the repository checkout:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
```

Use an operator-enrolled Telethon SQLite session for each account. Enrollment
and bot lifecycle qualification are described in [the fixture guide](../qualification/README.md)
and [Issue #1](https://github.com/AChWorks/telyx/issues/1). The runtime does not enroll accounts, copy sessions or log in using
chat-supplied secrets. Existing authorized sessions can be used in place.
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
JSON holds the Telegram `api_id` and `api_hash` and must be operator-provisioned.
Optional `user_id` and target `bot_id` pin a known remote identity; otherwise
the first verified identity is durably bound in the journal. Reconfiguration
must preserve account/target identity semantics; use a new alias for a different
identity. The journal associates each verified binding with the local session
path/file identity or normalized bot username. Changed configurations or
conflicting pins cannot retrieve/replay evidence under the old alias until
the same remote identity is verified again; detected identity mismatches
remain invalid across restarts. A session-file replacement while the core
is running requires restarting the owner. Local association checks are not
proof of current remote identity, and routine historical reconciliation
does not contact Telegram. Each account explicitly selects main or test and uses a separate
session. A Test Network session must already have been enrolled on that network.
The core checks the actual network and never switches to another implicitly.

```sh
.venv/bin/telyx --state /private/telyx serve
```

The core holds advisory Linux locks on its private state and the actual session
file(s). This prevents competing Telyx owners, not unrelated Telegram clients
that ignore these locks. Stop other software using those files before startup.
The local HTTP API uses an owner-only Unix socket `api.sock`; there is no TCP
listener. Run the process in the foreground or via an existing service supervisor
(e.g. the Agent's service/job tools). No Gateway or second Agent connection is
needed. The CLI is a thin local API client:

```sh
.venv/bin/telyx --state /private/telyx status
printf '%s\n' '{"network":"main","account":"test-user","target":"qualification"}' |
  .venv/bin/telyx --state /private/telyx call identity
```

All calls except status use a JSON object on stdin and return a JSON object.
Exit 0 means the application result has `ok:true`; otherwise exit 1.
The local API exposes GET `/v1/status` and POST `/v1/{method}` using the same
JSON request/result. CLI and API operations:

| Method | Additional arguments (all scoped calls require network/account/target) |
| --- | --- |
| identity | none; connects/reuses the session and resolves the selected bot |
| history | optional positive limit, before_id |
| events | optional after (sequence cursor), positive limit |
| send | caller-generated operation_id, text |
| click | operation_id, message_id, row, column, callback_key from a current keyboard |
| operation | operation_id; inspect a previous result without sending |

Only previously resolved bot targets are observed by the current live event
handler. Call identity to establish observation; history and mutations also
connect/resolve as needed. The journal records message/edit observations with
sequence cursors and the actual network/user/bot identity at recording; it is
not a guaranteed complete Telegram event stream. Callback correlation keys
include the verified network, user, bot/chat, message ID, position, label and
callback data. They are correlation values, not authorization tokens; obtain
a fresh key from history when a previously observed keyboard is stale.
After reconnect, use actual history to reconcile missing/uncertain events.
This slice displays other keyboard types/media presence but only supports text
send and ordinary inline callback actions. Delete events, other action types,
media transfer and guided enrollment remain outside this candidate.
Account configuration and dedicated bot lifecycle use the same core and
operation journal; see [the lifecycle guide](LIFECYCLE.md). Reusable scenario
definitions are described separately.

## MCP paths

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
telyx_history, telyx_events, telyx_send, telyx_click, telyx_operation), plus the
[scenario tools](SCENARIOS.md) and [account/lifecycle tools](LIFECYCLE.md),
with structured application results. Neither owns another Telegram session.
An approved authenticated remote connector/tunnel would expose only the MCP
adapter, not the local API. Local stdio/HTTP tests do not prove ChatGPT client
compatibility; no public endpoint is created by these commands.

## Scenario execution

Use the [declarative scenario guide](SCENARIOS.md) for reusable ordered
steps, scoped waits, assertions, durable run results and recovery through
CLI/API/MCP.

## Uncertainty and state

Use stable operation IDs unique to each intended effect. Identical requests
return the durable result; conflicting reuse returns operation_identity_conflict.
Before any mutation, the core journals the action, verified remote scope,
original UTC submission time and correlation intent. Sends retain a SHA-256
digest of the UTF-8 message text (not a second plaintext copy); use it and
the submission time to compare candidate messages in history. A matching
digest alone does not establish uniqueness or prove delivery. Clicks retain
the message ID, row, column and scoped callback key. The original request
fingerprint still prevents conflicting reuse.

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
No automatic retention deletion is performed in this candidate.

### Existing development journal

With all owners stopped, retain a private SQLite backup before updating
from the earlier development candidate. The core migrates the existing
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
non-mutating, including an older click request. Use the retained backup
if rollback to the earlier development candidate is required.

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
