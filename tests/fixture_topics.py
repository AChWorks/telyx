# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.


"""Shared synthetic forum message and exact native topic route fixture."""

from datetime import datetime, timezone
from telethon import functions, types, errors, utils
from telyx.config import AccountAccess
from telyx.peers import peer_id
from fixture_peers import SUPERGROUP, CHANNEL, native_message


STAMP=datetime(2026,12,3,tzinfo=timezone.utc)


def message(entity,tid,mid,text="Fixture",reply_id=None,outgoing=True):
    value=native_message(entity,mid=mid,text=text,outgoing=outgoing)
    if tid!=1:
        value.reply_to=types.MessageReplyHeader(forum_topic=True,reply_to_msg_id=reply_id or tid,
            reply_to_top_id=tid if reply_id is not None and reply_id!=tid else None)
    elif reply_id is not None:
        value.reply_to=types.MessageReplyHeader(reply_to_msg_id=reply_id)
    return value


def topic_fixture(self,mode="normal"):
    self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
    calls=[]
    messages={10:message(SUPERGROUP,2,10,outgoing=False),
              11:message(SUPERGROUP,3,11,outgoing=False),
              12:message(SUPERGROUP,1,12,outgoing=False)}
    async def get_messages(entity,**kwargs):
        if "ids" in kwargs:
            ids=kwargs["ids"]
            if isinstance(ids,list):
                return [messages.get(i) for i in ids]
            if mode=="readback_lost" and ids==100:
                raise ConnectionError()
            return messages.get(ids)
        self.assertIn("reply_to",kwargs)
        tid=kwargs["reply_to"]
        rows=[messages[{1:12,2:10,3:11}[tid]]]
        if mode=="foreign_history":
            rows=[messages[11]]
        return rows
    async def native(req):
        calls.append(req)
        if isinstance(req,functions.messages.GetForumTopicsByIDRequest):
            entity=SUPERGROUP if peer_id(req.peer)==peer_id(SUPERGROUP) else CHANNEL
            tid=req.topics[0]
            topic=types.ForumTopic(tid,STAMP,types.PeerChannel(entity.id),"Fixture",0x6FB9F0,
                10,0,0,0,0,0,0,types.PeerUser(101),types.PeerNotifySettings())
            return types.messages.ForumTopics(1,[topic],[],[],[],0)
        if isinstance(req,functions.messages.SendMessageRequest):
            self.assertEqual(peer_id(req.peer),peer_id(SUPERGROUP))
            reply=req.reply_to
            tid=1 if reply is None else reply.top_msg_id or (
                1 if reply.reply_to_msg_id==12 else reply.reply_to_msg_id)
            if mode=="lost":
                raise ConnectionError()
            if mode=="rejected":
                raise errors.ChatWriteForbiddenError(None)
            result=message(SUPERGROUP,3 if mode=="wrong_topic" else tid,100,req.message,
                reply_id=reply.reply_to_msg_id if reply else None)
            result.entities=req.entities
            messages[100]=result
            bytes(req)
            if mode=="short":
                return types.UpdateShortSentMessage(100,1,1,STAMP,out=True)
            return types.Updates([types.UpdateMessageID(100,req.random_id)],[],[],STAMP,1)
        if isinstance(req,functions.messages.SendMediaRequest):
            self.assertEqual(peer_id(req.peer),peer_id(SUPERGROUP))
            self.assertEqual(req.reply_to.top_msg_id,2)
            self.assertEqual(req.reply_to.reply_to_msg_id,10)
            result=message(SUPERGROUP,2,100,"",reply_id=10)
            media=req.media
            if isinstance(media,types.InputMediaContact):
                result.media=types.MessageMediaContact(media.phone_number,media.first_name,media.last_name,
                                                       media.vcard,0)
            elif isinstance(media,types.InputMediaGeoPoint):
                point=media.geo_point
                result.media=types.MessageMediaGeo(types.GeoPoint(point.long,point.lat,0,
                                                                  accuracy_radius=point.accuracy_radius))
            else:
                raise AssertionError(type(media))
            messages[100]=result
            bytes(req)
            return types.Updates([types.UpdateMessageID(100,req.random_id)],[],[],STAMP,1)
        if isinstance(req,functions.messages.ForwardMessagesRequest):
            self.assertEqual(peer_id(req.from_peer),peer_id(SUPERGROUP))
            self.assertEqual(peer_id(req.to_peer),peer_id(SUPERGROUP))
            self.assertEqual(req.top_msg_id,3)
            result=message(SUPERGROUP,3 if mode!="wrong_topic" else 2,100,
                           messages[req.id[0]].raw_text)
            messages[100]=result
            return types.Updates([types.UpdateMessageID(100,req.random_id[0])],[],[],STAMP,1)
        raise AssertionError(type(req))
    self.client.side_effect=native
    self.client.get_messages.side_effect=get_messages
    self.client.get_input_entity.side_effect=utils.get_input_peer
    return messages,calls
