# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Dedicated bot lifecycle through the existing user owner and native Bot API.

BotFather is a conversational provider, not a transactional API. Every
outbound step is journaled first; unknown outcomes are never auto-replayed.
"""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

from telethon import functions, types, utils, errors

from .bot_api import (BotAPI, TOKEN_FIELD_PATTERN, TOKEN_PATTERN, read_token,
                      redact, redact_json, stage_token, sync_directory, read_private_text,
                      WEBHOOK_SECRET_PATTERN)
from .config import TelyxError, private_stat
from .artifacts import ArtifactRef, disk_io, hash_stream
from .store import binding_scope, digest
from .telegram import button_rows, provider_error


from .bot_settings import (SETTINGS, LEGACY_SETTINGS, setting_params, setter_params,
                           read_value, public_setting, verify_setting, verify_adaptive_feature_inputs, Features, public_certificate)


CONFIGURATION_SUBMISSION_STAGE = "configuration_intent"


def username_key(value):
    return (value or "").lstrip("@").casefold()


async def resolve_botfather(client, network):
    # The caller has already verified the enrolled user's actual network.
    # Main keeps its established verified-account contract. Telegram's
    # documented Test Network service lacks the production verified badge.
    if network == "test":
        resolved = await client(functions.contacts.ResolveUsernameRequest("BotFather"))
        if not isinstance(resolved.peer, types.PeerUser):
            raise TelyxError("unexpected_botfather_identity")
        matches = [user for user in resolved.users
                   if user.id == resolved.peer.user_id]
        if len(matches) != 1:
            raise TelyxError("unexpected_botfather_identity")
        bf = matches[0]
    else:
        bf = await client.get_entity("BotFather")
    if (not isinstance(bf, types.User) or not bf.bot
            or username_key(bf.username or "") != "botfather"):
        raise TelyxError("unexpected_botfather_identity")
    if network == "test":
        if bf.deleted or bf.scam or bf.fake:
            raise TelyxError("unexpected_botfather_identity")
    elif not bf.verified:
        raise TelyxError("unexpected_botfather_identity")
    return bf


def lifecycle_intent(method, req, target, *, known_tokens=()):
    # Capture the original private *file association*, not its contents.
    # A later registry edit must not relocate or reinterpret a historical effect.
    path = Path(target.token_file)
    credential = {"destination": str(path)}
    if method in ("bot_create", "bot_rotate"):
        credential["staged"] = str(token_stage_path(path, req.operation_id))
    intent = {"action": method, "username": username_key(target.username),
              "credential": credential}
    if method == "bot_create":
        intent["name_sha256"] = digest(req.name)
        if target.provision_id is not None:
            intent["provision_id"] = target.provision_id
    if method == "bot_configure":
        intent.update(setting=req.setting,
                      language_code=redact(req.language_code, known_tokens=known_tokens),
                      value_sha256=digest(req.model_dump()["value"]))
        for field in ("audience", "for_channels"):
            if getattr(req, field) is not None:
                intent[field] = getattr(req, field)
        if req.setting in ("webhook", "profile_photo"):
            # Keep the content reference, not uploaded bytes or raw setting
            # values. Explicit null distinguishes an operation without upload
            # from an older, incomplete artifact association.
            field = "certificate" if req.setting == "webhook" else "artifact"
            source = req.value.get(field)
            intent["artifact"] = (ArtifactRef.model_validate(source).model_dump()
                                  if source is not None else None)
        if req.setting == "webhook" and req.value.get("use_configured_secret"):
            intent["webhook_secret_reference"] = str(target.webhook_secret_file)
    return intent


def token_stage_path(path, operation_id):
    return path.parent / (".telyx-token-" + digest([str(path), operation_id]))


def absent(path):
    return not path.exists() and not path.is_symlink()


def normalized_prompt(text):
    # Normalize display-only whitespace and English quote variants; never
    # treat arbitrary substrings or a prompt for another command as evidence.
    return " ".join(text.replace("‘", "'").replace("’", "'")
                    .replace("“", '"').replace("”", '"').split()).casefold()


NAME_PROMPTS = {
    "alright, a new bot. how are we going to call it? please choose a name for your bot.",
    "please choose a name for your bot.",
}
USERNAME_PROMPT = re.compile(
    r"good\. now let's choose a username for your bot\. it must end in "
    r"""(?:bot|`bot`|'bot'|"bot")\."""
    r"(?: like this, for example: [a-z0-9_]+bot or [a-z0-9_]+bot\.)?"
    # The retained December 2026 prompt includes the provider's optional
    # Premium suffix explanation. Validate its grammar, not an invented
    # allowlist of username suffixes (the provider owns those rules).
    r"(?: with telegram premium, it can also end in '[a-z0-9_]+'"
    r"(?:, '[a-z0-9_]+')* or '[a-z0-9_]+'\.)?"
)
SELECTION_PROMPTS = {
    "revoke": {
        "choose a bot to generate a new token. warning: your old token will stop working.",
        "choose a bot to revoke access token.",
    },
    "deletebot": {"choose a bot to delete."},
}
DELETE_SUCCESS = {"done! the bot is gone. /help", "done! the bot is gone.",
                  "bot deleted", "the bot was deleted."}
CONFIRM_DELETE = "Yes, I am totally sure."


class BotFather:
    def __init__(self, client, entity, conversation, progress, authorize):
        self.client, self.entity, self.conversation = client, entity, conversation
        self.progress = progress
        self.authorize = authorize

    @staticmethod
    def unexpected(kind, message):
        # Only correlation metadata, never provider message text or token.
        return TelyxError(kind, message_id=message.id)

    def validate_response(self, message, after):
        if (message.chat_id != self.entity.id or message.sender_id != self.entity.id
                or message.out or message.id <= after.id or not isinstance(message.raw_text, str)):
            raise self.unexpected("unexpected_botfather_response", message)
        reply_id = message.reply_to_msg_id
        reply_peer = getattr(getattr(message, "reply_to", None), "reply_to_peer_id", None)
        if (reply_id is not None and reply_id != after.id
                or reply_peer is not None and
                (not isinstance(reply_peer, types.PeerUser) or reply_peer.user_id != self.entity.id)):
            raise TelyxError("botfather_reply_mismatch", message_id=message.id,
                             expected_reply_to=after.id, reply_to=reply_id)
        return message

    async def require_current(self, prompt):
        # get_response only selects a later incoming message. A second,
        # read-only check before advancing catches queued/intervening messages
        # and edits/replaced keyboards without guessing or auto-cancelling.
        latest = await self.client.get_messages(self.entity, limit=1)
        if (len(latest) != 1 or latest[0].id != prompt.id
                or latest[0].chat_id != self.entity.id or latest[0].sender_id != self.entity.id
                or latest[0].out or latest[0].raw_text != prompt.raw_text
                or latest[0].reply_markup != prompt.reply_markup):
            raise TelyxError("botfather_dialogue_changed", message_id=prompt.id,
                             latest_message_id=latest[0].id if latest else None)

    async def exchange(self, stage, text, *, prompt=None):
        if prompt is not None:
            await self.require_current(prompt)
        self.authorize()
        self.progress(stage)
        sent = await self.conversation.send_message(text, parse_mode=None)
        if (sent.chat_id != self.entity.id or not sent.out or sent.raw_text != text
                or prompt is not None and sent.id <= prompt.id):
            raise self.unexpected("unconfirmed_botfather_send", sent)
        response = await self.conversation.get_response(sent)
        return self.validate_response(response, sent)

    async def select(self, action, username, *, previous=None):
        prompt = await self.exchange(action + "_command_intent", "/" + action, prompt=previous)
        if normalized_prompt(prompt.raw_text) not in SELECTION_PROMPTS[action]:
            raise self.unexpected("unexpected_botfather_selection", prompt)
        options = [username_key(button.text) for row in button_rows(prompt) for button in row]
        if options and options.count(username_key(username)) != 1:
            raise self.unexpected("botfather_target_selection_unconfirmed", prompt)
        return await self.exchange(action + "_target_intent", "@" + username, prompt=prompt)

    async def create(self, username, name):
        prompt = await self.exchange("create_command_intent", "/newbot")
        if normalized_prompt(prompt.raw_text) not in NAME_PROMPTS:
            raise self.unexpected("unexpected_botfather_name_prompt", prompt)
        prompt = await self.exchange("create_name_intent", name, prompt=prompt)
        if not USERNAME_PROMPT.fullmatch(normalized_prompt(prompt.raw_text)):
            raise self.unexpected("unexpected_botfather_username_prompt", prompt)
        result = await self.exchange("create_username_intent", username, prompt=prompt)
        text = normalized_prompt(result.raw_text)
        expected = "done! congratulations on your new bot. you will find it at "
        link = r"(?:https://)?(?:t\.me|telegram\.me)/" + re.escape(username_key(username))
        # The actual target is the success message's bot link, not a username
        # mentioned somewhere in explanatory or negative text.
        if not re.match(re.escape(expected) + link + r"(?:\.?(?: |$))", text):
            raise self.unexpected("bot_creation_unconfirmed", result)
        return self.success_token(result, "bot_creation_unconfirmed",
                                  r"(?:^|[.!?]\s+)use this token to access the http api:")

    async def rotate(self, username, old):
        help_message = await self.exchange("revoke_help_intent", "/help")
        # Match an advertised command entry, not a mention in an error.
        if not re.search(r"(?im)^\s*/revoke\s*[-–—]\s*revoke bot access token\s*$",
                         help_message.raw_text):
            raise self.unexpected("botfather_revoke_unavailable", help_message)
        result = await self.select("revoke", username, previous=help_message)
        text = normalized_prompt(result.raw_text)
        if not re.match(r"your token was replaced with a new one\. "
                        r"you can use this token to access (?:the )?http api:", text):
            raise self.unexpected("bot_rotation_unconfirmed", result)
        token = self.success_token(result, "bot_rotation_unconfirmed",
                                   r"^your token was replaced with a new one\.\s+"
                                   r"you can use this token to access (?:the )?http api:")
        if token == old:
            raise self.unexpected("bot_rotation_unconfirmed", result)
        return token

    def success_token(self, message, kind, marker):
        # The explicit field count is independent of the success preamble
        # and token delimiter. A second malformed/contradictory field must
        # not vanish merely because the extraction grammar cannot use it.
        text = message.raw_text
        if len(TOKEN_FIELD_PATTERN.findall(text)) != 1:
            raise self.unexpected(kind, message)
        match = re.search(marker + r"\s*(" + TOKEN_PATTERN.pattern + r")(?=\s|$)",
                          text, re.IGNORECASE | re.MULTILINE)
        if match is None:
            raise self.unexpected(kind, message)
        # Native Bot API confirms the selected credential's target.
        # Ordinary colon-delimited prose is not another credential field.
        return match.group(1)

    async def delete(self, username):
        confirm = await self.select("deletebot", username)
        text = normalized_prompt(confirm.raw_text)
        selected = "ok, you selected @" + username_key(username) + ". "
        # Exact target-bearing forms: a documented text confirmation, or
        # an explicit deletion question with a confirmation keyboard.
        instruction = ("are you sure? send 'yes, i am totally sure.' to confirm "
                       "you really want to delete this bot.")
        if text not in {selected + instruction,
                        selected + "are you sure you want to delete this bot?",
                        "delete @" + username_key(username) + "?"}:
            raise self.unexpected("bot_delete_target_unconfirmed", confirm)
        phrase = CONFIRM_DELETE
        buttons = [button for row in button_rows(confirm) for button in row if button.text == phrase]
        if len(buttons) > 1:
            raise self.unexpected("ambiguous_bot_delete_confirmation", confirm)
        if buttons and isinstance(buttons[0].type, types.InlineButtonTypeCallback):
            if buttons[0].type.requires_password:
                raise self.unexpected("unsupported_bot_delete_confirmation", confirm)
            peer = await self.client.get_input_entity(self.entity)
            await self.require_current(confirm)
            self.authorize()
            self.progress("delete_confirmation_intent")
            answer = await self.client(functions.messages.GetBotCallbackAnswerRequest(
                peer=peer, msg_id=confirm.id, data=buttons[0].type.data))
            if not isinstance(answer, types.messages.BotCallbackAnswer):
                raise self.unexpected("bot_delete_callback_unconfirmed", confirm)
            result = self.validate_response(await self.conversation.get_response(confirm), confirm)
        elif ((buttons and isinstance(buttons[0].type, types.ButtonTypeDefault))
              or (not buttons and text == selected + instruction)):
            result = await self.exchange("delete_confirmation_intent", phrase, prompt=confirm)
        else:
            raise self.unexpected("unsupported_bot_delete_confirmation", confirm)
        if normalized_prompt(result.raw_text) not in DELETE_SUCCESS:
            raise self.unexpected("bot_deletion_unconfirmed", result)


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

    async def verified_bot_info(self, api, target, expected_id=None):
        bot = await api.call("getMe")
        if (not isinstance(bot, dict) or bot.get("is_bot") is not True
                or type(bot.get("id")) is not int or bot["id"] <= 0
                or not isinstance(bot.get("username"), str)
                or username_key(bot["username"]) != username_key(target.username)
                or (expected_id is not None and bot["id"] != expected_id)
                or (target.bot_id is not None and bot["id"] != target.bot_id)):
            raise TelyxError("bot_token_identity_mismatch")
        return bot

    @staticmethod
    def bot_reference(info):
        return {"bot_id": info["id"], "username": info["username"]}

    async def verified_bot(self, api, target, expected_id=None):
        return self.bot_reference(await self.verified_bot_info(api, target, expected_id))

    async def existing_info(self, req, session):
        identity = await session.identity(req.target)
        token = read_token(self.token_path(req))
        api = self.client(token, req)
        info = await self.verified_bot_info(api, self.target(req), identity["bot_id"])
        return token, api, info

    async def existing(self, req, session):
        token, api, info = await self.existing_info(req, session)
        return token, api, self.bot_reference(info)

    def account_lock(self, req, session):
        return self.account_locks.setdefault((req.network, session.user_id), asyncio.Lock())

    def locks(self, req, session):
        return (
            self.account_lock(req, session),
            self.bot_locks.setdefault((req.network, username_key(self.target(req).username)), asyncio.Lock()),
        )

    async def read_setting(self, api, setting, params, *, req, bot):
        if setting == "features":
            result = await self.verified_bot_info(api, self.target(req), bot["bot_id"])
        elif setting == "profile_photo":
            result = await api.call(SETTINGS[setting].getter, user_id=bot["bot_id"], limit=1)
        else:
            result = await api.call(SETTINGS[setting].getter, **params)
        return read_value(setting, result)

    def webhook_secret(self, req):
        if req.setting != "webhook" or not req.value.get("use_configured_secret"):
            return None
        return self.configured_webhook_secret(req)

    def configured_webhook_secret(self,req):
        target = self.target(req)
        if target.webhook_secret_file is None:
            raise TelyxError("private_webhook_secret_required")
        secret = read_private_text(Path(target.webhook_secret_file),
                                   unavailable_kind="private_webhook_secret_unavailable")
        # The native documented character set prevents accidental submission
        # of unrelated credential JSON/session files as a webhook secret.
        if not WEBHOOK_SECRET_PATTERN.fullmatch(secret):
            raise TelyxError("invalid_webhook_secret")
        return secret

    async def inspect(self, req, session):
        await session.connect()
        account_lock, bot_lock = self.locks(req, session)
        authorize = self.core.route_authorizer(req, "bot_inspect")
        async with account_lock, bot_lock:
            authorize()
            token, api, info = await self.existing_info(req, session)
            bot = self.bot_reference(info)
            authorize()
            keys = (req.setting,) if req.setting is not None else LEGACY_SETTINGS
            settings = {}
            for key in keys:
                authorize()
                # The verified getMe is itself the native features snapshot.
                # Never reuse it for a later request or mutation readback.
                observed = (read_value(key, info) if key == "features" else
                            await self.read_setting(api, key, setting_params(req, key, session.user_id),
                                                    req=req, bot=bot))
                settings[key] = public_setting(key, observed)
            authorize()
            result = {**bot, "settings": settings, "language_code": req.language_code}
            if req.setting is not None:
                result["selector"] = setting_params(req, req.setting, session.user_id)
                if req.setting == "features":
                    result["documented_writable_fields"] = sorted(Features.model_fields)
                    result["adaptive_boolean_candidates"] = sorted(
                        key for key, value in settings["features"].items()
                        if type(value) is bool and key not in Features.model_fields)
            return redact_json(result, known_tokens=(token,))

    def unresolved_creation(self, req, username, *, managed):
        session = self.core.sessions[req.account]
        for scope, record in self.core.journal.creation_records(
                req.network, session.user_id, username_key(username)):
            if record["operation_id"] == req.operation_id:
                continue
            if not managed and not record["intent"].get("provision_id") and not record["intent"].get("manager_target"):
                # Keep the existing operator-owned legacy lifecycle contract.
                continue
            if record.get("progress") == "creation_reconciled":
                continue
            # The actual create request is the username submission. A
            # completed pre-username failure is not an uncertain creation.
            if (record["outcome"] == "outcome_unknown" and
                    record.get("progress") in (None, "create_command_intent", "create_name_intent")):
                continue
            return scope, record
        return None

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
        if target.provision_id is not None:
            self.core.registry.assert_current()
        self.check_prior_creation(req, target)

    def check_prior_creation(self, req, target):
        prior = self.unresolved_creation(req, target.username,
                                         managed=target.provision_id is not None)
        if prior is not None:
            raise TelyxError("creation_requires_reconciliation",
                             operation_id=prior[1]["operation_id"])

    async def managed_manager(self, req, session, alias, method, expected_id=None):
        from .models import BotActorRead
        manager = BotActorRead(network=req.network,account=req.account,target=alias,
                               timeout_seconds=req.timeout_seconds)
        self.core.select(manager)
        if self.target(manager).kind!="bot":
            raise TelyxError("bot_target_required")
        if alias == req.target or username_key(self.target(manager).username)==username_key(self.target(req).username):
            raise TelyxError("managed_bot_manager_conflict")
        self.core.authority.check(manager, method)
        self.core.guard_evidence(manager)
        _,api,bot = await self.existing(manager,session)
        if expected_id is not None and bot["bot_id"] != expected_id:
            raise TelyxError("managed_bot_manager_changed")
        entity = await session.client.get_entity(bot["bot_id"])
        if not isinstance(entity,types.User) or not entity.bot or entity.id!=bot["bot_id"]:
            raise TelyxError("managed_bot_manager_unconfirmed")
        self.core.authority.check(manager,method,marked_id=entity.id)
        self.core.guard_evidence(manager)
        return manager,api,entity

    async def managed_child(self, req, session, manager_id, expected_id=None):
        # Native ownership and manager relationship are separate evidence.
        rows = await session.client(functions.bots.GetAdminedBotsRequest())
        matches = [row for row in rows if isinstance(row,types.User) and row.bot
                   and username_key(row.username)==username_key(self.target(req).username)]
        if len(matches)!=1 or (expected_id is not None and matches[0].id!=expected_id):
            raise TelyxError("managed_bot_ownership_unconfirmed")
        child = matches[0]
        full = await session.client(functions.users.GetFullUserRequest(utils.get_input_user(child)))
        if full.full_user.id!=child.id or full.full_user.bot_manager_id!=manager_id:
            raise TelyxError("managed_bot_relationship_unconfirmed")
        return child.id

    async def managed_stage(self,req,session,alias,manager_id,stage,progress,*,expected_id=None,create=False,method="bot_create"):
        manager = req.model_copy(update={"target":alias})
        self.core.select(manager)
        if alias==req.target or username_key(self.target(manager).username)==username_key(self.target(req).username):
            raise TelyxError("managed_bot_manager_conflict")
        if self.target(manager).kind!="bot":
            raise TelyxError("bot_target_required")
        _,manager_lock=self.locks(manager,session)
        async with manager_lock:
            manager,api,entity=await self.managed_manager(req,session,alias,method,manager_id)
            if create:
                if not entity.bot_can_manage_bots:
                    raise TelyxError("managed_bot_manager_permission_missing")
                username=self.target(req).username.lstrip("@")
                if await session.client(functions.bots.CheckUsernameRequest(username)) is not True:
                    raise TelyxError("managed_bot_username_unavailable")
                self.core.authority.check(manager,method,marked_id=manager_id)
                self.core.guard_evidence(manager)
                self.core.authority.check(req,method)
                self.check_create(req,self.target(req),self.token_path(req))
                progress({"stage":"managed_create_intent","manager_bot_id":manager_id})
                try:
                    child=await session.client(functions.bots.CreateBotRequest(
                        name=req.name,username=username,manager_id=utils.get_input_user(entity)))
                except errors.RPCError as exc:
                    if exc.code in (400,403,420) and exc.message in (
                            "BOT_CREATE_LIMIT_EXCEEDED","MANAGER_INVALID","MANAGER_PERMISSION_MISSING",
                            "NAME_INVALID","USERNAME_INVALID","USERNAME_OCCUPIED","USERNAME_SUFFIX_MISSING",
                            "FLOOD_WAIT"):
                        raise ConfigurationRejected("provider_rejected",provider_code=exc.code,
                                                    provider_message=exc.message) from None
                    raise
                if not isinstance(child,types.User) or not child.bot or username_key(child.username)!=username_key(username):
                    raise TelyxError("managed_bot_creation_unconfirmed")
                expected_id=child.id
                progress({"stage":"managed_bot_created","manager_bot_id":manager_id,"bot_id":expected_id})
            child_id=await self.managed_child(req,session,manager_id,expected_id)
            self.core.authority.check(manager,method,marked_id=manager_id)
            self.core.authority.check(req,method,marked_id=child_id)
            self.core.guard_evidence(manager)
            if not absent(stage) or not absent(self.token_path(req)):
                raise TelyxError("private_token_changed")
            token=await api.call("getManagedBotToken",user_id=child_id)
            if not isinstance(token,str) or not TOKEN_PATTERN.fullmatch(token):
                raise TelyxError("unconfirmed_token_format")
            stage_token(stage,token)
            progress({"stage":"managed_token_staged","manager_bot_id":manager_id,"bot_id":child_id})
            return token,child_id

    async def managed_rotation_stage(self,req,session,alias,manager_id,child_id,stage,old,progress,*,replace,method):
        manager=req.model_copy(update={"target":alias})
        self.core.select(manager)
        if alias==req.target or self.target(manager).kind!="bot" or username_key(self.target(manager).username)==username_key(self.target(req).username):
            raise TelyxError("managed_bot_manager_conflict")
        _,manager_lock=self.locks(manager,session)
        async with manager_lock:
            manager,api,entity=await self.managed_manager(req,session,alias,method,manager_id)
            await self.managed_child(req,session,manager_id,child_id)
            self.core.authority.check(req,method,marked_id=child_id)
            self.core.authority.check(manager,method,marked_id=manager_id)
            self.core.guard_evidence(manager)
            path=self.token_path(req)
            if not absent(stage) or read_token(path)!=old:
                raise TelyxError("private_token_changed")
            if replace:
                current=await api.call("getManagedBotToken",user_id=child_id)
                if current!=old:
                    raise TelyxError("managed_bot_current_token_changed",effect_dispatched=False)
                self.core.authority.check(req,method,marked_id=child_id)
                self.core.authority.check(manager,method,marked_id=manager_id)
                self.core.guard_evidence(manager)
                if read_token(path)!=old or not absent(stage):
                    raise TelyxError("private_token_changed")
                progress({"stage":"managed_rotate_intent","manager_bot_id":manager_id,"bot_id":child_id})
                try:
                    token=await api.call("replaceManagedBotToken",user_id=child_id)
                except TelyxError as exc:
                    if exc.details["kind"]=="provider_rejected":
                        raise ConfigurationRejected(**exc.details) from None
                    raise
            else:
                # Non-rotating recovery after an uncertain replacement.
                token=await api.call("getManagedBotToken",user_id=child_id)
            if not isinstance(token,str) or not TOKEN_PATTERN.fullmatch(token):
                raise TelyxError("unconfirmed_token_format")
            if token==old:
                raise TelyxError("managed_rotation_not_confirmed")
            # Retain the returned credential before independent getMe and
            # old-token rejection, exactly as ordinary BotFather rotation.
            stage_token(stage,token)
            progress({"stage":"managed_replacement_staged","manager_bot_id":manager_id,"bot_id":child_id})
            return token

    async def prepare(self, method, req, session, *, progress):
        target = self.target(req)
        path = self.token_path(req)
        stage = token_stage_path(path, req.operation_id)
        await session.connect()
        known_tokens = ()
        manager_id = None
        if method == "bot_create":
            self.check_create(req, target, path)
            if req.manager_target is not None:
                _,_,manager=await self.managed_manager(req,session,req.manager_target,method)
                manager_id=manager.id
        else:
            token, api, bot = await self.existing(req, session)
            known_tokens = (token,)
            if method=="bot_rotate" and req.manager_target is not None:
                _,_,manager=await self.managed_manager(req,session,req.manager_target,method)
                manager_id=manager.id
                await self.managed_child(req,session,manager_id,bot["bot_id"])
            if method == "bot_configure" and req.setting == "features":
                if req.value.keys() - Features.model_fields.keys():
                    current = await self.read_setting(api, "features", {}, req=req, bot=bot)
                    verify_adaptive_feature_inputs(req.value, current)
        webhook_secret = self.webhook_secret(req) if method == "bot_configure" else None
        upload = None
        if method == "bot_configure":
            value = req.value
            source = (value.get("certificate") if req.setting == "webhook" else
                      value.get("artifact") if req.setting == "profile_photo" else None)
            if source is not None:
                ref = ArtifactRef.model_validate(source)
                store = self.core.artifacts(req, self.core.select(req)[1])
                if store.info(ref)["status"] != "complete":
                    raise TelyxError("artifact_incomplete")
                upload = (store, ref)
        if method in ("bot_create", "bot_rotate") and not absent(stage):
            raise TelyxError("staged_token_requires_reconciliation")
        intent = lifecycle_intent(method, req, target, known_tokens=known_tokens)
        if manager_id is not None:
            intent.update(manager_target=req.manager_target,manager_bot_id=manager_id)
            if method=="bot_rotate":
                intent["old_credential_sha256"]=digest(token)

        authorize = self.core.route_authorizer(req, method)
        async def invoke():
            account_lock, bot_lock = self.locks(req, session)
            async with account_lock, bot_lock:
                authorize()
                await session.connect()
                authorize()
                if method == "bot_create":
                    self.check_create(req, target, path)
                    old, api, bot = None, None, None
                else:
                    old, api, bot = await self.existing(req, session)
                authorize()
                if method == "bot_configure":
                    if self.webhook_secret(req) != webhook_secret:
                        raise TelyxError("private_webhook_secret_changed")
                    return await self.configure(req, api, bot, session.user_id, progress,
                                                (*known_tokens, old), authorize=authorize,
                                                webhook_secret=webhook_secret, upload=upload)
                if method in ("bot_create", "bot_rotate") and not absent(stage):
                    raise TelyxError("staged_token_requires_reconciliation")
                child_id=None
                if manager_id is not None:
                    if method=="bot_create":
                        token,child_id=await self.managed_stage(req,session,req.manager_target,
                            manager_id,stage,progress,create=True)
                    else:
                        if digest(old)!=intent["old_credential_sha256"]:
                            raise TelyxError("private_token_changed")
                        child_id=bot["bot_id"]
                        token=await self.managed_rotation_stage(req,session,req.manager_target,
                            manager_id,child_id,stage,old,progress,replace=True,method=method)
                else:
                    client = session.client
                    bf = await resolve_botfather(client, req.network)
                    username = target.username.lstrip("@")
                    async with client.conversation(bf, timeout=req.timeout_seconds, exclusive=True) as conv:
                        father = BotFather(client, bf, conv, progress, authorize)
                        if method == "bot_delete":
                            await father.delete(username)
                            await self.rejected_token(api, (401, 404))
                            progress("deletion_verified")
                            # Preserve historical bindings, but do not keep serving
                            # the deleted entity as a currently resolved target.
                            for alias, other in self.core.sessions.items():
                                if self.core.accounts[alias].network == req.network:
                                    for key, entity in list(other.targets.items()):
                                        if self.core.accounts[alias].targets[key].kind == "bot" and entity.id == bot["bot_id"]:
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
                                                bot["bot_id"] if bot else child_id)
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
                if method == "bot_create" and target.provision_id is not None:
                    self.core.registry.promote(req, fresh["bot_id"])
                return {**fresh, "token_retained": True, "credential_basis": "historical",
                        **({"manager_bot_id":manager_id,
                            ("creation_flow" if method=="bot_create" else "rotation_flow"):"managed_bot"}
                           if manager_id is not None else {})}
        return invoke, intent

    async def configure(self, req, api, bot, user_id, progress, known_tokens, *, authorize, webhook_secret=None, upload=None):
        params = setting_params(req, req.setting, user_id)
        value = req.model_dump()["value"]
        arguments = setter_params(req, user_id)
        if webhook_secret is not None:
            arguments["secret_token"] = webhook_secret
        if req.setting == "features" and value.keys() - Features.model_fields.keys():
            current = await self.read_setting(api, "features", {}, req=req, bot=bot)
            verify_adaptive_feature_inputs(value, current)
        if req.setting == "admin_rights":
            # The native setter takes a whole rights object; preserve other
            # observed native fields when the operator requests a patch.
            current = await self.read_setting(api, req.setting, params, req=req, bot=bot)
            arguments["rights"] = {**current, **value}
        previous_photo = None
        setter = SETTINGS[req.setting].setter
        if req.setting == "profile_photo":
            previous_photo = await self.read_setting(api, req.setting, params, req=req, bot=bot)
            if value["type"] == "remove":
                setter, arguments = "removeMyProfilePhoto", {}
            else:
                field = "photo" if value["type"] == "static" else "animation"
                photo = {"type":value["type"],field:"attach://profile"}
                if value.get("main_frame_timestamp") is not None:
                    photo["main_frame_timestamp"] = value["main_frame_timestamp"]
                arguments = {"photo":photo}

        try:
            if upload is None:
                authorize()
                progress(CONFIGURATION_SUBMISSION_STAGE)
                result = await api.call(setter, **arguments)
            else:
                store, ref = upload
                with store.open_complete(ref) as stream:
                    if await disk_io(hash_stream, stream) != ref:
                        raise TelyxError("artifact_integrity_mismatch")
                    if req.setting == "webhook":
                        await disk_io(public_certificate, stream)
                        file_field, filename = "certificate", "certificate.pem"
                    else:
                        file_field = "profile"
                        filename = "profile.jpg" if value["type"] == "static" else "profile.mp4"
                    authorize()
                    progress(CONFIGURATION_SUBMISSION_STAGE)
                    result = await api.call_file(setter, file_field, filename, stream, ref.size, **arguments)
        except TelyxError as exc:
            if exc.details["kind"] == "provider_rejected":
                raise ConfigurationRejected("provider_rejected",
                                            **{k: v for k, v in exc.details.items() if k != "kind"}) from None
            raise
        if result is not True:
            raise TelyxError("bot_configuration_unconfirmed")
        progress("configuration_acknowledged")
        try:
            observed = await self.read_setting(api, req.setting, params, req=req, bot=bot)
        except Exception as exc:
            cause = exc.details if isinstance(exc, TelyxError) else provider_error(exc)
            raise TelyxError("bot_configuration_readback_unavailable",
                             readback_error=cause) from None
        photo_verification = None
        if req.setting == "profile_photo":
            current = observed["current"]
            previous = previous_photo["current"]
            if value["type"] == "remove":
                if current is not None and (previous is None or current == previous):
                    raise TelyxError("bot_configuration_readback_mismatch")
                photo_verification = "removed_or_replaced_by_previous_photo" if previous else "no_previous_photo"
            else:
                if current is None or current == previous:
                    # A successful setter plus unchanged photo metadata
                    # cannot independently identify the requested input.
                    raise TelyxError("bot_configuration_readback_mismatch")
                # Telegram processes uploads and returns new file identities,
                # not a digest of the supplied bytes.
                photo_verification = "acknowledged_current_photo_changed"
        elif req.setting == "features" and set(value)-set(observed):
            # Some documented setters do not expose the corresponding fields
            # in getMe. Acknowledgement is not independently observed state.
            raise TelyxError("bot_configuration_readback_unavailable",
                             acknowledged=True,unobservable_fields=sorted(set(value)-set(observed)))
        elif not verify_setting(req.setting, value, observed):
            raise TelyxError("bot_configuration_readback_mismatch")
        response = {**bot, "setting": req.setting, "value": public_setting(req.setting, observed),
                    "language_code": req.language_code}
        if req.audience is not None or req.for_channels is not None:
            response["selector"] = params
        if photo_verification is not None:
            response["verification"] = {"profile":photo_verification, "input_bytes":"not_returned_by_provider"}
        if req.setting == "webhook":
            response["verification"] = {"endpoint": "exact_readback",
                "secret": "acknowledged_not_readable" if webhook_secret is not None else "not_supplied",
                "certificate": "acknowledged_custom_certificate_present" if upload is not None else "not_supplied",
                "drop_pending_updates": "requested_not_independently_counted" if value.get("drop_pending_updates") else "not_requested",
                "allowed_updates": "provider_effective_default" if value.get("allowed_updates") == [] else "observed"}
        if webhook_secret is not None:
            known_tokens = (*known_tokens, webhook_secret)
        return redact_json(response, known_tokens=known_tokens)

    @staticmethod
    async def rejected_token(api, codes):
        try:
            await api.call("getMe")
        except TelyxError as exc:
            if exc.details.get("kind") == "provider_rejected" and exc.details.get("provider_code") in codes:
                return
        raise TelyxError("old_token_rejection_unconfirmed")
