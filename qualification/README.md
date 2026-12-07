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

For a retained dedicated polling fixture with existing unacknowledged
updates, select `--observe-only --user-id AUTHORIZED_NATIVE_USER_ID`.
Use this as the sole native poller during the independent publisher
journey (do not run Core Bot API capture concurrently). It observes
without offset advancement or subscription changes and matches only the
selected user; existing queue entries are preserved. A match hidden by
the native page is a timeout, not a reason to acknowledge other updates.

This one-shot publisher refuses to overwrite existing evidence; use a
fresh file for each new fixture journey. Preserve any evidence after an
uncertain or failed provider operation and inspect it before considering
a new effect. Do not rerun previously accepted lifecycle, media or message
qualification just to produce a backend evidence file. Synthetic tests
exercise publication, failed provider feedback and actual assertion reads
without contacting Telegram.

## Coordinated user and bot scenarios

For a dedicated polling bot whose existing private Bot API actor and user
association are already available to the same Core, run one local execution:

```sh
.venv/bin/python qualification/probe_runtime.py coordinated \
  --state /private/qualification-state --network test \
  --account TEST_ACCOUNT_ALIAS --target TEST_BOT_ALIAS \
  --run-id YOUR_NEW_QUALIFICATION_ID --seconds 30
```

Use the selected Main or Test Network, the currently required replay
prefix (if any), a new caller-owned run ID, and an exclusively controlled
qualification bot with no active webhook or competing queue consumer.
No token file, external polling process, new account or grant is needed.
The probe verifies the existing user/bot identity, sends one synthetic
request, captures its exact bot-side receipt, sends a correlated inline
keyboard reply, and independently observes the reply-to and button in
the user session. It runs the user click/edit-observation scenario and
the bot answer/edit scenario concurrently through the existing delegated
local API. Between them it selects the exact native callback by sender,
bot-side message ID, unique challenge and retained update key. It does
not assume equal user-side and Bot API message IDs.

The two scenarios have separate durable run IDs. Their terminal replay
must return the same outcomes without a repeated effect. After both
pass, delete only the two freshly created messages and verify absence
at their native history boundaries. No update acknowledgement, offset
advance or webhook change is performed. Older pending updates can make
native long polling return immediately; if the relevant callback is
not visible in the provider page, the configured observation window
expires and the fixture stops with retained evidence, rather than
consuming other updates.

The private evidence file `coordinated-<sha256-of-run-id>.json` in the
selected state records the exact plans and intended operation IDs before
submission, safe outcome/timing fields, correlation and cleanup. If an
effect or result is uncertain, the probe drains the submitted user
scenario and stops; it does not retry, issue a speculative cleanup or
reuse the ID as a fresh test. Inspect the saved exact plan and
`scenario_status` / `operation` before deciding on reconciliation.
The evidence file is an exclusive one-shot qualification record, not a
new product execution or retention policy. The Core's journals own
actual outcomes. Native timing is a measurement of that particular
journey; a local pass does not establish the same performance for
separate hosted tool calls, client programmatic support, or an
independent application/backend assertion. For the latter, use the
actual scoped publisher and backend hook described above.

## One-call hosted coordination

For the existing dedicated polling fixture, `hosted_plan.native_plan`
builds a deterministic plan for a fresh caller-owned run ID, with exact
native user/bot identities, non-consuming initial capture, coordinated
user and bot lanes, independent MTProto readback and task-only teardown.
Submit the complete plan in **one** hosted `telyx_scenario_run` call, not
separate calls between the provider-deadline steps. Save the original
plan privately before submission, then verify the terminal response,
exact plan replay, native history boundaries for deleted fixture messages
and retained initial queue keys. The Core's durable journal remains the
authority for interrupted or uncertain outcomes. No queue acknowledgement,
new bot or credential transfer is part of the plan. Only use the optional
inline variants on an existing eligible inline-enabled dedicated bot, in
an isolated fixture chat with no competing message producers. If a test
requires a temporary provider feature setting, preserve the original values
and verify restoration under the applicable authority. The history assertions
verify the exact new message identity and never interact with a different
latest message.

The plan builder has no network access and does not execute or retry
effects. For example, in the qualification checkout:

```python
from hosted_plan import native_plan

plan = native_plan({"network": "test", "account": "test-lab",
                    "target": "polling-lab-child"}, "fresh-run-id", 20)
```

Use `inline=True` for the query/answer/readback only, `inline_delivery=True`
for a selected text article with native message/content/via-bot readback,
inline callback and edit, or `rich_inline_delivery=True` for the equivalent
rich article journey. The rich variant uses two distinct native result
identities: it sends only the first and compares the independently observed
edited message's native block metadata to the second, unsent result. Both
variants verify the original and edited message through history, and edit
through an exact native event. The rich fixture establishes complete
observed block equality for a simple paragraph with no embedded media, not
client rendering or all rich formats. Use a different fresh run ID for each
variant. Preserve an uncertain send's original operation and message
identity for reconciliation; never send again just to obtain a pass.

