# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telethon import errors, functions, types, utils

from telyx.config import Config, TelyxError
from telyx.core import Core
from telyx.peers import peer_id
from telyx.telegram import TelegramAccount, serialize_message
from telyx.store import encode
from test_core import config, private_write, SCOPE


BOT = types.User(id=202,bot=True,username="synthetic_bot")
HUMAN = types.User(id=303,first_name="Synthetic human",access_hash=81)
SELF = types.User(id=101,is_self=True,access_hash=82)
GROUP = types.Chat(id=44,title="Synthetic group",photo=types.ChatPhotoEmpty(),
                   participants_count=2,date=None,version=1)
CHANNEL = types.Channel(id=44,title="Synthetic channel",photo=types.ChatPhotoEmpty(),
                        date=None,broadcast=True,access_hash=5)
SUPERGROUP = types.Channel(id=45,title="Synthetic supergroup",photo=types.ChatPhotoEmpty(),
                            date=None,megagroup=True,access_hash=6)
OTHER_CHANNEL = types.Channel(id=46,title="Synthetic other channel",photo=types.ChatPhotoEmpty(),
                              date=None,broadcast=True,access_hash=7)


def native_message(entity, mid=71, sender=None, text="synthetic", outgoing=True):
    peer = (types.PeerChannel(entity.id) if isinstance(entity,types.Channel) else
            types.PeerChat(entity.id) if isinstance(entity,types.Chat) else types.PeerUser(entity.id))
    return types.Message(id=mid,peer_id=peer,from_id=sender or types.PeerUser(101),
                         message=text,out=outgoing,post=isinstance(entity,types.Channel) and bool(entity.broadcast))


class NativeContextSession(TelegramAccount):
    def __init__(self,*args):
        super().__init__(*args)
        self.fake = AsyncMock()
        self.fake.get_entity.side_effect = lambda selector: {
            "synthetic_bot":BOT,peer_id(GROUP):GROUP,peer_id(CHANNEL):CHANNEL,
            peer_id(SUPERGROUP):SUPERGROUP,peer_id(OTHER_CHANNEL):OTHER_CHANNEL,
            HUMAN.id:HUMAN, SELF.id:SELF,
        }[selector]
        self.user_id = 101

    async def _connect_locked(self):
        self.bind("user",self.user_id)
        self.client = self.fake

    async def close(self):
        self.client = None
        self.targets.clear()


class ContextTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        path = self.state/"config.json"
        data = json.loads(path.read_text())
        data["accounts"]["alice"]["targets"].update({
            "group":{"kind":"group","peer_id":peer_id(GROUP)},
            "channel":{"kind":"channel","peer_id":peer_id(CHANNEL)},
            "supergroup":{"kind":"group","peer_id":peer_id(SUPERGROUP)},
            "other_channel":{"kind":"channel","peer_id":peer_id(OTHER_CHANNEL)},
            "human":{"kind":"user","peer_id":HUMAN.id},
            "saved":{"kind":"self","peer_id":SELF.id},
        })
        private_write(path,data)
        self.core = Core(self.state,adapter=NativeContextSession)
        self.session = self.core.sessions["alice"]
        self.client = self.session.fake

    async def asyncTearDown(self):
        await self.core.close()
        self.temp.cleanup()

    async def call(self, target, method, **args):
        return await self.core.dispatch(method,{**SCOPE,"target":target,**args})

    async def test_membership_revocation_during_provider_preflight(self):
        full, read_only = {"mode":"full_management"}, {"mode":"read_only"}
        async def grant(expected, value):
            response=await self.core.dispatch("operator_access_set",{
                "network":"main","account":"alice","expected":expected,"grant":value},
                trusted_caller="operator")
            self.assertTrue(response["ok"],response)
        await grant(None,full)
        entered,release=asyncio.Event(),asyncio.Event()
        async def native(request):
            if isinstance(request,functions.channels.GetParticipantRequest):
                entered.set()
                await release.wait()
                raise errors.UserNotParticipantError(request)
            self.fail("Unexpected native effect after grant revocation")
        self.client.side_effect=native
        task=asyncio.create_task(self.call("channel","membership_join",operation_id="revoked-join"))
        try:
            await asyncio.wait_for(entered.wait(),2)
            await grant(full,read_only)
        finally:
            release.set()
        result=await task
        self.assertFalse(result["ok"],result)
        self.assertEqual(result["error"]["kind"],"authority_method_denied")
        self.assertEqual(self.client.await_count,1)
        await grant(read_only,full)
        self.assertEqual(await self.call("channel","membership_join",operation_id="revoked-join"),result)
        self.assertEqual(self.client.await_count,1)

    async def test_explicit_peer_identity_history_and_lifecycle_isolation(self):
        for alias, entity, namespace in (("group",GROUP,"chat"),("channel",CHANNEL,"channel"),
                                          ("supergroup",SUPERGROUP,"channel")):
            result = await self.call(alias,"identity")
            self.assertEqual(result,{"ok":True,"result":{"user_id":101,"peer_id":peer_id(entity),"peer_namespace":namespace}})
            self.client.get_messages.return_value = [native_message(entity,sender=types.PeerUser(202),outgoing=False)]
            result = await self.call(alias,"history")
            self.assertEqual(result["result"][0]["sender_id"],202)
            self.assertEqual(result["result"][0]["peer_namespace"],namespace)
            self.client.get_messages.return_value = [native_message(BOT)]
            self.assertEqual((await self.call(alias,"history"))["error"]["kind"],"history_message_mismatch")
            self.assertEqual((await self.call(alias,"bot_inspect"))["error"]["kind"],"bot_target_required")
        # A matching bare numeric ID in another native namespace is not the target.
        self.session.targets.pop("group")
        self.client.get_entity.side_effect = None
        self.client.get_entity.return_value = CHANNEL
        self.assertEqual((await self.call("group","identity"))["error"]["kind"],"peer_identity_mismatch")

    async def test_stable_nonbot_id_precedes_mutable_username_and_fallback_is_verified(self):
        config=self.core.accounts["alice"].targets["channel"]
        config.username="old_fixture_name"
        # The former username may now belong to an unrelated channel.
        original=self.client.get_entity.side_effect
        self.client.get_entity.side_effect=lambda key: OTHER_CHANNEL if key==config.username else original(key)
        result=await self.call("channel","identity")
        self.assertEqual(result["result"]["peer_id"],peer_id(CHANNEL))
        self.client.get_entity.assert_awaited_with(peer_id(CHANNEL))
        self.session.targets.pop("channel")
        def fallback(key):
            if key==peer_id(CHANNEL):
                raise ValueError("input peer not cached")
            return CHANNEL if key==config.username else original(key)
        self.client.get_entity.side_effect=fallback
        self.assertTrue((await self.call("channel","identity"))["ok"])
        self.session.targets.pop("channel")
        self.client.get_entity.side_effect=lambda key: OTHER_CHANNEL if key==config.username else fallback(key)
        self.assertEqual((await self.call("channel","identity"))["error"]["kind"],"peer_identity_mismatch")

    async def test_channel_send_ownership_proof_and_revoke_semantics(self):
        post = native_message(CHANNEL,sender=types.PeerChannel(CHANNEL.id))
        self.client.send_message.return_value = post
        sent = await self.call("channel","send",operation_id="post",text="synthetic")
        self.assertTrue(sent["ok"],sent)
        self.assertEqual(sent["identity"]["peer_id"],peer_id(CHANNEL))
        self.assertEqual(sent["result"]["sender_id"],peer_id(CHANNEL))
        self.client.get_messages.return_value = post
        local_only = await self.call("channel","delete_message",operation_id="local-only",message_id=71,revoke=False)
        self.assertEqual(local_only["error"]["kind"],"provider_requires_revoke")
        self.client.delete_messages.assert_not_called()
        self.client.get_messages.return_value = native_message(OTHER_CHANNEL,sender=types.PeerChannel(OTHER_CHANNEL.id))
        foreign = await self.call("other_channel","edit_message",operation_id="foreign",message_id=71,text="not ours")
        self.assertEqual(foreign["error"]["kind"],"outgoing_message_mismatch")
        self.client.edit_message.assert_not_called()
        await self.core.close()
        self.core = Core(self.state,adapter=NativeContextSession)
        self.session = self.core.sessions["alice"]
        self.client = self.session.fake
        self.client.get_messages.return_value = post
        self.client.edit_message.return_value = native_message(CHANNEL,sender=types.PeerChannel(CHANNEL.id),text="changed")
        edited = await self.call("channel","edit_message",operation_id="edit",message_id=71,text="changed")
        self.assertTrue(edited["ok"],edited)
        self.client.get_messages.side_effect = [post,None]
        self.client.delete_messages.return_value = [types.messages.AffectedMessages(pts=1,pts_count=1)]
        deleted = await self.call("channel","delete_message",operation_id="remove",message_id=71,revoke=True)
        self.assertTrue(deleted["ok"],deleted)

    async def test_retired_channel_send_preserves_live_ownership(self):
        from datetime import datetime, timezone, timedelta
        from telyx.retention import cleanup
        post = native_message(CHANNEL,sender=types.PeerChannel(CHANNEL.id))
        self.client.send_message.return_value = post
        sent = await self.call("channel","send",operation_id="retire-post",text="synthetic")
        self.assertTrue(sent["ok"],sent)
        stamp = datetime.now(timezone.utc)
        with self.core.journal.db:
            self.core.journal.db.execute("UPDATE operations SET updated_at=?",((stamp-timedelta(days=100)).isoformat(),))
        await self.core.close()
        result = cleanup(self.state,apply=True,stamp=stamp)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["operations"],1)
        prefix = result["result"]["new_id_prefix"]
        self.core = Core(self.state,adapter=NativeContextSession)
        self.session = self.core.sessions["alice"]
        self.client = self.session.fake
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM owned_messages").fetchone()[0],1)
        self.client.get_messages.return_value = post
        self.client.edit_message.return_value = native_message(CHANNEL,sender=types.PeerChannel(CHANNEL.id),text="changed")
        edited = await self.call("channel","edit_message",operation_id=prefix+"edit",message_id=71,text="changed")
        self.assertTrue(edited["ok"],edited)
        self.client.get_messages.side_effect = [post,None]
        self.client.delete_messages.return_value = [types.messages.AffectedMessages(pts=1,pts_count=1)]
        deleted = await self.call("channel","delete_message",operation_id=prefix+"remove",message_id=71,revoke=True)
        self.assertTrue(deleted["ok"],deleted)
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM owned_messages").fetchone()[0],0)

    async def test_distinct_deletion_namespaces_and_group_reply(self):
        for alias, entity in (("probe",BOT),("group",GROUP),("channel",CHANNEL),("supergroup",SUPERGROUP)):
            self.assertTrue((await self.call(alias,"identity"))["ok"])
            msg = native_message(entity,mid=21 if alias=="group" else 22)
            await self.session._observe("message",SimpleNamespace(chat_id=peer_id(entity),message=msg))
        await self.session._observe_deleted(SimpleNamespace(
            original_update=types.UpdateDeleteMessages(messages=[21,22],pts=1,pts_count=2),
            chat_id=None,deleted_ids=[21,22]))
        await self.session._observe_deleted(SimpleNamespace(
            original_update=types.UpdateDeleteChannelMessages(channel_id=CHANNEL.id,messages=[22],pts=1,pts_count=1),
            chat_id=peer_id(CHANNEL),deleted_ids=[22]))
        for alias, expected in (("probe",[22]),("group",[21]),("channel",[22]),("supergroup",[])):
            result = await self.call(alias,"events")
            self.assertEqual([e["message_id"] for e in result["result"] if e["kind"]=="delete"],expected)
        self.client.get_messages.return_value = native_message(GROUP,mid=50,sender=types.PeerUser(202),outgoing=False)
        returned = native_message(GROUP,mid=72,text="reply")
        returned.reply_to = types.MessageReplyHeader(reply_to_msg_id=50,reply_to_peer_id=types.PeerChat(GROUP.id))
        self.client.send_message.return_value = returned
        reply = await self.call("group","send",operation_id="reply",text="reply",reply_to=50)
        self.assertTrue(reply["ok"],reply)
        self.assertTrue(reply["result"]["reply_context"]["same_chat"])

    def test_bot_config_shape_retained(self):
        data = Config.model_validate_json((self.state/"config.json").read_text()).model_dump(exclude_none=True)
        self.assertEqual(data["accounts"]["alice"]["targets"]["probe"],{"username":"synthetic_bot"})
        self.assertEqual(data["accounts"]["alice"]["targets"]["group"],{"kind":"group","peer_id":peer_id(GROUP)})

    async def test_human_and_self_identity_persist_without_bot_projection(self):
        for alias, entity, kind in (("human", HUMAN, "user"), ("saved", SELF, "self")):
            result = await self.call(alias, "identity")
            expected = {"user_id":101, "peer_id":entity.id, "peer_namespace":"user", "peer_kind":kind}
            self.assertEqual(result["result"], expected)
            self.client.get_messages.return_value = [native_message(entity)]
            result = await self.call(alias, "history")
            self.assertTrue(result["ok"], result)
            self.session.observe(alias, {"kind":"message","message_id":71})
            scope = encode(["main","alice",alias])
            self.assertEqual(self.core.journal.recorded_identity(scope)["peer_kind"], kind)
            self.assertNotIn("bot_id", self.core.journal.recorded_identity(scope))
            self.assertEqual((await self.call(alias, "events"))["result"][0]["identity"]["peer_id"], entity.id)
        await self.core.close()
        self.core = Core(self.state, adapter=NativeContextSession)
        self.session = self.core.sessions["alice"]
        self.client = self.session.fake
        self.assertEqual((await self.call("human","identity"))["result"]["peer_kind"], "user")
        self.assertEqual((await self.call("saved","identity"))["result"]["peer_kind"], "self")
        self.assertEqual((await self.call("human","bot_inspect"))["error"]["kind"], "bot_target_required")

    async def test_upgrade_v2_preserves_bot_identity_and_history(self):
        self.assertTrue((await self.call("probe","identity"))["ok"])
        self.session.observe("probe", {"kind":"message","message_id":71})
        old = (await self.call("probe","events"))["result"]
        await self.core.close()
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute("ALTER TABLE identities DROP COLUMN peer_kind")
            db.execute("PRAGMA user_version=2")
        self.core = Core(self.state, adapter=NativeContextSession)
        self.session = self.core.sessions["alice"]
        self.client = self.session.fake
        self.assertEqual((await self.call("probe","events"))["result"], old)
        self.assertEqual((await self.call("probe","identity"))["result"], {"user_id":101,"bot_id":202})
        self.assertEqual(self.core.journal.db.execute("PRAGMA user_version").fetchone()[0],3)

    async def test_human_target_never_accepts_bot_or_wrong_actor(self):
        self.client.get_entity.side_effect = None
        self.client.get_entity.return_value = BOT
        result = await self.call("human","identity")
        self.assertEqual(result["error"]["kind"],"peer_identity_mismatch")
        self.client.get_entity.return_value = HUMAN
        result = await self.call("saved","identity")
        self.assertEqual(result["error"]["kind"],"peer_identity_mismatch")

    async def test_native_forward_header_preserves_hidden_origin(self):
        message = native_message(HUMAN)
        message.fwd_from = types.MessageFwdHeader(None, from_name="Synthetic hidden")
        message.noforwards = True
        result = serialize_message(message,"main",101,HUMAN.id)
        self.assertEqual(result["forward"], {"origin":"hidden","from_name":"Synthetic hidden"})
        self.assertTrue(result["protected_content"])
        message.fwd_from = types.MessageFwdHeader(None, from_id=types.PeerChannel(CHANNEL.id),
                                                   channel_post=5)
        result = serialize_message(message,"main",101,HUMAN.id)
        self.assertEqual(result["forward"], {"origin":"peer","from_id":peer_id(CHANNEL),"channel_post":5})
        message.fwd_from = None
        self.assertNotIn("forward",serialize_message(message,"main",101,HUMAN.id))

    def configure_forward(self, *, copy=False, partial=False, wrong_peer=False):
        original = native_message(HUMAN, mid=71, text="Synthetic text", outgoing=False)
        original.entities = [types.MessageEntityBold(0, 9)]
        next_message = native_message(HUMAN, mid=72, text="Synthetic album", outgoing=False)
        delivered = [native_message(CHANNEL, mid=81, text=original.raw_text),
                     native_message(CHANNEL, mid=82, text=next_message.raw_text)]
        delivered[0].entities = original.entities
        if not copy:
            for message in delivered:
                message.fwd_from = types.MessageFwdHeader(None, from_id=types.PeerUser(HUMAN.id))
        if wrong_peer:
            delivered[1] = native_message(OTHER_CHANNEL, mid=82, text=next_message.raw_text)
        self.client.get_input_entity.side_effect = utils.get_input_peer

        async def read(entity, *, ids):
            self.assertIsInstance(ids, list)
            if entity is HUMAN:
                self.assertEqual(ids, [71, 72])
                return [original, next_message]
            self.assertIs(entity, CHANNEL)
            self.assertEqual(ids, [81, 82])
            return delivered

        async def native(request):
            self.assertIsInstance(request, functions.messages.ForwardMessagesRequest)
            self.assertEqual(peer_id(request.from_peer), HUMAN.id)
            self.assertEqual(peer_id(request.to_peer), peer_id(CHANNEL))
            self.assertEqual(request.id, [71, 72])
            self.assertEqual(bool(request.drop_author), copy)
            self.assertEqual(len(set(request.random_id)), 2)
            ack = [types.UpdateMessageID(81, request.random_id[0])]
            if not partial:
                ack.insert(0, types.UpdateMessageID(82, request.random_id[1]))
            return types.Updates(ack, [], [], None, 1)

        self.client.get_messages.side_effect = read
        self.client.side_effect = native
        return original, delivered

    async def test_forward_native_correlation_and_replay(self):
        self.configure_forward()
        args = dict(operation_id="native-forward", source_target="human", message_ids=[71, 72])
        first = await self.call("channel", "forward_messages", **args)
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["intent"]["source_identity"]["peer_kind"], "user")
        self.assertEqual(first["intent"]["source_identity"]["peer_id"], HUMAN.id)
        result = first["result"]
        self.assertEqual(result["source_peer_id"], HUMAN.id)
        self.assertEqual(result["destination_peer_id"], peer_id(CHANNEL))
        self.assertEqual([m["message_id"] for m in result["messages"]], [81, 82])
        self.assertTrue(all(m["content_matches"] and m["forward"]["from_id"] == HUMAN.id
                            for m in result["messages"]))
        self.assertEqual(self.core.journal.has_confirmed_send(encode(["main","alice","channel"]), 81), True)
        self.assertEqual(self.core.journal.has_confirmed_send(encode(["main","alice","channel"]), 82), True)
        request_count = self.client.await_count
        self.assertEqual(await self.call("channel", "forward_messages", **args), first)
        self.assertEqual(self.client.await_count, request_count)
        conflict = await self.call("channel", "forward_messages", **dict(args, mode="copy"))
        self.assertEqual(conflict["error"]["kind"], "operation_identity_conflict")

    async def test_saved_forward_uses_exact_native_origin_not_outgoing_flag(self):
        original = native_message(HUMAN, mid=71, text="Synthetic saved source")
        delivered = native_message(SELF, mid=81, text=original.raw_text, outgoing=False)
        delivered.saved_peer_id=types.PeerUser(HUMAN.id)
        delivered.fwd_from=types.MessageFwdHeader(None, from_id=types.PeerUser(101),
            saved_from_peer=types.PeerUser(HUMAN.id), saved_from_msg_id=71)
        self.client.get_input_entity.side_effect=utils.get_input_peer

        async def read(entity, *, ids):
            if entity is HUMAN:
                self.assertEqual(ids,[71])
                return [original]
            self.assertIs(entity,SELF)
            self.assertEqual(ids,[81])
            return [delivered]

        async def native(request):
            self.assertIsInstance(request,functions.messages.ForwardMessagesRequest)
            return types.Updates([types.UpdateMessageID(81,request.random_id[0])],[],[],None,1)

        self.client.get_messages.side_effect=read
        self.client.side_effect=native
        args=dict(operation_id="saved-forward-native",source_target="human",message_ids=[71])
        first=await self.call("saved","forward_messages",**args)
        self.assertTrue(first["ok"],first)
        self.assertFalse(first["result"]["messages"][0]["outgoing"])
        self.assertEqual(await self.call("saved","forward_messages",**args),first)
        delivered.fwd_from.saved_from_msg_id=72
        bad=await self.call("saved","forward_messages",**dict(args,operation_id="saved-forward-mismatch"))
        self.assertFalse(bad["ok"],bad)
        self.assertEqual(bad["error"]["kind"],"forward_readback_mismatch")
        self.assertEqual(bad["outcome"],"outcome_unknown")

    async def test_copy_actual_native_readback(self):
        self.configure_forward(copy=True)
        result = await self.call("channel","forward_messages", operation_id="native-copy",
                                 source_target="human", message_ids=[71,72], mode="copy")
        self.assertTrue(result["ok"], result)
        self.assertTrue(all(m["forward_header"] == "absent" and "forward" not in m
                            for m in result["result"]["messages"]))

    async def test_forward_scenario_grouping_and_native_emoji(self):
        original, delivered = self.configure_forward()
        # Synthetic provider assigns a new album group ID on delivery.
        original.grouped_id = 10
        delivered[0].grouped_id = 20
        original.message = "🧪 synthetic"
        original.entities = [types.MessageEntityBold(0, 2)]
        delivered[0].message = original.message
        delivered[0].entities = original.entities
        plan = {"run_id": "forward-album-scenario", "steps": [
            {"id": "forward", "action": "forward_messages",
             "scope": {**SCOPE, "target": "channel"},
             "args": {"source_target": "human", "message_ids": [71, 72]}}
        ]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(result["ok"], result)
        evidence = result["steps"][0]["response"]["result"]
        self.assertTrue(evidence["grouping_matches"])
        self.assertTrue(evidence["messages"][0]["content_matches"])
        self.assertEqual(evidence["messages"][0]["source_grouped_id"], 10)
        self.assertEqual(evidence["messages"][0]["grouped_id"], 20)
        count = self.client.await_count
        self.assertEqual(await self.core.dispatch("scenario_run", plan), result)
        self.assertEqual(self.client.await_count, count)

    async def test_partial_acknowledgement_is_unknown_and_never_replayed(self):
        self.configure_forward(partial=True)
        args = dict(operation_id="partial-forward", source_target="human", message_ids=[71,72])
        result = await self.call("channel", "forward_messages", **args)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["error"]["acknowledged_pairs"],
                         [{"source_message_id":71,"destination_message_id":81}])
        count = self.client.await_count
        self.assertEqual(await self.call("channel", "forward_messages", **args), result)
        self.assertEqual(self.client.await_count, count)

    async def test_forward_rejects_wrong_destination_readback(self):
        self.configure_forward(wrong_peer=True)
        result = await self.call("channel", "forward_messages", operation_id="wrong-destination",
                                 source_target="human", message_ids=[71,72])
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertEqual(result["error"]["kind"], "forward_readback_mismatch")

    async def test_protected_messages_and_missing_source_do_not_send(self):
        original, _ = self.configure_forward()
        original.noforwards = True
        result = await self.call("channel", "forward_messages", operation_id="protected",
                                 source_target="human", message_ids=[71,72])
        self.assertEqual(result["error"]["kind"], "provider_content_protected")
        self.client.assert_not_awaited()
        result = await self.call("channel", "forward_messages", operation_id="unknown-source",
                                 source_target="missing", message_ids=[71,72])
        self.assertEqual(result["error"]["kind"], "unknown_target")
        self.client.assert_not_awaited()

    async def test_registered_identity_and_provider_readback(self):
        self.client.return_value=types.channels.ChannelParticipant(types.ChannelParticipant(101,None),[],[])
        result=await self.session.read_registered_membership("channel")
        self.assertEqual((result.state,result.is_member,result.peer.marked_id),
                         ("member",True,peer_id(CHANNEL)))
        self.assertEqual((await self.call("channel","identity"))["result"],
                         {"user_id":101,"peer_id":peer_id(CHANNEL),"peer_namespace":"channel"})
        self.assertEqual((await self.call("channel","read_registered_membership"))["error"]["kind"],"unknown_method")
        self.client.reset_mock()
        self.session.targets.pop("channel")
        self.client.get_entity.side_effect=None
        self.client.get_entity.return_value=GROUP
        with self.assertRaisesRegex(TelyxError,"peer_identity_mismatch"):
            await self.session.read_registered_membership("channel")
        self.client.assert_not_awaited()


    async def test_selected_account_discovery_stops_on_client_replacement(self):
        self.client.return_value = types.messages.Dialogs([
            types.Dialog(types.PeerUser(BOT.id), 0, 0, 0, 0, 0, 0, 0, types.PeerNotifySettings()),
            types.Dialog(types.PeerChat(GROUP.id), 0, 0, 0, 0, 0, 0, 0, types.PeerNotifySettings()),
        ], [], [GROUP], [BOT])
        iterator=self.session.iter_peer_identities(limit=2)
        self.assertEqual((await anext(iterator)).kind,"bot")
        self.session.client=AsyncMock()
        with self.assertRaisesRegex(TelyxError,"account_identity_changed"):
            await anext(iterator)

    async def test_membership_readback_stops_on_changed_context(self):
        async def provider(request):
            self.session.targets.pop("channel")
            return types.channels.ChannelParticipant(types.ChannelParticipant(101,None),[],[])
        self.client.side_effect=provider
        with self.assertRaisesRegex(TelyxError,"membership_context_changed"):
            await self.session.read_registered_membership("channel")

    async def test_invite_readback_stops_on_changed_actor(self):
        async def provider(request):
            self.session.user_id=999
            return types.ChatInviteAlready(GROUP)
        self.client.side_effect=provider
        with self.assertRaisesRegex(TelyxError,"account_identity_changed"):
            await self.session.inspect_invite("synthetic-invite")
