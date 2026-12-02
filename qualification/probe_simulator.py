# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Optional, isolated tgfake qualification. Never uses real Telegram or credentials."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import http.client
import json
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qsl, urlsplit

from probe_bot import ProbeError, emit, evidence_destination, publish_evidence, run_probe


TOKEN = "123456:synthetic-test-only"


class SimulatorAPI:
    network = "simulated"

    def __init__(self, port):
        self.port = port

    def request(self, path, payload=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request("GET" if payload is None else "POST", path,
                         body=None if payload is None else json.dumps(payload),
                         headers={"Content-Type": "application/json"})
            reply = conn.getresponse()
            status = reply.status
            data = json.loads(reply.read())
        except (OSError, http.client.HTTPException, ValueError):
            raise ProbeError("outcome_unknown") from None
        finally:
            conn.close()
        return status, data

    def sim(self, path, payload=None):
        status, data = self.request("/sim/" + path, payload)
        if status != 200:
            raise ProbeError("simulator_rejected", http_status=status)
        return data

    def call(self, method, **params):
        status, data = self.request("/bot" + TOKEN + "/" + method, params)
        if status == 200 and data.get("ok") is True:
            return data["result"]
        if 400 <= status < 500 and data.get("ok") is False:
            raise ProbeError("provider_rejected", method=method, http_status=status,
                             retry_after=(data.get("parameters") or {}).get("retry_after"))
        raise ProbeError("outcome_unknown", method=method, http_status=status)

    def messages(self, chat):
        return self.sim("chat/" + str(chat))["messages"]


def require(condition, stage):
    if not condition:
        raise ProbeError("simulator_assertion_failed", stage=stage)


def qualify(api, users, seconds, challenge):
    bot = api.call("getMe")
    ready, replied = threading.Event(), threading.Event()
    journey = {}

    def report(event, **details):
        if event == "ready":
            ready.set()
        if event == "reply_confirmed":
            journey.update(details)
            replied.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run_probe, api, bot["username"], challenge, seconds, report)
        require(ready.wait(seconds), "fixture_ready")
        api.sim("message", {"user_id": 4242, "text": "/telyx " + challenge})
        require(replied.wait(seconds), "fixture_reply")
        api.sim("callback", {"user_id": 4242, "chat_id": 4242,
                             "message_id": journey["reply_message_id"], "label": "Confirm"})
        future.result()
    require(any(m["text"] == "telyx:" + challenge + ":confirmed" and m["edited"]
                for m in api.messages(4242)), "fixture_edit")

    for after_apply in (False, True):
        text = challenge + (":after" if after_apply else ":before")
        fault = {"method": "sendMessage", "chat_id": 4242, "times": 1}
        fault.update({"disconnect": True, "after_apply": True} if after_apply
                     else {"code": 429, "retry_after": 1})
        api.sim("fault", fault)
        try:
            api.call("sendMessage", chat_id=4242, text=text)
        except ProbeError as error:
            require(error.details["kind"] == ("outcome_unknown" if after_apply else "provider_rejected"),
                    "fault_classification")
            if not after_apply:
                require(error.details.get("retry_after") == 1, "fault_retry_after")
        else:
            raise ProbeError("simulator_assertion_failed", stage="fault_not_delivered")
        require(sum(m.get("text") == text for m in api.messages(4242)) == int(after_apply),
                "fault_transcript")

    # Use documented explicit methods, not generic success responses.
    def parallel_user(user_id):
        text = challenge + ":" + str(user_id)
        incoming = api.sim("message", {"user_id": user_id, "text": text})
        result = api.call("sendMessage", chat_id=user_id, text=text + ":reply",
                          reply_parameters={"message_id": incoming["message_id"]})
        messages = api.messages(user_id)
        require(result["chat"]["id"] == user_id and len(messages) == 2
                and messages[0]["text"] == text and messages[1]["text"] == text + ":reply",
                "parallel_user_isolation")

    start = time.monotonic()
    with ThreadPoolExecutor() as pool:
        list(pool.map(parallel_user, range(10000, 10000 + users)))
    elapsed = time.monotonic() - start

    url = "https://example.invalid/mini"
    api.call("setChatMenuButton", menu_button={"type": "web_app", "text": "Open",
                                             "web_app": {"url": url}})
    launched = api.sim("webapp/launch", {"chat_id": 4242, "user_id": 4242,
                                      "start_param": challenge})
    pairs = parse_qsl(launched["init_data"], strict_parsing=True)
    values = dict(pairs)
    require(len(values) == len(pairs), "miniapp_unique_fields")
    signature = values.pop("hash")
    key = hmac.digest(b"WebAppData", TOKEN.encode(), "sha256")
    expected = hmac.new(key, "\n".join(f"{k}={v}" for k, v in sorted(values.items())).encode(),
                        hashlib.sha256).hexdigest()
    require(hmac.compare_digest(signature, expected)
            and json.loads(values["user"])["id"] == 4242
            and values["start_param"] == challenge
            and urlsplit(launched["url"]).hostname == "example.invalid", "miniapp_launch")
    return {"basis": "simulated_bot_api_not_live_telegram",
            "callback_edit": True, "before_apply_rejection": True,
            "after_apply_disconnect": True, "parallel_users": users,
            "parallel_seconds": round(elapsed, 3), "miniapp_synthetic_signature": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True,
                        help="Explicitly selected, trusted local tgfake executable")
    parser.add_argument("--users", type=int, default=8)
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--evidence-file", type=Path)
    parser.add_argument("--challenge", default=None)
    args = parser.parse_args()
    if args.users <= 0 or not 0 < args.seconds < float("inf"):
        parser.error("users and seconds must be positive and finite")
    challenge = args.challenge or secrets.token_hex(8)
    try:
        if args.evidence_file is not None:
            evidence_destination(args.evidence_file)
        with tempfile.TemporaryDirectory(prefix="telyx-simulator-") as directory:
            # No credential/config inheritance from the Telyx runtime.
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            proc = subprocess.Popen([str(args.binary.resolve()), "--addr", f"127.0.0.1:{port}",
                                     "--poll-max", "1s", "--token", TOKEN], cwd=directory,
                                    env={"PATH": "/usr/bin:/bin", "HOME": directory},
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            try:
                api = SimulatorAPI(port)
                deadline = time.monotonic() + args.seconds
                while True:
                    require(proc.poll() is None, "simulator_process_exited")
                    try:
                        api.call("getMe")
                        break
                    except ProbeError:
                        require(time.monotonic() < deadline, "simulator_start")
                        time.sleep(0.1)
                evidence = qualify(api, args.users, args.seconds, challenge)
                if args.evidence_file is not None:
                    publish_evidence(args.evidence_file, challenge, evidence)
                emit("complete", challenge=challenge, **evidence)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        return 0
    except ProbeError as error:
        emit("failed", **error.details)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        emit("failed", kind="simulator_io_or_contract_error")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
