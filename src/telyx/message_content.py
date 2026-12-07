# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native text entity contracts and safe message-content projection."""
from __future__ import annotations

from typing import Annotated, Literal
import re
from datetime import datetime, timezone
from urllib.parse import unquote, unquote_plus, urlsplit

from pydantic import Field, model_validator, field_validator, model_serializer
from telethon import types, utils

from .config import StrictModel, TelyxError
from .provider_catalog import span_entity_kinds
from .values import digest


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
    # Telegram's native document_id is a signed TL long.
    document_id: int = Field(gt=0, le=2**63-1)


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
        if any(entity.offset < 0 or entity.length <= 0 or entity.offset not in boundaries
               or entity.offset + entity.length not in boundaries for entity in entities):
            raise ValueError("invalid UTF-16 entity span")


class TextContent(StrictModel):
    text: str = Field(min_length=1)
    entities: list[FormattingEntity] | None = None

    @model_validator(mode="after")
    def entity_ranges(self):
        validate_text_spans(self.text, self.entities)
        return self


class ReplyQuote(TextContent):
    position: int | None = Field(default=None,ge=0,
        description="UTF-16 offset in the exact original message; omitted uses its first matching occurrence.")


class LinkPreviewOptions(StrictModel):
    is_disabled: bool | None = None
    url: str | None = Field(default=None,min_length=1)
    prefer_small_media: bool | None = None
    prefer_large_media: bool | None = None
    show_above_text: bool | None = None

    @model_validator(mode="after")
    def distinct_size(self):
        if self.prefer_small_media and self.prefer_large_media:
            raise ValueError("select one preferred link preview size")
        if self.is_disabled and (self.url is not None or self.prefer_small_media or
                                 self.prefer_large_media or self.show_above_text):
            raise ValueError("disabled preview cannot select a URL, size or position")
        return self


DELIVERY_FIELDS=("reply_quote","message_effect_id","silent","protect_content","link_preview_options",
                 "direct_messages_topic_id","direct_messages_update_key")


def omit_absent_delivery(result,*,retain=()):
    for key in DELIVERY_FIELDS:
        if key not in retain and result.get(key) is None:
            result.pop(key,None)
    return result


class ReplyDeliveryOptions(StrictModel):
    reply_quote: ReplyQuote | None = None
    silent: bool | None = None
    protect_content: bool | None = None

    @model_validator(mode="after")
    def quote_requires_reply(self):
        if self.reply_quote is not None and getattr(self,"reply_to",None) is None:
            raise ValueError("a native reply quote requires an exact reply_to message")
        return self

    @model_serializer(mode="wrap")
    def delivery_shape(self,handler):
        return omit_absent_delivery(handler(self))


class SingleDeliveryOptions(ReplyDeliveryOptions):
    message_effect_id: str | int | None = Field(default=None,description="Exact native 64-bit effect ID; decimal string recommended.")

    @field_validator("message_effect_id")
    @classmethod
    def exact_effect_id(cls,value):
        if value is None:
            return None
        if type(value) is str and not re.fullmatch(r"-?[0-9]+",value):
            raise ValueError("effect ID must be a decimal integer")
        number=int(value)
        if not -(1<<63)<=number<(1<<63):
            raise ValueError("effect ID must fit a native signed 64-bit integer")
        return str(number)


class PreviewControl(StrictModel):
    link_preview_options: LinkPreviewOptions | None = None

    @model_serializer(mode="wrap")
    def preview_shape(self,handler):
        return omit_absent_delivery(handler(self))


def quote_position(source,quote):
    if quote.position is None:
        index=source.find(quote.text)
        if index<0:
            raise TelyxError("reply_quote_source_mismatch",effect_dispatched=False)
        return len(source[:index].encode("utf-16-le"))//2
    raw=source.encode("utf-16-le")
    start=quote.position*2
    length=len(quote.text.encode("utf-16-le"))
    if raw[start:start+length]!=quote.text.encode("utf-16-le"):
        raise TelyxError("reply_quote_source_mismatch",effect_dispatched=False)
    # Exclude a malformed offset that begins within a surrogate pair.
    try:
        raw[:start].decode("utf-16-le")
    except UnicodeError:
        raise TelyxError("reply_quote_source_mismatch",effect_dispatched=False) from None
    return quote.position


def apply_native_quote(reply,source,quote):
    if quote is None:
        return reply
    if not isinstance(reply,types.InputReplyToMessage):
        raise TelyxError("reply_quote_context_unavailable",effect_dispatched=False)
    reply.quote_offset=quote_position(source.raw_text or "",quote)
    reply.quote_text=quote.text
    reply.quote_entities=native_entities(quote.entities)
    return reply


