# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telethon import types

from telyx.config import Config, TelyxError
from telyx.core import Core
from telyx.peers import peer_id
from telyx.telegram import TelegramAccount, serialize_message
from telyx.store import encode
from test_core import config, private_write, SCOPE


BOT = types.User(id=202,bot=True,username="synthetic_bot")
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
        async def dialogs(**kwargs):
            yield SimpleNamespace(entity=BOT,id=peer_id(BOT))
            self.session.client=AsyncMock()
            yield SimpleNamespace(entity=GROUP,id=peer_id(GROUP))
        self.client.iter_dialogs=dialogs
        iterator=self.session.iter_peer_identities(limit=2)
        self.assertEqual((await anext(iterator)).kind,"bot")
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
