# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Selected-account management over native provider-boundary fixtures."""
import asyncio
import json
import unittest
from unittest.mock import patch

from telethon import errors, functions, types

from telyx.config import AccountAccess, load_config, publish_registry
from telyx.peers import describe_peer, dialog_summary, peer_id
from telyx.core import Core
from test_peer_contexts import (ContextTests, NativeContextSession, HUMAN,
                                CHANNEL, BOT, GROUP, OTHER_CHANNEL, native_message)


class PeerManagementTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = ContextTests.asyncSetUp
    asyncTearDown = ContextTests.asyncTearDown
    call = ContextTests.call

    def grant(self, mode="full_management", **fields):
        self.core.accounts["alice"].ai_access = AccountAccess(mode=mode, **fields)

    async def account_call(self, method, **args):
        return await self.core.dispatch(method, {"network":"main","account":"alice",**args})

    async def test_exact_resolution_authority_and_alias_reuse(self):
        denied = await self.account_call("peer_resolve", marked_id=HUMAN.id)
        self.assertEqual(denied["error"]["kind"], "account_management_grant_required")
        self.client.get_entity.assert_not_awaited()
        self.grant("custom_access", methods=["peer_resolve", "peer_associate"],
                   peer_ids=[HUMAN.id])
        denied = await self.account_call("peer_associate", marked_id=peer_id(CHANNEL))
        self.assertEqual(denied["error"]["kind"], "authority_peer_denied")
        self.client.get_entity.assert_not_awaited()
        first = await self.account_call("peer_associate", marked_id=HUMAN.id)
        self.assertTrue(first["ok"], first)
        self.assertEqual((first["result"]["target"], first["result"]["created"]), ("human", False))
        self.client.return_value = types.contacts.ResolvedPeer(types.PeerUser(BOT.id), [], [BOT])
        denied = await self.account_call("peer_resolve", username="@synthetic_bot")
        self.assertEqual(denied["error"]["kind"], "authority_peer_denied")
        self.grant("read_only")
        self.assertTrue((await self.account_call("peer_resolve", username="@SYNTHETIC_BOT"))["ok"])
        self.assertEqual((await self.account_call("peer_associate", marked_id=HUMAN.id))["error"]["kind"],
                         "authority_method_denied")
        self.assertEqual((await self.account_call("peer_resolve", username="bad/name"))["error"]["kind"],
                         "invalid_request")
        self.client.return_value = types.contacts.ResolvedPeer(types.PeerUser(BOT.id), [], [HUMAN])
        self.assertEqual((await self.account_call("peer_resolve", username="@synthetic_bot"))["error"]["kind"],
                         "peer_resolution_unconfirmed")
        self.client.return_value = types.contacts.ResolvedPeer(types.PeerUser(BOT.id), [], [BOT])
        self.assertEqual((await self.account_call("peer_resolve", username="@different"))["error"]["kind"],
                         "peer_identity_mismatch")

    async def test_id_only_bot_association_restart_rename_and_retry(self):
        # Explicit operator grant in the isolated synthetic fixture only.
        self.grant()
        new = types.User(id=404, bot=True, username="synthetic_new", access_hash=12)
        renamed = types.User(id=404, bot=True, username="synthetic_renamed", access_hash=13)
        self.client.get_entity.side_effect = None
        self.client.get_entity.return_value = new
        result = await self.account_call("peer_associate", marked_id=new.id)
        self.assertTrue(result["ok"], result)
        alias = result["result"]["target"]
        self.assertTrue(result["result"]["created"])
        self.assertEqual(load_config(self.state/"config.json").accounts["alice"].targets[alias].bot_id, new.id)
        self.assertIsNone(load_config(self.state/"config.json").accounts["alice"].targets[alias].username)
        self.assertNotIn("access_hash", json.dumps(result))
        self.client.get_entity.return_value = renamed
        again = await self.account_call("peer_associate", marked_id=new.id)
        self.assertEqual((again["result"]["target"], again["result"]["created"]), (alias, False))
        identity = await self.call(alias, "identity")
        self.assertEqual(identity["result"], {"user_id":101,"bot_id":new.id})
        self.assertEqual((await self.call(alias, "bot_inspect"))["error"]["kind"], "private_token_file_required")
        self.client.get_entity.return_value = HUMAN
        self.session.targets.pop(alias)
        self.assertEqual((await self.call(alias, "identity"))["error"]["kind"], "bot_identity_required")
        # A different provider result cannot overwrite the stable association.
        self.assertEqual((await self.account_call("peer_associate", marked_id=new.id))["error"]["kind"],
                         "peer_identity_mismatch")
        await self.core.close()
        self.core = Core(self.state, adapter=NativeContextSession)
        self.session = self.core.sessions["alice"]
        self.client = self.session.fake
        self.client.get_entity.side_effect = None
        self.client.get_entity.return_value = renamed
        self.grant()
        result = await self.account_call("peer_associate", marked_id=new.id)
        self.assertEqual(result["result"]["target"], alias)
        self.assertFalse(result["result"]["created"])

    async def test_association_publication_uncertainty_is_idempotent(self):
        self.grant()
        new = types.User(id=405, first_name="Fixture", access_hash=14)
        self.client.get_entity.side_effect = None
        self.client.get_entity.return_value = new
        def uncertain(state, candidate):
            publish_registry(state, candidate)
            raise OSError("synthetic post-replace sync failure")
        with patch("telyx.registry.publish_registry", side_effect=uncertain):
            result = await self.account_call("peer_associate", marked_id=new.id)
        self.assertFalse(result["ok"])
        result = await self.account_call("peer_associate", marked_id=new.id)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["result"]["created"])
        self.assertEqual([t.peer_id for t in self.core.accounts["alice"].targets.values()].count(new.id),1)

    async def test_discovery_search_and_continuation_do_not_cross_grants(self):
        self.grant("custom_access", methods=["peer_discover"],
                   peer_ids=[HUMAN.id,peer_id(CHANNEL),peer_id(OTHER_CHANNEL)])
        async def discover(**kwargs):
            for entity in (GROUP,HUMAN,CHANNEL,OTHER_CHANNEL):
                yield dialog_summary(describe_peer(entity,actor_id=101),entity)
        self.session.iter_peer_identities = discover
        result = (await self.account_call("peer_discover", query="channel",limit=1))["result"]
        self.assertEqual([p["marked_id"] for p in result["peers"]], [peer_id(CHANNEL)])
        self.assertEqual(result["next_after"],peer_id(CHANNEL))
        self.assertFalse(result["complete"])
        result = (await self.account_call("peer_discover",query="channel",limit=1,
                                           after=peer_id(CHANNEL)))["result"]
        self.assertEqual([p["marked_id"] for p in result["peers"]],[peer_id(OTHER_CHANNEL)])
        self.assertTrue(result["complete"])
        self.assertEqual((await self.account_call("peer_discover", after=peer_id(GROUP)))["error"]["kind"],
                         "authority_peer_denied")
        self.grant()
        stale = (await self.account_call("peer_discover", after=909))["result"]
        self.assertEqual((stale["reason"],stale["complete"],stale["peers"]),("cursor_unavailable",False,[]))

    def setup_membership(self, *, state=False, mode="normal"):
        self.grant()
        actual = {"member":state}
        calls = []
        async def native(request):
            calls.append(type(request))
            if isinstance(request,functions.channels.GetParticipantRequest):
                self.assertEqual(peer_id(request.channel),peer_id(CHANNEL))
                if mode == "readback_lost" and actual["member"]:
                    raise ConnectionError()
                if actual["member"]:
                    return types.channels.ChannelParticipant(types.ChannelParticipant(101,None),[],[])
                raise errors.UserNotParticipantError(None)
            if isinstance(request,functions.channels.JoinChannelRequest):
                self.assertEqual(peer_id(request.channel),peer_id(CHANNEL))
                if mode == "pending":
                    raise errors.InviteRequestSentError(None)
                if mode == "rejected":
                    raise errors.ChannelPrivateError(None)
                actual["member"] = True
                if mode == "lost":
                    raise ConnectionError()
                return types.Updates([],[],[],None,1)
            if isinstance(request,functions.channels.LeaveChannelRequest):
                self.assertEqual(peer_id(request.channel),peer_id(CHANNEL))
                actual["member"] = False
                return types.Updates([],[],[],None,1)
            raise AssertionError(type(request))
        self.client.side_effect = native
        return actual, calls

    async def test_join_leave_exact_replay_and_concurrent_desired_state(self):
        actual,calls = self.setup_membership()
        args = {"operation_id":"join"}
        first = await self.call("channel","membership_join",**args)
        self.assertTrue(first["ok"],first)
        self.assertTrue(first["result"]["is_member"])
        self.assertEqual(first["result"]["transition"],"requested_state_verified")
        self.assertEqual(await self.call("channel","membership_join",**args),first)
        self.assertEqual(calls.count(functions.channels.JoinChannelRequest),1)
        second,third = await asyncio.gather(
            self.call("channel","membership_leave",operation_id="leave-one"),
            self.call("channel","membership_leave",operation_id="leave-two"))
        self.assertTrue(second["ok"],second)
        self.assertTrue(third["ok"],third)
        self.assertFalse(actual["member"])
        self.assertEqual(calls.count(functions.channels.LeaveChannelRequest),1)
        self.assertEqual({second["result"]["transition"],third["result"]["transition"]},
                         {"requested_state_verified","already_in_requested_state"})
        self.assertEqual((await self.call("channel","operation",operation_id="join")),first)

    async def test_pending_rejection_and_uncertain_readback_are_distinct(self):
        for mode in ("pending","rejected","lost","readback_lost"):
            with self.subTest(mode=mode):
                actual,calls = self.setup_membership(mode=mode)
                result = await self.call("channel","membership_join",operation_id=mode)
                if mode == "pending":
                    self.assertTrue(result["ok"],result)
                    self.assertEqual(result["result"]["state"],"pending_approval")
                    self.assertIsNone(result["result"]["is_member"])
                    self.assertFalse(actual["member"])
                elif mode == "rejected":
                    self.assertEqual(result["outcome"],"provider_rejected",result)
                else:
                    self.assertEqual(result["outcome"],"outcome_unknown",result)
                    self.assertTrue(actual["member"])
                replay = await self.call("channel","membership_join",operation_id=mode)
                self.assertEqual(result,replay)
                self.assertEqual(calls.count(functions.channels.JoinChannelRequest),1)

    async def test_membership_grant_and_native_kind_preflight(self):
        result = await self.call("channel","membership_join",operation_id="legacy")
        self.assertEqual(result["error"]["kind"],"account_management_grant_required")
        self.client.assert_not_awaited()
        self.grant("read_only")
        result = await self.call("channel","membership_join",operation_id="readonly")
        self.assertEqual(result["error"]["kind"],"authority_method_denied")
        self.grant()
        result = await self.call("group","membership_join",operation_id="basic")
        self.assertEqual(result["error"]["kind"],"basic_group_invite_required")
        self.client.assert_not_awaited()
        result = await self.call("human","membership_leave",operation_id="invalid")
        self.assertEqual(result["error"]["kind"],"membership_semantics_unqualified")
        self.client.assert_not_awaited()

    async def test_dynamic_scenario_scope_and_expected_negative(self):
        self.grant()
        new = types.User(id=505, first_name="Fixture", access_hash=14)
        self.client.get_entity.side_effect = None
        self.client.get_entity.return_value = new
        self.client.get_messages.return_value = [native_message(new, outgoing=False)]
        account = {"network":"main","account":"alice"}
        plan = {"run_id":"dynamic-scope","steps":[
            {"id":"resolve","action":"peer_resolve","scope":account,"args":{"marked_id":new.id}},
            {"id":"associate","action":"peer_associate","scope":account,
             "args":{"marked_id":{"$ref":"resolve","path":["result","marked_id"]}}},
            {"id":"history","action":"history","scope":{**account,"target_from":"associate"}},
            {"id":"not-group","action":"membership_join","scope":{**account,"target_from":"associate"},
             "expect_error":{"kind":"membership_semantics_unqualified"}},
            {"id":"assert","action":"assert","args":{
                "actual":{"$ref":"history","path":["result",0,"peer_id"]},"equals":new.id}},
        ]}
        result = await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["steps"][2]["scope"]["target"],f"peer:{new.id}")
        self.assertTrue(result["steps"][3]["expectation"]["matched"])
        self.assertFalse(result["steps"][3]["response"]["ok"])
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual((await self.core.dispatch("scenario_list",{"scope":account}))["result"]["runs"][0]["run_id"],
                         plan["run_id"])
        self.grant("custom_access",methods=["scenario_status"],peer_ids=[HUMAN.id])
        denied = await self.core.dispatch("scenario_status",{"run_id":plan["run_id"]})
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.core.accounts["alice"].ai_access = None
        denied = await self.core.dispatch("scenario_status",{"run_id":plan["run_id"]})
        self.assertEqual(denied["error"]["kind"],"account_management_grant_required")

    async def test_expected_rejection_not_unknown_effect(self):
        account = {"network":"main","account":"alice","target":"channel"}
        for mode in ("rejected","lost"):
            self.setup_membership(mode=mode)
            plan = {"run_id":f"negative-{mode}","steps":[
                {"id":"join","action":"membership_join","scope":account,
                 "expect_error":{"kind":"provider_rejected","provider_error":"ChannelPrivateError"}
                    if mode=="rejected" else {"kind":"outcome_unknown"}},
                {"id":"check","action":"assert","args":{"actual":True,"equals":True}}]}
            result = await self.core.dispatch("scenario_run",plan)
            self.assertEqual(result["status"],"passed" if mode=="rejected" else "failed",result)
            self.assertEqual(result["steps"][0]["expectation"]["matched"],mode=="rejected")
            self.assertEqual(len(result["steps"]),2 if mode=="rejected" else 1)

    async def test_dynamic_reference_preflight_rejects_other_account_or_fixture(self):
        self.grant()
        account = {"network":"main","account":"alice"}
        base = {"id":"source","action":"peer_associate","scope":account,"args":{"marked_id":HUMAN.id}}
        for source,dest in (
            (base,{"network":"test","account":"bob","target_from":"source"}),
            ({"id":"source","action":"fixture","args":{"value":{"target":"human"}}},
             {**account,"target_from":"source"}),
        ):
            result = await self.core.dispatch("scenario_run",{"run_id":"invalid",
                "steps":[source,{"id":"read","action":"history","scope":dest}]})
            self.assertEqual(result["error"]["kind"],"invalid_request")
        self.client.get_entity.assert_not_awaited()


del ContextTests