def native_preview(options):
    """Return MTProto text request flags and an optional explicit webpage."""
    if options is None:
        return {},None
    flags={}
    if options.is_disabled is not None:
        flags["no_webpage"]=options.is_disabled
    if options.show_above_text is not None:
        flags["invert_media"]=options.show_above_text
    if (options.prefer_large_media or options.prefer_small_media) and options.url is None:
        raise TelyxError("link_preview_size_requires_native_url",effect_dispatched=False)
    media=(types.InputMediaWebPage(options.url,force_large_media=options.prefer_large_media,
           force_small_media=options.prefer_small_media,optional=True) if options.url is not None else None)
    return flags,media


def native_send_options(req,*,effect=True):
    fields={"silent":getattr(req,"silent",None),"noforwards":getattr(req,"protect_content",None)}
    if effect:
        value=getattr(req,"message_effect_id",None)
        fields["effect"]=int(value) if value is not None else None
    return {k:v for k,v in fields.items() if v is not None}


def native_preview_evidence(message):
    media=getattr(message,"media",None)
    if not isinstance(media,types.MessageMediaWebPage):
        return None
    page=media.webpage
    result={"state":"available" if isinstance(page,types.WebPage) else
            "pending" if isinstance(page,types.WebPagePending) else "unavailable",
            "prefer_large_media":bool(media.force_large_media),
            "prefer_small_media":bool(media.force_small_media),
            "show_above_text":bool(getattr(message,"invert_media",False))}
    url=getattr(page,"url",None)
    if isinstance(url,str):
        result["url_sha256"]=digest(url)
    return result


def observed_fields(expected,actual):
    if actual is None:
        return "not_observed"
    return "matched" if all(actual.get(k)==v for k,v in expected.items()) else "provider_fields_differ"


def native_delivery_evidence(req,message,reply=None):
    evidence={}
    if getattr(req,"message_effect_id",None) is not None:
        actual=getattr(message,"effect",None)
        evidence["message_effect_id"]=("not_observed" if actual is None else
            "matched" if str(actual)==str(req.message_effect_id) else "provider_fields_differ")
    if getattr(req,"silent",None) is not None:
        evidence["silent"]="matched" if bool(message.silent)==req.silent else "provider_fields_differ"
    if getattr(req,"protect_content",None) is not None:
        evidence["protect_content"]="matched" if bool(message.noforwards)==req.protect_content else "provider_fields_differ"
    quote=getattr(req,"reply_quote",None)
    if quote is not None:
        ctx=reply_context(message,message.chat_id)
        expected={"quote_text":quote.text}
        position=getattr(reply,"quote_offset",quote.position)
        if position is not None:
            expected["quote_offset"]=position
        if quote.entities is not None:
            expected["quote_entities"]=projected_entities(native_entities(quote.entities),quote.text)
        actual=None if ctx is None or "quote_text" not in ctx else dict(ctx)
        if actual is not None and quote.entities is not None:
            actual.setdefault("quote_entities",[])
        evidence["reply_quote"]=observed_fields(expected,actual)
    preview=getattr(req,"link_preview_options",None)
    if preview is not None:
        actual=native_preview_evidence(message)
        if preview.is_disabled:
            evidence["link_preview_options"]="matched" if actual is None else "provider_fields_differ"
        elif actual is None or actual["state"]!="available":
            evidence["link_preview_options"]="not_observed"
        else:
            expected={key:getattr(preview,key) for key in ("prefer_small_media","prefer_large_media",
                       "show_above_text") if getattr(preview,key) is not None}
            if preview.url is not None:
                expected["url_sha256"]=digest(preview.url)
            evidence["link_preview_options"]=observed_fields(expected,actual)
    return {"delivery_verification":evidence} if evidence else {}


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


def projected_entities(entities, text=None, *, decimal_document_ids=False):
    result = []
    for entity in entities or []:
        value = entity_metadata(entity)
        if decimal_document_ids and isinstance(entity, types.MessageEntityCustomEmoji):
            # Opt in for new result contracts without changing historical
            # projections or native entity comparison semantics.
            value["document_id"] = str(entity.document_id)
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


def _url_parameters(parameters):
    """Yield raw values and their offsets without changing the URL spelling."""
    offset = 0
    for pair in parameters.split("&"):
        key, separator, value = pair.partition("=")
        if separator and value:
            yield unquote_plus(key).casefold(), offset + len(key) + 1, value
        offset += len(pair) + 1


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
        for key, _, value in _url_parameters(parameters):
            if key in _CREDENTIAL_FIELDS:
                values.update((value, unquote_plus(value)))
    values.discard("")
    return values


