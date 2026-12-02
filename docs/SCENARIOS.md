# Declarative scenario execution (development interface)

Telyx runs ordered steps through the same session owner, operation journal
and event journal as ordinary CLI/API/MCP calls. A scenario is not a second
Telegram client, a simulator, a shell script or an assertion about another
product's backend.

## Definition

Submit a JSON object with a stable, caller-chosen `run_id` and an ordered
`steps` array. Each step has a unique `id`, an `action`, and `args`.
Each Telegram-related step has an explicit `scope` (network, account, target).
The local equality assertion has no scope. Different steps may select
different configured accounts or targets, including different explicit
networks; one network's result is not evidence for another.

Supported actions:

| Action | Arguments and result |
| --- | --- |
| checkpoint | No arguments. Verify the selected identity, establish observation and return the latest local event sequence as `result.cursor`. |
| identity | Same identity verification as the direct core method. |
| history | Optional `limit`, `before_id`, same as the direct core method. |
| send | `text`; core returns the recorded send operation. |
| send_media | `filename`, `content_base64`, optional `caption`, `force_document`; same as the [runtime media method](RUNTIME.md#media-and-deletion-observations). |
| download_media | `message_id`; read the actual attachment and retain metadata, size and SHA-256 (not the attachment bytes). Compare the returned digest/size with an expected value using `assert`. |
| click | `message_id`, `row`, `column`, `callback_key`; core returns the recorded callback operation. |
| wait_event | `after` (exclusive event sequence), nonempty `match` object of exact top-level event fields, finite nonnegative `timeout_seconds`. Returns the first matching recorded event. |
| assert | `actual`, `equals`; strict JSON equality, including type, arrays and objects. |

Arguments may contain references to earlier successful step responses:
`{"$ref":"step-id","path":["result","message_id"]}`.
String path components select object keys; nonnegative integer components
select array positions. A reference resolves to a JSON value, never to
executable code or a second interpreted reference. Scopes and actions are
literal and explicit. The definition is checked before execution, including
literal field validation; values dependent on previous results are validated
when resolved. There is no arbitrary step-count or timeout cap imposed by
the runner; actual storage, SDK and provider limits still apply.

Example (illustrative aliases and expected text; adapt to an authorized bot's
actual behavior and use a new run ID for each new intended test):

```json
{
  "run_id": "example-001",
  "steps": [
    {"id":"before","action":"checkpoint","scope":{"network":"main","account":"tester","target":"demo"}},
    {"id":"send","action":"send","scope":{"network":"main","account":"tester","target":"demo"},"args":{"text":"/start"}},
    {"id":"reply","action":"wait_event","scope":{"network":"main","account":"tester","target":"demo"},
     "args":{"after":{"$ref":"before","path":["result","cursor"]},
             "match":{"kind":"message","outgoing":false,"text":"Ready",
                      "reply_to":{"$ref":"send","path":["result","message_id"]}},
             "timeout_seconds":30}},
    {"id":"click","action":"click","scope":{"network":"main","account":"tester","target":"demo"},
     "args":{"message_id":{"$ref":"reply","path":["result","message_id"]},
             "row":0,"column":0,
             "callback_key":{"$ref":"reply","path":["result","buttons",0,0,"callback_key"]}}},
    {"id":"ack","action":"assert","args":{"actual":{"$ref":"click","path":["result","callback_acknowledged"]},"equals":true}}
  ]
}
```

The actual fixture also waits for and correlates the edited message.
Use a fresh challenge or other meaningful application-specific correlation
where more than one concurrent message could satisfy a generic filter.
Use a wait match such as `{"kind":"delete","message_id":{"$ref":"upload","path":["result","message_id"]}}`
after a media/text send to correlate a real observed deletion. The runner
does not delete the message itself, nor synthesize an event when the
message is absent from history. Media metadata can be referenced and
asserted like other result values.

## Invoke and reconcile

With the same core running, use the existing local API/CLI or either MCP
transport. For CLI, keep the plan in a private file if it contains test data.

```sh
telyx --state /private/telyx call scenario_run < scenario.json
printf '%s\n' '{"run_id":"example-001"}' |
  telyx --state /private/telyx call scenario_status
```

REST: POST `/v1/scenario_run` with the definition and
POST `/v1/scenario_status` with the run ID. MCP tools:
`telyx_scenario_run`, `telyx_scenario_status`. No new socket, credential
or network exposure is required.

Results contain the run ID, status, creation timestamp, ordered started
steps, step timestamps, recorded identity and response. Newly completed steps
also record `completed_at` (UTC) and `attempt_duration_ms` (monotonic
duration of the completing attempt, not the total elapsed time across
interruption and recovery). Earlier records are not rewritten. The recorded
identity is historical evidence, not current live identity verification.
The same scope guards as the underlying core apply to stored results.
CLI exit 0 means the run passed, not merely that a status lookup succeeded.

- `passed`: all steps succeeded. An identical submission returns the
  stored result without any additional step execution.
- `failed`: a step reported an assertion failure, observation timeout,
  invalid dynamic argument, provider failure/unknown effect or another
  structured error. No later steps are executed. A repeated identical
  submission returns the same terminal result.
- `running`: a run with this ID is active. A duplicate submission returns
  its progress rather than starting a second run.
- `interrupted`: the run did not reach a terminal step result. Inspect the
  recorded steps and underlying operation IDs. Explicit submission of the
  exact original plan and run ID resumes at the first unfinished step;
  completed steps are not re-executed. No run is automatically resumed on
  startup.
- `outcome_unknown`: the caller or runner could not obtain a reliable
  run state. Reconcile by run ID before doing anything further.

The immutable plan fingerprint prevents changing the plan under an
existing run ID. Preserve the definition separately; the journal stores
the fingerprint, started steps, outcome evidence and timestamps, not a
second copy of the complete plan. Step snapshots preserve what was
observed for scenario assertions/recovery. The core operation journal is
the authoritative record of Telegram mutations. Each send/send_media/click uses a
stable operation ID derived from run ID and step ID. If a remote result
was recorded but scenario-step persistence failed, resume reconciles the
same operation instead of sending again. File bytes are not duplicated into
the operation or scenario journal; retain the original private definition
and its exact payload for recovery. A completed download step retains only
metadata, size and digest of the actual downloaded representation; terminal
replay uses that evidence without downloading again. Use only appropriate test data.
A pending mutation cannot advance
the scenario until its result is known; unknown outcomes stop execution.

Historical scenario responses, including nested assertion values, use the
same token-shaped text redaction as other results. The original private
journal rows and completed step outcomes are retained, and terminal replay
does not re-evaluate a stored assertion. If recovery would resolve a
credential-bearing value from an earlier step, the unfinished step fails
with `scenario_sensitive_reference` rather than forwarding the secret or
substituting a placeholder as a new operation/assertion input. Non-sensitive
references (including scoped callback keys) continue to work. If an earlier
remote effect was already attempted, its durable operation remains
inspectable; this error is not evidence that no previous effect occurred.

Do not generate another run ID just to repeat an uncertain effect.

A checkpoint and the original wait start time survive interruptions.
Scenario waits reuse the [interactive observation engine](RUNTIME.md#interactive-test-and-diagnostics),
including its timeout diagnostics and monotonic active-wait budget.
A resumed wait retains its original recorded UTC start and deadline.
Observation timeout is not proof that the bot did not act. History is the
separate provider reconciliation path. The runner does not infer missing
events or claim universal exactly-once delivery. On graceful core
shutdown, a waiting scenario is interrupted, not marked as a failed test.

Scenario tables are additive to the existing v1 SQLite journal. Existing
operation/event/identity rows are not rewritten. Keep the private journal
across upgrades and do not restore an older snapshot over newer evidence.
Scenario step evidence can contain message content; protect it like the
core journal, never put secrets or private results into GitHub or general
logs. No automatic data deletion.

## Qualification

The existing private fixture guide and runtime qualification script are
reused. In `qualification/probe_runtime.py`, mode `scenario` exercises the
actual installed runner against the authorized dedicated bot via native
Streamable HTTP MCP, verifies the CLI/local API/stdio MCP results and
checks real provider history. Mode `scenario-recover` compares the stored
run after core restart without new effects. The latest scenario evidence is
kept separately from the earlier single-operation journey. The script
does not enroll accounts or provision/rotate/delete bots.

Live multi-account concurrency, richer media/delete behavior, backend
assertion hooks, final interactive UX and actual remote ChatGPT client
acceptance are separate work; synthetic scope coverage is not live
multi-account/Test Network qualification.
