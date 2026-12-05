# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native eligibility, DC routing, graph projection and retained authority."""
import asyncio
import json
import sys
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pydantic import ValidationError
from telethon import errors, functions, types, utils

from fixture_chats import channel_full
from fixture_peers import CHANNEL, SUPERGROUP, OTHER_CHANNEL, HUMAN, SELF, ContextFixture, native_message
from telyx.config import AccountAccess
from telyx.models import CHAT_ACTIONS, CORE_METHODS, ChatStatisticsRead, MessageStatisticsRead
from telyx.native_statistics import BROADCAST_GRAPHS, GROUP_GRAPHS, MESSAGE_GRAPHS, _stats_transport
from telyx.peers import peer_id

CHAT = "chat_statistics_read"
MESSAGE = "message_statistics_read"
SCOPE = {"network":"main", "account":"alice", "target":"channel"}
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 1, 8, tzinfo=timezone.utc)
ASYNC = "SyntheticOpaqueAsyncToken"
ZOOM = "SyntheticOpaqueZoomToken"


def graph(*, token=None, payload=None):
    if payload is None:
        payload = {"columns":[["x",1767225600000,1767312000000],["y0",0,5]],
                   "types":{"x":"x","y0":"line"}, "names":{"y0":"Views"},
                   "colors":{"y0":"blue#112233"},"stacked":False,
                   "subchart":{"show":True,"defaultZoom":[0,1]},
                   "unexpected_private_field":ASYNC}
    return types.StatsGraph(types.DataJSON(json.dumps(payload)), zoom_token=token)


def broadcast(**patch):
    pair = types.StatsAbsValueAndPrev(0, 5)
    fields = {name:pair for name in ("followers","views_per_post","shares_per_post","reactions_per_post",
                                    "views_per_story","shares_per_story","reactions_per_story")}
    fields.update({name:graph() for name in BROADCAST_GRAPHS + ("story_interactions_graph","story_reactions_by_emotion_graph")})
    fields.update(period=types.StatsDateRangeDays(START, END),
                  enabled_notifications=types.StatsPercentValue(0,0),
                  recent_posts_interactions=[types.PostInteractionCountersMessage(71,0,0,3),
                                             types.PostInteractionCountersStory(72,1,2,3)])
    return types.stats.BroadcastStats(**{**fields,**patch})


def supergroup(**patch):
    pair = types.StatsAbsValueAndPrev(10,5)
    fields = {k:pair for k in ("members","messages","viewers","posters")}
    fields.update({name:graph() for name in GROUP_GRAPHS})
    fields.update(period=types.StatsDateRangeDays(START, END),
                  top_posters=[types.StatsGroupTopPoster(HUMAN.id,3,12),types.StatsGroupTopPoster(SELF.id,1,2)],
                  top_admins=[types.StatsGroupTopAdmin(HUMAN.id,1,0,0)],
                  top_inviters=[types.StatsGroupTopInviter(SELF.id,2)],
                  users=[HUMAN,SELF])
    return types.stats.MegagroupStats(**{**fields,**patch})


def snapshot(entity, eligible=True, dc=2):
    response = channel_full(entity,"synthetic")
    response.full_chat.can_view_stats = eligible
    response.full_chat.stats_dc = dc
    return response