# Explicit URI syntax in prose, including the schemeless Telegram forms
# accepted by normalize_invite. Do not guess that arbitrary words are URLs.
_TELEGRAM_URL = re.compile(r"^(?:t\.me|telegram\.me|telegram\.dog)/", re.IGNORECASE)
_URL_PREFIX = r"(?<![\w./@-])(?:[a-z][a-z0-9+.-]*://|(?:t\.me|telegram\.me|telegram\.dog)/)"
_URL_START = re.compile(_URL_PREFIX, re.IGNORECASE)
_TEXT_URL = re.compile(_URL_PREFIX + r"""[^\s<>"'\x60\u2018\u2019\u201c\u201d]+""", re.IGNORECASE)
_PROSE_END = ".,;!?)]}"


def _trim_prose_url(url):
    # Retain balanced brackets (IPv6 authorities) and URI parentheses.
    closing = {")": "(", "]": "[", "}": "{"}
    while url and url[-1] in _PROSE_END:
        char = url[-1]
        if char in closing and url.count(char) <= url.count(closing[char]):
            break
        url = url[:-1]
    return url


def _historical_urls(text, field):
    explicit = field == "url" and text and not any(c.isspace() for c in text)
    candidates = ((0, text),) if explicit else ((m.start(), m.group()) for m in _TEXT_URL.finditer(text))
    for origin, raw in candidates:
        # Adjacent links separated by ordinary prose punctuation are distinct
        # URLs, not a single opaque path or credential value.
        boundaries = [0] + [m.start() for m in _URL_START.finditer(raw)
                            if m.start() and raw[m.start()-1] in _PROSE_END] + [len(raw)]
        for start, end in zip(boundaries, boundaries[1:]):
            url = raw[start:end]
            if not explicit or len(boundaries) > 2:
                url = _trim_prose_url(url)
            if url:
                yield origin + start, origin + start + len(url), url


def _url_ranges(url):
    """Credential value spans in one explicit URI, with decoded forms.

    Reuse native invite grammar and named credential fields. Keep unrelated
    URL components byte-for-byte, even for very short credential values.
    Return literal nested URI candidates in noncredential parameter values
    for the caller to inspect without decoding arbitrary embedded content.
    """
    from .models import normalize_invite

    prefix = "https://" if _TELEGRAM_URL.match(url) else ""
    try:
        parsed = urlsplit(prefix + url)
    except ValueError:
        return [], []
    ranges, nested = [], []

    def add(start, raw, decoded):
        if raw:
            ranges.append((start, start + len(raw), decoded))

    scheme_end = url.find("://")
    authority_start = 0 if prefix else scheme_end + 3 if scheme_end >= 0 else None
    if authority_start is None and url.startswith("//"):
        authority_start = 2
    if authority_start is not None:
        authority_end = authority_start + len(parsed.netloc)
        if url[authority_start:authority_end] == parsed.netloc:
            if parsed.password:
                userinfo = parsed.netloc.rpartition("@")[0]
                user, _, password = userinfo.partition(":")
                add(authority_start + len(user) + 1, password, unquote(password))
            # Validate the explicit invitation path with normalize_invite.
            # Query/fragment components are independent. Percent-encoded
            # path bytes are mapped back to the exact raw credential span.
            if parsed.scheme in ("http", "https") and _TELEGRAM_URL.match(parsed.netloc + "/"):
                path = parsed.path.rstrip(_PROSE_END)
                decoded_path = unquote(path)
                try:
                    native = normalize_invite(prefix + url[:authority_end] + decoded_path)
                except ValueError:
                    pass
                else:
                    position = decoded_path.rfind(native)
                    # Accepted invitation paths are ASCII. Each raw literal
                    # or percent-encoded byte maps to one decoded character.
                    spans = list(re.finditer(r"%[0-9a-fA-F]{2}|.", path))
                    if position >= 0 and len(spans) == len(decoded_path):
                        left = spans[position].start()
                        right = spans[position + len(native) - 1].end()
                        add(authority_end + left, path[left:right], native)

    head, fragment_sep, fragment = url.partition("#")
    base, query_sep, query = head.partition("?")
    deep_invite = parsed.scheme == "tg" and parsed.netloc.casefold() == "join" and not parsed.path
    for offset, parameters, is_query in (
        (len(base) + 1, query if query_sep else "", True),
        (len(head) + 1, fragment if fragment_sep else "", False),
    ):
        for key, start, value in _url_parameters(parameters):
            if key in _CREDENTIAL_FIELDS:
                add(offset + start, value, unquote_plus(value))
            elif deep_invite and is_query and key == "invite":
                try:
                    native = normalize_invite("tg://join?invite=" + value)
                except ValueError:
                    continue
                add(offset + start, value, native)
            else:
                # A literal redirect value may itself be an explicit private
                # invite or credential-bearing URL. Its ordinary outer
                # parameter name does not change that URL's meaning.
                nested.extend((offset + start + left, item)
                              for left, _, item in _historical_urls(value, None))
    return ranges, nested


