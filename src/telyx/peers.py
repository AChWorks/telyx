# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native peer identity, separate from actor, alias and membership.

The marked integer is the existing Telegram namespace key. Its sign does
not distinguish a bot from a human. Only the actual native entity supplies
that evidence. Never project access hashes or assume availability from a
peer reference.
"""
from dataclasses import dataclass
from typing import Literal

from telethon import types, utils

from .config import TelyxError


PeerKind = Literal["user", "bot", "self", "basic_group", "supergroup",
                   "gigagroup", "broadcast", "monoforum", "community", "unknown"]
Representation = Literal["full", "minimal", "forbidden", "empty", "deleted", "reference"]


@dataclass(frozen=True)
class NativePeer:
    marked_id: int
    namespace: Literal["user", "chat", "channel"]
    kind: PeerKind
    representation: Representation
    forum: bool = False


# Accept native entity and peer references, not arbitrary objects with an
# id attribute (e.g. a message, media or participant from another namespace).
_USERS = (types.User, types.UserEmpty, types.PeerUser, types.InputPeerUser,
          types.InputPeerUserFromMessage, types.InputUser, types.InputUserFromMessage)
_CHATS = (types.Chat, types.ChatEmpty, types.ChatForbidden, types.PeerChat, types.InputPeerChat)
_COMMUNITIES = (types.Community, types.CommunityForbidden)
_CHANNELS = (types.Channel, types.ChannelForbidden, types.PeerChannel, types.InputPeerChannel,
             types.InputPeerChannelFromMessage, types.InputChannel, types.InputChannelFromMessage,
             *_COMMUNITIES)


def peer_namespace(marked_id):
    if type(marked_id) is not int or marked_id == 0:
        raise TelyxError("native_peer_identity_invalid")
    raw_id, kind = utils.resolve_id(marked_id)
    if raw_id <= 0:
        raise TelyxError("native_peer_identity_invalid")
    return {types.PeerUser:"user", types.PeerChat:"chat", types.PeerChannel:"channel"}[kind]


def peer_id(entity):
    if isinstance(entity, _USERS):
        namespace, field = "user", "user_id"
    elif isinstance(entity, _CHATS):
        namespace, field = "chat", "chat_id"
    elif isinstance(entity, _CHANNELS):
        namespace, field = "channel", "channel_id"
    else:
        raise TelyxError("native_peer_identity_required")
    raw = getattr(entity, "id", None)
    if raw is None:
        raw = getattr(entity, field, None)
    if type(raw) is not int or raw <= 0:
        raise TelyxError("native_peer_identity_invalid")
    try:
        # Let the installed native library encode the namespace; verify the
        # round trip rather than imposing a guessed provider ID-length cap.
        marked = utils.get_peer_id(entity)
    except (ValueError, TypeError) as exc:
        raise TelyxError("native_peer_identity_invalid", error_type=type(exc).__name__) from None
    if peer_namespace(marked) != namespace or utils.resolve_id(marked)[0] != raw:
        raise TelyxError("native_peer_identity_invalid")
    return marked


def describe_peer(entity, *, actor_id=None):
    marked = peer_id(entity)
    namespace = peer_namespace(marked)
    kind, representation, forum = "unknown", "reference", False
    if isinstance(entity, types.User):
        representation = "deleted" if entity.deleted else "minimal" if entity.min else "full"
        if actor_id is not None and entity.is_self and actor_id != marked:
            raise TelyxError("native_peer_actor_mismatch")
        if actor_id == marked:
            # Only the caller's verified account binding establishes self.
            if entity.bot:
                raise TelyxError("native_peer_actor_mismatch")
            kind = "self"
        elif entity.bot:
            kind = "bot"
        elif representation == "full":
            kind = "user"
    elif isinstance(entity, types.UserEmpty):
        representation = "empty"
    elif isinstance(entity, _CHATS):
        kind = "basic_group"
        if isinstance(entity, types.Chat):
            representation = "full"
        elif isinstance(entity, types.ChatForbidden):
            representation = "forbidden"
        elif isinstance(entity, types.ChatEmpty):
            representation = "empty"
    elif isinstance(entity, _COMMUNITIES):
        kind = "community"
        representation = ("forbidden" if isinstance(entity, types.CommunityForbidden)
                          else "minimal" if entity.min else "full")
    elif isinstance(entity, (types.Channel, types.ChannelForbidden)):
        representation = ("forbidden" if isinstance(entity, types.ChannelForbidden)
                          else "minimal" if entity.min else "full")
        if entity.monoforum:
            kind = "monoforum"
        elif getattr(entity, "gigagroup", False):
            kind = "gigagroup"
        elif entity.megagroup:
            kind = "supergroup"
        elif entity.broadcast:
            kind = "broadcast"
        forum = bool(getattr(entity, "forum", False))
    return NativePeer(marked, namespace, kind, representation, forum)


async def iter_dialog_identities(client, actor_id, *, limit=None, folder=None):
    """Use the SDK's native paging; yield identity only, never message data.

    This is an internal iterator over a selected verified account. A future
    Core caller must authorize discovery before iterating it, and owns the
    public paging/reference contract. No additional cache or session owner.
    """
    if type(actor_id) is not int or actor_id <= 0:
        raise TelyxError("verified_account_required")
    async for dialog in client.iter_dialogs(limit=limit, folder=folder):
        identity = describe_peer(dialog.entity, actor_id=actor_id)
        if identity.marked_id != dialog.id:
            raise TelyxError("native_dialog_identity_mismatch")
        yield identity


def identity_peer(identity):
    return identity.get("peer_id",identity.get("bot_id"))


def peer_fields(marked_id):
    # Historical registered-target journal projection. Its positive IDs are
    # verified bot targets under the existing registry contract. Do not use
    # this as a native entity classifier or a general discovery projection.
    if marked_id is None or marked_id > 0:
        return {"bot_id":marked_id}
    return {"peer_id":marked_id,"peer_namespace":peer_namespace(marked_id)}


def matches_context(config, entity):
    # Preserve the existing group/channel registration contract. The new
    # kinds do not implicitly expand that public registry or its authority.
    if config.kind == "group":
        valid = isinstance(entity,types.Chat) or (isinstance(entity,types.Channel) and bool(entity.megagroup))
    else:
        valid = isinstance(entity,types.Channel) and bool(entity.broadcast)
    return valid and peer_id(entity) == config.peer_id


def sent_by_actor(message, user_id, chat_id):
    # Only used for the native acknowledgement of a request just sent by
    # this client. A channel/anonymous-admin sender may be the chat itself.
    return bool(message.out) and message.sender_id in (None,user_id,chat_id if chat_id < 0 else user_id)


def owned_outgoing(message, user_id, chat_id, recorded_send=False):
    if not message.out:
        return False
    if chat_id > 0:
        return message.sender_id in (None,user_id)
    return (message.sender_id == user_id or
            recorded_send and message.sender_id in (None,chat_id))
