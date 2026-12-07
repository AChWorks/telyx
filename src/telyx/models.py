# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""One request contract shared by the local API and AI adapters."""
import base64
import binascii
import json
import hashlib
from contextlib import asynccontextmanager
from io import BytesIO
from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Annotated, Literal
from urllib.parse import urlsplit, parse_qs
import re
from inspect import signature
from telethon import types as native_types

from pydantic import ConfigDict, Field, JsonValue, PrivateAttr, field_validator, model_validator, model_serializer
from typing_extensions import TypedDict
from .config import StrictModel, Network, TelyxError, AccountAccess
from .diagnostic import validation_issues
from .artifacts import ArtifactRef, NamedStream, disk_io, hash_stream
from .native_payload import NativePayload, InlinePayload, PayloadButton, LiveLocationFields
from .native_participants import admin_fields, banned_fields
from .native_statistics import CHAT_GRAPHS, MESSAGE_GRAPHS
from .native_bot_membership import ADMIN_FIELDS, PERMISSION_FIELDS, complete_rights
from .predicates import Predicate, evaluate, matches_fields
from .message_content import (TextContent, FormattingEntity, validate_text_spans, LinkPreviewOptions,
                              SingleDeliveryOptions, ReplyDeliveryOptions, PreviewControl, omit_absent_delivery)
from .rich_content import (RichText, RichActionButton, RichBlockCaption, RichWebApp,
                           RichSwitchChat, RichCopyText, RichDisabled)
from .bot_settings import (BotCommand, SETTINGS, SettingSelectors, known_setting, normalize_value)


class AccountScope(StrictModel):
    network: Network
    account: str = Field(min_length=1)


class AccountAccessChange(AccountScope):
    expected: AccountAccess | None
    grant: AccountAccess | None


class OperatorAccountAdd(AccountScope):
    """Private operator transport only; never a delegated/scenario action."""
    expected_registry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    api_file: str = Field(min_length=1)
    session_file: str = Field(min_length=1)
    user_id: int | None = Field(default=None,gt=0)


class OperatorAccountRemove(AccountScope):
    """Exact private local removal; never a provider logout."""
    expected_registry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    desired_registry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class OperatorSessionReplace(AccountScope):
    """Adopt an already authorized session for the same account/network."""
    expected_registry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    desired_registry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_user_id: int | None = Field(gt=0)
    session_file: str = Field(min_length=1)


class OperatorApplicationRemove(StrictModel):
    application: str = Field(min_length=1)
    device: int = Field(ge=0)
    inode: int = Field(gt=0)
    expected_registry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_recovery: str = Field(pattern=r"^[0-9a-f]{64}$")


class ApplicationAssignment(AccountScope):
    api_file: str = Field(min_length=1)


class OperatorApplicationsReassign(StrictModel):
    """Atomically reassign explicitly selected local application references."""
    expected_registry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    desired_registry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    assignments: list[ApplicationAssignment] = Field(min_length=1)

    @model_validator(mode="after")
    def distinct_accounts(self):
        if len({item.account for item in self.assignments}) != len(self.assignments):
            raise ValueError("provide distinct account aliases")
        return self


class Scope(AccountScope):
    target: str = Field(min_length=1)


class Capabilities(StrictModel):
    scope: Scope | None = None
    method: str | None = Field(default=None, min_length=1, description="Exact public method name.")
    query: str | None = Field(default=None, min_length=1, description="Search method names and descriptions by task-related words. Omit for the full inventory.")
    include_schema: bool = False
    provider_types: Literal["entities", "buttons", "media", "document_attributes"] | None = None


class PeerDiscovery(AccountScope):
    limit: int | None = Field(default=None, gt=0)
    folder: int | None = Field(default=None, ge=0)
    after: int | None = None
    query: str | None = Field(default=None, min_length=1)

    @field_validator("after")
    @classmethod
    def valid_cursor(cls, value):
        if value == 0:
            raise ValueError("invalid marked peer cursor")
        return value


class PeerSelector(AccountScope):
    marked_id: int | None = None
    username: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def exact_selector(self):
        if (self.marked_id is None) == (self.username is None):
            raise ValueError("provide exactly one marked peer ID or public username")
        if self.marked_id == 0:
            raise ValueError("marked peer ID cannot be zero")
        if self.username is not None:
            import re
            if not re.fullmatch(r"@?[A-Za-z0-9_]+", self.username):
                raise ValueError("provide a public username, not a phone number or URL")
        return self


class PeerAssociation(AccountScope):
    marked_id: int

    @field_validator("marked_id")
    @classmethod
    def valid_peer(cls, value):
        if value == 0:
            raise ValueError("marked peer ID cannot be zero")
        return value


def normalize_invite(value):
    # A private invite is an opaque provider credential, not a URL to fetch.
    # Accept native hashes and official private-invite links; do not impose
    # a guessed hash length. Telegram validates the actual token.
    value = value.strip()
    if re.match(r"^(?:t\.me|telegram\.me|telegram\.dog)/", value, re.IGNORECASE):
        value = "https://" + value
    if "://" in value:
        url = urlsplit(value)
        if url.scheme == "tg" and url.netloc == "join" and not url.path and not url.fragment:
            query = parse_qs(url.query, keep_blank_values=True)
            values = query.get("invite", [])
            value = values[0] if set(query) == {"invite"} and len(values) == 1 else ""
        else:
            if (url.scheme not in ("http","https") or url.netloc.casefold() not in ("t.me", "telegram.me", "telegram.dog")
                    or url.query or url.fragment):
                raise ValueError("provide a Telegram private invite link or hash")
            path = url.path.strip("/")
            value = path[1:] if path.startswith("+") else path.removeprefix("joinchat/") if path.startswith("joinchat/") else ""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("provide a Telegram private invite link or hash")
    return value


class InviteInspect(AccountScope):
    invite_hash: str = Field(min_length=1, repr=False,
                            description="Private invite hash or official private invite link; never returned in results.",
                            json_schema_extra={"writeOnly": True})

    @field_validator("invite_hash")
    @classmethod
    def normalized(cls, value):
        return normalize_invite(value)


class AccountOperation(AccountScope):
    operation_id: str = Field(min_length=1)


class InviteJoin(InviteInspect, AccountOperation):
    pass


class ProfileUpdate(AccountOperation):
    first_name: str | None = None
    last_name: str | None = None
    about: str | None = None

    @model_validator(mode="after")
    def changed_fields(self):
        if all(getattr(self, name) is None for name in ("first_name","last_name","about")):
            raise ValueError("provide at least one profile field")
        return self


class ContactOperation(AccountOperation):
    marked_id: int = Field(gt=0)


class ContactAdd(ContactOperation):
    first_name: str
    last_name: str = ""


def international_phone(value):
    # Native import accepts international numbers; do not infer a country
    # or impose a guessed phone-length/provider quota.
    if not re.fullmatch(r"\+?[0-9]+", value):
        raise ValueError("provide an international phone number with digits and optional leading +")
    return "+" + value.lstrip("+")


class PhonebookContact(StrictModel):
    phone: str = Field(repr=False, json_schema_extra={"writeOnly": True})
    first_name: str
    last_name: str = ""
    note: TextContent | None = None

    _phone = field_validator("phone")(international_phone)


class OperatorContactsImport(AccountOperation):
    contacts: list[PhonebookContact] = Field(min_length=1, repr=False)

    @model_validator(mode="after")
    def distinct_phones(self):
        if len({row.phone for row in self.contacts}) != len(self.contacts):
            raise ValueError("select distinct phonebook entries")
        return self


class OperatorContactsRemove(AccountOperation):
    phones: list[str] = Field(min_length=1, repr=False)

    @field_validator("phones")
    @classmethod
    def distinct_phones(cls, values):
        phones = [international_phone(value) for value in values]
        if len(set(phones)) != len(phones):
            raise ValueError("select distinct phonebook entries")
        return phones


class OperatorContactsExportAbort(AccountOperation):
    export_operation_id: str = Field(min_length=1)

    @model_validator(mode="after")
    def distinct_operation(self):
        if self.operation_id == self.export_operation_id:
            raise ValueError("use a distinct recovery operation ID")
        return self


class OperatorContactsArtifact(AccountScope):
    artifact: ArtifactRef


class ChatCreate(AccountOperation):
    kind: Literal["basic_group","supergroup","broadcast","forum"]
    title: str = Field(min_length=1)
    about: str | None = None
    initial_member_ids: list[int] = Field(default_factory=list)

    @model_validator(mode="after")
    def native_creation_shape(self):
        if any(value <= 0 for value in self.initial_member_ids) or len(set(self.initial_member_ids)) != len(self.initial_member_ids):
            raise ValueError("initial members must be distinct positive user IDs")
        if self.kind == "basic_group":
            if not self.initial_member_ids or self.about is not None:
                raise ValueError("basic group creation requires initial members; set description separately")
        elif self.initial_member_ids:
            raise ValueError("channel/supergroup creation does not accept initial members; use participant invitation")
        return self


class PeerHistory(PeerAssociation):
    limit: int = Field(default=20, gt=0)
    before_id: int | None = Field(default=None, gt=0)


class History(Scope):
    limit: int = Field(default=20, gt=0)
    before_id: int | None = Field(default=None, gt=0)
    topic_id: int | None = Field(default=None,gt=0)
    thread_peer_id: int | None = Field(default=None,gt=0)

    @model_validator(mode="after")
    def distinct_context(self):
        if self.topic_id is not None and self.thread_peer_id is not None:
            raise ValueError("select a forum topic or a monoforum user thread")
        return self

    @model_serializer(mode="wrap")
    def compatible_topic(self,handler):
        result=handler(self)
        for key in ("topic_id","thread_peer_id"):
            if result.get(key) is None:
                result.pop(key,None)
        return result


class AccountEvents(AccountScope):
    after: int = Field(default=0, ge=0)
    limit: int = Field(default=100, gt=0)


class Events(Scope, AccountEvents):
    pass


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


class AccountWaitEvent(AccountScope, WaitArgs):
    pass


class WaitEvent(Scope, WaitArgs):
    pass


class Operation(Scope, AccountOperation):
    pass


class FolderOperation(AccountOperation):
    folder_id: int = Field(gt=0)


class FolderSet(FolderOperation):
    title: str | None = Field(default=None,min_length=1)
    title_entities: list[FormattingEntity] | None = None
    pinned_peer_ids: list[int] | None = None
    include_peer_ids: list[int] | None = None
    exclude_peer_ids: list[int] | None = None
    contacts: bool | None = None
    non_contacts: bool | None = None
    groups: bool | None = None
    broadcasts: bool | None = None
    bots: bool | None = None
    exclude_muted: bool | None = None
    exclude_read: bool | None = None
    exclude_archived: bool | None = None
    title_noanimate: bool | None = None
    emoticon: str | None = None
    color: int | None = None

    @model_validator(mode="after")
    def explicit_fields(self):
        if all(getattr(self,key) is None for key in type(self).model_fields
               if key not in FolderOperation.model_fields):
            raise ValueError("provide at least one folder field")
        for ids in (self.pinned_peer_ids,self.include_peer_ids,self.exclude_peer_ids):
            if ids is not None and (0 in ids or len(set(ids))!=len(ids)):
                raise ValueError("provide distinct nonzero marked peer IDs")
        if self.title is not None:
            validate_text_spans(self.title,self.title_entities)
        return self


class FolderOrder(AccountOperation):
    folder_ids: list[int]

    @field_validator("folder_ids")
    @classmethod
    def unique_ids(cls,value):
        if any(i<0 for i in value) or len(set(value))!=len(value):
            raise ValueError("provide distinct native folder IDs")
        return value


class FolderTags(AccountOperation):
    enabled: bool


def normalize_folder_invite(value):
    value=value.strip()
    if re.match(r"^(?:t\.me|telegram\.me|telegram\.dog)/",value,re.IGNORECASE):
        value="https://"+value
    if "://" in value:
        url=urlsplit(value)
        if url.scheme=="tg" and url.netloc=="addlist" and not url.path and not url.fragment:
            query=parse_qs(url.query,keep_blank_values=True)
            values=query.get("slug",[])
            value=values[0] if set(query)=={"slug"} and len(values)==1 else ""
        elif (url.scheme in ("http","https") and url.netloc.casefold() in
              ("t.me","telegram.me","telegram.dog") and not url.query and not url.fragment
              and url.path.startswith("/addlist/")):
            value=url.path.removeprefix("/addlist/").strip("/")
        else:
            value=""
    if not re.fullmatch(r"[A-Za-z0-9_-]+",value):
        raise ValueError("provide a native shared-folder invite slug or link")
    return value


def validate_folder_peers(ids):
    from .peers import peer_namespace
    if ids is not None:
        if len(set(ids))!=len(ids):
            raise ValueError("provide distinct marked peer IDs")
        for mid in ids:
            try:
                if peer_namespace(mid)=="user":
                    raise ValueError("shared folders accept group/channel peers")
            except TelyxError:
                raise ValueError("provide valid marked peer IDs") from None
    return ids


class FolderSelection(AccountScope):
    folder_id: int = Field(gt=0)


class FolderInviteInspect(AccountScope):
    invite_slug: str = Field(min_length=1,repr=False,json_schema_extra={"writeOnly":True})

    @field_validator("invite_slug")
    @classmethod
    def normalize_slug(cls,value):
        return normalize_folder_invite(value)


class FolderInviteJoin(FolderInviteInspect,AccountOperation):
    peer_ids: list[int] = Field(min_length=1)

    _native_peers=field_validator("peer_ids")(validate_folder_peers)


class FolderInviteJoinReference(AccountOperation):
    source_account: str = Field(min_length=1)
    source_folder_id: int = Field(gt=0)
    invite_ref: str = Field(pattern=r"^[a-f0-9]{64}$")
    peer_ids: list[int] = Field(min_length=1)

    _native_peers=field_validator("peer_ids")(validate_folder_peers)


class FolderInviteReference(FolderSelection):
    invite_ref: str = Field(pattern=r"^[a-f0-9]{64}$")


class FolderInviteExport(FolderOperation):
    title: str = ""
    peer_ids: list[int] = Field(min_length=1)

    _native_peers=field_validator("peer_ids")(validate_folder_peers)


class FolderInviteEdit(FolderInviteReference,AccountOperation):
    title: str | None = None
    peer_ids: list[int] | None = None

    _native_peers=field_validator("peer_ids")(validate_folder_peers)

    @model_validator(mode="after")
    def explicit_patch(self):
        if self.title is None and self.peer_ids is None:
            raise ValueError("provide a title or peer selection")
        return self


class FolderInviteDelete(FolderInviteReference,AccountOperation):
    pass


class FolderLeave(FolderOperation):
    peer_ids: list[int]

    _native_peers=field_validator("peer_ids")(validate_folder_peers)


class FolderUpdatesJoin(FolderLeave):
    peer_ids: list[int] = Field(min_length=1)


class BlockList(AccountScope):
    kind: Literal["main","stories"] = "main"
    offset: int = Field(default=0,ge=0)
    limit: int = Field(default=50,gt=0)


class BlockRead(AccountScope):
    marked_id: int
    kind: Literal["main","stories"] = "main"

    @field_validator("marked_id")
    @classmethod
    def native_identity(cls,value):
        from .peers import peer_namespace
        try:
            peer_namespace(value)
        except TelyxError:
            raise ValueError("provide a valid marked peer ID") from None
        return value


class BlockSet(BlockRead,AccountOperation):
    blocked: bool


NotificationCategory = Literal["users","chats","broadcasts"]
NotificationSoundChoice = Literal["default","none","inherit"] | Annotated[int,Field(ge=-(2**63),le=2**63-1)]


class NotificationPatch(TypedDict,total=False):
    __pydantic_config__ = ConfigDict(extra="forbid",strict=True)
    show_previews: bool
    silent: bool
    mute_until: str
    stories_muted: bool
    stories_hide_sender: bool
    sound: NotificationSoundChoice
    stories_sound: NotificationSoundChoice


def validate_notification_patch(values):
    if not isinstance(values,dict) or not values or set(values)-NotificationPatch.__annotations__.keys():
        raise ValueError("provide an explicit native notification patch")
    for key,value in values.items():
        if key=="mute_until":
            if not isinstance(value,str):
                raise ValueError("mute_until is off, forever or an aware timestamp")
            if value not in ("off","forever"):
                values[key]=utc_stamp(value)
        elif key in ("sound","stories_sound"):
            if not (type(value) is int and value!=0 and -(2**63)<=value<2**63
                    or isinstance(value,str) and value in ("default","none","inherit")):
                raise ValueError("select default, none, inherit or a native saved ringtone ID")
        elif type(value) is not bool:
            raise ValueError("notification flag requires a boolean")


PrivacyKeyName = Literal["status_timestamp","chat_invite","phone_call","phone_p2p",
    "forwards","profile_photo","phone_number","added_by_phone","voice_messages",
    "about","birthday","star_gifts_auto_save","no_paid_messages","saved_music"]


class PrivacyRule(StrictModel):
    kind: Literal["allow_all","disallow_all","allow_contacts","disallow_contacts",
                  "allow_users","disallow_users","allow_chat_participants","disallow_chat_participants",
                  "allow_close_friends","allow_premium","allow_bots","disallow_bots"]
    peer_ids: list[int] | None = None

    @model_validator(mode="after")
    def native_shape(self):
        from .peers import peer_namespace
        vector=self.kind.endswith(("_users","_chat_participants"))
        if vector != (self.peer_ids is not None):
            raise ValueError("explicit peer_ids required only for native exception vectors")
        if self.peer_ids is not None:
            if len(set(self.peer_ids))!=len(self.peer_ids):
                raise ValueError("provide distinct marked peer IDs")
            for mid in self.peer_ids:
                try:
                    namespace=peer_namespace(mid)
                except TelyxError:
                    raise ValueError("provide valid marked peer IDs") from None
                if (namespace=="user")!=self.kind.endswith("_users"):
                    raise ValueError("native privacy exception namespace mismatch")
        return self


class PrivacyRead(AccountScope):
    key: PrivacyKeyName


class PrivacySet(PrivacyRead,AccountOperation):
    rules: list[PrivacyRule]


class GlobalPrivacySet(AccountOperation):
    archive_and_mute_new_noncontact_peers: bool | None = None
    keep_archived_unmuted: bool | None = None
    keep_archived_folders: bool | None = None
    hide_read_marks: bool | None = None
    new_noncontact_peers_require_premium: bool | None = None
    display_gifts_button: bool | None = None
    noncontact_peers_paid_stars: int | None = Field(default=None,ge=0)
    disallowed_gifts: dict[Literal["disallow_unlimited_stargifts","disallow_limited_stargifts",
        "disallow_unique_stargifts","disallow_premium_gifts","disallow_stargifts_from_channels"],bool] | None = None

    @model_validator(mode="after")
    def patch(self):
        if not any(getattr(self,k) is not None for k in type(self).model_fields
                   if k not in AccountOperation.model_fields):
            raise ValueError("provide an explicit global privacy patch")
        return self


class AccountNotificationRead(AccountScope):
    category: NotificationCategory


class AccountNotificationSet(AccountNotificationRead,AccountOperation):
    value: NotificationPatch

    @model_validator(mode="after")
    def patch(self):
        validate_notification_patch(self.value)
        return self


class AccountNotificationExceptions(AccountScope):
    category: NotificationCategory | None = None
    compare_sound: bool = True
    compare_stories: bool = True


class AutoDownloadPatch(TypedDict,total=False):
    __pydantic_config__ = ConfigDict(extra="forbid",strict=True)
    disabled: bool
    video_preload_large: bool
    audio_preload_next: bool
    phonecalls_less_data: bool
    stories_preload: bool
    photo_size_max: Annotated[int,Field(ge=0,le=2**31-1)]
    video_size_max: Annotated[int,Field(ge=0,le=2**63-1)]
    file_size_max: Annotated[int,Field(ge=0,le=2**63-1)]
    video_upload_maxbitrate: Annotated[int,Field(ge=0,le=2**31-1)]
    small_queue_active_operations_max: Annotated[int,Field(ge=0,le=2**31-1)]
    large_queue_active_operations_max: Annotated[int,Field(ge=0,le=2**31-1)]


class AccountAutoDownloadSet(AccountOperation):
    preset: Literal["low","medium","high"]
    value: AutoDownloadPatch

    @model_validator(mode="after")
    def nonempty_patch(self):
        if not self.value:
            raise ValueError("provide at least one native autodownload setting")
        return self


class AccountStatusSet(AccountOperation):
    offline: bool


class StarsTransactions(AccountScope):
    offset: str = ""
    limit: int = Field(default=50, gt=0)
    direction: Literal["all","inbound","outbound"] = "all"
    ascending: bool = False


class StarGiftsInventory(AccountScope):
    offset: str = ""
    limit: int = Field(default=50, gt=0, lt=2**31)


class StarsSubscriptions(AccountScope):
    offset: str = ""
    missing_balance: bool = False


class AutoSavePatch(StrictModel):
    photos: bool | None = None
    videos: bool | None = None
    video_max_size: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def changed_fields(self):
        if all(getattr(self,name) is None for name in ("photos","videos","video_max_size")):
            raise ValueError("provide at least one native autosave setting")
        return self


class AccountAutoSaveSet(AccountOperation):
    category: Literal["users","chats","broadcasts"] | None = None
    marked_id: int | None = None
    value: AutoSavePatch

    @model_validator(mode="after")
    def exact_selector(self):
        if (self.category is None)==(self.marked_id is None) or self.marked_id==0:
            raise ValueError("provide one category or exact marked peer ID")
        return self


class BusinessChatLinkReference(AccountScope):
    link_ref: str = Field(pattern=r"^[0-9a-f]{64}$")


class BusinessChatLinkCreate(AccountOperation):
    title: str = ""
    text: str
    entities: list[FormattingEntity] | None = None

    @model_validator(mode="after")
    def text_ranges(self):
        validate_text_spans(self.text,self.entities)
        return self


class BusinessChatLinkEdit(BusinessChatLinkCreate,BusinessChatLinkReference):
    pass


class BusinessChatLinkDelete(BusinessChatLinkReference,AccountOperation):
    pass


class ContactRequirements(AccountScope):
    peer_ids: list[Annotated[int,Field(gt=0,le=2**63-1)]] = Field(min_length=1)

    @field_validator("peer_ids")
    @classmethod
    def distinct_users(cls,value):
        if len(set(value))!=len(value):
            raise ValueError("provide distinct native user IDs")
        return value


class PrivateDialogConfigure(Operation):
    field: Literal["translations_disabled","ttl_period"]
    value: bool | int

    @model_validator(mode="after")
    def native_value(self):
        if self.field=="translations_disabled":
            if type(self.value) is not bool:
                raise ValueError("translation popup setting requires a boolean")
        elif type(self.value) is not int or not 0<=self.value<=2**31-1:
            raise ValueError("provide a nonnegative native TTL in seconds")
        return self


class ContentPolicySet(AccountOperation):
    sensitive_enabled: bool


class ThemeFormat(AccountScope):
    format: str = Field(min_length=1, description="Native Telegram theme format of the intended client.")


class AppearanceSelector(StrictModel):
    id: Annotated[int, Field(ge=-(2**63), le=2**63-1)] | None = None
    slug: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def explicit_selector(self):
        if (self.id is None) == (self.slug is None):
            raise ValueError("provide an exact native ID or slug")
        return self


class CloudThemeSet(ThemeFormat, AccountOperation):
    theme: AppearanceSelector
    saved: bool


class WallpaperSettings(StrictModel):
    # Bounds reflect the actual signed TL int encoding, not a policy quota.
    blur: bool | None = None
    motion: bool | None = None
    background_color: Annotated[int, Field(ge=-(2**31), le=2**31-1)] | None = None
    second_background_color: Annotated[int, Field(ge=-(2**31), le=2**31-1)] | None = None
    third_background_color: Annotated[int, Field(ge=-(2**31), le=2**31-1)] | None = None
    fourth_background_color: Annotated[int, Field(ge=-(2**31), le=2**31-1)] | None = None
    intensity: Annotated[int, Field(ge=-(2**31), le=2**31-1)] | None = None
    rotation: Annotated[int, Field(ge=-(2**31), le=2**31-1)] | None = None
    emoticon: str | None = None

    @model_serializer(mode="wrap")
    def patch_fields(self, handler):
        # Omitted and explicitly cleared fields have different effects.
        # Preserve that distinction in operation fingerprints and intents.
        return {key: value for key, value in handler(self).items()
                if key in self.model_fields_set}


class CloudWallpaperSet(AccountOperation):
    wallpaper: AppearanceSelector
    saved: bool
    settings: WallpaperSettings | None = None


class DialogThemeSet(Operation):
    emoticon: str | None = Field(description="Native emoji-based theme; null clears.")


class DialogWallpaperSet(Operation):
    action: Literal["set", "clear", "revert"]
    wallpaper: AppearanceSelector | None = None
    settings: WallpaperSettings | None = None

    @model_validator(mode="after")
    def explicit_effect(self):
        if self.action == "set":
            if self.wallpaper is None:
                raise ValueError("provide a wallpaper selector; id=0 for a custom fill")
        elif self.wallpaper is not None or self.settings is not None:
            raise ValueError("clear/revert has no wallpaper selection")
        return self


