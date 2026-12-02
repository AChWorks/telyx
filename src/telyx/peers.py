# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Telegram-native marked peer IDs keep user/chat/channel namespaces distinct."""
from telethon import types, utils


def peer_id(entity):
    if isinstance(entity, (types.Chat, types.Channel, types.PeerChat, types.PeerChannel, types.PeerUser)):
        return utils.get_peer_id(entity)
    return entity.id


def peer_namespace(marked_id):
    _, kind = utils.resolve_id(marked_id)
    return {types.PeerUser:"user",types.PeerChat:"chat",types.PeerChannel:"channel"}[kind]


def identity_peer(identity):
    return identity.get("peer_id",identity.get("bot_id"))


def peer_fields(marked_id):
    # Keep existing persisted bot identity contracts exactly unchanged.
    if marked_id is None or marked_id > 0:
        return {"bot_id":marked_id}
    return {"peer_id":marked_id,"peer_namespace":peer_namespace(marked_id)}


def matches_context(config, entity):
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
