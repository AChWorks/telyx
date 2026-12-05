# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.
"""Managed application lifecycle, enrollment coordination and exact recovery."""
import asyncio
import errno
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from telyx.config import FileLease, TelyxError
from telyx.enrollment import enroll_existing
from telyx.local_api import ResponseMismatch, verify_response
from telyx.operator import Operator
from telyx.operator_credentials import CredentialFiles
from telyx.recovery import Recovery
from telyx.scenario import SCENARIO_ACTIONS
from telyx.surface import PUBLIC_METHODS
from fixture_terminal import scripted
from fixture_core import send
import test_live_account_registration as registration

METHOD = "operator_application_remove"


class ApplicationLifecycleTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = registration.LiveAccountTests.asyncSetUp
    asyncTearDown = registration.LiveAccountTests.asyncTearDown

    def new_application(self):
        self.files=CredentialFiles(self.state)
        return Path(self.files.create_application("unused",17,"synthetic-private"))

    def payload(self,path):
        info=path.parent.stat()
        return {"application":path.parent.name,"device":info.st_dev,"inode":info.st_ino,
                "expected_registry_sha256":hashlib.sha256(
                    (self.state/"config.json").read_bytes()).hexdigest(),
                "expected_recovery":self.files.application_recovery(path.parent.name)["signature"]}

    async def remove(self,payload):
        return await self.core.dispatch(METHOD,payload,trusted_caller="operator")

    async def test_private_live_removal_keeps_other_owners_and_registry(self):
        path=self.new_application()
        p=self.payload(path)
        raw=(self.state/"config.json").read_bytes()
        owners=dict(self.core.sessions)
        leases=dict(self.core.session_leases)
        self.assertNotIn(METHOD,PUBLIC_METHODS)
        self.assertNotIn(METHOD,SCENARIO_ACTIONS)
        denied=await self.core.dispatch(METHOD,p)
        self.assertEqual(denied["error"]["kind"],"operator_required")
        stale=await self.remove({**p,"expected_registry_sha256":"0"*64})
        self.assertEqual(stale["error"]["kind"],"registry_changed")
        wrong=await self.remove({**p,"inode":p["inode"]+1})
        self.assertEqual(wrong["error"]["kind"],"application_changed")
        self.assertTrue(path.exists())
        result=await self.remove(p)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["changed"])
        self.assertFalse(path.parent.exists())
        self.assertFalse((await self.remove(p))["result"]["changed"])
        self.assertEqual((self.state/"config.json").read_bytes(),raw)
        self.assertEqual(self.core.sessions,owners)
        self.assertEqual(self.core.session_leases,leases)
        self.assertTrue((await self.core.dispatch("send",send("after-app-removal")))["ok"])

    async def test_current_registration_cannot_be_removed(self):
        path=self.new_application()
        entry=self.core.registry.config.model_copy(deep=True)
        entry.accounts["alice"].api_file=str(path)
        from telyx.config import registry_bytes
        desired=registry_bytes(entry)
        raw=(self.state/"config.json").read_bytes()
        result=await self.core.dispatch("operator_applications_reassign",{
            "assignments":[{"network":"main","account":"alice","api_file":str(path)}],
            "expected_registry_sha256":hashlib.sha256(raw).hexdigest(),
            "desired_registry_sha256":hashlib.sha256(desired).hexdigest()},trusted_caller="operator")
        self.assertTrue(result["ok"],result)
        result=await self.remove(self.payload(path))
        self.assertEqual(result["error"]["kind"],"application_in_use")
        self.assertTrue(path.exists())

    async def test_active_enrollment_lease_and_new_reference_conflict(self):
        path=self.new_application()
        p=self.payload(path)
        entered,release=asyncio.Event(),asyncio.Event()
        client=AsyncMock()
        client.return_value=SimpleNamespace(test_mode=False)
        client.get_me.return_value=SimpleNamespace(id=101,bot=False)
        async def connect():
            entered.set()
            await release.wait()
        client.connect.side_effect=connect
        client.send_code_request.return_value=SimpleNamespace(phone_code_hash="synthetic")
        terminal=Mock()
        terminal.secret.side_effect=["+15555550123","12345"]
        task=asyncio.create_task(enroll_existing(self.state,str(path),terminal,network="main",
                                                factory=Mock(return_value=client)))
        try:
            await asyncio.wait_for(entered.wait(),5)
            result=await self.remove(p)
            self.assertEqual(result["error"]["kind"],"application_in_use",result)
            self.assertEqual(result["error"]["stage"],"private_enrollment")
            # Multiple enrollment readers can share one immutable credential.
            second=FileLease(path,shared=True)
            second.close()
            self.assertTrue(path.exists())
        finally:
            release.set()
            session,uid=await asyncio.wait_for(task,5)
        self.assertEqual(uid,101)
        [(locator,row)],invalid=Recovery(self.state).records("enrollment")
        self.assertEqual(invalid,0)
        self.assertEqual(row["api_file"],str(path))
        self.assertNotIn("synthetic-private",locator.read_text())
        # A new reference must be shown before an intentional removal.
        result=await self.remove(p)
        self.assertEqual(result["error"]["kind"],"application_recovery_changed")
        self.assertTrue(path.exists())
        result=await self.remove(self.payload(path))
        self.assertTrue(result["ok"],result)
        self.assertFalse(path.exists())
        self.assertTrue(Path(session).exists())
        self.assertTrue(locator.exists())

    async def test_post_unlink_failure_reconciles_without_repeating_credential_unlink(self):
        path=self.new_application()
        p=self.payload(path)
        from telyx.recovery import sync_directory
        def failure(directory):
            if directory==path.parent:
                raise OSError(errno.ENOSPC,"synthetic")
            sync_directory(directory)
        with patch("telyx.operator_credentials.sync_directory",side_effect=failure):
            result=await self.remove(p)
        self.assertEqual(result["outcome"],"local_effect_unknown")
        self.assertTrue(result["error"]["credential_unlinked"])
        self.assertFalse(path.exists())
        self.assertTrue((path.parent/"name").exists())
        self.assertTrue((await self.remove(p))["ok"])
        self.assertFalse(path.parent.exists())

    async def test_operator_recovers_lost_response_and_reports_existing_reference(self):
        path=self.new_application()
        session=self.state/"alice.session"
        locator=Recovery(self.state).remember("enrollment",network="main",
            session=str(session),api_file=str(path))
        loop=asyncio.get_running_loop()
        calls=[]
        def invoke(method,payload):
            result=asyncio.run_coroutine_threadsafe(
                self.core.dispatch(method,payload,trusted_caller="operator"),loop).result(5)
            if method==METHOD:
                calls.append(payload)
                if len(calls)==1:
                    assert result["ok"],result
                    return {"ok":False,"outcome":"local_effect_unknown",
                            "error":{"kind":"core_transport_unavailable"}}
            return result
        def operate():
            from telyx.operator_management import ManagementMenu
            from telyx.terminal import Back
            op,output=scripted("2\n3\n1\n\n0\n")
            operator=Operator(self.state,op,invoke=invoke)
            with patch.object(operator,"snapshot",side_effect=lambda:setattr(operator,"running",True)), \
                 patch.object(operator,"offline_owner",side_effect=AssertionError("unexpected restart")):
                with self.assertRaises(Back):
                    ManagementMenu(operator).applications()
            return output.getvalue()
        out=await asyncio.to_thread(operate)
        self.assertIn("1 retained enrollment reference(s)",out)
        self.assertIn("Unused application removed locally",out)
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[0],calls[1])
        self.assertTrue(locator.exists())
        self.assertTrue(session.exists())
        self.assertFalse(path.exists())

    async def test_unknown_directory_entries_and_symlink_are_retained(self):
        path=self.new_application()
        p=self.payload(path)
        unknown=path.parent/"unexpected"
        unknown.write_text("fixture")
        unknown.chmod(0o600)
        result=await self.remove(p)
        self.assertEqual(result["error"]["kind"],"credential_storage_failed")
        self.assertTrue(path.exists())
        self.assertTrue(unknown.exists())
        unknown.unlink()
        path.unlink()
        outside=self.state/"alice.json"
        path.symlink_to(outside)
        result=await self.remove(p)
        self.assertEqual(result["error"]["kind"],"private_state_permissions")
        self.assertTrue(outside.exists())
        self.assertTrue(path.is_symlink())

    def test_response_correlation(self):
        request={"application":"app-fixture"}
        result={"application":"app-fixture","basis":"local_registry","changed":True}
        verify_response(METHOD,request,200,{"ok":True,"result":result})
        with self.assertRaises(ResponseMismatch):
            verify_response(METHOD,request,200,{"ok":True,"result":{**result,"application":"app-other"}})
