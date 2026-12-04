# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Opt-in application authority across the same Core and private transports."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from telyx.core import Core
from telyx.local_api import api_app, run_private_http, request
from telyx.config import validate_registry, TelyxError
from test_core import config, private_write, FakeSession, SCOPE, send
from test_peer_contexts import ContextTests as NativeFixture, HUMAN, CHANNEL, peer_id


class AuthorityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        self.core = None

    async def asyncTearDown(self):
        if self.core is not None:
            await self.core.close()
        self.temp.cleanup()

    def start(self, grant):
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        data["accounts"]["alice"]["ai_access"] = grant
        data["accounts"]["alice"]["targets"]["probe"]["bot_id"] = 202
        private_write(path, data)
        self.core = Core(self.state, adapter=FakeSession)

    async def test_read_only_and_actual_private_operator_transport(self):
        self.start({"mode": "read_only"})
        core = self.core
        task = asyncio.create_task(run_private_http(
            api_app(core), self.state / "api.sock", lifespan="off",
            on_shutdown=core.begin_shutdown,
            additional=((api_app(core, operator=True), self.state / "operator.sock", "off"),)))
        try:
            async with asyncio.timeout(5):
                while not (await request(self.state, "status"))["ok"]:
                    await asyncio.sleep(.02)
            self.assertEqual((await request(self.state, "send", send()))["error"]["kind"], "authority_method_denied")
            self.assertEqual((await request(self.state, "send", {**send(), "trusted_caller": "operator"}))["error"]["kind"], "invalid_request")
            self.assertTrue((await request(self.state, "history", SCOPE))["ok"])
            self.assertEqual(core.sessions["alice"].sent, [])
            self.assertTrue((await request(self.state, "send", send(), operator=True))["ok"])
            self.assertEqual(core.sessions["alice"].sent, ["one"])
            self.assertEqual((await request(self.state, "send", send("two")))["error"]["kind"], "authority_method_denied")
            self.assertEqual((await request(self.state, "status"))["accounts"]["alice"]["ai_access"]["mode"], "read_only")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertFalse((self.state / "operator.sock").exists())
        self.assertFalse((self.state / "api.sock").exists())

    async def test_live_grant_compare_and_set_never_delegated(self):
        self.start({"mode":"full_management"})
        core = self.core
        scope = {"network":"main","account":"alice"}
        original = core.sessions["alice"]
        request = {**scope,"expected":{"mode":"full_management"},"grant":{"mode":"read_only"}}
        self.assertEqual((await core.dispatch("operator_access_set",request))["error"]["kind"],"operator_required")
        changed = await core.dispatch("operator_access_set",request,trusted_caller="operator")
        self.assertTrue(changed["ok"], changed)
        self.assertTrue(changed["result"]["changed"])
        self.assertIs(core.sessions["alice"],original)
        self.assertEqual((await core.dispatch("send",send()))["error"]["kind"],"authority_method_denied")
        again = await core.dispatch("operator_access_set",request,trusted_caller="operator")
        self.assertFalse(again["result"]["changed"])
        stale = await core.dispatch("operator_access_set",{**request,"grant":None},trusted_caller="operator")
        self.assertEqual(stale["error"]["kind"],"registry_changed")
        self.assertEqual(json.loads((self.state/"config.json").read_text())["accounts"]["alice"]["ai_access"],
                         {"mode":"read_only"})
        self.assertEqual(original.sent,[])
        self.assertNotIn("operator_access_set",
                         [action["method"] for action in (await core.dispatch("capabilities",{}))["result"]["actions"]])

    async def test_read_only_does_not_execute_scenario_mutation(self):
        self.start({"mode":"read_only"})
        plan = {"run_id":"denied", "steps":[{"id":"read","action":"history","scope":SCOPE,"args":{}},
              {"id":"send","action":"send","scope":SCOPE,"args":{"text":"synthetic"}}]}
        result = await self.core.dispatch("scenario_run",plan)
        self.assertEqual(result["error"]["kind"],"authority_method_denied")
        self.assertEqual(self.core.sessions["alice"].identity_calls,0)
        self.assertEqual(self.core.sessions["alice"].sent,[])

    async def test_custom_method_and_peer_selection(self):
        self.start({"mode":"custom_access","methods":["history","send","target_list","scenario_run"],"peer_ids":[202]})
        core = self.core
        self.assertEqual((await core.dispatch("status",{}))["accounts"]["alice"]["targets"],["probe"])
        self.assertTrue((await core.dispatch("history",SCOPE))["ok"])
        self.assertEqual((await core.dispatch("history",{**SCOPE,"target":"other"}))["error"]["kind"],"authority_peer_unverified")
        self.assertEqual((await core.dispatch("identity",SCOPE))["error"]["kind"],"authority_method_denied")
        first = await core.dispatch("send",send())
        self.assertTrue(first["ok"],first)
        self.assertEqual(await core.dispatch("send",send()),first)
        plan = {"run_id":"read","steps":[{"id":"read","action":"history","scope":SCOPE,"args":{}}]}
        result = await core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await core.dispatch("scenario_run",plan),result)
        self.assertEqual((await core.dispatch("scenario_status",{"run_id":"read"}))["error"]["kind"],"authority_method_denied")

    async def test_observation_verification_uses_its_own_grant(self):
        self.start({"mode":"custom_access","methods":["checkpoint","wait_event","account_checkpoint",
                   "account_wait_event","scenario_run","scenario_status"],"peer_ids":[202]})
        core=self.core
        session=core.sessions["alice"]
        account={"network":"main","account":"alice"}
        original=session.identity

        async def peer_identity(target):
            result=await original(target)
            session.observe(target,{"kind":"message","message_id":23})
            return result

        async def account_identity():
            session.bind("user",session.user_id)
            session.observe(None,{"kind":"account_profile_changed"})
            return {"user_id":session.user_id}

        session.identity=peer_identity
        session.account_identity=account_identity
        # Cold identity establishment occurs inside the wait, not via an
        # externally allowed identity call.
        for method,scope,kind in (("wait_event",SCOPE,"message"),
                                  ("account_wait_event",account,"account_profile_changed")):
            r=await core.dispatch(method,{**scope,"after":0,"timeout_seconds":1,"match":{"kind":kind}})
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["kind"],kind)
        for method,scope in (("checkpoint",SCOPE),("account_checkpoint",account)):
            self.assertTrue((await core.dispatch(method,scope))["ok"])
            plan={"run_id":method,"steps":[{"id":"before","action":method,"scope":scope}]}
            self.assertTrue((await core.dispatch("scenario_run",plan))["ok"])
        for method,scope in (("identity",SCOPE),("account_identity",account)):
            denied=await core.dispatch(method,scope)
            self.assertEqual(denied["error"]["kind"],"authority_method_denied")
        self.assertEqual(session.sent,[])

    async def test_observation_grant_change_during_identity_probe_is_rechecked(self):
        self.start({"mode":"custom_access","methods":["checkpoint"],"peer_ids":[202]})
        core=self.core
        session=core.sessions["alice"]
        original=session.identity
        entered,release=asyncio.Event(),asyncio.Event()
        async def delayed(target):
            entered.set()
            await release.wait()
            return await original(target)
        session.identity=delayed
        task=asyncio.create_task(core.dispatch("checkpoint",SCOPE))
        try:
            await asyncio.wait_for(entered.wait(),1)
            changed=await core.dispatch("operator_access_set",{"network":"main","account":"alice",
                "expected":{"mode":"custom_access","methods":["checkpoint"],"peer_ids":[202]},
                "grant":{"mode":"custom_access","methods":["history"],"peer_ids":[202]}},
                trusted_caller="operator")
            self.assertTrue(changed["ok"],changed)
        finally:
            release.set()
            result=await task
        self.assertEqual(result["error"]["kind"],"authority_method_denied",result)
        self.assertNotIn("result",result)

    async def test_plain_reads_recheck_revoked_grant_after_provider_wait(self):
        from unittest.mock import AsyncMock
        from dataclasses import dataclass

        @dataclass
        class Membership:
            state: str = "member"

        self.start({"mode":"full_management"})
        core=self.core
        session=core.sessions["alice"]
        await session.identity("probe")
        for method, owner, attr, params, result in (
            ("history",session,"history",{},[{"text":"private fixture"}]),
            ("history",session,"history",{},[]),
            ("membership_read",session,"read_registered_membership",{},Membership()),
            ("download_media",session,"download_media",{"message_id":1},
             {"message_id":1,"content_base64":"eA=="}),
            ("bot_inspect",core.lifecycle,"inspect",{},{"settings":{"name":"private fixture"}}),
        ):
            with self.subTest(method=method, result_type=type(result).__name__):
                entered,release=asyncio.Event(),asyncio.Event()
                async def delayed(*args,**kwargs):
                    entered.set()
                    await release.wait()
                    return result
                setattr(owner,attr,AsyncMock(side_effect=delayed))
                task=asyncio.create_task(core.dispatch(method,{**SCOPE,**params}))
                try:
                    await asyncio.wait_for(entered.wait(),1)
                    changed=await core.dispatch("operator_access_set",{
                        "network":"main","account":"alice","expected":{"mode":"full_management"},
                        "grant":{"mode":"custom_access","methods":["identity"],"peer_ids":[202]}},
                        trusted_caller="operator")
                    self.assertTrue(changed["ok"],changed)
                finally:
                    release.set()
                    response=await task
                restored=await core.dispatch("operator_access_set",{
                    "network":"main","account":"alice",
                    "expected":{"mode":"custom_access","methods":["identity"],"peer_ids":[202]},
                    "grant":{"mode":"full_management"}},trusted_caller="operator")
                self.assertTrue(restored["ok"],restored)
                self.assertFalse(response["ok"],response)
                self.assertEqual(response["error"]["kind"],"authority_method_denied")
                self.assertNotIn("result",response)

    async def test_reserved_send_rechecks_grant_before_effect_task_starts(self):
        self.start({"mode":"full_management"})
        core=self.core
        session=core.sessions["alice"]
        original=core.journal.begin
        revocation=None
        full, read_only={"mode":"full_management"},{"mode":"read_only"}
        def reserve(*args,**kwargs):
            nonlocal revocation
            result=original(*args,**kwargs)
            # Queue the actual operator CAS before the shielded effect task.
            revocation=asyncio.create_task(core.dispatch("operator_access_set",{
                "network":"main","account":"alice","expected":full,"grant":read_only},
                trusted_caller="operator"))
            return result
        from unittest.mock import patch
        with patch.object(core.journal,"begin",side_effect=reserve):
            result=await core.dispatch("send",send())
        self.assertIsNotNone(revocation)
        self.assertTrue((await revocation)["ok"])
        self.assertFalse(result["ok"],result)
        self.assertEqual(result["error"]["kind"],"authority_method_denied")
        self.assertEqual(session.sent,[])
        self.assertTrue((await core.dispatch("operator_access_set",{
            "network":"main","account":"alice","expected":read_only,"grant":full},
            trusted_caller="operator"))["ok"])
        self.assertEqual(await core.dispatch("send",send()),result)
        self.assertEqual(session.sent,[])

    async def test_retained_scenario_history_rechecks_related_peers(self):
        self.start({"mode":"full_management"})
        core=self.core
        session=core.sessions["alice"]

        async def history(*args,**kwargs):
            await session.identity("probe")
            return [{"message_id":21,"text":"synthetic related-peer evidence","source_marked_id":303}]

        session.history=history
        plan={"run_id":"related-history","steps":[{"id":"read","action":"history","scope":SCOPE}]}
        first=await core.dispatch("scenario_run",plan)
        self.assertTrue(first["ok"],first)
        grant={"mode":"custom_access","methods":["history","scenario_run","scenario_status","scenario_list"],
               "peer_ids":[202]}
        changed=await core.dispatch("operator_access_set",{
            "network":"main","account":"alice","expected":{"mode":"full_management"},"grant":grant},
            trusted_caller="operator")
        self.assertTrue(changed["ok"],changed)
        self.assertEqual((await core.dispatch("history",SCOPE))["result"],[])
        for method,payload in (("scenario_status",{"run_id":plan["run_id"]}),("scenario_run",plan)):
            denied=await core.dispatch(method,payload)
            self.assertEqual(denied["error"]["kind"],"authority_peer_denied",denied)
            self.assertNotIn("synthetic related-peer evidence",json.dumps(denied))
        self.assertEqual((await core.dispatch("scenario_list",{}))["result"]["runs"],[])
        restored={**grant,"peer_ids":[202,303]}
        self.assertTrue((await core.dispatch("operator_access_set",{
            "network":"main","account":"alice","expected":grant,"grant":restored},
            trusted_caller="operator"))["ok"])
        self.assertEqual(await core.dispatch("scenario_run",plan),first)
        self.assertEqual(len((await core.dispatch("scenario_list",{}))["result"]["runs"]),1)
        self.assertEqual(session.sent,[])

    async def test_retained_scenario_send_rechecks_explicit_route(self):
        self.start({"mode":"full_management"})
        core=self.core
        session=core.sessions["alice"]

        async def prepare(method,req,authorize,*,progress):
            authorize(req.send_as_id)
            return await session.prepare(method,req)

        session.prepare_topic_send=prepare
        plan={"run_id":"related-route","steps":[{"id":"send","action":"send","scope":SCOPE,
                                               "args":{"text":"synthetic","send_as_id":303}}]}
        first=await core.dispatch("scenario_run",plan)
        self.assertTrue(first["ok"],first)
        grant={"mode":"custom_access","methods":["operation","scenario_run","scenario_status","scenario_list"],
               "peer_ids":[202]}
        self.assertTrue((await core.dispatch("operator_access_set",{
            "network":"main","account":"alice","expected":{"mode":"full_management"},"grant":grant},
            trusted_caller="operator"))["ok"])
        operation_id=first["steps"][0]["response"]["operation_id"]
        direct=await core.dispatch("operation",{**SCOPE,"operation_id":operation_id})
        self.assertEqual(direct["error"]["kind"],"authority_peer_denied",direct)
        for method,payload in (("scenario_status",{"run_id":plan["run_id"]}),("scenario_run",plan)):
            denied=await core.dispatch(method,payload)
            self.assertEqual(denied["error"]["kind"],"authority_peer_denied",denied)
            self.assertNotIn("steps",denied)
        self.assertEqual((await core.dispatch("scenario_list",{}))["result"]["runs"],[])
        self.assertEqual(len(session.sent),1)

    async def test_full_and_registered_peer_accounts_keep_scoped_access(self):
        self.start({"mode":"full_management"})
        self.assertTrue((await self.core.dispatch("send",send()))["ok"])
        self.assertTrue((await self.core.dispatch("send",send("two", network="test", account="bob")))["ok"])
        self.assertNotIn("ai_access",(await self.core.dispatch("status",{}))["accounts"]["bob"])

    def test_invalid_grants_are_not_silently_accepted(self):
        data = json.loads((self.state / "config.json").read_text())
        data["accounts"]["alice"]["ai_access"] = {"mode":"custom_access","methods":["unimplemented"]}
        with self.assertRaisesRegex(TelyxError,"authority_method_unknown"):
            validate_registry(data)
        data["accounts"]["alice"]["ai_access"] = {"mode":"read_only","methods":["send"]}
        with self.assertRaisesRegex(TelyxError,"invalid_account_config"):
            validate_registry(data)


