# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Telethon adapter for already-enrolled accounts; no sign-in or token export."""
from __future__ import annotations

import asyncio
import base64
import hashlib
from io import BytesIO
from functools import partial

from telethon import TelegramClient, events, errors, functions, types
from telethon.tl.custom.file import File

from .config import TelyxError
from .bot_api import redact, redact_json
from .store import encode, now


def callback_key(network, user_id, chat_id, message_id, row, column, button):
    payload = [network, user_id, chat_id, message_id, row, column,
               button.text, button.type.data.hex(), bool(button.type.requires_password)]
    return "v2:" + hashlib.sha256(encode(payload).encode()).hexdigest()


def button_rows(message):
    markup = message.reply_markup
    return [list(row.buttons) for row in getattr(markup, "rows", [])]


def _media_metadata(media):
    """Project native metadata, never file references/access hashes or bytes."""
    if media is None or isinstance(media, types.MessageMediaEmpty):
        return None
    if isinstance(media, types.MessageMediaPhoto):
        kind, item = "photo", media.photo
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
    return redact_json(_media_metadata(media))


def serialize_message(message, network, user_id, chat_id):
    buttons = []
    for r, row in enumerate(button_rows(message)):
        items = []
        for c, btn in enumerate(row):
            item = {"row": r, "column": c, "text": getattr(btn, "text", ""),
                    "kind": type(btn.type).__name__}
            if isinstance(btn.type, types.InlineButtonTypeCallback):
                item["callback_key"] = callback_key(network, user_id, chat_id, message.id, r, c, btn)
            items.append(item)
        buttons.append(items)
    result = {
        "message_id": message.id, "outgoing": bool(message.out),
        "text": message.raw_text or "", "reply_to": message.reply_to_msg_id,
        "date": message.date.isoformat() if message.date else None,
        "edit_date": message.edit_date.isoformat() if message.edit_date else None,
        "buttons": buttons, "has_media": bool(message.media),
    }
    summary = _media_metadata(message.media)
    if summary is not None:
        result["media"] = summary
    # Project once over the complete message; credential values found in
    # explicit fields must also be hidden from labels and media metadata.
    return redact_json(result)


def provider_error(exc):
    # Explicit provider rejection is distinct from timeout/unknown delivery.
    # A callback timeout is NOT proof that the bot did nothing.
    definitive = (
        errors.FloodWaitError, errors.SlowModeWaitError, errors.PeerIdInvalidError,
        errors.MessageIdInvalidError, errors.ChatWriteForbiddenError,
        errors.ButtonDataInvalidError, errors.UserIsBlockedError, errors.MessageTooLongError,
        errors.MessageEmptyError,
    )
    error = {"kind": "provider_rejected" if isinstance(exc, definitive) else "outcome_unknown",
             "provider_error": type(exc).__name__}
    if isinstance(getattr(exc, "code", None), int):
        error["provider_code"] = exc.code
    if isinstance(getattr(exc, "seconds", None), int):
        error["retry_after"] = exc.seconds
    return error


class MediaDigest:
    """Native download stream for byte-count/hash assertions without buffering."""
    def __init__(self):
        self.sha256 = hashlib.sha256()
        self.size = 0

    def write(self, chunk):
        self.sha256.update(chunk)
        self.size += len(chunk)
        return len(chunk)

    def tell(self):
        return self.size


def photo_download_variant(photo):
    """Select the largest available still-photo variant, not an attached video."""
    variants = []
    for size in photo.sizes:
        if isinstance(size, types.PhotoSize):
            count = size.size
        elif isinstance(size, types.PhotoSizeProgressive) and size.sizes:
            count = max(size.sizes)
        elif isinstance(size, (types.PhotoCachedSize, types.PhotoStrippedSize)):
            count = len(size.bytes)
        else:
            continue
        variants.append((count, size))
    if not variants:
        raise TelyxError("downloadable_media_required")
    count, size = max(variants, key=lambda pair: pair[0])
    # The native SDK expands stripped thumbnails into JPEG; their serialized
    # byte count is not the downloaded size.
    return size.type, None if isinstance(size, types.PhotoStrippedSize) else count


