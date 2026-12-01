"""Telethon adapter for already-enrolled accounts; no sign-in or token export."""
from __future__ import annotations

import asyncio
import hashlib
from functools import partial

from telethon import TelegramClient, events, errors, functions, types

from .config import TelyxError
from .bot_api import redact
from .store import encode


def callback_key(network, user_id, chat_id, message_id, row, column, button):
    payload = [network, user_id, chat_id, message_id, row, column,
               button.text, button.type.data.hex(), bool(button.type.requires_password)]
    return "v2:" + hashlib.sha256(encode(payload).encode()).hexdigest()


def button_rows(message):
    markup = message.reply_markup
    return [list(row.buttons) for row in getattr(markup, "rows", [])]


def serialize_message(message, network, user_id, chat_id):
    buttons = []
    for r, row in enumerate(button_rows(message)):
        items = []
        for c, btn in enumerate(row):
            item = {"row": r, "column": c, "text": redact(getattr(btn, "text", "")),
                    "kind": type(btn.type).__name__}
            if isinstance(btn.type, types.InlineButtonTypeCallback):
                item["callback_key"] = callback_key(network, user_id, chat_id, message.id, r, c, btn)
            items.append(item)
        buttons.append(items)
    return {
        "message_id": message.id, "outgoing": bool(message.out),
        "text": redact(message.raw_text or ""), "reply_to": message.reply_to_msg_id,
        "date": message.date.isoformat() if message.date else None,
        "edit_date": message.edit_date.isoformat() if message.edit_date else None,
        "buttons": buttons, "has_media": bool(message.media),
    }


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


class TelegramAccount:
    def __init__(self, account, bind, observe):
        self.account = account
        self.bind = bind
        self.observe = observe
        self.client = None
        self.user_id = None
        self.targets = {}
        self._lock = asyncio.Lock()

    async def connect(self):
        async with self._lock:
            if self.client is not None and self.client.is_connected():
                return
            # This is an existing authorized session, not enrollment.
            # Do not repeat a non-idempotent application RPC on ambiguous server errors.
            client = self.client
            if client is None:
                client = TelegramClient(str(self.account.session), self.account.api.api_id,
                                        self.account.api.api_hash, request_retries=0,
                                        flood_sleep_threshold=0, raise_last_call_error=True)
            try:
                await client.connect()
                config = await client(functions.help.GetConfigRequest())
                if bool(config.test_mode) != (self.account.network == "test"):
                    raise TelyxError("network_mismatch")
                me = await client.get_me()
                if me is None or me.bot:
                    raise TelyxError("authorized_user_required")
                self.bind("user", me.id)
                if self.client is None:
                    client.add_event_handler(partial(self._observe, "message"), events.NewMessage())
                    client.add_event_handler(partial(self._observe, "edit"), events.MessageEdited())
                self.targets = {}
                self.user_id = me.id
                self.client = client
            except BaseException:
                self.client = None
                await client.disconnect()
                raise

    async def _observe(self, kind, event):
        for alias, bot in self.targets.items():
            if event.chat_id == bot.id:
                payload = serialize_message(event.message, self.account.network, self.user_id, bot.id)
                self.observe(alias, {"kind": kind, **payload})

    async def resolve(self, target):
        await self.connect()
        async with self._lock:
            if target in self.targets:
                return self.client, self.targets[target]
            config = self.account.targets[target]
            entity = await self.client.get_entity(config.username)
            if not isinstance(entity, types.User) or not entity.bot:
                raise TelyxError("bot_identity_required")
            if (entity.username or "").casefold() != config.username.lstrip("@").casefold():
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
        return [serialize_message(m, self.account.network, self.user_id, bot.id)
                for m in messages if isinstance(m, types.Message)]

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
        if self.client is not None:
            await self.client.disconnect()
            self.client = None
