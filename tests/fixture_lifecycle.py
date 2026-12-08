# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared BotFather/lifecycle provider and state fixture; no collected test cases."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from types import SimpleNamespace
from telethon import types, functions
from telyx.config import TelyxError
from telyx.core import Core
from telyx.lifecycle import CONFIRM_DELETE
from fixture_core import private_write, config, SCOPE
from fixture_peers import native_message

def synthetic_token(number, letter):
    return str(number) + ":" + letter * 35

class FakeProvider:
    def __init__(self):
        self.bots = {}
        self.tokens = {}
        self.settings = {}
        self.actions = []
        self.calls = []
        self.sequence = 10
        self.active = 0
        self.peak = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.failure = None
        self.rejection = None
        self.bad_readback = False
        self.bad_confirmation = False
        self.wrong_rotation_identity = False
        self.overrides = {}
        self.reply_overrides = {}
        self.explicit_reply = False
        self.latest = None
        self.changed_dialogue = False
        self.inline_confirmation = False
        self.text_confirmation = False
        self.omit_selection_keyboard = False
        self.confirmation_effects = 0

    def add(self, username, token=None):
        bot_id = 123450 + len(self.bots)
        token = token or synthetic_token(bot_id, "a")
        self.bots[username] = bot_id
        self.tokens[token] = username
        self.settings[username] = {"Name": "Synthetic", "Description": "",
                                   "ShortDescription": "", "Commands": []}
        return token

    def api(self, token, network, timeout):
        async def call(method, **params):
            self.calls.append((network, method))
            if token not in self.tokens:
                raise TelyxError("provider_rejected", provider_code=401)
            username = self.tokens[token]
            if method == "getMe":
                return {"id": self.bots[username], "is_bot": True, "username": username}
            setting = method[5:]
            if method.startswith("setMy"):
                if self.rejection:
                    raise TelyxError("provider_rejected", provider_code=400)
                key = {"Name":"name", "Description":"description",
                       "ShortDescription":"short_description", "Commands":"commands"}[setting]
                self.actions.append((method, username))
                self.settings[username][setting] = params[key]
                return True
            value = self.settings[username][setting]
            if self.bad_readback:
                raise TelyxError("provider_rejected", provider_code=429)
            if setting == "Commands":
                return value
            return {{"Name":"name", "Description":"description",
                     "ShortDescription":"short_description"}[setting]: value}
        return SimpleNamespace(call=call)

class FakeConversation:
    def __init__(self, provider, entity):
        self.p, self.entity = provider, entity
        self.state = None
        self.username = None

    async def __aenter__(self):
        self.p.active += 1
        self.p.peak = max(self.p.peak, self.p.active)
        return self

    async def __aexit__(self, *args):
        self.p.active -= 1

    def message(self, text, out=False, options=(), inline=False):
        self.p.sequence += 1
        return SimpleNamespace(id=self.p.sequence, chat_id=self.entity.id,
                               sender_id=101 if out else self.entity.id, out=out,
                               raw_text=text, reply_to_msg_id=None, reply_to=None,
                               reply_markup=SimpleNamespace(rows=[
                                   SimpleNamespace(buttons=[SimpleNamespace(text=x,
                                      type=(types.InlineButtonTypeCallback(data=b"confirm")
                                            if inline else types.ButtonTypeDefault()))
                                      for x in options])]))

    def complete_delete(self):
        self.p.confirmation_effects += 1
        self.state = None
        for token, owner in list(self.p.tokens.items()):
            if owner == self.username:
                del self.p.tokens[token]
        del self.p.bots[self.username]
        self.reply = self.message("Done! The bot is gone. /help")

    def publish(self, action, sent):
        if action in self.p.overrides:
            self.reply.raw_text = self.p.overrides[action]
        if self.p.explicit_reply:
            self.reply.reply_to_msg_id = sent.id
        if action in self.p.reply_overrides:
            self.reply.reply_to_msg_id = self.p.reply_overrides[action]
        self.p.latest = self.reply
        return sent

    async def send_message(self, text, **kwargs):
        self.p.actions.append(("BotFather", text))
        self.p.entered.set()
        await self.p.release.wait()
        sent = self.message(text, True)
        if self.p.failure is not None:
            raise self.p.failure
        action = text if text.startswith("/") else self.state
        if text == "/help":
            self.reply = self.message("You can control me by sending these commands:\n/revoke - revoke bot access token")
        elif text == "/newbot":
            self.state = "name"
            self.reply = self.message("Alright, a new bot. How are we going to call it? Please choose a name for your bot.")
        elif self.state == "name":
            self.state = "username"
            self.reply = self.message("Good. Now let's choose a username for your bot. It must end in `bot`. Like this, for example: TetrisBot or tetris_bot.")
        elif self.state == "username":
            self.state = None
            token = self.p.add(text)
            self.reply = self.message("Done! Congratulations on your new bot. You will find it at t.me/" + text
                                      + ". You can now add a description.\nUse this token to access the HTTP API:\n" + token)
        elif text in ("/revoke", "/deletebot"):
            self.state = text[1:]
            message = ("Choose a bot to generate a new token. Warning: your old token will stop working."
                       if text == "/revoke" else "Choose a bot to delete.")
            self.reply = self.message(message,
                options=() if self.p.omit_selection_keyboard else list(self.p.bots))
        elif self.state == "revoke":
            username = text.lstrip("@")
            self.state = None
            for token, owner in list(self.p.tokens.items()):
                if owner == username:
                    del self.p.tokens[token]
            if self.p.wrong_rotation_identity:
                token = self.p.add("unrelated_bot")
            else:
                token = synthetic_token(self.p.bots[username], "b")
                self.p.tokens[token] = username
            self.reply = self.message("Your token was replaced with a new one. You can use this token to access HTTP API:\n" + token)
        elif self.state == "deletebot":
            self.username = text.lstrip("@")
            self.state = "confirm"
            name = "unrelated_bot" if self.p.bad_confirmation else self.username
            if self.p.text_confirmation:
                self.reply = self.message("OK, you selected @" + name + ". Are you sure? Send 'Yes, I am totally sure.' to confirm you really want to delete this bot.")
            else:
                self.reply = self.message("OK, you selected @" + name + ". Are you sure you want to delete this bot?",
                    options=[CONFIRM_DELETE], inline=self.p.inline_confirmation)
        elif self.state == "confirm":
            if text != CONFIRM_DELETE:
                raise AssertionError("wrong confirmation")
            self.complete_delete()
        else:
            raise AssertionError("unexpected command")
        return self.publish(action, sent)

    async def get_response(self, message):
        return self.reply