Save and submit the exact plan via the authorized hosted connector. A
successful local or private HTTP call is not proof of hosted delivery;
verify the hosted client exposes the new schema. If the provider's queue
page cannot expose a new matching update, preserve the timeout and queue,
rather than consuming unrelated entries.

## One-call webhook coordination

For a dedicated bot **already configured and authorized for webhook
delivery**, the same plan builder can use the retained authenticated
ingress events rather than native polling:

```python
from hosted_plan import native_plan

plan = native_plan({"network": "test", "account": "test-lab",
                    "target": "YOUR_DEDICATED_WEBHOOK_BOT_ALIAS"},
                   "fresh-webhook-run-id", 20, webhook=True)
```

Before submitting, independently verify the exact bot identity and
`bot_inspect(setting="webhook")` readback for the intended HTTPS route,
including applicable update subscriptions. Confirm that the explicitly
authorized proxy routes only to the existing private
[`webhook.sock` ingress](../docs/INTERACTIONS.md#continuous-capture-and-authenticated-webhook-ingress)
and that the intended secret is provisioned privately. A configured
URL alone proves neither ingress reachability nor secret agreement.
Use a dedicated isolated bot/chat with authorized ownership of delivery;
do not turn a retained polling fixture into a webhook consumer merely
to run this plan. Registering or restoring a webhook and handling its
pending queue are separate operator decisions.

Save the exact original plan privately, then submit it through the same
`scenario_run` interface in one call. The webhook variant starts from a
scoped checkpoint and matches `bot_update` events through `wait_event`
with the exact authored challenge, native actor/message identity and
`update.capture_transport = "authenticated_webhook"`. It passes the
retained update key to the corresponding bot-side action; no initial or
final polling page, offset, acknowledgement, subscription change or
`setWebhook`/deletion is performed. The existing recipient-side MTProto
reply and edit checks remain independent. It supports the same plan
shapes for eligible inline variants; validate their own native feature
prerequisites separately.

Confirm terminal replay and independent native history absence for the
exact fixture messages. An observation timeout or missing webhook
evidence is not proof of failed Telegram delivery. Inspect the original
plan, operation IDs, scoped events and native webhook diagnostics
before any additional effect. Deduplication preserves the first durable
capture's transport; a row originally retained by polling does not
become webhook evidence on retry. This variant intentionally does not
claim visibility of the native unacknowledged queue.

Offline tests run the real private HTTP ingress, Core, authority,
journal and scenario machinery with synthetic provider/user boundaries.
They prove exact matching, duplicate ingress handling, grant filtering,
callback correlation, task-only cleanup, no polling and terminal replay.
They do not establish genuine public HTTPS dispatch by Telegram or
positive native inline eligibility. The historical Test Network public
delivery gap remains until separately authorized native qualification.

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

## Native specialized media qualification

For an existing exclusively controlled private polling bot and its enrolled
user, `media_plan` builds one-call hosted scenarios on the existing runner:

- `album_plan(scope, run_id, seconds)` sends two authored documents as one
  native group, checks independent recipient ordering/grouping and exact
  downloaded bytes, replaces the first document in place, and checks that
  the other document remains unchanged.
- `live_photo_plan(scope, run_id, seconds, photo, video, replacement_photo,
  replacement_video)` sends and replaces a native Live Photo. Supply two
  distinct valid JPEG/H.264 MP4 pairs as bytes. Check both native component
  identities and download each selected component independently; Telegram
  may transform media, so nonempty and distinct readback is not a claim of
  exact uploaded-byte equality.
- `round_video_plan(scope, run_id, seconds, video)` sends a captionless
  native video note correlated to a fresh authored reply anchor, then checks
  its independently observed media type and download. Supply a valid square
  MP4 as bytes.

For example, in the qualification checkout:

```python
from media_plan import album_plan

plan = album_plan({"network": "test", "account": "test-lab",
                   "target": "polling-lab-child"}, "fresh-album-id", 25)
```

If needed, generate synthetic square media locally with FFmpeg (not a
runtime dependency):

```sh
for color in red blue; do
  ffmpeg -f lavfi -i "color=c=$color:s=240x240:r=10:d=1" \
    -an -c:v libx264 -preset ultrafast -pix_fmt yuv420p \
    -movflags +faststart "$color.mp4"
  ffmpeg -f lavfi -i "color=c=$color:s=240x240" \
    -frames:v 1 -threads 1 "$color.jpg"
done
```

Use a fresh run ID and isolated fixture chat with no competing producers
for each journey. Preserve the exact plan in private evidence before
submission, then submit via the authorized hosted `telyx_scenario_run`.
The runner matches incoming private-bot events by verified scope identity,
direction and authored content or native reply anchor, not a `sender_id`
field absent from that projection. Bot API IDs are used for mutation and
independently observed MTProto IDs for recipient downloads and readback.

Teardown deletes only confirmed fixture messages and checks restoration of
the recent history boundary and equality of the visible unacknowledged
queue page. It never advances the native offset. If an effect is uncertain,
inspect the durable operation, native progress and scoped history rather
than retrying or assuming cleanup. Confirm exact terminal replay; compare
received digests with retained source bytes where the provider preserves
them. These checks establish native delivery/readback in the selected
network, not client playback, rendering, or universal transformation
behavior. No new credential, feature setting, runner or product dependency
is required.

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
submission, uses the same private API and scenario contract with an
explicit summary result_view, and reports per-run status and elapsed time
plus aggregate counts, safe transport/error details
and the actual failed step identity when available (inspect the original run for full
assertion evidence). Cancelled runs retain their terminal status; skipped steps
and matched negative-test expectations are not failures. An unmet expected
error is identified even when the underlying action succeeded. Use the
qualification checkout matching the tested runtime's scenario contract.
The driver neither invents new run IDs nor retries an uncertain effect. Each input plan is independently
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


## Native transient interaction qualification

Use the existing dedicated enrolled user and bot/group fixtures only.
The provider's [ephemeral reply rules](https://core.telegram.org/bots/api#ephemeral-messages-and-commands)
allow a timely response to a fresh callback without elevating a normal
group member to administrator. The existing group, actor membership and
recipient must be verified first. The deterministic `transient_plan.ephemeral_plan`
uses a private synthetic challenge, exact group and bot checkpoints,
a confirmed ordinary trigger, concurrent native click/capture/reply/answer,
then exact independent ephemeral new/edit/delete events with text digests.
Delete only the confirmed fixture message and ephemeral identity in
teardown; the native ordinary history snapshot must be restored.
The plan never acknowledges the bot's queue. Preserve and compare the
observed initial keys with the final native page, not indefinite provider
retention. If an effect is uncertain, reconcile its original operation
and native identities rather than retrying with another ID. The plan
does not click a button on an ephemeral message itself.

`transient_plan.draft_plan` uses an already authorized isolated private
bot chat with no competing message producers. It sends two updates to
one caller-selected draft ID and verifies the distinct authored text
digests (or SDK-encoded simple rich paragraph block digests), same
observed native draft identity and exact stop flags in the existing
typing stream. The final plain or rich ordinary send has separate
native message and history evidence; the draft did not change ordinary
history. Cleanup restores the original history. These tests do not
simulate a graphical client, stop-button click, preview animation or
expiry timer. Provider draft events and retained receipts do not prove
what a particular client rendered.

Generate each plan with a fresh caller-owned run ID, save the exact plan
privately before one hosted submission and inspect the terminal response,
exact terminal replay, native history and cleanup. The plan builders
do not connect to Telegram, alter grants, or run effects. For example,
after verifying the selected Test fixture scopes, call
`ephemeral_plan(bot_scope, group_scope, run_id, 20)` or
`draft_plan(private_scope, run_id, 20, rich=True)`. Each observation
requires the existing runtime's relevant native projection.

## Invoice and payment qualification

Use Telegram's documented [Stars test environment](https://core.telegram.org/bots/payments-stars#testing-payments),
with independently verified Test Network user and dedicated bot identities.
Check the actual account entitlement, sandbox balance, active webhook and
queue ownership before attempting a checkout. Never buy Premium, Stars or
other products with real money merely to satisfy a test. If sandbox funding
is unavailable, retain the confirmed invoice and form evidence and report
checkout/payment as unqualified rather than claiming successful payment.

1. Send a uniquely correlated synthetic XTR invoice with
   `bot_actor_stars_invoice_send`; retain its native acknowledgement and
   verify the separately observed recipient message with `invoice_form_read`.
   The Bot API and user-session message IDs need not match.
2. Compare the native merchant, title, description, price, currency and
   form availability. Record the actual provider test flag; the verified
   account/bot Test Network binding is the separate environment evidence.
3. For an explicitly authorized funded sandbox checkout, prepare update
   capture and the exact checkout decision before the buyer submits the
   test payment. Check the order, sender, amount and currency against the
   captured query within Telegram's deadline. Capture and correlate the
   native successful-payment update separately. Never accept a mismatched
   order or mistake a checkout acknowledgement for payment.
4. Verify cleanup only for the known fixture invoice messages. Preserve
   pending unrelated updates, exact operation/charge identity digests and
   sanitized evidence. Synthetic tests for rejection, uncertain effects,
   authority and replay are separate from real-provider qualification.
