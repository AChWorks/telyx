# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native translation, transcription and sticker/emoji metadata, on the owned session."""
from functools import partial

from telethon import errors, functions, types

from .bot_api import redact_json
from .config import TelyxError
from .message_content import projected_entities, redact_projected_links, validate_text_spans
from .native_request import uncached, validate_native_request
from .native_routing import message_route
from .peers import peer_id


CONTENT_READS = {"sticker_sets_list", "sticker_set_read", "custom_emoji_read"}
TRANSCRIPTION_SUBMISSION_STAGE = "native_transcription_submitting"


def safe_text(value):
    return redact_json(redact_projected_links(value, scan_text_urls=True))


def checked_message(message, mid, route):
    if not isinstance(message, types.Message) or message.id != mid or not route.belongs(message):
        raise TelyxError("content_message_identity_unconfirmed")


async def translate_messages(client, entity, actor, req, check, authorize):
    route = await message_route(client, entity, actor, req, check, authorize, for_read=True)
    route.authorize(authorize)
    rows = await client.get_messages(entity, ids=req.message_ids)
    check()
    route.authorize(authorize)
    if not isinstance(rows, (list, tuple)) or len(rows) != len(req.message_ids):
        raise TelyxError("content_message_selection_unconfirmed")
    for row, mid in zip(rows, req.message_ids):
        checked_message(row, mid, route)
    request = validate_native_request(client,
        functions.messages.TranslateTextRequest(to_lang=req.to_lang, peer=route.input_peer, id=req.message_ids),
        serialization_error="native_translation_request_invalid", capacity_error="native_translation_request_too_large")
    try:
        response = await client(request)
    except errors.RPCError as exc:
        identifier = getattr(exc, "message", None)
        if identifier in ("INPUT_TEXT_EMPTY", "INPUT_TEXT_TOO_LONG", "TO_LANG_INVALID",
                          "TRANSLATE_REQ_FAILED", "TRANSLATE_REQ_QUOTA_EXCEEDED",
                          "TRANSLATIONS_DISABLED", "TRANSLATION_TIMEOUT"):
            raise TelyxError("native_translation_unavailable", provider_identifier=identifier,
                             provider_code=exc.code, provider_error=type(exc).__name__) from None
        raise
    check()
    route.authorize(authorize)
    if (not isinstance(response, types.messages.TranslateResult)
            or len(response.result) != len(req.message_ids)):
        # The native vector is positional. An omitted element cannot safely
        # be matched to any of the selected message IDs.
        raise TelyxError("translation_result_identity_unconfirmed")
    translations = []
    for mid, item in zip(req.message_ids, response.result):
        if not isinstance(item, types.TextWithEntities) or not isinstance(item.text, str):
            raise TelyxError("translation_result_unconfirmed")
        try:
            validate_text_spans(item.text, item.entities)
            entities = projected_entities(item.entities, item.text, decimal_document_ids=True)
        except (ValueError, TypeError, AttributeError):
            raise TelyxError("translation_entities_unconfirmed") from None
        projected = safe_text({"message_id": mid, "text": item.text, "entities": entities,
                               "entity_offsets": "telegram_utf16"})
        if projected["text"] != item.text:
            projected["entity_offsets"] = "original_telegram_utf16_text_redacted"
        translations.append(projected)
    return {"marked_id": route.peer.marked_id, **route.fields(), "to_lang": req.to_lang,
            "messages": translations, "complete": True, "basis": "native_message_translation"}


def transcription_fields(native):
    if type(native.transcription_id) is not int or not isinstance(native.text, str):
        raise TelyxError("transcription_result_unconfirmed")
    pending = bool(native.pending)
    return {"transcription_id": str(native.transcription_id), "text": native.text,
            "pending": pending, "complete": not pending}


async def transcribe_message(client, entity, actor, req, check, authorize, progress):
    route = await message_route(client, entity, actor, req, check, authorize, for_read=True)
    route.authorize(authorize)
    message = await client.get_messages(entity, ids=req.message_id)
    check()
    checked_message(message, req.message_id, route)
    route.authorize(authorize)
    # Telegram decides which voice/media types and account allowance are
    # eligible. Do not infer eligibility from Premium status or MIME alone.
    request = functions.messages.TranscribeAudioRequest(route.input_peer, req.message_id)
    base = {"message_id": req.message_id, "marked_id": route.peer.marked_id, **route.fields()}
    progress({**base, "stage": TRANSCRIPTION_SUBMISSION_STAGE})
    try:
        response = await client(request)
    except errors.RPCError as exc:
        if getattr(exc, "message", None) == "TRANSCRIPTION_FAILED":
            # The provider reported failure, but does not establish that
            # a trial allowance was not consumed. Preserve uncertainty.
            raise TelyxError("native_transcription_failed", provider_identifier="TRANSCRIPTION_FAILED",
                             provider_code=exc.code, provider_error=type(exc).__name__) from None
        raise
    check()
    route.authorize(authorize)
    if not isinstance(response, types.messages.TranscribedAudio):
        raise TelyxError("transcription_result_unconfirmed")
    fields = transcription_fields(response)
    if response.trial_remains_num is not None:
        fields["trial_remains_num"] = response.trial_remains_num
    if response.trial_remains_until_date is not None:
        fields["trial_remains_until_date"] = response.trial_remains_until_date.isoformat()
    return safe_text({**base, **fields, "basis": "native_transcription_ack"})