class AccountPreferenceRead(AccountScope):
    field: Literal["contact_signup_silent","default_history_ttl_seconds",
                   "account_ttl_days","authorization_ttl_days"]


class AccountPreferenceSet(AccountPreferenceRead,AccountOperation):
    value: bool | int

    @model_validator(mode="after")
    def native_shape(self):
        if self.field=="contact_signup_silent":
            if type(self.value) is not bool:
                raise ValueError("provide a boolean")
        elif type(self.value) is not int or self.value<0:
            raise ValueError("provide a nonnegative native duration")
        return self


def account_username(value):
    name=value.removeprefix("@")
    if name and not re.fullmatch(r"[A-Za-z0-9_]+",name):
        raise ValueError("provide a public username")
    return name


AuthorizationKind = Literal["session","web","passkey"]


class AuthorizationList(AccountScope):
    kind: AuthorizationKind


class AuthorizationRevoke(AccountOperation):
    kind: AuthorizationKind
    authorization_ref: str = Field(pattern=r"^[0-9a-f]{64}$")


class OperatorSessionLogout(AccountOperation):
    """Private owner transport; not part of delegated or scenario actions."""
    authorization_ref: str = Field(pattern=r"^[0-9a-f]{64}$")



class AuthorizationSet(AccountOperation):
    authorization_ref: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmed: Literal[True] | None = None
    encrypted_requests_disabled: bool | None = None
    call_requests_disabled: bool | None = None

    @model_validator(mode="after")
    def explicit_patch(self):
        if all(getattr(self,name) is None for name in
               ("confirmed","encrypted_requests_disabled","call_requests_disabled")):
            raise ValueError("provide an explicit authorization patch")
        return self


def required_username(value):
    result=account_username(value)
    if not result:
        raise ValueError("provide a username")
    return result


def username_order(value):
    result=[account_username(name) for name in value]
    if any(not name for name in result) or len({name.casefold() for name in result})!=len(result):
        raise ValueError("provide distinct nonempty usernames")
    return result


class UsernameCheck(AccountScope):
    username: str = Field(min_length=1)
    _name=field_validator("username")(required_username)


class UsernameSet(AccountOperation):
    username: str
    _name=field_validator("username")(account_username)


class UsernameToggle(UsernameCheck,AccountOperation):
    active: bool


class UsernameOrder(AccountOperation):
    order: list[str]

    _order=field_validator("order")(username_order)


class CloseFriendsSet(AccountOperation):
    peer_ids: list[int]

    @field_validator("peer_ids")
    @classmethod
    def native_users(cls,value):
        if any(mid<=0 for mid in value) or len(set(value))!=len(value):
            raise ValueError("provide distinct positive user IDs")
        return value


class DialogConfigure(Operation):
    field: Literal["archived","pinned","unread_mark","notifications"]
    value: bool | NotificationPatch

    @model_validator(mode="after")
    def native_patch(self):
        if self.field!="notifications":
            if type(self.value) is not bool:
                raise ValueError("provide a boolean")
        else:
            validate_notification_patch(self.value)
        return self


class DialogReadHistory(Operation):
    max_id: int | None = Field(default=None,gt=0,
        description="Mark through this message ID; omitted uses the observed latest message, not future messages.")


class DialogAlertsRead(Operation):
    kind: Literal["mentions","reactions","poll_votes"]


class TopicAlertsRead(DialogAlertsRead):
    topic_id: int = Field(gt=0)


class DialogDraft(Operation):
    text: str
    entities: list[FormattingEntity] | None = None
    reply_to: int | None = Field(default=None,gt=0)
    no_webpage: bool = False

    @model_validator(mode="after")
    def text_ranges(self):
        validate_text_spans(self.text,self.entities)
        return self


class ChatConfigure(Operation):
    field: Literal["title","about","username","no_forwards","join_to_send",
                   "join_request","hidden_prehistory","participants_hidden",
                   "slowmode_seconds","ttl_period","signatures","forum","default_restrictions",
                   "antispam","autotranslation","view_forum_as_messages","boosts_unrestrict","translations_disabled"]
    value: str | bool | int | dict[str,bool]

    @model_validator(mode="after")
    def native_value(self):
        field,value=self.field,self.value
        if field in ("title","about","username"):
            if type(value) is not str or (field=="title" and not value):
                raise ValueError("provide a text value; title cannot be empty")
        elif field in ("slowmode_seconds","ttl_period","boosts_unrestrict"):
            if type(value) is not int or value<0:
                raise ValueError("provide nonnegative seconds; zero disables")
        elif field in ("signatures","forum","default_restrictions"):
            keys={"signatures":{"enabled","profiles"},"forum":{"enabled","tabs"},
                  "default_restrictions":set(banned_fields())}[field]
            if not isinstance(value,dict) or not value or set(value)-keys:
                raise ValueError("provide an explicit patch of supported native fields")
        elif type(value) is not bool:
            raise ValueError("provide a boolean")
        return self


class ChatUsernameCheck(Scope):
    username: str = Field(min_length=1)
    _name=field_validator("username")(required_username)


class ChatUsernameToggle(ChatUsernameCheck,Operation):
    active: bool


class ChatUsernameOrder(Operation):
    order: list[str]
    _order=field_validator("order")(username_order)


class ChatPhotoHistory(Scope):
    limit: int = Field(default=50,gt=0)
    before_id: int | None = Field(default=None,gt=0)


class ChatPhotoSelect(Operation):
    message_id: int = Field(gt=0,description="Exact same-chat photo service message.")


class ChatPhotoClear(Operation):
    photo_id: int | None = Field(default=None,description="Optional compare-and-clear of the selected current native photo.")

    @field_validator("photo_id")
    @classmethod
    def valid_photo_id(cls,value):
        if value==0:
            raise ValueError("invalid native photo ID")
        return value


class ChatReactionChoice(StrictModel):
    kind: Literal["emoji","custom_emoji"]
    emoji: str | None = Field(default=None,min_length=1)
    document_id: int | None = Field(default=None,gt=0)

    @model_validator(mode="after")
    def exact_kind(self):
        if self.kind=="emoji":
            valid=self.emoji is not None and self.document_id is None
        else:
            valid=self.document_id is not None and self.emoji is None
        if not valid:
            raise ValueError("select the corresponding native reaction value")
        return self


def distinct_reaction_choices(value):
    keys=[(item.kind,item.emoji,item.document_id) for item in value]
    if len(set(keys))!=len(keys):
        raise ValueError("select distinct native reactions")
    return value


class AccountDefaultReactionSet(AccountOperation):
    reaction: ChatReactionChoice


class ReactionNotificationPatch(TypedDict,total=False):
    __pydantic_config__ = ConfigDict(extra="forbid",strict=True)
    messages: Literal["all","contacts","off"]
    stories: Literal["all","contacts","off"]
    poll_votes: Literal["all","contacts","off"]
    sound: Literal["default","none"] | Annotated[int,Field(ge=-(2**63),le=2**63-1)]
    show_previews: bool


class AccountReactionNotificationSet(AccountOperation):
    value: ReactionNotificationPatch

    @field_validator("value")
    @classmethod
    def explicit_patch(cls,value):
        if not value:
            raise ValueError("provide an explicit native reaction notification patch")
        return value


TopPeerCategory = Literal["correspondents","bots_pm","bots_inline","phone_calls",
                          "forward_users","forward_chats","groups","channels",
                          "bots_app","bots_guestchat"]


class TopPeersRead(AccountScope):
    category: TopPeerCategory
    offset: int = Field(default=0,ge=0,le=2**31-1)
    limit: int = Field(default=100,gt=0,le=2**31-1)


class TopPeersSet(AccountOperation):
    enabled: bool


def valid_marked_peer(value):
    from .peers import peer_namespace
    try:
        peer_namespace(value)
    except TelyxError:
        raise ValueError("provide a valid marked peer ID") from None
    return value


class TopPeerReset(AccountOperation):
    category: TopPeerCategory
    marked_id: int

    _native_peer=field_validator("marked_id")(valid_marked_peer)


class ContactNoteRead(AccountScope):
    marked_id: int = Field(gt=0)


class ContactNoteSet(ContactNoteRead,AccountOperation):
    text: str
    entities: list[FormattingEntity] = Field(default_factory=list)

    @model_validator(mode="after")
    def note_entities(self):
        validate_text_spans(self.text,self.entities)
        return self


class ChatReactionPolicy(StrictModel):
    mode: Literal["none","all","some"]
    allow_custom: bool | None = None
    reactions: list[ChatReactionChoice] | None = None

    @model_validator(mode="after")
    def native_policy(self):
        if self.mode=="some":
            if not self.reactions or self.allow_custom is not None:
                raise ValueError("select explicit distinct reactions for some")
            keys=[(item.kind,item.emoji,item.document_id) for item in self.reactions]
            if len(set(keys))!=len(keys):
                raise ValueError("duplicate reaction")
        elif self.reactions is not None or (self.mode=="none" and self.allow_custom is not None):
            raise ValueError("reaction values belong to some; allow_custom belongs to all")
        return self


class ChatReactionsSet(Operation):
    policy: ChatReactionPolicy | None = None
    reactions_limit: int | None = Field(default=None,ge=0)
    paid_enabled: bool | None = None

    @model_validator(mode="after")
    def native_patch(self):
        if self.policy is None and self.reactions_limit is None and self.paid_enabled is None:
            raise ValueError("provide at least one reaction setting")
        return self


class ChatConvert(Operation):
    kind: Literal["supergroup","gigagroup"]


class ChatDiscussionSet(Operation):
    group_id: int | None = Field(description="Exact marked supergroup ID; null unlinks the selected broadcast.")

    @field_validator("group_id")
    @classmethod
    def native_group(cls,value):
        if value is not None:
            from .peers import peer_namespace
            try:
                valid=peer_namespace(value)=="channel"
            except TelyxError:
                valid=False
            if not valid:
                raise ValueError("provide a marked channel-namespace supergroup ID")
        return value


class ChatDirectMessagesSet(Operation):
    enabled: bool
    price_stars: int = Field(ge=0)


class MonoforumList(Scope):
    offset: int = Field(default=0,ge=0)
    limit: int = Field(default=50,gt=0)


class MonoforumRead(Scope):
    thread_peer_id: int = Field(gt=0)


class MonoforumHistory(MonoforumRead):
    limit: int = Field(default=20,gt=0)
    before_id: int | None = Field(default=None,gt=0)


class MonoforumReactionsRead(Operation):
    thread_peer_id: int = Field(gt=0)


class MonoforumReadHistory(Operation):
    thread_peer_id: int = Field(gt=0)
    max_id: int | None = Field(default=None,gt=0)


class CommunityCreate(Operation):
    title: str = Field(min_length=1)
    about: str | None = None
    hidden: bool = False


class CommunityConfigure(Operation):
    field: Literal["title","about","manage_linked_peers_admin_only"]
    value: str | bool

    @model_validator(mode="after")
    def native_shape(self):
        if self.field=="manage_linked_peers_admin_only":
            if type(self.value) is not bool:
                raise ValueError("provide a boolean")
        elif not isinstance(self.value,str) or (self.field=="title" and not self.value):
            raise ValueError("provide native title/about text")
        return self


class CommunityCollapsedSet(Operation):
    collapsed: bool


class CommunityLinkRequests(Scope):
    offset: int = Field(default=0,ge=0)
    limit: int = Field(default=50,gt=0)


class CommunityPeerOperation(Operation):
    marked_id: int

    @field_validator("marked_id")
    @classmethod
    def native_peer(cls,value):
        from .peers import peer_namespace
        try:
            peer_namespace(value)
        except TelyxError:
            raise ValueError("provide a valid marked peer ID") from None
        return value


class CommunityLinkSet(CommunityPeerOperation):
    state: Literal["visible","hidden","deleted"]


class CommunityRequestDecide(CommunityPeerOperation):
    approve: bool


class CommunityParticipantChats(Scope):
    participant_id: int

    @field_validator("participant_id")
    @classmethod
    def native_subject(cls,value):
        from .peers import peer_namespace
        try:
            peer_namespace(value)
        except TelyxError:
            raise ValueError("provide a valid marked participant ID") from None
        return value


class CommunityBanSet(CommunityParticipantChats,Operation):
    banned: bool


class CommunityRequestsDecide(Operation):
    approve: bool


class TopicList(Scope):
    query: str | None = None
    offset: int = Field(default=0,ge=0)
    limit: int = Field(default=50,gt=0)


class TopicRead(Scope):
    topic_id: int = Field(gt=0)


class TopicCreate(Operation):
    title: str = Field(min_length=1)
    icon_color: int | None = None
    icon_emoji_id: int | None = Field(default=None,ge=0)


class TopicOperation(Operation):
    topic_id: int = Field(gt=0)


class TopicEdit(TopicOperation):
    title: str | None = Field(default=None,min_length=1)
    icon_emoji_id: int | None = Field(default=None,ge=0)
    closed: bool | None = None
    hidden: bool | None = None

    @model_validator(mode="after")
    def explicit_patch(self):
        if all(getattr(self,name) is None for name in ("title","icon_emoji_id","closed","hidden")):
            raise ValueError("provide at least one topic field")
        return self


class TopicPin(TopicOperation):
    pinned: bool


class TopicNotifications(TopicOperation):
    notifications: NotificationPatch

    @model_validator(mode="after")
    def native_patch(self):
        validate_notification_patch(self.notifications)
        return self


class MonoforumDraft(DialogDraft):
    thread_peer_id: int = Field(gt=0)


class MonoforumUnread(Operation):
    thread_peer_id: int = Field(gt=0)
    unread: bool


class TopicDraft(DialogDraft):
    topic_id: int = Field(gt=0)


class TopicReadHistory(DialogReadHistory):
    topic_id: int = Field(gt=0)


class InviteAdminSettings(StrictModel):
    title: str | None = None
    request_needed: bool | None = None
    usage_limit: int | None = Field(default=None, ge=0)
    expires_at: str | None = Field(default=None, description="Timezone-aware timestamp, or never to remove expiry.")

    @field_validator("expires_at")
    @classmethod
    def normalized_expiry(cls, value):
        return value if value in (None,"never") else utc_stamp(value)


class InviteAdminSelection(Scope):
    admin_id: int | None = Field(default=None, gt=0)
    revoked: bool = False


class InviteAdminList(InviteAdminSelection):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, gt=0)


class InviteAdminReference(InviteAdminSelection):
    invite_ref: str = Field(pattern=r"^[a-f0-9]{64}$")


class InviteAdminImporters(InviteAdminReference):
    mode: Literal["joined","pending","expired_subscription"] = "joined"
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, gt=0)


class InviteAdminDelete(Operation, InviteAdminReference):
    revoked: Literal[True] = True


class InviteAdminClearRevoked(Operation, InviteAdminSelection):
    revoked: Literal[True] = True


class InviteJoinReference(AccountOperation):
    source_account: str = Field(min_length=1)
    source_target: str = Field(min_length=1)
    invite_ref: str = Field(pattern=r"^[a-f0-9]{64}$")
    admin_id: int | None = Field(default=None,gt=0)


class InviteAdminCreate(Operation, InviteAdminSettings):
    pass


class InviteAdminEdit(Operation, InviteAdminReference, InviteAdminSettings):
    @model_validator(mode="after")
    def nonempty_patch(self):
        if all(getattr(self,key) is None for key in InviteAdminSettings.model_fields):
            raise ValueError("provide at least one explicit invite setting")
        return self


class InviteAdminRevoke(Operation, InviteAdminReference):
    pass


class ParticipantRead(Scope):
    participant_id: int

    @field_validator("participant_id")
    @classmethod
    def valid_participant(cls, value):
        if value == 0:
            raise ValueError("provide a nonzero marked participant ID")
        return value


class ParticipantList(Scope):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, gt=0)
    mode: Literal["recent","admins","search","restricted","kicked"] = "recent"
    query: str | None = None

    @model_validator(mode="after")
    def query_filter(self):
        if self.query is not None and self.mode not in ("search","restricted","kicked"):
            raise ValueError("select a native search filter when providing a query")
        return self


AdminLogFilter = Literal[tuple(signature(native_types.ChannelAdminLogEventsFilter).parameters)]


class ChatAdminLogList(Scope):
    query: str | None = None
    before_id: int | None = Field(default=None, gt=0, le=2**63-1)
    after_id: int | None = Field(default=None, gt=0, le=2**63-1)
    limit: int = Field(default=50, gt=0)
    filters: list[AdminLogFilter] | None = Field(default=None, min_length=1,
        description="Select native admin-log event filter flags.")
    admin_ids: list[int] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def native_selection(self):
        if self.before_id is not None and self.after_id is not None and self.before_id <= self.after_id:
            raise ValueError("before_id must be greater than after_id")
        if self.filters is not None and len(set(self.filters)) != len(self.filters):
            raise ValueError("select distinct native admin-log filters")
        if self.admin_ids is not None and (any(mid <= 0 for mid in self.admin_ids)
                or len(set(self.admin_ids)) != len(self.admin_ids)):
            raise ValueError("select distinct positive administrator user IDs")
        return self


ChatStatisticsGraph = Literal[CHAT_GRAPHS]
MessageStatisticsGraph = Literal[MESSAGE_GRAPHS]


class StatisticsZoom(StrictModel):
    graph: Literal[tuple(dict.fromkeys(CHAT_GRAPHS + MESSAGE_GRAPHS))]
    x: int = Field(ge=-(2**63), le=2**63-1, description="Exact native graph x coordinate.")


class StatisticsSelection(Scope):
    dark: bool = False
    load_async: bool = True
    zoom_points: list[StatisticsZoom] = Field(default_factory=list)

    @model_validator(mode="after")
    def native_graph_selection(self):
        names = self.graph_names
        if names is not None and len(set(names)) != len(names):
            raise ValueError("select distinct graph names")
        points = [(point.graph, point.x) for point in self.zoom_points]
        if len(set(points)) != len(points):
            raise ValueError("select distinct zoom points")
        available = names if names is not None else self.allowed_graphs()
        if any(name not in available for name, _ in points):
            raise ValueError("zoom points must select requested native graphs")
        return self


class ChatStatisticsRead(StatisticsSelection):
    graph_names: list[ChatStatisticsGraph] | None = None

    def allowed_graphs(self):
        return CHAT_GRAPHS


class MessageStatisticsRead(StatisticsSelection):
    message_id: int = Field(gt=0, le=2**31-1)
    graph_names: list[MessageStatisticsGraph] | None = None

    def allowed_graphs(self):
        return MESSAGE_GRAPHS


class ParticipantRequestList(Scope):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, gt=0)


class ParticipantAdmin(Operation):
    participant_id: int = Field(gt=0)
    is_admin: bool
    rights: dict[str,bool] | None = Field(default=None,
        description="Patch named rights supported by the installed native schema; omitted rights are preserved.",
        json_schema_extra={"propertyNames":{"enum":list(admin_fields())}})
    rank: str | None = None

    @model_validator(mode="after")
    def exact_rights(self):
        if self.rights is not None and set(self.rights)-set(admin_fields()):
            raise ValueError("unsupported native administrator right")
        if not self.is_admin and (self.rank or any((self.rights or {}).values())):
            raise ValueError("demotion cannot simultaneously grant administrator rights or rank")
        return self


class ParticipantMutation(Operation):
    participant_id: int = Field(gt=0)


class ParticipantRequestDecision(ParticipantMutation):
    approve: bool


class ParticipantInvite(ParticipantMutation):
    history_limit: int = Field(default=0, ge=0,
        description="Basic-group history count forwarded to the invited user; channel invite does not use it.")


class ParticipantRestrictions(Operation):
    participant_id: int

    @field_validator("participant_id")
    @classmethod
    def marked_identity(cls,value):
        if value==0:
            raise ValueError("provide a marked participant ID")
        return value

    rights: dict[str,bool] = Field(
        description="Explicit patch of native banned rights (true restricts, false lifts).",
        json_schema_extra={"propertyNames":{"enum":list(banned_fields())}})
    until_date: str | None = Field(default=None,description="Omit to retain expiry; forever or timezone-aware timestamp.")

    @model_validator(mode="after")
    def native_patch(self):
        if set(self.rights)-set(banned_fields()) or (not self.rights and self.until_date is None):
            raise ValueError("provide supported native rights or an expiry change")
        if self.until_date not in (None,"forever"):
            self.until_date=utc_stamp(self.until_date)
        return self


class MessageRouteFields(StrictModel):
    topic_id: int | None = Field(default=None,gt=0)
    thread_peer_id: int | None = Field(default=None,gt=0)

    @model_validator(mode="after")
    def distinct_context(self):
        if self.topic_id is not None and self.thread_peer_id is not None:
            raise ValueError("select a forum topic or a monoforum user thread")
        return self


class SendRouteFields(MessageRouteFields):
    send_as_id: int | None = Field(default=None, description=
        "Exact eligible sender ID for this operation. Telegram may also persist it as the chat default; "
        "use chat_send_as_read to observe the default and chat_send_as_set for an intentional change.")

    @field_validator("send_as_id")
    @classmethod
    def native_actor(cls,value):
        if value is not None:
            from .peers import peer_namespace
            try:
                peer_namespace(value)
            except TelyxError:
                raise ValueError("provide an exact marked native sender ID") from None
        return value


class Send(Operation, TextContent, SendRouteFields, SingleDeliveryOptions):
    link_preview_options: LinkPreviewOptions | None = None
    reply_to: int | None = Field(default=None, gt=0)

    @model_serializer(mode="wrap")
    def compatible_topic(self,handler):
        result=handler(self)
        for key in ("topic_id","thread_peer_id","send_as_id"):
            if result.get(key) is None:
                result.pop(key,None)
        return omit_absent_delivery(result)


class ForwardMessages(Operation, SendRouteFields):
    source_target: str = Field(min_length=1)
    message_ids: list[int] = Field(min_length=1)
    mode: Literal["forward", "copy"] = "forward"
    source_topic_id: int | None = Field(default=None,gt=0)
    source_thread_peer_id: int | None = Field(default=None,gt=0)

    @model_validator(mode="after")
    def distinct_source(self):
        if self.source_topic_id is not None and self.source_thread_peer_id is not None:
            raise ValueError("select one source topic or user thread")
        return self

    @model_serializer(mode="wrap")
    def compatible_topics(self,handler):
        result=handler(self)
        for key in ("source_topic_id","source_thread_peer_id","topic_id","thread_peer_id","send_as_id"):
            if result[key] is None:
                result.pop(key)
        return result

    @field_validator("message_ids")
    @classmethod
    def distinct_messages(cls, value):
        if any(mid <= 0 for mid in value) or len(set(value)) != len(value):
            raise ValueError("provide distinct positive native message IDs")
        return value


class EditMessage(Operation, TextContent, MessageRouteFields, PreviewControl):
    message_id: int = Field(gt=0)
    _recorded_send: bool = PrivateAttr(default=False)

    @model_serializer(mode="wrap")
    def compatible_context(self,handler):
        result=handler(self)
        for key in ("topic_id","thread_peer_id"):
            if result.get(key) is None:
                result.pop(key,None)
        return omit_absent_delivery(result)



class SendPayload(Operation, SendRouteFields, SingleDeliveryOptions):
    payload: NativePayload
    button: PayloadButton | None = None
    reply_to: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def button_payload(self):
        if self.button is not None and self.payload.kind not in ("contact","location"):
            raise ValueError("native request buttons accept contact or static location")
        return self

    @model_serializer(mode="wrap")
    def compatible_topic(self,handler):
        result=handler(self)
        for key in ("topic_id","thread_peer_id","send_as_id"):
            if result.get(key) is None:
                result.pop(key,None)
        return omit_absent_delivery(result)


class DeleteMessage(Operation, MessageRouteFields):
    message_id: int = Field(gt=0)
    revoke: bool
    _recorded_send: bool = PrivateAttr(default=False)

    @model_serializer(mode="wrap")
    def compatible_context(self,handler):
        result=handler(self)
        for key in ("topic_id","thread_peer_id"):
            if result.get(key) is None:
                result.pop(key,None)
        return result



def decode_media_content(value):
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("invalid base64 media content") from None


class FileContent(StrictModel):
    filename: str = Field(min_length=1)
    content_base64: str | None = None
    artifact: ArtifactRef | None = None
    _content: bytes | None = PrivateAttr(default=None)
    _artifact_store: object = PrivateAttr(default=None)

    @model_validator(mode="after")
    def decode_content(self):
        if (self.content_base64 is None) == (self.artifact is None):
            raise ValueError("provide exactly one media source")
        if self.content_base64 is not None:
            self._content = decode_media_content(self.content_base64)
        return self

    @property
    def content(self):
        if self._content is None:
            raise TelyxError("inline_media_required")
        return self._content

    @property
    def content_ref(self):
        if self.artifact is not None:
            return self.artifact
        return ArtifactRef(sha256=hashlib.sha256(self.content).hexdigest(), size=len(self.content))

    def attach_store(self, store):
        if self.artifact is not None:
            if store.info(self.artifact)["status"] != "complete":
                raise TelyxError("artifact_incomplete")
            self._artifact_store = store

    @asynccontextmanager
    async def open_content(self):
        if self.artifact is None:
            with BytesIO(self.content) as stream:
                stream.name = self.filename
                yield stream
        else:
            if self._artifact_store is None:
                raise TelyxError("artifact_store_unavailable")
            with self._artifact_store.open_complete(self.artifact) as stream:
                if await disk_io(hash_stream, stream) != self.artifact:
                    raise TelyxError("artifact_integrity_mismatch")
                yield NamedStream(stream, self.filename)

    @model_serializer(mode="wrap")
    def content_shape(self, handler):
        result = handler(self)
        for key in ("entities", "expected_kind", "artifact", "content_base64", "audio_metadata"):
            if result.get(key) is None:
                result.pop(key, None)
        return result


