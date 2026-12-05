# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native recent-action identity, projection, pagination and authority."""
import json
import unittest
from datetime import datetime, timezone
from inspect import signature
from types import SimpleNamespace

from telethon import errors, functions, types
from pydantic import ValidationError

from telyx.config import AccountAccess
from telyx.models import ChatAdminLogList, CORE_METHODS, CHAT_ACTIONS
from telyx.native_admin_log import project_event
from telyx.peers import describe_peer, peer_id
from fixture_peers import ContextFixture, CHANNEL, SUPERGROUP, OTHER_CHANNEL, HUMAN, SELF, native_message

DATE = datetime(2026, 1, 1, tzinfo=timezone.utc)
METHOD = "chat_admin_log_list"
SCOPE = {"network": "main", "account": "alice", "target": "channel"}
T = types


def action(name, *args, **kwargs):
    return getattr(T, "ChannelAdminLogEventAction" + name)(*args, **kwargs)


def event(eid, detail=None, actor=101):
    return T.ChannelAdminLogEvent(eid, DATE, actor, detail or action("ChangeTitle", "before", "after"))


def page(*events):
    return T.channels.AdminLogResults(list(events), [], [])


class AdminLogTests(ContextFixture, unittest.IsolatedAsyncioTestCase):
    def grant(self, mode="full_management", **fields):
        self.core.accounts["alice"].ai_access = AccountAccess(mode=mode, **fields)

    async def read(self, **fields):
        return await self.call("channel", METHOD, **fields)

    async def test_native_filters_exact_admins_and_history(self):
        self.grant()
        old = native_message(CHANNEL, mid=71, sender=T.PeerUser(HUMAN.id), text="old")
        new = native_message(CHANNEL, mid=71, sender=T.PeerUser(HUMAN.id), text="new")
        old.entities = [T.MessageEntityBold(0, 3)]
        old.date = new.date = DATE
        new.edit_date = DATE
        old.noforwards = True
        deleted = native_message(CHANNEL, mid=72, sender=T.PeerUser(HUMAN.id), text="deleted")
        deleted.date = DATE
        old.fwd_from = T.MessageFwdHeader(DATE, from_id=T.PeerChannel(OTHER_CHANNEL.id))
        async def native(req):
            self.assertIsInstance(req, functions.channels.GetAdminLogRequest)
            self.assertEqual(peer_id(req.channel), peer_id(CHANNEL))
            self.assertEqual((req.q, req.max_id, req.min_id, req.limit), ("old", 100, 10, 5))
            self.assertTrue(req.events_filter.edit)
            self.assertTrue(req.events_filter.delete)
            self.assertFalse(req.events_filter.send)
            self.assertEqual(peer_id(req.admins[0]), HUMAN.id)
            self.assertIsInstance(req.admins[1], T.InputUserSelf)
            return page(event(98, action("DeleteMessage", deleted), HUMAN.id),
                        event(99, action("EditMessage", old, new), SELF.id))
        self.client.side_effect = native
        response = await self.read(query="old", filters=["edit", "delete"], admin_ids=[HUMAN.id, SELF.id],
                                   before_id=100, after_id=10, limit=5)
        self.assertTrue(response["ok"], response)
        result = response["result"]
        self.assertEqual([r["event_id"] for r in result["events"]], [99, 98])
        self.assertTrue(result["complete"])
        self.assertIsNone(result["next_before_id"])
        first, second = result["events"]
        self.assertEqual(first["actor_id"], SELF.id)
        self.assertEqual(first["date"], DATE.isoformat())
        self.assertEqual(first["details"]["before"]["text"], "old")
        self.assertEqual(first["details"]["after"]["text"], "new")
        self.assertTrue(first["details"]["before"]["protected_content"])
        self.assertEqual(first["details"]["before"]["entities"][0]["kind"], "MessageEntityBold")
        self.assertEqual(set(first["related_peer_ids"]), {SELF.id, HUMAN.id, peer_id(OTHER_CHANNEL)})
        self.assertEqual(second["details"]["message"]["text"], "deleted")
        for forbidden in ("access_hash", "file_reference", "callback_key", "button_key"):
            self.assertNotIn(forbidden, json.dumps(result))

    async def test_native_window_and_exclusive_continuation(self):
        self.grant()
        calls = []
        rows = [event(n) for n in range(250, 0, -1)]
        async def native(req):
            calls.append((req.max_id, req.min_id, req.limit))
            selected = [e for e in rows if (not req.max_id or e.id < req.max_id) and e.id > req.min_id]
            return page(*selected[:req.limit])
        self.client.side_effect = native
        first = await self.read(limit=201, after_id=1)
        self.assertTrue(first["ok"], first)
        self.assertEqual(calls, [(0, 1, 100), (151, 1, 100), (51, 1, 1)])
        self.assertEqual(len(first["result"]["events"]), 201)
        self.assertFalse(first["result"]["complete"])
        self.assertEqual(first["result"]["next_before_id"], 50)
        rest = await self.read(limit=100, after_id=1, before_id=50)
        self.assertTrue(rest["ok"], rest)
        self.assertEqual([r["event_id"] for r in rest["result"]["events"]], list(range(49, 1, -1)))
        self.assertTrue(rest["result"]["complete"])
        self.assertIsNone(rest["result"]["next_before_id"])

    async def test_page_and_selected_admin_mismatch(self):
        self.grant()
        cases = [
            (page(event(10), event(10)), {"limit": 2}, "duplicate_event"),
            (page(event(10)), {"before_id": 10}, "before_bound_not_honored"),
            (page(event(10)), {"after_id": 10}, "after_bound_not_honored"),
            (page(event(10), event(9)), {"limit": 1}, "native_window_exceeded"),
            (page(event(10, actor=101)), {"admin_ids": [HUMAN.id]}, "admin_filter_not_honored"),
        ]
        for response, params, reason in cases:
            with self.subTest(params=params):
                self.client.return_value = response
                result = await self.read(**params)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["error"]["kind"], "admin_log_page_unconfirmed")
                self.assertEqual(result["error"]["reason"], reason)
        self.client.return_value = page(event(2))
        # A duplicate across windows is a boundary violation too.
        self.client.side_effect = [page(*(event(i) for i in range(110, 10, -1))), page(event(11))]
        result = await self.read(limit=101)
        self.assertEqual(result["error"]["kind"], "admin_log_page_unconfirmed")
        self.assertEqual(result["error"]["reason"], "duplicate_event")

    async def test_wrong_snapshot_and_provider_denial(self):
        self.grant()
        wrong = native_message(OTHER_CHANNEL, mid=5)
        self.client.return_value = page(event(10, action("DeleteMessage", wrong)))
        result = await self.read()
        self.assertEqual(result["error"]["kind"], "admin_log_message_identity_mismatch")
        self.client.return_value = page(event(10, action("EditMessage",
            native_message(CHANNEL, mid=5), native_message(CHANNEL, mid=6))))
        result = await self.read()
        self.assertEqual(result["error"]["kind"], "admin_log_message_identity_mismatch")
        self.client.side_effect = errors.ChatAdminRequiredError(None)
        result = await self.read()
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["provider_error"], "ChatAdminRequiredError")
        calls = self.client.await_count
        result = await self.call("group", METHOD)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["kind"], "admin_log_channel_required")
        self.assertEqual(self.client.await_count, calls)

    async def test_scope_and_hidden_page_preserve_cursor(self):
        self.grant("custom_access", methods=[METHOD], peer_ids=[peer_id(CHANNEL), SELF.id])
        # Out-of-grant explicitly selected admin must not reach the provider.
        result = await self.read(admin_ids=[HUMAN.id])
        self.assertEqual(result["error"]["kind"], "authority_peer_denied")
        self.client.assert_not_awaited()
        self.client.get_entity.assert_not_awaited()
        msg = native_message(CHANNEL, mid=5, sender=T.PeerUser(SELF.id), text="private historical")
        msg.entities = [T.MessageEntityMentionName(0, 7, HUMAN.id)]
        self.client.return_value = page(event(10, action("DeleteMessage", msg)))
        result = await self.read(limit=1)
        self.assertTrue(result["ok"], result)
        value = result["result"]
        self.assertEqual(value["events"], [])
        self.assertTrue(value["peer_selection_partial"])
        self.assertFalse(value["complete"])
        self.assertEqual(value["next_before_id"], 10)
        self.assertNotIn("private historical", json.dumps(result))
        self.client.return_value = page(event(9))
        result = await self.read(before_id=10, limit=2)
        self.assertEqual([r["event_id"] for r in result["result"]["events"]], [9])
        self.grant("custom_access", methods=["chat_inspect"], peer_ids=[peer_id(CHANNEL)])
        result = await self.read()
        self.assertEqual(result["error"]["kind"], "authority_method_denied")

    async def test_context_recheck_and_scenario_retained_authority(self):
        self.grant()
        msg = native_message(CHANNEL, mid=5, sender=T.PeerUser(HUMAN.id))
        self.client.return_value = page(event(10, action("DeleteMessage", msg)))
        plan = {"run_id": "admin-log", "steps": [{"id": "log", "action": METHOD, "scope": SCOPE, "args": {}}]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][0]["response"]["result"]["events"][0]["event_id"], 10)
        self.grant("custom_access", methods=["scenario_status", METHOD], peer_ids=[peer_id(CHANNEL), SELF.id])
        denied = await self.core.dispatch("scenario_status", {"run_id": "admin-log"})
        self.assertEqual(denied["error"]["kind"], "authority_peer_denied")
        self.grant("custom_access", methods=["scenario_status"], peer_ids=[peer_id(CHANNEL), SELF.id, HUMAN.id])
        denied = await self.core.dispatch("scenario_status", {"run_id": "admin-log"})
        self.assertEqual(denied["error"]["kind"], "authority_method_denied")
        self.grant("read_only")
        retained = await self.core.dispatch("scenario_status", {"run_id": "admin-log"})
        self.assertTrue(retained["ok"], retained)
        async def changed(req):
            self.grant("custom_access", methods=["chat_inspect"], peer_ids=[peer_id(CHANNEL)])
            return page(event(10))
        self.client.side_effect = changed
        result = await self.read()
        self.assertEqual(result["error"]["kind"], "authority_method_denied")

    async def test_short_private_invite_never_changes_structure(self):
        self.grant()
        # Provider hashes are opaque, not subject to a guessed length.
        invite = T.ChatInviteExported("https://t.me/+a", SELF.id, DATE, title="a")
        self.client.return_value = page(event(2, action("ExportedInviteRevoke", invite)),
                                        event(1, action("ChangeTitle", "a", "old")))
        result = await self.read()
        self.assertTrue(result["ok"], result)
        rows = result["result"]["events"]
        from telyx.native_invites import invite_ref
        self.assertEqual(rows[0]["action"], "ChannelAdminLogEventActionExportedInviteRevoke")
        self.assertEqual(rows[0]["details"]["invite"]["invite_ref"], invite_ref(invite))
        self.assertEqual(rows[1]["details"]["before"], "[redacted credential]")

    async def test_filtered_history_redacts_private_links_without_invitation_event(self):
        self.grant()
        # These are distinct provider windows: no structured invitation
        # action is available to either historical-message projection.
        public = "https://t.me/public_channel/5"
        old = native_message(CHANNEL, mid=7, sender=T.PeerUser(HUMAN.id),
                             text="See (https://t.me/+SyntheticBefore), " + public)
        new = native_message(CHANNEL, mid=7, sender=T.PeerUser(HUMAN.id),
                             text="New telegram.me/joinchat/SyntheticAfter and tg://join?invite=SyntheticDeep")
        old.entities = [T.MessageEntityBold(0, 3)]
        new.entities = [T.MessageEntityBold(0, 3)]
        hidden = "https://telegram.dog/+SyntheticHidden"
        deleted = native_message(CHANNEL, mid=8, sender=T.PeerUser(HUMAN.id),
                                 text="Link " + public)
        deleted.entities = [T.MessageEntityTextUrl(0, 4, hidden)]
        # Retain the exact entity span even if the provider includes a
        # neighboring prose delimiter in it.
        quote = "t.me/+SyntheticQuote)"
        deleted.reply_to = T.MessageReplyHeader(reply_to_msg_id=6,
            quote_text=quote, quote_entities=[T.MessageEntityUrl(0, len(quote))])
        async def native(req):
            self.assertTrue(req.events_filter.edit and req.events_filter.delete)
            self.assertFalse(req.events_filter.invites)
            self.assertEqual(req.min_id, 10)
            if req.max_id == 20:
                return page(event(19, action("EditMessage", old, new)))
            self.assertEqual(req.max_id, 19)
            return page(event(18, action("DeleteMessage", deleted)))
        self.client.side_effect = native
        first = await self.read(filters=["edit","delete"], before_id=20, after_id=10, limit=1)
        self.assertTrue(first["ok"], first)
        result = first["result"]
        row = result["events"][0]
        self.assertEqual(row["action"], "ChannelAdminLogEventActionEditMessage")
        self.assertEqual(row["event_id"], 19)
        self.assertEqual(result["next_before_id"], 19)
        self.assertFalse(result["complete"])
        self.assertIn(HUMAN.id, row["related_peer_ids"])
        before, after = row["details"]["before"], row["details"]["after"]
        self.assertEqual(before["text"], "See (https://t.me/+[redacted credential]), " + public)
        self.assertEqual(after["text"], "New telegram.me/joinchat/[redacted credential] and tg://join?invite=[redacted credential]")
        self.assertEqual(before["entity_offsets"], "original_telegram_utf16_text_redacted")
        self.assertEqual(after["entity_offsets"], "original_telegram_utf16_text_redacted")
        second = await self.read(filters=["edit","delete"], before_id=result["next_before_id"], after_id=10, limit=2)
        self.assertTrue(second["ok"], second)
        self.assertTrue(second["result"]["complete"])
        self.assertIsNone(second["result"]["next_before_id"])
        row = second["result"]["events"][0]
        self.assertEqual(row["event_id"], 18)
        message = row["details"]["message"]
        self.assertEqual(message["text"], "Link " + public)
        self.assertEqual(message["entity_offsets"], "telegram_utf16")
        self.assertEqual(message["entities"][0]["url"], "https://telegram.dog/+[redacted credential]")
        self.assertEqual(message["reply_context"]["quote_text"], "t.me/+[redacted credential])")
        self.assertEqual(message["reply_context"]["quote_entities"][0]["url"], "t.me/+[redacted credential])")
        self.assertEqual(message["reply_context"]["quote_entity_offsets"], "original_telegram_utf16_text_redacted")
        for secret in ("SyntheticBefore", "SyntheticAfter", "SyntheticDeep", "SyntheticHidden", "SyntheticQuote"):
            self.assertNotIn(secret, json.dumps([first, second]))

    async def test_historical_settings_redact_explicit_urls_without_entity_or_invite_event(self):
        self.grant()
        public = "https://t.me/public_channel/5"
        ordinary = "https://example.invalid/app?mode=demo&topic=alpha"
        old = ("Prior: HTTP://TELEGRAM.ME/joinchat/SyntheticLegacy; "
               "https://user:synthetic%2Dpassword@example.invalid/app?mode=demo&token=a"
               "#auth_token=synthetic%2Dauth")
        new = "After: " + public + " " + ordinary + " catalog and a"
        self.client.return_value = page(event(9, action("ChangeAbout", old, new)),
            event(8, action("ChangeTitle","tg://join?invite=Synthetic%5FDeep","https://t.me/public_channel")))
        response = await self.read(filters=["info"], before_id=10, limit=3)
        self.assertTrue(response["ok"], response)
        rows = response["result"]["events"]
        self.assertEqual(rows[0]["details"]["before"],
            "Prior: HTTP://TELEGRAM.ME/joinchat/[redacted credential]; "
            "https://user:[redacted credential]@example.invalid/app?mode=demo&token=[redacted credential]"
            "#auth_token=[redacted credential]")
        self.assertEqual(rows[0]["details"]["after"],
            "After: " + public + " " + ordinary + " catalog and [redacted credential]")
        self.assertEqual(rows[1]["details"]["before"], "tg://join?invite=[redacted credential]")
        self.assertEqual(rows[1]["details"]["after"], "https://t.me/public_channel")
        encoded = json.dumps(response)
        for secret in ("SyntheticLegacy", "synthetic%2Dpassword", "synthetic-password",
                       "synthetic%2Dauth", "synthetic-auth", "Synthetic%5FDeep", "Synthetic_Deep"):
            self.assertNotIn(secret, encoded)

    async def test_short_standalone_invite_preserves_unrelated_urls_and_text(self):
        self.grant()
        text = ("(t.me/+a) https://t.me/channel https://example.invalid/?mode=alpha "
                "https://user:synthetic-ipv6-password@[::1] catalog")
        msg = native_message(CHANNEL, mid=5, text=text)
        self.client.return_value = page(event(10, action("DeleteMessage", msg)))
        response = await self.read(filters=["delete"])
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["result"]["events"][0]["details"]["message"]["text"],
            "(t.me/+[redacted credential]) https://t.me/channel https://example.invalid/?mode=alpha "
            "https://user:[redacted credential]@[::1] catalog")

    async def test_explicit_invites_in_redirect_adjacent_and_encoded_urls(self):
        self.grant()
        text = ("https://example.invalid/?redirect=https://t.me/+SyntheticNestedInvite&mode=demo "
                "https://t.me/+SyntheticFirst,https://t.me/+SyntheticSecond "
                "https://t.me/+Synthetic%2DEncoded;https://t.me/public_channel "
                "https://example.invalid/?token=synthetic-first,https://example.invalid/?mode=demo")
        msg = native_message(CHANNEL, mid=5, text=text)
        self.client.return_value = page(event(10, action("DeleteMessage", msg)))
        response = await self.read(filters=["delete"])
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["result"]["events"][0]["details"]["message"]["text"],
            "https://example.invalid/?redirect=https://t.me/+[redacted credential]&mode=demo "
            "https://t.me/+[redacted credential],https://t.me/+[redacted credential] "
            "https://t.me/+[redacted credential];https://t.me/public_channel "
            "https://example.invalid/?token=[redacted credential],https://example.invalid/?mode=demo")

    async def test_redacted_historical_evidence_is_retained_and_replayed(self):
        self.grant()
        text = "Visit https://t.me/+SyntheticRetainedInvite"
        msg = native_message(CHANNEL, mid=5, sender=T.PeerUser(HUMAN.id), text=text)
        msg.entities = [T.MessageEntityUrl(6, len(text) - 6)]
        self.client.return_value = page(event(10, action("DeleteMessage", msg)))
        plan = {"run_id": "redacted-admin-log", "steps": [{"id": "log", "action": METHOD,
            "scope": SCOPE, "args": {"filters": ["delete"], "before_id": 11}}]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(result["ok"], result)
        historical = result["steps"][0]["response"]["result"]["events"][0]["details"]["message"]
        self.assertEqual(historical["text"], "Visit https://t.me/+[redacted credential]")
        self.assertEqual(historical["entity_offsets"], "original_telegram_utf16_text_redacted")
        self.assertNotIn("SyntheticRetainedInvite", json.dumps(result))
        record = self.core.journal.db.execute("SELECT record FROM scenario_steps WHERE run_id=?",
                                              (plan["run_id"],)).fetchone()[0]
        self.assertNotIn("SyntheticRetainedInvite", record)
        self.assertIn("[redacted credential]", record)
        self.assertEqual(await self.core.dispatch("scenario_status", {"run_id": plan["run_id"]}), result)
        self.assertEqual(await self.core.dispatch("scenario_run", plan), result)

    async def test_success_through_actual_private_rest_cli_and_mcp(self):
        import asyncio
        import sys
        import uvicorn
        from mcp.client import Client
        from telyx.local_api import PrivateSocket, api_app, request
        from telyx.mcp_adapter import make_mcp

        self.grant()
        self.client.return_value = page(event(10, action("ChangeAbout",
            "https://t.me/+SyntheticSurfaceInvite", "https://t.me/public_channel")))
        expected = await self.read(filters=["info"], limit=5)
        self.assertTrue(expected["ok"], expected)
        self.assertEqual(expected["result"]["events"][0]["details"]["before"],
                         "https://t.me/+[redacted credential]")
        payload = {**SCOPE, "filters": ["info"], "limit": 5}
        listener = PrivateSocket(self.state / "api.sock")
        server = uvicorn.Server(uvicorn.Config(api_app(self.core), log_level="critical", lifespan="off"))
        task = asyncio.create_task(server.serve(sockets=[listener.sock]))
        process = None
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    self.assertFalse(task.done())
                    await asyncio.sleep(.02)
            self.assertEqual(await request(self.state, METHOD, payload), expected)
            async with Client(make_mcp(self.state)) as client:
                result = await client.call_tool("telyx_" + METHOD, payload)
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content, expected)
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "telyx.cli", "--state", str(self.state), "call", METHOD,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(process.communicate(json.dumps(payload).encode()), 10)
            self.assertEqual(process.returncode, 0, err)
            self.assertEqual(json.loads(out), expected)
        finally:
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            server.should_exit = True
            try:
                await asyncio.wait_for(task, 10)
            finally:
                listener.close()

    async def test_private_invites_and_redacted_historical_text(self):
        self.grant()
        private_link = "https://t.me/+SyntheticPrivateInvite"
        invite = T.ChatInviteExported(private_link, SELF.id, DATE, title=private_link)
        text = "https://example.invalid/?token=synthetic-secret"
        msg = native_message(CHANNEL, mid=5, text=text)
        msg.entities = [T.MessageEntityUrl(0, len(text))]
        deleted = action("DeleteMessage", msg)
        self.client.return_value = page(event(12, action("ExportedInviteRevoke", invite)),
                                        event(11, deleted),
                                        event(10, action("ChangeTitle", private_link, "changed")))
        result = await self.read()
        self.assertTrue(result["ok"], result)
        encoded = json.dumps(result)
        self.assertNotIn("SyntheticPrivateInvite", encoded)
        self.assertNotIn("synthetic-secret", encoded)
        rows = result["result"]["events"]
        self.assertEqual(len(rows[0]["details"]["invite"]["invite_ref"]), 64)
        self.assertEqual(rows[1]["details"]["message"]["entity_offsets"], "original_telegram_utf16_text_redacted")