def transcription_event_fields(update):
    if (type(update.msg_id) is not int or update.msg_id <= 0
            or not isinstance(update.peer, (types.PeerUser, types.PeerChat, types.PeerChannel))):
        raise TelyxError("transcription_update_identity_unconfirmed")
    return safe_text({"message_id": update.msg_id, **transcription_fields(update)})


async def transcription_route_fields(client, entity, peer, mid, check):
    # The native update identifies the parent peer and exact message, but
    # omits forum/Monoforum subroute fields. Only those routes need readback.
    if not peer.forum and not getattr(entity, "bot_forum_view", False) and peer.kind != "monoforum":
        return {}
    message = await client.get_messages(entity, ids=mid)
    check()
    if (not isinstance(message, types.Message) or message.id != mid
            or peer_id(message.peer_id) != peer.marked_id):
        raise TelyxError("transcription_update_identity_unconfirmed")
    if peer.kind == "monoforum":
        if not isinstance(message.saved_peer_id, types.PeerUser) or message.saved_peer_id.user_id <= 0:
            raise TelyxError("transcription_update_thread_unconfirmed")
        return {"thread_peer_id": message.saved_peer_id.user_id}
    from .native_topics import message_topic
    return {"topic_id": message_topic(message, peer.marked_id)}


def pack_kind(native):
    return "custom_emoji" if native.emojis else "masks" if native.masks else "stickers"


def pack_summary(native):
    if (not isinstance(native, types.StickerSet) or type(native.id) is not int
            or not isinstance(native.short_name, str) or not native.short_name
            or type(native.count) is not int or native.count < 0):
        raise TelyxError("sticker_set_identity_unconfirmed")
    return {"set_id": str(native.id), "short_name": native.short_name, "title": native.title,
            "kind": pack_kind(native), "count": native.count, "hash": native.hash,
            "archived": bool(native.archived), "official": bool(native.official),
            "creator": bool(native.creator), "text_color": bool(native.text_color),
            "installed_at": native.installed_date.isoformat() if native.installed_date is not None else None}


def pack_reference(native):
    # Native hashes/file references remain internal. The stable ID and
    # public short name are enough for interoperability and discovery.
    if isinstance(native, types.InputStickerSetID):
        return {"set_id": str(native.id)}
    if isinstance(native, types.InputStickerSetShortName):
        return {"short_name": native.short_name}
    return None


def document_summary(native, *, kind=None, pack=None):
    if not isinstance(native, types.Document) or type(native.id) is not int:
        raise TelyxError("sticker_document_identity_unconfirmed")
    attrs = [a for a in native.attributes
             if isinstance(a, (types.DocumentAttributeSticker, types.DocumentAttributeCustomEmoji))]
    if len(attrs) != 1:
        raise TelyxError("sticker_document_identity_unconfirmed")
    attr = attrs[0]
    actual = ("custom_emoji" if isinstance(attr, types.DocumentAttributeCustomEmoji)
              else "masks" if attr.mask else "stickers")
    if kind is not None and actual != kind:
        raise TelyxError("sticker_document_kind_mismatch")
    reference = pack_reference(attr.stickerset)
    if pack is not None:
        if reference is not None and (("set_id" in reference and reference["set_id"] != pack["set_id"])
                or ("short_name" in reference and reference["short_name"].casefold() != pack["short_name"].casefold())):
            raise TelyxError("sticker_document_set_mismatch")
        # Some provider-owned sets use a special InputStickerSet constructor.
        # The enclosing verified pack vector supplies membership in that case.
        reference = {"set_id": pack["set_id"], "short_name": pack["short_name"]}
    row = {"document_id": str(native.id), "kind": actual, "emoji": attr.alt,
           "mime_type": native.mime_type, "size": native.size,
           "sticker_set": reference}
    if actual == "custom_emoji":
        # All pack/document IDs are exact decimal strings; expose the Bot API
        # custom_emoji_id field as well for interoperable consumers.
        row.update(custom_emoji_id=str(native.id), free=bool(attr.free), text_color=bool(attr.text_color))
    image = next((a for a in native.attributes
                  if isinstance(a, (types.DocumentAttributeImageSize, types.DocumentAttributeVideo))), None)
    if image is not None:
        row.update(width=image.w, height=image.h)
    return row


