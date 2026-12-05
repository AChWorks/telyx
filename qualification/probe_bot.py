# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""One-shot, operator-authorized Telegram network qualification bot.

Not a Telyx runtime or a simulator. Uses the explicitly selected Main or Test Bot API route.
No authentication of user accounts is performed by this fixture.
"""
import argparse
import getpass
import http.client
import json
import os
import secrets
import stat
import sys
import tempfile
import time
import warnings
from pathlib import Path
from urllib.parse import quote


class ProbeError(Exception):
    def __init__(self, kind, **details):
        self.details = {"kind": kind, **details}
        super().__init__(kind)


class BotAPI:
    def __init__(self, token, network):
        if network not in ("main", "test"):
            raise ProbeError("network_invalid")
        self.network = network
        if not token:
            raise ProbeError("token_missing")
        self._token = token

    def call(self, method, **params):
        # Fixed HTTPS host, explicit network route; no redirects or token-bearing logs.
        conn = http.client.HTTPSConnection(
            "api.telegram.org", timeout=max(20, params.get("timeout", 0) + 10)
        )
        try:
            conn.request(
                "POST",
                "/bot" + quote(self._token, safe=":") + ("/test/" if self.network == "test" else "/") + method,
                body=json.dumps(params).encode(),
                headers={"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            status = response.status
            data = json.loads(response.read())
        except (OSError, http.client.HTTPException, ValueError):
            raise ProbeError("outcome_unknown", method=method) from None
        finally:
            conn.close()
        if not isinstance(data, dict):
            raise ProbeError("outcome_unknown", method=method, http_status=status)
        if 200 <= status < 300 and data.get("ok") is True and "result" in data:
            return data["result"]
        if 400 <= status < 500 and data.get("ok") is False:
            details = {"method": method, "http_status": status}
            code = data.get("error_code")
            if isinstance(code, int):
                details["error_code"] = code
            parameters = data.get("parameters")
            retry = parameters.get("retry_after") if isinstance(parameters, dict) else None
            if isinstance(retry, int):
                details["retry_after"] = retry
            raise ProbeError("provider_rejected", **details)
        raise ProbeError("outcome_unknown", method=method, http_status=status)


def read_token(path):
    if path is None:
        if not sys.stdin.isatty():
            raise ProbeError("operator_terminal_or_private_token_file_required")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                return getpass.getpass("Dedicated bot token: ").strip()
            except getpass.GetPassWarning:
                raise ProbeError("secure_terminal_unavailable") from None
    # The operator provisions this file locally, not through an AI conversation.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid() or meta.st_mode & 0o077:
            raise ProbeError("token_file_must_be_private_and_owned")
        return stream.read().strip()


def emit(event, **details):
    print(json.dumps({"event": event, **details}, sort_keys=True), flush=True)


def mapping(value):
    return value if isinstance(value, dict) else {}


def message_id(value):
    return type(value) is int and value > 0


def matches_message(result, chat_id, text, expected_id=None):
    result = mapping(result)
    identity = result.get("message_id")
    chat = mapping(result.get("chat"))
    return (message_id(identity)
            and (expected_id is None or identity == expected_id)
            and type(chat.get("id")) is int and chat["id"] == chat_id
            and chat.get("type") == "private"
            and result.get("text") == text)


def mutation(api, method, correlation, validate, **params):
    """Report only confirmed results; a malformed response cannot undo a remote effect."""
    try:
        result = api.call(method, **params)
    except ProbeError as error:
        details = {**correlation, **error.details}
        kind = details.pop("kind")
        raise ProbeError(kind, **details) from None
    if not validate(result):
        details = dict(correlation)
        observed = mapping(result).get("message_id")
        if message_id(observed):
            details["observed_message_id"] = observed
        observed_chat = mapping(mapping(result).get("chat")).get("id")
        if type(observed_chat) is int:
            details["observed_chat_id"] = observed_chat
        raise ProbeError("outcome_unknown", method=method,
                         reason="invalid_mutation_result", **details)
    return result


def poll_updates(api, seconds, *, observe_only=False):
    """One exclusive fixture poller; optionally preserve the native queue."""
    deadline = time.monotonic() + seconds
    offset = None
    seen=set()
    while time.monotonic() < deadline:
        params = {"timeout": min(15, max(0, int(deadline - time.monotonic())))}
        if not observe_only:
            params["allowed_updates"]=["message","callback_query"]
            if offset is not None:
                params["offset"] = offset
        fresh=False
        for update in api.call("getUpdates", **params):
            update_id = update["update_id"]
            if observe_only:
                if update_id in seen:
                    continue
                seen.add(update_id)
            else:
                offset = max(offset if offset is not None else 0, update_id + 1)
            fresh=True
            yield update
        if observe_only and not fresh:
            # Pending entries may return immediately. Never advance their
            # offset just to make another fixture visible.
            time.sleep(min(.35,max(0,deadline-time.monotonic())))


def wait_document(api, user_id, caption, filename, size, seconds):
    """Identify a fresh synthetic upload on the bot side, not by user-side IDs."""
    for update in poll_updates(api, seconds):
        message = mapping(update.get("message"))
        sender = mapping(message.get("from"))
        chat = mapping(message.get("chat"))
        if (chat.get("type") != "private" or chat.get("id") != user_id
                or sender.get("id") != user_id or sender.get("is_bot") is not False
                or message.get("caption") != caption):
            continue
        document = mapping(message.get("document"))
        if (not message_id(message.get("message_id"))
                or document.get("file_name") != filename or document.get("file_size") != size
                or not isinstance(document.get("file_id"), str) or not document["file_id"]
                or not isinstance(document.get("file_unique_id"), str) or not document["file_unique_id"]):
            raise ProbeError("fixture_document_mismatch", stage="bot_receive")
        return message
    raise ProbeError("probe_timeout", stage="bot_receive")


def echo_document(api, bot_id, received, caption):
    """Return the exact uploaded provider file in a correlated private reply."""
    chat_id = received["chat"]["id"]
    original_id = received["message_id"]
    document = received["document"]

    def valid(result):
        result = mapping(result)
        chat = mapping(result.get("chat"))
        sender = mapping(result.get("from"))
        reply = mapping(result.get("reply_to_message"))
        actual = mapping(result.get("document"))
        return (message_id(result.get("message_id")) and result["message_id"] != original_id
                and chat.get("type") == "private" and chat.get("id") == chat_id and sender.get("id") == bot_id
                and sender.get("is_bot") is True and result.get("caption") == caption
                and reply.get("message_id") == original_id
                and mapping(reply.get("chat")).get("id") == chat_id
                and all(actual.get(k) == document[k] for k in ("file_unique_id", "file_size", "file_name")))

    return mutation(api, "sendDocument", {"chat_id": chat_id, "command_message_id": original_id},
                    valid, chat_id=chat_id, document=document["file_id"], caption=caption,
                    reply_parameters={"message_id": original_id})


def evidence_destination(path):
    """A one-shot fixture publishes only to a new private evidence file."""
    path = Path(path).expanduser().absolute()
    try:
        info = path.parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or path.exists() or path.is_symlink()):
            raise ProbeError("fixture_evidence_destination_invalid")
    except OSError:
        raise ProbeError("fixture_evidence_destination_invalid") from None
    return path


def publish_evidence(path, challenge, record):
    """Commit a safe, correlated product-side record before provider feedback."""
    path = evidence_destination(path)
    name = None
    try:
        fd, name = tempfile.mkstemp(prefix=".evidence-", dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"version": 1, "records": {challenge: record}}, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        # Atomic, no clobber: this fixture is one-shot, not a shared ledger.
        os.link(name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except (OSError, ValueError):
        raise ProbeError("fixture_evidence_publish_failed") from None
    finally:
        if name is not None:
            os.unlink(name)


def run_probe(api, expected_bot, challenge, seconds, report=emit, *, evidence_file=None,
              observe_only=False,expected_user=None):
    """Perform exactly one correlated command/button/edit journey."""
    if observe_only and (type(expected_user) is not int or expected_user<=0):
        raise ProbeError("fixture_user_required")
    if evidence_file is not None:
        evidence_file = evidence_destination(evidence_file)
    bot = api.call("getMe")
    if not bot.get("is_bot") or bot.get("username", "").casefold() != expected_bot.lstrip("@").casefold():
        raise ProbeError("bot_identity_mismatch")
    if api.call("getWebhookInfo").get("url"):
        raise ProbeError("existing_webhook", bot_id=bot["id"])
    report("ready", network=api.network, bot_id=bot["id"], bot=bot["username"],
           command="/telyx " + challenge)
    journey = None
    callback_data = "telyx:" + challenge + ":ok"
    for update in poll_updates(api,seconds,observe_only=observe_only):
        update_id = update["update_id"]
        message = update.get("message") or {}
        sender = message.get("from") or {}
        chat = message.get("chat") or {}
        if (journey is None and chat.get("type") == "private"
                and sender.get("is_bot") is False
                and isinstance(sender.get("id"), int)
                and isinstance(chat.get("id"), int)
                and (expected_user is None or (sender["id"]==expected_user and chat["id"]==expected_user))
                and message.get("text") == "/telyx " + challenge):
            report("command_observed", update_id=update_id, chat_id=chat["id"],
                   user_id=sender["id"], message_id=message["message_id"])
            correlation = {
                "chat_id": chat["id"], "user_id": sender["id"],
                "command_message_id": message["message_id"], "update_id": update_id,
            }
            reply_text = "telyx:" + challenge + ":ready"
            keyboard = {"inline_keyboard": [[{"text": "Confirm", "callback_data": callback_data}]]}

            def valid_reply(result):
                if not matches_message(result, chat["id"], reply_text):
                    return False
                original = mapping(result.get("reply_to_message"))
                return (type(original.get("message_id")) is int
                        and original["message_id"] == message["message_id"]
                        and mapping(original.get("chat")).get("id") == chat["id"]
                        and result.get("reply_markup") == keyboard)

            reply = mutation(
                api, "sendMessage", correlation, valid_reply,
                chat_id=chat["id"], text=reply_text,
                reply_parameters={"message_id": message["message_id"]},
                reply_markup=keyboard,
            )
            journey = {
                "chat_id": chat["id"], "user_id": sender["id"],
                "command_message_id": message["message_id"], "reply_message_id": reply["message_id"],
            }
            report("reply_confirmed", **journey)
            continue
        callback = update.get("callback_query") or {}
        source = callback.get("message") or {}
        if (journey is not None
                and callback.get("data") == callback_data
                and (callback.get("from") or {}).get("id") == journey["user_id"]
                and (source.get("chat") or {}).get("id") == journey["chat_id"]
                and source.get("message_id") == journey["reply_message_id"]):
            report("callback_observed", update_id=update_id, **journey)
            correlation = {**journey, "update_id": update_id, "callback_query_id": callback["id"]}
            if evidence_file is not None:
                # This is independent application evidence, not a claim about
                # the subsequent Telegram callback acknowledgement or edit.
                publish_evidence(evidence_file, challenge, {
                    "state": "callback_accepted", "callback_count": 1,
                    "command_message_id": journey["command_message_id"],
                    "reply_message_id": journey["reply_message_id"],
                })
            mutation(api, "answerCallbackQuery", correlation,
                     lambda result: result is True, callback_query_id=callback["id"])
            confirmed_text = "telyx:" + challenge + ":confirmed"

            def valid_edit(result):
                return (matches_message(result, journey["chat_id"], confirmed_text,
                                        journey["reply_message_id"])
                        and result.get("reply_markup") in (None, {"inline_keyboard": []}))

            mutation(
                api, "editMessageText", correlation, valid_edit,
                chat_id=journey["chat_id"], message_id=journey["reply_message_id"],
                text=confirmed_text, reply_markup={"inline_keyboard": []},
            )
            report("complete", network=api.network, bot_id=bot["id"], update_id=update_id, **journey)
            return journey
    raise ProbeError("probe_timeout", stage="callback" if journey else "command")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--network", choices=("main", "test"), required=True)
    parser.add_argument("--bot", required=True, help="Expected dedicated test bot username")
    parser.add_argument("--seconds", type=float, default=300, help="Qualification polling window")
    parser.add_argument("--token-file", help="Operator-provisioned owner-only file (omit for local prompt)")
    parser.add_argument("--evidence-file", help="Optional new private backend evidence file")
    parser.add_argument("--observe-only",action="store_true",
        help="Observe without offset advancement or subscription changes; exclusive dedicated fixture only")
    parser.add_argument("--user-id",type=int,help="Exact authorized native user for the fixture")
    args = parser.parse_args()
    if not 0 < args.seconds < float("inf"):
        parser.error("--seconds must be finite and positive")
    try:
        api = BotAPI(read_token(args.token_file), args.network)
        run_probe(api, args.bot, secrets.token_hex(8), args.seconds,
                  evidence_file=args.evidence_file,observe_only=args.observe_only,expected_user=args.user_id)
        return 0
    except ProbeError as error:
        emit("failed", **error.details)
    except (OSError, UnicodeError):
        emit("failed", kind="local_io_error")
    except (KeyError, TypeError, AttributeError):
        emit("failed", kind="unexpected_response")
    except KeyboardInterrupt:
        emit("failed", kind="interrupted", outcome="inspect_before_retry")
    return 1


if __name__ == "__main__":
    sys.exit(main())
