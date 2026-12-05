# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import getpass
import json
import tempfile
import warnings
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from probe_bot import ProbeError, BotAPI, read_token, run_probe, wait_document, echo_document


class FixtureAPI:
    """Only unit-test data; not a Telegram simulator."""
    def __init__(self, updates, *, bot="probe_bot", webhook="", fail=None, results=None, network="test"):
        self.updates = iter(updates)
        self.bot = bot
        self.webhook = webhook
        self.fail = fail
        self.calls = []
        self.network = network
        self.results = results or {}

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == self.fail:
            raise ProbeError("outcome_unknown", method=method)
        if method == "getMe":
            return {"id": 90, "is_bot": True, "username": self.bot}
        if method == "getWebhookInfo":
            return {"url": self.webhook}
        if method == "getUpdates":
            return next(self.updates)
        if method in self.results:
            return self.results[method]
        if method == "sendMessage":
            return sent_message()
        if method == "editMessageText":
            return edited_message()
        if method == "answerCallbackQuery":
            return True
        raise AssertionError(method)


def command(update_id=1, challenge="abc"):
    return {"update_id": update_id, "message": {
        "message_id": 12, "chat": {"id": 20, "type": "private"},
        "from": {"id": 20, "is_bot": False}, "text": "/telyx " + challenge,
    }}


def callback(update_id, *, chat=20, user=20, msg=50, data="telyx:abc:ok"):
    return {"update_id": update_id, "callback_query": {
        "id": str(update_id), "from": {"id": user}, "data": data,
        "message": {"chat": {"id": chat}, "message_id": msg},
    }}


def sent_message():
    return {"message_id": 50, "date": 1700000000,
            "chat": {"id": 20, "type": "private"},
            "from": {"id": 90, "is_bot": True, "first_name": "Probe", "username": "probe_bot"},
            "text": "telyx:abc:ready", "reply_to_message": command()["message"],
            "reply_markup": {"inline_keyboard": [[{"text": "Confirm", "callback_data": "telyx:abc:ok"}]]}}


def edited_message():
    result = sent_message()
    result["text"] = "telyx:abc:confirmed"
    del result["reply_markup"]
    result["edit_date"] = 1700000001
    return result


def document_update(update_id=1, *, user=20, caption="media", size=4):
    return {"update_id": update_id, "message": {
        "message_id": 12, "chat": {"id": user, "type": "private"},
        "from": {"id": user, "is_bot": False}, "caption": caption,
        "document": {"file_name": "fixture.bin", "file_size": size,
                     "file_id": "synthetic-file-id", "file_unique_id": "synthetic-unique-id"},
    }}


