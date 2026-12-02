# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""One request contract shared by the local API and AI adapters."""
import base64
import binascii
import json
from dataclasses import dataclass
from typing import Literal

from pydantic import Field, JsonValue, PrivateAttr, field_validator, model_validator, model_serializer
from .config import StrictModel, Network
from .predicates import Predicate, evaluate, matches_fields
from .message_content import TextContent, FormattingEntity, validate_text_spans
from .bot_settings import (BotCommand, SETTINGS, SettingSelectors, known_setting, normalize_value)


class AccountScope(StrictModel):
    network: Network
    account: str = Field(min_length=1)


class Scope(AccountScope):
    target: str = Field(min_length=1)


class Capabilities(StrictModel):
    scope: Scope | None = None
    method: str | None = Field(default=None, min_length=1)
    include_schema: bool = False
    provider_types: Literal["entities", "buttons", "media", "document_attributes"] | None = None


class History(Scope):
    limit: int = Field(default=20, gt=0)
    before_id: int | None = Field(default=None, gt=0)


class Events(Scope):
    after: int = Field(default=0, ge=0)
    limit: int = Field(default=100, gt=0)


class WaitArgs(StrictModel):
    after: int = Field(ge=0)
    match: dict[str, JsonValue] | None = Field(default=None, min_length=1)
    predicate: Predicate | None = None
    timeout_seconds: float = Field(ge=0, allow_inf_nan=False)

    @field_validator("match")
    @classmethod
    def finite_match(cls, value):
        # Same finite JSON value domain as the declarative scenario.
        json.dumps(value, allow_nan=False)
        return value

    @model_validator(mode="after")
    def nonempty_filter(self):
        if self.match is None and self.predicate is None:
            raise ValueError("provide a match or predicate")
        return self

    def matches(self, event):
        return ((self.match is None or matches_fields(event, self.match)) and
                (self.predicate is None or evaluate(self.predicate, event)))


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


class Send(Operation, TextContent):
    reply_to: int | None = Field(default=None, gt=0)


class EditMessage(Operation, TextContent):
    message_id: int = Field(gt=0)


class DeleteMessage(Operation):
    message_id: int = Field(gt=0)
    revoke: bool


def decode_media_content(value):
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("invalid base64 media content") from None


class MediaItem(StrictModel):
    filename: str = Field(min_length=1)
    content_base64: str
    caption: str = ""
    entities: list[FormattingEntity] | None = None
    expected_kind: str | None = Field(default=None, min_length=1)
    _content: bytes = PrivateAttr()

    @model_validator(mode="after")
    def decode_content(self):
        self._content = decode_media_content(self.content_base64)
        validate_text_spans(self.caption, self.entities)
        return self

    @property
    def content(self):
        return self._content

    @model_serializer(mode="wrap")
    def content_shape(self, handler):
        result = handler(self)
        for key in ("entities", "expected_kind"):
            if result.get(key) is None:
                result.pop(key, None)
        return result


class SendMedia(Operation, MediaItem):
    force_document: bool = False
    reply_to: int | None = Field(default=None, gt=0)
    voice_note: bool = False
    video_note: bool = False
    supports_streaming: bool | None = None
    mime_type: str | None = None

    @model_validator(mode="after")
    def media_mode(self):
        if self.voice_note and self.video_note:
            raise ValueError("voice note and video note are distinct modes")
        if (self.voice_note and self.expected_kind not in (None, "voice")
                or self.video_note and self.expected_kind not in (None, "video_note")):
            raise ValueError("media kind contradicts the requested mode")
        return self

    @model_serializer(mode="wrap")
    def legacy_shape(self, handler):
        result = handler(self)
        for key in ("entities", "expected_kind", "reply_to", "supports_streaming", "mime_type"):
            if result.get(key) is None:
                result.pop(key, None)
        for key in ("voice_note", "video_note"):
            if not result[key]:
                result.pop(key)
        return result


class SendAlbum(Operation):
    files: list[MediaItem] = Field(min_length=2)
    force_document: bool = False
    reply_to: int | None = Field(default=None, gt=0)
    supports_streaming: bool | None = None


class DownloadMedia(Scope):
    message_id: int = Field(gt=0)
    include_content: bool = True


class Click(Operation):
    message_id: int = Field(gt=0)
    row: int = Field(ge=0)
    column: int = Field(ge=0)
    callback_key: str | None = Field(default=None, min_length=1)
    button_key: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def exact_button_key(self):
        if (self.callback_key is None) == (self.button_key is None):
            raise ValueError("provide one button identity")
        return self


class BotOperation(Operation):
    timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)


class BotCreate(BotOperation):
    username: str = Field(min_length=1)
    name: str = Field(min_length=1)


class BotInspect(Scope, SettingSelectors):
    timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    setting: str | None = Field(default=None, json_schema_extra={"enum": [None, *SETTINGS]})

    @model_validator(mode="after")
    def selection(self):
        if self.setting is not None:
            known_setting(self.setting)
        self.check_selection(self.setting)
        return self