class StorySelection(Scope):
    story_id: int = Field(gt=0, le=2**31-1)


class StoryPage(Scope):
    offset_id: int = Field(default=0, ge=0, le=2**31-1)
    limit: int = Field(default=50, gt=0, le=2**31-1)


class StoryInteractionsPage(StorySelection):
    offset: str = ""
    limit: int = Field(default=50, gt=0, le=2**31-1)


class StoryVideoMetadata(StrictModel):
    duration_seconds: float = Field(gt=0, allow_inf_nan=False)
    width: int = Field(gt=0, le=2**31-1)
    height: int = Field(gt=0, le=2**31-1)


class StoryMedia(FileContent):
    kind: Literal["photo", "video"]
    mime_type: str | None = None
    video_metadata: StoryVideoMetadata | None = Field(default=None,
        description="Explicit native video duration/dimensions when the SDK cannot infer them.")

    @model_validator(mode="after")
    def video_fields(self):
        if self.kind != "video" and self.video_metadata is not None:
            raise ValueError("video metadata belongs to video content")
        return self


class StorySend(Operation, StoryMedia):
    caption: str = ""
    entities: list[FormattingEntity] | None = None
    privacy_rules: list[PrivacyRule] = Field(description="Explicit ordered personal story audience; [] selects the channel's native audience for a channel/supergroup.")
    period_seconds: int | None = Field(default=None, gt=0, le=2**31-1)
    pinned: bool = False
    protect_content: bool = False

    @model_validator(mode="after")
    def story_caption(self):
        validate_text_spans(self.caption,self.entities)
        return self


class StoryOperation(StorySelection, Operation):
    pass


class StoryEdit(StoryOperation):
    caption: str | None = None
    entities: list[FormattingEntity] | None = None
    privacy_rules: list[PrivacyRule] | None = None

    @model_validator(mode="after")
    def changed_story(self):
        if self.entities is not None and self.caption is None:
            raise ValueError("caption entities require the explicit caption")
        if self.caption is not None:
            validate_text_spans(self.caption,self.entities)
        if self.caption is None and self.privacy_rules is None and not hasattr(self,"filename"):
            raise ValueError("provide an explicit caption, privacy change or replacement media")
        return self


class StoryEditMedia(StoryEdit, StoryMedia):
    pass


class StoryPin(StoryOperation):
    pinned: bool


class StoryMarkRead(Operation):
    max_story_id: int = Field(gt=0, le=2**31-1)


class ChatPhotoUpload(Operation,FileContent):
    kind: Literal["photo","video"] = "photo"
    video_start_ts: float | None = Field(default=None,ge=0,allow_inf_nan=False)

    @model_validator(mode="after")
    def video_options(self):
        if self.kind!="video" and self.video_start_ts is not None:
            raise ValueError("video start applies only to chat profile video")
        return self


class MediaItem(FileContent):
    caption: str = ""
    entities: list[FormattingEntity] | None = None
    expected_kind: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def validate_caption(self):
        validate_text_spans(self.caption, self.entities)
        return self


class AudioMetadata(StrictModel):
    duration: int = Field(ge=0,le=2**31-1)
    title: str | None = None
    performer: str | None = None


class NativeFileContent(MediaItem):
    force_document: bool = False
    voice_note: bool = False
    video_note: bool = False
    supports_streaming: bool | None = None
    mime_type: str | None = None
    audio_metadata: AudioMetadata | None = None

    @model_validator(mode="after")
    def media_mode(self):
        if self.voice_note and self.video_note:
            raise ValueError("voice note and video note are distinct modes")
        if self.audio_metadata is not None and (self.video_note or
                self.expected_kind not in (None,"voice" if self.voice_note else "audio")):
            raise ValueError("audio metadata requires an audio or voice message")
        if (self.voice_note and self.expected_kind not in (None, "voice")
                or self.video_note and self.expected_kind not in (None, "video_note")):
            raise ValueError("media kind contradicts the requested mode")
        return self


class SendMedia(Operation, NativeFileContent, SendRouteFields, SingleDeliveryOptions):
    reply_to: int | None = Field(default=None, gt=0)

    @model_serializer(mode="wrap")
    def legacy_shape(self, handler):
        result = handler(self)
        for key in ("entities", "expected_kind", "reply_to", "supports_streaming", "mime_type", "artifact", "content_base64", "audio_metadata", "topic_id", "thread_peer_id", "send_as_id"):
            if result.get(key) is None:
                result.pop(key, None)
        for key in ("voice_note", "video_note"):
            if not result[key]:
                result.pop(key)
        return omit_absent_delivery(result)


class SendAlbum(Operation, SendRouteFields, SingleDeliveryOptions):
    files: list[MediaItem] = Field(min_length=2)
    force_document: bool = False
    reply_to: int | None = Field(default=None, gt=0)
    supports_streaming: bool | None = None

    @model_serializer(mode="wrap")
    def compatible_topic(self,handler):
        result=handler(self)
        for key in ("topic_id","thread_peer_id","send_as_id"):
            if result.get(key) is None:
                result.pop(key,None)
        return omit_absent_delivery(result)


class DownloadMedia(Scope, MessageRouteFields):
    message_id: int = Field(gt=0)
    include_content: bool = True
    live_photo_component: Literal["photo", "video"] | None = None


class ScopedArtifact(Scope, MessageRouteFields):
    artifact: ArtifactRef


class ArtifactPut(ScopedArtifact):
    offset: int = Field(ge=0)
    content_base64: str
    _chunk: bytes = PrivateAttr()

    @model_validator(mode="after")
    def decode_chunk(self):
        self._chunk = decode_media_content(self.content_base64)
        if self.offset > self.artifact.size or len(self._chunk) > self.artifact.size - self.offset:
            raise ValueError("chunk outside declared artifact")
        return self

    @property
    def chunk(self):
        return self._chunk


class ArtifactRead(ScopedArtifact):
    offset: int = Field(default=0, ge=0)
    length: int = Field(default=131072, gt=0)


def utc_stamp(value):
    if value is None:
        return value
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("timestamp needs a timezone")
    return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")


class ArtifactList(Scope, MessageRouteFields):
    after: str = ""
    limit: int = Field(default=50, gt=0)
    modified_before: str | None = None

    @field_validator("modified_before")
    @classmethod
    def timestamp(cls, value):
        return utc_stamp(value)


class DownloadArtifact(Scope, MessageRouteFields):
    message_id: int = Field(gt=0)
    live_photo_component: Literal["photo", "video"] | None = None


class AccountOperationList(AccountScope):
    outcome: str | None = None
    action: str | None = None
    updated_before: str | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, gt=0)

    @field_validator("updated_before")
    @classmethod
    def timestamp(cls, value):
        return utc_stamp(value)


class OperationList(Scope, AccountOperationList):
    pass


class AccountEventSearch(AccountEvents):
    match: dict[str, JsonValue] | None = None
    predicate: Predicate | None = None

    @field_validator("match")
    @classmethod
    def finite_match(cls, value):
        json.dumps(value, allow_nan=False)
        return value

    def matches(self, event):
        return ((self.match is None or matches_fields(event, self.match)) and
                (self.predicate is None or evaluate(self.predicate, event)))


class EventSearch(Scope, AccountEventSearch):
    pass


class Click(Operation, MessageRouteFields):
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

    @model_serializer(mode="wrap")
    def compatible_context(self,handler):
        result=handler(self)
        for key in ("topic_id","thread_peer_id"):
            if result.get(key) is None:
                result.pop(key,None)
        return result


class TargetPrepare(Operation):
    username: str = Field(min_length=1)


class TargetUpdate(Operation):
    provision_id: str = Field(min_length=1)
    username: str = Field(min_length=1)


class TargetRemove(Operation):
    provision_id: str = Field(min_length=1)


class TargetReconcile(Operation):
    timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)


class BotOperation(Operation):
    timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)


class BotActorRead(Scope):
    timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)


class BotActorStarsTransactions(BotActorRead):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=100)


class BotActorPaidMediaPurchaseRead(BotActorStarsTransactions):
    update_key: str = Field(pattern=r"^[0-9a-f]{64}$", description="Captured purchased_paid_media update key.")
    transaction_ref: str = Field(pattern=r"^[0-9a-f]{64}$", description="Exact transaction reference from seller history.")


class BotActorChat(BotActorRead):
    chat_id: int

    @field_validator("chat_id")
    @classmethod
    def valid_chat(cls,value):
        from .peers import peer_namespace
        try:
            peer_namespace(value)
        except TelyxError:
            raise ValueError("provide an exact native chat ID") from None
        return value


class BotActorMember(BotActorChat):
    user_id: int = Field(gt=0)


class BotActorBusiness(BotActorRead):
    business_connection_id: str = Field(min_length=1)


class BotActorUpdates(BotActorRead):
    limit: int | None = Field(default=None,ge=1,le=100,
        description="Native getUpdates page size; no queue acknowledgement or subscription change.")
    wait_seconds: int = Field(default=0,ge=0,
        description="Native getUpdates long-poll timeout, in seconds; transport timeout is additional.")

    @model_serializer(mode="wrap")
    def compatible_wait(self,handler):
        result=handler(self)
        if not self.wait_seconds:
            result.pop("wait_seconds",None)
        return result


class BotActorCapture(BotActorUpdates):
    wait_match: WaitArgs | None = Field(default=None,
        description="Observe a matching durable native bot_update after the exclusive cursor within the observation budget.")

    @model_serializer(mode="wrap")
    def compatible_wait(self,handler):
        result=super().compatible_wait(handler)
        if self.wait_match is None:
            result.pop("wait_match",None)
        return result


class BotActorUpdatesAck(BotOperation):
    update_keys: list[Annotated[str,Field(pattern=r"^[0-9a-f]{64}$")]] = Field(
        min_length=1,max_length=100,
        description="Captured update keys in native queue order. Acknowledge only this exact current prefix.")

    @field_validator("update_keys")
    @classmethod
    def distinct_keys(cls,value):
        if len(value)!=len(set(value)):
            raise ValueError("provide distinct captured update keys")
        return value


class BotActorRoute(BotActorChat):
    business_connection_id: str | None = Field(default=None,min_length=1)
    topic_id: int | None = Field(default=None,gt=0)


class BotDirectTopic(StrictModel):
    direct_messages_topic_id: int | None = Field(default=None,gt=0)
    direct_messages_update_key: str | None = Field(default=None,pattern=r"^[0-9a-f]{64}$",
        description="Optional captured native message that binds the direct-messages topic to its user.")

    @model_validator(mode="after")
    def native_topic_kind(self):
        if self.direct_messages_topic_id is not None and getattr(self,"topic_id",None) is not None:
            raise ValueError("select forum or direct-messages topic")
        if self.direct_messages_update_key is not None and self.direct_messages_topic_id is None:
            raise ValueError("a direct-messages observation requires its topic ID")
        return self

    @model_serializer(mode="wrap")
    def direct_topic_shape(self,handler):
        return omit_absent_delivery(handler(self))


class BotSendRoute(BotActorRoute,BotDirectTopic,SingleDeliveryOptions):
    pass


class BotButtonAppearance(StrictModel):
    style: Literal["danger","success","primary"] | None = None
    icon_custom_emoji_id: str | None = Field(default=None,min_length=1)


class BotInlineButton(BotButtonAppearance):
    text: str = Field(min_length=1)
    callback_data: str | None = None
    url: str | None = None
    web_app: RichWebApp | None = None
    switch_inline_query: str | None = None
    switch_inline_query_current_chat: str | None = None
    switch_inline_query_chosen_chat: RichSwitchChat | None = None
    copy_text: RichCopyText | None = None
    disabled: RichDisabled | None = None

    @model_validator(mode="after")
    def action(self):
        if sum(getattr(self,k) is not None for k in ("callback_data","url","web_app",
               "switch_inline_query","switch_inline_query_current_chat","switch_inline_query_chosen_chat",
               "copy_text","disabled"))!=1:
            raise ValueError("select exactly one native inline-button action")
        if self.callback_data is not None and not 1<=len(self.callback_data.encode("utf-8"))<=64:
            raise ValueError("native callback data must be 1-64 UTF-8 bytes")
        return self

    @model_serializer(mode="wrap")
    def stable_shape(self,handler):
        value=handler(self)
        return {k:v for k,v in value.items() if v is not None or k in ("callback_data","url")}


class BotActorSend(BotOperation,BotSendRoute,TextContent):
    link_preview_options: LinkPreviewOptions | None = None
    reply_to: int | None = Field(default=None,gt=0)
    inline_keyboard: list[list[BotInlineButton]] | None = None

    destination_bot_username: str | None = Field(default=None,min_length=1,
        description="For private Bot-to-Bot text sends, resolve this active username against the exact numeric chat_id.")
    inline_force_reply: bool | None = None

    @model_validator(mode="after")
    def text_route(self):
        if self.destination_bot_username is not None:
            if self.chat_id<=0 or self.topic_id is not None or self.direct_messages_topic_id is not None or self.business_connection_id is not None:
                raise ValueError("a private Bot-to-Bot username route requires the exact private bot ID")
            import re
            if not re.fullmatch(r"@?[A-Za-z0-9_]+",self.destination_bot_username):
                raise ValueError("provide a Telegram username, not a link")
            self.destination_bot_username="@"+self.destination_bot_username.lstrip("@").casefold()
        if self.inline_force_reply is not None and not self.inline_keyboard:
            raise ValueError("inline force reply requires a keyboard")
        return self

    @model_serializer(mode="wrap")
    def text_route_shape(self,handler):
        value=omit_absent_delivery(handler(self))
        return {k:v for k,v in value.items() if v is not None or k not in
                ("destination_bot_username","inline_force_reply")}


class BotActorStarsInvoice(BotOperation,BotActorChat,BotDirectTopic,SingleDeliveryOptions):
    title: str = Field(min_length=1,max_length=32)
    description: str = Field(min_length=1,max_length=255)
    invoice_payload: str = Field(min_length=1,
        description="Non-secret order correlation, native 1–128 UTF-8 bytes.")
    price_label: str = Field(min_length=1)
    amount: int = Field(gt=0,description="Integer Telegram Stars (XTR); native single price item.")
    start_parameter: str | None = None
    topic_id: int | None = Field(default=None,gt=0)
    reply_to: int | None = Field(default=None,gt=0)
    photo_url: str | None = Field(default=None,min_length=1)
    photo_size: int | None = Field(default=None,gt=0)
    photo_width: int | None = Field(default=None,gt=0)
    photo_height: int | None = Field(default=None,gt=0)

    @field_validator("invoice_payload")
    @classmethod
    def native_payload_size(cls,value):
        if not 1<=len(value.encode("utf-8"))<=128:
            raise ValueError("native invoice payload must be 1–128 UTF-8 bytes")
        return value


class BotActorPreCheckoutAnswer(BotOperation):
    update_key: str = Field(pattern=r"^[0-9a-f]{64}$",
        description="Exact retained native pre_checkout_query from this bot.")
    sender_id: int = Field(gt=0)
    currency: str = Field(min_length=1)
    total_amount: int
    invoice_payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$",
        description="Canonical JSON digest of the observed invoice payload.")
    ok: bool = Field(description="Explicitly approve or reject this checkout; approval can enable a payment.")
    error_message: str | None = Field(default=None,min_length=1)

    @model_validator(mode="after")
    def answer_shape(self):
        if self.ok == (self.error_message is not None):
            raise ValueError("a rejected checkout requires an error message; an approved checkout omits it")
        return self


class ReplyRequestUsers(StrictModel):
    request_id: int = Field(ge=-(2**31),lt=2**31)
    user_is_bot: bool | None = None
    user_is_premium: bool | None = None
    max_quantity: int | None = Field(default=None,ge=1,le=10)
    request_name: bool | None = None
    request_username: bool | None = None
    request_photo: bool | None = None


class ReplyRequestChat(StrictModel):
    request_id: int = Field(ge=-(2**31),lt=2**31)
    chat_is_channel: bool
    chat_is_forum: bool | None = None
    chat_has_username: bool | None = None
    chat_is_created: bool | None = None
    user_administrator_rights: dict[str,bool] | None = None
    bot_administrator_rights: dict[str,bool] | None = None
    bot_is_member: bool | None = None
    request_title: bool | None = None
    request_username: bool | None = None
    request_photo: bool | None = None


class ReplyRequestPoll(StrictModel):
    type: Literal["quiz","regular"] | None = None


class ReplyRequestManagedBot(StrictModel):
    request_id: int = Field(ge=-(2**31),lt=2**31)
    suggested_name: str | None = None
    suggested_username: str | None = None


class BotReplyButton(BotButtonAppearance):
    text: str = Field(min_length=1)
    request_users: ReplyRequestUsers | None = None
    request_chat: ReplyRequestChat | None = None
    request_contact: Literal[True] | None = None
    request_location: Literal[True] | None = None
    request_poll: ReplyRequestPoll | None = None
    request_managed_bot: ReplyRequestManagedBot | None = None
    web_app: RichWebApp | None = None

    @model_validator(mode="after")
    def one_action(self):
        if sum(getattr(self,k) is not None for k in ("request_users","request_chat",
            "request_contact","request_location","request_poll","request_managed_bot","web_app"))>1:
            raise ValueError("select at most one native reply-button action")
        return self

    @model_serializer(mode="wrap")
    def stable_shape(self,handler):
        value=handler(self)
        return {k:v for k,v in value.items() if v is not None or k not in
                ("style","icon_custom_emoji_id","request_managed_bot","web_app")}


class BotReplyKeyboard(StrictModel):
    kind: Literal["keyboard"]
    keyboard: list[list[BotReplyButton]] = Field(min_length=1)
    resize_keyboard: bool | None = None
    one_time_keyboard: bool | None = None
    is_persistent: bool | None = None
    force_reply: bool | None = None
    selective: bool | None = None
    input_field_placeholder: str | None = None

    @model_validator(mode="after")
    def native_keyboard(self):
        if any(not row for row in self.keyboard):
            raise ValueError("provide nonempty keyboard rows")
        ids=[request.request_id for row in self.keyboard for button in row
             for request in (button.request_users,button.request_chat,button.request_managed_bot) if request is not None]
        if len(set(ids))!=len(ids):
            raise ValueError("provide distinct peer request IDs within the keyboard")
        return self

    @model_serializer(mode="wrap")
    def stable_shape(self,handler):
        value=handler(self)
        if self.force_reply is None:
            value.pop("force_reply",None)
        return value


class BotReplyRemove(StrictModel):
    kind: Literal["remove"]
    selective: bool | None = None


class BotReplyForce(StrictModel):
    kind: Literal["force_reply"]
    selective: bool | None = None
    input_field_placeholder: str | None = None


class BotActorReplyMarkup(BotOperation,BotActorChat,TextContent,BotDirectTopic,SingleDeliveryOptions):
    link_preview_options: LinkPreviewOptions | None = None
    reply_markup: Annotated[BotReplyKeyboard | BotReplyRemove | BotReplyForce,Field(discriminator="kind")]
    topic_id: int | None = Field(default=None,gt=0)
    reply_to: int | None = Field(default=None,gt=0)


class BotActorPayload(BotOperation,BotSendRoute):
    payload: NativePayload
    reply_to: int | None = Field(default=None,gt=0)
    inline_keyboard: list[list[BotInlineButton]] | None = None


def validate_bot_media(media,kind):
    if media.expected_kind not in (None,kind):
        raise ValueError("media kind contradicts the requested native method")
    if kind in ("video_note","sticker") and (media.caption or media.entities):
        raise ValueError("native sticker and video note do not support captions")
    if any(ord(char)<32 or ord(char)==127 for char in media.filename):
        raise ValueError("invalid control character in multipart filename")


class BotActorMediaFields(StrictModel):
    media: MediaItem
    media_kind: Literal["document","photo","audio","video","animation","voice","video_note","sticker"]
    inline_keyboard: list[list[BotInlineButton]] | None = None

    @model_validator(mode="after")
    def native_media_fields(self):
        validate_bot_media(self.media,self.media_kind)
        return self


class BotActorMedia(BotOperation,BotSendRoute,BotActorMediaFields):
    reply_to: int | None = Field(default=None,gt=0)


class BotActorAlbumItem(MediaItem):
    media_kind: Literal["document","photo","audio","video"]

    @model_validator(mode="after")
    def native_kind(self):
        validate_bot_media(self,self.media_kind)
        return self


def validate_bot_album_kinds(kinds):
    kinds=set(kinds)
    if len(kinds)>1 and not kinds<={"photo","video"}:
        raise ValueError("native audio and document albums must each use a single media kind")


class BotActorAlbum(BotOperation,BotSendRoute):
    files: list[BotActorAlbumItem] = Field(min_length=2,max_length=10,
        description="One native Bot API media group (2-10 items).")
    reply_to: int | None = Field(default=None,gt=0)
    silent: bool | None = None
    protect_content: bool | None = None

    @model_validator(mode="after")
    def native_album(self):
        validate_bot_album_kinds(item.media_kind for item in self.files)
        return self

    @model_serializer(mode="wrap")
    def existing_delivery_shape(self,handler):
        return omit_absent_delivery(handler(self),retain=("silent","protect_content"))



class BotActorEdit(BotOperation,BotActorChat,TextContent,PreviewControl):
    message_id: int = Field(gt=0)
    business_connection_id: str | None = Field(default=None,min_length=1)
    inline_keyboard: list[list[BotInlineButton]] | None = None


class BotActorDelete(BotOperation,BotActorChat):
    message_id: int = Field(gt=0)


class BotActorAnswerCallback(BotOperation,BotActorChat):
    callback_query_id: str = Field(min_length=1)
    message_id: int = Field(gt=0)
    update_key: str | None = Field(default=None,pattern=r"^[0-9a-f]{64}$",
        description="Optional exact retained Bot API update; may already be acknowledged.")
    text: str | None = None
    show_alert: bool = False


class BotActorMessage(BotOperation,BotActorChat):
    message_id: int = Field(gt=0)
    business_connection_id: str | None = Field(default=None,min_length=1)


class BotActorLiveLocationEdit(BotActorMessage,LiveLocationFields):
    inline_keyboard: list[list[BotInlineButton]] | None = None


class BotActorLiveLocationStop(BotActorMessage):
    inline_keyboard: list[list[BotInlineButton]] | None = None


class BotActorEditMedia(BotActorMessage,BotActorMediaFields):
    media_kind: Literal["document","photo","audio","video","animation"]


class BotActorTransfer(BotOperation,BotActorChat,BotDirectTopic):
    source_chat_id: int
    message_ids: list[Annotated[int,Field(gt=0)]] = Field(min_length=1,max_length=100)
    mode: Literal["forward","copy"] = "forward"
    topic_id: int | None = Field(default=None,gt=0)
    silent: bool | None = None
    protect_content: bool | None = None

    @field_validator("source_chat_id")
    @classmethod
    def valid_source(cls,value):
        return BotActorChat.valid_chat(value)

    @field_validator("message_ids")
    @classmethod
    def native_order(cls,value):
        if value!=sorted(set(value)):
            raise ValueError("native batch message IDs must be strictly increasing")
        return value

    @model_serializer(mode="wrap")
    def existing_delivery_shape(self,handler):
        return omit_absent_delivery(handler(self),retain=("silent","protect_content"))



class BotActorCaption(BotActorMessage):
    caption: str
    entities: list[FormattingEntity] | None = None
    inline_keyboard: list[list[BotInlineButton]] | None = None

    @model_validator(mode="after")
    def entity_ranges(self):
        validate_text_spans(self.caption,self.entities)
        return self


class BotActorKeyboard(BotActorMessage):
    inline_keyboard: list[list[BotInlineButton]]


class BotActorPoll(BotOperation,BotActorRoute,SingleDeliveryOptions):
    question: TextContent
    answers: list[TextContent] = Field(min_length=1,max_length=12)
    anonymous: bool = True
    multiple_choice: bool = False
    quiz: bool = False
    correct_answers: list[int] | None = None
    explanation: TextContent | None = None
    open_period: int | None = Field(default=None,gt=0)
    close_date: int | None = Field(default=None,gt=0)
    reply_to: int | None = Field(default=None,gt=0)
    inline_keyboard: list[list[BotInlineButton]] | None = None

    @model_validator(mode="after")
    def validate_quiz(self):
        if self.quiz!=bool(self.correct_answers):
            raise ValueError("a quiz requires explicit correct answer indices; ordinary polls do not")
        if self.correct_answers is not None and (
                self.correct_answers!=sorted(set(self.correct_answers)) or
                any(not 0<=i<len(self.answers) for i in self.correct_answers)):
            raise ValueError("select increasing distinct correct answer indices")
        if self.explanation is not None and not self.quiz:
            raise ValueError("explanation belongs to a quiz")
        if self.open_period is not None and self.close_date is not None:
            raise ValueError("select open period or close date")
        return self


