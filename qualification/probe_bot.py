"""One-shot, operator-authorized Telegram Test Network qualification bot.

Not a Telyx runtime or a simulator. The only live endpoint is the Test Bot API.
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
import time
import warnings
from urllib.parse import quote


class ProbeError(Exception):
    def __init__(self, kind, **details):
        self.details = {"kind": kind, **details}
        super().__init__(kind)


class TestBotAPI:
    def __init__(self, token):
        if not token:
            raise ProbeError("token_missing")
        self._token = token

    def call(self, method, **params):
        # Fixed HTTPS host and /test/ route. No redirects or token-bearing logs.
        conn = http.client.HTTPSConnection(
            "api.telegram.org", timeout=max(20, params.get("timeout", 0) + 10)
        )
        try:
            conn.request(
                "POST",
                "/bot" + quote(self._token, safe=":") + "/test/" + method,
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
            retry = (data.get("parameters") or {}).get("retry_after")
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
                return getpass.getpass("Dedicated Test Bot token: ").strip()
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


def run_probe(api, expected_bot, challenge, seconds, report=emit):
    """Perform exactly one correlated command/button/edit journey."""
    bot = api.call("getMe")
    if not bot.get("is_bot") or bot.get("username", "").casefold() != expected_bot.lstrip("@").casefold():
        raise ProbeError("bot_identity_mismatch")
    if api.call("getWebhookInfo").get("url"):
        raise ProbeError("existing_webhook", bot_id=bot["id"])
    report("ready", network="test", bot_id=bot["id"], bot=bot["username"],
           command="/telyx " + challenge)
    deadline = time.monotonic() + seconds
    offset = None
    journey = None
    callback_data = "telyx:" + challenge + ":ok"
    while time.monotonic() < deadline:
        params = {
            "timeout": min(15, max(0, int(deadline - time.monotonic()))),
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            params["offset"] = offset
        for update in api.call("getUpdates", **params):
            update_id = update["update_id"]
            offset = max(offset if offset is not None else 0, update_id + 1)
            message = update.get("message") or {}
            sender = message.get("from") or {}
            chat = message.get("chat") or {}
            if (journey is None and chat.get("type") == "private"
                    and sender.get("is_bot") is False
                    and isinstance(sender.get("id"), int)
                    and isinstance(chat.get("id"), int)
                    and message.get("text") == "/telyx " + challenge):
                report("command_observed", update_id=update_id, chat_id=chat["id"],
                       user_id=sender["id"], message_id=message["message_id"])
                reply = api.call(
                    "sendMessage", chat_id=chat["id"], text="telyx:" + challenge + ":ready",
                    reply_parameters={"message_id": message["message_id"]},
                    reply_markup={"inline_keyboard": [[{"text": "Confirm", "callback_data": callback_data}]]},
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
                api.call("answerCallbackQuery", callback_query_id=callback["id"])
                edited = api.call(
                    "editMessageText", chat_id=journey["chat_id"],
                    message_id=journey["reply_message_id"], text="telyx:" + challenge + ":confirmed",
                    reply_markup={"inline_keyboard": []},
                )
                if not isinstance(edited, dict) or edited.get("message_id") != journey["reply_message_id"]:
                    raise ProbeError("unexpected_edit_result")
                report("complete", network="test", bot_id=bot["id"], update_id=update_id, **journey)
                return journey
    raise ProbeError("probe_timeout", stage="callback" if journey else "command")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bot", required=True, help="Expected dedicated test bot username")
    parser.add_argument("--seconds", type=float, default=300, help="Qualification polling window")
    parser.add_argument("--token-file", help="Operator-provisioned owner-only file (omit for local prompt)")
    args = parser.parse_args()
    if not 0 < args.seconds < float("inf"):
        parser.error("--seconds must be finite and positive")
    try:
        api = TestBotAPI(read_token(args.token_file))
        run_probe(api, args.bot, secrets.token_hex(8), args.seconds)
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
