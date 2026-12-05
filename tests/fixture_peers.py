# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared native peer data and lifecycle fixture without test cases."""
import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

from telethon import functions, types, utils
from telyx.core import Core
from telyx.peers import peer_id
from telyx.telegram import TelegramAccount
from fixture_core import config, private_write, SCOPE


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


class ContextFixture:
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