class BotActorPollStop(BotActorMessage):
    poll_id: str | None = Field(default=None,min_length=1)
    inline_keyboard: list[list[BotInlineButton]] | None = None


class BotActorPin(BotActorMessage):
    pinned: bool
    silent: bool | None = None


class BotActorReaction(BotOperation,BotActorChat):
    message_id: int = Field(gt=0)
    reactions: list[ChatReactionChoice]
    big: bool = False

    @model_validator(mode="after")
    def distinct_reactions(self):
        keys=[(r.kind,r.emoji,r.document_id) for r in self.reactions]
        if len(keys)!=len(set(keys)):
            raise ValueError("select distinct native reactions")
        return self


class BotActorChatAction(BotOperation,BotActorRoute):
    action: Literal["typing","upload_photo","record_video","upload_video","record_voice","upload_voice",
                    "upload_document","choose_sticker","find_location","record_video_note","upload_video_note"]


class BotActorMemberAdminSet(BotOperation,BotActorMember):
    rights: dict[str,bool] = Field(description="Complete replacement: unspecified native rights are false; empty object demotes.",
        json_schema_extra={"propertyNames":{"enum":list(ADMIN_FIELDS)}})

    @field_validator("rights")
    @classmethod
    def native_rights(cls,value):
        return complete_rights(value,ADMIN_FIELDS)


class BotActorPermissionValues(StrictModel):
    permissions: dict[str,bool] = Field(description="Complete replacement of native member permissions.",
        json_schema_extra={"propertyNames":{"enum":list(PERMISSION_FIELDS)}})
    independent: bool = True

    @field_validator("permissions")
    @classmethod
    def native_permissions(cls,value):
        return complete_rights(value,PERMISSION_FIELDS)


class BotActorMemberPermissionsSet(BotOperation,BotActorMember,BotActorPermissionValues):
    until_date: int | None = Field(default=None,ge=0)


class BotActorChatPermissionsSet(BotOperation,BotActorChat,BotActorPermissionValues):
    pass


class BotActorMemberBanSet(BotOperation,BotActorMember):
    banned: bool
    until_date: int | None = Field(default=None,ge=0)
    revoke_messages: bool | None = None
    only_if_banned: bool = Field(default=True,description="When unbanning, preserve a user who is already a member unless explicitly false.")

    @model_validator(mode="after")
    def native_ban_fields(self):
        if not self.banned and (self.until_date is not None or self.revoke_messages is not None):
            raise ValueError("ban expiry and message revocation apply only when banning")
        return self


class BotActorMemberLabelSet(BotOperation,BotActorMember):
    kind: Literal["tag","admin_title"]
    label: str = Field(max_length=16,description="Native member tag or administrator title; empty clears.")


class BotActorJoinDecision(BotOperation,BotActorMember):
    decision: Literal["approve","decline"]


class BotActorJoinQuery(BotOperation,BotActorMember):
    update_key: str = Field(pattern=r"^[0-9a-f]{64}$",
        description="Exact captured chat_join_request with native query_id.")


class BotActorJoinQueryAnswer(BotActorJoinQuery):
    decision: Literal["approve","decline","queue"]


class BotActorJoinQueryWebApp(BotActorJoinQuery):
    web_app_url: str = Field(min_length=1)

    @field_validator("web_app_url")
    @classmethod
    def native_https(cls,value):
        from urllib.parse import urlsplit
        parsed=urlsplit(value)
        if parsed.scheme!="https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError("provide the native HTTPS Web App URL without embedded credentials")
        return value


class BotActorBusinessMessage(BotOperation,BotActorChat):
    message_id: int = Field(gt=0)
    business_connection_id: str = Field(min_length=1)


class BotActorBusinessDelete(BotActorBusinessMessage):
    source_update_key: str | None = Field(default=None,pattern=r"^[0-9a-f]{64}$")
    source_operation_id: str | None = Field(default=None,min_length=1)

    @model_validator(mode="after")
    def exact_source(self):
        if (self.source_update_key is None)==(self.source_operation_id is None):
            raise ValueError("provide one retained native update or confirmed send reference")
        return self


class RichTextBlock(StrictModel):
    type: Literal["paragraph","footer","thinking"]
    text: RichText


class RichHeadingBlock(StrictModel):
    type: Literal["heading"]
    text: RichText
    size: int = Field(ge=1,le=6)


class RichPreBlock(StrictModel):
    type: Literal["pre"]
    text: RichText
    language: str | None = None


class RichDividerBlock(StrictModel):
    type: Literal["divider"]


class RichMathBlock(StrictModel):
    type: Literal["mathematical_expression"]
    expression: str


class RichAnchorBlock(StrictModel):
    type: Literal["anchor"]
    name: str


class RichTableCell(StrictModel):
    text: RichText | None = None
    is_header: Literal[True] | None = None
    colspan: int | None = Field(default=None,gt=0)
    rowspan: int | None = Field(default=None,gt=0)
    align: Literal["left","center","right"]
    valign: Literal["top","middle","bottom"]


class RichTableBlock(StrictModel):
    type: Literal["table"]
    cells: list[list[RichTableCell]]
    caption: RichText | None = None
    is_bordered: Literal[True] | None = None
    is_striped: Literal[True] | None = None
    is_compact: Literal[True] | None = None


class RichButtonsBlock(StrictModel):
    type: Literal["buttons"]
    buttons: list[RichActionButton] = Field(min_length=1,max_length=8)
    align: Literal["left","center","right"] | None = None


class RichNestedBlock(StrictModel):
    type: Literal["blockquote","expandable_blockquote"]
    blocks: list["RichBlock"]
    credit: RichText | None = None


class RichDetailsBlock(StrictModel):
    type: Literal["details"]
    summary: RichText
    blocks: list["RichBlock"]
    is_open: Literal[True] | None = None


class BotMediaSource(StrictModel):
    file_id: str | None = Field(default=None,min_length=1)
    url: str | None = Field(default=None,min_length=1)
    upload: FileContent | None = None

    @model_validator(mode="after")
    def source(self):
        if sum(x is not None for x in (self.file_id,self.url,self.upload))!=1:
            raise ValueError("select one provider file ID, HTTP(S) URL or scoped upload")
        if self.url is not None:
            parsed=urlsplit(self.url)
            if parsed.scheme not in ("http","https") or not parsed.hostname:
                raise ValueError("provider media URL must be HTTP(S)")
        if self.upload is not None and any(ord(c)<32 or ord(c)==127 for c in self.upload.filename):
            raise ValueError("invalid control character in multipart filename")
        return self


class BotActorPaidMediaItem(StrictModel):
    type: Literal["photo","video"]
    source: BotMediaSource


class BotActorPaidMedia(BotOperation,BotActorRoute,BotDirectTopic,ReplyDeliveryOptions):
    star_count: int = Field(strict=True, ge=1, le=25000)
    media: list[BotActorPaidMediaItem] = Field(min_length=1,max_length=10)
    payload: str | None = Field(default=None,description="Non-secret purchase correlation; native 0–128 UTF-8 bytes.")
    caption: str = ""
    entities: list[FormattingEntity] | None = None
    show_caption_above_media: bool | None = None
    reply_to: int | None = Field(default=None,gt=0)
    inline_keyboard: list[list[BotInlineButton]] | None = None

    @model_validator(mode="after")
    def paid_media_fields(self):
        if self.payload is not None and len(self.payload.encode("utf-8"))>128:
            raise ValueError("native paid media payload must be 0–128 UTF-8 bytes")
        validate_text_spans(self.caption,self.entities)
        return self


class RichMediaBlock(StrictModel):
    type: Literal["animation","audio","document","photo","video","voice_note"]
    media: BotMediaSource
    caption: RichBlockCaption | None = None


