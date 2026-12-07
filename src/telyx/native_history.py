# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Ordinary message history over the SDK's native message/service pages."""
from telethon import types

from .config import TelyxError


async def ordinary_history(client, entity, limit, before_id, check, belongs, project,
                           error_kind, **native_fields):
    # The SDK limits all native records, including service messages. Our
    # history list contains only ordinary messages and exposes no separate
    # native cursor. A service-only page must not masquerade as exhaustion.
    rows = []
    cursor = before_id or 0
    while len(rows) < limit:
        remaining = limit - len(rows)
        page = await client.get_messages(entity, limit=remaining, offset_id=cursor,
                                         **native_fields)
        check()
        if len(page) > remaining:
            raise TelyxError(error_kind)
        for item in page:
            # The SDK iterator already excludes empty records. Advance only
            # through verified, strictly older ordinary or service messages.
            if (not isinstance(item, (types.Message, types.MessageService))
                    or type(item.id) is not int or item.id <= 0
                    or (cursor and item.id >= cursor) or not belongs(item)):
                raise TelyxError(error_kind)
            cursor = item.id
            if isinstance(item, types.Message):
                rows.append(project(item))
        # get_messages has already traversed its own transport pages.
        if len(page) < remaining:
            break
    return rows
