"""Exercise the installed shared core against an authorized dedicated Telegram bot."""
import argparse
import asyncio
import json
import hashlib
import os
import secrets
from pathlib import Path
import sys

import httpx2
from mcp.client import Client
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

from probe_bot import BotAPI, ProbeError, read_token, run_probe
from telyx.config import read_private_json, state_directory, private_stat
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


def evidence_file(args):
    return args.state / "qualification-last.json"


def save_evidence(args, evidence):
    path = evidence_file(args)
    if path.exists() or path.is_symlink():
        private_stat(path)
    temporary = path.with_suffix("." + secrets.token_hex(6) + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(evidence, stream)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


async def actual_journey(args, stdio_client, http_client):
    sc = scope(args)
    ident = await tool(stdio_client, "identity", sc)
    require(ident.get("ok"), "actual_user_identity")
    bot_meta = read_private_json(args.bot_meta)
    api = BotAPI(read_token(str(args.token_file)), args.network)
    bot = await asyncio.to_thread(api.call, "getMe")
    require(bot["id"] == ident["result"]["bot_id"] and bot.get("is_bot")
            and bot["username"].casefold() == bot_meta["username"].casefold(), "cross_protocol_bot_identity")
    challenge = secrets.token_hex(8)
    command = "/telyx " + challenge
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

    try:
        ready = asyncio.create_task(readiness.wait())
        done, _ = await asyncio.wait({ready, worker}, timeout=args.seconds,
                                     return_when=asyncio.FIRST_COMPLETED)
        if worker in done:
            await worker
            raise QualificationError("fixture_ended_before_ready")
        if ready not in done:
            ready.cancel()
            raise QualificationError("fixture_not_ready")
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
    finally:
        if not worker.done():
            try:
                await worker
            except Exception:
                pass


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


async def main(args):
    args.state = state_directory(args.state)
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
                    if args.mode == "journey":
                        require(args.bot_meta is not None and args.token_file is not None, "bot_metadata_required")
                        await actual_journey(args, stdio_client, http_client)
                    else:
                        await recover(args, stdio_client, http_client)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("journey", "recover"))
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--network", required=True, choices=("main", "test"))
    parser.add_argument("--account", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--cli", default="telyx")
    parser.add_argument("--bot-meta", type=Path)
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--seconds", type=float, default=60)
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
