# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native text entity contracts and safe message-content projection."""
from __future__ import annotations

from typing import Annotated, Literal
from urllib.parse import unquote, unquote_plus, urlsplit

from pydantic import Field, model_validator
from telethon import types

from .config import StrictModel, TelyxError


class Span(StrictModel):
    offset: int = Field(ge=0)
    length: int = Field(gt=0)


class BasicEntity(Span):
    kind: Literal[
        "MessageEntityBold", "MessageEntityItalic", "MessageEntityUnderline",
        "MessageEntityStrike", "MessageEntityCode", "MessageEntitySpoiler",
        "MessageEntityMention", "MessageEntityHashtag", "MessageEntityBotCommand",
        "MessageEntityUrl", "MessageEntityEmail", "MessageEntityPhone",
        "MessageEntityCashtag", "MessageEntityBankCard",
    ]


class PreEntity(Span):
    kind: Literal["MessageEntityPre"]
    language: str = ""


class LinkEntity(Span):
    kind: Literal["MessageEntityTextUrl"]
    url: str = Field(min_length=1)


class QuoteEntity(Span):
    kind: Literal["MessageEntityBlockquote"]
    collapsed: bool = False


class EmojiEntity(Span):
    kind: Literal["MessageEntityCustomEmoji"]
    document_id: int = Field(gt=0)


FormattingEntity = Annotated[
    BasicEntity | PreEntity | LinkEntity | QuoteEntity | EmojiEntity,
    Field(discriminator="kind"),
]


class TextContent(StrictModel):
    text: str = Field(min_length=1)
    entities: list[FormattingEntity] | None = None

    @model_validator(mode="after")
    def entity_ranges(self):
        # Telegram offsets/lengths count UTF-16 code units, not Python
        # characters or UTF-8 bytes. Reject only intrinsically invalid spans.
        try:
            self.text.encode("utf-8")
        except UnicodeError:
            raise ValueError("invalid Unicode text") from None
        if self.entities:
            boundaries = {0}
            end = 0
            for character in self.text:
                end += 2 if ord(character) > 0xffff else 1
                boundaries.add(end)
            if any(entity.offset not in boundaries or entity.offset + entity.length not in boundaries
                   for entity in self.entities):
                raise ValueError("invalid UTF-16 entity span")
        return self


def native_entities(entities):
    if entities is None:
        return None
    # Only the typed declared entity variants can reach this converter.
    return [getattr(types, entity.kind)(**entity.model_dump(exclude={"kind"}))
            for entity in entities]


def entity_metadata(entity):
    # Project public content fields, never the raw TL object, access hash,
    # file references or arbitrary provider internals.
    result = {"kind": type(entity).__name__, "offset": entity.offset, "length": entity.length}
    if isinstance(entity, types.MessageEntityTextUrl):
        result["url"] = entity.url
    elif isinstance(entity, types.MessageEntityPre):
        result["language"] = entity.language
    elif isinstance(entity, types.MessageEntityBlockquote):
        result["collapsed"] = bool(entity.collapsed)
    elif isinstance(entity, types.MessageEntityCustomEmoji):
        result["document_id"] = entity.document_id
    elif isinstance(entity, types.MessageEntityMentionName):
        result["user_id"] = entity.user_id
    elif isinstance(entity, types.MessageEntityFormattedDate):
        result["date"] = entity.date.isoformat() if entity.date is not None else None
        for field in ("relative", "short_time", "long_time", "short_date", "long_date", "day_of_week"):
            if getattr(entity, field):
                result[field] = True
    elif isinstance(entity, types.MessageEntityDiffReplace):
        result["old_text"] = entity.old_text
    return result


def projected_entities(entities, text=None):
    result = []
    for entity in entities or []:
        value = entity_metadata(entity)
        if isinstance(entity, types.MessageEntityUrl) and isinstance(text, str):
            try:
                raw = text.encode("utf-16-le")
                span = raw[entity.offset * 2:(entity.offset + entity.length) * 2]
                if len(span) == entity.length * 2:
                    value["url"] = span.decode("utf-16-le")
            except UnicodeError:
                # Preserve the provider's offsets even if a malformed span
                # cannot be rendered as a complete Unicode URL.
                pass
        result.append(value)
    return result


