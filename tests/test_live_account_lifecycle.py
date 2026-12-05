# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Local account lifecycle with exact registry CAS and shared Core ownership."""
import asyncio
import hashlib
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

from telyx.config import FileLease, TelyxError, publish_registry, registry_bytes, validate_registry
from telyx.local_api import ResponseMismatch, verify_response
from telyx.operator import Operator
from telyx.scenario import SCENARIO_ACTIONS
from telyx.store import binding_scope, encode
from telyx.surface import PUBLIC_METHODS
from fixture_core import private_write, send, FakeSession
import test_live_account_registration as registration
from test_live_account_registration import FileLeaseContext
from fixture_terminal import scripted


REMOVE = "operator_account_remove"
REASSIGN = "operator_applications_reassign"
REPLACE = "operator_account_replace_session"


# Reuse the existing isolated registry/core fixture without inheriting its
# independent test cases into the test discovery count.
class AccountLifecycleTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = registration.LiveAccountTests.asyncSetUp
    asyncTearDown = registration.LiveAccountTests.asyncTearDown
    payload = registration.LiveAccountTests.payload
    add = registration.LiveAccountTests.add

    def transition(self, method, *, alias="alice", assignments=None):
        raw=(self.state/"config.json").read_bytes()
        candidate=validate_registry(json.loads(raw))
        if method==REMOVE:
            scope={"network":candidate.accounts[alias].network,"account":alias}
            del candidate.accounts[alias]
            candidate.backend_hooks={name:hook for name,hook in candidate.backend_hooks.items()
                                     if hook.account!=alias}
            payload=scope
        else:
            payload={"assignments":[{"network":candidate.accounts[name].network,
                      "account":name,"api_file":path} for name,path in assignments.items()]}
            for name,path in assignments.items():
                candidate.accounts[name].api_file=path
        desired=registry_bytes(candidate)
        return {**payload,"expected_registry_sha256":hashlib.sha256(raw).hexdigest(),
                "desired_registry_sha256":hashlib.sha256(desired).hexdigest()},desired

    async def change(self,method,payload):
        return await self.core.dispatch(method,payload,trusted_caller="operator")

    def replacement(self, name="replacement.session"):
        raw=(self.state/"config.json").read_bytes()
        candidate=validate_registry(json.loads(raw))
        account=candidate.accounts["alice"]
        account.session_file=name
        return {"network":account.network,"account":"alice",
                "session_file":name,"expected_user_id":account.user_id,
                "expected_registry_sha256":hashlib.sha256(raw).hexdigest(),
                "desired_registry_sha256":hashlib.sha256(registry_bytes(candidate)).hexdigest()}

    def replacement_adapter(self, *, actor=101, wrong_network=False, close_failure=False):
        instances=[]
        class Probe(FakeSession):
            async def account_identity(self):
                self.identity_calls += 1
                if wrong_network:
                    self.invalidate("user")
                    raise TelyxError("network_mismatch")
                self.bind("user",actor)
                return {"user_id":actor}
            async def close(self):
                if close_failure and self is instances[0] and not self.closed:
                    raise TelyxError("session_close_failed")
                await super().close()
        def factory(*args):
            adapter=Probe(*args)
            instances.append(adapter)
            return adapter
        self.core.adapter=factory
        return instances

    async def test_replace_session_verified_before_retiring_prior_owner(self):
        original=await self.core.dispatch("send",send("before-replacement"))
        self.assertTrue(original["ok"],original)
        raw=(self.state/"config.json").read_bytes()
        old,bob=self.core.sessions["alice"],self.core.sessions["bob"]
        prior=self.core.journal.binding(binding_scope("main","alice","user"))
        path=self.state/"replacement.session"
        path.touch(mode=0o600)
        p=self.replacement()
        probes=self.replacement_adapter()
        result=await self.change(REPLACE,p)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["native_identity_verified"])
        self.assertEqual(len(probes),2)
        self.assertTrue(probes[0].closed)
        self.assertTrue(old.closed)
        self.assertIs(self.core.sessions["alice"],probes[1])
        self.assertIs(self.core.sessions["bob"],bob)
        self.assertFalse(bob.closed)
        self.assertEqual(self.core.accounts["alice"].session,path)
        self.assertEqual(self.core.accounts["alice"].targets,old.account.targets)
        self.assertEqual(self.core.accounts["alice"].ai_access,old.account.ai_access)
        self.assertEqual(self.core.journal.binding(binding_scope("main","alice","user")),prior)
        with FileLeaseContext(self.state/"alice.session"):
            pass
        with self.assertRaisesRegex(TelyxError,"session_owner_active"):
            FileLease(path)
        self.assertTrue((self.state/"alice.session").exists())
        self.assertNotEqual((self.state/"config.json").read_bytes(),raw)
        replay=await self.change(REPLACE,p)
        self.assertTrue(replay["ok"],replay)
        self.assertFalse(replay["result"]["changed"])
        self.assertFalse(replay["result"]["native_identity_verified"])
        self.assertEqual(len(probes),2)
        await probes[1].account_identity()
        self.assertEqual(await self.core.dispatch("send",send("before-replacement")),original)
        self.assertEqual(probes[1].sent,[])
        with self.assertRaisesRegex(TelyxError,"account_identity_changed"):
            old.invalidate("user")

    async def test_replacement_wrong_actor_network_and_duplicate_preserve_history(self):
        self.assertTrue((await self.core.dispatch("send",send("bound")))["ok"])
        old=self.core.sessions["alice"]
        raw=(self.state/"config.json").read_bytes()
        prior=self.core.journal.binding(binding_scope("main","alice","user"))
        path=self.state/"replacement.session"
        path.touch(mode=0o600)
        p=self.replacement()
        self.assertNotIn(REPLACE,PUBLIC_METHODS)
        self.assertNotIn(REPLACE,SCENARIO_ACTIONS)
        self.assertEqual((await self.core.dispatch(REPLACE,p))["error"]["kind"],"operator_required")
        for actor,wrong_network,kind in ((999,False,"identity_changed"),(101,True,"network_mismatch")):
            probes=self.replacement_adapter(actor=actor,wrong_network=wrong_network)
            result=await self.change(REPLACE,p)
            self.assertEqual(result["error"]["kind"],kind,result)
            self.assertTrue(probes[0].closed)
            self.assertFalse(old.closed)
            self.assertEqual(self.core.journal.binding(binding_scope("main","alice","user")),prior)
            self.assertEqual((self.state/"config.json").read_bytes(),raw)
            with FileLeaseContext(path):
                pass
        duplicate=await self.change(REPLACE,self.replacement("bob.session"))
        self.assertEqual(duplicate["error"]["kind"],"duplicate_session")
        self.assertIs(self.core.sessions["alice"],old)

    async def test_uncertain_probe_disconnect_holds_candidate_lease_until_retry(self):
        path=self.state/"replacement.session"
        path.touch(mode=0o600)
        p=self.replacement()
        probes=self.replacement_adapter(close_failure=True)
        old=self.core.sessions["alice"]
        result=await self.change(REPLACE,p)
        self.assertEqual(result["error"]["kind"],"session_close_failed",result)
        self.assertTrue(result["error"]["replacement_probe_retained"])
        self.assertIs(self.core.sessions["alice"],old)
        self.assertFalse(old.closed)
        with self.assertRaisesRegex(TelyxError,"session_owner_active"):
            FileLease(path)
        self.assertEqual(set(self.core.registry.pending_probes),{"alice"})
        self.assertTrue((await self.core.dispatch("send",send("unrelated",network="test",account="bob")))["ok"])
        with patch.object(probes[0],"close",AsyncMock()):
            self.replacement_adapter()
            result=await self.change(REPLACE,p)
        self.assertTrue(result["ok"],result)
        self.assertFalse(self.core.registry.pending_probes)
        self.assertTrue(old.closed)

    async def test_replacement_publication_failure_and_exact_response_recovery(self):
        (self.state/"replacement.session").touch(mode=0o600)
        p=self.replacement()
        raw=(self.state/"config.json").read_bytes()
        old=self.core.sessions["alice"]
        self.replacement_adapter()
        with patch("telyx.registry.publish_registry",side_effect=OSError("before")):
            result=await self.change(REPLACE,p)
        self.assertEqual(result["outcome"],"local_effect_unknown")
        self.assertIs(self.core.sessions["alice"],old)
        self.assertEqual((self.state/"config.json").read_bytes(),raw)
        with FileLeaseContext(self.state/"replacement.session"):
            pass
        def after_replace(state,candidate):
            publish_registry(state,candidate)
            raise OSError("after")
        probes=self.replacement_adapter()
        with patch("telyx.registry.publish_registry",side_effect=after_replace):
            result=await self.change(REPLACE,p)
        self.assertEqual(result["outcome"],"local_effect_unknown")
        self.assertIs(self.core.sessions["alice"],probes[1])
        replay=await self.change(REPLACE,p)
        self.assertTrue(replay["ok"],replay)
        self.assertFalse(replay["result"]["changed"])
        self.assertEqual(len(probes),2)
        self.assertEqual(self.core.accounts["alice"].user_id,101)

    async def test_same_physical_session_uses_existing_owner_and_lease(self):
        path=self.state/"alias.session"
        os.link(self.state/"alice.session",path)
        p=self.replacement("alias.session")
        old=self.core.sessions["alice"]
        lease=self.core.session_leases["alice"]
        async def identity():
            old.bind("user",101)
            return {"user_id":101}
        probes=self.replacement_adapter()
        with patch.object(old,"account_identity",identity,create=True):
            result=await self.change(REPLACE,p)
        self.assertTrue(result["ok"],result)
        self.assertEqual(len(probes),1)
        self.assertIs(self.core.session_leases["alice"],lease)
        self.assertTrue(old.closed)

    async def test_remove_retains_evidence_releases_only_selected_lease(self):
        initial=await self.core.dispatch("send",send("original"))
        self.assertTrue(initial["ok"],initial)
        alice,bob=self.core.sessions["alice"],self.core.sessions["bob"]
        bob.release.clear()
        running=asyncio.create_task(self.core.dispatch("send",send("other",network="test",account="bob")))
        try:
            await asyncio.wait_for(bob.entered.wait(),5)
            p,desired=self.transition(REMOVE)
            result=await self.change(REMOVE,p)
            self.assertTrue(result["ok"],result)
            self.assertEqual(result["result"],{"network":"main","account":"alice","changed":True,
                "basis":"local_registry","remote_logout":False})
            self.assertEqual((self.state/"config.json").read_bytes(),desired)
            self.assertTrue(alice.closed)
            self.assertFalse(bob.closed)
            self.assertIs(self.core.sessions["bob"],bob)
            self.assertFalse(running.done())
            self.assertNotIn("alice",self.core.session_leases)
            with FileLeaseContext(self.state/"alice.session"):
                pass
            with self.assertRaisesRegex(TelyxError,"session_owner_active"):
                FileLease(self.state/"bob.session")
            self.assertEqual(len(self.core.leases),2)
            replay=await self.change(REMOVE,p)
            self.assertTrue(replay["ok"],replay)
            self.assertFalse(replay["result"]["changed"])
            row=self.core.journal.lookup("original",encode(["main","alice","probe"]))
            self.assertEqual(row,initial)
            self.assertTrue((self.state/"alice.json").exists())
            self.assertTrue((self.state/"alice.session").exists())
            # The original alias cannot be silently assigned a known
            # conflicting identity. Its history remains intact on rejection.
            add=self.payload("alice","main")
            self.assertEqual((await self.add({**add,"user_id":999}))["error"]["kind"],"identity_changed")
            self.assertTrue((await self.add(add))["ok"])
            with self.assertRaisesRegex(TelyxError,"account_identity_changed"):
                alice.invalidate("user")
            self.assertEqual(self.core.journal.lookup("original",encode(["main","alice","probe"])),initial)
            self.assertEqual(self.core.journal.binding(binding_scope("main","alice","user"))[0],101)
        finally:
            bob.release.set()
            self.assertTrue((await running)["ok"])

    async def test_account_wide_activity_and_retirement_exclude_new_work(self):
        p,_=self.transition(REMOVE)
        alice=self.core.sessions["alice"]
        entered,release=asyncio.Event(),asyncio.Event()
        async def identity():
            entered.set()
            await release.wait()
            return {"user_id":101}
        with patch.object(alice,"account_identity",identity,create=True):
            reading=asyncio.create_task(self.core.dispatch("account_identity",
                    {"network":"main","account":"alice"},trusted_caller="operator"))
            try:
                await asyncio.wait_for(entered.wait(),5)
                self.assertEqual((await self.change(REMOVE,p))["error"]["kind"],"account_busy")
                self.assertFalse(alice.closed)
            finally:
                release.set()
                self.assertTrue((await reading)["ok"])
        entered.clear()
        release.clear()
        close=alice.close
        async def disconnect():
            entered.set()
            await release.wait()
            await close()
        with patch.object(alice,"close",disconnect):
            removing=asyncio.create_task(self.change(REMOVE,p))
            try:
                await asyncio.wait_for(entered.wait(),5)
                blocked=await self.core.dispatch("send",send("late"))
                self.assertEqual(blocked["error"]["kind"],"account_busy")
                self.assertIsNone(self.core.journal.lookup("late",encode(["main","alice","probe"])))
                self.assertTrue((await self.core.dispatch("send",send("unrelated",network="test",account="bob")))["ok"])
            finally:
                release.set()
                self.assertTrue((await removing)["ok"])

    async def test_shielded_effect_remains_busy_after_caller_cancellation(self):
        p,_=self.transition(REMOVE)
        alice=self.core.sessions["alice"]
        alice.release.clear()
        running=asyncio.create_task(self.core.dispatch("send",send("shielded")))
        try:
            await asyncio.wait_for(alice.entered.wait(),5)
            running.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await running
            self.assertEqual((await self.change(REMOVE,p))["error"]["kind"],"account_busy")
        finally:
            alice.release.set()
            await asyncio.gather(*list(self.core.mutations.values()))
        self.assertTrue((await self.change(REMOVE,p))["ok"])

    async def test_disconnect_failure_and_registry_drift_preserve_owner(self):
        p,_=self.transition(REMOVE)
        raw=(self.state/"config.json").read_bytes()
        alice=self.core.sessions["alice"]
        with patch.object(alice,"close",AsyncMock(side_effect=TelyxError("session_close_failed"))):
            result=await self.change(REMOVE,p)
        self.assertEqual(result["error"]["kind"],"session_close_failed")
        self.assertEqual((self.state/"config.json").read_bytes(),raw)
        self.assertIs(self.core.sessions["alice"],alice)
        self.assertFalse(self.core.changing_accounts)
        with self.assertRaisesRegex(TelyxError,"session_owner_active"):
            FileLease(self.state/"alice.session")
        entered,release=asyncio.Event(),asyncio.Event()
        close=alice.close
        async def disconnect():
            entered.set()
            await release.wait()
            await close()
        with patch.object(alice,"close",disconnect):
            removing=asyncio.create_task(self.change(REMOVE,p))
            try:
                await asyncio.wait_for(entered.wait(),5)
                grant=await self.core.dispatch("operator_access_set",
                    {"network":"test","account":"bob","expected":None,"grant":{"mode":"read_only"}},
                    trusted_caller="operator")
                self.assertTrue(grant["ok"],grant)
            finally:
                release.set()
                result=await removing
        self.assertEqual(result["error"]["kind"],"registry_changed")
        self.assertIs(self.core.sessions["alice"],alice)
        self.assertFalse(self.core.changing_accounts)
        self.assertEqual(self.core.accounts["bob"].ai_access.mode,"read_only")
        with self.assertRaisesRegex(TelyxError,"session_owner_active"):
            FileLease(self.state/"alice.session")
        p,_=self.transition(REMOVE)
        self.assertTrue((await self.change(REMOVE,p))["ok"])

    async def test_remove_uncertain_publication_and_private_authority(self):
        p,desired=self.transition(REMOVE)
        raw=(self.state/"config.json").read_bytes()
        for method in (REMOVE,REASSIGN):
            self.assertNotIn(method,PUBLIC_METHODS)
            self.assertNotIn(method,SCENARIO_ACTIONS)
            denied=await self.core.dispatch(method,p,trusted_caller="delegated")
            self.assertEqual(denied["error"]["kind"],"operator_required")
        self.assertEqual((await self.change(REMOVE,{**p,"network":"test"}))["error"]["kind"],"account_network_mismatch")
        self.assertEqual((await self.change(REMOVE,{**p,"desired_registry_sha256":"0"*64}))["error"]["kind"],"registry_changed")
        with patch("telyx.registry.publish_registry",side_effect=OSError("before")):
            self.assertEqual((await self.change(REMOVE,p))["outcome"],"local_effect_unknown")
        self.assertEqual((self.state/"config.json").read_bytes(),raw)
        self.assertIn("alice",self.core.session_leases)
        def after_replace(state,candidate):
            publish_registry(state,candidate)
            raise OSError("after")
        with patch("telyx.registry.publish_registry",side_effect=after_replace):
            self.assertEqual((await self.change(REMOVE,p))["outcome"],"local_effect_unknown")
        self.assertEqual((self.state/"config.json").read_bytes(),desired)
        self.assertNotIn("alice",self.core.sessions)
        with FileLeaseContext(self.state/"alice.session"):
            pass
        result=await self.change(REMOVE,p)
        self.assertTrue(result["ok"],result)
        self.assertFalse(result["result"]["changed"])

    async def test_application_batch_preserves_unchanged_owner_and_all_leases(self):
        private_write(self.state/"same.json",{"api_id":1,"api_hash":"synthetic"})
        private_write(self.state/"new.json",{"api_id":2,"api_hash":"synthetic-new"})
        alice,bob=self.core.sessions["alice"],self.core.sessions["bob"]
        leases=dict(self.core.session_leases)
        alice.release.clear()
        running=asyncio.create_task(self.core.dispatch("send",send("active")))
        try:
            await asyncio.wait_for(alice.entered.wait(),5)
            busy,_=self.transition(REASSIGN,assignments={"alice":"new.json"})
            self.assertEqual((await self.change(REASSIGN,busy))["error"]["kind"],"account_busy")
            p,desired=self.transition(REASSIGN,assignments={"alice":"same.json","bob":"new.json"})
            result=await self.change(REASSIGN,p)
            self.assertTrue(result["ok"],result)
            self.assertEqual((self.state/"config.json").read_bytes(),desired)
            self.assertIs(self.core.sessions["alice"],alice)
            self.assertFalse(alice.closed)
            self.assertTrue(bob.closed)
            self.assertIsNot(self.core.sessions["bob"],bob)
            self.assertEqual(self.core.session_leases,leases)
            self.assertEqual(self.core.accounts["bob"].api.api_id,2)
            self.assertEqual(self.core.accounts["bob"].targets,bob.account.targets)
            self.assertFalse((await self.change(REASSIGN,p))["result"]["changed"])
            with self.assertRaisesRegex(TelyxError,"account_identity_changed"):
                bob.bind("user",101)
            with self.assertRaisesRegex(TelyxError,"session_owner_active"):
                FileLease(self.state/"bob.session")
        finally:
            alice.release.set()
            self.assertTrue((await running)["ok"])

    async def test_application_atomic_failure_retains_registry_and_leases(self):
        private_write(self.state/"new.json",{"api_id":2,"api_hash":"synthetic-new"})
        p,desired=self.transition(REASSIGN,assignments={"alice":"new.json","bob":"new.json"})
        raw=(self.state/"config.json").read_bytes()
        old=dict(self.core.sessions)
        with patch.object(old["bob"],"close",AsyncMock(side_effect=TelyxError("session_close_failed"))):
            result=await self.change(REASSIGN,p)
        self.assertEqual(result["error"]["kind"],"session_close_failed")
        self.assertEqual(self.core.sessions,old)
        self.assertEqual((self.state/"config.json").read_bytes(),raw)
        self.assertFalse(self.core.changing_accounts)
        self.assertEqual(len(self.core.leases),3)
        def after_replace(state,candidate):
            publish_registry(state,candidate)
            raise OSError("after")
        with patch("telyx.registry.publish_registry",side_effect=after_replace):
            result=await self.change(REASSIGN,p)
        self.assertEqual(result["outcome"],"local_effect_unknown")
        self.assertEqual((self.state/"config.json").read_bytes(),desired)
        self.assertTrue(all(self.core.sessions[name] is not old[name] for name in old))
        self.assertFalse((await self.change(REASSIGN,p))["result"]["changed"])
        self.assertEqual(len(self.core.leases),3)

    async def test_operator_removal_and_application_reassignment_no_restart(self):
        private_write(self.state/"new.json",{"api_id":2,"api_hash":"synthetic-new"})
        loop=asyncio.get_running_loop()
        calls=[]
        def invoke(method,payload):
            response=asyncio.run_coroutine_threadsafe(
                self.core.dispatch(method,payload,trusted_caller="operator"),loop).result(5)
            if method in (REMOVE,REASSIGN):
                calls.append((method,payload))
                if len(calls)==1:
                    assert response["ok"],response
                    return {"ok":False,"outcome":"local_effect_unknown",
                            "error":{"kind":"core_transport_unavailable"}}
            return response
        def operate():
            op=Operator(self.state,scripted("2\n1\n")[0],invoke=invoke)
            with patch.object(op,"snapshot",side_effect=lambda:setattr(op,"running",True)), \
                    patch.object(op,"offline_owner",side_effect=AssertionError("unexpected restart")):
                op.remove_account()
                op.reassign_applications({"alice":"new.json"},baseline=op.read_registry())
        await asyncio.to_thread(operate)
        self.assertEqual([method for method,_ in calls],[REMOVE,REMOVE,REASSIGN])
        self.assertEqual(calls[0],calls[1])
        self.assertNotIn("bob",self.core.sessions)
        self.assertEqual(self.core.accounts["alice"].api.api_id,2)

    def test_transport_correlation(self):
        p,_=self.transition(REMOVE)
        good={"network":p["network"],"account":p["account"],"changed":True,
              "basis":"local_registry","remote_logout":False}
        verify_response(REMOVE,p,200,{"ok":True,"result":good})
        for key,bad in (("account","other"),("network","test"),("changed",1),("remote_logout",True)):
            with self.assertRaises(ResponseMismatch):
                verify_response(REMOVE,p,200,{"ok":True,"result":{**good,key:bad}})
        p,_=self.transition(REASSIGN,assignments={"alice":"new.json"})
        good={"accounts":[{"network":"main","account":"alice"}],"changed":True,
              "basis":"local_registry","native_identity_verified":False}
        verify_response(REASSIGN,p,200,{"ok":True,"result":good})
        with self.assertRaises(ResponseMismatch):
            verify_response(REASSIGN,p,200,{"ok":True,"result":{**good,"accounts":[]}})
