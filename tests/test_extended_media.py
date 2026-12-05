# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import tempfile
from contextlib import asynccontextmanager
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from telethon import types, errors
from telyx.config import TelyxError
from telyx.core import Core
from telyx.models import SendMedia, SendAlbum
from telyx.telegram import TelegramAccount
from telyx.store import encode
from fixture_core import FakeSession, SCOPE, config
from fixture_media import CONTENT, CONTENT64, document, media_args, message, photo
from fixture_scenarios import ref, step


def album_items():
    return [{"filename":"one.bin","content_base64":CONTENT64,"caption":"First",
             "expected_kind":"document"},
            {"filename":"two.bin","content_base64":CONTENT64,"caption":"Second",
             "entities":[{"kind":"MessageEntityBold","offset":0,"length":6}],
             "expected_kind":"document"}]


class ExtendedMediaNativeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = TelegramAccount(SimpleNamespace(network="main"),Mock(),Mock(),Mock(),Mock())
        self.session.user_id = 101
        self.bot = types.User(id=202,bot=True,username="fixture_bot")
        self.client = AsyncMock()
        self.session.resolve = AsyncMock(return_value=(self.client,self.bot))

    async def test_native_voice_video_note_and_reply(self):
        self.client.get_messages.return_value = message(photo(), mid=50, outgoing=False)
        for key, expected_kind, attribute in [
            ("voice_note","voice",types.DocumentAttributeAudio(duration=1,voice=True)),
            ("video_note","video_note",types.DocumentAttributeVideo(duration=1,w=64,h=64,round_message=True)),
        ]:
            req = SendMedia.model_validate(media_args(force_document=False,reply_to=50,**{key:True}))
            native = message(document(attribute))
            native.reply_to = types.MessageReplyHeader(reply_to_msg_id=50)
            self.client.send_file.return_value = native
            result = await (await self.session.prepare("send_media",req))()
            self.assertEqual(result["media"]["kind"],expected_kind)
            self.assertEqual(result["reply_to"],50)
            self.assertTrue(self.client.send_file.call_args.kwargs[key])
            if key == "video_note":
                self.assertIs(self.client.send_file.call_args.kwargs["nosound_video"], True)
                # If the provider still adds an animated attribute, the
                # intended round-video presentation has not been confirmed.
                self.client.send_file.return_value = message(document(
                    attribute, types.DocumentAttributeAnimated()))
                with self.assertRaisesRegex(TelyxError,"unconfirmed_media_send_result"):
                    await (await self.session.prepare("send_media",req))()
            else:
                self.assertNotIn("nosound_video", self.client.send_file.call_args.kwargs)
            self.assertEqual(self.client.send_file.call_args.kwargs["reply_to"],50)
            self.client.send_file.return_value = message(document())
            with self.assertRaisesRegex(TelyxError,"unconfirmed_media_send_result"):
                await (await self.session.prepare("send_media",req))()

    async def test_media_and_album_authority_rechecked_after_opening_content(self):
        from telyx.models import FileContent
        for action,req in (
            ("send_media", SendMedia.model_validate(media_args())),
            ("send_album", SendAlbum.model_validate({
                **SCOPE,"operation_id":"album","files":album_items(),"force_document":True})),
        ):
            allowed=True
            streams=[]
            original=FileContent.open_content
            @asynccontextmanager
            async def content(item):
                nonlocal allowed
                async with original(item) as stream:
                    streams.append(stream)
                    allowed=False
                    yield stream
            def authorize():
                if not allowed:
                    raise TelyxError("authority_method_denied")
            with self.subTest(action=action), patch.object(FileContent,"open_content",content):
                invoke=await self.session.prepare(action,req,authorize=authorize)
                with self.assertRaisesRegex(TelyxError,"authority_method_denied"):
                    await invoke()
                self.client.send_file.assert_not_awaited()
                self.assertTrue(streams)
                self.assertTrue(all(stream.closed for stream in streams))

    async def test_album_native_order_format_and_partial_confirmation(self):
        req = SendAlbum.model_validate({**SCOPE,"operation_id":"album","files":album_items(),
                                       "force_document":True})
        first = message(document(),mid=71,text="First")
        second = message(document(),mid=72,text="Second")
        first.grouped_id = second.grouped_id = 777
        second.entities = [types.MessageEntityBold(offset=0,length=6)]
        captured = []
        async def upload(peer, streams, **kwargs):
            self.assertEqual(peer,self.bot)
            self.assertEqual([stream.read() for stream in streams],[CONTENT,CONTENT])
            self.assertEqual([stream.name for stream in streams],["one.bin","two.bin"])
            self.assertEqual(kwargs["caption"],["First","Second"])
            self.assertEqual(len(kwargs["formatting_entities"][1]),1)
            captured.extend(streams)
            return [first,second]
        self.client.send_file.side_effect = upload
        result = await (await self.session.prepare("send_album",req))()
        self.assertEqual(result["groups"],[{"grouped_id":777,"message_ids":[71,72]}])
        self.assertTrue(all(stream.closed for stream in captured))
        self.assertNotIn(CONTENT64,encode(result))
        self.client.send_file.side_effect = None
        for invalid in ([first], [first,first], [first,message(document(),mid=72,peer=999,text="Second")]):
            self.client.send_file.return_value = invalid
            with self.assertRaises(TelyxError):
                await (await self.session.prepare("send_album",req))()


