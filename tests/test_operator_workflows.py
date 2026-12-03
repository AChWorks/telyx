# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Guided operator journeys; provider calls are synthetic at the native boundary."""
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from telyx.config import TelyxError
from telyx.operator import Operator
from telyx.operator_content import ContentMenu
from telyx.operator_evidence import EvidenceMenu
from telyx.operator_management import ManagementMenu
from telyx.operator_scenarios import ScenarioFiles, ScenarioMenu
from telyx.operator_values import GuidedValues
from telyx.terminal import Back
from test_core import config, SCOPE
from test_operator import scripted


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        config(self.state)

    def operator(self, inputs="", **kwargs):
        t, output = scripted(inputs)
        return Operator(self.state,t,**kwargs),output

    def test_account_grant_and_wrong_identity_replacement_preserves_registry(self):
        op,_ = self.operator("1\n3\n1\n1\n")
        ManagementMenu(op).account()
        data = json.loads((self.state/"config.json").read_text())
        self.assertIs(data["accounts"]["alice"]["allow_provisioning"],True)
        old = (self.state/"config.json").read_bytes()
        replacement = self.state/"replacement.session"
        replacement.touch(mode=0o600)
        op,_ = self.operator("1\n2\nreplacement.session\n1\n")

        class Native:
            def __init__(self, account, bind, *args):
                self.bind = bind
            async def account_identity(self):
                raise TelyxError("network_mismatch")
            async def close(self):
                pass

        with patch("telyx.operator_management.TelegramAccount",Native):
            with self.assertRaisesRegex(TelyxError,"network_mismatch"):
                ManagementMenu(op).account()
        self.assertEqual((self.state/"config.json").read_bytes(),old)

    def test_register_group_checks_identity_before_publication(self):
        op,_ = self.operator("1\n1\nroom\n-42\n\n1\n")
        class Native:
            def __init__(self, account, bind, *args):
                self.bind = bind
            async def identity(self, target):
                self.bind("user",101)
                self.bind(("target",target),-42)
            async def close(self):
                pass
        with patch("telyx.operator_management.TelegramAccount",Native):
            ManagementMenu(op).add_context()
        account = json.loads((self.state/"config.json").read_text())["accounts"]["alice"]
        self.assertEqual(account["user_id"],101)
        self.assertEqual(account["targets"]["room"],{"kind":"group","peer_id":-42})

    def test_guided_scenario_values_references_and_exact_recovery(self):
        op,_ = self.operator("9\nfixture1\n2\n42\n")
        step = ScenarioMenu(op).step([])
        self.assertEqual(step,{"id":"fixture1","action":"fixture","args":{"value":42}})
        # Guided JSON scalar and prior-step reference (no manual JSON).
        t,_ = scripted("2\n1\n1\nresult\n3\n")
        ref = GuidedValues(t,references=["fixture1"]).value({},"Actual")
        self.assertEqual(ref,{"$ref":"fixture1","path":["result"]})
        plan = {"steps":[step,{"id":"check","action":"assert","args":{"actual":ref,"equals":42}}]}
        files = ScenarioFiles(self.state)
        path = files.save("sample",plan)
        previous = json.loads(path.read_text())
        files.save("changed",plan,path,expected=previous)
        with self.assertRaisesRegex(TelyxError,"scenario_plan_changed"):
            files.save("stale",plan,path,expected=previous)
        payload = {"run_id":"run1",**plan}
        retained = files.retain_run(payload)
        self.assertEqual(files.retain_run(payload),retained)
        with self.assertRaisesRegex(TelyxError,"scenario_identity_conflict"):
            files.retain_run({"run_id":"run1","steps":[step]})
        self.assertEqual(files.original("run1"),payload)
        self.assertEqual(retained.stat().st_mode & 0o777,0o600)

    def test_reply_keyboard_and_contact_payload_are_scoped_native_calls(self):
        op,_ = self.operator("1\n")
        op.scope = SCOPE
        op.perform = Mock()
        ContentMenu(op).buttons([{"message_id":9,"buttons":[[
            {"kind":"ButtonTypeDefault","row":0,"column":0,"text":"Reply","button_key":"key"}]]}])
        op.perform.assert_called_once_with("click",{"message_id":9,"row":0,"column":0,"button_key":"key"})
        op,_ = self.operator("1\n+10000000000\nExample\n3\n1\n")
        op.scope = SCOPE
        op.perform = Mock()
        ContentMenu(op).payload()
        op.perform.assert_called_once_with("send_payload",{"payload":{"kind":"contact",
            "phone_number":"+10000000000","first_name":"Example","last_name":"","vcard":""}})

    def test_verified_artifact_export_and_corrupt_chunk_leave_no_file(self):
        content = b"synthetic bytes"
        ref = {"sha256":hashlib.sha256(content).hexdigest(),"size":len(content)}
        result = {"ok":True,"result":{"artifact":ref,"offset":0,"next_offset":len(content),
                  "eof":True,"content_base64":base64.b64encode(content).decode(),
                  "chunk_sha256":ref["sha256"]}}
        op,_ = self.operator("verified.bin\n\n",invoke=Mock(return_value=result))
        op.scope = SCOPE
        EvidenceMenu(op).export_artifact(ref)
        self.assertEqual((self.state/"exports"/"verified.bin").read_bytes(),content)
        result["result"]["chunk_sha256"] = "0"*64
        op,_ = self.operator("corrupt.bin\n",invoke=Mock(return_value=result))
        op.scope = SCOPE
        with self.assertRaisesRegex(TelyxError,"artifact_integrity_mismatch"):
            EvidenceMenu(op).export_artifact(ref)
        self.assertFalse((self.state/"exports"/"corrupt.bin").exists())
        self.assertFalse(list((self.state/"exports").glob(".export-*")))