class AdminLogProjectionTests(unittest.TestCase):
    def setUp(self):
        self.peer = describe_peer(SUPERGROUP, actor_id=SELF.id)

    def test_schema_and_registered_read_contract(self):
        spec = CORE_METHODS[METHOD]
        self.assertEqual(spec.effect, "read")
        self.assertTrue(spec.account_wide and spec.scenario and METHOD in CHAT_ACTIONS)
        options = ChatAdminLogList.model_json_schema()["properties"]["filters"]["anyOf"][0]["items"]["enum"]
        self.assertEqual(set(options), set(signature(T.ChannelAdminLogEventsFilter).parameters))
        for fields in ({"filters": ["unknown"]}, {"filters": ["join", "join"]}, {"filters": []},
                       {"admin_ids": [0]}, {"admin_ids": [1, 1]}, {"admin_ids": []},
                       {"limit": 0}, {"before_id": 1, "after_id": 2}, {"before_id": 2**63}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                ChatAdminLogList.model_validate({**SCOPE, **fields})

    def test_poll_topic_and_service_snapshots_keep_related_identities(self):
        msg = native_message(SUPERGROUP, mid=5, sender=T.PeerUser(SELF.id))
        question = T.TextWithEntities("human?", [T.MessageEntityMentionName(0, 5, HUMAN.id)])
        answer = T.PollAnswer(T.TextWithEntities("yes", []), b"1")
        msg.media = T.MessageMediaPoll(T.Poll(5, question, [answer], 0, closed=True),
                                       T.PollResults(results=[], total_voters=0))
        row = project_event(event(1, action("StopPoll", msg)), self.peer)
        self.assertTrue(row["details"]["message"]["poll"]["closed"])
        self.assertIn(HUMAN.id, row["related_peer_ids"])
        topic = T.ForumTopic(9, DATE, T.PeerChannel(SUPERGROUP.id), "topic", 1,
                             9, 0, 0, 0, 0, 0, 0, T.PeerUser(HUMAN.id), T.PeerNotifySettings())
        row = project_event(event(2, action("CreateTopic", topic)), self.peer)
        self.assertEqual(row["details"]["topic"]["topic_id"], 9)
        self.assertIn(HUMAN.id, row["related_peer_ids"])
        service = T.MessageService(8, T.PeerChannel(SUPERGROUP.id), date=DATE,
                                   from_id=T.PeerUser(HUMAN.id), action=T.MessageActionChatEditTitle("old"))
        row = project_event(event(3, action("DeleteMessage", service)), self.peer)
        self.assertEqual(row["details"]["message"]["service_action"], "MessageActionChatEditTitle")
        self.assertIn(HUMAN.id, row["related_peer_ids"])

    def test_all_installed_action_families(self):
        msg = native_message(SUPERGROUP, mid=5, sender=T.PeerUser(HUMAN.id))
        prior = T.ChannelParticipant(HUMAN.id, DATE)
        later = T.ChannelParticipantAdmin(HUMAN.id, SELF.id, DATE, T.ChatAdminRights(delete_messages=True))
        invite = T.ChatInviteExported("https://t.me/+SyntheticPrivateInvite", SELF.id, DATE)
        public = T.ChatInvitePublicJoinRequests()
        topic = T.ForumTopicDeleted(5)
        call = T.InputGroupCall(99, 12345678)
        caller = T.GroupCallParticipant(T.PeerUser(HUMAN.id), DATE, 7, muted=True)
        args = {
            "ChangeTitle": ("old", "new"), "ChangeAbout": ("old", "new"),
            "ChangeUsername": ("old", "new"), "ChangeUsernames": (["old"], ["new"]),
            "ChangeHistoryTTL": (0, 60), "ToggleSlowMode": (0, 10),
            "ToggleGroupCallSetting": (True,), "ParticipantJoin": (), "ParticipantLeave": (),
            "ChangeLinkedChat": (0, OTHER_CHANNEL.id),
            "ChangeAvailableReactions": (T.ChatReactionsNone(), T.ChatReactionsAll()),
            "ChangePeerColor": (T.PeerColor(), T.PeerColor(color=3)),
            "ChangeProfilePeerColor": (T.PeerColor(), T.PeerColor(color=2)),
            "ChangeLocation": (T.ChannelLocationEmpty(), T.ChannelLocation(T.GeoPointEmpty(), "Synthetic")),
            "ChangeWallpaper": (T.WallPaperNoFile(1), T.WallPaperNoFile(2)),
            "ChangeEmojiStatus": (T.EmojiStatusEmpty(), T.EmojiStatus(8)),
            "ChangePhoto": (T.PhotoEmpty(1), T.PhotoEmpty(2)),
            "ChangeStickerSet": (T.InputStickerSetEmpty(), T.InputStickerSetID(8, 12345678)),
            "ChangeEmojiStickerSet": (T.InputStickerSetEmpty(), T.InputStickerSetShortName("synthetic")),
            "DefaultBannedRights": (T.ChatBannedRights(None), T.ChatBannedRights(None, send_messages=True)),
            "EditMessage": (msg, msg), "DeleteMessage": (msg,), "SendMessage": (msg,),
            "UpdatePinned": (msg,), "StopPoll": (msg,),
            "ParticipantInvite": (prior,), "ParticipantToggleAdmin": (prior, later),
            "ParticipantToggleBan": (prior, T.ChannelParticipantBanned(T.PeerUser(HUMAN.id), SELF.id, DATE,
                                                                          T.ChatBannedRights(None, view_messages=True))),
            "ParticipantSubExtend": (prior, prior), "ParticipantEditRank": (HUMAN.id, "", "rank"),
            "ParticipantJoinByInvite": (invite,), "ParticipantJoinByRequest": (public, SELF.id),
            "ExportedInviteDelete": (invite,), "ExportedInviteRevoke": (invite,), "ExportedInviteEdit": (invite, invite),
            "CreateTopic": (topic,), "DeleteTopic": (topic,), "EditTopic": (topic, topic), "PinTopic": (None, topic),
            "StartGroupCall": (call,), "DiscardGroupCall": (call,),
            "ParticipantMute": (caller,), "ParticipantUnmute": (caller,), "ParticipantVolume": (caller,),
        }
        for name in ("ToggleInvites", "ToggleSignatures", "ToggleSignatureProfiles",
                     "TogglePreHistoryHidden", "ToggleAntiSpam", "ToggleForum",
                     "ToggleNoForwards", "ToggleAutotranslation"):
            args[name] = (True,)
        # Every currently supported SDK action has a concrete safe projection.
        # New SDK actions may use the explicit unknown-action fallback.
        for name, values in args.items():
            cls = getattr(T, "ChannelAdminLogEventAction" + name, None)
            if cls is None:
                continue
            with self.subTest(action=name):
                row = project_event(event(1, cls(*values)), self.peer)
                self.assertEqual(row["detail_status"], "projected", row)
                encoded = json.dumps(row)
                for secret in ("12345678", "access_hash", "SyntheticPrivateInvite", "file_reference"):
                    self.assertNotIn(secret, encoded)
        unknown = project_event(event(2, SimpleNamespace(secret="not returned")), self.peer)
        self.assertEqual(unknown["detail_status"], "unavailable")
        self.assertIsNone(unknown["details"])
        missing = project_event(event(3, action("DeleteMessage", T.MessageEmpty(4, T.PeerChannel(SUPERGROUP.id)))), self.peer)
        self.assertEqual(missing["detail_status"], "partial")
        self.assertFalse(missing["details"]["message"]["snapshot_available"])
        empty = project_event(event(4, action("UpdatePinned", T.MessageEmpty(0, None))), self.peer)
        self.assertEqual(empty["detail_status"], "partial")
        self.assertIsNone(empty["details"]["message"]["message_id"])