async def list_packs(client, req, check):
    request = {"stickers": functions.messages.GetAllStickersRequest,
               "masks": functions.messages.GetMaskStickersRequest,
               "custom_emoji": functions.messages.GetEmojiStickersRequest}[req.kind]
    response = await uncached(client, request, types.messages.AllStickersNotModified, check)
    if not isinstance(response, types.messages.AllStickers):
        raise TelyxError("sticker_set_inventory_unavailable")
    rows = [pack_summary(item) for item in response.sets]
    if len({row["set_id"] for row in rows}) != len(rows) or any(row["kind"] != req.kind for row in rows):
        raise TelyxError("sticker_set_inventory_identity_unconfirmed")
    return {"kind": req.kind, "sets": rows, "complete": True, "basis": "native_installed_sticker_sets"}


async def read_pack(client, req, check):
    request = partial(functions.messages.GetStickerSetRequest, types.InputStickerSetShortName(req.short_name))
    response = await uncached(client, request, types.messages.StickerSetNotModified, check)
    if not isinstance(response, types.messages.StickerSet):
        raise TelyxError("sticker_set_snapshot_unavailable")
    summary = pack_summary(response.set)
    if summary["short_name"].casefold() != req.short_name.casefold():
        raise TelyxError("sticker_set_identity_unconfirmed")
    seen, docs, unresolved = set(), [], []
    for item in response.documents:
        if not isinstance(item, (types.Document, types.DocumentEmpty)) or type(item.id) is not int or item.id in seen:
            raise TelyxError("sticker_document_identity_unconfirmed")
        seen.add(item.id)
        if isinstance(item, types.DocumentEmpty):
            unresolved.append(str(item.id))
        else:
            docs.append(document_summary(item, kind=summary["kind"], pack=summary))
    available = {row["document_id"] for row in docs}
    associations, keywords = [], []
    for item in response.packs:
        if not isinstance(item, types.StickerPack):
            raise TelyxError("sticker_set_association_unconfirmed")
        associations.append({"emoji": item.emoticon, "document_ids": [str(mid) for mid in item.documents]})
        unresolved.extend(str(mid) for mid in item.documents if str(mid) not in available)
    for item in response.keywords:
        if not isinstance(item, types.StickerKeyword):
            raise TelyxError("sticker_set_association_unconfirmed")
        keywords.append({"document_id": str(item.document_id), "keywords": list(item.keyword)})
        if str(item.document_id) not in available:
            unresolved.append(str(item.document_id))
    complete = not unresolved and len(docs) == summary["count"]
    return {"set": summary, "documents": docs, "emoji_associations": associations,
            "keywords": keywords, "complete": complete,
            **({"reason": "native_sticker_set_partial", "unresolved_document_ids": list(dict.fromkeys(unresolved))}
               if not complete else {}), "basis": "native_sticker_set"}


async def read_custom_emoji(client, req, check):
    request = validate_native_request(client, functions.messages.GetCustomEmojiDocumentsRequest(req.document_ids),
        serialization_error="native_custom_emoji_request_invalid", capacity_error="native_custom_emoji_request_too_large")
    response = await client(request)
    check()
    if not isinstance(response, list):
        raise TelyxError("custom_emoji_snapshot_unavailable")
    requested = set(req.document_ids)
    seen, found = set(), {}
    for item in response:
        if (not isinstance(item, (types.Document, types.DocumentEmpty))
                or type(item.id) is not int or item.id not in requested or item.id in seen):
            raise TelyxError("custom_emoji_identity_unconfirmed")
        seen.add(item.id)
        if isinstance(item, types.Document):
            found[item.id] = document_summary(item, kind="custom_emoji")
    missing = [str(mid) for mid in req.document_ids if mid not in found]
    return {"documents": [found[mid] for mid in req.document_ids if mid in found],
            "complete": not missing, "missing_document_ids": missing,
            **({"reason": "native_custom_emoji_partial"} if missing else {}), "basis": "native_custom_emoji_documents"}


async def read_content(client, req, method, check):
    handler = {"sticker_sets_list": list_packs, "sticker_set_read": read_pack,
               "custom_emoji_read": read_custom_emoji}[method]
    return redact_json(await handler(client, req, check))
