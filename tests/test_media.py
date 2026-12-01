"""Offline tests with actual native message/update types and synthetic effects."""
import asyncio
import base64
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from telethon import events, types

from telyx.config import TelyxError
from telyx.core import Core, operation_intent
from telyx.models import Send, SendMedia
from telyx.scenario import operation_id
from telyx.store import digest, encode
from telyx.telegram import TelegramAccount, media_summary, serialize_message
from test_core import FakeSession, SCOPE, config
from test_scenario import ref, step


CONTENT = b"synthetic media fixture"
CONTENT64 = base64.b64encode(CONTENT).decode()


def media_args(operation="media", **values):
    return {**SCOPE, "operation_id": operation, "filename": "fixture.bin",
            "content_base64": CONTENT64, "caption": "fixture caption",
            "force_document": True, **values}


def document(*attributes, size=len(CONTENT), mime_type="application/octet-stream"):
    return types.MessageMediaDocument(document=types.Document(
        id=987, access_hash=456, file_reference=b"synthetic-reference", date=None,
        mime_type=mime_type, size=size, dc_id=1, attributes=list(attributes)))


def photo():
    return types.MessageMediaPhoto(photo=types.Photo(
        id=988, access_hash=457, file_reference=b"synthetic-reference", date=None,
        sizes=[types.PhotoSize(type="x", w=100, h=150, size=400)], dc_id=1))


def message(media=None, *, mid=71, peer=202, outgoing=True, text="fixture caption"):
    return types.Message(id=mid, peer_id=types.PeerUser(peer),
                         from_id=types.PeerUser(101 if outgoing else peer),
                         message=text, out=outgoing, media=media)


class NativeMediaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = TelegramAccount(SimpleNamespace(network="main"), Mock(), Mock(), Mock())
        self.session.user_id = 101
        self.bot = types.User(id=202, bot=True, username="fixture_bot")
        self.client = AsyncMock()
        self.session.resolve = AsyncMock(return_value=(self.client, self.bot))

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

    async def test_history_does_not_accept_foreign_chat(self):
        self.client.get_messages.return_value = [message(document(), peer=203)]
        with self.assertRaisesRegex(TelyxError, "history_message_mismatch"):
            await self.session.history("probe", 5, None)
        self.client.get_messages.return_value = [message(photo(), outgoing=False)]
        result = await self.session.history("probe", 5, None)
        self.assertEqual(result[0]["media"]["kind"], "photo")

    async def test_native_delete_dispatch_excludes_channel_namespace(self):
        self.session.targets = {"probe": self.bot}
        for raw in (types.UpdateDeleteMessages(messages=[71, 99], pts=1, pts_count=1),
                    types.UpdateDeleteChannelMessages(channel_id=202, messages=[71], pts=2, pts_count=1)):
            event = events.MessageDeleted.build(raw)
            event.original_update = raw
            await self.session._observe_deleted(event)
        self.session.deleted.assert_called_once_with(101, {"probe": 202}, [71, 99])


class ObservationSession(FakeSession):
    def __init__(self, account, bind, observe, deleted):
        super().__init__(account, bind, observe, deleted)
        self.bots = {"probe": 202, "other": 203}
        self.uploads = []
        self.history_messages = {"probe": [], "other": []}

    async def identity(self, target):
        self.bot_id = self.bots[target]
        return await super().identity(target)

    async def history(self, target, limit, before_id):
        await self.identity(target)
        return self.history_messages[target]

    async def prepare(self, action, req):
        if action != "send_media":
            return await super().prepare(action, req)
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
        self.assertEqual(self.core.journal.db.execute("PRAGMA user_version").fetchone()[0], 1)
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