class FakeClient:
    def __init__(self, provider):
        self.provider = provider
        self.entity = types.User(id=900, access_hash=123, bot=True, verified=True, username="BotFather")
        self.sent_messages = {}
        self.active_conversation = None
        self.resolved = None
        self.resolution_calls = []

    async def get_entity(self, username):
        if username != "BotFather":
            raise AssertionError("unexpected peer")
        return self.entity

    async def get_input_entity(self, entity):
        return types.InputPeerUser(entity.id, 0)

    async def send_message(self, entity, text, **kwargs):
        self.provider.actions.append(("ordinary", entity.id, text))
        self.provider.sequence += 1
        message = native_message(entity, mid=self.provider.sequence, text=text)
        self.sent_messages[message.id] = message
        return message

    async def get_messages(self, entity, limit=None, ids=None):
        if ids is not None:
            return self.sent_messages[ids]
        if self.provider.changed_dialogue is True or self.provider.changed_dialogue == self.active_conversation.state:
            changed = self.active_conversation.message("Choose a bot to delete.")
            return [changed]
        return [self.provider.latest] if self.provider.latest else []

    async def __call__(self, request):
        if isinstance(request, functions.messages.SendMessageRequest):
            assert request.silent is True
            entity = types.User(id=request.peer.user_id, access_hash=123, bot=True)
            self.provider.actions.append(("native", entity.id, request.message))
            self.provider.sequence += 1
            message = native_message(entity, mid=self.provider.sequence, text=request.message)
            message.silent = True
            self.sent_messages[message.id] = message
            return types.UpdateShortSentMessage(message.id, 1, 1, datetime.now(timezone.utc), out=True)
        if isinstance(request, functions.contacts.ResolveUsernameRequest):
            self.resolution_calls.append(request.username)
            assert request.username == "BotFather"
            return self.resolved or types.contacts.ResolvedPeer(
                peer=types.PeerUser(self.entity.id), chats=[], users=[self.entity])
        if not isinstance(request, functions.messages.GetBotCallbackAnswerRequest):
            raise AssertionError("unexpected RPC")
        conv = self.active_conversation
        confirm = conv.reply
        assert request.msg_id == confirm.id and request.data == b"confirm"
        assert conv.state == "confirm" and self.provider.inline_confirmation
        self.provider.actions.append(("BotFather", "inline confirmation"))
        conv.complete_delete()
        conv.publish("confirm", confirm)
        return types.messages.BotCallbackAnswer(cache_time=0)

    def conversation(self, entity, **kwargs):
        self.active_conversation = FakeConversation(self.provider, entity)
        return self.active_conversation

class LifecycleSession:
    def __init__(self, provider, account, bind, observe, deleted, invalidate):
        self.provider, self.account, self.bind = provider, account, bind
        self.invalidate = invalidate
        self.client = FakeClient(provider)
        self.user_id = 101
        self.targets = {}

    async def connect(self):
        self.bind("user", self.user_id)

    async def account_identity(self):
        await self.connect()
        return {"user_id": self.user_id}

    async def identity(self, target):
        await self.connect()
        username = self.account.targets[target].username
        if username not in self.provider.bots:
            self.invalidate(("target", target))
            raise TelyxError("bot_identity_required")
        bot_id = self.provider.bots[username]
        self.bind(("target", target), bot_id)
        self.targets[target] = SimpleNamespace(id=bot_id)
        return {"user_id": self.user_id, "bot_id": bot_id}

    async def close(self):
        pass

class LifecycleFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        path = self.state / "config.json"
        data = json.loads(path.read_text())
        data["accounts"]["alice"]["targets"]["probe"]["token_file"] = "probe.token"
        data["accounts"]["alice"]["targets"]["other"]["token_file"] = "other.token"
        # Same real user under two aliases, different physical session files.
        data["accounts"]["bob"]["network"] = "main"
        data["accounts"]["bob"]["targets"]["other"]["token_file"] = "other.token"
        private_write(path, data)
        self.provider = FakeProvider()
        self.core = self.make_core()

    def make_core(self):
        core = Core(self.state, adapter=lambda *args: LifecycleSession(self.provider, *args))
        core.lifecycle.api = self.provider.api
        return core

    async def asyncTearDown(self):
        if self.core is not None:
            await self.core.close()
        self.temp.cleanup()

    def token(self, username="synthetic_bot", filename="probe.token"):
        token = self.provider.add(username)
        path = self.state / filename
        path.write_text(token)
        path.chmod(0o600)
        return token

    async def call(self, method, op=None, **kwargs):
        args = {**SCOPE, **kwargs}
        if op is not None:
            args["operation_id"] = op
        return await self.core.dispatch(method, args)
