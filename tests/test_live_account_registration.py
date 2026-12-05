# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Existing Core owns new session leases without interrupting other accounts."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from telyx.config import FileLease,TelyxError,publish_registry
from telyx.core import Core
from telyx.local_api import api_app,run_private_http,request,verify_response,ResponseMismatch
from telyx.operator import Operator
from telyx.recovery import Recovery
from telyx.surface import PUBLIC_METHODS
from telyx.scenario import SCENARIO_ACTIONS
from fixture_core import config,private_write,FakeSession,send
from fixture_terminal import scripted


class LiveAccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.state=Path(self.temp.name)
        config(self.state)
        self.core=Core(self.state,adapter=FakeSession)

    async def asyncTearDown(self):
        await self.core.close()
        self.temp.cleanup()

    def payload(self,alias="charlie",network="test"):
        path=self.state/(alias+".session")
        path.touch(mode=0o600,exist_ok=True)
        return {"network":network,"account":alias,"api_file":"alice.json",
                "session_file":path.name,"user_id":101,
                "expected_registry_sha256":hashlib.sha256(
                    (self.state/"config.json").read_bytes()).hexdigest()}

    async def add(self,p):
        return await self.core.dispatch("operator_account_add",p,trusted_caller="operator")

    async def test_live_add_during_existing_mutation_and_restart(self):
        prior=dict(self.core.sessions)
        before=self.core.accounts["alice"]
        prior["alice"].release.clear()
        task=asyncio.create_task(self.core.dispatch("send",send("inflight")))
        try:
            await asyncio.wait_for(prior["alice"].entered.wait(),5)
            p=self.payload()
            r=await self.add(p)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"],{"network":"test","account":"charlie",
                "changed":True,"basis":"local_registry","native_identity_verified":False})
            self.assertFalse(task.done())
            self.assertIs(self.core.accounts["alice"],before)
            for alias,session in prior.items():
                self.assertIs(self.core.sessions[alias],session)
                self.assertFalse(session.closed)
            account=self.core.accounts["charlie"]
            self.assertEqual(account.targets,{})
            self.assertIsNone(account.ai_access)
            self.assertEqual(account.user_id,101)
            self.assertEqual(self.core.sessions["charlie"].identity_calls,0)
            self.assertEqual(self.core.status()["accounts"]["charlie"],
                             {"network":"test","targets":[]})
            with self.assertRaisesRegex(TelyxError,"session_owner_active"):
                FileLease(account.session)
            again=await self.add(p)
            self.assertTrue(again["ok"],again)
            self.assertFalse(again["result"]["changed"])
            self.assertEqual(len(self.core.leases),4)
        finally:
            prior["alice"].release.set()
            completed=await asyncio.wait_for(task,5)
        self.assertTrue(completed["ok"],completed)
        self.assertEqual(await self.core.dispatch("send",send("inflight")),completed)
        await self.core.close()
        with FileLeaseContext(self.state/"charlie.session"):
            pass
        self.core=Core(self.state,adapter=FakeSession)
        self.assertIn("charlie",self.core.accounts)
        self.assertEqual(await self.core.dispatch("send",send("inflight")),completed)
        self.assertEqual(self.core.sessions["alice"].sent,[])

    async def test_private_authority_and_stale_registry(self):
        p=self.payload()
        old=(self.state/"config.json").read_bytes()
        for caller in (None,"delegated"):
            r=await self.core.dispatch("operator_account_add",p,trusted_caller=caller)
            self.assertEqual(r["error"]["kind"],"operator_required")
        self.assertNotIn("operator_account_add",PUBLIC_METHODS)
        self.assertNotIn("operator_account_add",SCENARIO_ACTIONS)
        self.assertEqual((self.state/"config.json").read_bytes(),old)
        self.assertEqual((await self.add({**p,"expected_registry_sha256":"0"*64}))["error"]["kind"],"registry_changed")
        changed=await self.add(p)
        self.assertTrue(changed["ok"],changed)
        duplicate=await self.add({**p,"network":"main"})
        self.assertEqual(duplicate["error"]["kind"],"account_alias_exists")
        p2=self.payload("dave")
        r=await self.add({**p2,"expected_registry_sha256":p["expected_registry_sha256"]})
        self.assertEqual(r["error"]["kind"],"registry_changed")
        self.assertNotIn("dave",self.core.accounts)

    async def test_duplicate_inode_busy_and_invalid_private_file(self):
        p=self.payload()
        duplicate={**p,"session_file":"alice.session"}
        self.assertEqual((await self.add(duplicate))["error"]["kind"],"duplicate_session")
        alias=self.state/"hardlink.session"
        os.link(self.state/"alice.session",alias)
        self.assertEqual((await self.add({**p,"session_file":alias.name}))["error"]["kind"],"duplicate_session")
        path=self.state/p["session_file"]
        with FileLeaseContext(path):
            self.assertEqual((await self.add(p))["error"]["kind"],"session_owner_active")
        path.chmod(0o644)
        self.assertEqual((await self.add(p))["error"]["kind"],"private_state_permissions")
        path.chmod(0o600)
        self.assertTrue((await self.add(p))["ok"])
        self.assertEqual(len(self.core.leases),4)

    async def test_publication_failure_before_and_after_replace(self):
        p=self.payload()
        prior=self.core.sessions["alice"]
        with patch("telyx.registry.publish_registry",side_effect=OSError("before replace")):
            r=await self.add(p)
        self.assertEqual(r["outcome"],"local_effect_unknown")
        self.assertNotIn("charlie",self.core.accounts)
        self.assertNotIn("charlie",json.loads((self.state/"config.json").read_text())["accounts"])
        with FileLeaseContext(self.state/p["session_file"]):
            pass
        def after_replace(state,candidate):
            publish_registry(state,candidate)
            raise OSError("directory sync unconfirmed")
        with patch("telyx.registry.publish_registry",side_effect=after_replace):
            r=await self.add(p)
        self.assertEqual(r["outcome"],"local_effect_unknown")
        self.assertNotIn("directory sync unconfirmed",str(r))
        self.assertIn("charlie",self.core.accounts)
        self.assertIs(self.core.sessions["alice"],prior)
        new=self.core.sessions["charlie"]
        self.assertEqual(len(self.core.leases),4)
        with FileLeaseContext(self.state/"other-private.session",create=True):
            pass
        with self.assertRaisesRegex(TelyxError,"session_owner_active"):
            FileLease(self.state/p["session_file"])
        r=await self.add(p)
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["changed"])
        self.assertIs(self.core.sessions["charlie"],new)

    async def test_adapter_construction_failure_does_not_publish(self):
        p=self.payload()
        old=self.core.adapter
        def fail(*args):
            raise RuntimeError("adapter construction failed")
        self.core.adapter=fail
        r=await self.add(p)
        self.assertFalse(r["ok"],r)
        self.assertNotIn("charlie",self.core.accounts)
        with FileLeaseContext(self.state/p["session_file"]):
            pass
        self.core.adapter=old
        self.assertTrue((await self.add(p))["ok"])

    async def test_replaced_session_not_confirmed_on_replay(self):
        p=self.payload()
        self.assertTrue((await self.add(p))["ok"])
        path=self.state/p["session_file"]
        new=self.state/"replacement"
        new.touch(mode=0o600)
        os.replace(new,path)
        r=await self.add(p)
        self.assertEqual(r["error"]["kind"],"identity_configuration_changed")

    async def test_real_private_http_operator_adoption_and_recovery_locator(self):
        p=self.payload()
        prior=self.core.sessions["alice"]
        session=self.state/p["session_file"]
        locator=Recovery(self.state).remember("enrollment",network="test",session=str(session))
        task=asyncio.create_task(run_private_http(api_app(self.core),self.state/"api.sock",
            lifespan="off",on_shutdown=self.core.begin_shutdown,
            additional=((api_app(self.core,operator=True),self.state/"operator.sock","off"),)))
        try:
            async with asyncio.timeout(5):
                while not (await request(self.state,"status"))["ok"]:
                    await asyncio.sleep(.02)
            r=await request(self.state,"operator_account_add",p)
            self.assertEqual(r["error"]["kind"],"operator_required")
            # The existing terminal action now uses the same live Core;
            # it does not invoke offline_owner or stop a running service.
            def register():
                op=Operator(self.state,scripted("")[0])
                with patch.object(op,"offline_owner",side_effect=AssertionError("unexpected restart")):
                    op.add_account("charlie","test","alice.json",str(session))
                return op.running
            self.assertTrue(await asyncio.to_thread(register))
            self.assertTrue(locator.exists())  # adoption alone is not verification
            self.assertIs(self.core.sessions["alice"],prior)
            status=await request(self.state,"status")
            self.assertIn("charlie",status["accounts"])
            self.assertIsNone(self.core.accounts["charlie"].user_id)
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)

    async def test_operator_reconciles_only_exact_saved_entry_after_lost_response(self):
        p=self.payload()
        session=self.state/p["session_file"]
        locator=Recovery(self.state).remember("enrollment",network="test",session=str(session))
        calls=[]
        loop=asyncio.get_running_loop()
        def invoke(method,payload):
            if method=="operator_account_add":
                calls.append(dict(payload))
                response=asyncio.run_coroutine_threadsafe(self.add(payload),loop).result(5)
                if len(calls)==1:
                    self.assertTrue(response["ok"],response)
                    return {"ok":False,"outcome":"local_effect_unknown",
                            "error":{"kind":"core_transport_unavailable"}}
                return response
            return asyncio.run_coroutine_threadsafe(self.core.dispatch(method,payload),loop).result(5)
        def register():
            op=Operator(self.state,scripted("")[0],invoke=invoke)
            # A real operator normally sees the running socket.
            with patch.object(op,"snapshot",side_effect=lambda:setattr(op,"running",True)):
                op.add_account("charlie","test","alice.json",str(session),101)
        await asyncio.to_thread(register)
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[0],calls[1])
        self.assertEqual(len(self.core.leases),4)
        self.assertFalse(locator.exists())
        self.assertEqual(self.core.accounts["charlie"].user_id,101)

    async def test_operator_does_not_repeat_uncommitted_or_conflicting_response(self):
        p=self.payload()
        session=self.state/p["session_file"]
        locator=Recovery(self.state).remember("enrollment",network="test",session=str(session))
        calls=[]
        def invoke(method,payload):
            self.assertEqual(method,"operator_account_add")
            calls.append(dict(payload))
            return {"ok":False,"outcome":"local_effect_unknown",
                    "error":{"kind":"core_transport_unavailable"}}
        def register():
            op=Operator(self.state,scripted("")[0],invoke=invoke)
            with patch.object(op,"snapshot",side_effect=lambda:setattr(op,"running",True)):
                with self.assertRaisesRegex(TelyxError,"core_transport_unavailable"):
                    op.add_account("charlie","test","alice.json",str(session),101)
        await asyncio.to_thread(register)
        self.assertEqual(len(calls),1)
        self.assertTrue(locator.exists())
        self.assertTrue(session.exists())
        self.assertNotIn("charlie",self.core.accounts)
        self.assertEqual(len(self.core.leases),3)

    def test_response_correlation(self):
        p=self.payload()
        good={"ok":True,"result":{"network":p["network"],"account":p["account"],
             "changed":True,"native_identity_verified":False,"basis":"local_registry"}}
        verify_response("operator_account_add",p,200,good)
        for key,bad in (("account","other"),("network","main"),("changed",1),
                        ("native_identity_verified",True),("basis","remote")):
            with self.assertRaises(ResponseMismatch):
                verify_response("operator_account_add",p,200,{"ok":True,"result":{**good["result"],key:bad}})


class FileLeaseContext:
    def __init__(self,path,*,create=False):
        self.lease=FileLease(path,create=create)
    def __enter__(self):
        return self.lease
    def __exit__(self,*args):
        self.lease.close()