class RichEmbeddedMedia(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    type: Literal["animation","audio","document","photo","video","voice_note"]
    media: BotMediaSource


class RichListItem(StrictModel):
    blocks: list["RichBlock"]
    has_checkbox: Literal[True] | None = None
    is_checked: Literal[True] | None = None
    value: int | None = None
    type: Literal["a","A","i","I","1"] | None = None


class RichListBlock(StrictModel):
    type: Literal["list"]
    items: list[RichListItem]


class RichPullQuote(StrictModel):
    type: Literal["pullquote"]
    text: RichText
    credit: RichText | None = None


class RichGalleryBlock(StrictModel):
    type: Literal["collage","slideshow"]
    blocks: list["RichBlock"]
    caption: RichBlockCaption | None = None


class RichMapLocation(StrictModel):
    latitude: float = Field(ge=-90,le=90,allow_inf_nan=False)
    longitude: float = Field(ge=-180,le=180,allow_inf_nan=False)


class RichMapBlock(StrictModel):
    type: Literal["map"]
    location: RichMapLocation
    zoom: int | None = Field(default=None,ge=0,le=24)
    width: int | None = Field(default=None,ge=0,le=10000)
    height: int | None = Field(default=None,ge=0,le=10000)
    caption: RichBlockCaption | None = None

    @model_validator(mode="after")
    def provider_dimensions(self):
        if self.width is not None and self.height is not None:
            if self.width+self.height>10000:
                raise ValueError("native map width plus height must not exceed 10000")
            if min(self.width,self.height)>0 and max(self.width,self.height)>20*min(self.width,self.height):
                raise ValueError("native map aspect ratio must not exceed 20")
        return self


RichBlock = Annotated[RichTextBlock | RichHeadingBlock | RichPreBlock | RichDividerBlock |
    RichMathBlock | RichAnchorBlock | RichTableBlock | RichButtonsBlock | RichNestedBlock |
    RichDetailsBlock | RichMediaBlock | RichListBlock | RichPullQuote | RichGalleryBlock |
    RichMapBlock, Field(discriminator="type")]
RichNestedBlock.model_rebuild()
RichDetailsBlock.model_rebuild()
RichListItem.model_rebuild()
RichListBlock.model_rebuild()
RichGalleryBlock.model_rebuild()


class BotRichContent(StrictModel):
    html: str | None = None
    markdown: str | None = None
    blocks: list[RichBlock] | None = None
    media: list[RichEmbeddedMedia] | None = None
    is_rtl: bool | None = None
    skip_entity_detection: bool | None = None

    @model_validator(mode="after")
    def one_format(self):
        if sum(x is not None for x in (self.html,self.markdown,self.blocks))!=1:
            raise ValueError("select exactly one rich message representation")
        if self.media is not None and self.blocks is not None:
            raise ValueError("explicit media mappings belong to HTML or Markdown")
        if self.media is not None and len({item.id for item in self.media})!=len(self.media):
            raise ValueError("provide distinct rich media mapping IDs")
        return self

    @model_serializer(mode="wrap")
    def optional_media(self,handler):
        result=handler(self)
        if self.media is None:
            result.pop("media",None)
        return result


class BotRichSend(BotOperation,BotSendRoute):
    rich_message: BotRichContent
    reply_to: int | None = Field(default=None,gt=0)
    inline_keyboard: list[list[BotInlineButton]] | None = None


class BotRichEdit(BotOperation,BotActorRoute):
    message_id: int = Field(gt=0)
    rich_message: BotRichContent
    inline_keyboard: list[list[BotInlineButton]] | None = None


class BotActorDraft(BotOperation,BotActorChat):
    topic_id: int | None = Field(default=None,gt=0)
    draft_id: int
    text: str | None = None
    entities: list[FormattingEntity] | None = None
    rich_message: BotRichContent | None = None
    can_stop: bool | None = None
    keep_on_stop: bool | None = None

    @model_validator(mode="after")
    def draft_content(self):
        if self.draft_id==0:
            raise ValueError("native draft ID must be nonzero")
        if self.rich_message is not None and (self.text is not None or self.entities is not None):
            raise ValueError("select text or rich draft content")
        if self.rich_message is None:
            validate_text_spans(self.text or "",self.entities)
        return self


class WidgetMessageFields(BotOperation,BotActorChat):
    topic_id: int | None = Field(default=None,gt=0)
    chat_data: str | None = None
    caption: str | None = None
    entities: list[FormattingEntity] | None = None
    show_caption_above_media: bool | None = None
    silent: bool | None = None
    protect_content: bool | None = None
    reply_to: int | None = Field(default=None,gt=0)
    inline_keyboard: list[list[BotInlineButton]] | None = None

    @model_validator(mode="after")
    def caption_fields(self):
        validate_text_spans(self.caption or "",self.entities)
        return self


class BotActorWidgetSend(WidgetMessageFields):
    html: str = Field(min_length=1)
    width: int | None = None
    height: int | None = None
    public_data: str | None = None
    allow_queries: bool | None = None
    is_shared: bool | None = None

    @field_validator("html")
    @classmethod
    def native_html_size(cls,value):
        import zlib
        raw=value.encode("utf-8")
        if len(raw)>32768 or len(zlib.compress(raw,9))>4096:
            raise ValueError("native widget HTML exceeds provider byte limits")
        return value


class BotActorSharedWidgetSend(WidgetMessageFields):
    widget_id: str = Field(min_length=1)


class BotActorWidgetAnswer(BotOperation):
    sender_id: int = Field(gt=0)
    widget_query_id: str = Field(min_length=1)
    update_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    data: str | None = None


class BotActorWidgetEdit(BotOperation,BotActorChat):
    message_id: int = Field(gt=0)
    public_data: str | None = None
    chat_data: str | None = None

    @model_validator(mode="after")
    def patch(self):
        if self.public_data is None and self.chat_data is None:
            raise ValueError("select widget data to change")
        return self


class BotActorSharedWidgetEdit(BotOperation):
    widget_id: str = Field(min_length=1)
    public_data: str
    cache_time: int | None = Field(default=None,ge=5,le=3600)


class BotActorTopicCreate(BotOperation,BotActorChat):
    name: str = Field(min_length=1,max_length=128)
    icon_color: int | None = None
    icon_custom_emoji_id: str | None = None


class BotActorTopicEdit(BotOperation,BotActorChat):
    topic_id: int = Field(gt=0)
    name: str | None = Field(default=None,max_length=128)
    icon_custom_emoji_id: str | None = None

    @model_validator(mode="after")
    def patch(self):
        if self.name is None and self.icon_custom_emoji_id is None:
            raise ValueError("select at least one topic field")
        return self


class BotInlineArticle(TextContent):
    link_preview_options: LinkPreviewOptions | None = None
    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str | None = None
    inline_keyboard: list[list[BotInlineButton]] | None = None

    @model_serializer(mode="wrap")
    def optional_keyboard(self,handler):
        result=handler(self)
        if self.inline_keyboard is None:
            result.pop("inline_keyboard",None)
        return omit_absent_delivery(result)

    @field_validator("id")
    @classmethod
    def native_id(cls,value):
        if len(value.encode("utf-8"))>64:
            raise ValueError("native inline result ID must be 1-64 UTF-8 bytes")
        return value


class BotInlineResultBase(StrictModel):
    id: str = Field(min_length=1)
    inline_keyboard: list[list[BotInlineButton]] | None = None

    @field_validator("id")
    @classmethod
    def native_id(cls,value):
        return BotInlineArticle.native_id(value)


class BotInlineRichArticle(BotInlineResultBase):
    kind: Literal["rich_article"]
    title: str = Field(min_length=1)
    description: str | None = None
    rich_message: BotRichContent


class BotInlinePayloadResult(BotInlineResultBase):
    kind: Literal["payload"]
    payload: InlinePayload
    title: str | None = None

    @model_validator(mode="after")
    def location_title(self):
        if self.payload.kind in ("location","live_location") and not self.title:
            raise ValueError("native location result requires a title")
        if self.payload.kind in ("contact","venue") and self.title is not None:
            raise ValueError("native contact/venue result carries its own names or title")
        return self


class BotInlineCachedResult(BotInlineResultBase):
    kind: Literal["cached"]
    media_kind: Literal["photo","gif","mpeg4_gif","sticker","document","video","voice","audio"]
    file_id: str = Field(min_length=1)
    title: str | None = None
    description: str | None = None
    caption: str | None = None
    entities: list[FormattingEntity] | None = None

    @model_validator(mode="after")
    def native_fields(self):
        if self.media_kind in ("document","video","voice") and not self.title:
            raise ValueError("native cached result requires title")
        if self.media_kind in ("sticker","audio") and self.title is not None:
            raise ValueError("native cached result does not accept title")
        if self.media_kind in ("sticker","audio","voice","gif","mpeg4_gif") and self.description is not None:
            raise ValueError("native cached result does not accept description")
        if self.media_kind=="sticker" and (self.caption is not None or self.entities is not None):
            raise ValueError("native cached sticker does not accept caption")
        validate_text_spans(self.caption or "",self.entities)
        return self


class BotInlineTextResult(BotInlineArticle):
    kind: Literal["article"]


class BotInlineWidgetArticle(BotInlineResultBase):
    kind: Literal["widget_article"]
    title: str = Field(min_length=1)
    description: str | None = None
    html: str = Field(min_length=1)
    width: int | None = None
    height: int | None = None
    public_data: str | None = None
    chat_data: str | None = None
    caption: str | None = None
    entities: list[FormattingEntity] | None = None
    show_caption_above_media: bool | None = None
    allow_queries: bool | None = None
    is_shared: bool | None = None

    @field_validator("html")
    @classmethod
    def native_html_size(cls,value):
        return BotActorWidgetSend.native_html_size(value)

    @model_validator(mode="after")
    def caption_fields(self):
        validate_text_spans(self.caption or "",self.entities)
        return self


class BotInlineSharedWidgetArticle(BotInlineResultBase):
    kind: Literal["shared_widget_article"]
    title: str = Field(min_length=1)
    description: str | None = None
    widget_id: str = Field(min_length=1)
    chat_data: str | None = None
    caption: str | None = None
    entities: list[FormattingEntity] | None = None
    show_caption_above_media: bool | None = None

    @model_validator(mode="after")
    def caption_fields(self):
        validate_text_spans(self.caption or "",self.entities)
        return self


class BotInputMedia(StrictModel):
    type: Literal["animation","audio","document","photo","video","voice_note"]
    source: BotMediaSource
    caption: str | None = None
    entities: list[FormattingEntity] | None = None

    @model_validator(mode="after")
    def caption_fields(self):
        validate_text_spans(self.caption or "",self.entities)
        return self


BotInlineResult = Annotated[BotInlineTextResult | BotInlineRichArticle |
    BotInlinePayloadResult | BotInlineCachedResult | BotInlineWidgetArticle |
    BotInlineSharedWidgetArticle,Field(discriminator="kind")]


class BotActorGuestAnswer(BotOperation,BotActorChat):
    guest_query_id: str = Field(min_length=1)
    update_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    result: BotInlineResult


class BotMessageEditContent(StrictModel):
    text: str | None = None
    caption: str | None = None
    entities: list[FormattingEntity] | None = None
    rich_message: BotRichContent | None = None
    media: BotInputMedia | None = None
    inline_keyboard: list[list[BotInlineButton]] | None = None

    @model_validator(mode="after")
    def content(self):
        if sum(x is not None for x in (self.text,self.caption,self.rich_message,self.media))>1:
            raise ValueError("select text, rich content, caption or media")
        if all(x is None for x in (self.text,self.caption,self.rich_message,self.media,self.inline_keyboard)):
            raise ValueError("select content or keyboard")
        if self.entities is not None and self.text is None and self.caption is None:
            raise ValueError("entities require text or caption")
        validate_text_spans(self.text if self.text is not None else self.caption or "",self.entities)
        return self


class BotInlineEditSelector(StrictModel):
    sender_id: int | None = Field(default=None,gt=0)
    inline_message_id: str = Field(min_length=1)
    update_key: str | None = Field(default=None,pattern=r"^[0-9a-f]{64}$")
    source_operation_id: str | None = Field(default=None,min_length=1)

    @model_validator(mode="after")
    def exact_inline_source(self):
        if self.source_operation_id is not None:
            if self.update_key is not None or self.sender_id is not None:
                raise ValueError("select the confirmed guest answer or the observed inline update")
        elif self.sender_id is None or self.update_key is None:
            raise ValueError("provide sender and retained update or confirmed guest answer")
        return self

    @model_serializer(mode="wrap")
    def inline_source_fields(self,handler):
        result=handler(self)
        for key in ("source_operation_id","sender_id","update_key"):
            if result.get(key) is None:
                result.pop(key,None)
        if "media" in result and result["media"] is None:
            result.pop("media")
        return result


class BotActorInlineEdit(BotOperation,BotInlineEditSelector,BotMessageEditContent):
    pass


class BotActorInlineWidgetEdit(BotOperation,BotInlineEditSelector):
    public_data: str | None = None
    chat_data: str | None = None

    @model_validator(mode="after")
    def patch(self):
        if self.public_data is None and self.chat_data is None:
            raise ValueError("select widget data to change")
        return self


class BotActorEphemeralSend(BotOperation):
    chat_id: int | None = None
    receiver_user_id: int | None = Field(default=None,gt=0)
    callback_query_id: str | None = Field(default=None,min_length=1)
    update_key: str | None = Field(default=None,pattern=r"^[0-9a-f]{64}$")
    replace_callback_query_message: bool | None = None
    topic_id: int | None = Field(default=None,gt=0)
    text: str | None = Field(default=None,min_length=1)
    entities: list[FormattingEntity] | None = None
    rich_message: BotRichContent | None = None
    inline_keyboard: list[list[BotInlineButton]] | None = None
    reply_to_ephemeral_id: int | None = None

    @model_validator(mode="after")
    def route_content(self):
        if self.chat_id is not None:
            BotActorChat.valid_chat(self.chat_id)
        if self.callback_query_id is None:
            if self.chat_id is None or self.receiver_user_id is None or self.update_key is not None:
                raise ValueError("direct ephemeral messages require chat and receiver; callback replies require observed query")
            if self.replace_callback_query_message is not None:
                raise ValueError("replacement applies to callback replies")
        elif self.update_key is None:
            raise ValueError("provide the captured callback update key")
        if (self.text is None)==(self.rich_message is None):
            raise ValueError("select text or rich content")
        if self.entities is not None and self.text is None:
            raise ValueError("ordinary entities require text")
        validate_text_spans(self.text or "",self.entities)
        return self


class BotActorEphemeralMessage(BotOperation,BotActorChat):
    receiver_user_id: int = Field(gt=0)
    ephemeral_message_id: int


class BotActorEphemeralEdit(BotActorEphemeralMessage,BotMessageEditContent):
    pass


class BotActorEphemeralCallback(BotActorEphemeralMessage):
    callback_query_id: str = Field(min_length=1)
    update_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    text: str | None = None
    show_alert: bool = False


class BotActorLivePhoto(BotOperation,BotActorRoute):
    photo: BotMediaSource
    video: BotMediaSource
    caption: str = ""
    entities: list[FormattingEntity] | None = None
    inline_keyboard: list[list[BotInlineButton]] | None = None

    @model_validator(mode="after")
    def native_sources(self):
        if self.photo.url is not None or self.video.url is not None:
            raise ValueError("native live photos require cached IDs or multipart uploads")
        validate_text_spans(self.caption,self.entities)
        return self


class BotActorLivePhotoSend(BotActorLivePhoto,BotDirectTopic,SingleDeliveryOptions):
    reply_to: int | None = Field(default=None,gt=0)
    silent: bool | None = None
    protect_content: bool | None = None

    @model_serializer(mode="wrap")
    def existing_delivery_shape(self,handler):
        return omit_absent_delivery(handler(self),retain=("silent","protect_content"))



class BotActorLivePhotoEdit(BotActorLivePhoto):
    message_id: int = Field(gt=0)


class BotActorTopicAction(BotOperation,BotActorChat):
    topic_id: int = Field(gt=0)
    action: Literal["close","reopen","delete","unpin_all"]


class BotActorInlineAnswer(BotOperation):
    sender_id: int = Field(gt=0)
    query_id: str = Field(min_length=1)
    update_key: str | None = Field(default=None,pattern=r"^[0-9a-f]{64}$")
    articles: list[BotInlineArticle] | None = Field(default=None,max_length=50)
    results: list[BotInlineResult] | None = Field(default=None,max_length=50)

    @model_serializer(mode="wrap")
    def compatible_articles(self,handler):
        result=handler(self)
        if self.results is None:
            result.pop("results",None)
        if self.articles is None:
            result.pop("articles",None)
        return result
    cache_time: int | None = Field(default=None,ge=0)
    is_personal: bool | None = None
    next_offset: str | None = None

    @model_validator(mode="after")
    def exact_results(self):
        if (self.articles is None)==(self.results is None):
            raise ValueError("provide articles or typed results")
        items=self.articles if self.articles is not None else self.results
        if len({article.id for article in items})!=len(items):
            raise ValueError("provide distinct native inline result IDs")
        if self.next_offset is not None and len(self.next_offset.encode("utf-8"))>64:
            raise ValueError("native next offset must not exceed 64 UTF-8 bytes")
        return self


class BotActorInlineCallback(BotOperation):
    sender_id: int = Field(gt=0)
    callback_query_id: str = Field(min_length=1)
    inline_message_id: str = Field(min_length=1)
    update_key: str | None = Field(default=None,pattern=r"^[0-9a-f]{64}$")
    text: str | None = None
    show_alert: bool = False


class ManagedBotAccessRead(BotActorRead):
    managed_bot_id: int = Field(gt=0)


class ManagedBotAccessSet(BotOperation,ManagedBotAccessRead):
    is_access_restricted: bool
    added_user_ids: list[Annotated[int,Field(gt=0)]] = Field(default_factory=list)

    @model_validator(mode="after")
    def recipient_selection(self):
        if len(self.added_user_ids)!=len(set(self.added_user_ids)):
            raise ValueError("select distinct native user IDs")
        if not self.is_access_restricted and self.added_user_ids:
            raise ValueError("additional users apply only to a restricted native bot")
        return self


class BotCreate(BotOperation):
    username: str = Field(min_length=1)
    name: str = Field(min_length=1)
    manager_target: str | None = Field(default=None,min_length=1,
        description="Configured manager bot in the same account; omit for BotFather creation.")

    @model_serializer(mode="wrap")
    def legacy_shape(self, handler):
        result = handler(self)
        if result.get("manager_target") is None:
            result.pop("manager_target", None)
        return result


class BotRotate(BotOperation):
    manager_target: str | None = Field(default=None,min_length=1,
        description="Configured manager bot in the same account; omit for BotFather rotation.")

    @model_serializer(mode="wrap")
    def legacy_shape(self,handler):
        value=handler(self)
        if self.manager_target is None:
            value.pop("manager_target",None)
        return value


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


class BusinessWeeklyInterval(StrictModel):
    start_minute: int = Field(ge=0,le=10080)
    end_minute: int = Field(ge=1,le=11520)

    @model_validator(mode="after")
    def valid_interval(self):
        if self.end_minute<=self.start_minute:
            raise ValueError("end must follow start, including wrap into the next week")
        return self


class BusinessHours(StrictModel):
    timezone_id: str = Field(min_length=1)
    weekly_open: list[BusinessWeeklyInterval]


class BusinessHoursSet(AccountOperation):
    hours: BusinessHours | None


class BusinessLocation(StrictModel):
    address: str = Field(min_length=1)
    latitude: float | None = Field(default=None,ge=-90,le=90)
    longitude: float | None = Field(default=None,ge=-180,le=180)

    @model_validator(mode="after")
    def coordinate_pair(self):
        if (self.latitude is None)!=(self.longitude is None):
            raise ValueError("provide both native geographic coordinates or neither")
        return self


class BusinessLocationSet(AccountOperation):
    location: BusinessLocation | None


def native_timestamp(value):
    if value is None:
        return None
    parsed=datetime.fromisoformat(value)
    if parsed.utcoffset() is None or parsed.microsecond:
        raise ValueError("provide a timezone-aware timestamp in whole seconds")
    return parsed.astimezone(timezone.utc).isoformat()


class BusinessIntroValue(StrictModel):
    title: str
    description: str
    keep_sticker: bool = True


class BusinessIntroSet(AccountOperation):
    intro: BusinessIntroValue | None


class BusinessRecipientsValue(StrictModel):
    existing_chats: bool = False
    new_chats: bool = False
    contacts: bool = False
    non_contacts: bool = False
    exclude_selected: bool = False
    recipient_peer_ids: list[Annotated[int,Field(gt=0)]] = Field(default_factory=list)

    @field_validator("recipient_peer_ids")
    @classmethod
    def distinct_recipients(cls,value):
        if len(set(value))!=len(value):
            raise ValueError("select distinct native user IDs")
        return value


class BusinessBotRecipientsValue(BusinessRecipientsValue):
    excluded_peer_ids: list[Annotated[int,Field(gt=0)]] = Field(default_factory=list)

    @field_validator("excluded_peer_ids")
    @classmethod
    def distinct_excluded(cls,value):
        return cls.distinct_recipients(value)


class BusinessBotRightsValue(StrictModel):
    reply: bool = False
    read_messages: bool = False
    delete_sent_messages: bool = False
    delete_received_messages: bool = False
    edit_name: bool = False
    edit_bio: bool = False
    edit_profile_photo: bool = False
    edit_username: bool = False
    view_gifts: bool = False
    sell_gifts: bool = False
    change_gift_settings: bool = False
    transfer_and_upgrade_gifts: bool = False
    transfer_stars: bool = False
    manage_stories: bool = False


class BusinessConnectionValue(StrictModel):
    rights: BusinessBotRightsValue
    recipients: BusinessBotRecipientsValue


class BusinessConnectionSet(AccountOperation):
    bot_id: int = Field(gt=0)
    connection: BusinessConnectionValue | None = Field(
        description="Complete native rights and recipient selection; null disconnects this bot.")


class BusinessPeerRead(AccountScope):
    peer_id: int = Field(gt=0)


class BusinessPeerSet(AccountOperation):
    peer_id: int = Field(gt=0)
    action: Literal["pause","resume","disable"]


class BusinessGreetingValue(StrictModel):
    shortcut_id: int = Field(gt=0)
    recipients: BusinessRecipientsValue
    no_activity_days: int = Field(gt=0)


class BusinessGreetingSet(AccountOperation):
    greeting: BusinessGreetingValue | None


class BusinessAwaySchedule(StrictModel):
    kind: Literal["always","outside_work_hours","custom"]
    start: str | None = None
    end: str | None = None

    _timestamps=field_validator("start","end")(native_timestamp)

    @model_validator(mode="after")
    def interval(self):
        if self.kind=="custom":
            if self.start is None or self.end is None or self.start>=self.end:
                raise ValueError("provide an ordered custom schedule interval")
        elif self.start is not None or self.end is not None:
            raise ValueError("dates belong only to a custom schedule")
        return self


class BusinessAwayValue(StrictModel):
    shortcut_id: int = Field(gt=0)
    recipients: BusinessRecipientsValue
    schedule: BusinessAwaySchedule
    offline_only: bool = False


class BusinessAwaySet(AccountOperation):
    away: BusinessAwayValue | None


class EmojiStatusValue(StrictModel):
    kind: Literal["document","collectible"]
    document_id: int | None = Field(default=None,gt=0)
    collectible_id: int | None = Field(default=None,gt=0)
    until: str | None = None

    _timestamp=field_validator("until")(native_timestamp)

    @model_validator(mode="after")
    def identity(self):
        if self.kind=="document":
            valid=self.document_id is not None and self.collectible_id is None
        else:
            valid=self.collectible_id is not None and self.document_id is None
        if not valid:
            raise ValueError("provide the ID for the selected emoji status kind")
        return self


class EmojiStatusSet(AccountOperation):
    emoji_status: EmojiStatusValue | None


class EmojiStatusList(AccountScope):
    kind: Literal["recent","default","collectible"] = "default"


class PersonalChannelSet(AccountOperation):
    personal_channel_id: int | None

    @field_validator("personal_channel_id")
    @classmethod
    def channel_identity(cls,value):
        if value is not None:
            from .peers import peer_namespace
            try:
                valid=peer_namespace(value)=="channel"
            except TelyxError:
                valid=False
            if not valid:
                raise ValueError("provide a marked channel ID or null to clear")
        return value


class BirthdayValue(StrictModel):
    day: int = Field(ge=1,le=31)
    month: int = Field(ge=1,le=12)
    year: int | None = None

    @model_validator(mode="after")
    def valid_date(self):
        datetime(self.year if self.year is not None else 2000,self.month,self.day)
        return self


class BirthdaySet(AccountOperation):
    birthday: BirthdayValue | None


class QuickReplySelection(AccountScope):
    shortcut_id: int = Field(gt=0)


class QuickReplyOperation(QuickReplySelection,AccountOperation):
    pass


class QuickReplyAppendSelection(AccountOperation):
    shortcut_id: int | None = Field(default=None,gt=0)
    shortcut: str | None = Field(default=None,min_length=1)

    @model_validator(mode="after")
    def selector(self):
        if (self.shortcut_id is None)==(self.shortcut is None):
            raise ValueError("select a shortcut ID or a shortcut name")
        return self


class QuickReplyAppend(QuickReplyAppendSelection,TextContent):
    pass


class QuickReplyAppendPayload(QuickReplyAppendSelection):
    payload: NativePayload


class LocalArtifactSource(MessageRouteFields):
    target: str = Field(min_length=1)


class AccountFileSource(StrictModel):
    artifact_source: LocalArtifactSource | None = None

    @model_validator(mode="after")
    def source_scope(self):
        if (self.artifact is None)!=(self.artifact_source is None):
            raise ValueError("an artifact requires its exact source scope; inline bytes need no source scope")
        return self


class QuickReplyFile(NativeFileContent,AccountFileSource):
    pass


class AccountMediaFile(AccountOperation,FileContent,AccountFileSource):
    pass


class AccountProfilePhotoList(AccountScope):
    offset: int = Field(default=0,ge=0)
    limit: int = Field(default=50,gt=0)


class AccountProfilePhotoUpload(AccountMediaFile):
    kind: Literal["photo","video"] = "photo"
    fallback: bool = False
    video_start_ts: float | None = Field(default=None,ge=0,allow_inf_nan=False)

    @model_validator(mode="after")
    def video_options(self):
        if self.kind != "video" and self.video_start_ts is not None:
            raise ValueError("video start applies only to profile video")
        return self


class AccountProfilePhotoSelect(AccountOperation):
    photo_id: int

    @field_validator("photo_id")
    @classmethod
    def valid_photo_id(cls,value):
        if value==0:
            raise ValueError("provide a native photo ID")
        return value
    fallback: bool = False


class AccountProfilePhotoDelete(AccountOperation):
    photo_id: int

    @field_validator("photo_id")
    @classmethod
    def valid_photo_id(cls,value):
        return AccountProfilePhotoSelect.valid_photo_id(value)


class AccountRingtoneUpload(AccountMediaFile):
    mime_type: str = Field(min_length=1)


class AccountRingtoneRemove(AccountOperation):
    document_id: int

    @field_validator("document_id")
    @classmethod
    def valid_document_id(cls,value):
        if value==0:
            raise ValueError("provide a native document ID")
        return value


class QuickReplyAppendMedia(QuickReplyAppendSelection,QuickReplyFile):
    pass


class QuickReplyEditMedia(QuickReplyOperation,QuickReplyFile):
    shortcut_message_id: int = Field(gt=0)


class QuickReplyEdit(QuickReplyOperation,TextContent):
    shortcut_message_id: int = Field(gt=0)


class QuickReplyRename(QuickReplyOperation):
    shortcut: str = Field(min_length=1)


class QuickReplyOrder(AccountOperation):
    order: list[Annotated[int,Field(gt=0)]]

    @field_validator("order")
    @classmethod
    def distinct_ids(cls,values):
        if len(set(values))!=len(values):
            raise ValueError("select each native shortcut once")
        return values


class QuickReplyDeleteMessages(QuickReplyOperation):
    shortcut_message_ids: list[Annotated[int,Field(gt=0)]] = Field(min_length=1)

    @field_validator("shortcut_message_ids")
    @classmethod
    def distinct_ids(cls,values):
        if len(set(values))!=len(values):
            raise ValueError("select distinct shortcut message IDs")
        return values


class QuickReplySend(Operation):
    shortcut_id: int = Field(gt=0)
    shortcut_message_ids: list[Annotated[int,Field(gt=0)]] | None = None

    @field_validator("shortcut_message_ids")
    @classmethod
    def distinct_ids(cls,values):
        if values is not None and len(set(values))!=len(values):
            raise ValueError("select distinct shortcut message IDs")
        return values


class ChatSendAsSet(Operation):
    send_as_id: int

    @field_validator("send_as_id")
    @classmethod
    def exact_peer(cls,value):
        if value == 0:
            raise ValueError("select an exact marked native peer ID")
        return value


class InteractionScope(Scope):
    topic_id: int | None = Field(default=None, gt=0)
    thread_peer_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def thread_kind(self):
        if self.topic_id is not None and self.thread_peer_id is not None:
            raise ValueError("select a forum topic or a monoforum user thread")
        return self


MessageFilter = Literal["all","photos","videos","photo_video","documents","links","music",
                        "voice","gif","round_video","polls","pinned"]


class PaidMessageRevenue(Scope):
    thread_peer_id: int | None = Field(default=None,gt=0)


class MessageSearch(InteractionScope):
    query: str = ""
    filter: MessageFilter = "all"
    limit: int = Field(default=20, gt=0)
    before_id: int | None = Field(default=None, gt=0)


ProfileColorKind = Literal["message","profile"]
ProfileTab = Literal["posts","gifts","media","files","music","voice","links","gifs"]


class ProfileColorCatalog(AccountScope):
    kind: ProfileColorKind


class ProfileColorValue(StrictModel):
    color_id: int | None = Field(default=None,ge=0,le=2**31-1)
    background_emoji_id: int | None = Field(default=None,gt=0,le=2**63-1)


class ProfileColorChange(StrictModel):
    kind: ProfileColorKind
    value: ProfileColorValue | None = Field(description="Replace selected palette and pattern; null restores provider default. A custom profile palette may replace a collectible emoji status.")


class AccountProfileColorSet(AccountOperation,ProfileColorChange):
    pass


class ChatProfileColorSet(Operation,ProfileColorChange):
    pass


class AccountProfileTabSet(AccountOperation):
    tab: ProfileTab


class ChatProfileTabSet(Operation):
    tab: ProfileTab


class ProfileMusicList(AccountScope):
    offset: int = Field(default=0,ge=0,le=2**31-1)
    limit: int = Field(default=50,gt=0)


class ProfileMusicSource(StrictModel):
    marked_id: int
    message_id: int = Field(gt=0,le=2**31-1)
    saved_peer_id: int | None = None

    _peer=field_validator("marked_id")(valid_marked_peer)

    @field_validator("saved_peer_id")
    @classmethod
    def native_saved_peer(cls,value):
        return None if value is None else valid_marked_peer(value)


class ProfileMusicSourceRead(AccountScope):
    source: ProfileMusicSource


class ProfileMusicSet(AccountOperation):
    document_id: int = Field(ge=-(2**63),le=2**63-1)
    present: bool
    source: ProfileMusicSource | None = None
    after_document_id: int | None = Field(default=None,ge=-(2**63),le=2**63-1,
        description="When saving/moving, place after this currently saved song; omitted places first.")

    @model_validator(mode="after")
    def native_intent(self):
        if not self.document_id or self.after_document_id==0 or self.after_document_id==self.document_id:
            raise ValueError("provide distinct nonzero native document IDs")
        if not self.present and (self.source is not None or self.after_document_id is not None):
            raise ValueError("a removal selects only its saved document ID")
        return self


class SavedDialogsList(AccountScope):
    offset: int = Field(default=0,ge=0)
    limit: int = Field(default=50,gt=0)
    pinned_only: bool = False


class SavedDialogRead(AccountScope):
    saved_peer_id: int

    @field_validator("saved_peer_id")
    @classmethod
    def native_peer(cls,value):
        return valid_marked_peer(value)


class SavedHistory(SavedDialogRead):
    limit: int = Field(default=20,gt=0)
    before_id: int | None = Field(default=None,gt=0,le=2**31-1)


class SavedSearch(SavedHistory):
    query: str = ""
    filter: MessageFilter = "all"
    tags: list[ChatReactionChoice] = Field(default_factory=list)

    _distinct=field_validator("tags")(distinct_reaction_choices)


class SavedDialogPin(SavedDialogRead,AccountOperation):
    pinned: bool


class SavedDialogOrder(AccountOperation):
    peer_ids: list[int]

    @field_validator("peer_ids")
    @classmethod
    def exact_order(cls,value):
        if len(set(value))!=len(value):
            raise ValueError("provide distinct selected peer IDs")
        return [valid_marked_peer(mid) for mid in value]


class SavedDialogClear(SavedDialogRead,AccountOperation):
    max_id: int | None = Field(default=None,gt=0,le=2**31-1,
        description="Delete saved messages through this ID; omitted uses the observed top saved message. Does not delete original chat messages.")


class SavedTagsRead(AccountScope):
    saved_peer_id: int | None = None

    @field_validator("saved_peer_id")
    @classmethod
    def native_peer(cls,value):
        return None if value is None else valid_marked_peer(value)


class SavedTagTitleSet(AccountOperation):
    reaction: ChatReactionChoice
    title: str | None = Field(default=None,description="Explicit tag title; null or empty removes the title.")


class SavedMessageTagsSet(SavedDialogRead,AccountOperation):
    message_id: int = Field(gt=0,le=2**31-1)
    tags: list[ChatReactionChoice]

    _distinct=field_validator("tags")(distinct_reaction_choices)


class BotStart(Operation):
    start_param: str = Field(min_length=1,max_length=64,pattern=r"^[A-Za-z0-9_-]+$",
        description="Native deep-link parameter (not a URL); use a synthetic test value.")
    source_target: str | None = Field(default=None,min_length=1,
        description="Configured bot for a group start; omit when the target itself is the bot.")


class BotSharePeers(Operation):
    button: PayloadButton
    peer_ids: list[int] = Field(min_length=1,
        description="Explicit existing native marked IDs to share; no automatic peer selection.")

    @field_validator("peer_ids")
    @classmethod
    def distinct_native_peers(cls,value):
        from .peers import peer_namespace
        if len(set(value))!=len(value):
            raise ValueError("provide distinct selected peer IDs")
        for mid in value:
            try:
                peer_namespace(mid)
            except TelyxError:
                raise ValueError("provide exact native marked peer IDs") from None
        return value


class InlineQueryRead(InteractionScope):
    source_target: str = Field(min_length=1,description="Configured inline bot in the same account/network.")
    query: str = ""
    offset: str = ""
    latitude: float | None = Field(default=None,ge=-90,le=90,allow_inf_nan=False)
    longitude: float | None = Field(default=None,ge=-180,le=180,allow_inf_nan=False)

    @model_validator(mode="after")
    def explicit_location(self):
        if (self.latitude is None)!=(self.longitude is None):
            raise ValueError("provide both coordinates or omit location")
        return self


class InlineResultSend(Operation,SendRouteFields):
    source_target: str = Field(min_length=1)
    query_ref: str = Field(pattern=r"^[0-9a-f]{64}$")
    result_ref: str = Field(pattern=r"^[0-9a-f]{64}$")
    reply_to: int | None = Field(default=None,gt=0)
    silent: bool | None = None


class MessageTranslation(InteractionScope):
    message_ids: list[Annotated[int, Field(gt=0, le=2**31-1)]] = Field(min_length=1)
    to_lang: str = Field(min_length=1, description="Native target language code (Telegram ISO 639-1).")

    @field_validator("message_ids")
    @classmethod
    def distinct_message_ids(cls, values):
        if len(values) != len(set(values)):
            raise ValueError("provide distinct native message IDs")
        return values


class StickerSetsList(AccountScope):
    kind: Literal["stickers", "custom_emoji", "masks"] = "stickers"


class StickerSetRead(AccountScope):
    short_name: str = Field(min_length=1, description="Exact Telegram sticker set short name.")


NativeDocumentID = (Annotated[int, Field(ge=-(2**63), le=2**63-1)] |
                    Annotated[str, Field(pattern=r"^-?(0|[1-9][0-9]{0,18})$")])


class CustomEmojiRead(AccountScope):
    document_ids: list[NativeDocumentID] = Field(min_length=1,
        description="Native custom emoji document IDs; decimal strings preserve Bot API IDs exactly.")

    @field_validator("document_ids")
    @classmethod
    def normalize_ids(cls, values):
        ids = [int(value) for value in values]
        if any(not -(2**63) <= mid <= 2**63-1 for mid in ids):
            raise ValueError("document ID is outside the native signed 64-bit range")
        if len(ids) != len(set(ids)):
            raise ValueError("provide distinct native document IDs")
        return ids


class InteractionMessage(InteractionScope):
    message_id: int = Field(gt=0)


class InteractionOperation(InteractionMessage, Operation):
    pass


class MessageModerateDelete(Operation,MessageRouteFields):
    message_ids: list[Annotated[int,Field(gt=0)]] = Field(min_length=1)

    @field_validator("message_ids")
    @classmethod
    def distinct_message_ids(cls,value):
        if len(value)!=len(set(value)):
            raise ValueError("provide distinct native message IDs")
        return value


class LiveLocationEdit(InteractionOperation,LiveLocationFields):
    pass


class SuggestedPostPropose(Send):
    schedule_at: str | None = None

    _timestamp=field_validator("schedule_at")(native_timestamp)


class SuggestedPostProposeMedia(SendMedia):
    schedule_at: str | None = None

    _timestamp=field_validator("schedule_at")(native_timestamp)


class RoutedPayload(Operation,SendRouteFields):
    payload: NativePayload
    reply_to: int | None = Field(default=None,gt=0)


class SuggestedPostProposePayload(RoutedPayload):
    schedule_at: str | None = None

    _timestamp=field_validator("schedule_at")(native_timestamp)


class SuggestedPostDecide(InteractionOperation):
    approve: bool
    schedule_at: str | None = None
    reject_comment: str | None = None

    _timestamp=field_validator("schedule_at")(native_timestamp)

    @model_validator(mode="after")
    def decision_fields(self):
        if (self.approve and self.reject_comment is not None) or (
                not self.approve and self.schedule_at is not None):
            raise ValueError("schedule belongs to approval; comment belongs to rejection")
        return self


class MessageReactionsSet(InteractionOperation):
    reactions: list[ChatReactionChoice]

    @model_validator(mode="after")
    def distinct_reactions(self):
        distinct_reaction_choices(self.reactions)
        return self


class MessagePinSet(InteractionOperation):
    pinned: bool
    silent: bool | None = None
    one_side: bool | None = None


class PollOperation(InteractionOperation):
    poll_id: int


class PollVote(PollOperation):
    option_sha256: list[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]]

    @field_validator("option_sha256")
    @classmethod
    def exact_options(cls, values):
        if len(set(values)) != len(values) or any(not re.fullmatch(r"[a-f0-9]{64}", v) for v in values):
            raise ValueError("select distinct native poll option SHA-256 references")
        return values


class PollCreate(InteractionScope, Operation, SendRouteFields):
    question: TextContent
    answers: list[TextContent] = Field(min_length=2)
    public_voters: bool = False
    multiple_choice: bool = False
    quiz: bool = False
    correct_answers: list[int] | None = None
    open_answers: bool = False
    revoting_disabled: bool = False
    shuffle_answers: bool = False
    hide_results_until_close: bool = False

    @model_serializer(mode="wrap")
    def compatible_sender(self,handler):
        result=handler(self)
        if result.get("send_as_id") is None:
            result.pop("send_as_id",None)
        return result

    @model_validator(mode="after")
    def validate_quiz(self):
        if self.quiz != bool(self.correct_answers):
            raise ValueError("a quiz requires explicit correct answer indices; ordinary polls do not")
        if self.correct_answers is not None:
            if (len(set(self.correct_answers)) != len(self.correct_answers)
                    or any(not 0 <= i < len(self.answers) for i in self.correct_answers)):
                raise ValueError("select distinct answer indices from the requested answers")
        return self


class ScheduledOperation(InteractionScope, Operation):
    scheduled_id: int = Field(gt=0)


class ScheduledTiming(StrictModel):
    schedule_at: str = Field(description="Timezone-aware ISO 8601 timestamp, whole seconds.")
    repeat_period: int | None = Field(default=None, gt=0)

    @field_validator("schedule_at")
    @classmethod
    def native_date(cls, value):
        value = datetime.fromisoformat(value)
        if value.tzinfo is None or value.utcoffset() is None or value.microsecond:
            raise ValueError("provide a timezone-aware native timestamp with whole seconds")
        return value.astimezone(timezone.utc).isoformat()

    @property
    def schedule_date(self):
        return datetime.fromisoformat(self.schedule_at)


class ScheduledContent(InteractionScope,Operation,TextContent,ScheduledTiming):
    pass


class ScheduledCreateMedia(SendMedia,ScheduledTiming):
    pass


class ScheduledCreatePayload(RoutedPayload,ScheduledTiming):
    pass


class ScheduledEditMedia(ScheduledOperation,NativeFileContent,ScheduledTiming):
    pass


class ScheduledEditPayload(ScheduledOperation,ScheduledTiming):
    payload: NativePayload


class ScheduledCreate(ScheduledContent, SendRouteFields):
    @model_serializer(mode="wrap")
    def compatible_sender(self,handler):
        result=handler(self)
        if result.get("send_as_id") is None:
            result.pop("send_as_id",None)
        return result


class ScheduledEdit(ScheduledContent, ScheduledOperation):
    pass


@dataclass(frozen=True)
class MethodContract:
    model: type[StrictModel] | None
    description: str
    effect: Literal["read", "local_write", "message_mutation", "bot_mutation", "membership_mutation", "account_mutation", "scenario"] = "read"
    scenario: bool = False
    scenario_omit: tuple[str, ...] = ()
    token_reference: bool = False
    account_wide: bool = False


