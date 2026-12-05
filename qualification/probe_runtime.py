# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exercise the installed shared core against an authorized dedicated Telegram bot."""
import argparse
import asyncio
import base64
import json
import hashlib
import os
import secrets
from pathlib import Path
import sys
import time
from contextlib import asynccontextmanager

import httpx2
from mcp.client import Client
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

from probe_bot import BotAPI, ProbeError, read_token, run_probe, wait_document, echo_document, mutation
from telyx.config import read_private_json, state_directory, private_stat
from telyx.bot_api import sync_directory
from telyx.local_api import request


class QualificationError(Exception):
    pass


def require(condition, stage):
    if not condition:
        raise QualificationError(stage)


def scope(args):
    return {"network": args.network, "account": args.account, "target": args.target}


async def cli_call(args, method, payload=None):
    command = [args.cli, "--state", str(args.state)]
    command += ["status"] if method == "status" else ["call", method]
    process = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    stdout, _ = await process.communicate(json.dumps(payload or {}).encode())
    try:
        value = json.loads(stdout)
    except (ValueError, UnicodeError):
        raise QualificationError("cli_invalid_result") from None
    require(process.returncode == (0 if value.get("ok") else 1), "cli_exit_status")
    return value


async def tool(client, name, args=None):
    response = await client.call_tool("telyx_" + name, args or {})
    require(not response.is_error and isinstance(response.structured_content, dict), "mcp_result")
    return response.structured_content


def stdio(args):
    return Client(StdioServerParameters(command=args.cli,
                    args=["--state", str(args.state), "mcp", "--transport", "stdio"]))


def evidence_file(args, name="qualification-last.json"):
    return args.state / name