# Reuse the real native fixture without collecting its entire existing suite again.
class ForwardAuthorityTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = NativeFixture.asyncSetUp
    asyncTearDown = NativeFixture.asyncTearDown
    call = NativeFixture.call
    configure_forward = NativeFixture.configure_forward

    async def test_custom_both_peers_and_exact_replay(self):
        from telyx.config import AccountAccess
        account = self.core.accounts["alice"]
        account.ai_access = AccountAccess(mode="custom_access",methods=["forward_messages","operation","operation_list"],
                                         peer_ids=[peer_id(CHANNEL)])
        self.configure_forward()
        args = dict(operation_id="forward", source_target="human", message_ids=[71,72])
        self.assertEqual((await self.call("channel","forward_messages",**args))["error"]["kind"],"authority_peer_denied")
        self.assertEqual(self.client.await_count,0)
        account.ai_access = AccountAccess(mode="custom_access",methods=["forward_messages"],peer_ids=[peer_id(CHANNEL),HUMAN.id])
        result = await self.call("channel","forward_messages",**args)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.call("channel","forward_messages",**args),result)
        account.ai_access = AccountAccess(mode="custom_access",methods=["operation","operation_list"],peer_ids=[peer_id(CHANNEL)])
        self.assertEqual((await self.call("channel","operation",operation_id="forward"))["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.call("channel","operation_list"))["result"]["operations"],[])

    async def test_forward_retained_results_recheck_source_association(self):
        from telyx.store import binding_scope
        self.configure_forward()
        scope={**SCOPE,"target":"channel"}
        plan={"run_id":"source-evidence","steps":[{"id":"forward","action":"forward_messages",
              "scope":scope,"args":{"source_target":"human","message_ids":[71,72]}}]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        operation_id=result["steps"][0]["response"]["operation_id"]
        count=self.client.await_count
        self.core.journal.invalidate(binding_scope("main","alice",("target","human")))
        direct=await self.core.dispatch("operation",{**scope,"operation_id":operation_id})
        self.assertEqual(direct["error"]["kind"],"identity_verification_required",direct)
        self.assertEqual((await self.core.dispatch("operation_list",scope))["result"]["operations"],[])
        self.assertEqual((await self.core.dispatch("scenario_list",{}))["result"]["runs"],[])
        for method,payload in (("scenario_status",{"run_id":plan["run_id"]}),("scenario_run",plan)):
            denied=await self.core.dispatch(method,payload)
            self.assertEqual(denied["error"]["kind"],"identity_verification_required",denied)
            self.assertNotIn("steps",denied)
        self.assertEqual(self.client.await_count,count)

del NativeFixture


class DiscoveryAuthorityTests(unittest.IsolatedAsyncioTestCase):
    from test_peer_contexts import ContextTests as _fixture
    asyncSetUp = _fixture.asyncSetUp
    asyncTearDown = _fixture.asyncTearDown
    call = _fixture.call

    async def test_discovery_filters_grants_and_returns_explicit_completion(self):
        from telyx.config import AccountAccess
        from telyx.peers import describe_peer
        from test_peer_contexts import GROUP
        account = self.core.accounts["alice"]
        observed = []
        async def discover(**kwargs):
            for peer in (GROUP, HUMAN, CHANNEL):
                observed.append(peer.id)
                yield describe_peer(peer, actor_id=101)
        self.session.iter_peer_identities = discover
        req = {"network":"main","account":"alice","limit":1}
        denied = await self.core.dispatch("peer_discover",req)
        self.assertEqual(denied["error"]["kind"],"account_management_grant_required")
        self.assertEqual(observed,[])
        account.ai_access = AccountAccess(mode="custom_access",methods=["peer_discover"],
                                         peer_ids=[HUMAN.id,peer_id(CHANNEL)])
        result = await self.core.dispatch("peer_discover",req)
        self.assertTrue(result["ok"],result)
        self.assertFalse(result["result"]["complete"])
        self.assertEqual([p["marked_id"] for p in result["result"]["peers"]],[HUMAN.id])
        result = await self.core.dispatch("peer_discover",{"network":"main","account":"alice"})
        self.assertTrue(result["result"]["complete"])
        self.assertEqual([p["marked_id"] for p in result["result"]["peers"]],[HUMAN.id,peer_id(CHANNEL)])

    async def test_public_membership_reads_native_verified_role(self):
        from telethon import types
        self.client.return_value = types.channels.ChannelParticipant(types.ChannelParticipant(101,None),[],[])
        result = await self.call("channel","membership_read")
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["state"],"member")
        self.assertTrue(result["result"]["is_member"])
