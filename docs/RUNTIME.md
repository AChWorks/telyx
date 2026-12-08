# Shared Core, CLI, REST and MCP

Telyx uses a single session-owning Core for the terminal, software and AI clients. Python 3.11+ is required; supported dependency versions are declared in [pyproject.toml](../pyproject.toml). The Core owns verified identities, native sessions, operation intents and evidence; the delegated interfaces do not start additional Telegram clients.

For account, peer and chat operations see [native management](MANAGEMENT.md); for messages, media, updates and bot actors see [interaction contracts](INTERACTIONS.md); for recovery, retention and private backup see [state and recovery](STATE.md). The [terminal guide](TERMINAL.md) covers guided operator workflows. Use the live capability catalog for exact methods and schemas rather than treating the [selected method reference](METHODS.md) as a complete inventory.

**On this page**

- [Install and configure](#install-and-configure)
- [Configured authority](#configured-authority)
- [Capability discovery](#capability-discovery)
- [MCP paths](#mcp-paths)
- [Scenario execution](#scenario-execution)
- [Validation](#validation)

## Install and configure

On a Linux host, use the [one-line release installer](../README.md#install-or-update-on-linux)
or run the [operator installer and terminal menu](TERMINAL.md) from a complete
source checkout. Both manage the local environment without routine upgrades:

```sh
bash install.sh
```

For source-based automation, install into a private virtual environment:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
```

### Accounts and private configuration

Use an operator-enrolled Telethon SQLite session for each account. Enrollment
and bot lifecycle qualification are described in [the fixture guide](../qualification/README.md)
and the [release notes](https://github.com/AChWorks/telyx/releases). The shared Core and delegated API/MCP do not enroll accounts, copy sessions or log in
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

### Core and local transports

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
.venv/bin/telyx --state /private/telyx status --json
printf '%s\n' '{"network":"main","account":"test-user","target":"qualification"}' |
  .venv/bin/telyx --state /private/telyx call identity
```

The installer registers the native `telyx` command, with the selected private
state as its default. No subcommand opens the terminal menu; CLI machine calls, API and MCP
workflows remain machine-oriented. Human management commands display a
readable report on a TTY; use `--json` for the exact machine result, or pipe
stdout as before. See [CLI reports and automation](TERMINAL.md#cli-reports-and-automation) and
[shared launcher registration](TERMINAL.md#shared-command-from-root-and-the-installation-owner)
for the root/owner command. A root invocation of that command runs as the
selected owner and accesses the same Core, not a second privileged runtime.
Existing automation may continue calling the virtual environment's console
entry point and passing an explicit `--state`.

### Local startup check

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

### CLI and REST requests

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
JSON request/result. Invalid command/method usage exits with code 2. Inspect exact typed arguments via the discovery interface below; the [selected method reference](METHODS.md) provides additional usage notes.

For repeated software reads, reuse one ordinary HTTP client rather than
starting the CLI or constructing a new client for each request. For example,
with the existing Python runtime's HTTPX dependency (replace the socket and
scope with your own authorized fixture):

```python
import httpx2 as httpx

scope = {"network": "test", "account": "tester", "target": "demo"}

with httpx.Client(
    transport=httpx.HTTPTransport(uds="/private/telyx/api.sock", retries=0),
    base_url="http://localhost",
    timeout=httpx.Timeout(None, connect=5.0),
    trust_env=False,
) as client:
    for method, payload in (
        ("capabilities", {"method": "identity", "include_schema": True}),
        ("identity", scope),
        ("history", {**scope, "limit": 20}),
    ):
        response = client.post("/v1/" + method, json=payload)
        response.raise_for_status()
        value = response.json()
        if not isinstance(value, dict) or value.get("ok") is not True:
            # Retain the application result privately for diagnosis.
            raise RuntimeError(f"{method}: application result not successful")
        result = value["result"]
        # Consume the result before making decisions or subsequent calls.
```

This is a read-only example, not a complete mutation or Scenario response
verifier. Validate the relevant response identity and application outcome
when using mutation or Scenario methods. Preserve the original operation
or run ID and reconcile uncertain effects; a network error must not become
an automatic retry with a new ID. The existing CLI and MCP adapter perform
their canonical response verification.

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

In the trusted local Terminal account editor, choose Full Management,
Custom Access, Read Only, or remove the account-wide grant (registered peers only).
The local operator may change grants against a current registry snapshot
without restarting a running Core; the operator-only compare-and-set route
is not an advertised delegated method. New delegated admissions and
mutation preparation use the current grant; already submitted effects are
not undone. A configured grant is not proof of provider eligibility or live qualification.
Full Management includes dedicated bot provisioning; Custom Access selects
the exact operations (including target_prepare, target_update, bot_create,
target_reconcile and target_remove); Read Only does not permit these writes.
A custom fixed peer selection cannot authorize an as-yet unknown new peer.
The private operator remains separate from delegated access.
The [private phonebook methods](MANAGEMENT.md#private-native-phonebook-management)
use explicit `telyx operator-call METHOD` with JSON on stdin and the owner
socket, including private account-operation inspection. Public `call` and
MCP/Scenario discovery do not implicitly elevate to that transport.

## Capability discovery

Discover the installed Core contract without connecting to Telegram:

```sh
printf '%s\n' '{"method":"send","include_schema":true}' |
  telyx --state /private/telyx call capabilities
```

Use `{"query":"create bot"}` to find matching public methods by name and
description, with exact names and practical task phrases ranked first; then
request the schema of the selected method. Search accepts concise phrases
such as `send file to bot`, `send file as bot`, `poll bot updates`,
`list failed scenarios`, `list uncertain operations` and
`read webhook delivery errors`. For interactive bot QA, search
`read latest message buttons` (history, with scoped button keys),
`click message button` (user action), or `wait for message edit` (observation).
`read forum topic messages` discovers history with a topic ID, while
`mark topic history read` changes the native read pointer. Explicit read-task
phrases (including identity verification) do not recommend mutation contracts
solely because their names or descriptions mention readback. Exact names and
explicitly requested effect-bearing actions remain discoverable, including
`read and mark topic history read` and `verify and reconcile retained creation
credentials`. A compound search still selects existing candidate contracts;
it neither executes nor decomposes a workflow. A list of operations is distinct
from an exact operation read; select the account-scoped or target-scoped
contract as appropriate. It is lexical discovery, not a decision to execute a matching
action: check the actor, effect, scope and exact method contract. When the
method is already known, request it directly instead of searching or loading
the full inventory. In particular, `{"method":"capabilities"}` returns the
current replay policy with one metadata entry and no unrelated schemas.
These explicit lookups reduce returned JSON; native MCP tool loading still
depends on the client and the full MCP inventory remains available.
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
Each running MCP adapter reuses its private delegated HTTP client across
calls and closes it when the adapter stops. Every request still reaches
the same Core authority checks and response verification; the shared
connection pool does not add an active-request quota or retry uncertain
operations.
An approved authenticated remote connector/tunnel would expose only the MCP
adapter, not the local API. Offline qualification exercises independent native MCP HTTP client
sessions sharing this core, including concurrent distinct synthetic Main
Network accounts targeting the same bot, cross-account callback and
operation identity rejection, and equal numeric IDs on Main/Test Network.
Only the native Telegram provider boundary is substituted. These synthetic checks are distinct from the separately recorded actual
same-network multi-account qualification in the [release evidence](https://github.com/AChWorks/telyx/releases).
Local stdio/HTTP tests do not prove ChatGPT client compatibility,
remote HTTPS/authentication or connector enrollment; no public endpoint
is created by these commands. For ChatGPT, use an authorized private
[Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
or supported authenticated remote connector targeting the MCP adapter.
Associate the private plugin with the tunnel and start the adapter through
the tunnel's operator-owned configuration; do not expose the REST API.
Confirm tool discovery and `telyx_status` first, then use the explicitly
authorized account/target with `telyx_identity` and actual history/interaction.
The [release evidence](https://github.com/AChWorks/telyx/releases) records the tested client/transport and access scope.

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
single execution when practical. Each concrete CLI method call loads the existing typed
registry; help and status do not need that registry. Direct HTTP avoids
repeated CLI startup without changing the Core or its grants. Use the
[local API examples](#cli-and-rest-requests) or a reusable HTTP client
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
for run inventory, [selective scenario results](SCENARIOS.md#selective-scenario-results)
for explicit run/matrix/status summaries or exact selected step evidence,
scoped operation search and digest-only media evidence or explicit artifact
retrieval.
Request complete relevant evidence when needed. MCP structuredContent
contains the original application object; its compact JSON text fallback
retains the same data for clients that do not consume structured results
(see the [MCP tools specification](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)).
Default full results are unchanged; smaller scenario views are explicit and
never remove retained evidence. No result fields are silently removed to save
tokens. Measure actual
input/output usage and task success in the target client before claiming
token savings.

## Scenario execution

Use the [declarative scenario guide](SCENARIOS.md) for reusable ordered
steps, scoped waits, assertions, durable run results and recovery through
CLI/API/MCP.

## Validation

### Source ownership

Use [PROJECT-SPEC.md](PROJECT-SPEC.md) for durable design and approved
boundaries, the [roadmap](https://github.com/AChWorks/telyx/issues/29) for
priorities and the linked active Issue for exact acceptance. Git, PRs,
checks and releases own implementation, review and delivery evidence.

| Change | Start with |
| --- | --- |
| Public method / schema | `models.py` (typed contracts/effects), `surface.py` (discovery), `core.py` (dispatch), `authority.py` (effective grant) |
| Telegram provider behavior | `telegram.py` and `native_*.py` (user actor); `bot_api.py`, `bot_actor.py` and native bot helpers (bot actor) |
| Identity / lifecycle | `config.py`, `registry.py`, `lifecycle.py`, `enrollment.py`, `private_state.py` |
| Durable evidence / scenarios | `store.py`, `observations.py`, `artifacts.py`, `scenario.py`, `backend.py`, `predicates.py`, `retention.py`, `backup.py` |
| Interfaces and installation | `cli.py`, `local_api.py`, `mcp_adapter.py`, `operator*.py`, `terminal.py`, `presentation.py`, `tunnel.py`, root installer and `scripts/launcher.py` |

Runtime modules are under `src/telyx/`. Follow the existing owner instead of
adding a second registry, adapter or executor. Reuse synthetic support
modules `tests/fixture_*.py`; keep actual test cases in `tests/test_*.py`.
Shared fixtures are not collected as tests. For new shared test helpers,
use the same naming convention rather than importing another collected test
module. The impact planner follows reverse transitive imports of these helpers
and the qualification probe and plan modules. A changed helper with no
identified test consumer requires full validation, including mixed changes.
Keep real-provider qualification in `qualification/`, separate from the
offline suite.

### Local development and CI

Reuse a compatible virtual environment. For a source-only change, import
the current checkout directly rather than reinstalling for every edit:

```sh
PYTHONPATH=src:tests .venv/bin/python -m unittest -q -b test_predicates
python3 scripts/ci_plan.py plan BASE_COMMIT HEAD_COMMIT
```

Use actual commit SHAs for the planner; it does not analyze uncommitted
edits. Reinstall in the development environment when dependencies, package
metadata or entry points change; use installed-package tests for installer
and distribution changes. For installed-package metadata, subprocess, installer and full offline
validation, install the exact candidate in an isolated development environment: MCP stdio subprocesses
use a sanitized environment and may not inherit PYTHONPATH. A source-only
parent can otherwise test a different installed runtime in its children.
Do not update the live runtime just to test code.

The single Offline validation workflow uses the same exact-tree planner.
Markdown, verified Python comments (including launcher scripts), and
semantically unchanged package TOML skip dependency/build/test jobs. Only
unambiguous leading shell/configuration comments are skipped; other
shell/configuration changes retain validation.
Audited static terminal prompts, label tables and presentation copy use
related presentation tests, including indirect fixture consumers, on one Python
version. Test/probe/plan/fixture changes include reverse transitive consumers; installer scripts select their
dedicated tests. An ordinary static release-version-only change installs the
actual package and runs metadata, installer and direct-consumer tests on both
Python versions; any other metadata, dependency or build-input change uses
full validation. Shared runtime behavior, configuration/CI behavior changes,
removed or uncertain inputs use full validation on Python 3.11 and 3.13.
Manual runs and merge-queue checks are full. Do not use skip-CI commit messages to bypass impact selection.

The planner reports coverage explicitly. Only superseded cumulative PR runs
cancel; main pushes remain independent. A merge push can reuse a successful
PR only when the tested tree, both parents, actual recorded coverage
(mode, Python versions, selected modules), and relevant jobs/steps prove
the required validation. Missing, incompatible or expired evidence triggers
validation. Native unittest buffering keeps failed-test output and avoids
printing successful synthetic diagnostics. Each selected module must collect
actual tests; a full suite must be nonempty. Discovery failures cannot be
masked by successful tests in other modules. The repository currently has no
required status checks; review the complete workflow result, not the plan job
alone. Reassess skip/check semantics if protection changes. Source-bound
reuse does not guarantee future dependency/runner identity; use full
validation when those conditions materially change.

Full local offline validation (from an isolated development checkout with
its own virtual environment, not the live runtime):

```sh
.venv/bin/python -m pip install .
.venv/bin/python -m pip check
.venv/bin/python scripts/ci_plan.py run '{"mode":"full"}'
```

The [installed-runtime qualification](../qualification/probe_runtime.py)
uses the existing bot fixture and real session through CLI, API, stdio MCP and
Streamable HTTP MCP. Run it only against the independently authorized dedicated
bot with exclusive Bot API polling, while both core and HTTP MCP services
are running. Supply private state, bot metadata and token file paths; never
include token values in commands. It retains the latest successful journey
privately. Use its recover mode after a verified service restart to check
identity, history, durable operations and absence of duplicate sends. The
qualification script uses the installed package; it does not enroll, create,
delete, reconfigure or rotate bots.