# An action is registered once here; Core, API/CLI/MCP discovery, operation
# reconciliation and scenario eligibility consume the same explicit contract.
CORE_METHODS = {
    "story_can_send": MethodContract(Scope, "Check native eligibility and remaining active story slots for the selected own account or channel; no publication.", scenario=True, account_wide=True),
    "story_active_list": MethodContract(Scope, "Read selected peer active Stories and native read pointer; does not mark stories read or increment views.", scenario=True, account_wide=True),
    "story_archive_list": MethodContract(StoryPage, "Read selected owned account/channel archived Stories with native ID continuation.", scenario=True, account_wide=True),
    "story_pinned_list": MethodContract(StoryPage, "Read selected peer profile-pinned Stories and top-pinned IDs with native continuation.", scenario=True, account_wide=True),
    "story_read": MethodContract(StorySelection, "Read exact story ID and available metadata in the selected owner scope without recording a view.", scenario=True, account_wide=True),
    "story_views_read": MethodContract(StorySelection, "Read exact native story view, forward and reaction counters; no view effect.", scenario=True, account_wide=True),
    "story_interactions_list": MethodContract(StoryInteractionsPage, "Read owned story viewers or authorized channel story reactions with native opaque continuation and scoped related peers.", scenario=True, account_wide=True),
    "story_download_artifact": MethodContract(StorySelection, "Download permitted media (photo/video) from an exact story into the existing private peer artifact storage; no view or read effect.", "local_write", scenario=True, account_wide=True),
    "story_send": MethodContract(StorySend, "Publish a native photo/video story as the selected own account or channel, with explicit audience, caption, expiry and protection; verify native acknowledgement and readback.", "message_mutation", scenario=True, account_wide=True),
    "story_edit": MethodContract(StoryEdit, "Edit the exact owned or administered story caption and/or personal audience; preserve omitted fields.", "message_mutation", scenario=True, account_wide=True),
    "story_edit_media": MethodContract(StoryEditMedia, "Replace exact owned or administered story photo/video, optionally editing caption and personal audience; verify native readback.", "message_mutation", scenario=True, account_wide=True),
    "story_pin_set": MethodContract(StoryPin, "Pin or unpin exact owned or administered story on its profile, verifying native state.", "message_mutation", scenario=True, account_wide=True),
    "story_delete": MethodContract(StoryOperation, "Delete exact owned or administered story; verify native acknowledgement and absence.", "message_mutation", scenario=True, account_wide=True),
    "story_mark_read": MethodContract(StoryMarkRead, "Explicitly advance the selected peer story read pointer through an exact active story ID; separate from fetching and viewing.", "message_mutation", scenario=True, account_wide=True),
    "story_record_view": MethodContract(StoryOperation, "Explicitly record a view of one selected native story after viewing; acknowledge provider response without claiming a counter delta.", "message_mutation", scenario=True, account_wide=True),
    "capabilities": MethodContract(Capabilities, "Read current replay prefix and discover local runtime and public method contracts. Search by task words or request an exact method schema; omit filters for the full inventory. No Telegram call."),
    "account_message_effects_list": MethodContract(AccountScope, "Read native animated message effects and their actual Premium requirements.", scenario=True, account_wide=True),
    "account_entitlements_read": MethodContract(AccountScope, "Read verified own Premium flag and native purchase eligibility, feature order and applicable free/Premium limits.", scenario=True, account_wide=True),
    "account_premium_options": MethodContract(AccountScope, "Read actual native Premium subscription options without opening checkout or exposing payment URLs.", scenario=True, account_wide=True),
    "account_stars_balance": MethodContract(AccountScope, "Read own native Stars balance, preserving fractional nanos.", scenario=True, account_wide=True),
    "account_stars_transactions": MethodContract(StarsTransactions, "Read and list native Stars transactions for the selected user account with exact integer amounts, status, receipt references and continuation. No purchase or refund.", scenario=True, account_wide=True),
    "account_stars_subscriptions": MethodContract(StarsSubscriptions, "Read active/expired/cancelled Stars subscription inventory and native missing-balance indication with continuation.", scenario=True, account_wide=True),
    "account_stars_topup_options": MethodContract(AccountScope, "Read native Stars top-up options and currency minor-unit amounts, without purchasing.", scenario=True, account_wide=True),
    "account_premium_gift_options": MethodContract(AccountScope, "Read native Premium gift-code options, without purchasing or redeeming.", scenario=True, account_wide=True),
    "account_star_gifts_inventory": MethodContract(StarGiftsInventory, "List owned and received native Star Gifts, including hidden gifts, with provider continuation; no financial effect.", scenario=True, account_wide=True),
    "account_star_gifts_catalog": MethodContract(AccountScope, "Read native Star gift catalog, price, availability and entitlement metadata without buying.", scenario=True, account_wide=True),
    "account_autosave_read": MethodContract(AccountScope, "Read native media autosave defaults and permitted peer exceptions.", scenario=True, account_wide=True),
    "account_autosave_set": MethodContract(AccountAutoSaveSet, "Patch native autosave settings for one category or exact peer, preserving omitted settings; verify readback.", "account_mutation", scenario=True, account_wide=True),
    "account_ringtones_list": MethodContract(AccountScope, "List saved native notification sound IDs and metadata without file references.", scenario=True, account_wide=True),
    "account_profile_photos_list": MethodContract(AccountProfilePhotoList, "Read own current, fallback and historical profile photo/video IDs and metadata with native continuation.", scenario=True, account_wide=True),
    "account_profile_photo_upload": MethodContract(AccountProfilePhotoUpload, "Upload an own profile photo or video and verify the exact native current/fallback identity.", "account_mutation", scenario=True, account_wide=True),
    "account_profile_photo_select": MethodContract(AccountProfilePhotoSelect, "Select a previously uploaded own photo as the current or fallback profile photo, with native readback.", "account_mutation", scenario=True, account_wide=True),
    "account_profile_photo_delete": MethodContract(AccountProfilePhotoDelete, "Delete one exact own profile photo/video and verify absence.", "account_mutation", scenario=True, account_wide=True),
    "account_ringtone_upload": MethodContract(AccountRingtoneUpload, "Upload and save a native notification sound, retaining the provider-converted document identity and readback.", "account_mutation", scenario=True, account_wide=True),
    "account_ringtone_remove": MethodContract(AccountRingtoneRemove, "Remove one exact saved notification sound and verify absence.", "account_mutation", scenario=True, account_wide=True),
    "business_chat_links_list": MethodContract(AccountScope, "List owned Business chat links by stable reference, prepared message, entities and view count; do not resolve links.", scenario=True, account_wide=True),
    "business_chat_link_read": MethodContract(BusinessChatLinkReference, "Retrieve the shareable link of one exact owned Business chat link without incrementing views; direct only.", account_wide=True),
    "business_chat_link_create": MethodContract(BusinessChatLinkCreate, "Create a native Business chat link with prepared text, formatting and title; verify new provider identity.", "account_mutation", scenario=True, account_wide=True),
    "business_chat_link_edit": MethodContract(BusinessChatLinkEdit, "Replace prepared text, formatting and title of one exact owned Business chat link; verify readback.", "account_mutation", scenario=True, account_wide=True),
    "business_chat_link_delete": MethodContract(BusinessChatLinkDelete, "Delete one exact owned Business chat link, without changing chats or sending messages.", "account_mutation", scenario=True, account_wide=True),
    "business_profile_read": MethodContract(AccountScope, "Read actual own Business hours, location, intro and automated message configuration plus current Premium entitlement.", scenario=True, account_wide=True),
    "business_hours_set": MethodContract(BusinessHoursSet, "Replace or clear native Business hours with normalized weekly intervals and provider readback.", "account_mutation", scenario=True, account_wide=True),
    "business_location_set": MethodContract(BusinessLocationSet, "Replace or clear Business public location with optional exact coordinates; verify native profile.", "account_mutation", scenario=True, account_wide=True),
    "business_intro_set": MethodContract(BusinessIntroSet, "Replace or clear native Business introduction text; preserve current sticker unless explicitly removed. Verify native profile.", "account_mutation", scenario=True, account_wide=True),
    "business_greeting_set": MethodContract(BusinessGreetingSet, "Configure or disable Business greeting using an existing Quick Reply and explicit recipients; verify native profile.", "account_mutation", scenario=True, account_wide=True),
    "business_away_set": MethodContract(BusinessAwaySet, "Configure or disable Business away message with native schedule, Quick Reply and recipients; verify native profile.", "account_mutation", scenario=True, account_wide=True),
    "account_emoji_status_list": MethodContract(EmojiStatusList, "List recent, default or available collectible emoji statuses from Telegram without purchasing anything.", scenario=True, account_wide=True),
    "account_emoji_status_set": MethodContract(EmojiStatusSet, "Set or clear an explicit native document or collectible emoji status; verify actual profile.", "account_mutation", scenario=True, account_wide=True),
    "account_personal_channels_list": MethodContract(AccountScope, "List provider-eligible public personal channels for the selected profile.", scenario=True, account_wide=True),
    "account_personal_channel_set": MethodContract(PersonalChannelSet, "Associate or clear an exact eligible personal channel; verify profile readback.", "account_mutation", scenario=True, account_wide=True),
    "business_connection_set": MethodContract(BusinessConnectionSet, "Connect, replace native rights/recipients, or disconnect the exact Business bot; verify inventory and any provider replacement.", "account_mutation", scenario=True, account_wide=True),
    "business_peer_read": MethodContract(BusinessPeerRead, "Read native connected-bot state of the exact private chat without exposing its management URL.", scenario=True, account_wide=True),
    "business_peer_set": MethodContract(BusinessPeerSet, "Pause, resume, or disable a connected Business bot in the exact private chat; verify native peer settings.", "account_mutation", scenario=True, account_wide=True),
    "business_connected_bots_list": MethodContract(AccountScope, "Read connected Business bots, native rights and recipient selectors without credentials.", scenario=True, account_wide=True),
    "account_extended_profile_read": MethodContract(AccountScope, "Read verified own birthday, Premium, emoji status and personal channel references; no session credentials.", scenario=True, account_wide=True),
    "account_birthday_set": MethodContract(BirthdaySet, "Set or clear own birthday (year optional), with actual provider readback.", "account_mutation", scenario=True, account_wide=True),
    "quick_reply_list": MethodContract(AccountScope, "List native Quick Reply shortcuts and count/top ID, separate from ordinary message identities.", scenario=True, account_wide=True),
    "quick_reply_read": MethodContract(QuickReplySelection, "Read exact native Quick Reply shortcut and its message namespace, safe content metadata and completeness.", scenario=True, account_wide=True),
    "quick_reply_append": MethodContract(QuickReplyAppend, "Create a named shortcut or append a formatted text message to a selected shortcut; verify exact native template ID.", "account_mutation", scenario=True, account_wide=True),
    "quick_reply_append_payload": MethodContract(QuickReplyAppendPayload, "Create or append a native contact or location template in the selected Quick Reply namespace; return verified payload metadata, never private payload fields.", "account_mutation", scenario=True, account_wide=True),
    "quick_reply_append_media": MethodContract(QuickReplyAppendMedia, "Create or append a native file template (document/photo/audio/video/sticker where supported), using inline bytes or an explicitly scoped artifact; verify the template.", "account_mutation", scenario=True, account_wide=True),
    "quick_reply_edit_media": MethodContract(QuickReplyEditMedia, "Replace the selected native Quick Reply file template and caption, using inline bytes or an explicitly scoped artifact; verify readback.", "account_mutation", scenario=True, account_wide=True),
    "quick_reply_edit": MethodContract(QuickReplyEdit, "Edit exact text/entities of a Quick Reply message in the selected shortcut namespace.", "account_mutation", scenario=True, account_wide=True),
    "quick_reply_rename": MethodContract(QuickReplyRename, "Rename one exact native shortcut and verify inventory.", "account_mutation", scenario=True, account_wide=True),
    "quick_reply_order": MethodContract(QuickReplyOrder, "Set native shortcut order using all currently existing shortcut IDs.", "account_mutation", scenario=True, account_wide=True),
    "quick_reply_delete_messages": MethodContract(QuickReplyDeleteMessages, "Delete explicitly selected Quick Reply template messages, not ordinary chat messages.", "account_mutation", scenario=True, account_wide=True),
    "quick_reply_delete": MethodContract(QuickReplyOperation, "Delete one exact Quick Reply shortcut and its own templates.", "account_mutation", scenario=True, account_wide=True),
    "quick_reply_send": MethodContract(QuickReplySend, "Deliver an exact selected shortcut or selected messages to an authorized private user; correlate native output message IDs and verify actual content.", "message_mutation", scenario=True, account_wide=True),
    "chat_send_as_read": MethodContract(Scope, "List eligible native send-as identities and verified stored default for this chat; distinguish Premium eligibility.", scenario=True, account_wide=True),
    "chat_send_as_set": MethodContract(ChatSendAsSet, "Set the native chat-level default send-as identity used for sends, reactions and votes; verify actual readback.", "message_mutation", scenario=True, account_wide=True),
    "account_owned_bots_list": MethodContract(AccountScope, "List owned bots (find bots owned by the verified account), active usernames and safe native identities; no tokens.", scenario=True, account_wide=True),
    "message_search": MethodContract(MessageSearch, "Find media or search messages by text in the selected peer; optional exact forum/monoforum thread and media filter, with continuation.", scenario=True, account_wide=True),
    "bot_start": MethodContract(BotStart, "Invoke native bot deep-link start in the selected private or group chat, verify native command acknowledgement/readback and distinguish parameter echo from bot receipt.", "message_mutation", scenario=True, account_wide=True),
    "bot_share_peers": MethodContract(BotSharePeers, "Answer the exact current native request-peer button with explicitly selected authorized existing peers; verify native service message.", "message_mutation", scenario=True, account_wide=True),
    "inline_query_read": MethodContract(InlineQueryRead, "Query a configured inline bot in the selected destination context; retain exact result references and native continuation.", scenario=True, account_wide=True),
    "inline_result_send": MethodContract(InlineResultSend, "Send one retained inline result to its verified destination; native via-bot and message readback.", "message_mutation", scenario=True, account_wide=True),
    "suggested_post_read": MethodContract(InteractionMessage, "Read an exact native Monoforum proposal, including paid price metadata and current approval state.", scenario=True, account_wide=True),
    "suggested_post_propose_free": MethodContract(SuggestedPostPropose, "Send a free formatted-text proposal or reply with a free counterproposal in a native channel direct-message thread; verify proposal readback.", "message_mutation", scenario=True, account_wide=True),
    "suggested_post_propose_media_free": MethodContract(SuggestedPostProposeMedia, "Propose a free native channel direct-message post or counterproposal with uploaded media; verify content, thread and proposal.", "message_mutation", scenario=True, account_wide=True),
    "suggested_post_propose_payload_free": MethodContract(SuggestedPostProposePayload, "Propose a free native channel direct-message post or counterproposal with a contact or location payload; verify content and proposal.", "message_mutation", scenario=True, account_wide=True),
    "suggested_post_decide_free": MethodContract(SuggestedPostDecide, "Approve or reject an exact free incoming native suggested post; verify proposal state. Paid effects remain outside this method.", "message_mutation", scenario=True, account_wide=True),
    "paid_message_revenue_read": MethodContract(PaidMessageRevenue, "Read native non-refunded Stars spent by a selected user on paid messages to the account or its direct-message channel; not net settlement.", scenario=True, account_wide=True),
    "invoice_form_read": MethodContract(InteractionMessage, "Read the native payment form for one exact invoice message; correlate merchant, price, currency and test flag without exposing payment credentials or submitting payment.", scenario=True, account_wide=True),
    "message_translate": MethodContract(MessageTranslation, "Translate explicitly selected verified peer or thread messages through native Telegram; retain positional IDs and native entities.", scenario=True, account_wide=True),
    "message_transcribe": MethodContract(InteractionOperation, "Initiate native transcription of one verified message, potentially consuming Telegram trial allowance. Reuse operation ID; pending text is not final; observe message_transcription updates.", "message_mutation", scenario=True, account_wide=True),
    "sticker_sets_list": MethodContract(StickerSetsList, "List native installed regular, mask or custom emoji sticker sets; no install or publish.", scenario=True, account_wide=True),
    "sticker_set_read": MethodContract(StickerSetRead, "Read an exact named Telegram sticker or custom emoji set and document metadata, without file references or pack changes.", scenario=True, account_wide=True),
    "custom_emoji_read": MethodContract(CustomEmojiRead, "Resolve selected native custom emoji document IDs (including exact Bot API decimal strings) to safe metadata; report missing IDs.", scenario=True, account_wide=True),
    "message_read_receipts": MethodContract(InteractionMessage, "Read native private outgoing read date or selected group message read participants, distinguishing unavailable evidence.", scenario=True, account_wide=True),
    "message_moderate_delete": MethodContract(MessageModerateDelete, "Delete exact selected messages as an authorized chat administrator, verify native absence; no purge by sender or history.", "message_mutation", scenario=True, account_wide=True),
    "message_interaction_read": MethodContract(InteractionMessage, "Read actual exact message pin, reactions and poll state with native option references and partial-result evidence.", scenario=True, account_wide=True),
    "message_reactions_set": MethodContract(MessageReactionsSet, "Replace the selected native account context's ordinary/custom reactions, empty clears; verify actual readback; no paid reaction.", "message_mutation", scenario=True, account_wide=True),
    "live_location_edit": MethodContract(LiveLocationEdit, "Edit one exact outgoing live-location message in the selected peer/topic/thread.", "message_mutation", scenario=True, account_wide=True),
    "live_location_stop": MethodContract(InteractionOperation, "Stop one exact outgoing live-location message and verify native readback.", "message_mutation", scenario=True, account_wide=True),
    "message_pin_set": MethodContract(MessagePinSet, "Set pin state for one exact message with explicit native notification and one-sided options.", "message_mutation", scenario=True, account_wide=True),
    "poll_create": MethodContract(PollCreate, "Create an ordinary poll or quiz with exact question, answer text/entities and native settings; verify provider message and poll identity.", "message_mutation", scenario=True, account_wide=True),
    "poll_vote": MethodContract(PollVote, "Select exact native poll options by observed digest, empty retracts where permitted; verify vote readback.", "message_mutation", scenario=True, account_wide=True),
    "poll_close": MethodContract(PollOperation, "Close an exact native poll by message and poll ID; verify closed state.", "message_mutation", scenario=True, account_wide=True),
    "scheduled_list": MethodContract(InteractionScope, "Read the native scheduled queue, separate from normal message IDs.", scenario=True, account_wide=True),
    "scheduled_create": MethodContract(ScheduledCreate, "Schedule explicit text and optional native repeat interval in the selected peer/thread; verify the queued message.", "message_mutation", scenario=True, account_wide=True),
    "scheduled_create_media": MethodContract(ScheduledCreateMedia, "Schedule native file media and caption, optionally using a scoped artifact; verify queue identity and content.", "message_mutation", scenario=True, account_wide=True),
    "scheduled_create_payload": MethodContract(ScheduledCreatePayload, "Schedule an explicitly provided contact or location payload and verify the native queue entry.", "message_mutation", scenario=True, account_wide=True),
    "scheduled_edit_media": MethodContract(ScheduledEditMedia, "Replace media/caption and schedule of one exact queued message; verify queue identity and content.", "message_mutation", scenario=True, account_wide=True),
    "scheduled_edit_payload": MethodContract(ScheduledEditPayload, "Replace the native contact/location payload and schedule of one exact queue entry, where supported.", "message_mutation", scenario=True, account_wide=True),
    "scheduled_edit": MethodContract(ScheduledEdit, "Replace text and schedule of one exact queued message, never a normal message ID.", "message_mutation", scenario=True, account_wide=True),
    "scheduled_cancel": MethodContract(ScheduledOperation, "Cancel one exact scheduled message; verify native removal without send.", "message_mutation", scenario=True, account_wide=True),
    "scheduled_send": MethodContract(ScheduledOperation, "Send one exact queued message now; correlate scheduled and real IDs and readback.", "message_mutation", scenario=True, account_wide=True),
    "account_identity": MethodContract(AccountScope, "Read and verify account identity: connect/reuse the selected enrolled user account without target selection.", scenario=True),
    "chat_create": MethodContract(ChatCreate, "Create an explicitly selected basic group, supergroup, broadcast channel or forum with native acknowledgement, creator readback and durable identity. Use peer_associate on the returned marked ID.", "account_mutation", scenario=True, account_wide=True),
    "folder_list": MethodContract(AccountScope, "List native custom/shared dialog filters, order, tag state and permitted peer references.", scenario=True, account_wide=True),
    "folder_set": MethodContract(FolderSet, "Create or patch an exact native dialog filter ID; preserve omitted fields and verify provider readback.", "account_mutation", scenario=True, account_wide=True),
    "folder_delete": MethodContract(FolderOperation, "Delete one explicit account-local dialog filter, not its chats or membership.", "account_mutation", scenario=True, account_wide=True),
    "folder_order": MethodContract(FolderOrder, "Set explicit native folder order; provider determines eligible IDs.", "account_mutation", scenario=True, account_wide=True),
    "folder_tags_set": MethodContract(FolderTags, "Enable or disable native folder tags; verify account state.", "account_mutation", scenario=True, account_wide=True),
    "folder_invites_list": MethodContract(FolderSelection, "List exported shared-folder invitation metadata and stable digest references, not private links.", scenario=True, account_wide=True),
    "folder_invite_link": MethodContract(FolderInviteReference, "Return one explicitly selected private shared-folder invite link; direct only, no retained scenario result.", account_wide=True),
    "folder_invite_inspect": MethodContract(FolderInviteInspect, "Inspect a native shared-folder invite, including existing imported folder and missing/available peers; do not join.", scenario=True, account_wide=True),
    "folder_invite_export": MethodContract(FolderInviteExport, "Export selected folder peers; Telegram may convert selected basic groups to supergroups. Verify the new invite and migration identity; return a digest reference.", "account_mutation", scenario=True, account_wide=True),
    "folder_invite_edit": MethodContract(FolderInviteEdit, "Patch exact exported shared-folder invite title and/or peers; verify readback.", "account_mutation", scenario=True, account_wide=True),
    "folder_invite_delete": MethodContract(FolderInviteDelete, "Revoke one exact exported shared-folder link, without leaving chats.", "account_mutation", scenario=True, account_wide=True),
    "folder_invite_join": MethodContract(FolderInviteJoin, "Import an explicit shared-folder invite and only the selected peers; verify native folder identity and membership.", "account_mutation", scenario=True, account_wide=True),
    "folder_invite_join_reference": MethodContract(FolderInviteJoinReference, "Import an exact shared-folder invite from an authorized same-network account by digest reference and explicit peers; no private link in scenario or operation evidence.", "account_mutation", scenario=True, account_wide=True),
    "folder_updates_read": MethodContract(FolderSelection, "Read native missing peers recently added to an imported shared folder.", scenario=True, account_wide=True),
    "folder_updates_join": MethodContract(FolderUpdatesJoin, "Join selected missing peers in an imported shared folder; verify membership and folder readback.", "account_mutation", scenario=True, account_wide=True),
    "folder_updates_hide": MethodContract(FolderOperation, "Dismiss pending shared-folder additions without joining them; verify actual pending inventory.", "account_mutation", scenario=True, account_wide=True),
    "folder_leave_suggestions": MethodContract(FolderSelection, "Read native suggestions for which peers to leave when removing an imported shared folder; no effect.", scenario=True, account_wide=True),
    "folder_leave": MethodContract(FolderLeave, "Remove an imported shared folder; leave only explicit peer_ids (empty keeps membership), verify removal and membership.", "account_mutation", scenario=True, account_wide=True),
    "block_list": MethodContract(BlockList, "List native main or Stories blocklist with actual pagination and permitted peer identities.", scenario=True, account_wide=True),
    "block_read": MethodContract(BlockRead, "Read one exact peer's membership in the selected account's main or Stories blocklist; unknown is not absence.", scenario=True, account_wide=True),
    "block_set": MethodContract(BlockSet, "Block or unblock one explicit peer in the selected main or Stories blocklist; verify actual readback.", "account_mutation", scenario=True, account_wide=True),
    "account_authorizations_list": MethodContract(AuthorizationList, "List native sessions or devices, Web Logins and passkeys with scoped references, never raw identifiers or credentials.", scenario=True, account_wide=True),
    "account_authorization_set": MethodContract(AuthorizationSet, "Patch one exact session's native confirmation, encrypted-chat or call settings; verify readback.", "account_mutation", scenario=True, account_wide=True),
    "account_authorization_revoke": MethodContract(AuthorizationRevoke, "Revoke one exact other session, Web Login or passkey; verify absence and retain original operation evidence. Current-session logout is a separate lifecycle.", "account_mutation", scenario=True, account_wide=True),
    "account_content_policy_read": MethodContract(AccountScope, "Read provider sensitive-content settings and reported change eligibility.", scenario=True, account_wide=True),
    "account_content_policy_set": MethodContract(ContentPolicySet, "Set the explicitly selected own account's native sensitive-content preference and verify readback; provider decides eligibility.", "account_mutation", scenario=True, account_wide=True),
    "account_themes_list": MethodContract(ThemeFormat, "Read native cloud theme inventory for an explicit client format; not active client theme.", scenario=True, account_wide=True),
    "account_theme_set": MethodContract(CloudThemeSet, "Save/remove an exact native cloud theme selected by inventory ID or slug; verify membership.", "account_mutation", scenario=True, account_wide=True),
    "account_wallpapers_list": MethodContract(AccountScope, "Read native cloud wallpaper inventory and safe settings; not active client wallpaper.", scenario=True, account_wide=True),
    "account_wallpaper_set": MethodContract(CloudWallpaperSet, "Save/remove a selected native cloud wallpaper by inventory ID or slug, optionally patch settings; verify membership and settings.", "account_mutation", scenario=True, account_wide=True),
    "chat_themes_list": MethodContract(AccountScope, "Read native free chat theme choices and available wallpaper metadata.", scenario=True, account_wide=True),
    "account_terms_read": MethodContract(AccountScope, "Read pending native terms update, consent text and minimum age metadata; never automatically accept or delete an account.", scenario=True, account_wide=True),
    "account_paid_reaction_privacy_read": MethodContract(AccountScope, "Read actual native default paid-reaction privacy without sending a paid reaction or changing its visibility.", scenario=True, account_wide=True),
    "contacts_ids_read": MethodContract(AccountScope, "Read native contact ID inventory; separate unresolved/hidden contacts from exact Telegram IDs without resolving phone numbers.", scenario=True, account_wide=True),
    "contacts_statuses_read": MethodContract(AccountScope, "Read accessible native contact presence states; preserve approximate and unknown status, without inferring hidden activity.", scenario=True, account_wide=True),
    "contact_requirements_read": MethodContract(ContactRequirements, "Read native contact admission requirements for explicit authorized user IDs; no message, purchase or contact import.", scenario=True, account_wide=True),
    "account_security_read": MethodContract(AccountScope, "Check session security and account two-step verification/recovery status without password, email address, hint or SRP material.", scenario=True, account_wide=True),
    "account_privacy_read": MethodContract(PrivacyRead, "Read ordered native rules and marked peer exceptions for one privacy key.", scenario=True, account_wide=True),
    "account_privacy_set": MethodContract(PrivacySet, "Configure account privacy: replace one explicit native privacy key's ordered rules; verify readback and related peers.", "account_mutation", scenario=True, account_wide=True),
    "account_global_privacy_read": MethodContract(AccountScope, "Read account-wide native privacy settings, including entitlement flags and gift settings.", scenario=True, account_wide=True),
    "account_global_privacy_set": MethodContract(GlobalPrivacySet, "Patch explicitly supplied global privacy settings, preserving omitted fields; no Stars purchase.", "account_mutation", scenario=True, account_wide=True),
    "account_notification_read": MethodContract(AccountNotificationRead, "Read native account notification defaults for private chats, groups or broadcasts.", scenario=True, account_wide=True),
    "account_notification_set": MethodContract(AccountNotificationSet, "Patch native category notification flags and message/story sound choices; verify readback.", "account_mutation", scenario=True, account_wide=True),
    "profile_color_catalog": MethodContract(ProfileColorCatalog, "Read the native message/profile palette catalog, light/dark colors, hidden entries and group/channel boost metadata.", scenario=True, account_wide=True),
    "profile_background_emojis": MethodContract(AccountScope, "Read native suggested background custom emoji document IDs.", scenario=True, account_wide=True),
    "account_profile_appearance_read": MethodContract(AccountScope, "Read own message/profile palette, emoji status and selected main profile tab.", scenario=True, account_wide=True),
    "account_profile_color_set": MethodContract(AccountProfileColorSet, "Replace or reset one exact own palette and pattern; verify readback. A custom profile palette may replace a collectible emoji status.", "account_mutation", scenario=True, account_wide=True),
    "account_profile_tab_set": MethodContract(AccountProfileTabSet, "Set one native main profile tab and verify actual full profile.", "account_mutation", scenario=True, account_wide=True),
    "account_profile_music_list": MethodContract(ProfileMusicList, "Read the ordered own profile music inventory with provider pagination and safe audio metadata.", scenario=True, account_wide=True),
    "account_profile_music_source": MethodContract(ProfileMusicSourceRead, "Read the exact authorized source message's audio document ID and metadata for profile music selection; no raw file reference.", scenario=True, account_wide=True),
    "account_profile_music_set": MethodContract(ProfileMusicSet, "Add, move or remove an exact profile song using an authorized source message or current profile inventory; verify native order.", "account_mutation", scenario=True, account_wide=True),
    "saved_dialogs_list": MethodContract(SavedDialogsList, "List native Saved Messages subdialogs (or pinned only), using provider pagination and scoped peer visibility.", scenario=True, account_wide=True),
    "saved_dialog_read": MethodContract(SavedDialogRead, "Read the exact Saved Messages source bucket, distinct from its original dialog and Monoforum.", scenario=True, account_wide=True),
    "saved_history": MethodContract(SavedHistory, "Read exact saved messages for one source bucket with native continuation.", scenario=True, account_wide=True),
    "saved_search": MethodContract(SavedSearch, "Search within one saved-message bucket by text, media filter and optional native tags.", scenario=True, account_wide=True),
    "saved_dialog_pin": MethodContract(SavedDialogPin, "Pin or unpin the exact saved-message bucket, not its original dialog; verify readback.", "account_mutation", scenario=True, account_wide=True),
    "saved_dialog_order": MethodContract(SavedDialogOrder, "Reorder the full current pinned Saved Messages inventory without implicitly pinning or unpinning.", "account_mutation", scenario=True, account_wide=True),
    "saved_dialog_clear": MethodContract(SavedDialogClear, "Delete saved copies in one exact bucket through an explicit or observed upper message ID; verify bounded absence.", "account_mutation", scenario=True, account_wide=True),
    "saved_tags_read": MethodContract(SavedTagsRead, "Read account-wide or exact-bucket native saved reaction tag names and counts.", scenario=True, account_wide=True),
    "saved_tag_recommendations": MethodContract(AccountScope, "Read provider-recommended Saved Messages tag reactions without modifying entitlement.", scenario=True, account_wide=True),
    "saved_tag_title_set": MethodContract(SavedTagTitleSet, "Set or clear a native saved reaction tag title, with provider readback.", "account_mutation", scenario=True, account_wide=True),
    "saved_message_tags_set": MethodContract(SavedMessageTagsSet, "Set explicit free/custom tag selections on one exact saved message, verify tags and preserve legacy ordinary reaction semantics.", "account_mutation", scenario=True, account_wide=True),
    "account_default_reaction_read": MethodContract(AccountScope, "Read the native account default quick reaction, distinguishing absent/unknown from a concrete emoji.", scenario=True, account_wide=True),
    "account_default_reaction_set": MethodContract(AccountDefaultReactionSet, "Set an explicit default emoji or custom emoji reaction and verify provider config; no paid reaction.", "account_mutation", scenario=True, account_wide=True),
    "account_reaction_notifications_read": MethodContract(AccountScope, "Read native message, story and non-anonymous poll-vote notification audiences, sound and preview settings.", scenario=True, account_wide=True),
    "account_reaction_notifications_set": MethodContract(AccountReactionNotificationSet, "Patch explicitly selected reaction notification settings, preserving omitted fields and opaque platform sound; verify native readback.", "account_mutation", scenario=True, account_wide=True),
    "top_peers_read": MethodContract(TopPeersRead, "Read one native top-peer category and provider offset, filtered by the effective peer grant.", scenario=True, account_wide=True),
    "top_peers_set": MethodContract(TopPeersSet, "Enable or disable native top-peer ratings and verify state. Disabling may discard prior ratings.", "account_mutation", scenario=True, account_wide=True),
    "top_peer_reset": MethodContract(TopPeerReset, "Reset the native rating of one exact peer in one category and verify zero or complete absence; no contact deletion.", "account_mutation", scenario=True, account_wide=True),
    "contact_note_read": MethodContract(ContactNoteRead, "Read the private note and UTF-16 entities of one exact authorized contact.", scenario=True, account_wide=True),
    "contact_note_set": MethodContract(ContactNoteSet, "Replace or clear one existing contact's private formatted note; no implicit contact addition or phone sharing.", "account_mutation", scenario=True, account_wide=True),
    "account_notification_exceptions": MethodContract(AccountNotificationExceptions, "List native peer/topic notification exceptions, optionally by category, including sound/story differences and scoped evidence.", scenario=True, account_wide=True),
    "account_autodownload_read": MethodContract(AccountScope, "Read native low, medium and high media autodownload presets.", scenario=True, account_wide=True),
    "account_autodownload_set": MethodContract(AccountAutoDownloadSet, "Patch one native media autodownload preset, preserving omitted fields and other presets; verify readback.", "account_mutation", scenario=True, account_wide=True),
    "account_status_read": MethodContract(AccountScope, "Read the verified own user presence representation and provider timestamps; presence is transient.", scenario=True, account_wide=True),
    "account_status_set": MethodContract(AccountStatusSet, "Request online/offline presence and verify current native status, without a persistent presence guarantee.", "account_mutation", scenario=True, account_wide=True),
    "account_preference_read": MethodContract(AccountPreferenceRead, "Read one native signup-notification or default message/account/session retention setting.", scenario=True, account_wide=True),
    "account_preference_set": MethodContract(AccountPreferenceSet, "Set one explicit native preference with readback; provider determines allowed duration values.", "account_mutation", scenario=True, account_wide=True),
    "account_usernames_read": MethodContract(AccountScope, "Read own editable username and ordered active/inactive collectible usernames.", scenario=True, account_wide=True),
    "account_username_check": MethodContract(UsernameCheck, "Check native availability of a public username without acquiring it.", scenario=True, account_wide=True),
    "account_username_set": MethodContract(UsernameSet, "Set or remove own editable username; verify native identity and preserve collectible usernames.", "account_mutation", scenario=True, account_wide=True),
    "account_username_toggle": MethodContract(UsernameToggle, "Activate/deactivate an already associated collectible username, no purchase.", "account_mutation", scenario=True, account_wide=True),
    "account_username_order": MethodContract(UsernameOrder, "Reorder the native active username inventory.", "account_mutation", scenario=True, account_wide=True),
    "close_friends_read": MethodContract(AccountScope, "Read native close friends from the selected account's contact snapshot.", scenario=True, account_wide=True),
    "close_friends_set": MethodContract(CloseFriendsSet, "Replace the explicit close-friends user list; verify the native contact flags.", "account_mutation", scenario=True, account_wide=True),
    "account_profile": MethodContract(AccountScope, "Read current account profile for the selected account: verified native identity, name, bio and entitlement flags; no phone or credentials.", scenario=True, account_wide=True),
    "account_profile_update": MethodContract(ProfileUpdate, "Change explicitly supplied own name or bio fields; verify native readback and retain durable operation identity.", "account_mutation", scenario=True, account_wide=True),
    "contacts_list": MethodContract(AccountScope, "Read native contacts of the selected account, filtered by its effective grant; no phone or access hash.", scenario=True, account_wide=True),
    "contact_add": MethodContract(ContactAdd, "Add or rename one exact native user contact with explicit names, without importing a phone number or sharing phone visibility; verify readback.", "account_mutation", scenario=True, account_wide=True),
    "contact_remove": MethodContract(ContactOperation, "Remove one exact contact from the selected account's contacts; no chat or remote account deletion; verify readback.", "account_mutation", scenario=True, account_wide=True),
    "invite_inspect": MethodContract(InviteInspect, "Inspect a private Telegram invitation without joining or exposing the private invite reference.", scenario=True, account_wide=True),
    "invite_join_reference": MethodContract(InviteJoinReference, "Join using an exact private invite reference from another authorized account or chat on the same network; no raw link in scenario evidence.", "account_mutation", scenario=True, account_wide=True),
    "invite_join": MethodContract(InviteJoin, "Import an explicit private invitation, distinguish already joined, joined, pending approval and unknown effects; no purchase.", "account_mutation", scenario=True, account_wide=True),
    "account_operation": MethodContract(AccountOperation, "Read account-scoped operation status; inspect durable evidence by original operation ID; no remote request.", account_wide=True),
    "account_operation_list": MethodContract(AccountOperationList, "List retained account-scoped operation summaries by action or outcome, including failed or uncertain operations; no Telegram access.", account_wide=True),
    "peer_history": MethodContract(PeerHistory, "Read history of an exact native marked peer ID without creating a local association; no local observation journal write.", scenario=True, account_wide=True),
    "peer_discover": MethodContract(PeerDiscovery, "List chats, groups, channels and native dialogs of the selected account; search, optional folder, limit and marked-peer continuation. Actual provider identity, no implicit registration or membership.", scenario=True, account_wide=True),
    "peer_resolve": MethodContract(PeerSelector, "Find a chat by username (Telegram user, bot, group or channel) or resolve an exact marked peer ID on the selected account; no local association.", scenario=True, account_wide=True),
    "peer_associate": MethodContract(PeerAssociation, "Verify the exact marked peer ID and reuse or create its stable local association for subsequent scoped operations; no remote mutation. Safe to repeat.", "local_write", scenario=True, account_wide=True),
    "target_list": MethodContract(AccountScope, "List configured target identities and effective account authority; no credential paths or contents."),
    "target_prepare": MethodContract(TargetPrepare, "Prepare a new dedicated bot intent under an operator-granted account; allocate private token storage automatically. Use a stable operation ID.", "local_write", account_wide=True),
    "target_update": MethodContract(TargetUpdate, "Correct a prepared dedicated bot username before any creation effect; use the exact provision ID and a stable operation ID.", "local_write", account_wide=True),
    "target_remove": MethodContract(TargetRemove, "Remove only the exact AI-provisioned local target registration; preserve remote bot, credentials and evidence. Use a stable operation ID.", "local_write", account_wide=True),
    "target_reconcile": MethodContract(TargetReconcile, "Verify and reconcile retained creation or rotation credentials for the original bot_create/bot_rotate operation without repeating BotFather.", "local_write"),
    "bot_actor_identity": MethodContract(BotActorRead, "Read Bot API actor identity (getMe): verify the configured bot, separate from the enrolled user.", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_chat_read": MethodContract(BotActorChat, "Read the exact chat through the configured Bot API actor.", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_member_read": MethodContract(BotActorMember, "Read chat membership and native rights for an exact user ID as a bot through the Bot API actor.", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_member_admin_set": MethodContract(BotActorMemberAdminSet, "Replace exact native member admin rights as the verified bot or demote with empty rights.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_member_permissions_set": MethodContract(BotActorMemberPermissionsSet, "Set exact native member permissions and optional expiry, report observed effective state.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_member_ban_set": MethodContract(BotActorMemberBanSet, "Ban or unban an exact member as the bot; native message revocation semantics apply.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_member_label_set": MethodContract(BotActorMemberLabelSet, "Set or clear exact member tag or administrator title as the bot.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_chat_permissions_set": MethodContract(BotActorChatPermissionsSet, "Replace native default chat permissions as the bot and observe effective permissions.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_join_request_decide": MethodContract(BotActorJoinDecision, "Approve or decline the current exact chat/user join request as the verified bot; report acknowledgement and observed membership separately.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_join_query_answer": MethodContract(BotActorJoinQueryAnswer, "Resolve a retained exact guard-bot join request query with approve, decline or queue.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_join_query_webapp": MethodContract(BotActorJoinQueryWebApp, "Present an HTTPS Mini App for an exact captured guard-bot join request query; does not decide admission.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_business_read": MethodContract(BotActorBusiness, "Read exact native Business connection owner, rights and status through its bot.", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_updates_peek": MethodContract(BotActorUpdates, "Peek bot updates: observe one native unconfirmed update page without acknowledging, modifying subscriptions or deleting a webhook. For explicit testing, not a queue consumer.", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_updates_capture": MethodContract(BotActorCapture, "Poll bot updates without acknowledgement: persist a deduplicated native update page or observe/wait for a matching bot callback query, message or other retained/native event.", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_updates_ack": MethodContract(BotActorUpdatesAck, "Explicitly acknowledge the exact currently pending captured prefix; never acknowledge unseen or unauthorized updates.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_live_location_edit": MethodContract(BotActorLiveLocationEdit, "Update exact native live location coordinates and optional period/heading/radius as the configured bot.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_live_location_stop": MethodContract(BotActorLiveLocationStop, "Stop one exact native live-location message as the configured bot.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_send_payload": MethodContract(BotActorPayload, "Send native contact, location, live location, venue or dice as the bot or Business actor with scoped acknowledgement.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_send_media": MethodContract(BotActorMedia, "Send a photo, video, audio or file as a bot or Business actor; optional reply, scoped artifact or inline bytes.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_send_album": MethodContract(BotActorAlbum, "Send one native media group as a bot or Business actor from explicit scoped files, preserving per-item captions and group identity.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_edit_media": MethodContract(BotActorEditMedia, "Replace media and caption on an exact bot or Business message using an explicit scoped file and native acknowledgement.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_stars_balance": MethodContract(BotActorRead, "Read configured bot Stars balance, including native fractional units.", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_stars_transactions": MethodContract(BotActorStarsTransactions, "Read and list configured bot Stars transactions (seller ledger) with native offset pagination, direction, scoped partners and private reference digests.", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_paid_media_purchase_read": MethodContract(BotActorPaidMediaPurchaseRead, "Correlate an exact captured paid-media purchase and selected incoming Stars transaction by buyer and payload; no payment or settlement effect.", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_paid_media_send": MethodContract(BotActorPaidMedia, "Send explicitly priced native photo/video media as the configured bot; acknowledgement is not purchase confirmation.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_stars_invoice_send": MethodContract(BotActorStarsInvoice, "Send a native one-time Telegram Stars (XTR) invoice as the configured bot; verify native invoice acknowledgement, not payment.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_pre_checkout_answer": MethodContract(BotActorPreCheckoutAnswer, "Approve or reject an exact captured pre-checkout query after matching sender, currency, amount and payload digest. Approval can enable payment; acknowledgement is not payment confirmation.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_send_reply_markup": MethodContract(BotActorReplyMarkup, "Send text with typed native reply keyboard, removal or ForceReply as the configured bot; independent recipient markup readback is separate.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_send": MethodContract(BotActorSend, "Send as a bot: send a message with formatted text or inline keyboard from Bot API actor or explicit Business connection; verify native acknowledgement.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_edit": MethodContract(BotActorEdit, "Edit the exact bot/Business chat message; verify native acknowledgement.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_delete": MethodContract(BotActorDelete, "Delete an explicitly selected message using native Bot API rights and acknowledgement.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_answer_callback": MethodContract(BotActorAnswerCallback, "Answer callback query as bot: answer an observed native callback in the exact chat/message; verify its identity before effect.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_transfer": MethodContract(BotActorTransfer, "Native forward/copy exact source messages to a selected chat/topic; report partial batch and origin evidence.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_caption_set": MethodContract(BotActorCaption, "Edit the exact native message caption and optional keyboard as bot or Business actor.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_keyboard_set": MethodContract(BotActorKeyboard, "Replace or clear the exact bot/Business message inline keyboard without changing text or media.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_poll_send": MethodContract(BotActorPoll, "Send a native regular poll or quiz with typed options and verify acknowledgement.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_poll_stop": MethodContract(BotActorPollStop, "Stop the exact native bot/Business poll and verify returned closed poll.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_pin_set": MethodContract(BotActorPin, "Pin or unpin the exact message using native bot or Business actor rights.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_reaction_set": MethodContract(BotActorReaction, "Replace or clear native ordinary/custom bot reactions; no paid reaction.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_chat_action": MethodContract(BotActorChatAction, "Send an explicit native typing/upload/recording action in a selected chat/topic.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_business_message_read": MethodContract(BotActorBusinessMessage, "Mark the exact incoming message read on behalf of a verified Business connection.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_business_message_delete": MethodContract(BotActorBusinessDelete, "Delete the exact Business message bound to the specified chat by retained native update or send evidence.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_inline_answer": MethodContract(BotActorInlineAnswer, "Answer an observed inline query with text/rich articles, contact/location or cached media results; no automatic acknowledgement.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_guest_answer": MethodContract(BotActorGuestAnswer, "Answer an exact captured guest message with one typed inline result.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_inline_edit": MethodContract(BotActorInlineEdit, "Edit exact observed inline message or confirmed guest answer; provider acknowledgement only.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_rich_send": MethodContract(BotRichSend, "Send native rich content with optional keyboard and topic.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_rich_edit": MethodContract(BotRichEdit, "Edit exact native message rich content and optional keyboard.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_draft_send": MethodContract(BotActorDraft, "Send a temporary text/rich generation draft with explicit draft ID and optional stop behavior.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_widget_send": MethodContract(BotActorWidgetSend, "Send explicit native HTML widget, optional shared state, query permission, and chat data.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_shared_widget_send": MethodContract(BotActorSharedWidgetSend, "Send an existing shared widget owned by the selected bot to an explicit chat.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_widget_answer": MethodContract(BotActorWidgetAnswer, "Answer an exact captured native widget query without changing widget state.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_widget_edit": MethodContract(BotActorWidgetEdit, "Change native message widget data using its exact chat/message identity.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_shared_widget_edit": MethodContract(BotActorSharedWidgetEdit, "Change public data of a shared widget owned by the selected bot.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_inline_widget_edit": MethodContract(BotActorInlineWidgetEdit, "Edit widget data of an exact observed inline message or confirmed guest answer.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_ephemeral_send": MethodContract(BotActorEphemeralSend, "Send a text/rich ephemeral message to an explicit receiver or captured callback; separate native identity.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_ephemeral_edit": MethodContract(BotActorEphemeralEdit, "Edit an exact ephemeral message by chat, receiver and native ephemeral ID.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_ephemeral_delete": MethodContract(BotActorEphemeralMessage, "Delete an exact ephemeral message by chat, receiver and native ephemeral ID.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_ephemeral_callback": MethodContract(BotActorEphemeralCallback, "Answer an exact captured ephemeral message callback.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_live_photo_send": MethodContract(BotActorLivePhotoSend, "Send a native live photo as a bot using distinct photo/video sources.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_live_photo_edit": MethodContract(BotActorLivePhotoEdit, "Replace an exact message with a native live photo.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_topic_action": MethodContract(BotActorTopicAction, "Close, reopen, delete or unpin all messages in an exact bot forum topic.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_topic_create": MethodContract(BotActorTopicCreate, "Create a native bot forum topic in a private chat or supergroup; return the provider topic ID.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_topic_edit": MethodContract(BotActorTopicEdit, "Edit exact bot forum topic name/icon in private chat or supergroup.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_actor_inline_callback": MethodContract(BotActorInlineCallback, "Answer an exact observed inline-message callback for the verified sender.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "managed_bot_access_read": MethodContract(ManagedBotAccessRead, "Read the exact managed bot's native access settings through its manager bot.", scenario=True, token_reference=True, account_wide=True),
    "managed_bot_access_set": MethodContract(ManagedBotAccessSet, "Explicitly replace the selected managed bot's native access settings; verify actual readback.", "bot_mutation", scenario=True, token_reference=True, account_wide=True),
    "bot_inspect": MethodContract(BotInspect, "Read bot info, commands and selected native settings: webhook info/status/configuration and delivery errors, name, descriptions, menu button, default admin rights, features or profile photo; verify dedicated bot identity.", token_reference=True),
    "bot_create": MethodContract(BotCreate, "Create the configured dedicated bot via BotFather or native Managed Bots; retain its token privately.", "bot_mutation", token_reference=True),
    "bot_configure": MethodContract(BotConfigure, "Change or edit bot commands and other typed dedicated-bot settings; set localized commands by audience/language or set webhook, with actual readback. Webhook effects are explicit.", "bot_mutation", token_reference=True),
    "bot_rotate": MethodContract(BotRotate, "Rotate an authorized dedicated bot token via BotFather or native Managed Bots, verify the same bot and old-token rejection.", "bot_mutation", token_reference=True),
    "bot_delete": MethodContract(BotOperation, "Irreversibly delete only the explicitly authorized dedicated bot after exact target confirmation.", "bot_mutation", token_reference=True),
    "identity": MethodContract(Scope, "Verify peer identity: connect/reuse the selected session and verify the actual user and configured bot/group/channel identity.", scenario=True),
    "membership_read": MethodContract(Scope, "Read chat membership as the user: actual selected-account membership and role in a configured group or channel; unknown is not absence.", scenario=True),
    "dialog_appearance_read": MethodContract(Scope, "Read exact native chat theme and wallpaper state, distinct from local rendering.", scenario=True, account_wide=True),
    "dialog_theme_set": MethodContract(DialogThemeSet, "Set/clear a native emoji chat theme for an exact peer; verify readback; may emit a service message.", "membership_mutation", scenario=True, account_wide=True),
    "dialog_wallpaper_set": MethodContract(DialogWallpaperSet, "Set selected native chat wallpaper, clear it, or revert a provider override; verify actual native state; may emit a service message.", "membership_mutation", scenario=True, account_wide=True),
    "dialog_peer_settings_read": MethodContract(Scope, "Read native action-bar/trust metadata and, for a private dialog, call/voice/privacy, protection origin, translation-popup and TTL settings. No phone number or private management link.", scenario=True, account_wide=True),
    "dialog_private_configure": MethodContract(PrivateDialogConfigure, "Set explicit private-dialog translation-popup preference or history TTL with native readback; no translation request, no retroactive deletion request.", "membership_mutation", scenario=True, account_wide=True),
    "dialog_contact_bar_dismiss": MethodContract(Operation, "Explicitly dismiss the selected dialog's native report/contact action bar; verify actual flags. Does not report, block, add or share contacts.", "membership_mutation", scenario=True, account_wide=True),
    "dialog_read": MethodContract(Scope, "Read exact native dialog archive/pin/read/notification/draft state.", scenario=True, account_wide=True),
    "dialog_configure": MethodContract(DialogConfigure, "Set archive, pin, manual unread mark or explicit notification flags and message/story sound choices; verify readback.", "membership_mutation", scenario=True, account_wide=True),
    "dialog_read_history": MethodContract(DialogReadHistory, "Mark history read through the selected or observed latest message (at most the observed top ID); verify native read pointer.", "membership_mutation", scenario=True, account_wide=True),
    "dialog_alerts_read": MethodContract(DialogAlertsRead, "Mark all currently native unread mentions, reactions or poll votes in the selected ordinary dialog as read; verify its native counter.", "membership_mutation", scenario=True, account_wide=True),
    "dialog_draft_set": MethodContract(DialogDraft, "Replace a native text draft with explicit text, entities and optional same-peer reply; empty text without reply clears it.", "membership_mutation", scenario=True, account_wide=True),
    "chat_profile_appearance_read": MethodContract(Scope, "Read exact native channel/supergroup profile appearance and main tab.", scenario=True, account_wide=True),
    "chat_profile_color_set": MethodContract(ChatProfileColorSet, "Replace or reset the selected native channel/supergroup palette and pattern; verify provider readback and collectible status effect.", "membership_mutation", scenario=True, account_wide=True),
    "chat_profile_tab_set": MethodContract(ChatProfileTabSet, "Select the main profile tab of the exact channel; verify native full chat readback.", "membership_mutation", scenario=True, account_wide=True),
    "chat_usernames_read": MethodContract(Scope, "Read the editable and collectible native channel/supergroup username inventory.", scenario=True, account_wide=True),
    "chat_username_check": MethodContract(ChatUsernameCheck, "Check native username availability for this exact channel/supergroup without assigning it.", scenario=True, account_wide=True),
    "chat_username_toggle": MethodContract(ChatUsernameToggle, "Activate/deactivate one associated collectible username; verify inventory.", "membership_mutation", scenario=True, account_wide=True),
    "chat_username_order": MethodContract(ChatUsernameOrder, "Reorder the selected chat's active native username inventory.", "membership_mutation", scenario=True, account_wide=True),
    "chat_photo_read": MethodContract(Scope, "Read the exact current native group/channel/Community photo identity.", scenario=True, account_wide=True),
    "chat_photo_history": MethodContract(ChatPhotoHistory, "Read same-chat photo service history with native message continuation.", scenario=True, account_wide=True),
    "chat_photo_upload": MethodContract(ChatPhotoUpload, "Upload photo/video from scoped bytes and verify the current native chat photo identity.", "membership_mutation", scenario=True, account_wide=True),
    "chat_photo_select": MethodContract(ChatPhotoSelect, "Select a historical same-chat photo by exact service message and verify the native current identity.", "membership_mutation", scenario=True, account_wide=True),
    "chat_photo_clear": MethodContract(ChatPhotoClear, "Clear the current chat photo, optionally comparing the exact selected native photo ID.", "membership_mutation", scenario=True, account_wide=True),
    "chat_statistics_read": MethodContract(ChatStatisticsRead, "Read native eligible channel/supergroup statistics, aggregates, selected graphs and related-peer-scoped leader evidence; no remote mutation.", scenario=True, account_wide=True),
    "message_statistics_read": MethodContract(MessageStatisticsRead, "Read native statistics and selected graphs of one exact channel message, including scoped async and zoom resolution.", scenario=True, account_wide=True),
    "chat_admin_log_list": MethodContract(ChatAdminLogList, "Read native recent administrative actions, filters and historical message snapshots with event-ID continuation; no remote effect.", scenario=True, account_wide=True),
    "chat_inspect": MethodContract(Scope, "Read group or channel details: verified native title, description, forum and creator state; no invite links or access hashes.", scenario=True, account_wide=True),
    "chat_configure": MethodContract(ChatConfigure, "Set explicit native group/channel settings (title, about, username, protection, join/history settings, slow mode, TTL, forum, signatures, default rights, anti-spam, translation and boost settings); verify readback.", "membership_mutation", scenario=True, account_wide=True),
    "chat_reactions_set": MethodContract(ChatReactionsSet, "Patch native available reaction policy, unique reaction limit and paid-reaction availability; preserve omitted fields, no purchase.", "membership_mutation", scenario=True, account_wide=True),
    "chat_convert": MethodContract(ChatConvert, "Convert a basic group to a supergroup or a supergroup to a gigagroup; verify native migration identity without silently rebinding the local target. Conversion is one-way.", "membership_mutation", scenario=True, account_wide=True),
    "chat_links": MethodContract(Scope, "Read native related discussion, monoforum, community and migration peer references.", scenario=True, account_wide=True),
    "chat_discussion_set": MethodContract(ChatDiscussionSet, "Link an exact supergroup to the selected broadcast or unlink with null; verify affected native relationships.", "membership_mutation", scenario=True, account_wide=True),
    "chat_direct_messages_read": MethodContract(Scope, "Read actual channel direct-message availability, verified linked monoforum and configured price.", scenario=True, account_wide=True),
    "chat_direct_messages_set": MethodContract(ChatDirectMessagesSet, "Set direct-message availability and explicit Stars price on the selected broadcast channel; verify native monoforum linkage and price; no purchase.", "membership_mutation", scenario=True, account_wide=True),
    "monoforum_list": MethodContract(MonoforumList, "List the selected monoforum's native user-thread dialogs with provider pagination.", scenario=True, account_wide=True),
    "monoforum_read": MethodContract(MonoforumRead, "Read an exact user-thread dialog in the selected monoforum.", scenario=True, account_wide=True),
    "monoforum_history": MethodContract(MonoforumHistory, "Read messages in one exact monoforum user-thread, using native saved-peer history.", scenario=True, account_wide=True),
    "monoforum_draft_set": MethodContract(MonoforumDraft, "Set or clear a text/reply draft in one exact monoforum user thread.", "membership_mutation", scenario=True, account_wide=True),
    "monoforum_unread_set": MethodContract(MonoforumUnread, "Mark an exact monoforum user thread unread or clear the mark.", "membership_mutation", scenario=True, account_wide=True),
    "monoforum_reactions_read": MethodContract(MonoforumReactionsRead, "Mark native unread reactions read for one exact monoforum user thread; verify its counter.", "membership_mutation", scenario=True, account_wide=True),
    "monoforum_read_history": MethodContract(MonoforumReadHistory, "Advance the inbound read pointer for one selected monoforum user-thread through an observed message ID.", "membership_mutation", scenario=True, account_wide=True),
    "community_list": MethodContract(AccountScope, "Read the selected account's actual joined native Communities.", scenario=True, account_wide=True),
    "community_inspect": MethodContract(Scope, "Read exact Community metadata, linked peer visibility and selected-account joined state.", scenario=True, account_wide=True),
    "community_create": MethodContract(CommunityCreate, "Create a native Community from the selected chat and verify its new identity and initial link.", "membership_mutation", scenario=True, account_wide=True),
    "community_configure": MethodContract(CommunityConfigure, "Set native Community title/about or restrict linked-peer management to admins; preserve omitted rights.", "membership_mutation", scenario=True, account_wide=True),
    "community_participant_ban_set": MethodContract(CommunityBanSet, "Ban/unban one exact Community participant using the native Community moderation operation and verify state.", "membership_mutation", scenario=True, account_wide=True),
    "community_requests_decide": MethodContract(CommunityRequestsDecide, "Approve or decline the verified pending Community link-request inventory, preserving per-peer effects and recovery.", "membership_mutation", scenario=True, account_wide=True),
    "community_collapsed_set": MethodContract(CommunityCollapsedSet, "Change this account's native Community collapsed-in-dialogs state; verify readback.", "membership_mutation", scenario=True, account_wide=True),
    "community_link_requests": MethodContract(CommunityLinkRequests, "Read pending Community peer-link requests using native provider pagination.", scenario=True, account_wide=True),
    "community_link_set": MethodContract(CommunityLinkSet, "Link, hide, show or unlink an exact native peer in a Community; distinguish pending approval from verified linkage.", "membership_mutation", scenario=True, account_wide=True),
    "community_request_decide": MethodContract(CommunityRequestDecide, "Approve or decline one exact pending Community peer-link request; verify its removal and link state.", "membership_mutation", scenario=True, account_wide=True),
    "community_participant_chats": MethodContract(CommunityParticipantChats, "Read native chats created or joined by one exact selected participant through a Community.", scenario=True, account_wide=True),
    "topic_list": MethodContract(TopicList, "List exact native forum topics using provider pagination and optional search.", scenario=True, account_wide=True),
    "topic_read": MethodContract(TopicRead, "Read one native topic, including account-local notifications, draft and read pointers or explicit deleted state.", scenario=True, account_wide=True),
    "topic_notifications_set": MethodContract(TopicNotifications, "Patch native notification flags and message/story sound choices for one forum topic; verify readback.", "membership_mutation", scenario=True, account_wide=True),
    "topic_draft_set": MethodContract(TopicDraft, "Replace the text draft in one exact native forum topic; empty text without reply clears it.", "membership_mutation", scenario=True, account_wide=True),
    "topic_alerts_read": MethodContract(TopicAlertsRead, "Mark unread mentions, reactions or poll votes for one exact forum topic as read; verify its native counter.", "membership_mutation", scenario=True, account_wide=True),
    "topic_read_history": MethodContract(TopicReadHistory, "Mark one forum topic read through a selected or observed latest message and verify its read pointer.", "membership_mutation", scenario=True, account_wide=True),
    "topic_create": MethodContract(TopicCreate, "Create a forum topic and correlate its native random ID and verified topic identity.", "membership_mutation", scenario=True, account_wide=True),
    "topic_edit": MethodContract(TopicEdit, "Patch exact native topic title, icon, closed or hidden state; verify readback.", "membership_mutation", scenario=True, account_wide=True),
    "topic_pin": MethodContract(TopicPin, "Pin or unpin one exact forum topic; verify readback.", "membership_mutation", scenario=True, account_wide=True),
    "topic_delete": MethodContract(TopicOperation, "Delete one exact forum topic and its history; verify native deleted state.", "membership_mutation", scenario=True, account_wide=True),
    "invite_admin_owners": MethodContract(Scope, "List native administrators with active/revoked invite counts under the selected peer.", scenario=True, account_wide=True),
    "invite_admin_importers": MethodContract(InviteAdminImporters, "List scoped importers of an exact invite digest: joined, pending or expired subscription.", scenario=True, account_wide=True),
    "invite_admin_list": MethodContract(InviteAdminList, "List scoped native invite metadata and stable digest references for own or selected administrator; no private links.", scenario=True, account_wide=True),
    "invite_admin_link": MethodContract(InviteAdminReference, "Explicitly retrieve one verified private invite link by digest reference; not retained as scenario or operation evidence.", account_wide=True),
    "invite_admin_create": MethodContract(InviteAdminCreate, "Create an invite link for the selected group or channel; optional expiry, usage, approval and title. Verify native metadata without retaining the private link.", "membership_mutation", scenario=True, account_wide=True),
    "invite_admin_edit": MethodContract(InviteAdminEdit, "Patch explicit native invite settings by exact digest reference; verify actual provider readback.", "membership_mutation", scenario=True, account_wide=True),
    "invite_admin_revoke": MethodContract(InviteAdminRevoke, "Revoke one exact invite; verify revocation and any provider-issued replacement reference.", "membership_mutation", scenario=True, account_wide=True),
    "invite_admin_delete": MethodContract(InviteAdminDelete, "Delete one exact revoked invite and verify its absence in the native revoked inventory.", "membership_mutation", scenario=True, account_wide=True),
    "invite_admin_clear_revoked": MethodContract(InviteAdminClearRevoked, "Delete all revoked invites of the selected administrator and verify the native revoked inventory is empty.", "membership_mutation", scenario=True, account_wide=True),
    "participant_read": MethodContract(ParticipantRead, "Read one exact native member or channel participant's role and actual rights; distinguish unavailable evidence from absence.", scenario=True, account_wide=True),
    "participant_list": MethodContract(ParticipantList, "List group or channel members, participants or administrators; native filter, pagination and explicit partial result, scoped by the selected account grant.", scenario=True, account_wide=True),
    "participant_request_list": MethodContract(ParticipantRequestList, "List native pending join requests with provider pagination and explicit partial evidence.", scenario=True, account_wide=True),
    "participant_request_decide": MethodContract(ParticipantRequestDecision, "Approve or decline one exact pending join request; verify request absence and resulting membership.", "membership_mutation", scenario=True, account_wide=True),
    "participant_admin_set": MethodContract(ParticipantAdmin, "Set or remove administrator role for one exact user, or admit a verified absent bot to a broadcast with explicit rights; native rights patch and rank with actual readback; no ownership transfer.", "membership_mutation", scenario=True, account_wide=True),
    "participant_invite": MethodContract(ParticipantInvite, "Invite one explicit native user to the selected group/channel; verify membership and report provider missing invitee.", "membership_mutation", scenario=True, account_wide=True),
    "participant_remove": MethodContract(ParticipantMutation, "Remove one exact member without revoking history. Channel removal verifies the ban and restoration of prior restrictions; a permanent ban is a separate explicit action.", "membership_mutation", scenario=True, account_wide=True),
    "participant_restrictions_set": MethodContract(ParticipantRestrictions, "Patch one channel/supergroup participant's native banned rights and expiry; view_messages explicitly bans, false rights lift restrictions; verify actual rights.", "membership_mutation", scenario=True, account_wide=True),
    "membership_join": MethodContract(Operation, "Join an exact verified channel or supergroup; distinguish membership from a submitted approval request, with durable operation identity.", "membership_mutation", scenario=True, account_wide=True),
    "membership_leave": MethodContract(Operation, "Leave an exact verified chat without deleting other members' history; verify membership readback and preserve uncertain outcomes.", "membership_mutation", scenario=True, account_wide=True),
    "history": MethodContract(History, "Read history of a chat or bot target (read message history); show recent messages and latest message buttons, inline keyboard and reply-keyboard identities (callback_key or button_key); supports a selected forum topic or monoforum user thread.", scenario=True),
    "account_events": MethodContract(AccountEvents, "Read locally retained own-account native update observations after the local cursor.", account_wide=True),
    "account_event_search": MethodContract(AccountEventSearch, "Search own-account native update evidence with a continuation cursor.", account_wide=True),
    "account_checkpoint": MethodContract(AccountScope, "Verify enrolled actor and capture the current local account event cursor.", scenario=True, account_wide=True),
    "account_wait_event": MethodContract(AccountWaitEvent, "Wait for a matching own-account update on the existing journal and original observation budget.", scenario=True, account_wide=True),
    "account_observation_recover": MethodContract(AccountScope, "Request native SDK difference catch-up; return local cursor and explicit incomplete status.", scenario=True, account_wide=True),
    "account_diagnostics": MethodContract(AccountScope, "Inspect account-scoped local connection, event cursor and observation failures.", account_wide=True),
    "observation_recover": MethodContract(Scope, "Request SDK difference catch-up after verifying the selected peer; not proof of complete delivery.", scenario=True),
    "events": MethodContract(Events, "Read locally retained message/edit/delete and normalized native peer updates after the event cursor."),
    "operation": MethodContract(Operation, "Read operation status: inspect or recover a durable operation outcome by its original operation ID, including an uncertain send; never repeat the remote effect."),
    "checkpoint": MethodContract(Scope, "Resolve the bot or peer and capture an event cursor before sending or other interactive test actions.", scenario=True),
    "wait_event": MethodContract(WaitEvent, "Wait for response (including a bot reply), new message, message edit or another scoped event using exact fields and/or a typed JSON predicate; inspect timeout diagnostics.", scenario=True),
    "diagnostics": MethodContract(Scope, "Inspect local connection/cache, historical association, cursor and observation failures."),
    "send": MethodContract(Send, "Send a message to a bot, group or chat as the selected user: text, optional native UTF-16 formatting. Reply to a message by ID. Reuse the operation ID.", "message_mutation", scenario=True),
    "forward_messages": MethodContract(ForwardMessages, "Native forward or copy exact messages from another configured peer of the selected account; correlate provider acknowledgement and destination readback. Reuse the operation ID.", "message_mutation", scenario=True),
    "edit_message": MethodContract(EditMessage, "Edit text/entities of an exact owned outgoing message in the selected peer; verify the returned message.", "message_mutation", scenario=True),
    "delete_message": MethodContract(DeleteMessage, "Delete an exact outgoing message with explicit revoke choice; verify acknowledgement and local absence.", "message_mutation", scenario=True),
    "send_media": MethodContract(SendMedia, "Send a photo, video, audio or file to a bot, group or chat as the selected user; supplied media via inline bytes or scoped artifact, native voice/video notes, optional caption entities, reply and forum topic; no path/URL access.", "message_mutation", scenario=True),
    "send_album": MethodContract(SendAlbum, "Send supplied grouped media with per-file captions, optional forum topic and native verification; one durable operation intent.", "message_mutation", scenario=True),
    "send_payload": MethodContract(SendPayload, "Send explicitly supplied contact or location test data, optionally tied to a verified current request button; never read device data.", "message_mutation", scenario=True),
    "artifact_put": MethodContract(ArtifactPut, "Store an explicit chunk in a private scoped content-addressed artifact. Exact chunk replay is safe.", "local_write"),
    "artifact_info": MethodContract(ScopedArtifact, "Inspect local artifact upload progress or sealed size."),
    "artifact_read": MethodContract(ArtifactRead, "Read artifact bytes in one requested chunk from a sealed scoped artifact."),
    "artifact_list": MethodContract(ArtifactList, "List private artifacts with a name cursor; no Telegram access."),
    "artifact_delete": MethodContract(ScopedArtifact, "Explicitly remove the exact local artifact bytes; never erase journal evidence.", "local_write"),
    "download_artifact": MethodContract(DownloadArtifact, "Download a scoped Telegram attachment into verified private artifact storage; return digest/reference, not bytes.", "local_write", scenario=True),
    "operation_list": MethodContract(OperationList, "List scoped durable operation summaries; discover failed or uncertain operations by filtering action or outcome."),
    "event_search": MethodContract(EventSearch, "Search scoped historical events by typed predicate or field match, with a continuation cursor."),
    "download_media": MethodContract(DownloadMedia, "Download a file, photo, video or other scoped message attachment bytes and SHA-256, or request digest-only evidence.", scenario=True, scenario_omit=("include_content",)),
    "click": MethodContract(Click, "Click message button as the selected user: activate a matching observed inline callback or reply-keyboard text button using its scoped key and coordinates; other kinds are observed metadata.", "message_mutation", scenario=True),
}

REQUESTS = {name: spec.model for name, spec in CORE_METHODS.items()}
MESSAGE_MUTATIONS = frozenset(name for name, spec in CORE_METHODS.items() if spec.effect == "message_mutation")
LIFECYCLE_MUTATIONS = frozenset(name for name, spec in CORE_METHODS.items() if spec.effect == "bot_mutation")
BOT_ACTOR_METHODS = frozenset(name for name in CORE_METHODS if name.startswith(("bot_actor_","managed_bot_access_")))
BOT_ACTOR_MUTATIONS = BOT_ACTOR_METHODS & LIFECYCLE_MUTATIONS
MEMBERSHIP_MUTATIONS = frozenset(name for name, spec in CORE_METHODS.items() if spec.effect == "membership_mutation")
ACCOUNT_MUTATIONS = frozenset(name for name, spec in CORE_METHODS.items() if spec.effect == "account_mutation")
PARTICIPANT_MUTATIONS = frozenset(name for name in MEMBERSHIP_MUTATIONS
                                  if "participant_id" in CORE_METHODS[name].model.model_fields)
PARTICIPANT_ACTIONS = PARTICIPANT_MUTATIONS | {"participant_read","participant_list","participant_request_list"}
CHAT_MUTATIONS = frozenset(
    name for name in MEMBERSHIP_MUTATIONS if name.startswith(("chat_","community_","monoforum_","invite_admin_","topic_","dialog_")))
CHAT_ACTIONS = CHAT_MUTATIONS | {"chat_admin_log_list","chat_statistics_read","message_statistics_read","dialog_peer_settings_read","dialog_appearance_read","chat_profile_appearance_read","chat_usernames_read","chat_username_check","chat_photo_read","chat_photo_history","chat_inspect","chat_links","chat_direct_messages_read","monoforum_list","monoforum_read","monoforum_history","community_inspect","community_link_requests","community_participant_chats","invite_admin_list","invite_admin_link","invite_admin_owners","invite_admin_importers","topic_list","topic_read","dialog_read"}
STORY_READS = frozenset({"story_can_send", "story_active_list", "story_archive_list", "story_pinned_list",
                         "story_read", "story_views_read", "story_interactions_list"})
STORY_MUTATIONS = frozenset({"story_send", "story_edit", "story_edit_media", "story_pin_set",
                             "story_delete", "story_mark_read", "story_record_view"})
INTERACTION_READS = STORY_READS | frozenset({"paid_message_revenue_read","invoice_form_read","message_translate","message_read_receipts","inline_query_read","message_search","message_interaction_read","scheduled_list","chat_send_as_read","suggested_post_read"})
INTERACTION_MUTATIONS = STORY_MUTATIONS | frozenset({"message_transcribe","message_moderate_delete","live_location_edit","live_location_stop","bot_start","bot_share_peers","inline_result_send","suggested_post_propose_free","suggested_post_propose_media_free","suggested_post_propose_payload_free","suggested_post_decide_free","quick_reply_send","chat_send_as_set","message_reactions_set","message_pin_set","poll_create","poll_vote","poll_close",
                                  "scheduled_create","scheduled_create_media","scheduled_create_payload","scheduled_edit","scheduled_edit_media","scheduled_edit_payload","scheduled_cancel","scheduled_send"})
INTERACTION_ACTIONS = INTERACTION_READS | INTERACTION_MUTATIONS
PEER_FILE_MUTATIONS = frozenset({"story_send","story_edit_media","chat_photo_upload","send_media","send_album","scheduled_create_media",
                                "scheduled_edit_media","suggested_post_propose_media_free"})
ACCOUNT_FILE_MUTATIONS = frozenset({"quick_reply_append_media","quick_reply_edit_media",
                                    "account_profile_photo_upload","account_ringtone_upload"})
FILE_MUTATIONS = PEER_FILE_MUTATIONS | ACCOUNT_FILE_MUTATIONS
PAYLOAD_MUTATIONS = frozenset({"send_payload","quick_reply_append_payload","bot_actor_send_payload",
                               "scheduled_create_payload","scheduled_edit_payload","suggested_post_propose_payload_free"})
MUTATIONS = LIFECYCLE_MUTATIONS | MESSAGE_MUTATIONS | MEMBERSHIP_MUTATIONS | ACCOUNT_MUTATIONS

REGISTRY_OPERATIONS = frozenset({"target_prepare", "target_update", "target_remove"})
DURABLE_OPERATIONS = MUTATIONS | REGISTRY_OPERATIONS
# Private owner methods have typed contracts but are not part of the
# delegated CLI/MCP/scenario registry.
PRIVATE_PHONEBOOK_METHODS = {
    "operator_contacts_import": MethodContract(OperatorContactsImport, "Import explicit phonebook records.", "account_mutation"),
    "operator_contacts_remove_by_phone": MethodContract(OperatorContactsRemove, "Remove explicit phonebook entries.", "account_mutation"),
    "operator_contacts_export": MethodContract(AccountOperation, "Export saved contacts using a contacts-only Takeout.", "account_mutation"),
    "operator_contacts_export_abort": MethodContract(OperatorContactsExportAbort, "Recover an exact owned Takeout.", "account_mutation"),
    "operator_contacts_export_read": MethodContract(OperatorContactsArtifact, "Read a verified private phonebook artifact."),
    "operator_contacts_export_delete": MethodContract(OperatorContactsArtifact, "Remove a selected private phonebook artifact.", "local_write"),
}
PRIVATE_PHONEBOOK_MUTATIONS = frozenset(name for name, spec in PRIVATE_PHONEBOOK_METHODS.items()
                                      if spec.effect == "account_mutation")
PRIVATE_DURABLE_OPERATIONS = frozenset({"operator_session_logout"}) | PRIVATE_PHONEBOOK_MUTATIONS