class ProbeTests(unittest.TestCase):
    def test_media_poll_and_echo_use_exact_bot_side_correlation(self):
        incoming = document_update(3)["message"]
        echo = {**incoming, "message_id": 50, "caption": "echo",
                "from": {"id": 90, "is_bot": True}, "reply_to_message": incoming}
        api = FixtureAPI([[document_update(user=21), document_update(2, caption="old")],
                          [document_update(3)]], results={"sendDocument": echo})
        received = wait_document(api, 20, "media", "fixture.bin", 4, 10)
        self.assertEqual(received, incoming)
        self.assertEqual(echo_document(api, 90, received, "echo"), echo)
        self.assertEqual(api.calls[-1], ("sendDocument", {"chat_id": 20, "document": "synthetic-file-id",
            "caption": "echo", "reply_parameters": {"message_id": 12}}))
        self.assertEqual(api.calls[1][1]["offset"], 3)

    def test_media_wrong_document_cannot_advance_to_echo(self):
        api = FixtureAPI([[document_update(size=3)]])
        with self.assertRaisesRegex(ProbeError, "fixture_document_mismatch"):
            wait_document(api, 20, "media", "fixture.bin", 4, 10)
        self.assertEqual([method for method, _ in api.calls], ["getUpdates"])

    def test_media_echo_uncertain_or_wrong_file_is_not_retried(self):
        incoming = document_update()["message"]
        echo = {**incoming, "message_id": 50, "caption": "echo",
                "from": {"id": 90, "is_bot": True}, "reply_to_message": incoming}
        for result in (None, {**echo, "message_id": incoming["message_id"]},
                       {**echo, "caption": "wrong"}, {**echo, "reply_to_message": None},
                       {**echo, "document": {**incoming["document"], "file_unique_id": "different"}}):
            api = FixtureAPI([], results={"sendDocument": result})
            with self.assertRaisesRegex(ProbeError, "outcome_unknown"):
                echo_document(api, 90, incoming, "echo")
            self.assertEqual([method for method, _ in api.calls], ["sendDocument"])
        api = FixtureAPI([], fail="sendDocument")
        with self.assertRaisesRegex(ProbeError, "outcome_unknown"):
            echo_document(api, 90, incoming, "echo")
        self.assertEqual([method for method, _ in api.calls], ["sendDocument"])

    def test_exact_identity_and_correlation(self):
        api = FixtureAPI([[command(challenge="stale"), command(2)], [
            callback(3, chat=21), callback(4, user=22), callback(5, msg=51),
            callback(6, data="old"), callback(7),
        ]])
        events = []
        result = run_probe(api, "@probe_bot", "abc", 10,
                           lambda event, **details: events.append((event, details)))
        self.assertEqual(result["reply_message_id"], 50)
        self.assertEqual(result["command_message_id"], 12)
        self.assertEqual([event for event, _ in events], [
            "ready", "command_observed", "reply_confirmed", "callback_observed", "complete",
        ])
        sends = [params for method, params in api.calls if method == "sendMessage"]
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0]["reply_parameters"], {"message_id": 12})
        self.assertEqual([p["callback_query_id"] for m, p in api.calls if m == "answerCallbackQuery"], ["7"])
        edits = [p for m, p in api.calls if m == "editMessageText"]
        self.assertEqual(edits, [{"chat_id": 20, "message_id": 50, "text": "telyx:abc:confirmed",
                                  "reply_markup": {"inline_keyboard": []}}])
        polls = [p for m, p in api.calls if m == "getUpdates"]
        self.assertNotIn("offset", polls[0])
        self.assertEqual(polls[1]["offset"], 3)

    def test_product_evidence_is_published_before_provider_feedback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "evidence.json"
            api = FixtureAPI([[command()], [callback(3, chat=21), callback(4)]])
            call = api.call
            def verify(method, **params):
                if method in ("answerCallbackQuery", "editMessageText"):
                    self.assertEqual(json.loads(path.read_text()), {
                        "version": 1, "records": {"abc": {
                            "state": "callback_accepted", "callback_count": 1,
                            "command_message_id": 12, "reply_message_id": 50,
                        }},
                    })
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                return call(method, **params)
            api.call = verify
            run_probe(api, "probe_bot", "abc", 10, lambda *a, **kw: None, evidence_file=path)
            original = path.read_bytes()
            unused = FixtureAPI([])
            with self.assertRaisesRegex(ProbeError, "fixture_evidence_destination_invalid"):
                run_probe(unused, "probe_bot", "abc", 10, evidence_file=path)
            self.assertEqual(unused.calls, [])
            self.assertEqual(path.read_bytes(), original)

    def test_nonconsuming_backend_publisher_preserves_native_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"evidence.json"
            original=command(2)
            wrong=command()
            wrong["update_id"]=1
            wrong["message"]["from"]["id"]=21
            wrong["message"]["chat"]["id"]=21
            api=FixtureAPI([[wrong,original],[wrong,original,callback(7)]])
            run_probe(api,"probe_bot","abc",10,lambda *a,**kw:None,
                      evidence_file=path,observe_only=True,expected_user=20)
            self.assertEqual(json.loads(path.read_text())["records"]["abc"]["callback_count"],1)
            self.assertEqual([m for m,_ in api.calls].count("sendMessage"),1)
            self.assertEqual([m for m,_ in api.calls].count("answerCallbackQuery"),1)
            self.assertTrue(all("offset" not in p and "allowed_updates" not in p
                                for m,p in api.calls if m=="getUpdates"))

    def test_backend_commit_is_not_provider_success(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "evidence.json"
            api = FixtureAPI([[command()], [callback(2)]], fail="answerCallbackQuery")
            with self.assertRaisesRegex(ProbeError, "outcome_unknown"):
                run_probe(api, "probe_bot", "abc", 10, lambda *a, **kw: None, evidence_file=path)
            self.assertEqual(json.loads(path.read_text())["records"]["abc"]["state"],
                             "callback_accepted")
            self.assertNotIn("editMessageText", [method for method, _ in api.calls])

    def test_unexpected_bot_never_polls(self):
        api = FixtureAPI([], bot="different_bot")
        with self.assertRaisesRegex(ProbeError, "bot_identity_mismatch"):
            run_probe(api, "probe_bot", "abc", 10)
        self.assertEqual([m for m, _ in api.calls], ["getMe"])

    def test_existing_webhook_not_changed(self):
        api = FixtureAPI([], webhook="https://example.invalid")
        with self.assertRaisesRegex(ProbeError, "existing_webhook"):
            run_probe(api, "probe_bot", "abc", 10)
        self.assertEqual([m for m, _ in api.calls], ["getMe", "getWebhookInfo"])

    def test_uncertain_send_not_retried(self):
        api = FixtureAPI([[command()]], fail="sendMessage")
        with self.assertRaisesRegex(ProbeError, "outcome_unknown"):
            run_probe(api, "probe_bot", "abc", 10, lambda *a, **kw: None)
        self.assertEqual([m for m, _ in api.calls].count("sendMessage"), 1)
        self.assertEqual(api.calls[-1][0], "sendMessage")

    def test_uncertain_edit_does_not_emit_complete(self):
        api = FixtureAPI([[command(), callback(2)]], fail="editMessageText")
        events = []
        with self.assertRaisesRegex(ProbeError, "outcome_unknown"):
            run_probe(api, "probe_bot", "abc", 10, lambda event, **kw: events.append(event))
        self.assertNotIn("complete", events)
        self.assertEqual([m for m, _ in api.calls].count("editMessageText"), 1)

    def test_invalid_send_results_cannot_confirm_or_retry(self):
        good = sent_message()
        variants = [
            None, True, [], {"message_id": 50},
            {**good, "message_id": True}, {**good, "message_id": 0},
            {**good, "chat": {"id": 21, "type": "private"}},
            {**good, "text": "wrong"}, {**good, "reply_to_message": None},
            {**good, "reply_to_message": {"message_id": 13, "chat": {"id": 20}}},
            {**good, "reply_to_message": {"message_id": 12, "chat": {"id": 21}}},
            {**good, "reply_markup": {"inline_keyboard": [[{"text": "Confirm", "callback_data": "wrong"}]]}},
        ]
        for result in variants:
            with self.subTest(result=result):
                api = FixtureAPI([[command()]], results={"sendMessage": result})
                events = []
                with self.assertRaises(ProbeError) as cm:
                    run_probe(api, "probe_bot", "abc", 10, lambda event, **kw: events.append(event))
                self.assertEqual(cm.exception.details["kind"], "outcome_unknown")
                self.assertEqual(cm.exception.details["method"], "sendMessage")
                self.assertEqual(cm.exception.details["chat_id"], 20)
                self.assertEqual(cm.exception.details["command_message_id"], 12)
                self.assertEqual(cm.exception.details["update_id"], 1)
                self.assertNotIn("reply_confirmed", events)
                self.assertNotIn("complete", events)
                self.assertEqual([m for m, _ in api.calls].count("sendMessage"), 1)
                self.assertEqual(api.calls[-1][0], "sendMessage")

    def test_invalid_callback_ack_stops_before_edit(self):
        for result in (False, None, 1, "true", {}):
            with self.subTest(result=result):
                api = FixtureAPI([[command(), callback(2)]], results={"answerCallbackQuery": result})
                events = []
                with self.assertRaises(ProbeError) as cm:
                    run_probe(api, "probe_bot", "abc", 10, lambda event, **kw: events.append(event))
                self.assertEqual(cm.exception.details["kind"], "outcome_unknown")
                self.assertEqual(cm.exception.details["method"], "answerCallbackQuery")
                self.assertEqual(cm.exception.details["callback_query_id"], "2")
                self.assertEqual(cm.exception.details["reply_message_id"], 50)
                self.assertNotIn("complete", events)
                self.assertEqual([m for m, _ in api.calls].count("answerCallbackQuery"), 1)
                self.assertNotIn("editMessageText", [m for m, _ in api.calls])

    def test_invalid_edit_results_cannot_complete_or_retry(self):
        good = edited_message()
        for result in (None, True, [], {"message_id": 50},
                       {**good, "message_id": 51},
                       {**good, "chat": {"id": 21, "type": "private"}},
                       {**good, "text": "wrong"},
                       {**good, "reply_markup": sent_message()["reply_markup"]}):
            with self.subTest(result=result):
                api = FixtureAPI([[command(), callback(2)]], results={"editMessageText": result})
                events = []
                with self.assertRaises(ProbeError) as cm:
                    run_probe(api, "probe_bot", "abc", 10, lambda event, **kw: events.append(event))
                self.assertEqual(cm.exception.details["kind"], "outcome_unknown")
                self.assertEqual(cm.exception.details["method"], "editMessageText")
                self.assertEqual(cm.exception.details["reply_message_id"], 50)
                self.assertEqual(cm.exception.details["chat_id"], 20)
                self.assertNotIn("complete", events)
                self.assertEqual([m for m, _ in api.calls].count("editMessageText"), 1)

    def test_transport_unknown_retains_operation_correlation(self):
        api = FixtureAPI([[command()]], fail="sendMessage")
        with self.assertRaises(ProbeError) as cm:
            run_probe(api, "probe_bot", "abc", 10, lambda *a, **kw: None)
        self.assertEqual(cm.exception.details, {
            "kind": "outcome_unknown", "method": "sendMessage", "chat_id": 20,
            "user_id": 20, "command_message_id": 12, "update_id": 1,
        })

    def test_network_evidence_follows_selected_network(self):
        for network in ("main", "test"):
            api = FixtureAPI([[command(), callback(2)]], network=network)
            events = []
            run_probe(api, "probe_bot", "abc", 10, lambda event, **kw: events.append((event, kw)))
            self.assertEqual([data["network"] for event, data in events if event in ("ready", "complete")],
                             [network, network])

    @patch("probe_bot.http.client.HTTPSConnection")
    def test_main_route_and_invalid_network(self, connect):
        response = MagicMock(status=200)
        response.read.return_value = b'{"ok":true,"result":true}'
        connect.return_value.getresponse.return_value = response
        self.assertIs(BotAPI("1:fixture", "main").call("getMe"), True)
        self.assertEqual(connect.return_value.request.call_args.args, ("POST", "/bot1:fixture/getMe"))
        with self.assertRaisesRegex(ProbeError, "network_invalid"):
            BotAPI("1:fixture", "unknown")
        self.assertEqual(connect.call_count, 1)

    def test_private_token_file_and_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture-token"
            path.write_text("synthetic-fixture")
            path.chmod(0o600)
            self.assertEqual(read_token(path), "synthetic-fixture")
            path.chmod(0o644)
            with self.assertRaisesRegex(ProbeError, "token_file_must_be_private_and_owned"):
                read_token(path)
            link = Path(directory) / "link"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                read_token(link)

    @patch("probe_bot.sys.stdin.isatty", return_value=True)
    @patch("probe_bot.getpass.getpass")
    def test_no_echo_fallback(self, prompt, _tty):
        prompt.side_effect = lambda *a: warnings.warn("no private terminal", getpass.GetPassWarning)
        with self.assertRaisesRegex(ProbeError, "secure_terminal_unavailable"):
            read_token(None)

    @patch("probe_bot.http.client.HTTPSConnection")
    def test_test_route_and_provider_retry_details(self, connect):
        response = MagicMock(status=429)
        response.read.return_value = json.dumps({
            "ok": False, "error_code": 429, "description": "not logged",
            "parameters": {"retry_after": 3},
        }).encode()
        connect.return_value.getresponse.return_value = response
        with self.assertRaises(ProbeError) as cm:
            BotAPI("1:fixture", "test").call("getMe")
        self.assertEqual(cm.exception.details, {"kind": "provider_rejected",
                         "method": "getMe", "http_status": 429, "error_code": 429, "retry_after": 3})
        self.assertEqual(connect.call_args.args, ("api.telegram.org",))
        self.assertEqual(connect.return_value.request.call_args.args, ("POST", "/bot1:fixture/test/getMe"))
        connect.return_value.close.assert_called_once()

    @patch("probe_bot.http.client.HTTPSConnection")
    def test_transport_error_never_exposes_request_details(self, connect):
        connect.return_value.request.side_effect = OSError("secret-like fixture detail")
        with self.assertRaises(ProbeError) as cm:
            BotAPI("1:fixture", "test").call("sendMessage", chat_id=20)
        self.assertEqual(cm.exception.details, {"kind": "outcome_unknown", "method": "sendMessage"})
        connect.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