class StatisticsTests(ContextFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.grant()
        self.client.session = SimpleNamespace(dc_id=2)
        self.client.get_input_entity.side_effect = utils.get_input_peer
        self.client.get_messages.return_value = native_message(CHANNEL)
        self.primary = SimpleNamespace(_connection=SimpleNamespace(_dc_id=2),send=AsyncMock())
        self.client._sender = self.primary
        self.sender = SimpleNamespace(dc_id=4,_connection=SimpleNamespace(_dc_id=4),send=AsyncMock())
        self.client._borrow_exported_sender.return_value = self.sender

    def grant(self, mode="full_management", **fields):
        self.core.accounts["alice"].ai_access = AccountAccess(mode=mode, **fields)

    def respond(self, invoke):
        self.client.side_effect=invoke
        self.primary.send.side_effect=invoke

    def direct(self, response, entity=CHANNEL, eligible=True, dc=2):
        async def invoke(req):
            if isinstance(req, functions.channels.GetFullChannelRequest):
                self.assertEqual(peer_id(req.channel),peer_id(entity))
                return snapshot(entity,eligible,dc)
            return response
        self.respond(invoke)

    async def read(self, method=CHAT, target="channel", **args):
        return await self.call(target,method,**args)

    async def test_provider_eligibility_and_missing_dc_are_not_zero(self):
        for eligible,dc,reason in ((False,None,"provider_statistics_not_available"),
                                    (True,None,"provider_statistics_dc_unavailable")):
            with self.subTest(reason=reason):
                self.client.reset_mock()
                self.direct(None,eligible=eligible,dc=dc)
                r=await self.read()
                self.assertTrue(r["ok"],r)
                v=r["result"]
                self.assertEqual(v["status"],"unavailable")
                self.assertFalse(v["complete"])
                self.assertEqual(v["reason"],reason)
                self.assertNotIn("aggregates",v)
                self.assertEqual(self.client.await_count,1)
                self.client._borrow_exported_sender.assert_not_awaited()
        r=await self.read(target="group")
        self.assertFalse(r["ok"],r)
        self.assertEqual(r["error"]["kind"],"statistics_channel_required")

    async def test_broadcast_native_metrics_and_zero_distinct_from_unavailable(self):
        self.direct(broadcast())
        r=await self.read(graph_names=["growth_graph"],dark=True)
        self.assertTrue(r["ok"],r)
        v=r["result"]
        self.assertEqual(v["status"],"available")
        self.assertTrue(v["complete"])
        self.assertEqual(v["period"],{"min_date":START.isoformat(),"max_date":END.isoformat()})
        self.assertEqual(v["aggregates"]["followers"],{"current":0,"previous":5})
        self.assertEqual(v["enabled_notifications"],{"part":0,"total":0})
        self.assertEqual(v["recent_posts"],[{"message_id":71,"views":0,"forwards":0,"reactions":3}])
        chart=v["graphs"]["growth_graph"]["chart"]
        self.assertEqual(chart["series"][1],{"id":"y0","type":"line","values":[0,5],"name":"Views","color":"blue#112233"})
        self.assertEqual(chart["subchart"],{"show":True,"default_zoom":[0,1]})
        self.assertEqual(v["selected_graphs"],["growth_graph"])
        req=self.primary.send.await_args.args[0]
        self.assertIsInstance(req,functions.stats.GetBroadcastStatsRequest)
        self.assertTrue(req.dark)
        self.assertEqual(peer_id(req.channel),peer_id(CHANNEL))
        self.client._borrow_exported_sender.assert_not_awaited()
        self.assertNotIn(ASYNC,json.dumps(v))
        self.assertNotIn("views_per_story",v["aggregates"])

    async def test_exported_sender_uses_exact_dc_for_initial_async_and_zoom(self):
        native=broadcast(growth_graph=types.StatsGraphAsync(ASYNC),
                         followers_graph=types.StatsGraphError("opaque "+ZOOM))
        self.direct(None,dc=4)
        requests=[]
        async def remote(req):
            requests.append(req)
            if isinstance(req,functions.stats.GetBroadcastStatsRequest):
                self.assertEqual(peer_id(req.channel),peer_id(CHANNEL))
                return native
            self.assertIsInstance(req,functions.stats.LoadAsyncGraphRequest)
            if req.x is None:
                self.assertEqual(req.token,ASYNC)
                return graph(token=ZOOM)
            self.assertEqual(req.token,ZOOM)
            self.assertEqual(req.x,1767225600000)
            return graph()
        self.sender.send.side_effect=remote
        r=await self.read(graph_names=["growth_graph","followers_graph"],
                          zoom_points=[{"graph":"growth_graph","x":1767225600000}],load_async=False)
        self.assertTrue(r["ok"],r)
        v=r["result"]
        self.assertFalse(v["complete"])
        self.assertEqual(v["status"],"partial")
        self.assertEqual(v["stats_dc"],4)
        self.assertEqual(v["graphs"]["growth_graph"]["zoom"][0]["status"],"available")
        self.assertTrue(v["graphs"]["growth_graph"]["zoom_available"])
        self.assertEqual(v["graphs"]["followers_graph"],{"status":"unavailable","reason":"provider_graph_error"})
        self.assertEqual(len(requests),3)
        self.assertEqual(self.client.await_count,1)
        self.client._borrow_exported_sender.assert_awaited_once_with(4)
        self.client._return_exported_sender.assert_awaited_once_with(self.sender)
        self.assertEqual(self.client.session.dc_id,2)
        encoded=json.dumps(v)
        for secret in (ASYNC,ZOOM,"zoom_token","access_hash","unexpected_private_field"):
            self.assertNotIn(secret,encoded)

    async def test_native_migration_uses_actual_dc_without_primary_session_move(self):
        async def invoke(req):
            if isinstance(req,functions.channels.GetFullChannelRequest):
                return snapshot(CHANNEL,dc=2)
            self.assertIsInstance(req,functions.stats.GetBroadcastStatsRequest)
            raise errors.StatsMigrateError(req,capture=4)
        self.respond(invoke)
        self.sender.send.side_effect=[broadcast(growth_graph=types.StatsGraphAsync(ASYNC)),graph()]
        r=await self.read(graph_names=["growth_graph"])
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["stats_dc"],2)
        self.assertEqual(r["result"]["request_dc"],4)
        self.assertEqual(self.client.session.dc_id,2)
        self.client._borrow_exported_sender.assert_awaited_once_with(4)
        self.client._return_exported_sender.assert_awaited_once_with(self.sender)
        self.assertEqual(self.sender.send.await_count,2)
        self.assertIsInstance(self.sender.send.await_args.args[0],functions.stats.LoadAsyncGraphRequest)
        self.sender.send.side_effect=errors.StatsMigrateError(None,capture=2)
        r=await self.read(graph_names=[])
        self.assertFalse(r["ok"],r)
        self.assertEqual(r["error"]["kind"],"statistics_dc_migration_unconfirmed")
        self.assertEqual(self.client._return_exported_sender.await_count,2)
        self.sender.send.side_effect=[broadcast(growth_graph=types.StatsGraphAsync(ASYNC)),
                                      errors.StatsMigrateError(None,capture=5)]
        r=await self.read(graph_names=["growth_graph"])
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["status"],"partial")
        self.assertEqual(r["result"]["graphs"]["growth_graph"]["provider_error"],"StatsMigrateError")
        self.assertEqual(self.client._borrow_exported_sender.await_count,3)
        self.assertEqual(self.client._return_exported_sender.await_count,3)
        self.assertNotIn(ASYNC,json.dumps(r))

    async def test_default_zoom_selection_matches_actual_chat_before_stats_submission(self):
        for target,entity,wrong in (("channel",CHANNEL,"members_graph"),
                                    ("supergroup",SUPERGROUP,"followers_graph")):
            with self.subTest(target=target):
                self.client.reset_mock()
                self.primary.send.reset_mock()
                self.direct(broadcast() if entity is CHANNEL else supergroup(),entity=entity)
                r=await self.read(target=target,zoom_points=[{"graph":wrong,"x":1}])
                self.assertFalse(r["ok"],r)
                self.assertEqual(r["error"]["kind"],"statistics_graph_not_for_peer")
                self.assertEqual(self.client.await_count,1)
                self.primary.send.assert_not_awaited()
                self.client._borrow_exported_sender.assert_not_awaited()

    async def test_valid_default_group_zoom_and_explicit_message_zoom(self):
        cases=[
            ("supergroup",SUPERGROUP,CHAT,{},supergroup(members_graph=graph(token=ZOOM)),"members_graph"),
            ("channel",CHANNEL,MESSAGE,{"message_id":71,"graph_names":["views_graph"]},
             types.stats.MessageStats(graph(token=ZOOM),graph()),"views_graph"),
        ]
        for target,entity,method,args,initial,name in cases:
            with self.subTest(method=method):
                self.primary.send.reset_mock()
                async def invoke(req):
                    if isinstance(req,functions.channels.GetFullChannelRequest):
                        return snapshot(entity)
                    if isinstance(req,functions.stats.LoadAsyncGraphRequest):
                        self.assertEqual((req.token,req.x),(ZOOM,1767225600000))
                        return graph()
                    return initial
                self.respond(invoke)
                r=await self.read(method,target=target,zoom_points=[{"graph":name,"x":1767225600000}],**args)
                self.assertTrue(r["ok"],r)
                self.assertTrue(r["result"]["complete"])
                self.assertEqual(r["result"]["graphs"][name]["zoom"][0]["status"],"available")
                self.assertEqual(self.primary.send.await_count,2)

    async def test_direct_graph_migration_rejection_retains_other_evidence(self):
        native=broadcast(growth_graph=types.StatsGraphAsync(ASYNC),
                         followers_graph=graph(token=ZOOM))
        async def invoke(req):
            if isinstance(req,functions.channels.GetFullChannelRequest):
                return snapshot(CHANNEL)
            if isinstance(req,functions.stats.LoadAsyncGraphRequest):
                raise errors.UserMigrateError(req,capture=4)
            return native
        self.respond(invoke)
        r=await self.read(graph_names=["growth_graph","followers_graph","mute_graph"],
                          zoom_points=[{"graph":"followers_graph","x":1}])
        self.assertTrue(r["ok"],r)
        v=r["result"]
        self.assertFalse(v["complete"])
        self.assertEqual(v["status"],"partial")
        self.assertEqual(v["request_dc"],2)
        self.assertEqual(v["aggregates"]["followers"]["previous"],5)
        self.assertEqual(v["graphs"]["growth_graph"]["provider_error"],"UserMigrateError")
        self.assertEqual(v["graphs"]["followers_graph"]["status"],"available")
        self.assertEqual(v["graphs"]["followers_graph"]["zoom"][0]["provider_error"],"UserMigrateError")
        self.assertEqual(v["graphs"]["mute_graph"]["status"],"available")
        self.assertEqual(self.primary.send.await_count,3)
        self.assertEqual(self.client.await_count,1)
        self.assertEqual(self.client.session.dc_id,2)
        self.client._borrow_exported_sender.assert_not_awaited()
        self.client._switch_dc.assert_not_awaited()
        self.assertNotIn(ASYNC,json.dumps(r))
        self.assertNotIn(ZOOM,json.dumps(r))

    async def test_direct_sender_rejects_changed_resolved_channel(self):
        self.direct(broadcast())
        self.client.get_input_entity.return_value=utils.get_input_peer(OTHER_CHANNEL)
        self.client.get_input_entity.side_effect=None
        r=await self.read(graph_names=[])
        self.assertEqual(r["error"]["kind"],"statistics_request_identity_mismatch")
        self.primary.send.assert_not_awaited()
        self.client._borrow_exported_sender.assert_not_awaited()

    async def test_direct_route_changes_during_resolution_or_native_response(self):
        for phase in ("resolve","response","error"):
            with self.subTest(phase=phase):
                self.client.session.dc_id=2
                self.primary._connection._dc_id=2
                self.primary.send.reset_mock()
                self.direct(broadcast(growth_graph=types.StatsGraphAsync(ASYNC)))
                async def resolve(entity):
                    if phase=="resolve":
                        self.client.session.dc_id=4
                    return utils.get_input_peer(entity)
                self.client.get_input_entity.side_effect=resolve
                async def send(req):
                    self.primary._connection._dc_id=4
                    if phase=="error":
                        raise errors.UserMigrateError(req,capture=4)
                    return broadcast(growth_graph=types.StatsGraphAsync(ASYNC))
                self.primary.send.side_effect=send
                r=await self.read(graph_names=["growth_graph"])
                self.assertFalse(r["ok"],r)
                self.assertEqual(r["error"]["kind"],"statistics_dc_context_changed")
                self.assertEqual(r["error"]["request_dc"],2)
                self.assertEqual(self.primary.send.await_count,0 if phase=="resolve" else 1)
                self.client._borrow_exported_sender.assert_not_awaited()

    async def test_exported_sender_dc_mismatch_returns_sender_without_dispatch(self):
        self.direct(None,dc=4)
        self.sender._connection._dc_id=5
        r=await self.read(graph_names=[])
        self.assertEqual(r["error"]["kind"],"statistics_dc_context_changed")
        self.sender.send.assert_not_awaited()
        self.client._return_exported_sender.assert_awaited_once_with(self.sender)

    async def test_exported_sender_rejects_changed_resolved_channel(self):
        self.direct(None,dc=4)
        self.client.get_input_entity.return_value=utils.get_input_peer(OTHER_CHANNEL)
        self.client.get_input_entity.side_effect=None
        r=await self.read(graph_names=[])
        self.assertEqual(r["error"]["kind"],"statistics_request_identity_mismatch")
        self.sender.send.assert_not_awaited()
        self.client._return_exported_sender.assert_awaited_once_with(self.sender)

    async def test_all_graphs_and_multiple_zoom_points_are_not_arbitrarily_capped(self):
        # The native chart syntax allows different numerical series. Preserve
        # provider data even above the documented minimum supported capacity.
        payload={"columns":[["x",1,2]]+[[str(i),i,i+1] for i in range(60)],
                 "types":{"x":"x",**{str(i):"area" for i in range(60)}},
                 "stacked":True,"percentage":True}
        native=broadcast(growth_graph=graph(token=ZOOM,payload=payload))
        async def invoke(req):
            if isinstance(req,functions.channels.GetFullChannelRequest):
                return snapshot(CHANNEL)
            if isinstance(req,functions.stats.LoadAsyncGraphRequest):
                self.assertEqual(req.token,ZOOM)
                return graph()
            return native
        self.respond(invoke)
        r=await self.read(zoom_points=[{"graph":"growth_graph","x":x} for x in (1,2)])
        self.assertTrue(r["ok"],r)
        v=r["result"]
        self.assertEqual(tuple(v["graphs"]),BROADCAST_GRAPHS)
        self.assertTrue(v["complete"])
        self.assertEqual(len(v["graphs"]["growth_graph"]["chart"]["series"]),61)
        self.assertEqual([v["x"] for v in v["graphs"]["growth_graph"]["zoom"]],[1,2])
        self.assertEqual(self.client.await_count,1)
        self.assertEqual(self.primary.send.await_count,3)
        self.assertNotIn(ZOOM,json.dumps(r))
        r=await self.read(graph_names=["members_graph"])
        self.assertEqual(r["error"]["kind"],"statistics_graph_not_for_peer")

    async def test_graph_metadata_cannot_echo_known_token(self):
        payload={"columns":[["x",1],["y",2]],"types":{"x":"x","y":"line"},
                 "names":{"y":"Views " + ZOOM + " https://example.invalid/" + ASYNC + "/SyntheticUnselected"},
                 "colors":{"y":"blue#112233"}}
        native=broadcast(growth_graph=types.StatsGraphAsync(ASYNC),
                         followers_graph=graph(payload={"columns":[["x",1],[ASYNC,2]],
                                                        "types":{"x":"x",ASYNC:"line"}}),
                         mute_graph=types.StatsGraphAsync("SyntheticUnselected"))
        async def invoke(req):
            if isinstance(req,functions.channels.GetFullChannelRequest):
                return snapshot(CHANNEL)
            if isinstance(req,functions.stats.LoadAsyncGraphRequest):
                return graph(token=ZOOM,payload=payload)
            return native
        self.respond(invoke)
        r=await self.read(graph_names=["growth_graph","followers_graph"])
        self.assertTrue(r["ok"],r)
        v=r["result"]
        self.assertNotIn(ASYNC,json.dumps(v))
        self.assertNotIn(ZOOM,json.dumps(v))
        self.assertNotIn("SyntheticUnselected",json.dumps(v))
        self.assertEqual(v["graphs"]["growth_graph"]["chart"]["series"][1]["name"],
                         "Views [redacted credential] https://example.invalid/[redacted credential]/[redacted credential]")
        self.assertEqual(v["graphs"]["followers_graph"],{"status":"unavailable","reason":"graph_metadata_unconfirmed"})
        self.assertEqual(v["status"],"partial")
        self.assertEqual(v["aggregates"]["followers"]["current"],0)

    async def test_graph_tokens_do_not_enter_retained_scenario(self):
        async def invoke(req):
            if isinstance(req,functions.channels.GetFullChannelRequest):
                return snapshot(CHANNEL)
            if isinstance(req,functions.stats.LoadAsyncGraphRequest):
                return graph(token=ZOOM) if req.x is None else types.StatsGraphError(ZOOM)
            return broadcast(growth_graph=types.StatsGraphAsync(ASYNC))
        self.respond(invoke)
        plan={"run_id":"statistics-graph","steps":[{"id":"stats","action":CHAT,"scope":SCOPE,
              "args":{"graph_names":["growth_graph"],"zoom_points":[{"graph":"growth_graph","x":1}]}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        v=r["steps"][0]["response"]["result"]
        self.assertEqual(v["status"],"partial")
        self.assertEqual(v["graphs"]["growth_graph"]["zoom"][0]["reason"],"provider_graph_error")
        record=self.core.journal.db.execute("SELECT record FROM scenario_steps WHERE run_id=?", (plan["run_id"],)).fetchone()[0]
        for secret in (ASYNC,ZOOM,"zoom_token"):
            self.assertNotIn(secret,json.dumps(r))
            self.assertNotIn(secret,record)
        self.assertEqual(await self.core.dispatch("scenario_status",{"run_id":plan["run_id"]}),r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)

    async def test_deferred_malformed_and_native_graph_rejection_preserve_aggregates(self):
        invalid=graph(payload={"columns":[["x",1],["y",float("nan")]],"types":{"x":"x","y":"line"}})
        v=broadcast(growth_graph=types.StatsGraphAsync(ASYNC),followers_graph=invalid,
                    mute_graph=types.StatsGraphAsync("another"))
        self.direct(v)
        r=await self.read(graph_names=["growth_graph","followers_graph"],load_async=False)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["graphs"],{
            "growth_graph":{"status":"deferred"},
            "followers_graph":{"status":"unavailable","reason":"graph_data_unconfirmed"}})
        self.assertEqual(r["result"]["aggregates"]["followers"]["current"],0)
        self.assertEqual(self.client.await_count,1)
        self.primary.send.assert_awaited_once()
        async def invoke(req):
            if isinstance(req,functions.channels.GetFullChannelRequest):
                return snapshot(CHANNEL)
            if isinstance(req,functions.stats.LoadAsyncGraphRequest):
                raise errors.BadRequestError(request=req,message=ASYNC,code=400)
            return v
        self.respond(invoke)
        r=await self.read(graph_names=["growth_graph","followers_graph","mute_graph"])
        self.assertTrue(r["ok"],r)
        g=r["result"]["graphs"]["growth_graph"]
        self.assertEqual(g["reason"],"provider_graph_rejected")
        self.assertEqual(g["provider_code"],400)
        self.assertNotIn(ASYNC,json.dumps(r))

    async def test_message_exact_identity_and_native_contract(self):
        self.direct(types.stats.MessageStats(graph(),graph()))
        r=await self.read(MESSAGE,message_id=71,graph_names=["views_graph"])
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["message_id"],71)
        self.assertEqual(r["result"]["kind"],"message")
        self.assertNotIn("period",r["result"])
        req=self.primary.send.await_args.args[0]
        self.assertIsInstance(req,functions.stats.GetMessageStatsRequest)
        self.assertEqual(req.msg_id,71)
        self.assertEqual(peer_id(req.channel),peer_id(CHANNEL))
        self.client.get_messages.assert_awaited_once_with(CHANNEL,ids=71)
        for wrong in (native_message(OTHER_CHANNEL),native_message(CHANNEL,mid=72),types.MessageEmpty(71,None),None):
            self.client.reset_mock()
            self.client.get_messages.return_value=wrong
            r=await self.read(MESSAGE,message_id=71)
            self.assertEqual(r["error"]["kind"],"statistics_message_identity_mismatch")
            self.assertEqual(self.client.await_count,1)

    async def test_supergroup_leaders_grant_and_retention(self):
        self.direct(supergroup(),entity=SUPERGROUP)
        r=await self.read(target="supergroup",graph_names=[])
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["complete"])
        self.assertEqual(r["result"]["kind"],"supergroup")
        self.assertEqual(r["result"]["leaders"]["top_posters"][0],
                         {"participant_id":HUMAN.id,"messages":3,"avg_chars":12})
        self.assertEqual(r["result"]["graphs"],{})
        self.assertIsInstance(self.primary.send.await_args.args[0],functions.stats.GetMegagroupStatsRequest)
        plan={"run_id":"stats-retained","steps":[{"id":"stats","action":CHAT,
                 "scope":{**SCOPE,"target":"supergroup"},"args":{"graph_names":[]}}]}
        retained=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(retained["ok"],retained)
        self.grant("custom_access",methods=[CHAT,"scenario_status"],peer_ids=[peer_id(SUPERGROUP),SELF.id])
        limited=await self.read(target="supergroup",graph_names=[])
        self.assertTrue(limited["ok"],limited)
        v=limited["result"]
        self.assertEqual(v["status"],"partial")
        self.assertTrue(v["peer_selection_partial"])
        self.assertFalse(v["complete"])
        self.assertEqual(v["leaders"]["top_admins"],[])
        self.assertEqual(v["leaders"]["top_posters"],[{"participant_id":SELF.id,"messages":1,"avg_chars":2}])
        denied=await self.core.dispatch("scenario_status",{"run_id":"stats-retained"})
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.grant("custom_access",methods=["scenario_status"],peer_ids=[peer_id(SUPERGROUP),HUMAN.id,SELF.id])
        denied=await self.core.dispatch("scenario_status",{"run_id":"stats-retained"})
        self.assertEqual(denied["error"]["kind"],"authority_method_denied")
        self.grant("read_only")
        self.assertEqual(await self.core.dispatch("scenario_status",{"run_id":"stats-retained"}),retained)
        self.assertNotIn("access_hash",json.dumps(retained))

    async def test_native_rejection_wrong_constructor_and_context_recheck(self):
        self.direct(None,dc=4)
        self.sender.send.side_effect=errors.ChatAdminRequiredError(None)
        r=await self.read(graph_names=[])
        self.assertFalse(r["ok"],r)
        self.assertEqual(r["error"]["provider_error"],"ChatAdminRequiredError")
        self.client._return_exported_sender.assert_awaited_once_with(self.sender)
        self.sender.send.side_effect=None
        self.sender.send.return_value=types.stats.MessageStats(graph(),graph())
        r=await self.read()
        self.assertEqual(r["error"]["kind"],"statistics_response_unconfirmed")
        async def revoke(req):
            self.grant("custom_access",methods=["chat_inspect"],peer_ids=[peer_id(CHANNEL)])
            return broadcast(growth_graph=types.StatsGraphAsync(ASYNC))
        self.sender.send.side_effect=revoke
        self.sender.send.reset_mock()
        r=await self.read(graph_names=["growth_graph"])
        self.assertEqual(r["error"]["kind"],"authority_method_denied")
        self.sender.send.assert_awaited_once()
        self.assertEqual(self.client._return_exported_sender.await_count,3)

    async def test_related_scope_denied_before_provider_and_wrong_chat_identity(self):
        self.grant("custom_access",methods=[CHAT],peer_ids=[peer_id(OTHER_CHANNEL)])
        r=await self.read()
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.client.assert_not_awaited()
        self.grant()
        self.client.return_value=snapshot(OTHER_CHANNEL)
        r=await self.read()
        self.assertEqual(r["error"]["kind"],"chat_readback_identity_mismatch")
        self.assertEqual(self.client.await_count,1)

    async def test_invalid_native_identity_and_aggregate_do_not_certify_success(self):
        for value,kind in ((broadcast(followers=types.StatsAbsValueAndPrev(float("inf"),0)),
                            "statistics_aggregate_unconfirmed"),
                           (broadcast(period=types.StatsDateRangeDays(END,START)),
                            "statistics_period_unconfirmed"),
                           (broadcast(recent_posts_interactions=[types.PostInteractionCountersMessage(1,0,0,0)]*2),
                            "statistics_message_identity_unconfirmed")):
            self.direct(value)
            r=await self.read(graph_names=[])
            self.assertEqual(r["error"]["kind"],kind)
        self.direct(supergroup(top_posters=[types.StatsGroupTopPoster(0,1,2)]),entity=SUPERGROUP)
        r=await self.read(target="supergroup",graph_names=[])
        self.assertEqual(r["error"]["kind"],"statistics_leader_identity_unconfirmed")

    async def test_malformed_chart_shapes_and_empty_data(self):
        cases=[
            {"columns":[["x",1],["x",2]],"types":{"x":"x"}},
            {"columns":[["x",1],["y",1,2]],"types":{"x":"x","y":"line"}},
            {"columns":[["x",1],["y",1]],"types":{"x":"x"}},
            {"columns":[["x",1],["y",1]],"types":{"x":"line","y":"line"}},
            {"columns":[["x",True],["y",1]],"types":{"x":"x","y":"line"}},
            {"columns":[["x",1],["y",1]],"types":{"x":"x","y":"line"},"subchart":{"defaultZoom":[2,1]}},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                self.direct(broadcast(growth_graph=graph(payload=payload)))
                r=await self.read(graph_names=["growth_graph"])
                self.assertTrue(r["ok"],r)
                self.assertEqual(r["result"]["status"],"partial")
                self.assertEqual(r["result"]["graphs"]["growth_graph"]["reason"],"graph_data_unconfirmed")
        duplicate=types.StatsGraph(types.DataJSON('{"columns":[],"columns":[["x",1],["y",2]],"types":{"x":"x","y":"line"}}'))
        self.direct(broadcast(growth_graph=duplicate))
        r=await self.read(graph_names=["growth_graph"])
        self.assertEqual(r["result"]["graphs"]["growth_graph"]["reason"],"graph_data_unconfirmed")
        empty=graph(payload={"columns":[["x"],["y"]],"types":{"x":"x","y":"line"}})
        self.direct(broadcast(growth_graph=empty))
        r=await self.read(graph_names=["growth_graph"])
        self.assertTrue(r["result"]["complete"])
        self.assertEqual(r["result"]["graphs"]["growth_graph"]["chart"]["series"][1]["values"],[])

    async def test_actual_private_rest_cli_and_mcp(self):
        import uvicorn
        from mcp.client import Client
        from telyx.local_api import PrivateSocket, api_app, request
        from telyx.mcp_adapter import make_mcp

        async def invoke(req):
            if isinstance(req,functions.channels.GetFullChannelRequest):
                return snapshot(CHANNEL)
            if isinstance(req,functions.stats.GetMessageStatsRequest):
                return types.stats.MessageStats(graph(),graph())
            return broadcast()
        self.respond(invoke)
        payloads={CHAT:{**SCOPE,"graph_names":["growth_graph"]},
                  MESSAGE:{**SCOPE,"message_id":71,"graph_names":["views_graph"]}}
        expected={name:await self.core.dispatch(name,payload) for name,payload in payloads.items()}
        self.assertTrue(all(r["ok"] for r in expected.values()),expected)
        listener=PrivateSocket(self.state/"api.sock")
        server=uvicorn.Server(uvicorn.Config(api_app(self.core),log_level="critical",lifespan="off"))
        task=asyncio.create_task(server.serve(sockets=[listener.sock]))
        process=None
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    self.assertFalse(task.done())
                    await asyncio.sleep(.02)
            async with Client(make_mcp(self.state)) as client:
                for method,payload in payloads.items():
                    self.assertEqual(await request(self.state,method,payload),expected[method])
                    result=await client.call_tool("telyx_"+method,payload)
                    self.assertFalse(result.is_error)
                    self.assertEqual(result.structured_content,expected[method])
                    process=await asyncio.create_subprocess_exec(sys.executable,"-m","telyx.cli","--state",
                        str(self.state),"call",method,stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                    out,err=await asyncio.wait_for(process.communicate(json.dumps(payload).encode()),10)
                    self.assertEqual(process.returncode,0,err)
                    self.assertEqual(json.loads(out),expected[method])
        finally:
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            server.should_exit=True
            try:
                await asyncio.wait_for(task,10)
            finally:
                listener.close()


class StatisticsContractTests(unittest.IsolatedAsyncioTestCase):
    def test_typed_selection_and_native_bounds(self):
        for method in (CHAT,MESSAGE):
            spec=CORE_METHODS[method]
            self.assertEqual(spec.effect,"read")
            self.assertTrue(spec.scenario and spec.account_wide and method in CHAT_ACTIONS)
        for payload in ({"graph_names":["unknown"]},{"graph_names":["growth_graph"]*2},
                        {"graph_names":[],"zoom_points":[{"graph":"growth_graph","x":0}]},
                        {"zoom_points":[{"graph":"growth_graph","x":1}]*2},
                        {"zoom_points":[{"graph":"growth_graph","x":2**63}]},
                        {"zoom_token":"secret"}):
            with self.subTest(payload=payload),self.assertRaises(ValidationError):
                ChatStatisticsRead.model_validate({**SCOPE,**payload})
        for mid in (0,2**31,True):
            with self.subTest(mid=mid),self.assertRaises(ValidationError):
                MessageStatisticsRead.model_validate({**SCOPE,"message_id":mid})
        with self.assertRaises(ValidationError):
            MessageStatisticsRead.model_validate({**SCOPE,"message_id":1,"graph_names":["growth_graph"]})

    async def test_primary_graph_rpc_cannot_trigger_sdk_session_migration(self):
        # Actual SDK __call__/_call; in-memory session and sender only.
        from telethon import TelegramClient
        from telethon.sessions import MemorySession
        client=TelegramClient(MemorySession(),1,"synthetic",request_retries=1,
                              raise_last_call_error=True)
        client.session.set_dc(2,"127.0.0.1",443)
        sender=SimpleNamespace(_connection=SimpleNamespace(_dc_id=2),send=AsyncMock())
        client._sender=sender
        client._borrow_exported_sender=AsyncMock()
        async def switch(dc):
            client.session.set_dc(dc,"127.0.0.1",443)
            sender._connection._dc_id=dc
        client._switch_dc=AsyncMock(side_effect=switch)
        initial=functions.stats.GetMessageStatsRequest(utils.get_input_channel(CHANNEL),71)
        rpc=functions.stats.LoadAsyncGraphRequest(ASYNC)
        response=types.stats.MessageStats(types.StatsGraphAsync(ASYNC),graph())
        sender.send.side_effect=[response,errors.UserMigrateError(rpc,capture=4),graph()]
        async with _stats_transport(client,2,lambda:None) as call:
            self.assertIs(await call(initial),response)
            with self.assertRaises(errors.UserMigrateError):
                await call(rpc)
        client._switch_dc.assert_not_awaited()
        client._borrow_exported_sender.assert_not_awaited()
        self.assertEqual([v.args[0] for v in sender.send.await_args_list],[initial,rpc])
        self.assertEqual(client.session.dc_id,2)

    async def test_direct_route_change_between_graph_calls_prevents_submission(self):
        from telyx.config import TelyxError
        for changed in ("session_dc","session_object","sender","connection_dc","disconnected"):
            with self.subTest(changed=changed):
                client=AsyncMock()
                client.session=SimpleNamespace(dc_id=2)
                client.get_input_entity.side_effect=utils.get_input_peer
                sender=SimpleNamespace(_connection=SimpleNamespace(_dc_id=2),send=AsyncMock())
                client._sender=sender
                response=types.stats.MessageStats(types.StatsGraphAsync(ASYNC),graph())
                sender.send.return_value=response
                initial=functions.stats.GetMessageStatsRequest(utils.get_input_channel(CHANNEL),71)
                async with _stats_transport(client,2,lambda:None) as call:
                    self.assertIs(await call(initial),response)
                    if changed=="session_dc":
                        client.session.dc_id=4
                    elif changed=="session_object":
                        client.session=SimpleNamespace(dc_id=2)
                    elif changed=="sender":
                        client._sender=SimpleNamespace(_connection=SimpleNamespace(_dc_id=2),send=AsyncMock())
                    elif changed=="connection_dc":
                        sender._connection._dc_id=4
                    else:
                        sender._connection=None
                    with self.assertRaises(TelyxError) as error:
                        await call(functions.stats.LoadAsyncGraphRequest(ASYNC))
                    self.assertEqual(error.exception.details["kind"],"statistics_dc_context_changed")
                sender.send.assert_awaited_once_with(initial)
                client.assert_not_awaited()
                client._borrow_exported_sender.assert_not_awaited()

    async def test_sender_return_on_cancellation_and_failed_context(self):
        client=AsyncMock()
        client.session=SimpleNamespace(dc_id=2)
        sender=SimpleNamespace(dc_id=4,_connection=SimpleNamespace(_dc_id=4),send=AsyncMock())
        client._borrow_exported_sender.return_value=sender
        started=asyncio.Event()
        async def pending(req):
            started.set()
            await asyncio.Future()
        sender.send.side_effect=pending
        async def run():
            async with _stats_transport(client,4,lambda:None) as call:
                await call(functions.stats.LoadAsyncGraphRequest(ASYNC))
        task=asyncio.create_task(run())
        await asyncio.wait_for(started.wait(),2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        client._return_exported_sender.assert_awaited_once_with(sender)
        from telyx.config import TelyxError
        count=0
        def verify():
            nonlocal count
            count+=1
            if count==2:
                raise TelyxError("account_identity_changed")
        with self.assertRaises(TelyxError):
            async with _stats_transport(client,4,verify):
                self.fail("stale account context")
        self.assertEqual(client._return_exported_sender.await_count,2)
