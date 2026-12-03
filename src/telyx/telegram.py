# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Telethon adapter for already-enrolled accounts; no sign-in or token export."""
from __future__ import annotations

import asyncio
import base64
import hashlib
from contextlib import AsyncExitStack
from functools import partial

from telethon import events, errors, functions, types
from telethon.tl.custom.file import File

from .config import TelyxError
from .native_client import native_client, verify_network
from .diagnostic import exception_details, failure_log
from .bot_api import redact, redact_json
from .store import encode, now
from .native_payload import native_media, payload_metadata, verify_payload
from .peers import (peer_id, peer_fields, peer_namespace, matches_context,
                    sent_by_actor, owned_outgoing, iter_dialog_identities)
from .native_membership import read_membership, read_invite
from .message_content import (native_entities, projected_entities, redact_projected_links,
                              reply_context, verify_text, verify_content)


def callback_key(network, user_id, chat_id, message_id, row, column, button):
    payload = [network, user_id, chat_id, message_id, row, column,
               button.text, button.type.data.hex(), bool(button.type.requires_password)]
    return "v2:" + hashlib.sha256(encode(payload).encode()).hexdigest()


def button_key(network, user_id, chat_id, message_id, row, column, button):
    # A separate identity namespace leaves historic callback keys unchanged.
    payload = [network, user_id, chat_id, message_id, row, column, bytes(button).hex()]
    return "button:v1:" + hashlib.sha256(encode(payload).encode()).hexdigest()


def button_metadata(button):
    native = button.type
    result = {}
    if isinstance(native, (types.InlineButtonTypeUrl, types.InlineButtonTypeUrlAuth,
                           types.InlineButtonTypeWebView, types.ButtonTypeSimpleWebView)):
        # URLs are observed test data; never open or request authenticated
        # WebView/login URLs merely by projecting a message.
        result["url"] = native.url
    if isinstance(native, types.InlineButtonTypeUrlAuth):
        result["button_id"] = native.button_id
        result["requires_confirmation"] = True
    if isinstance(native, types.InlineButtonTypeSwitchInline):
        result["query"] = native.query
        result["same_peer"] = bool(native.same_peer)
    if isinstance(native, types.InlineButtonTypeCopy):
        result["copy_text"] = native.copy_text
    if isinstance(native, types.InlineButtonTypeUserProfile):
        result["user_id"] = native.user_id
    if isinstance(native, types.ButtonTypeRequestPeer):
        result["button_id"] = native.button_id
        result["max_quantity"] = native.max_quantity
        result["peer_kind"] = type(native.peer_type).__name__
    if isinstance(native, types.ButtonTypeRequestPoll) and native.quiz is not None:
        result["quiz"] = native.quiz
    style = getattr(button, "style", None)
    if isinstance(style, types.KeyboardButtonStyle):
        result["style"] = {name: getattr(style, name) for name in
                           ("bg_primary", "bg_danger", "bg_success", "icon")
                           if getattr(style, name) is not None}
    return result


def keyboard_metadata(markup):
    if not isinstance(markup, (types.ReplyInlineMarkup, types.ReplyKeyboardMarkup,
                               types.ReplyKeyboardHide, types.ReplyKeyboardForceReply)):
        return None
    return {"kind": type(markup).__name__, **{
        name: getattr(markup, name) for name in
        ("resize", "single_use", "selective", "persistent", "force_reply", "placeholder")
        if getattr(markup, name, None) is not None}}


def button_rows(message):
    markup = message.reply_markup
    return [list(row.buttons) for row in getattr(markup, "rows", [])]


def _media_metadata(media):
    """Project native metadata, never file references/access hashes or bytes."""
    if media is None or isinstance(media, types.MessageMediaEmpty):
        return None
    payload = payload_metadata(media)
    if payload is not None:
        return payload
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


