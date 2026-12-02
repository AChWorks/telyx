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
from telyx.surface import describe_methods, runtime_identity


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

    def test_native_date_normalization(self):
        req = TextContent(text="x",entities=[{"kind":"MessageEntityFormattedDate","offset":0,
            "length":1,"date":"2026-12-02T18:00:00+01:00","relative":True}])
        result = projected_entities(native_entities(req.entities))
        self.assertEqual(result[0]["date"],"2026-12-02T17:00:00+00:00")
        self.assertTrue(result[0]["relative"])