class AlbumSession(FakeSession):
    async def prepare(self,action,req,*,authorize=lambda: None):
        if action != "send_album":
            return await super().prepare(action,req,authorize=authorize)
        await self.identity(req.target)
        async def invoke():
            self.sent.append(req.operation_id)
            if self.failure:
                raise self.failure
            return {"messages":[{"message_id":71},{"message_id":72}],
                    "groups":[{"grouped_id":777,"message_ids":[71,72]}]}
        return invoke


class AlbumDurabilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        self.core = Core(self.state,adapter=AlbumSession)

    async def asyncTearDown(self):
        await self.core.close()
        self.temp.cleanup()

    async def test_album_journal_and_all_message_correlations(self):
        payload = {**SCOPE,"operation_id":"album","files":album_items(),"force_document":True}
        result = await self.core.dispatch("send_album",payload)
        self.assertTrue(result["ok"],result)
        self.assertEqual(len(result["intent"]["files"]),2)
        self.assertNotIn(CONTENT64,encode(self.core.journal.db.execute("SELECT intent,response FROM operations").fetchall()))
        self.assertEqual([row[0] for row in self.core.journal.db.execute(
            "SELECT message_id FROM message_peers ORDER BY message_id")],[71,72])
        await self.core.close()
        self.core = Core(self.state,adapter=AlbumSession)
        self.assertEqual(await self.core.dispatch("send_album",payload),result)
        self.assertEqual(self.core.sessions["alice"].sent,[])
        self.core.sessions["alice"].failure = errors.FloodWaitError(request=None,capture=5)
        changed = {**payload,"operation_id":"partial"}
        uncertain = await self.core.dispatch("send_album",changed)
        self.assertEqual(uncertain["outcome"],"outcome_unknown",uncertain)
        self.assertEqual(await self.core.dispatch("send_album",changed),uncertain)
        self.assertEqual(self.core.sessions["alice"].sent,["partial"])

    async def test_invalid_album_literal_preflight_and_dynamic_caption(self):
        files = album_items()
        files[0]["content_base64"] = "not valid"
        files[0]["caption"] = ref("previous","result","text")
        plan = {"run_id":"bad","steps":[step("previous","send",{"text":"must not send"}),
            step("album","send_album",{"files":files})]}
        result = await self.core.dispatch("scenario_run",plan)
        self.assertEqual(result["error"]["kind"],"invalid_request",result)
        self.assertEqual(self.core.sessions["alice"].sent,[])
        files = album_items()
        files[0]["caption"] = ref("previous","result","text")
        plan = {"run_id":"good","steps":[step("previous","send",{"text":"dynamic"}),
            step("album","send_album",{"files":files})]}
        result = await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