def verified_media_message(message, item, req, user_id, bot_id, error_kind):
    if (not isinstance(message, types.Message) or message.chat_id != bot_id
            or message.id <= 0 or not sent_by_actor(message,user_id,bot_id)):
        raise TelyxError(error_kind)
    verify_content(message, item.caption, item.entities, error_kind=error_kind)
    media = message.media
    document = isinstance(media, types.MessageMediaDocument) and isinstance(media.document, types.Document)
    photo = isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo)
    if not (document or photo) or req.force_document and (not document or media.document.size != item.content_ref.size):
        raise TelyxError(error_kind)
    kind = _media_metadata(media)["kind"]
    expected = item.expected_kind
    if getattr(req, "voice_note", False):
        expected = "voice"
    elif getattr(req, "video_note", False):
        expected = "video_note"
    if expected is not None and kind != expected:
        raise TelyxError(error_kind, expected_kind=redact(expected), observed_kind=kind)
    if req.reply_to is not None:
        context = reply_context(message, bot_id)
        if message.reply_to_msg_id != req.reply_to or context is None or not context["same_chat"]:
            raise TelyxError("unconfirmed_reply_result")


def media_groups(messages):
    groups = []
    seen_ids, seen_groups = set(), set()
    for index, message in enumerate(messages):
        if message.id in seen_ids:
            raise TelyxError("unconfirmed_album_result")
        seen_ids.add(message.id)
        group = getattr(message, "grouped_id", None)
        if group is None:
            # The installed SDK may split a long album into native groups
            # and a final single message. Do not invent a group for it.
            if index != len(messages) - 1 or not groups:
                raise TelyxError("unconfirmed_album_result")
        elif type(group) is not int or group == 0:
            raise TelyxError("unconfirmed_album_result")
        if groups and groups[-1]["grouped_id"] == group:
            groups[-1]["message_ids"].append(message.id)
        else:
            if group in seen_groups:
                raise TelyxError("unconfirmed_album_result")
            seen_groups.add(group)
            groups.append({"grouped_id": group, "message_ids": [message.id]})
    if not groups or any(len(group["message_ids"]) < 2 for group in groups[:-1]):
        raise TelyxError("unconfirmed_album_result")
    if len(groups) == 1 and len(groups[0]["message_ids"]) < 2:
        raise TelyxError("unconfirmed_album_result")
    return groups


def serialize_message(message, network, user_id, chat_id):
    buttons = []
    for r, row in enumerate(button_rows(message)):
        items = []
        for c, btn in enumerate(row):
            item = {"row": r, "column": c, "text": getattr(btn, "text", ""),
                    "kind": type(btn.type).__name__}
            if isinstance(btn.type, types.InlineButtonTypeCallback):
                item["callback_key"] = callback_key(network, user_id, chat_id, message.id, r, c, btn)
                item["requires_password"] = bool(btn.type.requires_password)
            else:
                item["button_key"] = button_key(network, user_id, chat_id, message.id, r, c, btn)
            item.update(button_metadata(btn))
            items.append(item)
        buttons.append(items)
    result = {
        "message_id": message.id, "outgoing": bool(message.out),
        "text": message.raw_text or "", "reply_to": message.reply_to_msg_id,
        "date": message.date.isoformat() if message.date else None,
        "edit_date": message.edit_date.isoformat() if message.edit_date else None,
        "buttons": buttons, "has_media": bool(message.media),
    }
    if chat_id < 0:
        result["sender_id"] = message.sender_id
        result["peer_namespace"] = peer_namespace(chat_id)
        if getattr(message,"post",False):
            result["post"] = True
    summary = _media_metadata(message.media)
    if summary is not None:
        result["media"] = summary
    entities = projected_entities(getattr(message, "entities", None), result["text"])
    if entities:
        result["entities"] = entities
        result["entity_offsets"] = "telegram_utf16"
    reply = reply_context(message, chat_id)
    if reply is not None:
        result["reply_context"] = reply
    keyboard = keyboard_metadata(message.reply_markup)
    if keyboard is not None:
        result["keyboard"] = keyboard
    grouped_id = getattr(message, "grouped_id", None)
    if type(grouped_id) is int:
        result["grouped_id"] = grouped_id
    # Project once over the complete message. Offsets are for original
    # Telegram text, not for the replacement characters of a redaction.
    projected = redact_json(redact_projected_links(result))
    if entities and projected["text"] != result["text"]:
        projected["entity_offsets"] = "original_telegram_utf16_text_redacted"
    return projected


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
             "provider_error": type(exc).__name__, **exception_details(exc)}
    if isinstance(exc, errors.RPCError):
        request = getattr(exc, "request", None)
        if request is not None:
            error["provider_request"] = type(request).__name__
    if isinstance(getattr(exc, "code", None), int):
        error["provider_code"] = exc.code
    if isinstance(getattr(exc, "seconds", None), int):
        error["retry_after"] = exc.seconds
    return error


