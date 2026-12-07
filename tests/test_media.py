# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Offline tests with actual native message/update types and synthetic effects."""
import asyncio
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from telethon import TelegramClient, events, types
from telethon.sessions import MemorySession

from telyx.config import TelyxError
from telyx.core import Core, operation_intent
from telyx.models import Send, SendMedia
from telyx.scenario import operation_id
from telyx.store import digest, encode
from telyx.telegram import TelegramAccount, media_summary, serialize_message
from fixture_core import FakeSession, SCOPE, config
from fixture_scenarios import ref, step


from fixture_media import CONTENT, CONTENT64, media_args, document, photo, message


class NativeMediaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = TelegramAccount(SimpleNamespace(network="main"), Mock(), Mock(), Mock(), Mock())
        self.session.user_id = 101
        self.bot = types.User(id=202, bot=True, username="fixture_bot")
        self.client = AsyncMock()
        self.session.resolve = AsyncMock(return_value=(self.client, self.bot))
        self.session.client=self.client
        self.session.targets["probe"]=self.bot

    def downloaded(self, content):
        async def native_download(message, file, **options):
            if file is bytes:
                return content
            # The native SDK writes chunks to a supplied stream and returns
            # the same stream for successful photo/document downloads.
            middle = len(content) // 2
            self.assertEqual(file.tell(), 0)
            file.write(content[:middle])
            self.assertEqual(file.tell(), middle)
            file.write(content[middle:])
            return file
        self.client.download_media.side_effect = native_download

    async def test_exact_native_upload_bytes_and_safe_metadata(self):
        media = document(types.DocumentAttributeFilename(file_name="fixture.bin"))
        request = SendMedia.model_validate(media_args(filename="/not-a-real-path/fixture.bin"))
        captured = []
        async def upload(peer, stream, **kwargs):
            self.assertIs(peer, self.bot)
            self.assertEqual(stream.read(), CONTENT)
            self.assertEqual(stream.name, request.filename)
            self.assertEqual(kwargs, {"caption": request.caption,
                                     "force_document": True, "parse_mode": None})
            captured.append(stream)
            return message(media)
        self.client.send_file.side_effect = upload
        invoke = await self.session.prepare("send_media", request)
        self.client.send_file.assert_not_called()
        result = await invoke()
        self.assertTrue(captured[0].closed)
        self.assertEqual(result["media"], {"kind": "document", "name": "fixture.bin",
                                         "mime_type": "application/octet-stream", "size": len(CONTENT)})
        self.assertEqual(result["message_id"], 71)
        self.assertNotIn(CONTENT64, encode(result))
        self.assertNotIn("synthetic-reference", encode(result))
        self.assertNotIn("access_hash", encode(result))
        self.client.send_file.assert_awaited_once()

    async def test_native_photo_and_document_acknowledgement(self):
        self.client.send_file.return_value = message(photo())
        req = SendMedia.model_validate(media_args(force_document=False))
        result = await (await self.session.prepare("send_media", req))()
        self.assertEqual(result["media"], {"kind": "photo", "mime_type": "image/jpeg",
                                         "size": 400, "width": 100, "height": 150})
        for invalid in (message(photo()), message(document(size=0)),
                        message(document(), peer=203), message(document(), outgoing=False),
                        message(document(), text="different"), message(None),
                        message(types.MessageMediaDocument(document=types.DocumentEmpty(id=5)))):
            self.client.send_file.return_value = invalid
            req = SendMedia.model_validate(media_args())
            with self.assertRaisesRegex(TelyxError, "unconfirmed_media_send_result"):
                await (await self.session.prepare("send_media", req))()

    async def test_native_media_summary_classification_and_redaction(self):
        token = "123456789:" + "s" * 35
        video = types.DocumentAttributeVideo(duration=2.5, w=60, h=90)
        animated = types.DocumentAttributeAnimated()
        for attrs, expected in (
            ([video], "video"),
            ([video, animated], "animation"),
            ([animated, video], "animation"),
            ([types.DocumentAttributeVideo(duration=1, w=4, h=4, round_message=True)], "video_note"),
            ([types.DocumentAttributeAudio(duration=2, title=token)], "audio"),
            ([types.DocumentAttributeAudio(duration=2, voice=True)], "voice"),
            ([video, types.DocumentAttributeSticker(alt="x", stickerset=types.InputStickerSetEmpty())], "sticker"),
        ):
            value = media_summary(document(*attrs, types.DocumentAttributeFilename(file_name=token)))
            self.assertEqual(value["kind"], expected)
            self.assertNotIn(token, encode(value))
            self.assertNotIn("synthetic-reference", encode(value))
        self.assertIsNone(media_summary(types.MessageMediaEmpty()))
        plain = serialize_message(message(), "main", 101, 202)
        self.assertFalse(plain["has_media"])
        self.assertNotIn("media", plain)
        self.assertEqual(media_summary(types.MessageMediaUnsupported()),
                         {"kind": "MessageMediaUnsupported"})

    async def test_live_photo_keeps_both_native_components(self):
        from telyx.native_file_content import media_fidelity
        live=photo()
        live.live_photo=True
        live.video=document(types.DocumentAttributeVideo(duration=2,w=100,h=150)).document
        result=media_summary(live)
        self.assertEqual(result["kind"],"live_photo")
        self.assertEqual(result["photo_id"],988)
        self.assertEqual(result["video"]["document_id"],987)
        self.assertEqual(media_fidelity(live),("live_photo",988,987))
        self.assertNotIn("synthetic-reference",str(result))

    async def test_live_photo_download_selects_independent_components(self):
        live = photo()
        live.live_photo = True
        live.video = document(types.DocumentAttributeVideo(duration=2,w=100,h=150)).document
        native = message(live)
        self.client.get_messages.return_value = native
        self.downloaded(b"p" * 400)
        still = await self.session.download_media("probe",71,False)
        self.assertEqual(still["live_photo_component"],"photo")
        self.assertEqual(still["content_size"],400)
        self.assertEqual(still["photo_variant"],"x")
        self.downloaded(CONTENT)
        motion = await self.session.download_media("probe",71,True,live_photo_component="video")
        self.assertEqual(motion["live_photo_component"],"video")
        self.assertEqual(motion["content_base64"],CONTENT64)
        self.assertNotIn("photo_variant",motion)
        self.client.download_media.assert_awaited_with(live.video,file=bytes)
        live.video = None
        with self.assertRaisesRegex(TelyxError,"live_photo_video_unavailable"):
            await self.session.download_media("probe",71,False,live_photo_component="video")
        self.client.get_messages.return_value = message(photo())
        with self.assertRaisesRegex(TelyxError,"live_photo_required"):
            await self.session.download_media("probe",71,False,live_photo_component="video")

    async def test_history_does_not_accept_foreign_chat(self):
        self.client.get_messages.return_value = [message(document(), peer=203)]
        with self.assertRaisesRegex(TelyxError, "history_message_mismatch"):
            await self.session.history("probe", 5, None)
        self.client.get_messages.return_value = [message(photo(), outgoing=False)]
        result = await self.session.history("probe", 5, None)
        self.assertEqual(result[0]["media"]["kind"], "photo")

    async def test_history_limit_counts_ordinary_messages_across_service_rows(self):
        service = lambda mid: types.MessageService(id=mid, peer_id=types.PeerUser(202),
            date=None, action=types.MessageActionPinMessage())
        inventory = [service(75), message(mid=74), service(73), message(mid=72), service(71)]
        async def read(entity, *, limit, offset_id):
            self.assertIs(entity, self.bot)
            return [m for m in inventory if not offset_id or m.id < offset_id][:limit]
        self.client.get_messages.side_effect = read
        first = await self.session.history("probe", 1, None)
        self.assertEqual([m["message_id"] for m in first], [74])
        second = await self.session.history("probe", 1, 74)
        self.assertEqual([m["message_id"] for m in second], [72])
        self.assertEqual(await self.session.history("probe", 1, 72), [])
        self.assertEqual([m["message_id"] for m in await self.session.history("probe", 2, None)], [74, 72])

    async def test_history_rejects_unverified_service_cursor(self):
        def service(mid, peer=202):
            return types.MessageService(id=mid, peer_id=types.PeerUser(peer),
                date=None, action=types.MessageActionPinMessage())
        for pages in ([[service(75, peer=203)]], [[service(75)], [service(75)]]):
            self.client.get_messages.side_effect = pages
            with self.assertRaisesRegex(TelyxError, "history_message_mismatch"):
                await self.session.history("probe", 1, None)

        async def changed_context(*args, **kwargs):
            self.session.targets.pop("probe")
            return [service(75)]
        self.client.get_messages.side_effect = changed_context
        with self.assertRaisesRegex(TelyxError, "membership_context_changed"):
            await self.session.history("probe", 1, None)

    async def test_download_native_document_and_photo_without_path_access(self):
        native = message(document(types.DocumentAttributeFilename(file_name="/not-a-local-path/fixture.bin")))
        self.client.get_messages.return_value = native
        self.downloaded(CONTENT)
        expected = {"message_id": 71, "media": media_summary(native.media),
                    "content_size": len(CONTENT), "content_sha256": hashlib.sha256(CONTENT).hexdigest()}
        self.assertEqual(await self.session.download_media("probe", 71, True),
                         {**expected, "content_base64": CONTENT64})
        self.client.get_messages.assert_awaited_once_with(self.bot, ids=71)
        self.client.download_media.assert_awaited_once_with(native, file=bytes)
        self.assertEqual(await self.session.download_media("probe", 71, False), expected)
        self.client.get_messages.return_value = message(photo(), outgoing=False)
        self.downloaded(b"p" * 400)
        result = await self.session.download_media("probe", 71, False)
        self.assertEqual(result["media"]["kind"], "photo")
        self.assertEqual(result["content_size"], 400)
        self.assertEqual(result["photo_variant"], "x")
        self.assertEqual(self.client.download_media.call_args.kwargs["thumb"], "x")
        self.assertIsNot(self.client.download_media.call_args.kwargs["file"], bytes)
        self.assertEqual(result["content_sha256"], hashlib.sha256(b"p" * 400).hexdigest())
        self.assertNotIn("content_base64", result)
        self.assertNotIn("synthetic-reference", encode(result))

    async def test_download_rejects_wrong_message_and_unconfirmed_content(self):
        for native in (None, message(document(), peer=203), message(document(), mid=72)):
            self.client.get_messages.return_value = native
            with self.assertRaisesRegex(TelyxError, "media_message_unavailable"):
                await self.session.download_media("probe", 71, True)
        for media in (None, types.MessageMediaUnsupported(),
                      types.MessageMediaDocument(document=types.DocumentEmpty(id=5))):
            self.client.get_messages.return_value = message(media)
            with self.assertRaisesRegex(TelyxError, "downloadable_media_required"):
                await self.session.download_media("probe", 71, True)
        self.client.download_media.assert_not_awaited()
        self.client.get_messages.return_value = message(document())
        for content in (None, "not bytes", b"partial"):
            self.client.download_media.return_value = content
            with self.assertRaisesRegex(TelyxError, "unconfirmed_media_download"):
                await self.session.download_media("probe", 71, True)
        self.client.get_messages.return_value = message(document(size=0))
        self.downloaded(b"")
        self.assertEqual((await self.session.download_media("probe", 71, False))["content_size"], 0)

    async def test_photo_download_selects_still_variant_and_checks_size(self):
        media = photo()
        media.photo.sizes.append(types.PhotoSizeProgressive(type="y", w=200, h=300, sizes=[500, 800]))
        media.photo.video_sizes = [types.VideoSize(type="v", w=400, h=500, size=1000)]
        native = message(media)
        self.client.get_messages.return_value = native
        self.downloaded(b"p" * 800)
        result = await self.session.download_media("probe", 71, False)
        self.assertEqual(result["photo_variant"], "y")
        self.assertEqual(result["content_size"], 800)
        self.assertEqual(self.client.download_media.call_args.kwargs["thumb"], "y")
        self.assertIsNot(self.client.download_media.call_args.kwargs["file"], bytes)
        self.downloaded(b"partial")
        with self.assertRaisesRegex(TelyxError, "unconfirmed_media_download"):
            await self.session.download_media("probe", 71, False)
        media.photo.sizes = [types.PhotoSizeEmpty(type="x")]
        with self.assertRaisesRegex(TelyxError, "downloadable_media_required"):
            await self.session.download_media("probe", 71, False)

    async def test_native_sdk_cached_photo_stream_contract(self):
        # Exercise Telethon's real public download_media implementation,
        # including its file-like sink and native cached-photo handling.
        client = TelegramClient(MemorySession(), 1, "synthetic")
        media = photo()
        media.photo.sizes = [types.PhotoCachedSize(type="m", w=20, h=30, bytes=CONTENT)]
        native = message(media)
        with patch.object(client, "get_messages", AsyncMock(return_value=native)):
            self.session.resolve.return_value = (client, self.bot)
            self.session.client=client
            for include_content in (True, False):
                result = await self.session.download_media("probe", 71, include_content)
                self.assertEqual(result["content_sha256"], hashlib.sha256(CONTENT).hexdigest())
                self.assertEqual(result["content_size"], len(CONTENT))
                self.assertEqual(result["photo_variant"], "m")
                self.assertEqual("content_base64" in result, include_content)

    async def test_native_delete_dispatch_excludes_channel_namespace(self):
        self.session.targets = {"probe": self.bot}
        for raw in (types.UpdateDeleteMessages(messages=[71, 99], pts=1, pts_count=1),
                    types.UpdateDeleteChannelMessages(channel_id=202, messages=[71], pts=2, pts_count=1)):
            event = events.MessageDeleted.build(raw)
            event.original_update = raw
            await self.session._observe_deleted(event)
        self.session.deleted.assert_called_once_with(101, {"probe": 202}, [71, 99])