def _historical_url_ranges(url):
    # Every embedded candidate is a strict substring of the parent URI.
    # Iterate rather than imposing a recursion-depth policy on valid text.
    pending = [(0, url)]
    ranges = set()
    while pending:
        offset, value = pending.pop()
        found, nested = _url_ranges(value)
        ranges.update((offset + left, offset + right, decoded) for left, right, decoded in found)
        pending.extend((offset + start, item) for start, item in nested)
    return sorted(ranges)


def redact_projected_links(document, *, known_secrets=(), additional_text_fields=(),
                           scan_text_urls=False):
    """Redact explicit URL credentials and identified secrets while preserving schema keys.

    All field names and structural kind/identity values are toolkit-owned.
    A credential may be short (even "text"); it must not rename schema keys.
    Historical projection opts into explicit URL scanning even in plain text,
    without extending other message/interaction contracts.
    """
    secrets = {value for value in known_secrets if isinstance(value, str) and value}
    text_fields = {"text", "url", "copy_text", "query", "placeholder", "quote_text",
                   "old_text", "language", "name", "title", "performer", "emoji",
                   "caption", "file_name", "callback_data", "chat_title", "chat_username",
                   "chat_first_name", "chat_last_name", "sender_name", "author_signature", "question", "explanation"}
    text_fields.update(additional_text_fields)

    def collect(value, field=None):
        if isinstance(value, list):
            for child in value:
                collect(child, field if scan_text_urls else None)
        elif isinstance(value, dict):
            for key, child in value.items():
                collect(child, key)
        elif isinstance(value, str):
            if scan_text_urls and field in text_fields:
                for _, _, url in _historical_urls(value, field):
                    for start, end, decoded in _historical_url_ranges(url):
                        secrets.update((url[start:end], decoded))
            elif field == "url":
                secrets.update(url_credentials(value))

    collect(document)
    secrets.discard("")
    if not secrets:
        return document
    ordered = sorted(secrets, key=lambda secret: (-len(secret), secret))

    def mask(text):
        # Never cache credential-containing regexes or re-process markers.
        pieces = [(False, text)]

        def split(piece, secret):
            if not scan_text_urls:
                return piece.split(secret)
            # Historical text can contain unrelated words sharing a very
            # short opaque value. Mask confirmed standalone copies, not
            # arbitrary substrings of ordinary words. URL credentials
            # themselves are masked by exact component spans below.
            def token_char(char):
                return char.isalnum() or char in "_-"
            parts = []
            last = search = 0
            while (index := piece.find(secret, search)) >= 0:
                end = index + len(secret)
                search = end
                if ((index and token_char(piece[index - 1]) and token_char(secret[0]))
                        or (end < len(piece) and token_char(piece[end]) and token_char(secret[-1]))):
                    continue
                parts.append(piece[last:index])
                last = end
            parts.append(piece[last:])
            return parts

        for secret in ordered:
            updated = []
            for masked, piece in pieces:
                if masked:
                    updated.append((True, piece))
                else:
                    for index, part in enumerate(split(piece, secret)):
                        if index:
                            updated.append((True, "[redacted credential]"))
                        updated.append((False, part))
            pieces = updated
        return "".join(piece for _, piece in pieces)

    def mask_historical(text, field):
        parts = []
        last = 0
        for start, end, url in _historical_urls(text, field):
            parts.append(mask(text[last:start]))
            previous = 0
            merged = []
            for left, right, _ in _historical_url_ranges(url):
                if merged and left <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], right))
                else:
                    merged.append((left, right))
            for left, right in merged:
                parts.extend((url[previous:left], "[redacted credential]"))
                previous = right
            parts.append(url[previous:])
            last = end
        parts.append(mask(text[last:]))
        return "".join(parts)

    def project(value, field=None):
        if isinstance(value, dict):
            return {key: project(child, key) for key, child in value.items()}
        if isinstance(value, list):
            return [project(child, field) for child in value]
        if isinstance(value, str) and field in text_fields:
            return mask_historical(value, field) if scan_text_urls else mask(value)
        return value

    return project(document)
