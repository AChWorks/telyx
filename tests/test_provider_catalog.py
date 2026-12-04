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
from telyx.surface import PUBLIC_METHODS, describe_methods, method_schema, runtime_identity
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
        for query in ("operator_session_logout", "not-a-real-method-xyz", "___"):
            miss = describe_methods(Capabilities(query=query), runtime)
            self.assertEqual(miss["actions"], [])
            self.assertEqual(miss["scenario_actions"], [])
        self.assertEqual(describe_methods(Capabilities(method="status"), runtime)["scenario_actions"], [])

    def test_native_date_normalization(self):
        req = TextContent(text="x",entities=[{"kind":"MessageEntityFormattedDate","offset":0,
            "length":1,"date":"2026-12-02T18:00:00+01:00","relative":True}])
        result = projected_entities(native_entities(req.entities))
        self.assertEqual(result[0]["date"],"2026-12-02T17:00:00+00:00")
        self.assertTrue(result[0]["relative"])
