# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Telethon adapter for already-enrolled accounts; no sign-in or token export."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import re
from contextlib import AsyncExitStack
from functools import partial
from types import SimpleNamespace

from telethon import events, errors, functions, types, utils

from .config import TelyxError, private_stat
from .native_client import native_client, verify_network
from .diagnostic import exception_details, failure_log
from .bot_api import redact, redact_json
from .store import encode, now, digest
from .native_payload import native_media, verify_payload
from .native_content_utilities import translate_messages, transcribe_message, transcription_route_fields
from .models import STORY_READS, STORY_MUTATIONS
from .native_stories import (read_story, change_story, context as story_context, exact as exact_story,
                             require_available as require_story_available, related_ids as story_related_ids)
from .native_file_content import media_metadata as _media_metadata, media_summary, verify_file_content, prepare_file, native_audio_attributes
from .peers import (peer_id, peer_fields, peer_namespace, matches_context,
                    sent_by_actor, owned_outgoing, iter_dialog_identities, describe_peer, ResolvedNativePeer,
                    forward_metadata)
from .native_membership import read_membership, read_invite, membership_request, change_membership, join_invite
from .native_account import read_profile, update_profile, read_contacts, contact_reference, change_contact
from .native_phonebook import prepare_phonebook
from .native_business import deliver_shortcut,quick_reply_selection
from .native_saved import SAVED_READS,read_saved
from .native_privacy import DIALOG_PRIVACY_MUTATIONS,read_peer_settings,change_dialog_privacy,verify_transfer_allowed
from .native_profile import CHAT_PROFILE_MUTATIONS,chat_appearance,change_chat_profile
from .native_appearance import read_dialog_appearance, change_dialog_appearance, DIALOG_APPEARANCE_MUTATIONS
from .native_authorizations import prepare_current_logout
from .native_account_settings import (read_account_setting, change_account_setting,
                                      SETTINGS_MUTATIONS, setting_peer_ids)
from .native_participants import read_participant, list_participants, subject_reference, change_admin, change_participant
from .native_admin_log import list_admin_log
from .native_history import ordinary_history
from .native_statistics import read_statistics
from .native_chats import (read_chat, change_chat, prepare_creation, change_reactions,
                           convert_chat, read_chat_links, change_discussion)
from .native_topics import (list_topics, read_topic, change_topic, send_topic_message,
                            history_topic, message_topic, topic_reply)
from .native_chat_media import read_chat_photo,change_chat_photo
from .native_chats import read_chat_usernames,check_chat_username,change_chat_username
from .native_communities import (list_communities,read_community,link_requests as community_requests,
                                 participant_chats as community_participant_chats,create_community,change_community,
                                 community_membership,resolve_marked_entity)
from .native_dialogs import read_dialog, change_dialog
from .native_inline import query_results,prepare_result
from .native_bot_interactions import prepare_start,prepare_share,request_peer_constraints
from .native_updates import normalize as normalize_update,SUPPORTED_UPDATES
from .native_interactions import (owned_bots, interaction_context, exact_message, interaction_state,
                                  search_messages, scheduled_read, change_interaction, change_schedule,
                                  create_poll, interaction_preflight, read_send_as, change_send_as, send_as_snapshot)
from .native_monoforum import change_direct_messages, read_direct_messages, list_threads, read_thread, history_thread, read_thread_history, read_thread_reactions, change_thread_state
from .native_routing import message_route, monoforum_route
from .native_suggested import suggested_metadata, free_proposal, suggestion_route, read_proposal, prepare_decision
from .native_folders import list_folders, change_folder, PEER_LISTS
from .native_shared_folders import read_shared_folder, change_shared_folder, SHARED_READS, SHARED_MUTATIONS, digest_slug
from .native_blocklist import blocked_snapshot, read_block, change_block
from .native_invites import (pending_requests, decide_request, exported_invites, change_exported_invite,
                             invite_owners,invite_importers)
from .message_content import (native_entities, projected_entities, redact_projected_links,
                              reply_context, verify_text)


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
        if native.peer_types is not None:
            result["inline_peer_types"]=[type(item).__name__ for item in native.peer_types]
    if isinstance(native,types.InlineButtonTypeDisabled):
        result["disabled"]=True
    if isinstance(native, types.InlineButtonTypeCopy):
        result["copy_text"] = native.copy_text
    if isinstance(native, types.InlineButtonTypeUserProfile):
        result["user_id"] = native.user_id
    if isinstance(native, types.ButtonTypeRequestPeer):
        result["button_id"] = native.button_id
        result["max_quantity"] = native.max_quantity
        result["peer_kind"] = type(native.peer_type).__name__
        result["peer_constraints"]=request_peer_constraints(native)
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


def verified_media_message(message, item, req, user_id, bot_id, error_kind, *, route=None):
    if (not isinstance(message, types.Message) or message.chat_id != bot_id
            or message.id <= 0 or not (route.outgoing(message) if route is not None else sent_by_actor(message,user_id,bot_id))):
        raise TelyxError(error_kind)
    verify_file_content(message,item,req,error_kind)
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


def serialize_message(message, network, user_id, chat_id, *, peer_kind=None):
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
    if peer_kind in ("user", "self"):
        result.update(peer_fields(chat_id, peer_kind))
        result["sender_id"] = message.sender_id
    if peer_kind=="monoforum" and getattr(message,"saved_peer_id",None) is not None:
        result["thread_peer_id"]=peer_id(message.saved_peer_id)
    if chat_id < 0:
        result["sender_id"] = message.sender_id
        result["peer_namespace"] = peer_namespace(chat_id)
        if getattr(message,"post",False):
            result["post"] = True
    suggested=suggested_metadata(message)
    if suggested is not None:
        result["suggested_post"]=suggested
    if getattr(message,"paid_suggested_post_stars",False) or getattr(message,"paid_suggested_post_ton",False):
        result["paid_suggested_post_currency"]="XTR" if message.paid_suggested_post_stars else "TON"
    summary = _media_metadata(message.media)
    if summary is not None:
        result["media"] = summary
    from .message_content import native_rich_metadata
    rich=native_rich_metadata(getattr(message,"rich_message",None))
    if rich is not None:
        result["native_rich_content"]=rich
    entities = projected_entities(getattr(message, "entities", None), result["text"])
    if entities:
        result["entities"] = entities
        result["entity_offsets"] = "telegram_utf16"
    reply = reply_context(message, chat_id)
    if reply is not None:
        result["reply_context"] = reply
        if reply.get("forum_topic") and reply.get("same_chat"):
            result["topic_id"]=message_topic(message,chat_id)
    keyboard = keyboard_metadata(message.reply_markup)
    if keyboard is not None:
        result["keyboard"] = keyboard
    forwarded = forward_metadata(getattr(message, "fwd_from", None))
    if forwarded is not None:
        result["forward"] = forwarded
    if getattr(message, "noforwards", None) is True:
        result["protected_content"] = True
    via_bot_id=getattr(message,"via_bot_id",None)
    if type(via_bot_id) is int and via_bot_id>0:
        result["via_bot_id"]=via_bot_id
    guest_caller=getattr(message,"guestchat_via_from",None)
    if guest_caller is not None:
        result["guest_caller_marked_id"]=peer_id(guest_caller)
        result["guest_message"]=True
    effect=getattr(message,"effect",None)
    if type(effect) is int:
        result["message_effect_id"]=str(effect)
    from .message_content import native_preview_evidence
    preview=native_preview_evidence(message)
    if preview is not None:
        result["link_preview"]=preview
    if getattr(message,"silent",None) is True:
        result["silent"]=True
    grouped_id = getattr(message, "grouped_id", None)
    if type(grouped_id) is int:
        result["grouped_id"] = grouped_id
    # Project once over the complete message. Offsets are for original
    # Telegram text, not for the replacement characters of a redaction.
    projected = redact_json(redact_projected_links(result))
    if entities and projected["text"] != result["text"]:
        projected["entity_offsets"] = "original_telegram_utf16_text_redacted"
    return projected


