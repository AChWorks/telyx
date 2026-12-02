# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Safety and evidence of the installed media fixture; no provider connection."""
import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from probe_runtime import media_journey, save_evidence, QualificationError, read_private_json


class MediaProbeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.args = SimpleNamespace(state=Path(self.temp.name), network="main", account="fixture",
                                    target="bot", token_file=Path("/unused"), seconds=1)

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def run_fixture(self, *, bad_digest=False):
        sc = {"network": "main", "account": "fixture", "target": "bot"}
        identity = {**sc, "user_id": 101, "bot_id": 202}
        saved = {}
        api = Mock()
        api.call.side_effect = lambda method: ({"id": 202, "is_bot": True} if method == "getMe" else {"url": ""})
        received = {"message_id": 12}
        echo = {"message_id": 50}
        async def cli(args, method, payload):
            self.assertEqual(method, "send_media")
            content = base64.b64decode(payload["content_base64"], validate=True)
            saved["content"] = content
            saved["send"] = payload
            saved["digest"] = hashlib.sha256(content).hexdigest()
            saved["sent"] = {"ok": True, "outcome": "confirmed", "identity": identity,
                "intent": {"content_sha256": saved["digest"]},
                "result": {"message_id": 71, "media": {"kind": "document", "size": len(content)}}}
            return saved["sent"]

        async def api_request(state, method, payload):
            if method == "send_media":
                self.assertEqual(payload, saved["send"])
                return saved["sent"]
            self.assertEqual(method, "scenario_run")
            self.assertEqual(payload["steps"][0]["args"], {"message_id": 72})
            self.assertEqual(payload["steps"][1]["args"]["equals"], saved["digest"])
            self.assertEqual(payload["steps"][2]["args"]["equals"], len(saved["content"]))
            saved["scenario"] = {"ok": True, "status": "passed", "steps": [
                {"response": {"result": {"content_sha256": saved["digest"]}}}]}
            return saved["scenario"]

        async def invoke(client, method, payload):
            if method == "checkpoint":
                return {"ok": True, "result": {"cursor": 1, "user_id": 101, "bot_id": 202}}
            if method == "wait_event":
                match = payload["match"]
                if match["kind"] == "message":
                    self.assertEqual(match["reply_to"], 71)
                    self.assertEqual(match["text"], saved["send"]["caption"] + ":echo")
                    return {"ok": True, "result": {"identity": identity, "message_id": 72,
                            "media": {"kind": "document"}}}
                self.assertEqual(match, {"kind": "delete", "message_id": 72})
                return {"ok": True, "result": {"identity": identity,
                        "correlation_basis": "prior_message_identity", "message_id": 72}}
            if method == "download_media":
                self.assertEqual(payload, {**sc, "message_id": 72})
                return {"ok": True, "result": {"message_id": 72,
                    "content_sha256": "wrong" if bad_digest else saved["digest"],
                    "content_size": len(saved["content"]), "content_base64": saved["send"]["content_base64"]}}
            self.assertEqual(method, "scenario_run")
            return saved["scenario"]

        with patch("probe_runtime.BotAPI", return_value=api), patch("probe_runtime.read_token", return_value="fixture"), \
             patch("probe_runtime.cli_call", side_effect=cli), patch("probe_runtime.request", side_effect=api_request), \
             patch("probe_runtime.tool", side_effect=invoke), patch("probe_runtime.wait_document", return_value=received), \
             patch("probe_runtime.echo_document", return_value=echo) as reply, \
             patch("probe_runtime.mutation", return_value=True) as delete:
            if bad_digest:
                with self.assertRaisesRegex(QualificationError, "media_exact_bytes"):
                    await media_journey(self.args, object(), object())
                delete.assert_not_called()
            else:
                await media_journey(self.args, object(), object())
                delete.assert_called_once()
                self.assertEqual(delete.call_args.args[1], "deleteMessage")
                self.assertEqual(delete.call_args.kwargs, {"chat_id": 101, "message_id": 50})
            self.assertEqual(reply.call_count, 1)
            with self.assertRaisesRegex(QualificationError, "media_evidence_exists_reconcile_first"):
                await media_journey(self.args, object(), object())
            self.assertEqual(reply.call_count, 1)
        evidence = read_private_json(self.args.state / "media-last.json")
        self.assertNotIn("content_base64", evidence["download"]["result"])
        return evidence

    async def test_complete_journey_and_one_shot_evidence(self):
        evidence = await self.run_fixture()
        self.assertEqual(evidence["stage"], "complete")
        self.assertEqual(evidence["bot_echo_id"], 50)
        self.assertEqual(evidence["bot_received_id"], 12)

    async def test_hash_mismatch_preserves_evidence_and_never_deletes(self):
        evidence = await self.run_fixture(bad_digest=True)
        self.assertEqual(evidence["stage"], "download_result")
        self.assertEqual(evidence["failure"], {"stage": "media_exact_bytes"})

    async def test_exclusive_evidence_creation_preserves_existing_record(self):
        # Fixture CLI normally installs a private umask before dispatch.
        path = self.args.state / "media-last.json"
        save_evidence(self.args, {"stage": "first"}, path.name, exclusive=True)
        with self.assertRaisesRegex(QualificationError, "media_evidence_exists_reconcile_first"):
            save_evidence(self.args, {"stage": "second"}, path.name, exclusive=True)
        self.assertEqual(read_private_json(path), {"stage": "first"})