class MediaDigest:
    """Native download stream for byte-count/hash assertions without buffering."""
    def __init__(self, stream=None):
        self.sha256 = hashlib.sha256()
        self.size = 0
        self.stream = stream

    def write(self, chunk):
        if self.stream is not None:
            if self.stream.write(chunk) != len(chunk):
                raise TelyxError("artifact_write_incomplete")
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
                    # Retain safe native diagnostics, never the exception or
                    # its arguments, even when the original caller cancelled.
                    return {k: v for k, v in provider_error(exc).items() if k != "kind"}
            task = self._retirement_task = asyncio.create_task(disconnect())
        # Cancellation of a caller must not abandon a running disconnect
        # or allow the next caller to open a competing session owner.
        error = await asyncio.shield(task)
        if error is not None:
            raise TelyxError("session_close_failed", stage="native_disconnect", **error)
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
            client = native_client(self.account.network, str(self.account.session), self.account.api.api_id,
                                   self.account.api.api_hash, request_retries=0,
                                   flood_sleep_threshold=0, raise_last_call_error=True)
        self.client = None
        self.targets = {}
        try:
            try:
                await client.connect()
                await verify_network(client, self.account.network)
            except TelyxError as exc:
                if exc.details["kind"] == "network_mismatch":
                    self.invalidate("user")
                raise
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
        details = exception_details(exc)
        error_kind = exc.details["kind"] if isinstance(exc, TelyxError) else "observation_failed"
        self.observation_failures[alias] = {
            "count": (previous["count"] if previous else 0) + 1,
            "event_kind": kind, "at": now(), "error_kind": error_kind, **details,
        }
        failure_log("observation_failed", {"kind": error_kind, "stage": kind, **details},
                    correlation=encode([self.account.network, self.user_id, alias]))

    async def _observe(self, kind, event):
        for alias, bot in self.targets.items():
            if event.chat_id == peer_id(bot):
                try:
                    payload = serialize_message(event.message, self.account.network, self.user_id, peer_id(bot))
                    self.observe(alias, {"kind": kind, **payload})
                except Exception as exc:
                    # A failed local observation is not proof of a missing
                    # remote event. Keep safe, process-local failure evidence.
                    self._observation_failed(alias, kind, exc)

    async def _observe_deleted(self, event):
        if self.user_id is None:
            return
        update = event.original_update
        if isinstance(update,types.UpdateDeleteChannelMessages):
            marked = peer_id(types.PeerChannel(update.channel_id))
            if event.chat_id != marked:
                return
            for alias, entity in self.targets.items():
                if peer_id(entity) == marked:
                    try:
                        for mid in dict.fromkeys(event.deleted_ids):
                            if type(mid) is int and mid > 0:
                                self.observe(alias,{"kind":"delete","message_id":mid,
                                                    "correlation_basis":"provider_channel_peer"})
                    except Exception as exc:
                        self._observation_failed(alias,"delete_batch",exc)
            return
        # Private/basic-group deletion updates have no peer. Use only prior
        # verified message associations in that native namespace.
        if not isinstance(update,types.UpdateDeleteMessages) or event.chat_id is not None:
            return
        targets = {alias:peer_id(entity) for alias,entity in self.targets.items()
                   if peer_namespace(peer_id(entity)) != "channel"}
        try:
            self.deleted(self.user_id, targets, event.deleted_ids)
        except Exception as exc:
            for alias in targets:
                self._observation_failed(alias, "delete_batch", exc)

    async def resolve(self, target):
        async with self._lock:
            await self._connect_locked()
            if target in self.targets:
                return self.client, self.targets[target]
            config = self.account.targets[target]
            if config.provision_id and not config.bot_id:
                raise TelyxError("target_provisioning_pending")
            if config.kind == "bot":
                entity = await self.client.get_entity(config.username)
                if not isinstance(entity, types.User) or not entity.bot:
                    self.invalidate(("target", target))
                    raise TelyxError("bot_identity_required")
                if (entity.username or "").casefold() != config.username.lstrip("@").casefold():
                    self.invalidate(("target", target))
                    raise TelyxError("bot_username_mismatch")
            else:
                entity = await self.client.get_entity(config.username or config.peer_id)
                if not matches_context(config,entity):
                    self.invalidate(("target", target))
                    raise TelyxError("peer_identity_mismatch")
            self.bind(("target", target), peer_id(entity))
            self.targets[target] = entity
            # Catch-up is best effort; history remains authoritative for reconciliation.
            await self.client.catch_up()
            return self.client, entity

    async def account_identity(self):
        await self.connect()
        return {"user_id": self.user_id}

    async def identity(self, target):
        _, bot = await self.resolve(target)
        return {"user_id": self.user_id, **peer_fields(peer_id(bot))}

    async def iter_peer_identities(self, *, limit=None, folder=None):
        # Internal native iterator, not a machine or terminal grant.
        await self.connect()
        client, actor = self.client, self.user_id
        async for identity in iter_dialog_identities(client, actor, limit=limit, folder=folder):
            if self.client is not client or self.user_id != actor:
                raise TelyxError("account_identity_changed")
            yield identity

    async def read_registered_membership(self, target):
        # Internal readback, not a public action. Use the same verified
        # session owner and registered peer binding as existing workflows.
        client, entity = await self.resolve(target)
        actor = self.user_id
        result = await read_membership(client, entity, actor)
        if self.client is not client or self.user_id != actor or self.targets.get(target) is not entity:
            raise TelyxError("membership_context_changed")
        return result

    async def inspect_invite(self, invite_hash):
        # Internal readback. Future public callers must establish their
        # own scoped authority before passing a private invite reference.
        await self.connect()
        client, actor = self.client, self.user_id
        result = await read_invite(client, invite_hash, actor)
        if self.client is not client or self.user_id != actor:
            raise TelyxError("account_identity_changed")
        return result

    async def history(self, target, limit, before_id):
        client, bot = await self.resolve(target)
        messages = await client.get_messages(bot, limit=limit, offset_id=before_id or 0)
        actual = [m for m in messages if isinstance(m, types.Message)]
        if any(m.chat_id != peer_id(bot) or m.id <= 0 for m in actual):
            raise TelyxError("history_message_mismatch")
        return [serialize_message(m, self.account.network, self.user_id, peer_id(bot))
                for m in actual]

    async def scoped_message(self, client, bot, message_id, error_kind, *, outgoing=None, recorded_send=False):
        chat_id = peer_id(bot)
        message = await client.get_messages(bot, ids=message_id)
        if (not isinstance(message, types.Message) or message.id != message_id
                or message.chat_id != chat_id):
            raise TelyxError(error_kind)
        if outgoing is True and not owned_outgoing(message,self.user_id,chat_id,recorded_send):
            raise TelyxError(error_kind)
        if outgoing is False and (message.out or chat_id > 0 and message.sender_id != chat_id):
            raise TelyxError(error_kind)
        return message

    async def download_media(self, target, message_id, include_content, *, artifact_stream=None):
        client, bot = await self.resolve(target)
        message = await self.scoped_message(client, bot, message_id, "media_message_unavailable")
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
        sink = bytes if include_content else MediaDigest(artifact_stream)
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
        chat_id = peer_id(bot)
        if action in ("send", "edit_message"):
            options = {"parse_mode": None}
            if req.entities is not None:
                options["formatting_entities"] = native_entities(req.entities)
            if action == "send":
                if req.reply_to is not None:
                    await self.scoped_message(client, bot, req.reply_to, "reply_message_mismatch")
                    options["reply_to"] = req.reply_to
            else:
                await self.scoped_message(client, bot, req.message_id, "outgoing_message_mismatch", outgoing=True,
                                          recorded_send=req._recorded_send)
            async def invoke():
                if action == "send":
                    message = await client.send_message(bot, req.text, **options)
                    error_kind = "unconfirmed_send_result"
                else:
                    message = await client.edit_message(bot, req.message_id, req.text, **options)
                    error_kind = "unconfirmed_edit_result"
                if (not isinstance(message, types.Message) or message.chat_id != chat_id
                        or message.id <= 0 or not sent_by_actor(message,self.user_id,chat_id)
                        or (action == "edit_message" and message.id != req.message_id)):
                    raise TelyxError(error_kind)
                verify_text(message, req, error_kind=error_kind)
                if action == "send" and req.reply_to is not None:
                    context = reply_context(message, chat_id)
                    if (message.reply_to_msg_id != req.reply_to or context is None or not context["same_chat"]):
                        raise TelyxError("unconfirmed_reply_result")
                return serialize_message(message, self.account.network, self.user_id, chat_id)
            return invoke
        if action == "delete_message":
            if peer_namespace(chat_id) == "channel" and not req.revoke:
                # Telethon/Telegram always revoke channel/megagroup deletes.
                # Never silently widen an explicit local-only request.
                raise TelyxError("provider_requires_revoke")
            # Native non-channel deletion is ID-based and not made scoped
            # by the peer argument alone. Verify the exact outgoing message
            # in the selected chat before allowing that provider request.
            await self.scoped_message(client, bot, req.message_id, "outgoing_message_mismatch", outgoing=True,
                                          recorded_send=req._recorded_send)
            async def invoke():
                affected = await client.delete_messages(bot, [req.message_id], revoke=req.revoke)
                if not (isinstance(affected, (list, tuple)) and len(affected) == 1
                        and isinstance(affected[0], types.messages.AffectedMessages)):
                    raise TelyxError("unconfirmed_delete_result")
                try:
                    remaining = await client.get_messages(bot, ids=req.message_id)
                except Exception as exc:
                    # A failed read after a possibly successful mutation
                    # cannot mean the delete was rejected.
                    raise TelyxError("delete_verification_unavailable", error_type=type(exc).__name__) from None
                if remaining is not None:
                    raise TelyxError("unconfirmed_delete_result")
                return {"message_id": req.message_id, "revoke": req.revoke, "absence_confirmed": True}
            return invoke
        if action == "send_payload":
            options = {"parse_mode": None}
            if req.reply_to is not None:
                await self.scoped_message(client, bot, req.reply_to, "reply_message_mismatch")
                options["reply_to"] = req.reply_to
            if req.button is not None:
                source = await self.scoped_message(client, bot, req.button.message_id,
                                                  "callback_message_mismatch", outgoing=False)
                rows = button_rows(source)
                row, column = req.button.row, req.button.column
                if row >= len(rows) or column >= len(rows[row]):
                    raise TelyxError("button_not_found")
                button = rows[row][column]
                expected = button_key(self.account.network, self.user_id, chat_id,
                                      source.id, row, column, button)
                if expected != req.button.button_key:
                    raise TelyxError("button_identity_changed")
                kind = (types.ButtonTypeRequestPhone if req.payload.kind == "contact"
                        else types.ButtonTypeRequestGeoLocation)
                if not isinstance(source.reply_markup, types.ReplyKeyboardMarkup) or not isinstance(button.type, kind):
                    raise TelyxError("native_payload_button_mismatch")
            media = native_media(req.payload)

            async def invoke_payload():
                message = await client.send_file(bot, media, **options)
                if (not isinstance(message, types.Message) or message.chat_id != chat_id
                        or message.id <= 0 or not sent_by_actor(message,self.user_id,chat_id)
                        or (message.raw_text or "") != ""):
                    raise TelyxError("unconfirmed_native_payload")
                verification = verify_payload(message.media, req.payload)
                if req.reply_to is not None:
                    context = reply_context(message, chat_id)
                    if message.reply_to_msg_id != req.reply_to or context is None or not context["same_chat"]:
                        raise TelyxError("unconfirmed_reply_result")
                result = serialize_message(message, self.account.network, self.user_id, chat_id)
                if req.button is not None:
                    result["button_message_id"] = req.button.message_id
                return {**result, **verification}
            return invoke_payload
        if action in ("send_media", "send_album"):
            items = [req] if action == "send_media" else req.files
            options = {"force_document": req.force_document, "parse_mode": None}
            if req.reply_to is not None:
                await self.scoped_message(client, bot, req.reply_to, "reply_message_mismatch")
                options["reply_to"] = req.reply_to
            if req.supports_streaming is not None:
                options["supports_streaming"] = req.supports_streaming
            if action == "send_media":
                for name in ("voice_note", "video_note", "mime_type"):
                    value = getattr(req, name)
                    if value is not None and value is not False:
                        options[name] = value
                if req.video_note:
                    # An explicit round-video request must not let Telegram
                    # turn a silent video into an animated document.
                    # inputMediaUploadedDocument.nosound_video preserves video.
                    options["nosound_video"] = True
                options["caption"] = req.caption
                if req.entities is not None:
                    options["formatting_entities"] = native_entities(req.entities)
            else:
                options["caption"] = [item.caption for item in items]
                if any(item.entities is not None for item in items):
                    options["formatting_entities"] = [native_entities(item.entities) or [] for item in items]
            async def invoke():
                # Only supplied content streams; names are provider filenames,
                # never interpreted as a filesystem source or URL.
                async with AsyncExitStack() as stack:
                    streams = []
                    for item in items:
                        streams.append(await stack.enter_async_context(item.open_content()))
                    if action == "send_media":
                        message = await client.send_file(bot, streams[0], **options)
                        verified_media_message(message, req, req, self.user_id, chat_id,
                                               "unconfirmed_media_send_result")
                        return serialize_message(message, self.account.network, self.user_id, chat_id)
                    messages = await client.send_file(bot, streams, **options)
                if not isinstance(messages, (list, tuple)) or len(messages) != len(items):
                    raise TelyxError("unconfirmed_album_result")
                for message, item in zip(messages, items):
                    verified_media_message(message, item, req, self.user_id, chat_id, "unconfirmed_album_result")
                return {"messages": [serialize_message(message, self.account.network, self.user_id, chat_id)
                                     for message in messages],
                        "groups": media_groups(messages)}
            return invoke
        if action != "click":
            raise TelyxError("unknown_message_action")
        message = await self.scoped_message(client, bot, req.message_id, "callback_message_mismatch", outgoing=False)
        rows = button_rows(message)
        if req.row >= len(rows) or req.column >= len(rows[req.row]):
            raise TelyxError("button_not_found")
        button = rows[req.row][req.column]
        if req.button_key is not None:
            expected = button_key(self.account.network, self.user_id, chat_id,
                                  message.id, req.row, req.column, button)
            if expected != req.button_key:
                raise TelyxError("button_identity_changed")
            if not (isinstance(message.reply_markup, types.ReplyKeyboardMarkup)
                    and isinstance(button.type, types.ButtonTypeDefault)):
                raise TelyxError("button_action_not_supported", button_kind=type(button.type).__name__)
            async def invoke_reply_button():
                sent = await client.send_message(bot, button.text, parse_mode=None)
                if (not isinstance(sent, types.Message) or sent.chat_id != chat_id
                        or sent.id <= 0 or not sent_by_actor(sent,self.user_id,chat_id)
                        or sent.raw_text != button.text):
                    raise TelyxError("unconfirmed_reply_button_result")
                return {**serialize_message(sent, self.account.network, self.user_id, chat_id),
                        "button_action": "reply_text", "button_message_id": message.id}
            return invoke_reply_button
        if not isinstance(button.type, types.InlineButtonTypeCallback):
            raise TelyxError("callback_button_required")
        expected_key = callback_key(self.account.network, self.user_id, chat_id,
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
