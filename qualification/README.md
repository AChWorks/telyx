# Telegram network qualification fixture

These are evidence-gathering fixtures, not the Telyx product runtime, public CLI contract or a simulator. The standalone bot-side probe uses only the Python standard library; the installed-runtime probe uses the installed toolkit and its native dependencies.

## Prerequisites (operator-owned)

- An authorized dedicated user on the explicitly selected Main Network or [Telegram Test Network](https://core.telegram.org/bots/features#testing-your-bot), with only synthetic test data.
- A dedicated bot created on the same network, not an operational bot, and exclusive polling ownership (no other poller or webhook).
- A dedicated isolated Linux environment with Python 3.10+ and TLS access to the selected Bot API.

Telegram's documented test-number registration and reported service behavior conflict (see [TDLib #3370](https://github.com/tdlib/td/issues/3370)). Use a currently supported official account-registration flow. The fixture never registers, signs in or obtains a user session. Operator participation is required; do not share codes, sessions or bot tokens in a chat, arguments, general logs or the repository.

## Run the bot-side fixture

From a trusted local terminal on the isolated test host:

```sh
python3 qualification/probe_bot.py --network main --bot YOUR_DEDICATED_BOT_USERNAME
```

It prompts locally without echo for the dedicated bot token. For headless execution an operator may instead provision a regular, owner-only token file outside the repository and pass its path with `--token-file`. The script uses HTTPS and the explicitly selected API route (use `--network test` for Test Network), verifies the expected bot identity, and refuses to disturb an existing webhook. It does not change webhooks. It is not a passive observer: advancing `getUpdates` offsets acknowledge queued updates, including ignored updates. The operator must ensure exclusive polling ownership; the fixture does not independently discover other pollers.

1. Observe the JSON `ready` event and its generated command.
2. From the authorized test account, send that exact command in the dedicated bot's private chat.
3. Observe the correlated reply and press its Confirm button.
4. Verify the message is edited to the confirmed text. Retain the sanitized JSON event sequence, message and update identities. Check the independently observed client-side events as well; bot-side output alone is not proof of client event delivery or reconnect.
5. Reconnect the independently authorized user client and repeat in a fresh fixture run with a fresh command. Do not blindly repeat a send after an uncertain outcome. Inspect the actual chat and retained evidence first.

`--seconds` configures the one-shot qualification window. Method-specific success results must confirm chat/message identity, content, reply and keyboard correlation, and callback acknowledgement. Unconfirmable mutation responses are reported as unknown outcomes with available correlation IDs. Provider rejections and unknown outcomes are distinct failures; the fixture does not retry mutations, log token-bearing URLs, dump unrelated messages, or silently switch networks. The fixture ends after one successful callback/edit. A new run does not continue an earlier incomplete journey.

## Optional product-side evidence

For a **new** dedicated callback qualification journey, the fixture can
publish one independently owned application record into a new private
file in an existing operator-owned private directory:

```sh
python3 qualification/probe_bot.py --network main --bot YOUR_DEDICATED_BOT_USERNAME \
  --evidence-file /private/test-product/evidence.json
```

The optional flag does not alter existing fixture behavior when omitted.
Configure the corresponding scoped [backend hook](../docs/SCENARIOS.md#backend-assertion-hooks)
before starting the core. Use the fresh challenge from the fixture's
`ready` event as the exact correlation key. After matching the authorized
private command/reply/callback, the fixture atomically commits
`state: "callback_accepted"`, `callback_count: 1` and its bot-side
command/reply message IDs **before** sending callback acknowledgement and
edit requests. This is an application-side commit, not proof that the
subsequent Telegram feedback succeeded. Do not assume the two client ID
namespaces are equal. Wait for correlated Telegram feedback separately,
then assert the product-side fields in the same scenario.

This one-shot publisher refuses to overwrite existing evidence; use a
fresh file for each new fixture journey. Preserve any evidence after an
uncertain or failed provider operation and inspect it before considering
a new effect. Do not rerun previously accepted lifecycle, media or message
qualification just to produce a backend evidence file. Synthetic tests
exercise publication, failed provider feedback and actual assertion reads
without contacting Telegram.

## Installed media and deletion qualification

With the installed core and its separate private Streamable HTTP MCP adapter
running, use the same authorized dedicated test bot/account and exclusive
Bot API polling ownership:

```sh
.venv/bin/python qualification/probe_runtime.py media \
  --state /private/qualification-state --network main \
  --account TEST_ACCOUNT_ALIAS --target TEST_BOT_ALIAS \
  --token-file /private/dedicated-bot-token --cli .venv/bin/telyx
```

The probe sends one new synthetic document via CLI, verifies the exact
bot-side receipt, and echoes that file using the native Bot API. It observes
the correlated incoming document through MCP, checks its actual downloaded
bytes and SHA-256, and runs a durable digest/size assertion scenario.
It then deletes **only its freshly confirmed bot-side echo**, checks the
correlated native deletion observation, and verifies terminal scenario
replay. It never deletes the bot, the original upload or prior messages.
The user's and bot's message-ID namespaces are not assumed equal.

Use a private qualification state with the intended dedicated account/target,
and retain the exact `media-last.json` and associated journal for reconciliation.
Every intended one-shot effect is recorded before dispatch. The probe refuses
to overwrite existing media evidence; do not delete that file or launch
another run to resolve uncertainty. Inspect the recorded stage, original
operation ID via `operation`, the saved scenario via `scenario_status`, and
the actual scoped history/events instead. Deletion observation is best effort:
a timeout does not prove that a confirmed Bot API deletion failed. The probe
does not repeat the send, echo or deletion to manufacture a pass. No token,
raw provider file reference or attachment bytes are printed in its progress
output.

## Offline checks

Use the repository-root [offline validation commands](../docs/RUNTIME.md#validation) for these tests.

Unit tests supply synthetic update/result data and intercept the HTTPS client; they make no network calls and cannot demonstrate live network acceptance. A Main Network pass is not a Test Network pass. A successful run of this fixture with a real user account is not by itself proof of user-client behavior, session ownership/concurrency or actual ChatGPT and Agent integration. See the [release notes](https://github.com/AChWorks/telyx/releases) and revision-bound evidence in the [v0.2.0 historical qualification inventory](https://github.com/AChWorks/telyx/issues/22).

## Self-contained workload and fault qualification

The project-owned qualification paths need the installed Telyx package,
Python and the selected authorized environment. No unofficial standalone
Telegram test tool or simulated Telegram server is required.

For independent concurrent journeys against a running Core, pass a JSON
array of explicit `scenario_run` plans to the workload driver:

    .venv/bin/python qualification/probe_workload.py --state /private/qualification-state --parallel 4 < plans.json

Choose concurrency for the intended dedicated workload. The default is one.
Supply unique, caller-owned run IDs (including the currently required replay
prefix when applicable). The driver validates the plan envelopes before
submission, uses the same private API and scenario contract, and reports
per-run status and elapsed time plus aggregate counts, safe transport/error details
and the failed step identity when available (inspect the original run for full
assertion evidence). It neither invents
new run IDs nor retries an uncertain effect. Each input plan is independently
authorized and may run even when another fails; this is not an atomic batch.
Only use dedicated authorized accounts, targets and synthetic test data.
Respect actual Telegram provider limits. Inspect the journal with
`scenario_status` after interruption or a transport-unknown result; never
replace the run ID just to obtain a new effect. See [scenarios](../docs/SCENARIOS.md).

The offline tests use local synthetic state and the native SDK boundary.
They check independent concurrent scopes, actual scenario execution and
durable replay, provider rejection before apply, and loss of acknowledgement
after a recorded synthetic effect. They deliberately do not introduce a
fault-injection control into a live Core. These tests need no network or
credential; they are correctness and isolation evidence, not measured
Telegram throughput or genuine provider behavior. Use the real bot/runtime
fixtures for actual Main/Test Network acceptance.

## Browser-driven Mini App acceptance

Use a separately authenticated, operator-authorized Telegram client on the
selected network (for example the official Telegram Web client and an
existing browser runner). For a controlled app fixture, the project-owned
`qualification/miniapp/index.html` uses Telegram's
[official Web App SDK](https://core.telegram.org/bots/webapps#initializing-mini-apps).
It requires no additional Telegram test tool. It reports bridge and
launch-data presence, local confirm/reset interaction and optional Telegram
back-button, theme and viewport events. It does not transmit, display or
validate raw initData or claim that launch data is authentic.

1. For an ordinary-browser smoke, serve the static fixture on loopback
   using Python's standard-library HTTP server and open it in an isolated
   browser. Verify confirm/reset. This proves only the fixture's UI.
2. For genuine Telegram WebView acceptance, serve that fixture (or the
   intended product app) at an explicitly approved HTTPS endpoint; configure
   only the dedicated test bot's Web App button/menu, preserving the prior
   setting for restoration. Hosting and any externally effective setting
   change require appropriate authorization. Do not publish an endpoint
   automatically.
3. Open the actual authorized Telegram client, select the intended bot,
   correlate its observed message/peer identity or verified menu setting
   with Telyx, then deliberately open that app. Check visible client
   navigation, fixture bridge and launch-data presence, confirm/reset,
   supported back-button behavior and any required theme/viewport behavior;
   close the app and verify the return to the intended chat.
4. Record the actual browser/client version, network, action, viewport,
   non-secret correlation and observed assertions. The existing
   `backend_assert` JSON hook can consume independently published sanitized
   application evidence. Do not export token-bearing URLs, raw launch data
   or credentials. Restore the dedicated bot's previous settings.

The client owns its own authentication and WebView. Telyx neither transfers
its native session nor fabricates signed launch credentials. The fixture
does not contain a Telegram server, client emulator, authentication backend
or public service. An ordinary browser, synthetic test or native metadata
read cannot substitute for genuine WebView evidence. If authenticated
launch is unavailable, report that qualification gap.
