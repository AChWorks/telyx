# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Reusable synthetic test fixtures; no collected tests."""
from telethon import types

ACCOUNT={"network":"main","account":"alice"}
PHOTO=types.ChatPhotoEmpty()


def channel_full(entity, about):
    full=types.ChannelFull(entity.id,about,0,0,0,types.PhotoEmpty(1),
                           types.PeerNotifySettings(),[],0)
    return types.messages.ChatFull(full,[entity],[])


def basic_full(entity, about, members):
    full=types.ChatFull(entity.id,about,
        types.ChatParticipants(entity.id,members,entity.version),types.PeerNotifySettings())
    return types.messages.ChatFull(full,[entity],[])


def full_chat(chat, participants):
    return types.messages.ChatFull(
        types.ChatFull(id=chat.id,about="",participants=participants,
                       notify_settings=types.PeerNotifySettings()),[chat],[])
