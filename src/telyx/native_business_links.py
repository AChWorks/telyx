# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Own Business deep links: exact native inventory and durable mutations."""
from hashlib import sha256
from urllib.parse import urlsplit, parse_qs
import re

from telethon import functions, types

from .config import TelyxError
from .bot_api import redact_json
from .message_content import native_entities, projected_entities, redact_projected_links

LINK_READS = {"business_chat_links_list", "business_chat_link_read"}
LINK_MUTATIONS = {"business_chat_link_create", "business_chat_link_edit", "business_chat_link_delete"}


def slug(value):
    parsed = urlsplit(value)
    if parsed.scheme == "https" and parsed.netloc.casefold() in ("t.me", "telegram.me", "telegram.dog") and not parsed.query and not parsed.fragment:
        parts = parsed.path.strip("/").split("/")
        token = parts[1] if len(parts) == 2 and parts[0] == "m" else ""
    elif parsed.scheme == "tg" and parsed.netloc == "message" and not parsed.path and not parsed.fragment:
        query = parse_qs(parsed.query)
        token = query["slug"][0] if set(query) == {"slug"} and len(query["slug"]) == 1 else ""
    else:
        token = ""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise TelyxError("business_chat_link_identity_unconfirmed")
    return token


def link_ref(row):
    if not isinstance(row, types.BusinessChatLink):
        raise TelyxError("business_chat_link_unconfirmed")
    return sha256(slug(row.link).encode()).hexdigest()


def projection(row, *, share=False):
    result = {"link_ref": link_ref(row), "title": row.title or "", "text": row.message,
              "entities": projected_entities(row.entities, row.message), "views": row.views}
    if share:
        result["link"] = row.link
    return redact_json(redact_projected_links(result))


async def inventory(client, check):
    response = await client(functions.account.GetBusinessChatLinksRequest())
    check()
    if not isinstance(response, types.account.BusinessChatLinks):
        raise TelyxError("business_chat_links_unconfirmed")
    rows = {}
    for row in response.links:
        key = link_ref(row)
        if key in rows:
            raise TelyxError("business_chat_link_identity_unconfirmed")
        rows[key] = row
    return rows


async def read_links(client, req, method, check):
    rows = await inventory(client, check)
    if method == "business_chat_links_list":
        return {"links": [projection(row) for row in rows.values()],
                "complete": True, "basis": "native_business_chat_links"}
    row = rows.get(req.link_ref)
    if row is None:
        raise TelyxError("business_chat_link_unavailable")
    # Explicit share retrieval is direct-only; it neither resolves the link
    # (which would increment views) nor sends the prefilled message.
    return {**projection(row, share=True), "basis": "native_business_chat_links"}


def matches(row, desired):
    return (row is not None and row.message == desired.message
            and (row.title or "") == (desired.title or "")
            and projected_entities(row.entities) == projected_entities(desired.entities))


async def change_link(client, req, method, check, authorize, progress):
    before = await inventory(client, check)
    key = getattr(req, "link_ref", None)
    selected = before.get(key)
    if method != "business_chat_link_create" and selected is None:
        if method == "business_chat_link_delete":
            return {"link_ref": key, "transition": "already_in_requested_state",
                    "absence_confirmed": True, "basis": "native_business_chat_links"}
        raise TelyxError("business_chat_link_unavailable")
    authorize(None)
    if method == "business_chat_link_delete":
        request = functions.account.DeleteBusinessChatLinkRequest(slug(selected.link))
    else:
        desired = types.InputBusinessChatLink(req.text, native_entities(req.entities), req.title or None)
        if method == "business_chat_link_edit" and matches(selected, desired):
            return {**projection(selected), "transition": "already_in_requested_state",
                    "basis": "native_business_chat_links"}
        request = (functions.account.CreateBusinessChatLinkRequest(desired) if selected is None
                   else functions.account.EditBusinessChatLinkRequest(slug(selected.link), desired))
    check()
    authorize(None)
    ack = await client(request)
    try:
        check()
        if method == "business_chat_link_delete":
            if ack is not True:
                raise TelyxError("business_chat_link_ack_unconfirmed")
        else:
            ack_key = link_ref(ack)
            if ((key is not None and ack_key != key) or (key is None and ack_key in before)
                    or not matches(ack, desired)):
                raise TelyxError("business_chat_link_ack_unconfirmed")
            key = ack_key
        progress({"stage": "business_chat_link_acknowledged", "link_ref": key})
        after = await inventory(client, check)
        authorize(None)
        if method == "business_chat_link_delete":
            if key in after:
                raise TelyxError("business_chat_link_effect_unconfirmed")
            return {"link_ref": key, "transition": "requested_state_verified",
                    "absence_confirmed": True, "basis": "native_business_chat_links"}
        if not matches(after.get(key), desired):
            raise TelyxError("business_chat_link_effect_unconfirmed")
        return {**projection(after[key]), "transition": "requested_state_verified",
                "basis": "native_business_chat_links"}
    except Exception as exc:
        raise TelyxError("business_chat_link_readback_unconfirmed",
                         error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