class ObservationSession(FakeSession):
    def __init__(self, account, bind, observe, deleted, invalidate):
        super().__init__(account, bind, observe, deleted, invalidate)
        self.bots = {"probe": 202, "other": 203}
        self.uploads = []
        self.downloads = []
        self.history_messages = {"probe": [], "other": []}

    async def identity(self, target):
        self.bot_id = self.bots[target]
        return await super().identity(target)

    async def history(self, target, limit, before_id):
        await self.identity(target)
        return self.history_messages[target]

    async def download_media(self, target, message_id, include_content):
        await self.identity(target)
        self.downloads.append((target, message_id, include_content))
        result = {"message_id": message_id, "media": {"kind": "document"},
                  "content_size": len(CONTENT), "content_sha256": hashlib.sha256(CONTENT).hexdigest()}
        if include_content:
            result["content_base64"] = CONTENT64
        return result

    async def prepare(self, action, req, *, authorize=lambda: None):
        if action != "send_media":
            return await super().prepare(action, req, authorize=authorize)
        await self.identity(req.target)
        async def invoke():
            self.uploads.append((req.operation_id, req.content))
            self.entered.set()
            await self.release.wait()
            if self.failure is not None:
                raise self.failure
            result = serialize_message(message(document(
                types.DocumentAttributeFilename(file_name=req.filename)),
                peer=self.bots[req.target], text=req.caption), self.account.network,
                self.user_id, self.bots[req.target])
            return result
        return invoke


class MediaAndDeletionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        self.core = Core(self.state, adapter=ObservationSession)

    async def asyncTearDown(self):
        if self.core is not None:
            for session in self.core.sessions.values():
                session.release.set()
            await self.core.close()
        self.temp.cleanup()

    async def restart(self):
        await self.core.close()
        self.core = Core(self.state, adapter=ObservationSession)

    async def identity(self, account="alice", network="main", target="probe"):
        result = await self.core.dispatch("identity", {"network": network, "account": account, "target": target})
        self.assertTrue(result["ok"], result)

    async def deletions(self, **scope):
        result = await self.core.dispatch("events", {**SCOPE, **scope})
        self.assertTrue(result["ok"], result)
        return [e for e in result["result"] if e["kind"] == "delete"]

    async def test_durable_media_intent_replay_and_deletion_after_restart(self):
        first = await self.core.dispatch("send_media", media_args())
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["intent"]["content_sha256"], hashlib.sha256(CONTENT).hexdigest())
        self.assertEqual(first["intent"]["content_size"], len(CONTENT))
        self.assertEqual(first["intent"]["caption_sha256"], hashlib.sha256(b"fixture caption").hexdigest())
        self.assertEqual(await self.core.dispatch("send_media", media_args()), first)
        self.assertEqual(self.core.sessions["alice"].uploads, [("media", CONTENT)])
        rows = self.core.journal.db.execute("SELECT intent,response,fingerprint FROM operations").fetchall()
        self.assertNotIn(CONTENT64, encode(rows))
        self.assertNotIn(CONTENT.decode(), encode(rows))
        different = await self.core.dispatch("send_media", media_args(content_base64="eA=="))
        self.assertEqual(different["error"]["kind"], "operation_identity_conflict")
        await self.restart()
        self.assertEqual(await self.core.dispatch("send_media", media_args()), first)
        self.assertEqual(self.core.sessions["alice"].uploads, [])
        await self.identity()
        session = self.core.sessions["alice"]
        session.deleted(session.user_id, {"probe": 202}, [71, 71, 999])
        events_ = await self.deletions()
        self.assertEqual([e["message_id"] for e in events_], [71])
        self.assertEqual(events_[0]["correlation_basis"], "prior_message_identity")
        self.assertEqual(events_[0]["identity"], first["identity"])

    async def test_invalid_base64_rejected_before_effect_and_uncertain_not_retried(self):
        invalid = await self.core.dispatch("send_media", media_args(content_base64="not base64!"))
        self.assertEqual(invalid["error"]["kind"], "invalid_request")
        self.assertEqual(self.core.sessions["alice"].uploads, [])
        self.core.sessions["alice"].failure = TimeoutError()
        result = await self.core.dispatch("send_media", media_args())
        self.assertEqual(result["outcome"], "outcome_unknown")
        await self.restart()
        self.assertEqual(await self.core.dispatch("send_media", media_args()), result)
        self.assertEqual(self.core.sessions["alice"].uploads, [])

    async def test_concurrent_media_duplicate_is_one_effect(self):
        session = self.core.sessions["alice"]
        session.release.clear()
        first = asyncio.create_task(self.core.dispatch("send_media", media_args()))
        await session.entered.wait()
        second = await self.core.dispatch("send_media", media_args())
        self.assertEqual(second["outcome"], "pending")
        session.release.set()
        self.assertTrue((await first)["ok"])
        self.assertEqual(session.uploads, [("media", CONTENT)])

    async def test_delete_scoping_unknown_ids_conflicts_and_account_network_isolation(self):
        await self.identity()
        await self.identity(target="other")
        await self.identity(account="bob", network="test")
        alice = self.core.sessions["alice"]
        bob = self.core.sessions["bob"]
        alice.observe("probe", {"kind": "message", "message_id": 11})
        alice.observe("other", {"kind": "edit", "message_id": 12})
        alice.observe("probe", {"kind": "message", "message_id": 13})
        alice.observe("other", {"kind": "message", "message_id": 13})
        bob.observe("probe", {"kind": "message", "message_id": 14})
        alice.deleted(999, {"probe": 202, "other": 203}, [11])
        alice.deleted(101, {"probe": 202, "other": 203}, [11, 12, 13, 14, 999])
        self.assertEqual([e["message_id"] for e in await self.deletions()], [11])
        self.assertEqual([e["message_id"] for e in await self.deletions(target="other")], [12])
        self.assertEqual(await self.deletions(account="bob", network="test"), [])
        bob.deleted(101, {"probe": 202}, [11, 14])
        self.assertEqual([e["message_id"] for e in await self.deletions(account="bob", network="test")], [14])
        # A conflicting association cannot become certain just because
        # its second peer is no longer in the active target set.
        alice.deleted(101, {"probe": 202}, [13])
        self.assertEqual([e["message_id"] for e in await self.deletions()], [11])

    async def test_same_peer_alias_and_invalidated_binding(self):
        session = self.core.sessions["alice"]
        session.bots["other"] = 202
        await self.identity()
        await self.identity(target="other")
        session.observe("probe", {"kind": "message", "message_id": 51})
        session.deleted(101, {"probe": 202, "other": 202}, [51])
        self.assertEqual([e["message_id"] for e in await self.deletions()], [51])
        self.assertEqual([e["message_id"] for e in await self.deletions(target="other")], [51])
        from telyx.store import binding_scope
        self.core.journal.invalidate(binding_scope("main", "alice", ("target", "other")))
        session.observe("probe", {"kind": "message", "message_id": 52})
        session.deleted(101, {"probe": 202, "other": 202}, [52])
        self.assertEqual([e["message_id"] for e in await self.deletions()], [51, 52])
        await self.identity(target="other")
        self.assertEqual([e["message_id"] for e in await self.deletions(target="other")], [51])

    async def test_history_remembers_identity_without_fabricating_observations(self):
        session = self.core.sessions["alice"]
        session.history_messages["probe"] = [{"message_id": 41, "text": "synthetic"}]
        result = await self.core.dispatch("history", SCOPE)
        self.assertTrue(result["ok"])
        self.assertEqual((await self.core.dispatch("events", SCOPE))["result"], [])
        await self.restart()
        await self.identity()
        session = self.core.sessions["alice"]
        # A missing history entry alone is not a deletion event.
        self.assertTrue((await self.core.dispatch("history", SCOPE))["ok"])
        self.assertEqual(await self.deletions(), [])
        session.deleted(101, {}, [41])
        session.deleted(101, {"probe": 203}, [41])
        self.assertEqual(await self.deletions(), [])
        session.deleted(101, {"probe": 202}, [41])
        self.assertEqual([e["message_id"] for e in await self.deletions()], [41])

    async def test_download_is_scoped_read_and_records_only_message_association(self):
        session = self.core.sessions["alice"]
        for args in ({**SCOPE, "message_id": "41"}, {**SCOPE, "message_id": 0},
                     {**SCOPE, "message_id": 41, "include_content": "false"}):
            value = await self.core.dispatch("download_media", args)
            self.assertEqual(value["error"]["kind"], "invalid_request")
        value = await self.core.dispatch("download_media", {**SCOPE, "network": "test", "message_id": 41})
        self.assertEqual(value["error"]["kind"], "account_network_mismatch")
        self.assertFalse(session.downloads)
        result = await self.core.dispatch("download_media", {**SCOPE, "message_id": 41})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["content_base64"], CONTENT64)
        self.assertEqual(session.downloads, [("probe", 41, True)])
        self.assertEqual(self.core.journal.db.execute("SELECT COUNT(*) FROM operations").fetchone()[0], 0)
        self.assertEqual((await self.core.dispatch("events", SCOPE))["result"], [])
        await self.restart()
        await self.identity()
        session = self.core.sessions["alice"]
        session.deleted(101, {"probe": 202}, [41])
        self.assertEqual([e["message_id"] for e in await self.deletions()], [41])

    async def test_scenario_download_assertion_retains_hash_not_content_and_replays(self):
        plan = {"run_id": "media-digest", "steps": [
            step("upload", "send_media", {"filename": "fixture.bin", "content_base64": CONTENT64,
                                          "force_document": True}),
            step("download", "download_media", {"message_id": ref("upload", "result", "message_id")}),
            step("assert", "assert", {"actual": ref("download", "result", "content_sha256"),
                                      "equals": hashlib.sha256(CONTENT).hexdigest()}),
        ]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.core.sessions["alice"].downloads, [("probe", 71, False)])
        self.assertNotIn(CONTENT64, encode(self.core.scenarios.store.rows(plan["run_id"])))
        await self.restart()
        self.assertEqual(await self.core.dispatch("scenario_run", plan), result)
        self.assertFalse(self.core.sessions["alice"].downloads)
        self.assertFalse(self.core.sessions["alice"].uploads)

    async def test_upgrade_v1_message_index_preserves_prior_journal(self):
        await self.identity()
        self.core.sessions["alice"].observe("probe", {"kind": "message", "message_id": 31})
        req = Send.model_validate({**SCOPE, "operation_id": "old-send", "text": "synthetic"})
        scope = encode(["main", "alice", "probe"])
        self.core.journal.begin(req.operation_id, scope, digest(["send", req.model_dump()]),
                                operation_intent("send", req))
        self.core.journal.finish(req.operation_id, {"ok": True, "operation_id": req.operation_id,
                                "outcome": "confirmed", "result": {"message_id": 32}})
        tables = ("identities", "operations", "events", "scenario_runs", "scenario_steps")
        def original_rows():
            return {t: self.core.journal.db.execute("SELECT rowid,* FROM "+t+" ORDER BY rowid").fetchall()
                    for t in tables}
        before = original_rows()
        # Remove only the new index in this disposable synthetic fixture to
        # reproduce a database from the previously integrated version.
        with self.core.journal.db:
            self.core.journal.db.execute("DROP TABLE message_peers")
        await self.restart()
        self.assertEqual(original_rows(), before)
        self.assertEqual(self.core.journal.db.execute("PRAGMA user_version").fetchone()[0], 3)
        self.assertEqual(self.core.journal.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        await self.identity()
        self.core.sessions["alice"].deleted(101, {"probe": 202}, [31, 32])
        self.assertEqual([e["message_id"] for e in await self.deletions()], [31, 32])

    async def test_media_scenario_recovery_reuses_operation_and_delete_reference(self):
        plan = {"run_id": "media-journey", "steps": [
            step("upload", "send_media", {"filename": "fixture.bin",
                 "content_base64": CONTENT64, "force_document": True}),
            step("wait", "wait_event", {"after": 0,
                 "match": {"kind": "delete", "message_id": ref("upload", "result", "message_id")},
                 "timeout_seconds": 1}),
            step("assert", "assert", {"actual": ref("upload", "result", "media", "kind"),
                                      "equals": "document"}),
        ]}
        with patch.object(self.core.scenarios.store, "finish_step", side_effect=sqlite3.OperationalError("synthetic")):
            result = await self.core.dispatch("scenario_run", plan)
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["steps"][0]["operation_id"], operation_id("media-journey", "upload"))
        self.assertEqual(self.core.sessions["alice"].uploads, [(operation_id("media-journey", "upload"), CONTENT)])
        await self.restart()
        await self.identity()
        self.core.sessions["alice"].deleted(101, {"probe": 202}, [71])
        result = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][1]["response"]["result"]["kind"], "delete")
        self.assertEqual(self.core.sessions["alice"].uploads, [])
        self.assertEqual(await self.core.dispatch("scenario_run", plan), result)
        self.assertNotIn(CONTENT64, encode(self.core.scenarios.store.rows(plan["run_id"])))

    async def test_invalid_literal_media_data_preflight_with_dynamic_caption(self):
        plan = {"run_id": "invalid-media", "steps": [
            step("send", "send", {"text": "must not send"}),
            step("media", "send_media", {"filename": "file.bin", "content_base64": "invalid!",
                                         "caption": ref("send", "result", "text")}),
        ]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertEqual(result["error"]["kind"], "invalid_request")
        self.assertEqual(self.core.sessions["alice"].sent, [])
        self.assertEqual(self.core.sessions["alice"].uploads, [])


if __name__ == "__main__":
    unittest.main()
