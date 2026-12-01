import getpass
import json
import tempfile
import warnings
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from probe_bot import ProbeError, TestBotAPI, read_token, run_probe


class FixtureAPI:
    """Only unit-test data; not a Telegram simulator."""
    def __init__(self, updates, *, bot="probe_bot", webhook="", fail=None):
        self.updates = iter(updates)
        self.bot = bot
        self.webhook = webhook
        self.fail = fail
        self.calls = []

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
        if method in ("sendMessage", "editMessageText"):
            return {"message_id": 50}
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


class ProbeTests(unittest.TestCase):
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
            TestBotAPI("1:fixture").call("getMe")
        self.assertEqual(cm.exception.details, {"kind": "provider_rejected",
                         "method": "getMe", "http_status": 429, "error_code": 429, "retry_after": 3})
        self.assertEqual(connect.call_args.args, ("api.telegram.org",))
        self.assertEqual(connect.return_value.request.call_args.args, ("POST", "/bot1:fixture/test/getMe"))
        connect.return_value.close.assert_called_once()

    @patch("probe_bot.http.client.HTTPSConnection")
    def test_transport_error_never_exposes_request_details(self, connect):
        connect.return_value.request.side_effect = OSError("secret-like fixture detail")
        with self.assertRaises(ProbeError) as cm:
            TestBotAPI("1:fixture").call("sendMessage", chat_id=20)
        self.assertEqual(cm.exception.details, {"kind": "outcome_unknown", "method": "sendMessage"})
        connect.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
