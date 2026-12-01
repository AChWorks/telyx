"""Dedicated bot lifecycle through the existing user owner and native Bot API.

BotFather is a conversational provider, not a transactional API. Every
outbound step is journaled first; unknown outcomes are never auto-replayed.
"""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

from telethon import functions, types

from .bot_api import BotAPI, TOKEN_PATTERN, read_token, redact, stage_token, sync_directory
from .config import TelyxError, private_stat
from .store import binding_scope, digest
from .telegram import button_rows


SETTINGS = {
    "name": "Name",
    "description": "Description",
    "short_description": "ShortDescription",
    "commands": "Commands",
}


def username_key(value):
    return value.lstrip("@").casefold()


def contains_username(text, username):
    return re.search(r"(?<![A-Za-z0-9_])@?" + re.escape(username) +
                     r"(?![A-Za-z0-9_])", text, re.IGNORECASE) is not None


def sanitize(value):
    if isinstance(value, dict):
        return {key: sanitize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    return redact(value)


def lifecycle_intent(method, req, target):
    intent = {"action": method, "username": username_key(target.username)}
    if method == "bot_create":
        intent["name_sha256"] = digest(req.name)
    if method == "bot_configure":
        intent.update(setting=req.setting, language_code=redact(req.language_code),
                      value_sha256=digest(req.model_dump()["value"]))
    return intent


def token_stage_path(path, operation_id):
    return path.parent / (".telyx-token-" + digest([str(path), operation_id]))


def absent(path):
    return not path.exists() and not path.is_symlink()


class BotFather:
    def __init__(self, client, entity, conversation, progress):
        self.client, self.entity, self.conversation = client, entity, conversation
        self.progress = progress

    def validate_response(self, message, after):
        if (message.chat_id != self.entity.id or message.sender_id != self.entity.id
                or message.out or message.id <= after.id or not isinstance(message.raw_text, str)):
            raise TelyxError("unexpected_botfather_response")
        return message

    async def exchange(self, stage, text):
        self.progress(stage)
        sent = await self.conversation.send_message(text, parse_mode=None)
        if (sent.chat_id != self.entity.id or not sent.out or sent.raw_text != text):
            raise TelyxError("unconfirmed_botfather_send")
        response = await self.conversation.get_response(sent)
        return self.validate_response(response, sent)

    async def select(self, action, username):
        prompt = await self.exchange(action + "_command_intent", "/" + action)
        text = prompt.raw_text.casefold()
        options = [username_key(button.text) for row in button_rows(prompt) for button in row]
        if ("bot" not in text or not any(word in text for word in ("choose", "select", action))
                or (options and username_key(username) not in options)):
            raise TelyxError("unexpected_botfather_selection")
        return await self.exchange(action + "_target_intent", "@" + username)

    async def create(self, username, name):
        prompt = await self.exchange("create_command_intent", "/newbot")
        text = prompt.raw_text.casefold()
        if "name" not in text or "bot" not in text or "username" in text:
            raise TelyxError("unexpected_botfather_name_prompt")
        prompt = await self.exchange("create_name_intent", name)
        text = prompt.raw_text.casefold()
        if "username" not in text or "bot" not in text:
            raise TelyxError("unexpected_botfather_username_prompt")
        result = await self.exchange("create_username_intent", username)
        tokens = TOKEN_PATTERN.findall(result.raw_text)
        if len(tokens) != 1 or not contains_username(result.raw_text, username):
            raise TelyxError("bot_creation_unconfirmed")
        return tokens[0]

    async def rotate(self, username, old):
        help_message = await self.exchange("revoke_help_intent", "/help")
        if "/revoke" not in help_message.raw_text:
            raise TelyxError("botfather_revoke_unavailable")
        result = await self.select("revoke", username)
        tokens = TOKEN_PATTERN.findall(result.raw_text)
        if len(tokens) != 1 or tokens[0] == old:
            raise TelyxError("bot_rotation_unconfirmed")
        return tokens[0]

    async def delete(self, username):
        confirm = await self.select("deletebot", username)
        text = confirm.raw_text
        phrase = "Yes, I am totally sure."
        if not contains_username(text, username) or "delete" not in text.casefold():
            raise TelyxError("bot_delete_target_unconfirmed")
        buttons = [button for row in button_rows(confirm) for button in row if button.text == phrase]
        if len(buttons) > 1:
            raise TelyxError("ambiguous_bot_delete_confirmation")
        if buttons and isinstance(buttons[0].type, types.InlineButtonTypeCallback):
            if buttons[0].type.requires_password:
                raise TelyxError("unsupported_bot_delete_confirmation")
            self.progress("delete_confirmation_intent")
            await self.client(functions.messages.GetBotCallbackAnswerRequest(
                peer=await self.client.get_input_entity(self.entity), msg_id=confirm.id,
                data=buttons[0].type.data))
            result = self.validate_response(await self.conversation.get_response(confirm), confirm)
        elif ((buttons and isinstance(buttons[0].type, types.ButtonTypeDefault))
              or (not buttons and phrase.casefold() in text.casefold())):
            result = await self.exchange("delete_confirmation_intent", phrase)
        else:
            raise TelyxError("unsupported_bot_delete_confirmation")
        if not any(word in result.raw_text.casefold() for word in ("deleted", "success", "done")):
            raise TelyxError("bot_deletion_unconfirmed")


class ConfigurationRejected(TelyxError):
    """Definitive rejection of the single configuration setter."""


class Lifecycle:
    def __init__(self, core, api=BotAPI):
        self.core = core
        self.api = api
        # BotFather state is per actual user, not per configured alias.
        # A bot token/settings can also be shared across aliases.
        self.account_locks = {}
        self.bot_locks = {}

    def target(self, req):
        return self.core.accounts[req.account].targets[req.target]

    def token_path(self, req):
        target = self.target(req)
        if target.token_file is None:
            raise TelyxError("private_token_file_required")
        path = Path(target.token_file)
        private_stat(path.parent, directory=True)
        return path

    def client(self, token, req):
        return self.api(token, req.network, req.timeout_seconds)

    async def verified_bot(self, api, target, expected_id=None):
        bot = await api.call("getMe")
        if (not isinstance(bot, dict) or bot.get("is_bot") is not True
                or type(bot.get("id")) is not int or bot["id"] <= 0
                or not isinstance(bot.get("username"), str)
                or username_key(bot["username"]) != username_key(target.username)
                or (expected_id is not None and bot["id"] != expected_id)
                or (target.bot_id is not None and bot["id"] != target.bot_id)):
            raise TelyxError("bot_token_identity_mismatch")
        return {"bot_id": bot["id"], "username": bot["username"]}

    async def existing(self, req, session):
        identity = await session.identity(req.target)
        token = read_token(self.token_path(req))
        api = self.client(token, req)
        bot = await self.verified_bot(api, self.target(req), identity["bot_id"])
        return token, api, bot

    def account_lock(self, req, session):
        return self.account_locks.setdefault((req.network, session.user_id), asyncio.Lock())

    def locks(self, req, session):
        return (
            self.account_lock(req, session),
            self.bot_locks.setdefault((req.network, username_key(self.target(req).username)), asyncio.Lock()),
        )

    @staticmethod
    def setting_params(req):
        return {} if req.language_code is None else {"language_code": req.language_code}

    async def read_setting(self, api, setting, params):
        result = await api.call("getMy" + SETTINGS[setting], **params)
        if setting == "commands":
            if (not isinstance(result, list) or any(not isinstance(item, dict)
                    or not isinstance(item.get("command"), str)
                    or not isinstance(item.get("description"), str) for item in result)):
                raise TelyxError("unconfirmed_bot_setting")
            return [{"command": item["command"], "description": item["description"]} for item in result]
        if not isinstance(result, dict) or not isinstance(result.get(setting), str):
            raise TelyxError("unconfirmed_bot_setting")
        return result[setting]

    async def inspect(self, req, session):
        await session.connect()
        account_lock, bot_lock = self.locks(req, session)
        async with account_lock, bot_lock:
            self.core.check_session_file(req.account)
            _, api, bot = await self.existing(req, session)
            settings = {key: await self.read_setting(api, key, self.setting_params(req))
                        for key in SETTINGS}
            return sanitize({**bot, "settings": settings, "language_code": req.language_code})

    def check_create(self, req, target, path):
        # A creation intent targets a preconfigured username, never an
        # arbitrary command or a previously bound, potentially different bot.
        username = target.username.lstrip("@")
        if (username_key(req.username) != username_key(username)
                or not re.fullmatch(r"[A-Za-z0-9_]+", username)):
            raise TelyxError("bot_creation_target_mismatch")
        if req.name.lstrip().startswith("/"):
            raise TelyxError("bot_name_not_plain_text")
        binding = self.core.journal.binding(binding_scope(req.network, req.account, ("target", req.target)))
        if binding is not None or target.bot_id is not None:
            raise TelyxError("bot_identity_already_bound")
        if not absent(path):
            raise TelyxError("private_token_already_exists")

    async def prepare(self, method, req, session):
        target = self.target(req)
        path = self.token_path(req)
        stage = token_stage_path(path, req.operation_id)
        await session.connect()
        if method == "bot_create":
            self.check_create(req, target, path)
        else:
            await self.existing(req, session)
        if method in ("bot_create", "bot_rotate") and not absent(stage):
            raise TelyxError("staged_token_requires_reconciliation")

        def progress(value):
            self.core.journal.progress(req.operation_id, value)

        async def invoke():
            account_lock, bot_lock = self.locks(req, session)
            async with account_lock, bot_lock:
                self.core.guard_evidence(req)
                await session.connect()
                if method == "bot_create":
                    self.check_create(req, target, path)
                    old, api, bot = None, None, None
                else:
                    old, api, bot = await self.existing(req, session)
                if method == "bot_configure":
                    return await self.configure(req, api, bot, progress)
                if method in ("bot_create", "bot_rotate") and not absent(stage):
                    raise TelyxError("staged_token_requires_reconciliation")
                client = session.client
                bf = await client.get_entity("BotFather")
                if (not isinstance(bf, types.User) or not bf.bot or not bf.verified
                        or username_key(bf.username or "") != "botfather"):
                    raise TelyxError("unexpected_botfather_identity")
                username = target.username.lstrip("@")
                async with client.conversation(bf, timeout=req.timeout_seconds, exclusive=True) as conv:
                    father = BotFather(client, bf, conv, progress)
                    if method == "bot_delete":
                        await father.delete(username)
                        await self.rejected_token(api, (401, 404))
                        progress("deletion_verified")
                        # Preserve historical bindings, but do not keep serving
                        # the deleted entity as a currently resolved target.
                        for alias, other in self.core.sessions.items():
                            if self.core.accounts[alias].network == req.network:
                                for key, entity in list(other.targets.items()):
                                    if entity.id == bot["bot_id"]:
                                        other.targets.pop(key, None)
                        if read_token(path) != old:
                            raise TelyxError("private_token_changed")
                        path.unlink()
                        sync_directory(path.parent)
                        return {**bot, "deleted": True}
                    token = (await father.create(username, req.name) if method == "bot_create"
                             else await father.rotate(username, old))
                    # Persist privately before any subsequent remote verification.
                    stage_token(stage, token)
                    progress("replacement_token_staged" if old else "created_token_staged")
                fresh = await self.verified_bot(self.client(token, req), target,
                                                bot["bot_id"] if bot else None)
                if old is not None:
                    await self.rejected_token(api, (401,))
                    progress("rotation_verified")
                    if read_token(path) != old:
                        raise TelyxError("private_token_changed")
                    os.replace(stage, path)
                else:
                    # Do not overwrite even if an unrelated file appeared
                    # after the initial absence check.
                    progress("creation_verified")
                    session.bind(("target", req.target), fresh["bot_id"])
                    os.link(stage, path, follow_symlinks=False)
                    stage.unlink()
                sync_directory(path.parent)
                return {**fresh, "token_retained": True}
        return invoke

    async def configure(self, req, api, bot, progress):
        params = self.setting_params(req)
        value = req.model_dump()["value"]
        progress("configuration_intent")
        try:
            result = await api.call("setMy" + SETTINGS[req.setting], **params, **{req.setting: value})
        except TelyxError as exc:
            if exc.details["kind"] == "provider_rejected":
                raise ConfigurationRejected("provider_rejected",
                                            **{k: v for k, v in exc.details.items() if k != "kind"}) from None
            raise
        if result is not True:
            raise TelyxError("bot_configuration_unconfirmed")
        progress("configuration_acknowledged")
        try:
            observed = await self.read_setting(api, req.setting, params)
        except Exception:
            raise TelyxError("bot_configuration_readback_unavailable") from None
        if observed != value:
            raise TelyxError("bot_configuration_readback_mismatch")
        return sanitize({**bot, "setting": req.setting, "value": observed,
                         "language_code": req.language_code})

    @staticmethod
    async def rejected_token(api, codes):
        try:
            await api.call("getMe")
        except TelyxError as exc:
            if exc.details.get("kind") == "provider_rejected" and exc.details.get("provider_code") in codes:
                return
        raise TelyxError("old_token_rejection_unconfirmed")
