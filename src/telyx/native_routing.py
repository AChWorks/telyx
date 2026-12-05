# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared exact message route: ordinary peer, forum topic, monoforum user thread."""
from dataclasses import dataclass
from telethon import types,utils

from .config import TelyxError
from .native_chats import full_chat,exact_chat_record
from .native_participants import subject_reference
from .native_topics import topic_reply,message_topic
from .native_monoforum import thread_message
from .peers import describe_peer,peer_id,sent_by_actor


@dataclass
class MessageRoute:
    peer: object
    input_peer: object
    actor: int
    topic_id: int | None = None
    thread_peer_id: int | None = None
    subject: object = None
    reply: object = None
    send_as: object = None
    send_as_id: int | None = None
    parent_id: int | None = None

    def fields(self):
        return {k:getattr(self,k) for k in ("topic_id","thread_peer_id","send_as_id")
                if getattr(self,k) is not None}

    def authorize(self,authorize):
        for mid in (self.thread_peer_id,self.send_as_id):
            if mid is not None:
                authorize(mid)
        authorize()

    def belongs(self,message):
        if not isinstance(message,(types.Message,types.MessageService)) or message.id<=0 or peer_id(message.peer_id)!=self.peer.marked_id:
            return False
        if self.topic_id is not None and message_topic(message,self.peer.marked_id)!=self.topic_id:
            return False
        return self.thread_peer_id is None or thread_message(message,self.peer.marked_id,self.thread_peer_id)

    def outgoing(self,message):
        if not self.belongs(message) or not message.out:
            return False
        expected=self.send_as_id if self.send_as_id is not None else self.parent_id
        if expected is None:
            return sent_by_actor(message,self.actor,self.peer.marked_id)
        # Anonymous broadcast posts can omit from_id; their native peer
        # then identifies the posting channel, not an arbitrary actor.
        observed=message.sender_id
        if observed is None and message.post:
            observed=self.peer.marked_id
        return observed==expected


async def monoforum_role(client,entity,actor,check):
    peer,actual,_,related=await full_chat(client,entity,actor,check,allow_monoforum=True,include_related=True)
    if peer.kind!="monoforum":
        raise TelyxError("monoforum_required")
    parent=actual.linked_monoforum_id
    if type(parent) is not int or parent<=0:
        raise TelyxError("monoforum_parent_identity_unconfirmed")
    parent_id=peer_id(types.PeerChannel(parent))
    if any(peer_id(row)==parent_id for row in related):
        broadcast=exact_chat_record(related,parent_id)
        if describe_peer(broadcast,actor_id=actor).representation!="full":
            broadcast=await client.get_entity(parent_id)
            check()
            _,broadcast,_=await full_chat(client,broadcast,actor,check)
    else:
        broadcast=await client.get_entity(parent_id)
        check()
        _,broadcast,_=await full_chat(client,broadcast,actor,check)
    parent_peer=describe_peer(broadcast,actor_id=actor)
    if (parent_peer.marked_id!=parent_id or parent_peer.kind!="broadcast"
            or parent_peer.representation!="full" or broadcast.linked_monoforum_id!=actual.id
            or not broadcast.broadcast_messages_allowed):
        raise TelyxError("monoforum_parent_identity_unconfirmed")
    # The role belongs to the broadcast, not its linked monoforum.
    admin=bool(broadcast.creator or (broadcast.admin_rights and broadcast.admin_rights.manage_direct_messages))
    return peer,utils.get_input_peer(actual),admin,parent_id


async def monoforum_route(client,entity,actor,thread_id,check,authorize):
    peer,input_peer,admin,parent=await monoforum_role(client,entity,actor,check)
    if thread_id is None:
        if admin:
            raise TelyxError("monoforum_thread_identity_required")
        thread_id=actor
    authorize(thread_id)
    if not admin and thread_id!=actor:
        raise TelyxError("monoforum_thread_not_available_to_actor")
    subject=await subject_reference(client,thread_id,actor) if admin else None
    check()
    return MessageRoute(peer,input_peer,actor,thread_peer_id=thread_id,subject=subject,
                        parent_id=parent if admin else None)


async def message_route(client,entity,actor,req,check,authorize,*,for_forward=False,for_read=False):
    peer=describe_peer(entity,actor_id=actor)
    topic=getattr(req,"topic_id",None)
    thread=getattr(req,"thread_peer_id",None)
    reply_to=None if for_forward or for_read else getattr(req,"reply_to",None)
    if peer.kind=="monoforum":
        if topic is not None:
            raise TelyxError("monoforum_uses_user_thread")
        route=await monoforum_route(client,entity,actor,thread,check,authorize)
        if reply_to is not None:
            message=await client.get_messages(entity,ids=reply_to)
            check()
            if not isinstance(message,types.Message) or message.id!=reply_to or not route.belongs(message):
                raise TelyxError("monoforum_reply_message_mismatch")
            route.reply=types.InputReplyToMessage(reply_to,monoforum_peer_id=route.subject)
        elif route.subject is not None:
            route.reply=types.InputReplyToMonoForum(route.subject)
    else:
        if thread is not None:
            raise TelyxError("monoforum_required")
        if topic is not None:
            peer,input_peer,reply=await topic_reply(client,entity,actor,topic,reply_to,check)
        else:
            input_peer=utils.get_input_peer(entity)
            reply=None
            if reply_to is not None:
                message=await client.get_messages(entity,ids=reply_to)
                check()
                if not isinstance(message,types.Message) or message.id!=reply_to or peer_id(message.peer_id)!=peer.marked_id:
                    raise TelyxError("reply_message_mismatch")
                reply=types.InputReplyToMessage(reply_to)
        route=MessageRoute(peer,input_peer,actor,topic_id=topic,reply=reply)
    quote=getattr(req,"reply_quote",None)
    if quote is not None and not for_read and not for_forward:
        from .message_content import apply_native_quote
        source=await client.get_messages(entity,ids=reply_to)
        check()
        if not isinstance(source,types.Message) or source.id!=reply_to or not route.belongs(source):
            raise TelyxError("reply_quote_source_mismatch",effect_dispatched=False)
        route.reply=apply_native_quote(route.reply,source,quote)
    selected=getattr(req,"send_as_id",None)
    if selected is not None:
        from .native_interactions import send_as_snapshot
        authorize(selected)
        _,choices,_=await send_as_snapshot(client,entity,actor,check)
        if selected not in choices:
            raise TelyxError("send_as_peer_not_eligible")
        route.send_as_id=selected
        route.send_as=types.InputPeerSelf() if selected==actor else utils.get_input_peer(choices[selected][0])
    return route