def verify_text(message, req, *, error_kind):
    if (message.raw_text or "") != req.text:
        raise TelyxError(error_kind)
    if req.entities is not None:
        # Telegram may supply additional automatic entities. Verify that every
        # explicitly requested entity (including metadata and multiplicity)
        # is present, without promising normalization the provider never did.
        remaining = projected_entities(message.entities)
        for expected in projected_entities(native_entities(req.entities)):
            try:
                remaining.remove(expected)
            except ValueError:
                raise TelyxError("unconfirmed_message_entities", verification=error_kind) from None
        # The provider may detect ordinary URLs/mentions/etc itself, but a
        # previously retained manual formatting span is not an auto entity.
        manual = {"MessageEntityBold", "MessageEntityItalic", "MessageEntityUnderline",
                  "MessageEntityStrike", "MessageEntityCode", "MessageEntitySpoiler",
                  "MessageEntityPre", "MessageEntityTextUrl", "MessageEntityBlockquote",
                  "MessageEntityCustomEmoji", "MessageEntityMentionName"}
        if any(entity["kind"] in manual for entity in remaining):
            raise TelyxError("unconfirmed_message_entities", verification=error_kind)


def reply_context(message, chat_id):
    header = getattr(message, "reply_to", None)
    if not isinstance(header, types.MessageReplyHeader):
        return None
    peer = header.reply_to_peer_id
    result = {"same_chat": peer is None or isinstance(peer, types.PeerUser) and peer.user_id == chat_id}
    for name in ("reply_to_top_id", "quote_text", "quote_offset"):
        value = getattr(header, name)
        if value is not None:
            result[name] = value
    if header.quote_entities:
        result["quote_entities"] = projected_entities(header.quote_entities, header.quote_text)
    if header.forum_topic:
        result["forum_topic"] = True
    return result


# Explicit credential-bearing URL fields, not blanket removal of parameters.
_CREDENTIAL_FIELDS = frozenset({
    "access_token", "refresh_token", "id_token", "bot_token", "token",
    "api_key", "api-key", "api_hash", "password", "session", "session_token",
    "auth_token", "authorization", "tgwebappdata",
})


def url_credentials(url):
    """Collect explicitly named credentials without opening/normalizing the URL."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return set()
    values = set()
    if parsed.password:
        values.add(parsed.password)
        values.add(unquote(parsed.password))
    for parameters in (parsed.query, parsed.fragment):
        for pair in parameters.split("&"):
            key, separator, value = pair.partition("=")
            if separator and value and unquote_plus(key).casefold() in _CREDENTIAL_FIELDS:
                values.update((value, unquote_plus(value)))
    values.discard("")
    return values


def redact_projected_links(document):
    """Redact explicit URL credentials in content while preserving schema keys.

    All field names and structural kind/identity values are toolkit-owned.
    A credential may be short (even "text"); it must not rename schema keys.
    """
    secrets = set()

    def collect(value):
        if isinstance(value, list):
            for child in value:
                collect(child)
        elif isinstance(value, dict):
            for key, child in value.items():
                if key == "url" and isinstance(child, str):
                    secrets.update(url_credentials(child))
                else:
                    collect(child)

    collect(document)
    if not secrets:
        return document
    ordered = sorted(secrets, key=lambda secret: (-len(secret), secret))
    text_fields = {"text", "url", "copy_text", "query", "placeholder", "quote_text",
                   "old_text", "language", "name", "title", "performer", "emoji"}

    def mask(text):
        # Never cache credential-containing regexes or re-process markers.
        pieces = [(False, text)]
        for secret in ordered:
            updated = []
            for masked, piece in pieces:
                if masked:
                    updated.append((True, piece))
                else:
                    for index, part in enumerate(piece.split(secret)):
                        if index:
                            updated.append((True, "[redacted credential]"))
                        updated.append((False, part))
            pieces = updated
        return "".join(piece for _, piece in pieces)

    def project(value, field=None):
        if isinstance(value, dict):
            return {key: project(child, key) for key, child in value.items()}
        if isinstance(value, list):
            return [project(child, field) for child in value]
        if isinstance(value, str) and field in text_fields:
            return mask(value)
        return value

    return project(document)
