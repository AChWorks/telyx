# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""One request contract shared by the local API and AI adapters."""
import base64
import binascii
import json
from typing import Literal

from pydantic import Field, JsonValue, PrivateAttr, field_validator, model_validator
from .config import StrictModel, Network


class AccountScope(StrictModel):
    network: Network
    account: str = Field(min_length=1)


class Scope(AccountScope):
    target: str = Field(min_length=1)


class History(Scope):
    limit: int = Field(default=20, gt=0)
    before_id: int | None = Field(default=None, gt=0)


class Events(Scope):
    after: int = Field(default=0, ge=0)
    limit: int = Field(default=100, gt=0)


class WaitArgs(StrictModel):
    after: int = Field(ge=0)
    match: dict[str, JsonValue] = Field(min_length=1)
    timeout_seconds: float = Field(ge=0, allow_inf_nan=False)

    @field_validator("match")
    @classmethod
    def finite_match(cls, value):
        # Same finite JSON value domain as the declarative scenario.
        json.dumps(value, allow_nan=False)
        return value


class WaitEvent(Scope, WaitArgs):
    pass


def validation_issues(exc, model):
    # Never expose rejected input, validator messages/contexts or arbitrary
    # caller-provided dictionary keys (which could be credentials).
    issues = []
    for error in exc.errors(include_input=False, include_context=False, include_url=False):
        loc = error["loc"]
        item = {"type": error["type"]}
        if loc and loc[0] in model.model_fields:
            item["field"] = loc[0]
            if len(loc) > 1 and type(loc[1]) is int:
                item["index"] = loc[1]
        issues.append(item)
    return issues


class Operation(Scope):
    operation_id: str = Field(min_length=1)


class Send(Operation):
    text: str = Field(min_length=1)


def decode_media_content(value):
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("invalid base64 media content") from None


class SendMedia(Operation):
    filename: str = Field(min_length=1)
    content_base64: str
    caption: str = ""
    force_document: bool = False
    _content: bytes = PrivateAttr()

    @model_validator(mode="after")
    def decode_content(self):
        self._content = decode_media_content(self.content_base64)
        return self

    @property
    def content(self):
        return self._content


class DownloadMedia(Scope):
    message_id: int = Field(gt=0)
    include_content: bool = True


class Click(Operation):
    message_id: int = Field(gt=0)
    row: int = Field(ge=0)
    column: int = Field(ge=0)
    callback_key: str = Field(min_length=1)


class BotOperation(Operation):
    timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)


class BotCreate(BotOperation):
    username: str = Field(min_length=1)
    name: str = Field(min_length=1)


class BotCommand(StrictModel):
    command: str
    description: str


BotSetting = Literal["name", "description", "short_description", "commands"]


class BotInspect(Scope):
    timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    language_code: str | None = None


class BotConfigure(BotOperation):
    setting: BotSetting
    value: str | list[BotCommand]
    language_code: str | None = None

    @model_validator(mode="after")
    def matching_value(self):
        if (self.setting == "commands") != isinstance(self.value, list):
            raise ValueError("setting value type mismatch")
        return self


MESSAGE_MUTATIONS = frozenset(("send", "send_media", "click"))
LIFECYCLE_MUTATIONS = frozenset(("bot_create", "bot_configure", "bot_rotate", "bot_delete"))
MUTATIONS = LIFECYCLE_MUTATIONS | MESSAGE_MUTATIONS


REQUESTS = {
    "account_identity": AccountScope, "bot_inspect": BotInspect,
    "bot_create": BotCreate, "bot_configure": BotConfigure,
    "bot_rotate": BotOperation, "bot_delete": BotOperation,
    "identity": Scope, "history": History, "events": Events, "operation": Operation,
    "checkpoint": Scope, "wait_event": WaitEvent, "diagnostics": Scope,
    "send": Send, "send_media": SendMedia, "download_media": DownloadMedia, "click": Click,
}
