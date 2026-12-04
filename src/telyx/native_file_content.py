# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared native file preparation and content readback across message namespaces."""
from hashlib import sha256
from telethon import types
from telethon.tl.custom.file import File

from .bot_api import redact, redact_json
from .config import TelyxError
from .message_content import projected_entities, verify_content
from .native_payload import payload_metadata


def media_metadata(media):
    """Project native metadata, never file references/access hashes or bytes."""
    if media is None or isinstance(media, types.MessageMediaEmpty):
        return None
    payload = payload_metadata(media)
    if payload is not None:
        return payload
    if isinstance(media, types.MessageMediaPhoto):
        kind, item = ("live_photo" if media.live_photo else "photo"), media.photo
    elif isinstance(media, types.MessageMediaDocument):
        kind, item = "document", media.document
        if isinstance(item, types.Document):
            attrs = item.attributes
            audio = next((a for a in attrs if isinstance(a, types.DocumentAttributeAudio)), None)
            video = next((a for a in attrs if isinstance(a, types.DocumentAttributeVideo)), None)
            if any(isinstance(a, types.DocumentAttributeSticker) for a in attrs):
                kind = "sticker"
            elif any(isinstance(a, types.DocumentAttributeAnimated) for a in attrs):
                kind = "animation"
            elif audio is not None:
                kind = "voice" if audio.voice else "audio"
            elif video is not None:
                kind = "video_note" if video.round_message else "video"
    else:
        # Other native media can be recognized without exposing raw
        # contacts, geo coordinates, access tokens or external URLs.
        return {"kind": type(media).__name__}
    result = {"kind": kind}
    if kind=="live_photo":
        # Static image and motion document are independently identified.
        if isinstance(item,types.Photo):
            result["photo_id"]=item.id
        if isinstance(media.video,types.Document):
            f=File(media.video)
            result["video"]={"document_id":media.video.id,
                **{key:getattr(f,key) for key in ("size","mime_type","duration","width","height")
                   if getattr(f,key) is not None}}
    if isinstance(item, (types.Document, types.Photo)):
        f = File(item)
        fields = ("name", "mime_type", "size", "duration", "title", "performer", "emoji")
        if not isinstance(item, types.Photo) or item.sizes:
            fields += ("width", "height")
        for key in fields:
            value = getattr(f, key)
            if value is not None:
                result[key] = value
    return result


def media_summary(media):
    return redact_json(media_metadata(media))


def verify_file_content(message,item,options,error_kind):
    verify_content(message, item.caption, item.entities, error_kind=error_kind)
    media = message.media
    document = isinstance(media, types.MessageMediaDocument) and isinstance(media.document, types.Document)
    photo = isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo)
    if not (document or photo) or options.force_document and (not document or media.document.size != item.content_ref.size):
        raise TelyxError(error_kind)
    kind = media_metadata(media)["kind"]
    expected = item.expected_kind
    if getattr(options, "voice_note", False):
        expected = "voice"
    elif getattr(options, "video_note", False):
        expected = "video_note"
    metadata=getattr(item,"audio_metadata",None)
    if metadata is not None:
        expected="voice" if getattr(options,"voice_note",False) else "audio"
        attributes=[attr for attr in media.document.attributes
                    if isinstance(attr,types.DocumentAttributeAudio)] if document else []
        if (len(attributes)!=1 or attributes[0].duration!=metadata.duration
                or any(getattr(metadata,key) is not None and getattr(attributes[0],key)!=getattr(metadata,key)
                       for key in ("title","performer"))):
            raise TelyxError(error_kind,reason="native_audio_metadata_mismatch")
    if expected is not None and kind != expected:
        raise TelyxError(error_kind, expected_kind=redact(expected), observed_kind=kind)


async def upload_native_file(client,req,check,authorize,*,error_kind="native_file_upload_unconfirmed"):
    check()
    authorize()
    async with req.open_content() as stream:
        uploaded=await client.upload_file(stream,file_name=req.filename,file_size=req.content_ref.size)
    check()
    authorize()
    if not isinstance(uploaded,(types.InputFile,types.InputFileBig)):
        raise TelyxError(error_kind)
    return uploaded


def native_audio_attributes(item,options):
    metadata=getattr(item,"audio_metadata",None)
    if metadata is None:
        return {}
    return {"attributes":[types.DocumentAttributeAudio(metadata.duration,
        voice=bool(getattr(options,"voice_note",False)),title=metadata.title,performer=metadata.performer)]}


async def prepare_file(client,item,options,check,authorize,*,album=False):
    """Use the installed SDK upload/attribute path without sending a message."""
    check()
    authorize()
    kwargs={"force_document":options.force_document,
            "supports_streaming":bool(options.supports_streaming),**native_audio_attributes(item,options)}
    if not album and hasattr(options,"voice_note"):
        kwargs.update(voice_note=options.voice_note,video_note=options.video_note,
                      mime_type=options.mime_type,nosound_video=True if options.video_note else None)
    elif album:
        kwargs["nosound_video"]=True
    async with item.open_content() as stream:
        _,media,_=await client._file_to_media(stream,**kwargs)
    check()
    authorize()
    if media is None:
        raise TelyxError("native_file_upload_unconfirmed")
    return media


def media_fidelity(media):
    # Compare native content semantics without retaining file references.
    payload=payload_metadata(media)
    if payload is not None:
        media_value=("payload",payload)
    elif isinstance(media,types.MessageMediaDocument):
        if not isinstance(media.document,types.Document):
            raise TelyxError("native_document_identity_unconfirmed")
        media_value=("document",media.document.id)
    elif isinstance(media,types.MessageMediaPhoto):
        if not isinstance(media.photo,types.Photo):
            raise TelyxError("native_photo_identity_unconfirmed")
        if media.live_photo:
            if not isinstance(media.video,types.Document):
                raise TelyxError("native_live_photo_identity_unconfirmed")
            media_value=("live_photo",media.photo.id,media.video.id)
        else:
            media_value=("photo",media.photo.id)
    elif media is None or isinstance(media,types.MessageMediaEmpty):
        media_value=("none",None)
    else:
        # Do not certify arbitrary rich content from a matching class name.
        media_value=(type(media).__name__,sha256(bytes(media)).hexdigest())
    return media_value


def message_fidelity(message):
    rich=getattr(message,"rich_message",None)
    return (message.message or "",projected_entities(message.entities,message.message or ""),
            media_fidelity(message.media),sha256(bytes(rich)).hexdigest() if rich is not None else None)
