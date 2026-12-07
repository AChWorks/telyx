# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import unittest
from types import SimpleNamespace
from telethon import types
from telethon.tl.tlobject import TLObject
from telethon.tl.alltlobjects import LAYER
from telyx.message_content import TextContent, native_entities, projected_entities, TYPED_ENTITIES
from telyx.provider_catalog import span_entity_kinds, native_type_catalog
from telyx.models import Capabilities
from telyx.surface import PUBLIC_METHODS, CompactSchema, describe_methods, method_schema, runtime_identity, search_methods, search_entries
from pydantic import BaseModel, Field, TypeAdapter
from telyx.bot_settings import SETTINGS
from telyx.scenario import SCENARIO_ACTIONS


class CatalogTests(unittest.TestCase):
    def test_future_pure_span_and_payload_schema_discovery(self):
        class MessageEntityFuture(TLObject):
            SUBCLASS_OF_ID = types.MessageEntityBold.SUBCLASS_OF_ID
            CONSTRUCTOR_ID = 42
            def __init__(self, offset, length):
                self.offset, self.length = offset, length
        class MessageEntityFuturePayload(MessageEntityFuture):
            def __init__(self, offset, length, peer):
                super().__init__(offset,length)
                self.peer = peer
        namespace = SimpleNamespace(MessageEntityBold=types.MessageEntityBold,
            MessageEntityFuture=MessageEntityFuture,MessageEntityFuturePayload=MessageEntityFuturePayload)
        self.assertIn("MessageEntityFuture",span_entity_kinds(namespace))
        self.assertNotIn("MessageEntityFuturePayload",span_entity_kinds(namespace))
        self.assertEqual(projected_entities([MessageEntityFuturePayload(0,1,"private-reference")]),
                         [{"kind":"MessageEntityFuturePayload","offset":0,"length":1}])
        x = TextContent(text="x",entities=[{"kind":"MessageEntityDiffInsert","offset":0,"length":1}])
        self.assertIsInstance(native_entities(x.entities)[0],types.MessageEntityDiffInsert)

    def test_catalog_and_typed_schema_are_actual_installed_contracts(self):
        r = describe_methods(Capabilities(method="bot_configure",include_schema=True,
                                          provider_types="entities"), runtime_identity())
        catalog = r["provider_schema"]
        self.assertEqual(catalog["tl_layer"],LAYER)
        entries = {entry["kind"]:entry for entry in catalog["types"]}
        self.assertIn("explicit_formatting",entries["MessageEntityBold"]["local_actions"])
        self.assertNotIn("explicit_formatting",entries["MessageEntityMentionName"]["local_actions"])
        self.assertEqual([f["name"] for f in entries["MessageEntityBold"]["fields"]],["offset","length"])
        self.assertIn("use_configured_secret",r["bot_settings"]["webhook"]["value_schema"]["properties"])
        self.assertIn("can_read_all_group_messages",r["bot_settings"]["features"]["value_schema"]["properties"])
        self.assertTrue(all(native_type_catalog(category,typed_entities=TYPED_ENTITIES)["types"]
                            for category in ("entities","buttons","media","document_attributes")))

    def test_schema_compaction_removes_only_automatic_annotations(self):
        def compare(original, compact):
            if isinstance(original, dict):
                self.assertIsInstance(compact, dict)
                self.assertFalse(compact.keys() - original.keys())
                for key, value in original.items():
                    if key not in compact:
                        self.assertEqual(key, "title")
                        self.assertIsInstance(value, str)
                    else:
                        compare(value, compact[key])
            elif isinstance(original, list):
                self.assertIsInstance(compact, list)
                self.assertEqual(len(original), len(compact))
                for a, b in zip(original, compact):
                    compare(a, b)
            else:
                self.assertEqual(original, compact)

        for name, spec in PUBLIC_METHODS.items():
            if spec.model is not None:
                with self.subTest(method=name):
                    compare(spec.model.model_json_schema(), method_schema(spec))
        for name, spec in SETTINGS.items():
            with self.subTest(setting=name):
                adapter = TypeAdapter(spec.value_type)
                compare(adapter.json_schema(), adapter.json_schema(schema_generator=CompactSchema))

        class ExplicitTitle(BaseModel):
            title: str = Field(title="Useful explicit label")
            plain: int

        schema = ExplicitTitle.model_json_schema(schema_generator=CompactSchema)
        self.assertEqual(schema["properties"]["title"]["title"], "Useful explicit label")
        self.assertNotIn("title", schema["properties"]["plain"])
        self.assertEqual(schema["required"], ["title", "plain"])

    def test_task_search_and_exact_schema_are_compact(self):
        runtime = {}
        full = describe_methods(Capabilities(), runtime)
        self.assertEqual({a["method"] for a in full["actions"]}, set(PUBLIC_METHODS))
        self.assertEqual(set(full["scenario_actions"]), SCENARIO_ACTIONS)
        exact = describe_methods(Capabilities(method="send", include_schema=True), runtime)
        self.assertEqual(exact["scenario_actions"], ["send"])
        self.assertEqual(exact["actions"][0]["input_schema"], method_schema(PUBLIC_METHODS["send"]))
        search = describe_methods(Capabilities(query="CREATE BOT"), runtime)
        self.assertEqual(search["actions"][0]["method"], "bot_create")
        for query, expected in (
            ("send message", "send"), ("click button", "click"),
            ("recover operation", "operation"), ("list chats", "peer_discover"),
            ("wait event", "wait_event"), ("run scenario", "scenario_run"),
            ("group members", "participant_list"), ("webhook", "bot_configure"),
            ("send a message to a bot", "send"), ("send message to bot", "send"),
            ("send as bot", "bot_actor_send"), ("show recent messages", "history"),
            ("create an invite link", "invite_admin_create"), ("download photo", "download_media"),
            ("change bot commands", "bot_configure"), ("inspect failed test", "scenario_status"),
            ("telyx_send", "send"), ("read message history", "history"),
            ("list pending join requests", "participant_request_list"),
            ("please list my chats", "peer_discover"),
            ("send message as bot", "bot_actor_send"), ("send message from bot", "bot_actor_send"),
            ("read bot commands", "bot_inspect"), ("read history", "history"),
            ("list owned bots", "account_owned_bots_list"),
            ("list native sessions", "account_authorizations_list"),
            ("wait for response", "wait_event"), ("find media", "message_search"),
            ("create group", "chat_create"), ("inspect scenario run", "scenario_status"),
            ("download artifact", "download_artifact"),
            ("send a photo", "send_media"), ("download a file", "download_media"),
            ("what is my account identity", "account_identity"), ("find my bots", "account_owned_bots_list"),
            ("recover uncertain send", "operation"), ("cancel a running scenario", "scenario_cancel"),
            ("edit bot commands", "bot_configure"), ("set webhook", "bot_configure"),
            ("send a message to a group", "send"), ("read history of a chat", "history"),
            ("reply to a message", "send"),
            ("send a photo as a bot", "bot_actor_send_media"),
            ("send a live photo as a bot", "bot_actor_live_photo_send"),
            ("reply with media as bot", "bot_actor_send_media"),
            ("check session security", "account_security_read"),
            ("find a chat by username", "peer_resolve"),
            ("show devices", "account_authorizations_list"),
            ("get recent messages", "history"),
            ("inspect security status", "account_security_read"),
            ("configure account privacy", "account_privacy_set"),
            ("search messages by text", "message_search"),
            ("recover interrupted scenario", "scenario_run"),
            ("run bot test", "scenario_run"),
        ):
            with self.subTest(query=query):
                result = describe_methods(Capabilities(query=query), runtime)
                self.assertEqual(result["actions"][0]["method"], expected)
        self.assertTrue(all("description" in a and "input_schema" not in a for a in search["actions"]))
        self.assertTrue(set(search["scenario_actions"]) <=
                        {a["method"] for a in search["actions"]} | {"assert", "backend_assert", "fixture"})
        self.assertNotIn("bot_settings", search)
        settings = describe_methods(Capabilities(query="bot_configure", include_schema=True), runtime)
        self.assertEqual(settings["actions"][0]["method"], "bot_configure")
        self.assertIn("bot_settings", settings)
        self.assertIn("fixture", describe_methods(Capabilities(query="fixture"), runtime)["scenario_actions"])
        for query in ("operator_session_logout", "not-a-real-method-xyz", "___", "please can you"):
            miss = describe_methods(Capabilities(query=query), runtime)
            self.assertEqual(miss["actions"], [])
            self.assertEqual(miss["scenario_actions"], [])
        self.assertEqual(describe_methods(Capabilities(method="status"), runtime)["scenario_actions"], [])
        self.assertEqual(search_methods("fixture", scenario=True)[0], "fixture")
        self.assertEqual(search_methods("check backend state", scenario=True)[0], "backend_assert")
        self.assertNotIn("fixture", search_methods("fixture"))
        self.assertEqual(set(search_methods("send", scenario=True)) - SCENARIO_ACTIONS, set())

    def test_practical_read_discovery_finds_actual_native_contract(self):
        # These are ordinary operator/Agent tasks, not invented synonyms for
        # unsupported methods. Keep read intent distinct from configuring a bot.
        for query, expected in (
            ("read webhook", "bot_inspect"), ("get bot webhook", "bot_inspect"),
            ("show bot webhook", "bot_inspect"), ("read webhook configuration", "bot_inspect"),
            ("check bot webhook", "bot_inspect"), ("show webhook status", "bot_inspect"),
            ("get webhook info", "bot_inspect"), ("get bot info", "bot_inspect"),
            ("read current account profile", "account_profile"),
            ("read selected account profile", "account_profile"),
            ("get selected account profile", "account_profile"),
            ("read current profile photo", "account_profile_photos_list"),
            ("inspect group details", "chat_inspect"),
            ("read channel details", "chat_inspect"),
            ("find a telegram user", "peer_resolve"),
            ("find a user by username", "peer_resolve"),
            ("find a bot by username", "peer_resolve"),
            ("read chat membership as user", "membership_read"),
            ("read selected account membership", "membership_read"),
            ("read chat membership as bot", "bot_actor_member_read"),
        ):
            with self.subTest(query=query):
                result = describe_methods(Capabilities(query=query), {})
                self.assertEqual(result["actions"][0]["method"], expected)
                self.assertEqual(result["actions"][0]["effect"], "read")
                self.assertNotIn("bot_configure", [a["method"] for a in result["actions"]])
        # An unspecified actor must not hide either distinct native contract.
        self.assertTrue({"membership_read", "bot_actor_member_read"} <=
                        set(search_methods("read chat membership")))
        self.assertEqual(search_methods("find my bots")[0], "account_owned_bots_list")
        self.assertEqual(search_methods("read chat membership as user", scenario=True)[0],
                         "membership_read")
        self.assertEqual(search_methods("read chat membership as bot", scenario=True)[0],
                         "bot_actor_member_read")
        inspect = describe_methods(Capabilities(method="bot_inspect", include_schema=True), {})
        self.assertIn("webhook", inspect["actions"][0]["input_schema"]["properties"]["setting"]["enum"])
        self.assertIn("webhook", inspect["bot_settings"])
        self.assertEqual(search_methods("set webhook")[0], "bot_configure")

    def test_practical_bot_qa_and_recovery_discovery(self):
        # Real task queries observed on hosted v0.4.0. The canonical
        # descriptions must direct the Agent to the actual read/write role.
        queries = (
            ("poll bot updates", "bot_actor_updates_capture", "read"),
            ("read webhook delivery errors", "bot_inspect", "read"),
            ("list failed scenarios", "scenario_list", "read"),
            ("list uncertain operations", "operation_list", "read"),
            ("get operation status", "operation", "read"),
            ("wait for a bot reply", "wait_event", "read"),
            ("send file to bot", "send_media", "message_mutation"),
            ("get account identity", "account_identity", "read"),
            ("set localized bot commands", "bot_configure", "bot_mutation"),
            ("get current replay prefix", "capabilities", "read"),
            ("send file as bot", "bot_actor_send_media", "bot_mutation"),
        )
        for query, method, effect in queries:
            with self.subTest(query=query):
                result = describe_methods(Capabilities(query=query), {})
                actions = result["actions"]
                self.assertTrue(actions, result)
                self.assertEqual(actions[0]["method"], method, actions)
                self.assertEqual(actions[0]["effect"], effect)
                self.assertNotIn("input_schema", actions[0])
                exact = describe_methods(Capabilities(method=method, include_schema=True), {})
                self.assertEqual(len(exact["actions"]), 1)
                self.assertEqual(exact["actions"][0]["input_schema"], method_schema(PUBLIC_METHODS[method]))
                if PUBLIC_METHODS[method].scenario:
                    self.assertEqual(search_methods(query, scenario=True)[0], method)
        # A list is not a single-operation read. Account and target scopes
        # remain separately discoverable rather than guessing the user's scope.
        self.assertTrue({"operation_list", "account_operation_list"} <=
                        set(search_methods("list uncertain operations")))
        self.assertTrue({"operation", "account_operation"} <=
                        set(search_methods("get operation status")))
        self.assertEqual(search_methods("account_operation_list")[0], "account_operation_list")
        self.assertEqual(search_methods("bot_actor_updates_peek")[0], "bot_actor_updates_peek")
        self.assertEqual(search_methods("bot_actor_updates_ack")[0], "bot_actor_updates_ack")

    def test_practical_menu_observation_and_recovery_discovery(self):
        # Ordinary journeys from actual bot QA: discover without guessing an
        # actor, exposing raw callback data, or marking a topic as read.
        queries = (
            ("read latest message buttons", "history", "read"),
            ("click message button", "click", "message_mutation"),
            ("read inline keyboard", "history", "read"),
            ("click inline callback button", "click", "message_mutation"),
            ("click reply keyboard button", "click", "message_mutation"),
            ("read bot message buttons", "history", "read"),
            ("read bot menu button", "bot_inspect", "read"),
            ("read forum topic messages", "history", "read"),
            ("read message history in thread", "history", "read"),
            ("read monoforum user thread messages", "monoforum_history", "read"),
            ("mark topic history read", "topic_read_history", "membership_mutation"),
            ("wait for message edit", "wait_event", "read"),
            ("wait for new message", "wait_event", "read"),
            ("wait for bot callback query", "bot_actor_updates_capture", "read"),
            ("observe bot updates without acknowledgement", "bot_actor_updates_capture", "read"),
            ("peek bot updates", "bot_actor_updates_peek", "read"),
            ("acknowledge captured bot updates", "bot_actor_updates_ack", "bot_mutation"),
            ("read messages after event cursor", "events", "read"),
            ("search historical events", "event_search", "read"),
            ("capture event cursor before sending", "checkpoint", "read"),
            ("verify peer identity", "identity", "read"),
            ("get configured accounts", "status", "read"),
            ("list configured targets", "target_list", "read"),
            ("verify bot API actor", "bot_actor_identity", "read"),
            ("read account identity", "account_identity", "read"),
            ("download message attachment", "download_media", "read"),
            ("read artifact bytes", "artifact_read", "read"),
            ("download media digest", "download_media", "read"),
            ("recover uncertain operation", "operation", "read"),
            ("read account operation status", "account_operation", "read"),
            ("read scenario step results", "scenario_status", "read"),
            ("answer callback query as bot", "bot_actor_answer_callback", "bot_mutation"),
        )
        for query, method, effect in queries:
            with self.subTest(query=query):
                actions = describe_methods(Capabilities(query=query), {})["actions"]
                self.assertTrue(actions)
                self.assertEqual((actions[0]["method"], actions[0]["effect"]), (method, effect))
                self.assertNotIn("input_schema", actions[0])
                explicit_read = query.split()[0] in {"read", "get", "list", "verify"}
                if explicit_read:
                    self.assertTrue(all(a["effect"] == "read" for a in actions))
                if PUBLIC_METHODS[method].scenario:
                    matches = search_methods(query, scenario=True)
                    self.assertEqual(matches[0], method)
                    if explicit_read:
                        self.assertTrue(all(PUBLIC_METHODS[n].effect == "read" for n in matches))

        self.assertTrue({"history", "monoforum_history"} <=
                        set(search_methods("read message history in thread")))
        self.assertNotIn("topic_read_history", search_methods("read forum topic messages"))
        self.assertEqual(search_methods("topic_read_history")[0], "topic_read_history")
        self.assertEqual(search_methods("telyx_topic_read_history")[0], "topic_read_history")
        self.assertEqual(search_methods("topic_read_history", scenario=True)[0], "topic_read_history")
        self.assertEqual(search_methods("read nonexistent teleport button"), [])

    def test_read_intent_preserves_explicit_effect_bearing_tasks(self):
        # R1: a correct first result is not sufficient for identity reads.
        for query, expected in (
            ("verify peer identity", "identity"),
            ("verify bot API actor", "bot_actor_identity"),
            ("verify account identity", "account_identity"),
            ("verify user account identity", "account_identity"),
            ("verify bot identity", "bot_inspect"),
            ("read forum topic messages", "history"),
        ):
            with self.subTest(query=query):
                actions = describe_methods(Capabilities(query=query), {})["actions"]
                self.assertEqual(actions[0]["method"], expected)
                self.assertTrue(all(a["effect"] == "read" for a in actions))
                matches = search_methods(query, scenario=True)
                if PUBLIC_METHODS[expected].scenario:
                    self.assertIn(expected, matches)
                self.assertTrue(all(PUBLIC_METHODS[n].effect == "read" for n in matches))

        # R2: a coordinated explicit action remains a candidate; a search
        # result is never authority to execute it or compose a workflow.
        for query, expected, effect in (
            ("read and mark topic history read", "topic_read_history", "membership_mutation"),
            ("read and mark topic history", "topic_read_history", "membership_mutation"),
            ("read topic history and mark read", "topic_read_history", "membership_mutation"),
            ("mark topic history read", "topic_read_history", "membership_mutation"),
            ("read and advance monoforum read pointer", "monoforum_read_history", "membership_mutation"),
            ("read and mark bot message read", "bot_actor_business_message_read", "bot_mutation"),
            ("verify peer identity and export folder invite", "folder_invite_export", "account_mutation"),
            ("verify and reconcile retained creation credentials", "target_reconcile", "local_write"),
            ("verify retained creation credentials", "target_reconcile", "local_write"),
            ("reconcile retained creation credentials", "target_reconcile", "local_write"),
            ("verify and associate peer ID", "peer_associate", "local_write"),
        ):
            with self.subTest(query=query):
                actions = describe_methods(Capabilities(query=query), {})["actions"]
                self.assertIn((expected, effect), [(a["method"], a["effect"]) for a in actions])
                if PUBLIC_METHODS[expected].scenario:
                    self.assertIn(expected, search_methods(query, scenario=True))
        for method in ("topic_read_history", "monoforum_read_history",
                       "target_reconcile", "peer_associate"):
            self.assertEqual(search_methods(method)[0], method)
            self.assertEqual(search_methods("telyx_" + method)[0], method)
        for query in ("verify nonexistent teleport identity",
                      "read and mark nonexistent teleport history"):
            self.assertEqual(search_methods(query), [])
            self.assertEqual(search_methods(query, scenario=True), [])

    def test_stories_and_commerce_practical_discovery(self):
        # Distinguish a seller ledger from purchase reconciliation and
        # account history; discover the existing Story media artifact path.
        queries = (
            ("list bot Stars transactions", "bot_actor_stars_transactions", "read"),
            ("read bot Stars transactions", "bot_actor_stars_transactions", "read"),
            ("get bot Stars transactions", "bot_actor_stars_transactions", "read"),
            ("show bot Stars transactions", "bot_actor_stars_transactions", "read"),
            ("list seller transactions", "bot_actor_stars_transactions", "read"),
            ("list account Stars transactions", "account_stars_transactions", "read"),
            ("list user Stars transactions", "account_stars_transactions", "read"),
            ("read paid media purchase", "bot_actor_paid_media_purchase_read", "read"),
            ("read bot Stars balance", "bot_actor_stars_balance", "read"),
            ("send paid media as a bot", "bot_actor_paid_media_send", "bot_mutation"),
            ("download story media", "story_download_artifact", "local_write"),
            ("download a story photo", "story_download_artifact", "local_write"),
            ("download story video", "story_download_artifact", "local_write"),
            ("read story views", "story_views_read", "read"),
            ("list story viewers", "story_interactions_list", "read"),
        )
        for query, method, effect in queries:
            with self.subTest(query=query):
                actions = describe_methods(Capabilities(query=query), {})["actions"]
                self.assertTrue(actions)
                self.assertEqual(actions[0]["method"], method)
                self.assertEqual(actions[0]["effect"], effect)
                self.assertEqual(search_methods(query, scenario=True)[0], method)
        # Without an actor, both valid ledger types must remain discoverable.
        self.assertTrue({"account_stars_transactions", "bot_actor_stars_transactions"} <=
                        set(search_methods("read Stars transactions")))

    def test_read_synonym_fallback_uses_effect_not_incidental_mutation_text(self):
        entries=[("reader","inventory_read","List devices",True,""),
                 ("writer","device_read_state","Mark device state as read",False,"")]
        self.assertEqual(search_entries("show devices",entries),["reader"])
        # Literal mentions of read/check are not evidence for a read task.
        # Exact names and an explicit state-changing verb remain discoverable.
        self.assertEqual(search_entries("read device state",entries),[])
        self.assertEqual(search_entries("read and mark device state",entries),["writer"])
        self.assertEqual(search_entries("read device state and inspect",entries),[])
        self.assertEqual(search_entries("mark device state read",entries),["writer"])
        self.assertEqual(search_entries("device_read_state",entries),["writer"])
        self.assertEqual(search_entries("unrelated xyz",entries),[])

    def test_method_schema_reuses_the_existing_model_cache_and_isolates_callers(self):
        from unittest.mock import patch
        from telyx.surface import _discovery_schema
        # Pick multiple contracts with the same model, just as MCP's full
        # tool registration does. Clear the cache only around this test.
        first = PUBLIC_METHODS["story_read"]
        second = PUBLIC_METHODS["story_views_read"]
        self.assertIs(first.model, second.model)
        _discovery_schema.cache_clear()
        try:
            with patch.object(first.model, "model_json_schema",
                              wraps=first.model.model_json_schema) as generate:
                a = method_schema(first)
                expected = method_schema(second)
                a["properties"].clear()
                direct = describe_methods(Capabilities(method="story_read", include_schema=True), {})
                self.assertEqual(direct["actions"][0]["input_schema"], expected)
                self.assertEqual(generate.call_count, 1)
                self.assertEqual(method_schema(first), expected)
                self.assertTrue(expected["properties"])
        finally:
            _discovery_schema.cache_clear()

    def test_discovery_schema_cache_preserves_independent_results(self):
        request=Capabilities(method="send",include_schema=True)
        first=describe_methods(request,{})
        first["actions"][0]["input_schema"]["properties"].clear()
        second=describe_methods(request,{})
        self.assertEqual(second["actions"][0]["input_schema"],method_schema(PUBLIC_METHODS["send"]))
        request=Capabilities(method="bot_configure",include_schema=True)
        first=describe_methods(request,{})
        expected=describe_methods(request,{})
        first["bot_settings"].clear()
        self.assertEqual(describe_methods(request,{}),expected)

    def test_native_custom_emoji_document_id_wire_bounds(self):
        from pydantic import ValidationError
        entity = {"kind":"MessageEntityCustomEmoji","offset":0,"length":1}
        req = TextContent(text="x", entities=[{**entity,"document_id":2**63-1}])
        native = native_entities(req.entities)[0]
        self.assertTrue(bytes(native))
        self.assertEqual(native.document_id, 2**63-1)
        for invalid in (0,-1,2**63):
            with self.assertRaises(ValidationError):
                TextContent(text="x",entities=[{**entity,"document_id":invalid}])

    def test_native_date_normalization(self):
        req = TextContent(text="x",entities=[{"kind":"MessageEntityFormattedDate","offset":0,
            "length":1,"date":"2026-12-02T18:00:00+01:00","relative":True}])
        result = projected_entities(native_entities(req.entities))
        self.assertEqual(result[0]["date"],"2026-12-02T17:00:00+00:00")
        self.assertTrue(result[0]["relative"])
