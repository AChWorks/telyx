# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Reusable synthetic test fixtures; no collected tests."""
import base64

from telethon import types
from fixture_core import SCOPE

CONTENT = b"synthetic media fixture"
CONTENT64 = base64.b64encode(CONTENT).decode()


def media_args(operation="media", **values):
    return {**SCOPE, "operation_id": operation, "filename": "fixture.bin",
            "content_base64": CONTENT64, "caption": "fixture caption",
            "force_document": True, **values}


def document(*attributes, size=len(CONTENT), mime_type="application/octet-stream"):
    return types.MessageMediaDocument(document=types.Document(
        id=987, access_hash=456, file_reference=b"synthetic-reference", date=None,
        mime_type=mime_type, size=size, dc_id=1, attributes=list(attributes)))


def photo():
    return types.MessageMediaPhoto(photo=types.Photo(
        id=988, access_hash=457, file_reference=b"synthetic-reference", date=None,
        sizes=[types.PhotoSize(type="x", w=100, h=150, size=400)], dc_id=1))


def message(media=None, *, mid=71, peer=202, outgoing=True, text="fixture caption"):
    return types.Message(id=mid, peer_id=types.PeerUser(peer),
                         from_id=types.PeerUser(101 if outgoing else peer),
                         message=text, out=outgoing, media=media)
