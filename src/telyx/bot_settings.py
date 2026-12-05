# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Typed setting families over verified Bot API identity.

A setting declares its getter, setter, selector and verification once.
This is not a general Bot API method executor.
"""
from dataclasses import dataclass
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, TypeAdapter, model_validator, model_serializer

from .config import StrictModel, TelyxError
from .artifacts import ArtifactRef
from .message_content import redact_projected_links
from .values import digest, same_json


class BotCommand(StrictModel):
    command: str
    description: str
    is_ephemeral: bool | None = None

    @model_serializer(mode="wrap")
    def optional_ephemeral(self,handler):
        value=handler(self)
        if self.is_ephemeral is None:
            value.pop("is_ephemeral",None)
        return value


class StandardMenu(StrictModel):
    type: Literal["default", "commands"]


class WebAppInfo(StrictModel):
    url: str = Field(min_length=1)


class WebAppMenu(StrictModel):
    type: Literal["web_app"]
    text: str = Field(min_length=1)
    web_app: WebAppInfo


Menu = Annotated[StandardMenu | WebAppMenu, Field(discriminator="type")]


class Webhook(StrictModel):
    url: str
    ip_address: str | None = None
    max_connections: int | None = Field(default=None, gt=0)
    allowed_updates: list[str] | None = None
    drop_pending_updates: bool | None = None
    use_configured_secret: bool = False
    certificate: ArtifactRef | None = None

    @model_validator(mode="after")
    def removal_options(self):
        if not self.url and (self.ip_address is not None or self.max_connections is not None
                             or self.allowed_updates is not None or self.use_configured_secret or self.certificate is not None):
            raise ValueError("webhook delivery options require an endpoint")
        return self


class RemoveProfilePhoto(StrictModel):
    type: Literal["remove"]


class StaticProfilePhoto(StrictModel):
    type: Literal["static"]
    artifact: ArtifactRef


class AnimatedProfilePhoto(StrictModel):
    type: Literal["animated"]
    artifact: ArtifactRef
    main_frame_timestamp: float | None = Field(default=None, ge=0, allow_inf_nan=False)


ProfilePhoto = Annotated[RemoveProfilePhoto | StaticProfilePhoto | AnimatedProfilePhoto,
                         Field(discriminator="type")]


def public_certificate(stream):
    """Accept only public PEM certificate blocks, never private-key files."""
    inside = False
    body = False
    count = 0
    for raw in stream:
        line = raw.strip()
        if not line:
            continue
        if line == b"-----BEGIN CERTIFICATE-----" and not inside:
            inside = True
            body = False
        elif line == b"-----END CERTIFICATE-----" and inside and body:
            inside = False
            count += 1
        elif not inside or not re.fullmatch(rb"[A-Za-z0-9+/=]+", line):
            raise TelyxError("public_certificate_required")
        else:
            body = True
    if inside or not count:
        raise TelyxError("public_certificate_required")
    stream.seek(0)


# Documented setMySettings fields that have a typed getMe readback contract.
# Additional provider flags remain discoverable without assuming new writes.
class Features(StrictModel):
    # Future native boolean flags can use the same specific setter, but
    # must be observed on the verified bot before any dispatch.
    model_config = ConfigDict(extra="allow", strict=True)
    __pydantic_extra__: dict[str, bool] = Field(init=False)

    supports_inline_queries: bool | None = None
    inline_query_placeholder: str | None = None
    needs_inline_query_location: bool | None = None
    can_join_groups: bool | None = None
    can_read_all_group_messages: bool | None = None
    can_connect_to_business: bool | None = None
    can_manage_bots: bool | None = None
    supports_guest_queries: bool | None = None
    supports_join_request_queries: bool | None = None
    has_topics_enabled: bool | None = None
    allows_users_to_create_topics: bool | None = None
    has_topic_sidebar: bool | None = None
    can_communicate_with_bots: bool | None = None
    callback_query_mode: Literal["default", "auto", "inline"] | None = None
    inline_feedback_share_denominator: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def nonempty_patch(self):
        if not self.model_fields_set or any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("provide non-null feature settings")
        return self


@dataclass(frozen=True)
class SettingContract:
    getter: str
    setter: str
    value_type: object
    parameter: str | None
    selectors: tuple[str, ...] = ()


SETTINGS = {
    "name": SettingContract("getMyName", "setMyName", str, "name", ("language_code",)),
    "description": SettingContract("getMyDescription", "setMyDescription", str, "description", ("language_code",)),
    "short_description": SettingContract("getMyShortDescription", "setMyShortDescription", str, "short_description", ("language_code",)),
    "commands": SettingContract("getMyCommands", "setMyCommands", list[BotCommand], "commands", ("language_code", "audience")),
    "menu_button": SettingContract("getChatMenuButton", "setChatMenuButton", Menu, "menu_button", ("audience",)),
    # Administrator rights here are suggested defaults for this bot, not
    # operations changing actual membership/privileges of a group or user.
    "admin_rights": SettingContract("getMyDefaultAdministratorRights", "setMyDefaultAdministratorRights", dict[str, bool], "rights", ("for_channels",)),
    "webhook": SettingContract("getWebhookInfo", "setWebhook", Webhook, None),
    "features": SettingContract("getMe", "setMySettings", Features, None),
    "profile_photo": SettingContract("getUserProfilePhotos", "setMyProfilePhoto", ProfilePhoto, None),
}
LEGACY_SETTINGS = ("name", "description", "short_description", "commands")


class SettingSelectors(StrictModel):
    language_code: str | None = None
    audience: Literal["default", "all_private_chats", "all_group_chats",
                      "all_chat_administrators", "account_chat"] | None = None
    for_channels: bool | None = None

    def check_selection(self, setting):
        selected = {name for name in SettingSelectors.model_fields if getattr(self, name) is not None}
        allowed = set(SETTINGS[setting].selectors) if setting else {"language_code"}
        if selected - allowed:
            raise ValueError("selector does not apply to this setting")
        if setting == "menu_button" and self.audience not in (None, "default", "account_chat"):
            raise ValueError("menu button requires default or selected private chat")


def known_setting(setting):
    if setting not in SETTINGS:
        raise ValueError("unknown bot setting")
    return setting


def normalize_value(setting, value):
    adapter = TypeAdapter(SETTINGS[setting].value_type)
    parsed = adapter.validate_python(value, strict=True)
    if setting == "admin_rights" and not parsed:
        raise ValueError("provide requested default rights")
    # Canonical values for intent fingerprinting; omitted optional provider
    # fields remain omitted rather than being guessed or reset by us.
    return adapter.dump_python(parsed, mode="json", exclude_unset=True)


def setting_params(req, setting, user_id):
    result = {}
    for name in SETTINGS[setting].selectors:
        value = getattr(req, name)
        if value is None:
            continue
        if name == "audience":
            if setting == "commands":
                result["scope"] = ({"type": "chat", "chat_id": user_id}
                                   if value == "account_chat" else {"type": value})
            elif value == "account_chat":
                result["chat_id"] = user_id
        else:
            result[name] = value
    return result


def feature_values(info):
    # Only primitive public capability flags are projected automatically.
    # Newly observed flags are data, not permission or an executable method.
    return {key: value for key, value in info.items()
            if (type(value) is bool and key.startswith(("can_", "has_", "supports_", "allows_", "needs_")))
            or (key in ("inline_query_placeholder", "callback_query_mode",
                        "inline_feedback_share_denominator") and type(value) in (str, int))}


def verify_adaptive_feature_inputs(value, observed):
    extra = value.keys() - Features.model_fields.keys()
    if any(key not in observed or type(observed[key]) is not bool for key in extra):
        # No arbitrary setter field or invented provider capability.
        raise TelyxError("bot_feature_not_observed")


def read_value(setting, result):
    if setting == "commands":
        if not isinstance(result, list):
            raise TelyxError("unconfirmed_bot_setting")
        projected = []
        for item in result:
            if (not isinstance(item, dict) or not isinstance(item.get("command"), str)
                    or not isinstance(item.get("description"), str)):
                raise TelyxError("unconfirmed_bot_setting")
            if "is_ephemeral" in item and type(item["is_ephemeral"]) is not bool:
                raise TelyxError("unconfirmed_bot_setting")
            projected.append({key:item[key] for key in ("command","description","is_ephemeral") if key in item})
        return projected
    if not isinstance(result, dict):
        raise TelyxError("unconfirmed_bot_setting")
    if setting in LEGACY_SETTINGS:
        if not isinstance(result.get(setting), str):
            raise TelyxError("unconfirmed_bot_setting")
        return result[setting]
    if setting == "profile_photo":
        count, photos = result.get("total_count"), result.get("photos")
        if type(count) is not int or count < 0 or not isinstance(photos, list):
            raise TelyxError("unconfirmed_bot_setting")
        if count == 0:
            if photos:
                raise TelyxError("unconfirmed_bot_setting")
            return {"total_count":0, "current":None}
        if not photos or not isinstance(photos[0], list) or not photos[0]:
            raise TelyxError("unconfirmed_bot_setting")
        sizes = []
        for item in photos[0]:
            if (not isinstance(item,dict) or not isinstance(item.get("file_unique_id"),str)
                    or type(item.get("width")) is not int or type(item.get("height")) is not int):
                raise TelyxError("unconfirmed_bot_setting")
            sizes.append({"identity_sha256":digest(item["file_unique_id"]),
                          "width":item["width"],"height":item["height"]})
        return {"total_count":count, "current":sorted(sizes,key=lambda item:(item["width"],item["height"],item["identity_sha256"]))}
    if setting == "features":
        values = feature_values(result)
        # The native contract omits the placeholder when it uses the default.
        values.setdefault("inline_query_placeholder", "")
        return values
    if setting == "admin_rights":
        if not result or any(type(value) is not bool for value in result.values()):
            raise TelyxError("unconfirmed_bot_setting")
        return result
    if setting == "menu_button":
        # A new provider menu kind stays observable; only the documented
        # executable kinds can be passed to the setter model.
        if not isinstance(result.get("type"), str):
            raise TelyxError("unconfirmed_bot_setting")
        if result["type"] == "web_app":
            try:
                return TypeAdapter(Menu).validate_python(
                    {"type": result["type"], "text": result.get("text"),
                     "web_app": {"url": result["web_app"].get("url")} if isinstance(result.get("web_app"), dict) else None},
                    strict=True).model_dump(mode="json")
            except ValueError:
                raise TelyxError("unconfirmed_bot_setting") from None
        return {"type": result["type"]}
    if (not isinstance(result.get("url"), str)
            or type(result.get("pending_update_count")) is not int
            or result["pending_update_count"] < 0
            or type(result.get("has_custom_certificate")) is not bool
            or any(type(result[key]) is not int for key in
                   ("max_connections", "last_error_date", "last_synchronization_error_date") if key in result)
            or any(type(result[key]) is not str for key in
                   ("ip_address", "last_error_message") if key in result)
            or ("allowed_updates" in result and
                (not isinstance(result["allowed_updates"], list)
                 or any(type(item) is not str for item in result["allowed_updates"])))):
        raise TelyxError("unconfirmed_bot_setting")
    return result


def setter_params(req, user_id):
    contract = SETTINGS[req.setting]
    params = setting_params(req, req.setting, user_id)
    value = req.model_dump()["value"]
    if contract.parameter:
        params[contract.parameter] = value
    elif req.setting == "webhook":
        params.update({key: item for key, item in value.items()
                       if key not in ("use_configured_secret", "certificate") and item is not None})
    else:
        params.update(value)
    return params


def verify_setting(setting, expected, observed):
    if setting=="commands":
        def normalized(items):
            return [{**item,"is_ephemeral":bool(item.get("is_ephemeral"))} for item in items]
        return same_json(normalized(expected),normalized(observed))
    if setting in ("features", "admin_rights"):
        return all(key in observed and same_json(value, observed[key]) for key, value in expected.items())
    if setting == "webhook":
        if not same_json(observed["url"], expected["url"]):
            return False
        if expected.get("certificate") is not None and observed["has_custom_certificate"] is not True:
            return False
        for key in ("max_connections", "ip_address", "allowed_updates"):
            if expected.get(key) is None:
                continue
            if key == "allowed_updates":
                # Telegram treats [] as its documented default subscription;
                # providers may report the effective list rather than [].
                # Verify explicit nonempty selections; report effective state
                # for a default selection without claiming exact list equality.
                actual = observed.get(key)
                if expected[key] == []:
                    if actual is not None and not isinstance(actual, list):
                        return False
                elif not isinstance(actual, list) or set(actual) != set(expected[key]):
                    return False
            elif not same_json(expected[key], observed.get(key)):
                return False
        return True
    if setting == "menu_button":
        return same_json(expected, observed)
    return same_json(expected, observed)


def public_setting(setting, value):
    if setting == "webhook":
        # Webhook paths frequently contain credentials, including tokens
        # with no recognizable format. Report origin, full endpoint digest
        # and delivery evidence, not the secret-bearing route.
        url = value["url"]
        origin = None
        if url:
            try:
                parsed = urlsplit(url)
                host = parsed.hostname
                if host:
                    origin = parsed.scheme + "://" + ("[" + host + "]" if ":" in host else host)
                    if parsed.port is not None:
                        origin += ":" + str(parsed.port)
            except ValueError:
                pass
        projected = {key: value[key] for key in ("pending_update_count", "has_custom_certificate",
                     "ip_address", "last_error_date", "last_synchronization_error_date",
                     "max_connections", "allowed_updates") if key in value}
        error = value.get("last_error_message")
        if isinstance(error, str):
            error = error.replace(url, "[redacted endpoint]") if url else error
            projected["last_error_message"] = re.sub(r"https?://[^\s<>]+", "[redacted endpoint]", error)
        return {**projected, "configured": bool(url), "endpoint_origin": origin,
                "endpoint_digest": digest(url), "secret_readback": "not_exposed_by_provider"}
    if setting == "menu_button":
        return redact_projected_links(value)
    return value
