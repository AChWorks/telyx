# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exact individual-request encoding and packing in the installed native SDK."""
import struct

from telethon import functions
from telethon.tl.core.messagecontainer import MessageContainer
from telethon.tl.core.tlmessage import TLMessage

from .config import TelyxError
from .diagnostic import exception_details


def validate_native_request(client, request, *, serialization_error, capacity_error):
    # The caller supplies an exact native request whose references are
    # already resolved to input types. TelegramClient._call keeps these
    # references unchanged and adds this wrapper when updates are disabled.
    # The SDK sender can log raw requests on struct.error, so validate before
    # entering it. Keep the original request for the ordinary client path.
    effective = functions.InvokeWithoutUpdatesRequest(request) if client._no_updates else request
    try:
        size = len(bytes(effective))
    except (AssertionError, struct.error, TypeError, ValueError, OverflowError) as exc:
        raise TelyxError(serialization_error, **exception_details(exc)) from None
    # Match MessagePacker's actual uncompressed individual-request check
    # before message construction or gzip. No guessed field or item quota.
    maximum = MessageContainer.MAXIMUM_SIZE - TLMessage.SIZE_OVERHEAD
    if size > maximum:
        raise TelyxError(capacity_error, serialized_bytes=size, max_serialized_bytes=maximum)
    return request


async def uncached(client,request,not_modified,check):
    result=await client(request(0))
    check()
    if isinstance(result,not_modified):
        result=await client(request(1))
        check()
    return result
