# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native content/identity, mutation preflight and durable compatibility."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError
from telethon import types

from telyx.config import TelyxError
from telyx.core import Core, operation_intent
from telyx.message_content import TextContent
from telyx.models import Click, DeleteMessage, EditMessage, Send
from telyx.store import digest, encode
from telyx.telegram import TelegramAccount, serialize_message
from fixture_core import SCOPE, FakeSession, config
from fixture_scenarios import ref, step


def native_message(mid=71, *, text="Hello", outgoing=True, peer=202, sender=None, **kwargs):
    return types.Message(id=mid, peer_id=types.PeerUser(peer), message=text, out=outgoing,
                         from_id=types.PeerUser(sender) if sender is not None else None, **kwargs)


def request(model, operation="action", **args):
    return model.model_validate({**SCOPE, "operation_id": operation, **args})


def reply_keyboard(*buttons):
    return types.ReplyKeyboardMarkup(rows=[types.KeyboardButtonRow(buttons=list(buttons))],
                                     resize=True, placeholder="Choose")


class MessageContentTests(unittest.TestCase):
    def test_utf16_native_entities_and_projection(self):
        text = "A\U0001F600B"
        entities = [{"kind": "MessageEntityBold", "offset": 1, "length": 2},
                    {"kind": "MessageEntityTextUrl", "offset": 3, "length": 1,
                     "url": "https://example.invalid/demo?q=1"}]
        req = TextContent(text=text, entities=entities)
        native = native_message(text=text, entities=[types.MessageEntityBold(offset=1,length=2),
            types.MessageEntityTextUrl(offset=3,length=1,url=entities[1]["url"])],
            reply_to=types.MessageReplyHeader(reply_to_msg_id=50, quote_text="quote", quote_offset=0))
        projected = serialize_message(native, "main", 101, 202)
        self.assertEqual(projected["entities"], entities)
        self.assertEqual(projected["entity_offsets"], "telegram_utf16")
        self.assertEqual(projected["reply_to"], 50)
        self.assertEqual(projected["reply_context"], {"same_chat": True, "quote_text": "quote", "quote_offset": 0})
        self.assertEqual(len(req.entities), 2)
        for offset, length in [(2, 1), (1, 1), (3, 2), (-1, 1), (0, 0)]:
            with self.assertRaises(ValidationError):
                TextContent(text=text, entities=[{"kind": "MessageEntityBold", "offset": offset, "length": length}])

    def test_keyboard_and_link_metadata_with_redaction(self):
        secret = "private-synthetic-auth"
        url = "https://user:synthetic-password@example.invalid/app?mode=demo&access_token=" + secret
        native = native_message(outgoing=False, text="link " + secret,
            entities=[types.MessageEntityTextUrl(offset=0, length=4, url=url)],
            reply_markup=types.ReplyInlineMarkup(rows=[types.KeyboardInlineButtonRow(buttons=[
                types.KeyboardInlineButton(text="Open", type=types.InlineButtonTypeWebView(url=url)),
                types.KeyboardInlineButton(text="Copy", type=types.InlineButtonTypeCopy(copy_text=secret)),
            ])]))
        result = serialize_message(native, "main", 101, 202)
        encoded = encode(result)
        self.assertNotIn(secret, encoded)
        self.assertNotIn("synthetic-password", encoded)
        self.assertIn("mode=demo", result["entities"][0]["url"])
        self.assertEqual(result["entity_offsets"], "original_telegram_utf16_text_redacted")
        self.assertEqual(result["keyboard"]["kind"], "ReplyInlineMarkup")
        self.assertTrue(result["buttons"][0][0]["button_key"].startswith("button:v1:"))
        self.assertEqual(result["buttons"][0][0]["kind"], "InlineButtonTypeWebView")
        self.assertEqual(result["buttons"][0][1]["copy_text"], "[redacted credential]")
        self.assertNotIn("callback_key", result["buttons"][0][0])

    def test_short_url_credential_does_not_change_schema(self):
        url = "https://example.invalid/?token=text&mode=demo"
        native = native_message(text=url, entities=[types.MessageEntityUrl(offset=0, length=len(url))])
        result = serialize_message(native, "main", 101, 202)
        self.assertIn("text", result)
        self.assertEqual(result["entities"][0]["kind"], "MessageEntityUrl")
        self.assertIn("mode=demo", result["entities"][0]["url"])
        self.assertNotIn("token=text", result["text"])
        self.assertEqual(result["entity_offsets"], "original_telegram_utf16_text_redacted")


class NativeActionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = TelegramAccount(SimpleNamespace(network="main"), Mock(), Mock(), Mock(), Mock())
        self.session.user_id = 101
        self.bot = types.User(id=202, bot=True, username="fixture_bot")
        self.client = AsyncMock()
        self.session.resolve = AsyncMock(return_value=(self.client, self.bot))

    async def test_native_send_reply_and_formatting_confirmation(self):
        incoming = native_message(mid=50, outgoing=False)
        text = "A\U0001F600B"
        entity = {"kind": "MessageEntityBold", "offset": 1, "length": 2}
        req = request(Send, text=text, reply_to=50, entities=[entity])
        self.client.get_messages.return_value = incoming
        self.client.send_message.return_value = native_message(text=text, entities=[
            types.MessageEntityBold(offset=1,length=2)],
            reply_to=types.MessageReplyHeader(reply_to_msg_id=50))
        invoke = await self.session.prepare("send", req)
        self.client.send_message.assert_not_awaited()
        result = await invoke()
        self.assertEqual(result["reply_to"], 50)
        self.assertEqual(result["entities"], [entity])
        self.assertEqual(self.client.send_message.call_args.kwargs["reply_to"], 50)
        self.assertIsInstance(self.client.send_message.call_args.kwargs["formatting_entities"][0],
                              types.MessageEntityBold)
        self.client.get_messages.return_value = native_message(mid=50, peer=203)
        with self.assertRaisesRegex(TelyxError, "reply_message_mismatch"):
            await self.session.prepare("send", req)
        self.client.get_messages.return_value = incoming
        self.client.send_message.return_value = native_message(text=text,
            reply_to=types.MessageReplyHeader(reply_to_msg_id=50))
        with self.assertRaisesRegex(TelyxError, "unconfirmed_message_entities"):
            await (await self.session.prepare("send", req))()

    async def test_edit_and_delete_exact_outgoing_scope(self):
        edit = request(EditMessage, message_id=71, text="Changed", entities=[])
        delete = request(DeleteMessage, message_id=71, revoke=True)
        for invalid in [None, native_message(peer=203), native_message(mid=72),
                        native_message(outgoing=False), native_message(sender=202)]:
            self.client.get_messages.return_value = invalid
            for action, req in [("edit_message", edit), ("delete_message", delete)]:
                with self.assertRaisesRegex(TelyxError, "outgoing_message_mismatch"):
                    await self.session.prepare(action, req)
        self.client.edit_message.assert_not_awaited()
        self.client.delete_messages.assert_not_awaited()
        # Native outgoing private messages can have no explicit sender_id.
        self.client.get_messages.return_value = native_message()
        self.client.edit_message.return_value = native_message(text="Changed")
        result = await (await self.session.prepare("edit_message", edit))()
        self.assertEqual(result["text"], "Changed")
        self.client.edit_message.assert_awaited_once_with(self.bot, 71, "Changed", parse_mode=None,
                                                        formatting_entities=[])
        self.client.edit_message.return_value = native_message(text="Changed",
            entities=[types.MessageEntityBold(offset=0, length=7)])
        with self.assertRaisesRegex(TelyxError, "unconfirmed_message_entities"):
            await (await self.session.prepare("edit_message", edit))()
        self.client.get_messages.side_effect = [native_message(), None]
        self.client.delete_messages.return_value = [types.messages.AffectedMessages(pts=1, pts_count=1)]
        result = await (await self.session.prepare("delete_message", delete))()
        self.assertEqual(result, {"message_id": 71, "revoke": True, "absence_confirmed": True})
        self.client.delete_messages.assert_awaited_once_with(self.bot, [71], revoke=True)
        self.client.get_messages.side_effect = [native_message(), RuntimeError("read failed")]
        with self.assertRaisesRegex(TelyxError, "delete_verification_unavailable"):
            await (await self.session.prepare("delete_message", delete))()
        self.client.get_messages.side_effect = [native_message(), native_message()]
        with self.assertRaisesRegex(TelyxError, "unconfirmed_delete_result"):
            await (await self.session.prepare("delete_message", delete))()

    async def test_reply_keyboard_exact_key_and_unsupported_action(self):
        buttons = (types.KeyboardButton(text="Option", type=types.ButtonTypeDefault()),
                   types.KeyboardButton(text="Contact", type=types.ButtonTypeRequestPhone()))
        native = native_message(outgoing=False, reply_markup=reply_keyboard(*buttons))
        projected = serialize_message(native, "main", 101, 202)
        key = projected["buttons"][0][0]["button_key"]
        self.client.get_messages.return_value = native
        req = request(Click, message_id=71, row=0, column=0, button_key=key)
        self.client.send_message.return_value = native_message(mid=72, text="Option")
        result = await (await self.session.prepare("click", req))()
        self.assertEqual(result["button_action"], "reply_text")
        self.assertEqual(result["message_id"], 72)
        self.assertEqual(result["button_message_id"], 71)
        self.client.send_message.assert_awaited_once_with(self.bot, "Option", parse_mode=None)
        for invalid in ["unscoped", serialize_message(native, "test", 101, 202)["buttons"][0][0]["button_key"]]:
            with self.assertRaisesRegex(TelyxError, "button_identity_changed"):
                await self.session.prepare("click", request(Click, message_id=71, row=0, column=0, button_key=invalid))
        contact_key = projected["buttons"][0][1]["button_key"]
        with self.assertRaisesRegex(TelyxError, "button_action_not_supported"):
            await self.session.prepare("click", request(Click, message_id=71,row=0,column=1,button_key=contact_key))
        self.client.send_message.assert_awaited_once()
        self.client.assert_not_awaited()


class JournalCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        self.core = Core(self.state, adapter=FakeSession)

    async def asyncTearDown(self):
        await self.core.close()
        self.temp.cleanup()

    async def test_legacy_send_click_fingerprint_and_new_actions(self):
        session = self.core.sessions["alice"]
        await session.identity("probe")
        scope = encode(["main", "alice", "probe"])
        # Fingerprints generated by the prior version without the new fields.
        for method, data, model in [
            ("send", {**SCOPE,"operation_id":"legacy-send","text":"old"}, Send),
            ("click", {**SCOPE,"operation_id":"legacy-click","message_id":12,
                      "row":0,"column":0,"callback_key":"v2:old"}, Click),
        ]:
            req = model.model_validate(data)
            created, _ = self.core.journal.begin(req.operation_id, scope, digest([method, data]),
                                                operation_intent(method, req))
            self.assertTrue(created)
            recorded = self.core.journal.finish(req.operation_id, {"ok":True,"outcome":"confirmed",
                         "operation_id":req.operation_id,"result":{"message_id":12}})
            result = await self.core.dispatch(method, data)
            self.assertEqual(result["result"], recorded["result"])
        self.assertEqual(session.sent, [])
        for method, args in [("edit_message", {"message_id":12,"text":"new"}),
                             ("delete_message", {"message_id":12,"revoke":False})]:
            payload = {**SCOPE,"operation_id":method,**args}
            result = await self.core.dispatch(method, payload)
            self.assertTrue(result["ok"], result)
            self.assertEqual(await self.core.dispatch(method,payload), result)
            self.assertEqual(result["intent"]["message_id"], 12)
        self.assertEqual(session.sent, ["edit_message","delete_message"])
        changed = await self.core.dispatch("send", {**SCOPE,"operation_id":"legacy-send","text":"old","reply_to":12})
        self.assertEqual(changed["error"]["kind"], "operation_identity_conflict")

    async def test_scenario_preflight_text_and_button_identity(self):
        first = step("first", "send", {"text":"no effect"})
        invalid = [
            step("bad","edit_message",{"message_id":ref("first","result","message_id"),
                                      "text":"x","entities":[{"kind":"MessageEntityBold","offset":0,"length":2}]}),
            step("bad","click",{"message_id":ref("first","result","message_id"),"row":0,"column":0}),
            step("bad","click",{"message_id":ref("first","result","message_id"),"row":0,"column":0,
                               "callback_key":"a","button_key":"b"}),
        ]
        for i,last in enumerate(invalid):
            result=await self.core.dispatch("scenario_run",{"run_id":str(i),"steps":[first,last]})
            self.assertEqual(result["error"]["kind"],"invalid_request", result)
        self.assertEqual(self.core.sessions["alice"].sent, [])
