# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native text entity contracts and safe message-content projection."""
from __future__ import annotations

from typing import Annotated, Literal
from datetime import datetime, timezone
from urllib.parse import unquote, unquote_plus, urlsplit

from pydantic import Field, model_validator, field_validator
from telethon import types, utils

from .config import StrictModel, TelyxError
from .provider_catalog import span_entity_kinds


class Span(StrictModel):
    offset: int = Field(ge=0)
    length: int = Field(gt=0)


class BasicEntity(Span):
    kind: Literal[span_entity_kinds()]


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


class DateEntity(Span):
    kind: Literal["MessageEntityFormattedDate"]
    date: str
    relative: bool = False
    short_time: bool = False
    long_time: bool = False
    short_date: bool = False
    long_date: bool = False
    day_of_week: bool = False

    @field_validator("date")
    @classmethod
    def valid_date(cls, value):
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is None:
            raise ValueError("date must include timezone")
        return value


class DiffEntity(Span):
    kind: Literal["MessageEntityDiffReplace"]
    old_text: str


TYPED_ENTITIES = ("MessageEntityPre", "MessageEntityTextUrl", "MessageEntityBlockquote",
                  "MessageEntityCustomEmoji", "MessageEntityFormattedDate", "MessageEntityDiffReplace")


FormattingEntity = Annotated[
    BasicEntity | PreEntity | LinkEntity | QuoteEntity | EmojiEntity | DateEntity | DiffEntity,
    Field(discriminator="kind"),
]


def validate_text_spans(text, entities):
    # Telegram offsets/lengths count UTF-16 code units, not Python
    # characters or UTF-8 bytes. Reject only intrinsically invalid spans.
    try:
        text.encode("utf-8")
    except UnicodeError:
        raise ValueError("invalid Unicode text") from None
    if entities:
        boundaries = {0}
        end = 0
        for character in text:
            end += 2 if ord(character) > 0xffff else 1
            boundaries.add(end)
        if any(entity.offset not in boundaries or entity.offset + entity.length not in boundaries
               for entity in entities):
            raise ValueError("invalid UTF-16 entity span")


class TextContent(StrictModel):
    text: str = Field(min_length=1)
    entities: list[FormattingEntity] | None = None

    @model_validator(mode="after")
    def entity_ranges(self):
        validate_text_spans(self.text, self.entities)
        return self


def native_entities(entities):
    if entities is None:
        return None
    # Only the typed declared entity variants can reach this converter.
    result = []
    for entity in entities:
        constructor = getattr(types, entity.kind, None)
        if constructor is None:
            raise TelyxError("native_entity_unavailable", entity_kind=entity.kind)
        params = entity.model_dump(exclude={"kind"})
        if isinstance(entity, DateEntity):
            params["date"] = datetime.fromisoformat(params["date"]).astimezone(timezone.utc).replace(microsecond=0)
        result.append(constructor(**params))
    return result


def entity_metadata(entity):
    # Keep new/unknown native spans observable even when a newer SDK adds
    # fields; never blindly export credentials/peer objects from TL internals.
    kind = type(entity).__name__
    result = {"kind": kind, "offset": entity.offset, "length": entity.length}
    fields = {
        "MessageEntityTextUrl": ("url",),
        "MessageEntityPre": ("language",),
        "MessageEntityBlockquote": ("collapsed",),
        "MessageEntityCustomEmoji": ("document_id",),
        "MessageEntityMentionName": ("user_id",),
        "MessageEntityDiffReplace": ("old_text",),
    }
    for field in fields.get(kind, ()):
        value = getattr(entity, field, None)
        result[field] = bool(value) if field == "collapsed" else value
    if kind == "MessageEntityFormattedDate":
        date = getattr(entity, "date", None)
        result["date"] = date.astimezone(timezone.utc).replace(microsecond=0).isoformat() if date is not None else None
        for field in ("relative", "short_time", "long_time", "short_date", "long_date", "day_of_week"):
            if getattr(entity, field, False):
                result[field] = True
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


def native_rich_metadata(rich):
    if not isinstance(rich, types.RichMessage):
        return None
    import hashlib
    return {"block_types":[type(block).__name__ for block in rich.blocks],
            "blocks_sha256":[hashlib.sha256(bytes(block)).hexdigest() for block in rich.blocks],
            "rtl":bool(rich.rtl),"partial":bool(rich.part),
            "has_embedded_media":bool(rich.photos or rich.documents)}


def verify_text(message, req, *, error_kind):
    verify_content(message, req.text, req.entities, error_kind=error_kind)


def verify_content(message, text, entities, *, error_kind):
    if (message.raw_text or "") != text:
        raise TelyxError(error_kind)
    if entities is not None:
        # Telegram may supply additional automatic entities. Verify that every
        # explicitly requested entity (including metadata and multiplicity)
        # is present, without promising normalization the provider never did.
        remaining = projected_entities(message.entities)
        for expected in projected_entities(native_entities(entities)):
            try:
                remaining.remove(expected)
            except ValueError:
                raise TelyxError("unconfirmed_message_entities", verification=error_kind) from None
        # The provider may detect ordinary URLs/mentions/etc itself, but a
        # previously retained manual formatting span is not an auto entity.
        manual = {"MessageEntityBold", "MessageEntityItalic", "MessageEntityUnderline",
                  "MessageEntityStrike", "MessageEntityCode", "MessageEntitySpoiler",
                  "MessageEntityPre", "MessageEntityTextUrl", "MessageEntityBlockquote",
                  "MessageEntityCustomEmoji", "MessageEntityMentionName",
                  "MessageEntityFormattedDate", "MessageEntityDiffReplace"}
        if any(entity["kind"] in manual for entity in remaining):
            raise TelyxError("unconfirmed_message_entities", verification=error_kind)


def reply_context(message, chat_id):
    header = getattr(message, "reply_to", None)
    if not isinstance(header, types.MessageReplyHeader):
        return None
    peer = header.reply_to_peer_id
    result = {"same_chat": peer is None or utils.get_peer_id(peer) == chat_id}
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
                   "old_text", "language", "name", "title", "performer", "emoji",
                   "caption", "file_name", "callback_data", "chat_title", "chat_username",
                   "chat_first_name", "chat_last_name", "sender_name", "author_signature", "question", "explanation"}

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
