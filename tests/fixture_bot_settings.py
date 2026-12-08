# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.


"""Shared synthetic Bot API settings provider."""

import hashlib
from types import SimpleNamespace
from telyx.config import TelyxError
from telyx.store import encode
from fixture_lifecycle import FakeProvider


class ExtendedProvider(FakeProvider):
    def __init__(self):
        super().__init__()
        self.commands = {}
        self.menus = {}
        self.rights = {False: {"is_anonymous": False, "can_manage_chat": False, "can_future_right": True},
                       True: {"is_anonymous": False, "can_manage_chat": True, "can_future_right": False}}
        self.flags = {"can_join_groups": True, "can_read_all_group_messages": False,
                      "supports_future_feature": True}
        self.webhook = {"url": "", "pending_update_count": 2, "has_custom_certificate": False}
        self.requests = []
        self.ignore_feature = None
        self.profile = {"total_count":0,"photos":[]}
        self.file_requests = []
        self.ignore_photo = False

    def api(self, token, network, timeout):
        baseline = super().api(token, network, timeout)

        async def call(method, **params):
            if method == "getMe":
                return {**await baseline.call(method, **params), **self.flags,
                        "unknown_private_metadata": "synthetic-hidden-data"}
            if token not in self.tokens:
                raise TelyxError("provider_rejected", provider_code=401)
            if method in ("setMyCommands", "getMyCommands"):
                key = encode([params.get("scope"), params.get("language_code")])
                if method.startswith("get"):
                    return self.commands.get(key, [])
                self.requests.append((method, params))
                self.commands[key] = params["commands"]
                return True
            if method in ("setChatMenuButton", "getChatMenuButton"):
                key = params.get("chat_id")
                if method.startswith("get"):
                    return self.menus.get(key, {"type": "default"})
                self.requests.append((method, params))
                self.menus[key] = params["menu_button"]
                return True
            if method in ("setMyDefaultAdministratorRights", "getMyDefaultAdministratorRights"):
                key = params.get("for_channels", False)
                if method.startswith("get"):
                    return self.rights[key]
                self.requests.append((method, params))
                self.rights[key] = params["rights"]
                return True
            if method == "setMySettings":
                self.requests.append((method, params))
                if self.rejection:
                    raise TelyxError("provider_rejected", provider_code=404)
                self.flags.update({key: value for key, value in params.items() if key != self.ignore_feature})
                return True
            if method == "getUserProfilePhotos":
                self.asserted_profile_id = params["user_id"]
                return self.profile
            if method == "removeMyProfilePhoto":
                self.requests.append((method, params))
                self.profile = {"total_count":0,"photos":[]}
                return True
            if method == "getWebhookInfo":
                return self.webhook
            if method == "setWebhook":
                self.requests.append((method, params))
                self.webhook = {**self.webhook, "url": params["url"],
                                **{k: params[k] for k in ("ip_address","max_connections","allowed_updates") if k in params}}
                if params.get("drop_pending_updates"):
                    self.webhook["pending_update_count"] = 0
                return True
            return await baseline.call(method, **params)
        async def call_file(method, field, filename, stream, size, **params):
            content = stream.read()
            if len(content) != size:
                raise AssertionError("incorrect upload size")
            self.file_requests.append((method, field, filename, content, params))
            if method == "setMyProfilePhoto":
                if not self.ignore_photo:
                    self.profile = {"total_count":1,"photos":[[{
                        "file_unique_id":hashlib.sha256(content).hexdigest(),
                        "file_id":"provider-private-file-reference","width":100,"height":100}]]}
                return True
            if method == "setWebhook":
                self.webhook["has_custom_certificate"] = True
                return await call(method, **params)
            raise AssertionError("unexpected multipart request")
        return SimpleNamespace(call=call, call_file=call_file)