class TelegramAccount:
    def __init__(self, account, bind, observe, deleted, invalidate):
        self.account = account
        self.bind = bind
        self.observe = observe
        self.deleted = deleted
        self.invalidate = invalidate
        self.client = None
        self.user_id = None
        self.targets = {}
        self.observation_failures = {}
        self._lock = asyncio.Lock()
        self._retiring_client = None
        self._retirement_task = None

    def _retire(self, client):
        # Keep the native owner until its disconnect is confirmed. In
        # particular, never reopen the same SQLite session on cleanup failure.
        self.client = None
        self.targets = {}
        self._retiring_client = client
        # user_id remains the last verified identity for existing operation
        # locks; a detached client is never reported as verified or cached.

    async def _finish_retirement(self):
        client = self._retiring_client
        if client is None:
            return
        task = self._retirement_task
        if task is None or (task.done() and (task.cancelled() or task.result() is not None)):
            async def disconnect():
                try:
                    await client.disconnect()
                except Exception as exc:
                    # Retain only the exception class, even if the caller
                    # was cancelled and never collects this task's result.
                    return type(exc).__name__
            task = self._retirement_task = asyncio.create_task(disconnect())
        # Cancellation of a caller must not abandon a running disconnect
        # or allow the next caller to open a competing session owner.
        error_type = await asyncio.shield(task)
        if error_type is not None:
            raise TelyxError("session_close_failed", error_type=error_type)
        self._retiring_client = None
        self._retirement_task = None

    async def connect(self):
        async with self._lock:
            await self._connect_locked()

    async def _connect_locked(self):
        await self._finish_retirement()
        if self.client is not None and self.client.is_connected():
            return
        # This is an existing authorized session, not enrollment.
        # Do not repeat a non-idempotent application RPC on ambiguous server errors.
        client = self.client
        fresh = client is None
        if fresh:
            client = TelegramClient(str(self.account.session), self.account.api.api_id,
                                    self.account.api.api_hash, request_retries=0,
                                    flood_sleep_threshold=0, raise_last_call_error=True)
        self.client = None
        self.targets = {}
        try:
            await client.connect()
            config = await client(functions.help.GetConfigRequest())
            if bool(config.test_mode) != (self.account.network == "test"):
                self.invalidate("user")
                raise TelyxError("network_mismatch")
            me = await client.get_me()
            if me is None or me.bot:
                self.invalidate("user")
                raise TelyxError("authorized_user_required")
            self.bind("user", me.id)
            if fresh:
                client.add_event_handler(partial(self._observe, "message"), events.NewMessage())
                client.add_event_handler(partial(self._observe, "edit"), events.MessageEdited())
                client.add_event_handler(self._observe_deleted, events.MessageDeleted())
            self.user_id = me.id
            self.client = client
        except BaseException as primary:
            self._retire(client)
            try:
                await self._finish_retirement()
            except (Exception, asyncio.CancelledError) as cleanup:
                # Verification rejection has already invalidated the binding.
                # Preserve that error independently of the cleanup result.
                if isinstance(primary, TelyxError):
                    primary.details["cleanup_error"] = (cleanup.details if isinstance(cleanup, TelyxError)
                                                        else {"kind": "session_cleanup_interrupted"})
            raise

    def local_status(self, target):
        connected = self.client is not None and self.client.is_connected()
        return {"transport_connected": connected,
                "account_cached": self.client is not None and self.user_id is not None,
                "target_cached": target in self.targets,
                "last_observation_failure": self.observation_failures.get(target)}

    def _observation_failed(self, alias, kind, exc):
        previous = self.observation_failures.get(alias)
        self.observation_failures[alias] = {
            "count": (previous["count"] if previous else 0) + 1,
            "event_kind": kind, "at": now(), "error_type": type(exc).__name__,
            "error_kind": exc.details["kind"] if isinstance(exc, TelyxError) else "observation_failed",
        }

    async def _observe(self, kind, event):
        for alias, bot in self.targets.items():
            if event.chat_id == bot.id:
                try:
                    payload = serialize_message(event.message, self.account.network, self.user_id, bot.id)
                    self.observe(alias, {"kind": kind, **payload})
                except Exception as exc:
                    # A failed local observation is not proof of a missing
                    # remote event. Keep safe, process-local failure evidence.
                    self._observation_failed(alias, kind, exc)

    async def _observe_deleted(self, event):
        # Telethon only supplies a chat for channel deletion events.
        # Channel-local IDs must never enter private bot correlation.
        if (not isinstance(event.original_update, types.UpdateDeleteMessages)
                or event.chat_id is not None or self.user_id is None):
            return
        targets = {alias: bot.id for alias, bot in self.targets.items()}
        try:
            self.deleted(self.user_id, targets, event.deleted_ids)
        except Exception as exc:
            # A peerless batch failure cannot identify the affected chat.
            # The evidence records a failed shared observation, not a deletion
            # for each target.
            for alias in targets:
                self._observation_failed(alias, "delete_batch", exc)

    async def resolve(self, target):
        async with self._lock:
            await self._connect_locked()
            if target in self.targets:
                return self.client, self.targets[target]
            config = self.account.targets[target]
            entity = await self.client.get_entity(config.username)
            if not isinstance(entity, types.User) or not entity.bot:
                self.invalidate(("target", target))
                raise TelyxError("bot_identity_required")
            if (entity.username or "").casefold() != config.username.lstrip("@").casefold():
                self.invalidate(("target", target))
                raise TelyxError("bot_username_mismatch")
            self.bind(("target", target), entity.id)
            self.targets[target] = entity
            # Catch-up is best effort; history remains authoritative for reconciliation.
            await self.client.catch_up()
            return self.client, entity

    async def account_identity(self):
        await self.connect()
        return {"user_id": self.user_id}

    async def identity(self, target):
        _, bot = await self.resolve(target)
        return {"user_id": self.user_id, "bot_id": bot.id}

    async def history(self, target, limit, before_id):
        client, bot = await self.resolve(target)
        messages = await client.get_messages(bot, limit=limit, offset_id=before_id or 0)
        actual = [m for m in messages if isinstance(m, types.Message)]
        if any(m.chat_id != bot.id or m.id <= 0 for m in actual):
            raise TelyxError("history_message_mismatch")
        return [serialize_message(m, self.account.network, self.user_id, bot.id)
                for m in actual]

    async def download_media(self, target, message_id, include_content):
        client, bot = await self.resolve(target)
        message = await client.get_messages(bot, ids=message_id)
        if (not isinstance(message, types.Message) or message.id != message_id
                or message.chat_id != bot.id):
            raise TelyxError("media_message_unavailable")
        media = message.media
        document = isinstance(media, types.MessageMediaDocument) and isinstance(media.document, types.Document)
        photo = isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo)
        if not (document or photo):
            raise TelyxError("downloadable_media_required")
        # Let the native client resolve file references/DCs and fetch the actual
        # attachment. Never accept a caller path, file reference or URL.
        options = {}
        if document:
            expected_size = media.document.size
        else:
            options["thumb"], expected_size = photo_download_variant(media.photo)
        sink = bytes if include_content else MediaDigest()
        content = await client.download_media(message, file=sink, **options)
        if include_content:
            if type(content) is not bytes:
                raise TelyxError("unconfirmed_media_download")
            size, sha256 = len(content), hashlib.sha256(content).hexdigest()
        else:
            if content is not sink:
                raise TelyxError("unconfirmed_media_download")
            size, sha256 = sink.size, sink.sha256.hexdigest()
        if (expected_size is not None and size != expected_size) or (photo and not size):
            raise TelyxError("unconfirmed_media_download")
        result = {"message_id": message_id, "media": media_summary(media),
                  "content_size": size, "content_sha256": sha256}
        if photo:
            result["photo_variant"] = options["thumb"]
        if include_content:
            result["content_base64"] = base64.b64encode(content).decode("ascii")
        return result

    async def prepare(self, action, req):
        client, bot = await self.resolve(req.target)
        if action == "send":
            async def invoke():
                message = await client.send_message(bot, req.text, parse_mode=None)
                if (not isinstance(message, types.Message) or message.chat_id != bot.id
                        or not message.out or message.id <= 0 or message.raw_text != req.text):
                    raise TelyxError("unconfirmed_send_result")
                return serialize_message(message, self.account.network, self.user_id, bot.id)
            return invoke
        if action == "send_media":
            async def invoke():
                # Content is supplied explicitly. The name is a provider
                # filename, never a local filesystem path or URL to fetch.
                with BytesIO(req.content) as stream:
                    stream.name = req.filename
                    message = await client.send_file(bot, stream, caption=req.caption,
                        force_document=req.force_document, parse_mode=None)
                if (not isinstance(message, types.Message) or message.chat_id != bot.id
                        or not message.out or message.id <= 0
                        or (message.raw_text or "") != req.caption):
                    raise TelyxError("unconfirmed_media_send_result")
                media = message.media
                document = isinstance(media, types.MessageMediaDocument) and isinstance(media.document, types.Document)
                photo = isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo)
                if (not (document or photo)
                        or req.force_document and (not document or media.document.size != len(req.content))):
                    raise TelyxError("unconfirmed_media_send_result")
                return serialize_message(message, self.account.network, self.user_id, bot.id)
            return invoke
        message = await client.get_messages(bot, ids=req.message_id)
        if (not isinstance(message, types.Message) or message.id != req.message_id
                or message.chat_id != bot.id or message.sender_id != bot.id or message.out):
            raise TelyxError("callback_message_mismatch")
        rows = button_rows(message)
        if req.row >= len(rows) or req.column >= len(rows[req.row]):
            raise TelyxError("button_not_found")
        button = rows[req.row][req.column]
        if not isinstance(button.type, types.InlineButtonTypeCallback):
            raise TelyxError("callback_button_required")
        expected_key = callback_key(self.account.network, self.user_id, bot.id,
                                    message.id, req.row, req.column, button)
        if expected_key != req.callback_key:
            raise TelyxError("button_identity_changed")
        peer = await client.get_input_entity(bot)
        async def invoke():
            # Unlike MessageButton.click(), the raw native request does not swallow
            # BotResponseTimeoutError. Retain an unknown outcome if not confirmed.
            result = await client(functions.messages.GetBotCallbackAnswerRequest(
                peer=peer, msg_id=message.id, data=button.type.data))
            if not isinstance(result, types.messages.BotCallbackAnswer):
                raise TelyxError("unconfirmed_callback_result")
            return {"message_id": message.id, "callback_acknowledged": True,
                    "alert": bool(result.alert), "message": redact(result.message)}
        return invoke

    async def close(self):
        async with self._lock:
            if self.client is not None:
                self._retire(self.client)
            await self._finish_retirement()