def provider_error(exc, *, membership_effect=False, profile_effect=False, contact_effect=False, authorization_effect=False, interaction_effect=False, appearance_effect=False, phonebook_effect=False, story_effect=False):
    # Explicit provider rejection is distinct from timeout/unknown delivery.
    # A callback timeout is NOT proof that the bot did nothing.
    definitive = (
        errors.FloodWaitError, errors.SlowModeWaitError, errors.PeerIdInvalidError,
        errors.MessageIdInvalidError, errors.ChatWriteForbiddenError,
        errors.ButtonDataInvalidError, errors.UserIsBlockedError, errors.MessageTooLongError,
        errors.MessageEmptyError, errors.ChatForwardsRestrictedError,
    )
    if membership_effect:
        # These are explicit single native membership-request rejections.
        # Readback failures after submission are wrapped as uncertain before
        # reaching this classifier.
        definitive += (errors.ChannelPrivateError, errors.ChatAdminRequiredError,
                       errors.ChannelsTooMuchError, errors.ChannelInvalidError,
                       errors.UserBannedInChannelError, errors.UserNotParticipantError,
                       errors.ChatIdInvalidError, errors.UserCreatorError,
                       errors.InviteHashExpiredError, errors.InviteHashInvalidError,
                       errors.InviteHashEmptyError, errors.UsersTooMuchError,
                       errors.RightForbiddenError, errors.AdminRankInvalidError,
                       errors.AdminRankEmojiNotAllowedError, errors.UserAdminInvalidError,
                       errors.ChatAdminInviteRequiredError, errors.AdminsTooMuchError,
                       errors.UserIdInvalidError, errors.UserPrivacyRestrictedError,
                       errors.ChatTitleEmptyError, errors.UsersTooFewError,
                       errors.UserRestrictedError, errors.BannedRightsInvalidError,
                       errors.ParticipantIdInvalidError, errors.UserNotMutualContactError,
                       errors.UserChannelsTooMuchError, errors.HideRequesterMissingError,
                       errors.ChannelForumMissingError, errors.PremiumAccountRequiredError,
                       errors.UsernameInvalidError, errors.UsernameOccupiedError,
                       errors.ChatDiscussionUnallowedError, errors.TtlPeriodInvalidError,
                       errors.PinnedDialogsTooMuchError, errors.FilterIdInvalidError,
                       errors.FilterTitleEmptyError, errors.FilterIncludeEmptyError,
                       errors.FilterNotSupportedError, errors.SettingsInvalidError)
        # A bot cannot join a broadcast as an ordinary member. This is
        # a documented rejection of the single InviteToChannel RPC,
        # not an uncertain effect or evidence of administrator admission.
        if isinstance(exc,errors.UserBotError) and isinstance(getattr(exc,"request",None),functions.channels.InviteToChannelRequest):
            definitive += (errors.UserBotError,)
    if interaction_effect:
        definitive += (errors.ReactionInvalidError, errors.ReactionsTooManyError,
                       errors.MessagePollClosedError, errors.OptionInvalidError,
                       errors.OptionsTooMuchError, errors.PollAnswerInvalidError,
                       errors.PollAnswersInvalidError, errors.PollOptionDuplicateError,
                       errors.PollOptionInvalidError, errors.PollQuestionInvalidError,
                       errors.PollUnsupportedError, errors.ChatSendPollForbiddenError,
                       errors.BroadcastPublicVotersForbiddenError, errors.ScheduleBotNotAllowedError,
                       errors.ScheduleDateInvalidError, errors.ScheduleDateTooLateError,
                       errors.ScheduleStatusPrivateError, errors.ScheduleTooMuchError,
                       errors.ChatAdminRequiredError, errors.PremiumAccountRequiredError, errors.SendAsPeerInvalidError,
                       errors.MessageNotModifiedError,errors.InlineResultExpiredError,
                       errors.ResultIdInvalidError,errors.QueryIdEmptyError,errors.ResultIdEmptyError,
                       errors.StartParamEmptyError,errors.StartParamInvalidError,errors.StartParamTooLongError,
                       errors.BotInvalidError)
    if profile_effect:
        definitive += (errors.FirstNameInvalidError, errors.AboutTooLongError,
                       errors.UsernameInvalidError,errors.UsernameOccupiedError,
                       errors.UsernamePurchaseAvailableError)
    if appearance_effect:
        definitive += (errors.PremiumAccountRequiredError,errors.DocumentInvalidError,errors.FileReferenceExpiredError,
                       errors.ChannelInvalidError,errors.ChatAdminRequiredError,errors.SensitiveChangeForbiddenError,
                       errors.ThemeInvalidError,errors.ThemeFormatInvalidError,errors.WallpaperInvalidError,
                       errors.EmojiInvalidError,errors.EmojiNotModifiedError)
    if authorization_effect:
        definitive += (errors.HashInvalidError,errors.FreshResetAuthorisationForbiddenError)
    if contact_effect:
        definitive += (errors.UserIdInvalidError,errors.FirstNameInvalidError,errors.UserPrivacyRestrictedError)
    if phonebook_effect:
        definitive += (errors.PhoneNumberInvalidError, errors.ContactIdInvalidError,
                       errors.FirstNameInvalidError, errors.TakeoutInitDelayError)
    if story_effect:
        # Telethon's generated exceptions inherit generic BAD_REQUEST /
        # FORBIDDEN messages. Recognize the SDK types for the documented
        # story rejections, in addition to the identifier fallback below.
        definitive += (errors.ChannelInvalidError, errors.ChatAdminRequiredError,
                       errors.ImageProcessFailedError, errors.MediaCaptionTooLongError,
                       errors.MediaEmptyError, errors.PhotoInvalidDimensionsError,
                       errors.PremiumAccountRequiredError, errors.ReactionInvalidError,
                       errors.MaxIdInvalidError)
    # New native error identifiers can precede generated SDK classes.
    # Keep exact documented rejection identifiers, not arbitrary provider text.
    topic_error=(getattr(exc,"message",None) if isinstance(exc,errors.RPCError)
                 and getattr(exc,"code",None)==400 and
                 getattr(exc,"message",None) in ("TOPIC_CLOSED","TOPIC_ID_INVALID") else None)
    appearance_error=(getattr(exc,"message",None) if appearance_effect and isinstance(exc,errors.RPCError)
                      and getattr(exc,"code",None) in (400,403) and getattr(exc,"message",None) in
                      ("COLOR_INVALID","BOOSTS_REQUIRED","SENSITIVE_CHANGE_FORBIDDEN","THEME_INVALID",
                       "THEME_FORMAT_INVALID","THEME_SLUG_INVALID","WALLPAPER_INVALID","WALLPAPER_NOT_FOUND",
                       "EMOJI_INVALID","EMOJI_NOT_MODIFIED") else None)
    transcription_error=(getattr(exc,"message",None) if interaction_effect and isinstance(exc,errors.RPCError)
                         and getattr(exc,"code",None)==400 and getattr(exc,"message",None) in
                         ("MSG_VOICE_MISSING","MSG_VOICE_TOO_LONG") else None)
    story_identifier=getattr(exc,"message",None)
    story_error=(story_identifier if story_effect and isinstance(exc,errors.RPCError)
                 and getattr(exc,"code",None) in (400,403,420)
                 and isinstance(story_identifier,str) and
                 (story_identifier in ("BOOSTS_REQUIRED","STORIES_TOO_MUCH","STORY_PERIOD_INVALID",
                   "STORY_ID_INVALID","STORY_NOT_MODIFIED","PREMIUM_ACCOUNT_REQUIRED","CHAT_ADMIN_REQUIRED",
                   "MEDIA_CAPTION_TOO_LONG","MEDIA_EMPTY","MEDIA_FILE_INVALID","MEDIA_TYPE_INVALID",
                   "IMAGE_PROCESS_FAILED","PHOTO_INVALID_DIMENSIONS","VIDEO_DURATION_INVALID",
                   "CHANNEL_INVALID","PEER_ID_INVALID","REACTION_INVALID","MAX_ID_INVALID",
                   "STORIES_NEVER_CREATED","STORY_ID_EMPTY","MEDIA_VIDEO_STORY_MISSING","VENUE_ID_INVALID",
                   "BOT_ACCESS_FORBIDDEN","BUSINESS_CONNECTION_INVALID")
                  or re.fullmatch(r"STORY_SEND_FLOOD_(WEEKLY|MONTHLY)_[0-9]+",story_identifier))
                 else None)
    error = {"kind": "provider_rejected" if isinstance(exc, definitive) or topic_error or appearance_error or transcription_error or story_error else "outcome_unknown",
             "provider_error": type(exc).__name__, **exception_details(exc)}
    if topic_error or appearance_error or transcription_error or story_error:
        error["provider_identifier"]=topic_error or appearance_error or transcription_error or story_error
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
                client.add_event_handler(partial(self._observe_raw,client),events.Raw(types=SUPPORTED_UPDATES))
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
                    payload = serialize_message(event.message, self.account.network, self.user_id, peer_id(bot),
                                                peer_kind=describe_peer(bot, actor_id=self.user_id).kind)
                    self.observe(alias, {"kind": kind, **payload})
                except Exception as exc:
                    # A failed local observation is not proof of a missing
                    # remote event. Keep safe, process-local failure evidence.
                    self._observation_failed(alias, kind, exc)

    async def _observe_raw(self,client,update):
        if self.client is not client or self.user_id is None:
            return
        actor=self.user_id
        try:
            # Project the entire native update before recording effects so a
            # malformed multi-peer update cannot yield a false partial batch.
            rows=list(normalize_update(update,actor))
        except Exception as exc:
            # An unresolved update is an account observation diagnostic, not
            # a guessed chat or a retained raw provider payload.
            self._observation_failed(None,"native_update_projection",exc)
            return
        for marked,payload in rows:
            aliases=[None] if marked is None else [alias for alias,entity in self.targets.items()
                                                   if peer_id(entity)==marked]
            if aliases and marked is not None and payload["kind"]=="message_transcription":
                entity=self.targets[aliases[0]]
                def check_transcription_context():
                    if self.client is not client or self.user_id!=actor or self.targets.get(aliases[0]) is not entity:
                        raise TelyxError("transcription_update_context_changed")
                try:
                    route_fields=await transcription_route_fields(client,entity,
                        describe_peer(entity,actor_id=actor),payload["message_id"],check_transcription_context)
                    check_transcription_context()
                    payload={**payload,**route_fields}
                except Exception as exc:
                    self._observation_failed(aliases[0],payload["kind"],exc)
                    continue
            for alias in aliases:
                if self.client is not client or self.user_id!=actor:
                    return
                try:
                    event=payload
                    if alias is not None and payload["kind"]=="message_transcription":
                        entity=self.targets.get(alias)
                        if entity is None or peer_id(entity)!=marked:
                            continue
                    if (alias is not None and payload["kind"] in ("scheduled_message_changed","scheduled_queue_changed")
                            and describe_peer(self.targets[alias],actor_id=actor).kind=="monoforum"
                            and payload.get("thread_peer_id") is None):
                        # A native queue-level update may not identify a user
                        # thread. Do not disclose its IDs across thread grants.
                        event={k:payload[k] for k in ("native_type","basis","marked_id")}
                        event.update(kind="scheduled_queue_changed",readback_required=True)
                    self.observe(alias,event)
                except Exception as exc:
                    self._observation_failed(alias,payload["kind"],exc)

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
                entity = await self.client.get_entity(config.username or config.bot_id)
                if not isinstance(entity, types.User) or not entity.bot:
                    self.invalidate(("target", target))
                    raise TelyxError("bot_identity_required")
                if config.username is not None and (entity.username or "").casefold() != config.username.lstrip("@").casefold():
                    self.invalidate(("target", target))
                    raise TelyxError("bot_username_mismatch")
            else:
                # Non-bot associations have a required stable marked ID.
                # A mutable optional username is a lookup hint, not identity.
                # Keep it as a fallback when this session has not cached an
                # input peer for the stable ID.
                client,actor=self.client,self.user_id
                def check_context():
                    if self.client is not client or self.user_id!=actor:
                        raise TelyxError("account_identity_changed")
                try:
                    entity = (await resolve_marked_entity(client,config.peer_id,actor,check_context)
                              if config.kind=="community" else await client.get_entity(config.peer_id))
                except TelyxError as exc:
                    if exc.details.get("kind")=="peer_identity_mismatch":
                        self.invalidate(("target",target))
                    raise
                except ValueError:
                    if config.username is None:
                        raise
                    entity = await self.client.get_entity(config.username)
                if not matches_context(config,entity,self.user_id):
                    self.invalidate(("target", target))
                    raise TelyxError("peer_identity_mismatch")
            self.bind(("target", target), peer_id(entity))
            self.targets[target] = entity
            # Catch-up is best effort; history remains authoritative for reconciliation.
            await self.client.catch_up()
            return self.client, entity

    async def recover_observation(self,target=None):
        # Telethon's catch_up queues an update-difference request. It does
        # not wait for delivery, and never proves gap-free local evidence.
        if target is not None:
            client,entity,actor,check=await self.participant_context(target)
        else:
            client,actor,check=await self.account_context()
        await client.catch_up()
        check()
        return {"user_id":actor,"recovery":"difference_requested","complete":False,
                "basis":"native_sdk_catch_up","readback_required":True}

    async def account_identity(self):
        await self.connect()
        return {"user_id": self.user_id}

    async def identity(self, target):
        _, bot = await self.resolve(target)
        return {"user_id": self.user_id, **peer_fields(peer_id(bot), self.account.targets[target].kind)}

    async def iter_peer_identities(self, *, limit=None, folder=None):
        # Core establishes the selected account grant before enumeration.
        await self.connect()
        client, actor = self.client, self.user_id
        def check_context():
            if self.client is not client or self.user_id != actor:
                raise TelyxError("account_identity_changed")
        async for identity in iter_dialog_identities(client, actor, limit=limit, folder=folder,
                                                     check_context=check_context):
            yield identity

    async def resolve_native_peer(self, *, marked_id=None, username=None):
        await self.connect()
        client, actor = self.client, self.user_id
        if marked_id is not None:
            # Resolve in the selected account's native entity/session context.
            def check_context():
                if self.client is not client or self.user_id!=actor:
                    raise TelyxError("account_identity_changed")
            entity=await resolve_marked_entity(client,marked_id,actor,check_context)
        else:
            response = await client(functions.contacts.ResolveUsernameRequest(username.lstrip("@")))
            if not isinstance(response, types.contacts.ResolvedPeer):
                raise TelyxError("peer_resolution_unconfirmed")
            actual_id = peer_id(response.peer)
            matches = [item for item in (*response.users, *response.chats)
                       if peer_id(item) == actual_id]
            if len(matches) != 1:
                raise TelyxError("peer_resolution_unconfirmed")
            entity = matches[0]
        primary = getattr(entity, "username", None)
        names = tuple(dict.fromkeys(name.casefold() for name in (
            primary, *(item.username for item in (getattr(entity, "usernames", None) or [])
                       if item.active)) if name))
        if username is not None and username.lstrip("@").casefold() not in names:
            raise TelyxError("peer_identity_mismatch")
        if self.client is not client or self.user_id != actor:
            raise TelyxError("account_identity_changed")
        return ResolvedNativePeer(describe_peer(entity, actor_id=actor), primary, names)

    async def read_registered_membership(self, target):
        # Use the same verified
        # session owner and registered peer binding as existing workflows.
        client, entity = await self.resolve(target)
        actor = self.user_id
        def check():
            if self.client is not client or self.user_id != actor or self.targets.get(target) is not entity:
                raise TelyxError("membership_context_changed")
        if describe_peer(entity,actor_id=actor).kind=="community":
            result=await community_membership(client,entity,actor,check)
        else:
            result=await read_membership(client,entity,actor)
        check()
        return result

    async def participant_context(self, target):
        client, entity = await self.resolve(target)
        actor = self.user_id
        def check():
            if self.client is not client or self.user_id != actor or self.targets.get(target) is not entity:
                raise TelyxError("membership_context_changed")
        return client, entity, actor, check

    async def participant_read(self, req):
        client, entity, actor, check = await self.participant_context(req.target)
        return await read_participant(client, entity, actor, req.participant_id, check)

    async def participant_list(self, req):
        client, entity, actor, check = await self.participant_context(req.target)
        return await list_participants(client, entity, actor, req.offset, req.limit,
                                       req.mode, req.query, check)

    async def participant_request_list(self, req):
        client, entity, actor, check = await self.participant_context(req.target)
        return await pending_requests(client, entity, actor, check, offset=req.offset, limit=req.limit)

    async def invite_admin_read(self, method, req):
        client,entity,actor,check=await self.participant_context(req.target)
        if method=="invite_admin_owners":
            return await invite_owners(client,entity,actor,check)
        subject=await subject_reference(client,req.admin_id,actor) if req.admin_id is not None else None
        check()
        if method=="invite_admin_importers":
            return await invite_importers(client,entity,actor,req,check,subject)
        result=await exported_invites(client,entity,actor,req,check,
                                     find=method=="invite_admin_link",subject=subject)
        if method=="invite_admin_link":
            from .native_invites import invite_ref
            return {"invite_ref":invite_ref(result),"selected_admin_id":req.admin_id,"link":result.link}
        return result

    async def prepare_invite_admin(self,method,req,authorize,*,progress):
        client,entity,actor,check=await self.participant_context(req.target)
        admin_id=getattr(req,"admin_id",None)
        subject=await subject_reference(client,admin_id,actor) if admin_id is not None else None
        check()
        authorize()
        async def invoke():
            return await change_exported_invite(client,entity,actor,req,method,check,authorize,progress,subject)
        return invoke

    async def history_monoforum_thread(self,req):
        return (await self.monoforum_read("monoforum_history",req,ordinary_limit=True))["messages"]

    async def history_forum_topic(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        marked=peer_id(entity)
        kind=describe_peer(entity,actor_id=actor).kind
        return await history_topic(client,entity,actor,req,check,
            lambda m:serialize_message(m,self.account.network,actor,marked,peer_kind=kind))

    async def send_topic_media(self,client,entity,actor,req,method,check,authorize,progress):
        from .message_content import native_send_options,native_delivery_evidence
        route=await message_route(client,entity,actor,req,check,authorize)
        peer,input_peer,reply=route.peer,route.input_peer,route.reply
        delivery=native_send_options(req)
        prefix="forum" if route.topic_id is not None else "monoforum" if route.thread_peer_id is not None else "native"
        progress({"stage":prefix+"_media_prepared",**route.fields()})
        single=method=="send_media"
        items=[req] if single else req.files
        messages=[]
        acknowledged=[]
        # Match the installed SDK's native album batch size. The request
        # itself has no total local cap; a final singleton is sent normally.
        batch_size=10
        for start in range(0,len(items),batch_size):
            batch=items[start:start+batch_size]
            try:
                native_items=[]
                for item in batch:
                    check()
                    route.authorize(authorize)
                    # The existing pinned SDK upload path does not send a message.
                    media=await prepare_file(client,item,req,check,lambda:route.authorize(authorize),
                                             album=not single and len(batch)>1)
                    if len(batch)>1 and isinstance(media,(types.InputMediaUploadedPhoto,
                                                          types.InputMediaUploadedDocument)):
                        route.authorize(authorize)
                        uploaded=await client(functions.messages.UploadMediaRequest(input_peer,media))
                        check()
                        if isinstance(uploaded,types.MessageMediaPhoto) and isinstance(uploaded.photo,types.Photo):
                            media=utils.get_input_media(uploaded.photo)
                        elif isinstance(uploaded,types.MessageMediaDocument) and isinstance(uploaded.document,types.Document):
                            media=utils.get_input_media(uploaded.document,supports_streaming=bool(req.supports_streaming))
                        else:
                            raise TelyxError(prefix+"_media_upload_unconfirmed")
                    if media is None:
                        raise TelyxError(prefix+"_media_upload_unconfirmed")
                    native_items.append(types.InputSingleMedia(media,item.caption,
                                        entities=native_entities(item.entities)))
                check()
                route.authorize(authorize)
                if len(batch)==1:
                    item=native_items[0]
                    native=functions.messages.SendMediaRequest(input_peer,item.media,item.message,
                        random_id=item.random_id,entities=item.entities,reply_to=reply,send_as=route.send_as,**delivery)
                else:
                    native=functions.messages.SendMultiMediaRequest(input_peer,native_items,reply_to=reply,send_as=route.send_as,**delivery)
                response=await client(native)
            except Exception as exc:
                if messages:
                    raise TelyxError(prefix+"_album_incomplete",error_type=type(exc).__name__) from None
                raise
            try:
                check()
                random_ids=[item.random_id for item in native_items]
                if len(set(random_ids))!=len(random_ids):
                    raise TelyxError(prefix+"_media_acknowledgement_unconfirmed")
                if len(batch)==1 and isinstance(response,types.UpdateShortSentMessage):
                    mids=[response.id]
                elif isinstance(response,(types.Updates,types.UpdatesCombined)):
                    pairs=[(u.random_id,u.id) for u in response.updates
                           if isinstance(u,types.UpdateMessageID) and u.random_id in random_ids]
                    if len(pairs)!=len(random_ids) or len(dict(pairs))!=len(random_ids):
                        raise TelyxError(prefix+"_media_acknowledgement_unconfirmed")
                    mids=[dict(pairs)[rid] for rid in random_ids]
                else:
                    raise TelyxError(prefix+"_media_acknowledgement_unconfirmed")
                if (any(type(mid) is not int or mid<=0 or mid in acknowledged for mid in mids)
                        or len(set(mids))!=len(mids)):
                    raise TelyxError(prefix+"_media_acknowledgement_unconfirmed")
                acknowledged.extend(mids)
                progress({"stage":prefix+"_media_acknowledged",**route.fields(),
                          "message_ids":list(acknowledged)})
                # Request exact IDs and verify content, actual peer, sender,
                # destination topic and reply on every member of the batch.
                result=await client.get_messages(entity,ids=mids)
                check()
                if not isinstance(result,(list,tuple)) or len(result)!=len(batch):
                    raise TelyxError(prefix+"_media_readback_unconfirmed")
                for mid,message,item in zip(mids,result,batch):
                    verified_media_message(message,item,req,actor,peer.marked_id,prefix+"_media_message_mismatch",route=route)
                    if message.id!=mid or not route.belongs(message):
                        raise TelyxError(prefix+"_media_message_mismatch")
                if len(batch)>1 and (not result[0].grouped_id or
                        any(m.grouped_id!=result[0].grouped_id for m in result)):
                    raise TelyxError(prefix+"_album_group_unconfirmed")
                route.authorize(authorize)
                messages.extend(result)
            except Exception as exc:
                raise TelyxError(prefix+"_media_readback_unconfirmed",error_type=type(exc).__name__,
                    reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
        projected=[{**serialize_message(m,self.account.network,actor,peer.marked_id,peer_kind=peer.kind),
                    **route.fields(),**native_delivery_evidence(req,m,reply)} for m in messages]
        return projected[0] if single else {"messages":projected,"groups":media_groups(messages),**route.fields()}

    async def prepare_topic_send(self,method,req,authorize,*,progress):
        client,entity,actor,check=await self.participant_context(req.target)
        marked=peer_id(entity)
        kind=describe_peer(entity,actor_id=actor).kind
        payload=method=="send_payload"
        async def invoke():
            if method in ("send_media","send_album"):
                return await self.send_topic_media(client,entity,actor,req,method,check,authorize,progress)
            if payload and req.button is not None:
                source=await self.payload_button(client,entity,req)
                check()
                route=await message_route(client,entity,actor,req,check,authorize)
                if not route.belongs(source):
                    raise TelyxError("forum_payload_button_topic_mismatch" if req.topic_id is not None else "payload_button_context_mismatch")
            return await send_topic_message(client,entity,actor,req,check,authorize,progress,
                lambda m:serialize_message(m,self.account.network,actor,marked,peer_kind=kind),
                payload=payload)
        return invoke

    async def prepare_context_edit_delete(self,method,req,authorize,*,progress):
        client,entity,actor,check=await self.participant_context(req.target)
        route=await message_route(client,entity,actor,req,check,authorize,for_read=True)
        marked=route.peer.marked_id
        async def selected():
            message=await client.get_messages(entity,ids=req.message_id)
            check()
            if (not isinstance(message,types.Message) or message.id!=req.message_id
                    or not route.belongs(message) or not message.out
                    or not (owned_outgoing(message,actor,marked,req._recorded_send) or req._recorded_send)):
                raise TelyxError("outgoing_message_mismatch")
            return message
        await selected()
        if method=="delete_message" and route.peer.namespace=="channel" and not req.revoke:
            raise TelyxError("provider_requires_revoke")
        async def invoke():
            await selected()
            route.authorize(authorize)
            progress({"stage":"message_context_prepared",**route.fields(),"message_id":req.message_id})
            if method=="edit_message":
                options={"parse_mode":None}
                if req.entities is not None:
                    options["formatting_entities"]=native_entities(req.entities)
                from .message_content import native_preview,native_delivery_evidence
                preview=getattr(req,"link_preview_options",None)
                if preview is None:
                    message=await client.edit_message(entity,req.message_id,req.text,**options)
                else:
                    flags,media=native_preview(preview)
                    response=await client(functions.messages.EditMessageRequest(
                        route.input_peer,req.message_id,message=req.text,media=media,
                        entities=native_entities(req.entities),**flags))
                    if not isinstance(response,(types.Updates,types.UpdatesCombined,types.UpdateShort)):
                        raise TelyxError("unconfirmed_edit_result")
                    progress({"stage":"native_edit_acknowledged","message_id":req.message_id,**route.fields()})
                    message=await selected()
                check()
                if (not isinstance(message,types.Message) or message.id!=req.message_id
                        or not route.belongs(message) or not message.out):
                    raise TelyxError("unconfirmed_edit_result")
                verify_text(message,req,error_kind="unconfirmed_edit_result")
                route.authorize(authorize)
                return {**serialize_message(message,self.account.network,actor,marked,peer_kind=route.peer.kind),
                        **route.fields(),**native_delivery_evidence(req,message)}
            affected=await client.delete_messages(entity,[req.message_id],revoke=req.revoke)
            if not (isinstance(affected,(list,tuple)) and len(affected)==1
                    and isinstance(affected[0],types.messages.AffectedMessages)):
                raise TelyxError("unconfirmed_delete_result")
            remaining=await client.get_messages(entity,ids=req.message_id)
            check()
            if remaining is not None and not (isinstance(remaining,types.MessageEmpty) and remaining.id==req.message_id):
                raise TelyxError("unconfirmed_delete_result",provider_acknowledged=True,
                    pts_count=affected[0].pts_count,message_id=req.message_id,
                    readback_state="present" if isinstance(remaining,types.Message) else "unverified")
            route.authorize(authorize)
            return {"message_id":req.message_id,"revoke":req.revoke,"absence_confirmed":True,**route.fields()}
        return invoke

    async def dialog_peer_settings_read(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return await read_peer_settings(client,entity,actor,check)

    async def dialog_appearance_read(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return await read_dialog_appearance(client,entity,actor,check)

    async def dialog_read(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return await read_dialog(client,entity,actor,check)

    async def prepare_dialog(self,method,req,authorize,*,progress):
        client,entity,actor,check=await self.participant_context(req.target)
        async def invoke():
            if method in DIALOG_APPEARANCE_MUTATIONS:
                return await change_dialog_appearance(client,entity,actor,req,method,check,authorize,progress)
            if method in DIALOG_PRIVACY_MUTATIONS:
                return await change_dialog_privacy(client,entity,actor,req,method,check,authorize,progress)
            return await change_dialog(client,entity,actor,req,method,check,authorize,progress)
        return invoke

    async def chat_profile_appearance_read(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return await chat_appearance(client,entity,actor,check)

    async def chat_usernames_read(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return redact_json(await read_chat_usernames(client,entity,actor,check))

    async def chat_username_check(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return redact_json(await check_chat_username(client,entity,actor,req,check))

    async def chat_photo_read(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return await read_chat_photo(client,entity,actor,req,"chat_photo_read",check)

    async def chat_photo_history(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return await read_chat_photo(client,entity,actor,req,"chat_photo_history",check)

    async def native_statistics_read(self, req, authorize):
        client, entity, actor, check = await self.participant_context(req.target)
        return await read_statistics(client, entity, actor, req, check, authorize)

    async def chat_admin_log_list(self, req, authorize):
        client, entity, actor, check = await self.participant_context(req.target)
        return await list_admin_log(client, entity, actor, req, check, authorize)

    async def chat_inspect(self, req):
        client, entity, actor, check = await self.participant_context(req.target)
        return await read_chat(client,entity,actor,check)

    async def topic_read(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return redact_json(redact_projected_links(await read_topic(
            client,entity,actor,req.topic_id,check,account_state=True)))

    async def topic_list(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return await list_topics(client,entity,actor,req,check)

    async def prepare_topic(self,method,req,authorize,*,progress):
        client,entity,actor,check=await self.participant_context(req.target)
        async def invoke():
            return await change_topic(client,entity,actor,req,method,check,authorize,progress)
        return invoke

    async def chat_links(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return await read_chat_links(client,entity,actor,check)

    async def community_read(self,method,req,authorize):
        client,entity,actor,check=await self.participant_context(req.target)
        if method=="community_inspect":
            return await read_community(client,entity,actor,check)
        if method=="community_link_requests":
            return await community_requests(client,entity,actor,check,offset=req.offset,limit=req.limit)
        if method=="community_participant_chats":
            return await community_participant_chats(client,entity,actor,req,check,authorize)
        raise TelyxError("unknown_community_action")

    async def chat_direct_messages_read(self,req):
        client,entity,actor,check=await self.participant_context(req.target)
        return await read_direct_messages(client,entity,actor,check)

    async def account_owned_bots_list(self):
        client,actor,check=await self.account_context()
        return await owned_bots(client,actor,check)

    async def inline_context(self,req):
        client,entity,actor,check_destination=await self.participant_context(req.target)
        source_client,bot,source_actor,check_source=await self.participant_context(req.source_target)
        if client is not source_client or actor!=source_actor:
            raise TelyxError("inline_account_context_changed")
        def check():
            check_destination()
            check_source()
        check()
        return client,entity,bot,actor,check

    async def prepare_bot_start(self,req,authorize,*,progress):
        context=req.model_copy(update={"source_target":req.source_target or req.target})
        client,entity,bot,actor,check=await self.inline_context(context)
        return await prepare_start(client,entity,bot,actor,context,check,authorize,progress)

    async def prepare_bot_share(self,req,authorize,*,progress):
        client,bot,actor,check=await self.participant_context(req.target)
        def key_for(message,button):
            return button_key(self.account.network,actor,peer_id(bot),message.id,
                              req.button.row,req.button.column,button)
        return await prepare_share(client,bot,actor,req,check,authorize,progress,key_for)

    async def inline_query_read(self,req,authorize):
        client,entity,bot,actor,check=await self.inline_context(req)
        return await query_results(client,entity,bot,actor,req,check,authorize)

    async def prepare_inline_result(self,req,observation,authorize,*,progress):
        client,entity,bot,actor,check=await self.inline_context(req)
        peer=describe_peer(entity,actor_id=actor)
        project=lambda m:serialize_message(m,self.account.network,actor,peer.marked_id,peer_kind=peer.kind)
        return await prepare_result(client,entity,bot,actor,req,observation,check,authorize,progress,project)

    async def interaction_read(self,method,req,*,authorize=None):
        client,entity,actor,check=await self.participant_context(req.target)
        if method in STORY_READS:
            return await read_story(client,entity,actor,req,method,check,authorize)
        if method=="chat_send_as_read":
            return await read_send_as(client,entity,actor,check)
        if method=="suggested_post_read":
            return await read_proposal(client,entity,actor,req,check,authorize)
        if method=="message_translate":
            return await translate_messages(client,entity,actor,req,check,authorize)
        if method=="paid_message_revenue_read":
            from .native_payments import read_paid_message_revenue
            return await read_paid_message_revenue(client,entity,actor,req,check,authorize)
        if method=="invoice_form_read":
            from .native_payments import read_invoice_form
            return await read_invoice_form(client,entity,actor,req,check,authorize)
        if method=="message_read_receipts":
            from .native_interactions import read_receipts
            return await read_receipts(client,entity,actor,req,check,authorize)
        peer,input_peer,subject=await interaction_context(client,entity,actor,req,check)
        project=lambda m:serialize_message(m,self.account.network,actor,peer.marked_id,peer_kind=peer.kind)
        if method=="message_search":
            return await search_messages(client,entity,peer,input_peer,subject,req,check,project)
        if method=="scheduled_list":
            return await scheduled_read(client,peer,input_peer,req,check,project)
        message=await exact_message(client,entity,peer,req,check)
        return interaction_state(message,req)

    async def prepare_interaction(self,method,req,authorize,*,progress):
        client,entity,actor,check=await self.participant_context(req.target)
        if method in STORY_MUTATIONS:
            async def invoke_story():
                return await change_story(client,entity,actor,req,method,check,authorize,progress)
            return invoke_story
        if method=="suggested_post_decide_free":
            return await prepare_decision(client,entity,actor,req,check,authorize,progress)
        if method in ("suggested_post_propose_free","suggested_post_propose_media_free","suggested_post_propose_payload_free"):
            route=await suggestion_route(client,entity,actor,req,check,authorize,for_read=False)
            project=lambda m:serialize_message(m,self.account.network,actor,route.peer.marked_id,peer_kind=route.peer.kind)
            async def invoke():
                return await send_topic_message(client,entity,actor,req,check,authorize,progress,project,
                                                suggested=free_proposal(req),
                                                payload=method=="suggested_post_propose_payload_free",
                                                file=method=="suggested_post_propose_media_free")
            return invoke
        if method=="quick_reply_send":
            peer=describe_peer(entity,actor_id=actor)
            if peer.kind!="user" or peer.representation!="full":
                raise TelyxError("quick_reply_private_user_required")
            await quick_reply_selection(client,actor,req,check)
            project=lambda m:serialize_message(m,self.account.network,actor,peer.marked_id,peer_kind=peer.kind)
            async def invoke():
                return await deliver_shortcut(client,entity,actor,req,check,authorize,progress,project)
            return invoke
        if method=="chat_send_as_set":
            authorize(req.send_as_id)
            _,choices,_=await send_as_snapshot(client,entity,actor,check)
            if req.send_as_id not in choices:
                raise TelyxError("send_as_peer_not_eligible")
            async def invoke():
                return await change_send_as(client,entity,actor,req,check,authorize)
            return invoke
        if method=="message_transcribe":
            async def invoke():
                return await transcribe_message(client,entity,actor,req,check,authorize,progress)
            return invoke
        if method=="message_moderate_delete":
            from .native_interactions import prepare_moderate_delete
            return await prepare_moderate_delete(client,entity,actor,req,check,authorize,progress)
        if method in ("live_location_edit","live_location_stop"):
            from .native_interactions import prepare_live_location
            peer=describe_peer(entity,actor_id=actor)
            project=lambda m:serialize_message(m,self.account.network,actor,peer.marked_id,peer_kind=peer.kind)
            return await prepare_live_location(client,entity,actor,req,method,check,authorize,progress,project)
        peer,input_peer,subject=await interaction_context(client,entity,actor,req,check)
        project=lambda m:serialize_message(m,self.account.network,actor,peer.marked_id,peer_kind=peer.kind)
        await interaction_preflight(client,entity,peer,input_peer,subject,req,method,check,project)
        authorize()
        async def invoke():
            check()
            authorize()
            if method.startswith("scheduled_"):
                return await change_schedule(client,entity,peer,input_peer,subject,actor,req,method,
                                             check,authorize,progress,project)
            if method=="poll_create":
                return await create_poll(client,entity,peer,input_peer,subject,actor,req,check,authorize,progress,project)
            return await change_interaction(client,entity,peer,input_peer,req,method,check,authorize)
        return invoke

    async def monoforum_read(self,method,req,*,ordinary_limit=False):
        client,entity,actor,check=await self.participant_context(req.target)
        if method=="monoforum_list":
            return await list_threads(client,entity,actor,req,check)
        if method=="monoforum_read":
            return await read_thread(client,entity,actor,req.thread_peer_id,check)
        if method=="monoforum_history":
            return await history_thread(client,entity,actor,req,check,
                lambda m:serialize_message(m,self.account.network,actor,peer_id(entity),peer_kind="monoforum"),
                ordinary_limit=ordinary_limit)
        raise TelyxError("unknown_monoforum_action")

    async def prepare_chat_management(self,method,req,authorize,*,progress):
        client,entity,actor,check=await self.participant_context(req.target)
        async def invoke():
            if method in CHAT_PROFILE_MUTATIONS:
                return await change_chat_profile(client,entity,actor,req,method,check,authorize,progress)
            if method.startswith("chat_photo_"):
                return await change_chat_photo(client,entity,actor,req,method,check,authorize,progress)
            if method in ("chat_username_toggle","chat_username_order"):
                return redact_json(await change_chat_username(client,entity,actor,req,
                    method.removeprefix("chat_username_"),check,authorize))
            if method=="chat_configure":
                return await change_chat(client,entity,actor,req,check,authorize)
            if method=="chat_reactions_set":
                return await change_reactions(client,entity,actor,req,check,authorize)
            if method=="chat_convert":
                return await convert_chat(client,entity,actor,req,check,authorize,progress)
            if method=="chat_discussion_set":
                return await change_discussion(client,entity,actor,req,check,authorize,progress)
            if method=="chat_direct_messages_set":
                return await change_direct_messages(client,entity,actor,req,check,authorize,progress)
            if method=="monoforum_reactions_read":
                return await read_thread_reactions(client,entity,actor,req,check,authorize)
            if method=="monoforum_read_history":
                return await read_thread_history(client,entity,actor,req,check,authorize)
            if method in ("monoforum_draft_set","monoforum_unread_set"):
                return await change_thread_state(client,entity,actor,req,method,check,authorize)
            if method=="community_create":
                return await create_community(client,entity,actor,req,check,authorize,progress)
            if method.startswith("community_"):
                return await change_community(client,entity,actor,req,method,check,authorize,progress)
            raise TelyxError("unknown_chat_action")
        return invoke

    async def prepare_participant(self, method, req, check_authority, *, progress):
        client, entity, actor, check = await self.participant_context(req.target)
        peer = describe_peer(entity, actor_id=actor)
        if peer.kind not in ("basic_group","supergroup","broadcast","gigagroup") and not (
                peer.kind=="community" and method=="participant_admin_set"):
            raise TelyxError("membership_semantics_unqualified")
        if method=="participant_admin_set" and peer.namespace=="chat" and (req.rights is not None or req.rank is not None):
            raise TelyxError("basic_group_admin_rights_unavailable")
        if method=="participant_restrictions_set" and peer.namespace=="chat":
            raise TelyxError("participant_restrictions_unavailable")
        if method=="participant_invite" and peer.namespace!="chat" and req.history_limit:
            raise TelyxError("channel_invite_history_limit_unavailable")
        subject = await subject_reference(client, req.participant_id, actor)
        check()
        check_authority()
        async def invoke():
            if method=="participant_request_decide":
                return await decide_request(client,entity,actor,req,subject,check,check_authority)
            if method=="participant_admin_set":
                return await change_admin(client,entity,actor,req.participant_id,subject,req,
                                          check,check_authority,progress=progress)
            return await change_participant(client,entity,actor,req,subject,method,check,check_authority,progress)
        return invoke

    async def account_context(self):
        await self.connect()
        client, actor = self.client, self.user_id
        def check_context():
            if self.client is not client or self.user_id != actor:
                raise TelyxError("account_identity_changed")
        return client, actor, check_context

    async def folder_list(self):
        client,actor,check=await self.account_context()
        return await list_folders(client,actor,check)

    async def folder_shared_read(self,method,req,authorize):
        client,actor,check=await self.account_context()
        return await read_shared_folder(client,actor,req,method,check,authorize)

    async def blocklist_read(self,method,req):
        client,actor,check=await self.account_context()
        if method=="block_list":
            return await blocked_snapshot(client,actor,req.kind,check,offset=req.offset,limit=req.limit)
        return await read_block(client,actor,req,check)

    async def community_list(self):
        client,actor,check=await self.account_context()
        return await list_communities(client,actor,check)

    def current_authorization_key(self,client):
        # Telegram associates authorization with auth_key_id. Consume only
        # the SDK's non-secret key identifier, never the key bytes. Combine
        # it with the owned physical file; expose only a scoped opaque ref.
        info=private_stat(self.account.session)
        key_id=getattr(getattr(client.session,"auth_key",None),"key_id",None)
        if type(key_id) is not int:
            raise TelyxError("authorization_current_session_unconfirmed")
        return digest(["current_native_session",str(self.account.session),
                       info.st_dev,info.st_ino,key_id])

    async def prepare_session_logout(self,req,guard,progress):
        client,actor,check=await self.account_context()
        return await prepare_current_logout(client,actor,req,check,guard,progress,
            current_key=lambda:self.current_authorization_key(client),
            invalidate=lambda:self.invalidate("user"),retire=self.close)

    async def account_setting(self,method,req):
        client,actor,check=await self.account_context()
        if method in SAVED_READS:
            return await read_saved(client,actor,req,method,check,
                lambda m:serialize_message(m,self.account.network,actor,actor,peer_kind='self'))
        return await read_account_setting(client,actor,req,method,check,
            current_key=lambda:self.current_authorization_key(client))

    async def account_profile(self):
        client, actor, check = await self.account_context()
        return redact_json(await read_profile(client, actor, check))

    async def contacts_list(self):
        client, actor, check = await self.account_context()
        return await read_contacts(client, actor, check)

    async def inspect_invite(self, invite_hash):
        client, actor, check = await self.account_context()
        result = await read_invite(client, invite_hash, actor)
        check()
        return result

    async def prepare_phonebook(self, method, req, authorize, *, session_key, **options):
        client, actor, check = await self.account_context()

        def current_key():
            # Bind recovery to the verified native authorization and the
            # restored session anchor, not to a transient path or inode.
            key_id = getattr(getattr(client.session, "auth_key", None), "key_id", None)
            if type(key_id) is not int:
                raise TelyxError("authorization_current_session_unconfirmed")
            return digest(["private_phonebook_authorization", session_key(), actor, key_id])

        return await prepare_phonebook(client, method, req, check, authorize,
            current_key=current_key, **options)

    async def prepare_account(self, method, req, check_authority, *, progress=None):
        client, actor, check = await self.account_context()
        if method in SETTINGS_MUTATIONS:
            ids=setting_peer_ids(method,req)
            for mid in ids:
                check_authority(mid)
            async def invoke():
                return await change_account_setting(client,actor,req,method,check,check_authority,progress,
                    current_key=lambda:self.current_authorization_key(client))
            return invoke,{"action":method,"affected_peer_ids":ids,
                           "field":getattr(req,"field",None),"key":getattr(req,"key",None),
                           "parameters_sha256":hashlib.sha256(encode(req.model_dump(exclude={"operation_id"})).encode()).hexdigest()}
        if method in SHARED_MUTATIONS:
            ids=list(getattr(req,"peer_ids",None) or [])
            for mid in ids:
                check_authority(mid)
            async def invoke():
                return await change_shared_folder(client,actor,req,method,check,check_authority,progress)
            intent={"action":method,"folder_id":getattr(req,"folder_id",None),"affected_peer_ids":ids}
            if method=="folder_invite_join":
                intent["invite_ref"]=digest_slug(req.invite_slug)
            elif getattr(req,"invite_ref",None) is not None:
                intent["invite_ref"]=req.invite_ref
            return invoke,intent
        if method=="block_set":
            check_authority(req.marked_id)
            async def invoke():
                return await change_block(client,actor,req,check,check_authority)
            return invoke,{"action":method,"marked_id":req.marked_id,"kind":req.kind,"blocked":req.blocked}
        if method.startswith("folder_"):
            ids=sorted({mid for field in PEER_LISTS for mid in (getattr(req,field,None) or [])})
            for mid in ids:
                check_authority(mid)
            async def invoke():
                return await change_folder(client,actor,req,method,check,check_authority,progress)
            return invoke,{"action":method,"folder_id":getattr(req,"folder_id",None),
                           "affected_peer_ids":ids}
        if method == "chat_create":
            create = await prepare_creation(client,actor,req,check,check_authority)
            async def invoke():
                return await create(progress)
            return invoke, {"action":method,"kind":req.kind,
                            "title_sha256":hashlib.sha256(req.title.encode()).hexdigest(),
                            "initial_member_ids":req.initial_member_ids}
        if method == "account_profile_update":
            values = {name: getattr(req, name) for name in ("first_name","last_name","about")
                      if getattr(req, name) is not None}
            async def invoke():
                return await update_profile(client,actor,values,check,lambda:check_authority(None))
            return invoke, {"action":method, "fields":sorted(values)}
        if method in ("contact_add","contact_remove"):
            check_authority(req.marked_id)
            subject = await contact_reference(client,actor,req.marked_id,check)
            check_authority(req.marked_id)
            async def invoke():
                return await change_contact(client,actor,method,req,subject,check,
                                            lambda:check_authority(req.marked_id))
            return invoke, {"action":method,"marked_id":req.marked_id}
        if method == "invite_join":
            return await self.prepare_invite_join(req.invite_hash,check_authority)
        raise TelyxError("unknown_account_action")

    async def prepare_invite_join(self, invite_hash, authorize, *, expected_peer=None):
        client,actor,check=await self.account_context()
        before=await read_invite(client,invite_hash,actor)
        check()
        observed=before.peer.marked_id if before.peer else None
        if expected_peer is not None and observed is not None and observed!=expected_peer:
            raise TelyxError("invite_identity_changed")
        marked=expected_peer if expected_peer is not None else observed
        authorize(marked)
        if before.subscription_required:
            raise TelyxError("invite_subscription_required")

        async def invoke():
            check()
            fresh=await read_invite(client,invite_hash,actor)
            check()
            if before.peer is not None and (fresh.peer is None or
                    fresh.peer.marked_id!=before.peer.marked_id):
                raise TelyxError("invite_identity_changed")
            if fresh.subscription_required:
                raise TelyxError("invite_subscription_required")
            return await join_invite(client,invite_hash,actor,fresh,check,authorize,
                                     expected_peer=expected_peer)
        return invoke,{"action":"invite_join",
                       "invite_sha256":hashlib.sha256(invite_hash.encode()).hexdigest(),
                       "marked_id":marked}

    async def read_peer_history(self, marked_id, limit, before_id):
        client, actor, check = await self.account_context()
        entity = await client.get_entity(marked_id)
        check()
        if peer_id(entity) != marked_id:
            raise TelyxError("peer_identity_mismatch")
        result = await self._native_history(client, entity, actor, limit, before_id, check)
        check()
        return {"marked_id":marked_id, "messages":result}

    async def _native_history(self, client, entity, actor, limit, before_id, check):
        marked = peer_id(entity)
        kind = describe_peer(entity, actor_id=actor).kind
        return await ordinary_history(client, entity, limit, before_id, check,
            lambda m: m.chat_id == marked,
            lambda m: serialize_message(m, self.account.network, actor, marked, peer_kind=kind),
            "history_message_mismatch")

    async def history(self, target, limit, before_id):
        client, entity, actor, check = await self.participant_context(target)
        return await self._native_history(client, entity, actor, limit, before_id, check)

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

    async def download_media(self, target, message_id, include_content, *, artifact_stream=None, live_photo_component=None):
        client,bot,actor,check=await self.participant_context(target)
        message = await self.scoped_message(client, bot, message_id, "media_message_unavailable")
        await verify_transfer_allowed(client,bot,actor,message,check)
        result=await self._download_attachment(client,message,include_content,artifact_stream=artifact_stream,
                                               live_photo_component=live_photo_component)
        check()
        return result

    async def attachment_context(self,req,authorize):
        client,entity,actor,check=await self.participant_context(req.target)
        route=await message_route(client,entity,actor,req,check,authorize,for_read=True)
        route.authorize(authorize)
        return route,client,entity,check

    async def download_context_media(self,req,include_content,context,authorize,*,artifact_stream=None):
        route,client,entity,check=context
        message=await self.scoped_message(client,entity,req.message_id,"media_message_unavailable")
        check()
        if not route.belongs(message):
            raise TelyxError("media_message_context_mismatch")
        route.authorize(authorize)
        await verify_transfer_allowed(client,entity,self.user_id,message,check)
        route.authorize(authorize)
        result=await self._download_attachment(client,message,include_content,artifact_stream=artifact_stream,
                                               live_photo_component=req.live_photo_component)
        check()
        route.authorize(authorize)
        return {**result,**route.fields()}

    async def download_story_artifact(self,req,authorize,*,artifact_stream):
        client,entity,actor,check=await self.participant_context(req.target)
        peer,native=story_context(entity,actor)
        item,row=await exact_story(client,peer,native,req.story_id,check)
        require_story_available(item,row)
        ids=story_related_ids(row)
        for mid in ids:
            authorize(mid)
        authorize()
        check()
        if item.noforwards:
            raise TelyxError("provider_content_protected",basis="native_story_flag")
        if peer.namespace=="channel":
            current=await client.get_entity(peer.marked_id)
            check()
            actual=describe_peer(current,actor_id=actor)
            if actual.marked_id!=peer.marked_id or actual.kind!=peer.kind or actual.representation!="full":
                raise TelyxError("content_protection_identity_unconfirmed")
            if current.noforwards:
                raise TelyxError("provider_content_protected",basis="native_chat_flag")
        result=await self._download_attachment(client,item,False,artifact_stream=artifact_stream,
                                               download_source=item.media)
        check()
        for mid in ids:
            authorize(mid)
        authorize()
        result.pop("message_id")
        return {**result,"story_id":req.story_id,"marked_id":peer.marked_id,
                "affected_peer_ids":sorted(ids),"basis":"native_story_attachment"}

    async def _download_attachment(self,client,message,include_content,*,artifact_stream=None,live_photo_component=None,
                                   download_source=None):
        if message.noforwards:
            raise TelyxError("provider_content_protected",basis="native_message_flag")
        media = message.media
        document = isinstance(media, types.MessageMediaDocument) and isinstance(media.document, types.Document)
        photo = isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo)
        live = isinstance(media, types.MessageMediaPhoto) and bool(media.live_photo)
        if live_photo_component is not None and not live:
            raise TelyxError("live_photo_required")
        component = (live_photo_component or "photo") if live else None
        download_source = message if download_source is None else download_source
        if component == "video":
            if not isinstance(media.video, types.Document):
                raise TelyxError("live_photo_video_unavailable")
            # Use the exact motion document from the scoped native message,
            # not a user-provided file reference or the static photo bytes.
            download_source = media.video
            document, photo = True, False
        if not (document or photo):
            raise TelyxError("downloadable_media_required")
        # Let the native client resolve file references/DCs and fetch the actual
        # attachment. Never accept a caller path, file reference or URL.
        options = {}
        if document:
            expected_size = (media.video if component == "video" else media.document).size
        else:
            options["thumb"], expected_size = photo_download_variant(media.photo)
        sink = bytes if include_content else MediaDigest(artifact_stream)
        content = await client.download_media(download_source, file=sink, **options)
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
        result = {"message_id": message.id, "media": media_summary(media),
                  "content_size": size, "content_sha256": sha256}
        if component is not None:
            result["live_photo_component"] = component
        if photo:
            result["photo_variant"] = options["thumb"]
        if include_content:
            result["content_base64"] = base64.b64encode(content).decode("ascii")
        return result

    async def prepare_context_forward(self,req,authorize,*,progress):
        client,destination=await self.resolve(req.target)
        return await self.prepare_forward(client,destination,req,authorize=authorize,progress=progress)

    async def prepare_forward(self, client, destination, req, *, authorize=None, progress=None):
        actor, destination_id = self.user_id, peer_id(destination)
        source_client, source = await self.resolve(req.source_target)
        source_id = peer_id(source)

        def verify_context():
            if (source_client is not client or self.client is not client or self.user_id != actor
                    or self.targets.get(req.target) is not destination
                    or self.targets.get(req.source_target) is not source):
                raise TelyxError("forward_context_changed")

        verify_context()
        source_route=destination_route=None
        context_fields={}
        if authorize is not None:
            source_route=await message_route(client,source,actor,SimpleNamespace(
                topic_id=req.source_topic_id,thread_peer_id=req.source_thread_peer_id),verify_context,authorize,for_forward=True)
            destination_route=await message_route(client,destination,actor,req,verify_context,authorize,for_forward=True)
            context_fields=destination_route.fields()
            if source_route.thread_peer_id is not None:
                context_fields["source_thread_peer_id"]=source_route.thread_peer_id
        for entity,topic_id in ((source,req.source_topic_id),(destination,req.topic_id)):
            if topic_id is not None:
                topic=await read_topic(client,entity,actor,topic_id,verify_context)
                if topic["state"]!="active":
                    raise TelyxError("forum_topic_deleted")
        originals = await client.get_messages(source, ids=req.message_ids)
        if not isinstance(originals, (list, tuple)) or len(originals) != len(req.message_ids):
            raise TelyxError("forward_source_unavailable")
        for mid, original in zip(req.message_ids, originals):
            if (not isinstance(original, types.Message) or original.id != mid
                    or original.chat_id != source_id):
                raise TelyxError("forward_source_mismatch")
            if req.source_topic_id is not None and message_topic(original,source_id)!=req.source_topic_id:
                raise TelyxError("forward_source_topic_mismatch")
            if source_route is not None and not source_route.belongs(original):
                raise TelyxError("forward_source_context_mismatch")
            if original.noforwards:
                raise TelyxError("provider_content_protected")
        if getattr(source, "noforwards", False):
            raise TelyxError("provider_content_protected")
        from_peer = await client.get_input_entity(source)
        to_peer = await client.get_input_entity(destination)

        def matches_reference(reference, marked):
            return (marked == actor if isinstance(reference, types.InputPeerSelf)
                    else peer_id(reference) == marked)

        if not matches_reference(from_peer, source_id) or not matches_reference(to_peer, destination_id):
            raise TelyxError("forward_reference_mismatch")
        # Stable native request identities derived from the same durable
        # intent. The journal prevents blind replay after uncertain effects.
        random_ids = [int.from_bytes(hashlib.sha256(encode([
            self.account.network, actor, source_id, destination_id,
            req.operation_id, mid]).encode()).digest()[:8], "big", signed=True) or 1
            for mid in req.message_ids]
        if len(set(random_ids)) != len(random_ids):
            raise TelyxError("forward_random_identity_conflict")
        verify_context()

        async def invoke():
            verify_context()
            options={}
            if destination_route is not None:
                source_route.authorize(authorize)
                destination_route.authorize(authorize)
                options={"send_as":destination_route.send_as}
                if destination_route.thread_peer_id is not None:
                    options["reply_to"]=destination_route.reply
                progress({"stage":"forward_context_prepared",**context_fields})
            response = await client(functions.messages.ForwardMessagesRequest(
                from_peer=from_peer, id=req.message_ids, to_peer=to_peer,
                random_id=random_ids, drop_author=req.mode == "copy",
                top_msg_id=req.topic_id if req.topic_id not in (None,1) else None,**options))
            if not isinstance(response, (types.Updates, types.UpdatesCombined)):
                raise TelyxError("forward_acknowledgement_incomplete")
            acknowledged = {}
            for update in response.updates:
                if isinstance(update, types.UpdateMessageID) and update.random_id in random_ids:
                    if update.random_id in acknowledged or type(update.id) is not int or update.id <= 0:
                        raise TelyxError("forward_acknowledgement_conflict")
                    acknowledged[update.random_id] = update.id
            pairs = [{"source_message_id": mid, "destination_message_id": acknowledged[rid]}
                     for mid, rid in zip(req.message_ids, random_ids) if rid in acknowledged]
            if len(pairs) != len(req.message_ids) or len(set(acknowledged.values())) != len(pairs):
                raise TelyxError("forward_acknowledgement_incomplete", acknowledged_pairs=pairs)
            try:
                verify_context()
                delivered = await client.get_messages(destination, ids=[p["destination_message_id"] for p in pairs])
                verify_context()
            except Exception as exc:
                # A post-effect read failure cannot prove provider rejection.
                raise TelyxError("forward_readback_unavailable", acknowledged_pairs=pairs,
                                 error_type=type(exc).__name__) from None
            if not isinstance(delivered, (list, tuple)) or len(delivered) != len(pairs):
                raise TelyxError("forward_readback_incomplete", acknowledged_pairs=pairs)
            projected = []
            source_groups = {}
            destination_groups = {}
            for pair, original, message in zip(pairs, originals, delivered):
                # Telegram marks forwarded Saved Messages as out=False.
                # The random-ID acknowledgement and exact saved origin
                # prove this effect without relaxing ordinary send checks.
                saved_forward = False
                if (isinstance(message, types.Message) and req.mode == "forward"
                        and destination_id == actor and source_id != actor):
                    header = message.fwd_from
                    saved_forward = (
                        isinstance(header, types.MessageFwdHeader)
                        and header.saved_from_peer is not None
                        and peer_id(header.saved_from_peer) == source_id
                        and header.saved_from_msg_id == pair["source_message_id"]
                        and getattr(message, "saved_peer_id", None) is not None
                        and peer_id(message.saved_peer_id) == source_id
                        and (destination_route is None or destination_route.belongs(message))
                    )
                if (not isinstance(message, types.Message)
                        or message.id != pair["destination_message_id"]
                        or message.chat_id != destination_id
                        or not (saved_forward or (destination_route.outgoing(message) if destination_route is not None
                                else sent_by_actor(message,actor,destination_id)))):
                    raise TelyxError("forward_readback_mismatch", acknowledged_pairs=pairs)
                if req.topic_id is not None and message_topic(message,destination_id)!=req.topic_id:
                    raise TelyxError("forward_destination_topic_mismatch",acknowledged_pairs=pairs)
                # The actual native payload is returned separately from the
                # acknowledgement; never invent a forward header for a copy.
                header = forward_metadata(message.fwd_from)
                if req.mode == "copy" and header is not None:
                    raise TelyxError("copy_header_unexpected", acknowledged_pairs=pairs)
                content_matches = (
                    (message.raw_text or "") == (original.raw_text or "") and
                    projected_entities(message.entities, message.raw_text or "") ==
                    projected_entities(original.entities, original.raw_text or "") and
                    _media_metadata(message.media) == _media_metadata(original.media))
                # Native transforms can be provider-specific. Report the
                # observed difference, not fabricated fidelity.
                result = serialize_message(message, self.account.network, actor, destination_id,
                                           peer_kind=describe_peer(destination, actor_id=actor).kind)
                if req.topic_id is not None:
                    result["topic_id"]=req.topic_id
                original_group = getattr(original, "grouped_id", None)
                destination_group = getattr(message, "grouped_id", None)
                if original_group is not None:
                    source_groups.setdefault(original_group, []).append(pair["source_message_id"])
                if destination_group is not None:
                    destination_groups.setdefault(destination_group, []).append(pair["source_message_id"])
                projected.append({**result, **pair, "content_matches": content_matches,
                                  "source_grouped_id": original_group,
                                  "forward_header": "observed" if header is not None else "absent"})
            # Group IDs are newly assigned by the provider; compare the
            # partition of source message IDs, not numeric group IDs.
            group_matches = (sorted(sorted(group) for group in source_groups.values()) ==
                             sorted(sorted(group) for group in destination_groups.values()))
            if destination_route is not None:
                source_route.authorize(authorize)
                destination_route.authorize(authorize)
            return {"mode": req.mode, "source_peer_id": source_id,
                    "destination_peer_id": destination_id, "messages": projected,**context_fields,
                    "acknowledgement": "native_random_id", "readback": "verified",
                    "content_match_basis": "text_entities_media_metadata_not_media_bytes",
                    "grouping_matches": group_matches}
        return invoke

    async def payload_button(self,client,bot,req):
        chat_id=peer_id(bot)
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
        button_kind = (types.ButtonTypeRequestPhone if req.payload.kind == "contact"
                else types.ButtonTypeRequestGeoLocation)
        if not isinstance(source.reply_markup, types.ReplyKeyboardMarkup) or not isinstance(button.type, button_kind):
            raise TelyxError("native_payload_button_mismatch")
        return source

    async def prepare(self, action, req, *, authorize=lambda: None):
        client, bot = await self.resolve(req.target)
        chat_id = peer_id(bot)
        kind = describe_peer(bot, actor_id=self.user_id).kind
        if action in ("membership_join", "membership_leave"):
            actor = self.user_id
            request = membership_request(bot, actor, action)
            def check_context():
                if self.client is not client or self.user_id != actor or self.targets.get(req.target) is not bot:
                    raise TelyxError("membership_context_changed")
            async def invoke():
                return await change_membership(client, bot, actor, action, request, check_context, authorize=authorize)
            return invoke
        if action == "forward_messages":
            return await self.prepare_forward(client, bot, req)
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
                return serialize_message(message, self.account.network, self.user_id, chat_id, peer_kind=kind)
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
                if remaining is not None and not (isinstance(remaining,types.MessageEmpty) and remaining.id==req.message_id):
                    raise TelyxError("unconfirmed_delete_result",provider_acknowledged=True,
                        pts_count=affected[0].pts_count,message_id=req.message_id,
                        readback_state="present" if isinstance(remaining,types.Message) else "unverified")
                return {"message_id": req.message_id, "revoke": req.revoke, "absence_confirmed": True}
            return invoke
        if action == "send_payload":
            options = {"parse_mode": None}
            if req.reply_to is not None:
                await self.scoped_message(client, bot, req.reply_to, "reply_message_mismatch")
                options["reply_to"] = req.reply_to
            if req.button is not None:
                await self.payload_button(client,bot,req)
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
                result = serialize_message(message, self.account.network, self.user_id, chat_id, peer_kind=kind)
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
                options.update(native_audio_attributes(req,req))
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
                    authorize()
                    if action == "send_media":
                        message = await client.send_file(bot, streams[0], **options)
                        verified_media_message(message, req, req, self.user_id, chat_id,
                                               "unconfirmed_media_send_result")
                        return serialize_message(message, self.account.network, self.user_id, chat_id, peer_kind=kind)
                    messages = await client.send_file(bot, streams, **options)
                if not isinstance(messages, (list, tuple)) or len(messages) != len(items):
                    raise TelyxError("unconfirmed_album_result")
                for message, item in zip(messages, items):
                    verified_media_message(message, item, req, self.user_id, chat_id, "unconfirmed_album_result")
                return {"messages": [serialize_message(message, self.account.network, self.user_id, chat_id, peer_kind=kind)
                                     for message in messages],
                        "groups": media_groups(messages)}
            return invoke
        if action != "click":
            raise TelyxError("unknown_message_action")
        invoke,_=await self.prepare_click(client,bot,req)
        return invoke

    async def prepare_context_click(self,req,authorize,*,progress):
        route,client,entity,check=await self.attachment_context(req,authorize)
        return await self.prepare_click(client,entity,req,route=route,check=check,
                                        authorize=authorize,progress=progress)

    async def prepare_click(self,client,bot,req,*,route=None,check=lambda:None,authorize=lambda mid=None:None,progress=lambda value:None):
        chat_id=peer_id(bot)
        kind=describe_peer(bot,actor_id=self.user_id).kind
        fields=route.fields() if route is not None else {}
        async def selected():
            message=await self.scoped_message(client,bot,req.message_id,"callback_message_mismatch")
            check()
            if route is not None and not route.belongs(message):
                raise TelyxError("callback_message_context_mismatch")
            if message.out:
                via=getattr(message,"via_bot_id",None)
                # A user-authored inline result can carry a legitimate bot
                # callback. Ordinary outgoing messages are not reply prompts.
                if (type(via) is not int or via<=0 or req.callback_key is None
                        or not isinstance(message.reply_markup,types.ReplyInlineMarkup)):
                    raise TelyxError("callback_message_mismatch")
                authorize(via)
            elif chat_id>0 and message.sender_id!=chat_id:
                raise TelyxError("callback_message_mismatch")
            if route is not None:
                route.authorize(authorize)
            return message
        message=await selected()
        if message.out:
            fields["via_bot_id"]=message.via_bot_id
        outgoing=bool(message.out)
        rows = button_rows(message)
        if req.row >= len(rows) or req.column >= len(rows[req.row]):
            raise TelyxError("button_not_found")
        button = rows[req.row][req.column]
        original_button=bytes(button)
        original_markup=type(message.reply_markup)
        async def recheck():
            fresh=await selected()
            current=button_rows(fresh)
            if req.row>=len(current) or req.column>=len(current[req.row]):
                raise TelyxError("button_not_found")
            actual=current[req.row][req.column]
            # Bind to the same native button type and exact current data;
            # a stale observation must not invoke a changed button.
            if (bytes(actual)!=original_button or type(fresh.reply_markup) is not original_markup
                    or bool(fresh.out)!=outgoing
                    or (outgoing and fresh.via_bot_id!=fields["via_bot_id"])):
                raise TelyxError("button_identity_changed")
            if route is not None:
                progress({"stage":"button_context_prepared","message_id":message.id,**fields})
        if req.button_key is not None:
            expected = button_key(self.account.network, self.user_id, chat_id,
                                  message.id, req.row, req.column, button)
            if expected != req.button_key:
                raise TelyxError("button_identity_changed")
            if not (isinstance(message.reply_markup, types.ReplyKeyboardMarkup)
                    and isinstance(button.type, types.ButtonTypeDefault)):
                raise TelyxError("button_action_not_supported", button_kind=type(button.type).__name__)
            async def invoke_reply_button():
                await recheck()
                if route is not None:
                    # A reply-keyboard text action sends a new message into
                    # the exact observed conversation, not the general chat.
                    send=SimpleNamespace(**fields,text=button.text,entities=None,reply_to=None)
                    result=await send_topic_message(client,bot,route.actor,send,check,authorize,progress,
                        lambda m:serialize_message(m,self.account.network,route.actor,chat_id,peer_kind=kind))
                    return {**result,"button_action":"reply_text","button_message_id":message.id}
                sent = await client.send_message(bot, button.text, parse_mode=None)
                if (not isinstance(sent, types.Message) or sent.chat_id != chat_id
                        or sent.id <= 0 or not sent_by_actor(sent,self.user_id,chat_id)
                        or sent.raw_text != button.text):
                    raise TelyxError("unconfirmed_reply_button_result")
                return {**serialize_message(sent, self.account.network, self.user_id, chat_id, peer_kind=kind),
                        "button_action": "reply_text", "button_message_id": message.id}
            return invoke_reply_button,fields
        if not isinstance(button.type, types.InlineButtonTypeCallback):
            raise TelyxError("callback_button_required")
        expected_key = callback_key(self.account.network, self.user_id, chat_id,
                                    message.id, req.row, req.column, button)
        if expected_key != req.callback_key:
            raise TelyxError("button_identity_changed")
        peer = route.input_peer if route is not None else await client.get_input_entity(bot)
        async def invoke():
            await recheck()
            # Unlike MessageButton.click(), the raw native request does not swallow
            # BotResponseTimeoutError. Retain an unknown outcome if not confirmed.
            result = await client(functions.messages.GetBotCallbackAnswerRequest(
                peer=peer, msg_id=message.id, data=button.type.data))
            if not isinstance(result, types.messages.BotCallbackAnswer):
                raise TelyxError("unconfirmed_callback_result")
            check()
            if route is not None:
                route.authorize(authorize)
            if outgoing:
                authorize(fields["via_bot_id"])
            return {"message_id": message.id, "callback_acknowledged": True,
                    "alert": bool(result.alert), "message": redact(result.message),**fields}
        return invoke,fields

    async def close(self):
        async with self._lock:
            if self.client is not None:
                self._retire(self.client)
            await self._finish_retirement()