class BotConfigure(BotOperation, SettingSelectors):
    setting: str = Field(json_schema_extra={"enum": list(SETTINGS)})
    value: str | list[BotCommand] | dict[str, JsonValue] = Field(description="Typed per setting; use capabilities for bot_configure with include_schema to discover exact value contracts.")

    @model_validator(mode="after")
    def matching_value(self):
        known_setting(self.setting)
        self.check_selection(self.setting)
        value = [item.model_dump() for item in self.value] if isinstance(self.value, list) else self.value
        normalized = normalize_value(self.setting, value)
        # Preserve the public legacy command-model contract, including its
        # serialized fingerprint, while normalizing new object settings.
        if isinstance(normalized, dict):
            self.value = normalized
        return self

    @model_serializer(mode="wrap")
    def legacy_shape(self, handler):
        result = handler(self)
        # Earlier recorded integer and float timeout fingerprints both remain
        # compatible. Absent new selectors never change old request identity.
        for field in ("audience", "for_channels"):
            if result.get(field) is None:
                result.pop(field, None)
        return result


@dataclass(frozen=True)
class MethodContract:
    model: type[StrictModel] | None
    description: str
    effect: Literal["read", "message_mutation", "bot_mutation", "scenario"] = "read"
    scenario: bool = False
    scenario_omit: tuple[str, ...] = ()
    token_reference: bool = False


# An action is registered once here; Core, API/CLI/MCP discovery, operation
# reconciliation and scenario eligibility consume the same explicit contract.
CORE_METHODS = {
    "capabilities": MethodContract(Capabilities, "Discover local runtime identity and supported method contracts; optional selected scope or schema, no Telegram call."),
    "account_identity": MethodContract(AccountScope, "Connect/reuse and verify the selected enrolled account without a bot target."),
    "bot_inspect": MethodContract(BotInspect, "Verify the dedicated bot identity and read legacy or selected native settings.", token_reference=True),
    "bot_create": MethodContract(BotCreate, "Create the explicitly configured dedicated bot via BotFather; retain its token privately.", "bot_mutation", token_reference=True),
    "bot_configure": MethodContract(BotConfigure, "Change one typed dedicated-bot setting and verify actual readback; webhook effects are explicit.", "bot_mutation", token_reference=True),
    "bot_rotate": MethodContract(BotOperation, "Rotate an authorized dedicated bot token, verify the same bot and old-token rejection.", "bot_mutation", token_reference=True),
    "bot_delete": MethodContract(BotOperation, "Irreversibly delete only the explicitly authorized dedicated bot after exact target confirmation.", "bot_mutation", token_reference=True),
    "identity": MethodContract(Scope, "Connect/reuse the selected session and verify the actual user and bot identities.", scenario=True),
    "history": MethodContract(History, "Read actual Telegram message history, including observed keyboard identities.", scenario=True),
    "events": MethodContract(Events, "Read locally retained message/edit/correlated deletion observations after the event cursor."),
    "operation": MethodContract(Operation, "Inspect a durable operation outcome without performing a remote mutation."),
    "checkpoint": MethodContract(Scope, "Resolve the bot and capture an event cursor before interactive test actions.", scenario=True),
    "wait_event": MethodContract(WaitEvent, "Wait for a scoped exact field match and/or typed JSON predicate; inspect timeout diagnostics.", scenario=True),
    "diagnostics": MethodContract(Scope, "Inspect local connection/cache, historical association, cursor and observation failures."),
    "send": MethodContract(Send, "Send text with optional native UTF-16 entities or a reply to an exact message in the selected bot chat. Reuse the operation ID.", "message_mutation", scenario=True),
    "edit_message": MethodContract(EditMessage, "Edit text/entities of an exact outgoing message in the selected bot chat; verify the returned message.", "message_mutation", scenario=True),
    "delete_message": MethodContract(DeleteMessage, "Delete an exact outgoing message with explicit revoke choice; verify acknowledgement and local absence.", "message_mutation", scenario=True),
    "send_media": MethodContract(SendMedia, "Send supplied media, native voice/video notes, optional caption entities and reply; no path/URL access.", "message_mutation", scenario=True),
    "send_album": MethodContract(SendAlbum, "Send supplied grouped media with per-file captions and native verification; one durable operation intent.", "message_mutation", scenario=True),
    "download_media": MethodContract(DownloadMedia, "Download actual scoped attachment bytes and SHA-256, or request digest-only evidence.", scenario=True, scenario_omit=("include_content",)),
    "click": MethodContract(Click, "Activate a matching observed inline callback or reply-keyboard text button using its scoped key; other kinds are observed metadata.", "message_mutation", scenario=True),
}

REQUESTS = {name: spec.model for name, spec in CORE_METHODS.items()}
MESSAGE_MUTATIONS = frozenset(name for name, spec in CORE_METHODS.items() if spec.effect == "message_mutation")
LIFECYCLE_MUTATIONS = frozenset(name for name, spec in CORE_METHODS.items() if spec.effect == "bot_mutation")
MUTATIONS = LIFECYCLE_MUTATIONS | MESSAGE_MUTATIONS