def save_evidence(args, evidence, name="qualification-last.json", *, exclusive=False,
                  conflict_stage="media_evidence_exists_reconcile_first"):
    path = evidence_file(args, name)
    if path.exists() or path.is_symlink():
        private_stat(path)
    temporary = path.with_suffix("." + secrets.token_hex(6) + ".tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(evidence, stream)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            try:
                os.link(temporary, path)
            except FileExistsError:
                raise QualificationError(conflict_stage) from None
        else:
            os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        if temporary.exists():
            temporary.unlink()


@asynccontextmanager
async def fixture(args, stdio_client, challenge):
    sc = scope(args)
    ident = await tool(stdio_client, "identity", sc)
    require(ident.get("ok"), "actual_user_identity")
    bot_meta = read_private_json(args.bot_meta)
    api = BotAPI(read_token(str(args.token_file)), args.network)
    bot = await asyncio.to_thread(api.call, "getMe")
    require(bot["id"] == ident["result"]["bot_id"] and bot.get("is_bot")
            and bot["username"].casefold() == bot_meta["username"].casefold(), "cross_protocol_bot_identity")
    readiness = asyncio.Event()
    loop = asyncio.get_running_loop()
    observed = []

    def report(event, **details):
        observed.append((event, details))
        print("BOT", event, flush=True)
        if event == "ready":
            loop.call_soon_threadsafe(readiness.set)

    worker = asyncio.create_task(asyncio.to_thread(run_probe, api, bot_meta["username"],
                                                   challenge, args.seconds, report))
    ready = asyncio.create_task(readiness.wait())
    try:
        done, _ = await asyncio.wait({ready, worker}, timeout=args.seconds,
                                     return_when=asyncio.FIRST_COMPLETED)
        if worker in done:
            await worker
            raise QualificationError("fixture_ended_before_ready")
        if ready not in done:
            ready.cancel()
            raise QualificationError("fixture_not_ready")
        yield ident, worker, observed
    finally:
        ready.cancel()
        await asyncio.gather(ready, worker, return_exceptions=True)


async def actual_journey(args, stdio_client, http_client):
    sc = scope(args)
    challenge = secrets.token_hex(8)
    command = "/telyx " + challenge
    cursor = 0

    async def observe(kind, text):
        nonlocal cursor
        async with asyncio.timeout(args.seconds):
            while True:
                value = await request(args.state, "events", {**sc, "after": cursor})
                require(value.get("ok"), "event_journal_read")
                for event in value["result"]:
                    cursor = event["seq"]
                    if event["kind"] == kind and event["text"] == text and not event["outgoing"]:
                        return event
                await asyncio.sleep(0.1)

    async with fixture(args, stdio_client, challenge) as (ident, worker, observed):
        send_args = {**sc, "operation_id": secrets.token_hex(16), "text": command}
        sent = await cli_call(args, "send", send_args)
        require(sent.get("ok") and sent.get("outcome") == "confirmed", "actual_cli_send")
        recorded_identity = {**sc, **ident["result"]}
        require(sent.get("identity") == recorded_identity
                and sent.get("identity_basis") == "historical"
                and sent.get("submitted_at")
                and sent.get("intent") == {"action": "send", "text_sha256":
                    hashlib.sha256(command.encode()).hexdigest()}, "actual_send_intent")
        # A confirmed operation must return its durable result, not another Telegram send.
        require(await request(args.state, "send", send_args) == sent, "cross_adapter_replay")
        print("CLI SEND AND API REPLAY PASS", flush=True)
        reply = await observe("message", "telyx:" + challenge + ":ready")
        require(reply["reply_to"] == sent["result"]["message_id"]
                and reply["identity"] == recorded_identity, "actual_reply_identity")
        require(len(reply["buttons"]) == 1 and len(reply["buttons"][0]) == 1, "actual_keyboard")
        button = reply["buttons"][0][0]
        require(button["text"] == "Confirm" and button.get("callback_key", "").startswith("v2:"),
                "actual_callback_identity")
        click_args = {**sc, "operation_id": secrets.token_hex(16),
                      "message_id": reply["message_id"], "row": button["row"],
                      "column": button["column"], "callback_key": button["callback_key"]}
        clicked = await tool(http_client, "click", click_args)
        require(clicked.get("ok") and clicked["outcome"] == "confirmed"
                and clicked["result"]["callback_acknowledged"], "actual_http_mcp_callback")
        require(clicked.get("identity") == recorded_identity and clicked.get("submitted_at")
                and clicked.get("identity_basis") == "historical"
                and clicked.get("intent") == {"action": "click", **{
                    key: click_args[key] for key in ("message_id", "row", "column", "callback_key")}},
                "actual_click_intent")
        edited = await observe("edit", "telyx:" + challenge + ":confirmed")
        require(edited["message_id"] == reply["message_id"] and not edited["buttons"]
                and edited["identity"] == recorded_identity, "actual_edit_identity")
        bot_result = await worker
        require(bot_result["user_id"] == ident["result"]["user_id"], "cross_protocol_user_identity")
        require([event for event, _ in observed] == ["ready", "command_observed", "reply_confirmed",
                "callback_observed", "complete"], "bot_event_sequence")
        print("HTTP MCP CALLBACK AND INDEPENDENT EDIT EVENT PASS", flush=True)
        # Separate transport/CLI clients query the same session-owning service.
        cli_result, history, actual_identity = await asyncio.gather(
            cli_call(args, "history", {**sc, "limit": 20}),
            tool(stdio_client, "history", {**sc, "limit": 20}),
            tool(http_client, "identity", sc),
        )
        require(cli_result.get("ok") and history.get("ok") and actual_identity == ident, "concurrent_adapters")
        for value in (cli_result, history):
            messages = value["result"]
            require(sum(m["outgoing"] and m["text"] == command for m in messages) == 1, "no_duplicate_send")
            require(any(m["message_id"] == edited["message_id"] and m["text"] == edited["text"]
                        for m in messages), "observed_edit_matches_history")
        print("CONCURRENT CLI AND MCP READS PASS; NO DUPLICATE SEND", flush=True)
        save_evidence(args, {"scope": sc, "identity": ident, "send": send_args, "sent": sent,
                             "click": click_args, "clicked": clicked, "edited": edited})
        print("INSTALLED LIVE JOURNEY PASS", flush=True)


async def recover(args, stdio_client, http_client):
    saved = read_private_json(evidence_file(args))
    sc = scope(args)
    require(saved["scope"] == sc, "recovery_scope")
    ident = await tool(stdio_client, "identity", sc)
    require(ident == saved["identity"], "recovered_identity")
    for operation, result in (("send", "sent"), ("click", "clicked")):
        # Query before any replay; absent/unknown durable state is not permission to send.
        previous = await tool(http_client, "operation", {**sc, "operation_id": saved[operation]["operation_id"]})
        expected = saved[result]
        # Pre-intent journal records keep their original outcome and payload,
        # but acquire explicit historical identity metadata on migration.
        if "identity_basis" not in expected:
            require(previous.get("identity_basis") == "historical"
                    and previous.get("identity") == {**sc, **ident["result"]},
                    "recovered_legacy_identity")
            require(all(previous.get(key) == value for key, value in expected.items()),
                    "recovered_legacy_result")
        else:
            require(previous == expected, "recovered_operation")
        require(previous.get("outcome") == "confirmed", "recovered_confirmed_operation")
        require(await request(args.state, operation, saved[operation]) == previous, "recovered_replay")
    history = await cli_call(args, "history", {**sc, "limit": 30})
    require(history.get("ok"), "recovered_history")
    messages = history["result"]
    require(sum(m["outgoing"] and m["text"] == saved["send"]["text"] for m in messages) == 1,
            "recovered_no_duplicate")
    require(any(m["message_id"] == saved["edited"]["message_id"]
                and m["text"] == saved["edited"]["text"] for m in messages), "recovered_edit")
    print("REOPENED SESSION, DURABLE OPERATIONS AND HISTORY PASS", flush=True)


def scenario_reference(step, *path):
    return {"$ref": step, "path": list(path)}


def scenario_plan(args, challenge):
    sc = scope(args)
    ref = scenario_reference
    def step(name, action, params=None):
        result = {"id": name, "action": action, "args": params or {}}
        if action != "assert":
            result["scope"] = sc
        return result
    return {"run_id": secrets.token_hex(16), "steps": [
        step("before", "checkpoint"),
        step("send", "send", {"text": "/telyx " + challenge}),
        step("reply", "wait_event", {"after": ref("before", "result", "cursor"),
            "match": {"kind": "message", "text": "telyx:" + challenge + ":ready",
                      "reply_to": ref("send", "result", "message_id"), "outgoing": False},
            "timeout_seconds": args.seconds}),
        step("click", "click", {"message_id": ref("reply", "result", "message_id"),
            "row": 0, "column": 0,
            "callback_key": ref("reply", "result", "buttons", 0, 0, "callback_key")}),
        step("edit", "wait_event", {"after": ref("reply", "result", "seq"),
            "match": {"kind": "edit", "message_id": ref("reply", "result", "message_id"),
                      "text": "telyx:" + challenge + ":confirmed", "buttons": []},
            "timeout_seconds": args.seconds}),
        step("assert", "assert", {"actual": ref("click", "result", "callback_acknowledged"),
                                   "equals": True}),
    ]}


async def verify_scenario(args, stdio_client, http_client, plan, result):
    require(result.get("ok") and result.get("status") == "passed", "scenario_passed")
    steps = {step["id"]: step for step in result["steps"]}
    require(list(steps) == ["before", "send", "reply", "click", "edit", "assert"],
            "scenario_sequence")
    send = steps["send"]["response"]
    click = steps["click"]["response"]
    reply = steps["reply"]["response"]["result"]
    edited = steps["edit"]["response"]["result"]
    require(send["outcome"] == click["outcome"] == "confirmed"
            and reply["reply_to"] == send["result"]["message_id"]
            and reply["message_id"] == edited["message_id"] == click["result"]["message_id"]
            and click["result"]["callback_acknowledged"]
            and not edited["buttons"], "scenario_correlation")
    require(reply["buttons"][0][0]["callback_key"].startswith("v2:"), "scenario_scoped_key")
    for name in ("before", "send", "reply", "click", "edit"):
        require(steps[name]["identity"] == steps["send"]["identity"]
                and steps[name]["identity_basis"] == "historical", "scenario_recorded_scope")
    status = {"run_id": plan["run_id"]}
    cli, http, stdio_replay, api_replay = await asyncio.gather(
        cli_call(args, "scenario_status", status),
        tool(http_client, "scenario_status", status),
        tool(stdio_client, "scenario_run", plan),
        request(args.state, "scenario_run", plan),
    )
    require(all(item == result for item in (cli, http, stdio_replay, api_replay)),
            "scenario_cross_adapter_replay")
    history = await tool(stdio_client, "history", {**scope(args), "limit": 30})
    require(history.get("ok"), "scenario_history")
    messages = history["result"]
    require(sum(m["outgoing"] and m["text"] == send["result"]["text"] for m in messages) == 1,
            "scenario_no_duplicate_send")
    require(any(m["message_id"] == edited["message_id"] and m["text"] == edited["text"]
                for m in messages), "scenario_edit_in_history")
    print("SCENARIO CORRELATION, CLI/API/MCP STATUS AND REPLAY PASS", flush=True)


async def scenario_journey(args, stdio_client, http_client):
    challenge = secrets.token_hex(8)
    plan = scenario_plan(args, challenge)
    # Save the exact submitted definition before dispatch, so even a failed
    # qualification can be reconciled by run ID without repeating effects.
    save_evidence(args, {"scope": scope(args), "plan": plan}, "scenario-last.json")
    async with fixture(args, stdio_client, challenge) as (ident, worker, observed):
        result = await tool(http_client, "scenario_run", plan)
        require(result.get("ok") and result.get("status") == "passed", "scenario_run")
        bot_result = await worker
        require(bot_result["user_id"] == ident["result"]["user_id"], "scenario_actual_user")
        require([event for event, _ in observed] == ["ready", "command_observed", "reply_confirmed",
                "callback_observed", "complete"], "scenario_bot_event_sequence")
        await verify_scenario(args, stdio_client, http_client, plan, result)
        save_evidence(args, {"scope": scope(args), "plan": plan, "result": result}, "scenario-last.json")
        print("INSTALLED REAL SCENARIO JOURNEY PASS", flush=True)


async def scenario_recover(args, stdio_client, http_client):
    saved = read_private_json(evidence_file(args, "scenario-last.json"))
    require(saved["scope"] == scope(args) and "result" in saved, "scenario_saved_evidence")
    current = await tool(http_client, "scenario_status", {"run_id": saved["plan"]["run_id"]})
    require(current == saved["result"], "scenario_restart_result")
    await verify_scenario(args, stdio_client, http_client, saved["plan"], current)
    print("DURABLE SCENARIO RESTART AND EXACT REPLAY PASS", flush=True)


async def coordinated_journey(args):
    """Coordinate two durable plans through the existing delegated local API.

    This is a qualification fixture, not a second scenario runner. Only
    the exact selected dedicated polling bot and its user are involved.
    """
    from telyx.scenario import ScenarioRun

    require(bool(args.run_id), "coordinated_run_id_required")
    sc = scope(args)
    account = {key: sc[key] for key in ("network", "account")}
    suffix = hashlib.sha256(args.run_id.encode()).hexdigest()
    name = "coordinated-" + suffix + ".json"
    challenge = "telyx-coord:" + suffix[:32]
    evidence = {"scope": sc, "run_id": args.run_id, "challenge": challenge,
                "operations": {}, "scenarios": {}}
    def record(stage, **details):
        evidence.update(stage=stage, **details)
        save_evidence(args, evidence, name)

    # A one-shot qualification ID has an exclusive evidence file; the
    # Core remains authoritative for effects and scenario recovery.
    save_evidence(args, {**evidence, "stage": "preflight"}, name, exclusive=True,
                  conflict_stage="coordinated_evidence_exists_reconcile_first")

    async def read(method, fields=None, selected=sc):
        response = await request(args.state, method, {**selected, **(fields or {})})
        require(response.get("ok"), "coordinated_" + method)
        return response["result"]

    async def effect(method, label, fields):
        payload = {**sc, **fields, "operation_id": args.run_id + ":" + label}
        entry = evidence["operations"][label] = {"method": method, "intent": payload}
        record(label + "_intent")
        response = await request(args.state, method, payload)
        entry.update(ok=response.get("ok"), outcome=response.get("outcome"),
                     error_kind=response.get("error", {}).get("kind"))
        result = response.get("result") or {}
        if "message_id" in result:
            entry["message_id"] = result["message_id"]
        record(label + "_result")
        require(response.get("ok") and response.get("outcome") == "confirmed",
                "coordinated_" + label)
        return result

    async def capture(match, label, baseline):
        start = time.monotonic()
        while time.monotonic() - start < args.seconds:
            page = await read("bot_actor_updates_capture", {"wait_seconds": 1})
            matches = [row for row in page["updates"]
                       if row["update_key"] not in baseline and match(row)]
            require(len(matches) <= 1, "coordinated_" + label + "_ambiguous")
            if matches:
                row = matches[0]
                record(label, **{label: {"event_seq": row["event_seq"],
                    "update_key": row["update_key"], "message_id": row["message"]["message_id"],
                    "elapsed_ms": round(1000 * (time.monotonic() - start)),
                    "page_count": len(page["updates"])}})
                return row
            # Unacknowledged older entries may make native long polling
            # return immediately. Observe, do not consume, the queue.
            await asyncio.sleep(min(.35, max(0, args.seconds - (time.monotonic() - start))))
        raise QualificationError("coordinated_" + label + "_not_observed")

    def step(label, action, fields):
        return {"id": label, "action": action, "args": fields,
                **({} if action == "assert" else {"scope": sc})}

    async def scenario(label, steps):
        plan = {"run_id": args.run_id + ":" + label, "steps": steps}
        ScenarioRun.model_validate(plan)
        entry = evidence["scenarios"][label] = {"plan": plan}
        record(label + "_scenario_intent")
        response = await request(args.state, "scenario_run", plan)
        entry.update(status=response.get("status"), ok=response.get("ok"),
                     error_kind=response.get("error", {}).get("kind"),
                     steps=[{"id": item["id"], "ok": item["response"].get("ok"),
                             "outcome": item["response"].get("outcome"),
                             "error_kind": item["response"].get("error", {}).get("kind"),
                             "attempt_ms": item.get("attempt_duration_ms")}
                            for item in response.get("steps", [])])
        record(label + "_scenario_result")
        return response

    try:
        checkpoint = await read("checkpoint")
        user = await read("account_identity", selected=account)
        actor = await read("bot_actor_identity")
        uid, bid = user["user_id"], actor["bot_id"]
        require(checkpoint["user_id"] == uid and checkpoint["bot_id"] == bid,
                "coordinated_actor_identity")
        webhook = (await read("bot_inspect", {"setting": "webhook"}))["settings"]["webhook"]
        require(webhook["configured"] is False, "coordinated_existing_webhook")
        initial = await read("bot_actor_updates_peek")
        baseline = {row["update_key"] for row in initial["updates"]}
        record("ready", identity={"user_id": uid, "bot_id": bid},
               prior_queue_count=len(baseline))
        sent = await effect("send", "send", {"text": challenge + ":request"})
        incoming = await capture(lambda row: row["kind"] == "message"
            and row["message"].get("chat_id") == uid and row["message"].get("sender_id") == uid
            and row["message"].get("text") == challenge + ":request", "incoming", baseline)
        reply = await effect("bot_actor_send", "reply", {"chat_id": uid,
            "reply_to": incoming["message"]["message_id"], "text": challenge + ":ready",
            "inline_keyboard": [[{"text": "Confirm", "callback_data": challenge}]]})
        seen = await read("wait_event", {"after": checkpoint["cursor"],
            "timeout_seconds": args.seconds, "match": {"kind": "message",
            "text": challenge + ":ready", "outgoing": False, "reply_to": sent["message_id"]}})
        umid, bmid = seen["message_id"], reply["message_id"]
        button = seen["buttons"][0][0]
        require(button["text"] == "Confirm" and button.get("callback_key", "").startswith("v2:"),
                "coordinated_button")
        record("reply_observed", user_reply_id=umid, bot_reply_id=bmid, reply_seq=seen["seq"])

        start = time.monotonic()
        user_task = asyncio.create_task(scenario("user", [
            step("click", "click", {"message_id": umid, "row": 0, "column": 0,
                                    "callback_key": button["callback_key"]}),
            step("edit", "wait_event", {"after": seen["seq"], "timeout_seconds": args.seconds,
                "match": {"kind": "edit", "message_id": umid, "text": challenge + ":done", "buttons": []}}),
            step("ack", "assert", {"actual": scenario_reference("click", "result", "callback_acknowledged"),
                                   "equals": True})]))
        try:
            callback = await capture(lambda row: row["kind"] == "callback_query"
                and row.get("sender_id") == uid and row.get("callback_data") == challenge
                and row.get("message", {}).get("chat_id") == uid
                and row["message"].get("message_id") == bmid, "callback", baseline)
            bot = await scenario("bot", [
                step("answer", "bot_actor_answer_callback", {"chat_id": uid, "message_id": bmid,
                    "callback_query_id": callback["callback_query_id"], "update_key": callback["update_key"],
                    "text": "Confirmed"}),
                step("ack", "assert", {"actual": scenario_reference("answer", "result", "callback_answered"),
                                       "equals": True}),
                step("edit", "bot_actor_edit", {"chat_id": uid, "message_id": bmid,
                                               "text": challenge + ":done", "inline_keyboard": []})])
        finally:
            # Never abandon the submitted click when capture/answer fails.
            receiver = await user_task
            record("coordination_drained", elapsed_ms=round(1000 * (time.monotonic() - start)))

        for label, result in (("user", receiver), ("bot", bot)):
            entry = evidence["scenarios"][label]
            require(result.get("ok") and result.get("status") == "passed",
                    "coordinated_" + label + "_not_passed")
            require(await request(args.state, "scenario_run", entry["plan"]) == result,
                    "coordinated_" + label + "_replay")
            entry["replay_confirmed"] = True
        edited = next(item["response"]["result"] for item in receiver["steps"] if item["id"] == "edit")
        require(edited["message_id"] == umid and edited["text"] == challenge + ":done"
                and edited["buttons"] == [], "coordinated_edit")
        record("verified", edit_seq=edited["seq"])
        await effect("bot_actor_delete", "cleanup-reply", {"chat_id": uid, "message_id": bmid})
        await effect("delete_message", "cleanup-send", {"message_id": sent["message_id"], "revoke": True})
        # Query the exact native history boundary for each deleted ID,
        # rather than assuming a fixed recent page contains both messages.
        for message_id in (sent["message_id"], umid):
            history = await read("history", {"before_id": message_id + 1, "limit": 1})
            require(not any(row["message_id"] == message_id for row in history),
                    "coordinated_cleanup_absence")
        final = await read("bot_actor_updates_peek")
        record("complete", queue_count=len(final["updates"]), cleanup_confirmed=True,
               prior_queue_keys_observed=baseline <= {row["update_key"] for row in final["updates"]})
        print("COORDINATED NATIVE SCENARIOS, EXACT REPLAY AND CLEANUP PASS",
              json.dumps({"run_id": args.run_id, "elapsed_ms": evidence["elapsed_ms"],
                          "evidence": name}), flush=True)
        return evidence
    except Exception as exc:
        # Intents and submitted plans remain available; do not retry or
        # perform speculative cleanup following an unsettled effect.
        evidence["failure"] = {"stage": evidence.get("stage", "preflight"),
                               "kind": str(exc) if isinstance(exc, QualificationError)
                               else type(exc).__name__}
        save_evidence(args, evidence, name)
        if isinstance(exc, QualificationError):
            raise
        raise QualificationError("coordinated_unexpected_failure") from None


async def media_journey(args, stdio_client, http_client):
    """One new dedicated document/echo/download/deletion journey."""
    evidence_name = "media-last.json"
    path = evidence_file(args, evidence_name)
    require(not (path.exists() or path.is_symlink()), "media_evidence_exists_reconcile_first")
    require(args.token_file is not None, "bot_token_file_required")
    sc = scope(args)
    checkpoint = await tool(stdio_client, "checkpoint", sc)
    require(checkpoint.get("ok"), "media_checkpoint")
    identity = {**sc, **{k: checkpoint["result"][k] for k in ("user_id", "bot_id")}}
    api = BotAPI(read_token(str(args.token_file)), args.network)
    bot = await asyncio.to_thread(api.call, "getMe")
    require(bot.get("is_bot") is True and bot.get("id") == identity["bot_id"],
            "media_bot_identity")
    webhook = await asyncio.to_thread(api.call, "getWebhookInfo")
    require(not webhook.get("url"), "media_existing_webhook")
    challenge = secrets.token_hex(16)
    content = ("Telyx synthetic file: " + challenge).encode()
    digest = hashlib.sha256(content).hexdigest()
    caption = "telyx-media:" + challenge
    reply_caption = caption + ":echo"
    send = {**sc, "operation_id": secrets.token_hex(16), "filename": "telyx-fixture.bin",
            "content_base64": base64.b64encode(content).decode("ascii"),
            "caption": caption, "force_document": True}
    evidence = {"scope": sc, "identity": identity, "send": send, "checkpoint": checkpoint,
                "reply_caption": reply_caption, "expected_sha256": digest}

    def record(stage, *, exclusive=False, **details):
        evidence.update(stage=stage, **details)
        save_evidence(args, evidence, evidence_name, exclusive=exclusive)
        print("MEDIA", stage, flush=True)

    # Persist every intended effect before dispatch. Recovery never repeats
    # a Bot API echo/deletion solely because its response was lost.
    record("upload_intent", exclusive=True)
    try:
        sent = await cli_call(args, "send_media", send)
        record("upload_result", sent=sent)
        require(sent.get("ok") and sent.get("outcome") == "confirmed"
                and sent.get("identity") == identity
                and sent["intent"]["content_sha256"] == digest
                and sent["result"]["media"]["kind"] == "document"
                and sent["result"]["media"]["size"] == len(content), "media_upload")
        require(await request(args.state, "send_media", send) == sent, "media_upload_replay")

        received = await asyncio.to_thread(wait_document, api, identity["user_id"], caption,
                                           send["filename"], len(content), args.seconds)
        record("echo_intent", bot_received_id=received["message_id"])
        echo = await asyncio.to_thread(echo_document, api, identity["bot_id"], received, reply_caption)
        record("echo_confirmed", bot_echo_id=echo["message_id"])

        # The two Telegram clients have their own message-ID namespaces.
        # Correlate by the fresh caption, reply-to and verified peer, not by
        # equating a Bot API message ID with a user-client message ID.
        reply = await tool(stdio_client, "wait_event", {**sc, "after": checkpoint["result"]["cursor"],
            "match": {"kind": "message", "outgoing": False, "text": reply_caption,
                      "reply_to": sent["result"]["message_id"]}, "timeout_seconds": args.seconds})
        record("echo_observation", reply=reply)
        require(reply.get("ok") and reply["result"]["identity"] == identity
                and reply["result"]["media"]["kind"] == "document", "media_echo_observed")
        message_id = reply["result"]["message_id"]
        downloaded = await tool(http_client, "download_media", {**sc, "message_id": message_id})
        summary = {**downloaded}
        if isinstance(summary.get("result"), dict):
            summary["result"] = {k: v for k, v in summary["result"].items() if k != "content_base64"}
        record("download_result", download=summary)
        require(downloaded.get("ok"), "media_download")
        result = downloaded["result"]
        require(result["message_id"] == message_id and result["content_sha256"] == digest
                and result["content_size"] == len(content)
                and base64.b64decode(result["content_base64"], validate=True) == content,
                "media_exact_bytes")
        record("download_verified")

        plan = {"run_id": secrets.token_hex(16), "steps": [
            {"id": "download", "action": "download_media", "scope": sc,
             "args": {"message_id": message_id}},
            {"id": "digest", "action": "assert", "args": {
                "actual": scenario_reference("download", "result", "content_sha256"), "equals": digest}},
            {"id": "size", "action": "assert", "args": {
                "actual": scenario_reference("download", "result", "content_size"), "equals": len(content)}},
        ]}
        record("digest_intent", plan=plan)
        scenario = await request(args.state, "scenario_run", plan)
        record("digest_result", scenario=scenario)
        require(scenario.get("ok") and scenario.get("status") == "passed"
                and "content_base64" not in scenario["steps"][0]["response"]["result"], "media_digest_assertions")

        # Delete only the fresh, independently confirmed bot-side echo.
        # The original upload and every prior historical test message remain.
        before = await tool(stdio_client, "checkpoint", sc)
        require(before.get("ok") and all(before["result"].get(k) == identity[k]
                for k in ("user_id", "bot_id")), "media_delete_checkpoint")
        record("delete_intent", delete_cursor=before["result"]["cursor"])
        await asyncio.to_thread(mutation, api, "deleteMessage",
            {"chat_id": identity["user_id"], "reply_message_id": echo["message_id"]},
            lambda result: result is True, chat_id=identity["user_id"], message_id=echo["message_id"])
        record("delete_confirmed")
        deletion = await tool(stdio_client, "wait_event", {**sc, "after": before["result"]["cursor"],
            "match": {"kind": "delete", "message_id": message_id}, "timeout_seconds": args.seconds})
        record("delete_observation", deletion=deletion)
        require(deletion.get("ok") and deletion["result"]["identity"] == identity
                and deletion["result"]["correlation_basis"] == "prior_message_identity",
                "media_delete_observed")
        require(await tool(http_client, "scenario_run", plan) == scenario, "media_digest_terminal_replay")
        record("complete")
    except Exception as exc:
        if isinstance(exc, ProbeError):
            evidence["failure"] = exc.details
        elif isinstance(exc, QualificationError):
            evidence["failure"] = {"stage": str(exc)}
        else:
            evidence["failure"] = {"error_type": type(exc).__name__}
        save_evidence(args, evidence, evidence_name)
        raise


async def lifecycle_inspect(args, stdio_client, http_client):
    """Actual read-only verification using the retained dedicated identity."""
    sc = scope(args)
    account = {"network": args.network, "account": args.account}
    user = await cli_call(args, "account_identity", account)
    bot = await cli_call(args, "bot_inspect", sc)
    require(user.get("ok") and bot.get("ok"), "lifecycle_readonly_identity")
    require(set(bot["result"]["settings"]) == {"name", "description", "short_description", "commands"},
            "lifecycle_native_settings")
    identity = await request(args.state, "identity", sc)
    require(identity.get("ok") and identity["result"]["user_id"] == user["result"]["user_id"]
            and identity["result"]["bot_id"] == bot["result"]["bot_id"], "lifecycle_cross_protocol")
    for name, payload, expected in (("account_identity", account, user), ("bot_inspect", sc, bot)):
        require(await request(args.state, name, payload) == expected, "lifecycle_api_parity")
        require(await tool(stdio_client, name, payload) == expected, "lifecycle_stdio_parity")
        require(await tool(http_client, name, payload) == expected, "lifecycle_http_parity")
    expected_tools = {"telyx_account_identity", "telyx_bot_inspect", "telyx_bot_create",
                      "telyx_bot_configure", "telyx_bot_rotate", "telyx_bot_delete"}
    require(expected_tools <= {item.name for item in (await stdio_client.list_tools()).tools},
            "lifecycle_discovery")
    print("ACTUAL ACCOUNT/BOT IDENTITY, FOUR NATIVE SETTINGS, BOTH MCP AND CLI/API PARITY PASS", flush=True)


async def main(args):
    args.state = state_directory(args.state)
    if args.mode == "coordinated":
        await coordinated_journey(args)
        return
    status = await cli_call(args, "status")
    require(status.get("ok") and status["accounts"][args.account]["network"] == args.network
            and args.target in status["accounts"][args.account]["targets"], "installed_cli_status")
    async with stdio(args) as stdio_client:
        stdio_tools = await stdio_client.list_tools()
        require("telyx_history" in {item.name for item in stdio_tools.tools}, "stdio_discovery")
        transport = httpx2.AsyncHTTPTransport(uds=str(args.state / "mcp.sock"), retries=0)
        async with httpx2.AsyncClient(transport=transport, timeout=None, trust_env=False) as http:
            async with streamable_http_client("http://localhost:8765/mcp", http_client=http) as streams:
                async with ClientSession(*streams) as http_client:
                    await http_client.initialize()
                    http_tools = await http_client.list_tools()
                    require({x.name for x in http_tools.tools} == {x.name for x in stdio_tools.tools},
                            "same_mcp_contract")
                    print("INSTALLED CLI AND BOTH MCP TRANSPORTS READY", flush=True)
                    if args.mode in ("journey", "scenario"):
                        require(args.bot_meta is not None and args.token_file is not None, "bot_metadata_required")
                    handlers = {"journey": actual_journey, "recover": recover,
                                "scenario": scenario_journey, "scenario-recover": scenario_recover,
                                "lifecycle-inspect": lifecycle_inspect, "media": media_journey}
                    await handlers[args.mode](args, stdio_client, http_client)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("journey", "recover", "scenario", "scenario-recover", "lifecycle-inspect", "media", "coordinated"))
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--network", required=True, choices=("main", "test"))
    parser.add_argument("--account", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--cli", default="telyx")
    parser.add_argument("--bot-meta", type=Path)
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--run-id", help="Unique caller-owned ID for coordinated qualification")
    args = parser.parse_args()
    if not 0 < args.seconds < float("inf"):
        parser.error("--seconds must be finite and positive")
    try:
        asyncio.run(main(args))
    except QualificationError as exc:
        print("RUNTIME QUALIFICATION STOP:", str(exc), flush=True)
        sys.exit(1)
    except ProbeError as exc:
        print("FIXTURE STOP:", {k: v for k, v in exc.details.items() if k in
              ("kind", "method", "reason", "http_status", "error_code", "retry_after", "stage")}, flush=True)
        sys.exit(1)
    except Exception as exc:
        # Exception text may contain Telegram identities, tokens or message contents.
        print("RUNTIME QUALIFICATION STOP:", type(exc).__name__, flush=True)
        sys.exit(1)
