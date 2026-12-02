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

```sh
.venv/bin/python -m unittest discover -s qualification -p 'test_*.py' -v
```

Unit tests supply synthetic update/result data and intercept the HTTPS client; they make no network calls and cannot demonstrate live network acceptance. A Main Network pass is not a Test Network pass. A successful run of this fixture with a real user account still needs a separate user-client library qualification, session ownership/concurrency, and actual ChatGPT and Agent integration proof under [Issue #1](https://github.com/AChWorks/telyx/issues/1).

## Optional simulator, fault and Mini App checks

Use the existing [tgfake](https://github.com/EvilFreelancer/tgfake) simulator
as a separate development fixture; it is not a required dependency and
does not replace Main/Test Network acceptance. The probe reuses the same
one-shot bot journey, but its adapter can only address a disposable loopback
simulator using synthetic credentials. It starts and stops its own simulator
process; no live session, token or operational configuration is used.
Provide a trusted executable obtained from a reviewed release and verify
its published checksum. The first evaluated release is v1.6.0.

    python3 qualification/probe_simulator.py --binary /path/to/tgfake --users 8

It exercises real simulator callback/edit behavior, a rejected 429 before
apply, a lost response after apply (one effect in the transcript and no
retry), isolated concurrent private chats, and signed synthetic Mini App
launch data. The count of concurrent users is configurable. This small load
smoke is not a production throughput benchmark. For a larger benchmark use
an external load tool against a dedicated simulation target, with measured
workload and explicit method checks; generic simulator success responses
are not evidence of an implemented operation.

Optionally supply --challenge and --evidence-file to publish a new
private JSON record for the existing backend_assert hook. Assert the
record's basis as well as its specific results. The evidence must never
be relabeled as live Telegram or a real client rendering result. The
simulator executable is not bundled with Telyx.

### Browser-driven Mini App acceptance

Use a separate disposable loopback tgfake instance and an isolated browser
context (for example Playwright through an existing Agent). No browser
dependency or native session transfer is required. The operator selects the
app and browser runner; the browser interacts with the actual app UI, not
just the simulated launch endpoint.

1. Start the verified simulator binary on an unused loopback port with
   `--token 123456:synthetic-test-only`; serve a synthetic Mini App on a
   separate loopback origin. Configure the simulator's menu with
   `setChatMenuButton` and a `web_app` URL pointing only at that fixture.
2. Open the simulator's chat page with its synthetic user 4242. Click
   `#menuButton` and use `frameLocator("#miniappFrame")` in Playwright.
   Assert that the real iframe renders the intended fixture and receives
   the synthetic launch fields. Do not export raw launch data.
3. Have the fixture signal `web_app_ready` and assert that
   `#miniappLoading` becomes hidden. Exercise a product-specific action
   inside the frame and assert the resulting app state; for a fixture
   which emits `web_app_setup_back_button`, assert that `#miniappBack`
   becomes visible. Exercise the simulator's theme and viewport selectors
   (`#miniappTheme`, `#miniappSize`) and close with `#miniappClose`;
   assert that `#miniapp` becomes hidden. Test actual theme/viewport
   behavior inside the app separately if it is part of product acceptance.
4. Record browser version, exact simulator version, correlation, assertions
   and evidence basis `actual_isolated_chromium_simulated_telegram_miniapp`.
   Shut down the disposable browser, simulator and app. The existing
   `backend_assert` JSON hook can consume an independently published,
   sanitized application result. No simulator success proves genuine
   Telegram WebView or provider signature verification.

For actual client evidence,
use an operator-authorized, separately authenticated Telegram client
(e.g. Telegram Web K on the selected network), select the same dedicated
bot, inspect the specific keyboard/menu and deliberately open only the
authorized Mini App. Reuse observed Telyx message and peer identity to
correlate that independent browser result. The actual browser owns login
and WebView/navigation; Telyx does not transfer its native session to it
or expose signed launch credentials. An operator-approved product evidence
publisher may export a non-secret correlation/result into the existing
backend assertion hook. Record the browser/client version, network,
action, viewport and observed result independently of protocol evidence.
Do not treat the native URL/button metadata or simulated HMAC as proof
of actual navigation, rendering, or Telegram's third-party signature.
