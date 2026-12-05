# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Provider-authorized recent actions; historical evidence, not live messages."""
from dataclasses import asdict

from telethon import functions, types

from .bot_api import redact_json
from .config import TelyxError
from .message_content import projected_entities, redact_projected_links, reply_context
from .native_account import contact_reference
from .native_chats import chat_context, reaction_policy
from .native_file_content import media_metadata
from .native_invites import invite_projection
from .native_membership import _channel_state
from .native_participants import participant_id, rights_projection
from .native_profile import color_projection
from .native_topics import project_topic
from .peers import peer_id, forward_metadata

# Telethon's native admin-log transport window; not a total selection cap.
_PAGE_SIZE = 100


def _stamp(value):
    return value.isoformat() if value is not None else None


def _positive(value):
    if type(value) is not int or value <= 0:
        raise TelyxError("admin_log_identity_unconfirmed")
    return value


def _user(related, value):
    related.add(_positive(value))
    return value


def _peer(related, value):
    mid = peer_id(value)
    related.add(mid)
    return mid


def _mentions(related, entities):
    for item in entities or []:
        if isinstance(item, types.MessageEntityMentionName):
            _user(related, item.user_id)
        elif isinstance(item, types.InputMessageEntityMentionName):
            _peer(related, item.user_id)


def _origin(origin, related):
    value = forward_metadata(origin)
    if value is not None:
        related.update(value[field] for field in ("from_id", "saved_from_peer", "saved_from_id")
                       if field in value)
    return value


def _message(message, chat_id, related):
    if not isinstance(message, (types.Message, types.MessageService, types.MessageEmpty)):
        raise TelyxError("admin_log_message_identity_mismatch")
    if isinstance(message, types.MessageEmpty):
        if message.peer_id is not None and peer_id(message.peer_id) != chat_id:
            raise TelyxError("admin_log_message_identity_mismatch")
        # A non-existent message may carry no usable ID. Never certify
        # a zero sentinel as the identity of an actual message.
        return {"message_id": None if message.id == 0 else _positive(message.id),
                "snapshot_available": False}
    mid = _positive(message.id)
    if peer_id(message.peer_id) != chat_id:
        raise TelyxError("admin_log_message_identity_mismatch")
    result = {"message_id": mid, "snapshot_available": True,
              "native_type": type(message).__name__, "date": _stamp(message.date),
              "edit_date": _stamp(message.edit_date), "protected_content": bool(message.noforwards),
              "outgoing": bool(message.out)}
    for field in ("pinned", "post"):
        value = getattr(message, field, None)
        if value is not None:
            result[field] = bool(value)
    if message.from_id is not None:
        result["sender_id"] = _peer(related, message.from_id)
    for field in ("via_bot_id", "via_business_bot_id"):
        value = getattr(message, field, None)
        if value is not None:
            result[field] = _user(related, value)
    for field in ("saved_peer_id", "guestchat_via_from"):
        value = getattr(message, field, None)
        if value is not None:
            result[field] = _peer(related, value)
    if isinstance(message, types.MessageService):
        # Historical service message metadata only; never dump raw action data.
        result["service_action"] = type(message.action).__name__
        return result
    result["text"] = message.message or ""
    _mentions(related, message.entities)
    entities = projected_entities(message.entities, result["text"])
    if entities:
        result.update(entities=entities, entity_offsets="telegram_utf16")
    header = message.reply_to
    if isinstance(header, types.MessageReplyHeader):
        reply = reply_context(message, chat_id)
        reply["message_id"] = header.reply_to_msg_id
        if header.reply_to_peer_id is not None:
            reply["marked_id"] = _peer(related, header.reply_to_peer_id)
        _mentions(related, header.quote_entities)
        origin = _origin(header.reply_from, related)
        if origin is not None:
            reply["forward"] = origin
        result["reply_context"] = reply
    elif isinstance(header, types.MessageReplyStoryHeader):
        result["reply_story"] = {"marked_id": _peer(related, header.peer),
                                 "story_id": header.story_id}
    origin = _origin(message.fwd_from, related)
    if origin is not None:
        result["forward"] = origin
    media = media_metadata(message.media)
    if media is not None:
        result["media"] = media
    if isinstance(message.media, types.MessageMediaPoll):
        from .native_interactions import poll_state
        poll = poll_state(message)
        if poll is not None:
            _mentions(related, message.media.poll.question.entities)
            for answer in message.media.poll.answers:
                _mentions(related, answer.text.entities)
            result["poll"] = poll
    if message.reply_markup is not None:
        result["keyboard_present"] = True
    # No callback keys, download references, or other live handles from a
    # historical/deleted snapshot. Provider content is not fetched again.
    return result


def _participant(value, related):
    mid = participant_id(value)
    if mid is None:
        return {"native_type": type(value).__name__, "snapshot_available": False}
    related.add(mid)
    state, member, basis = _channel_state(value, mid)
    result = {"participant_id": mid, "state": state, "is_member": member, "basis": basis,
              "rank": getattr(value, "rank", None), "date": _stamp(getattr(value, "date", None)),
              "admin_rights": rights_projection(getattr(value, "admin_rights", None), types.ChatAdminRights),
              "banned_rights": rights_projection(getattr(value, "banned_rights", None), types.ChatBannedRights)}
    for field in ("inviter_id", "promoted_by", "kicked_by"):
        mid = getattr(value, field, None)
        if mid is not None:
            result[field] = _user(related, mid)
    if getattr(value, "subscription_until_date", None) is not None:
        result["subscription_until_date"] = _stamp(value.subscription_until_date)
    return result


def _invite(value, related):
    if isinstance(value, types.ChatInvitePublicJoinRequests):
        return {"kind": "public_join_requests"}
    result = invite_projection(value)
    _user(related, result["admin_id"])
    return result


def _topic(value, peer, related):
    if value is None:
        return None
    result = project_topic(value, peer)
    if isinstance(value, types.ForumTopic):
        result["creator_id"] = _peer(related, value.from_id)
    return result


def _reference(value):
    """Identity/appearance metadata, never raw access hashes or TL dumps."""
    result = {"native_type": type(value).__name__}
    if isinstance(value, (types.Photo, types.PhotoEmpty, types.WallPaper,
                          types.WallPaperNoFile, types.InputStickerSetID, types.InputGroupCall)):
        result["id"] = value.id
    elif isinstance(value, types.InputStickerSetShortName):
        result["short_name"] = value.short_name
    elif isinstance(value, (types.EmojiStatus, types.EmojiStatusCollectible)):
        result["document_id"] = value.document_id
        result["until"] = _stamp(value.until)
        if isinstance(value, types.EmojiStatusCollectible):
            result["collectible_id"] = value.collectible_id
    elif isinstance(value, types.ChannelLocation):
        # Native chat location is selected chat metadata, not a user's
        # private live location. Keep coordinates only when supplied.
        result["address"] = value.address
        if isinstance(value.geo_point, types.GeoPoint):
            result.update(latitude=value.geo_point.lat, longitude=value.geo_point.long)
    elif not isinstance(value, (types.ChannelLocationEmpty, types.InputStickerSetEmpty, types.EmojiStatusEmpty)):
        result["snapshot_available"] = False
    return result


def action_details(action, peer, related):
    name = type(action).__name__.removeprefix("ChannelAdminLogEventAction")
    pair = lambda before, after: {"before": before, "after": after}
    if name in {"ChangeTitle", "ChangeAbout", "ChangeUsername", "ChangeUsernames",
                "ChangeHistoryTTL", "ToggleSlowMode"}:
        return pair(action.prev_value, action.new_value)
    if name in {"ToggleInvites", "ToggleSignatures", "ToggleSignatureProfiles", "TogglePreHistoryHidden",
                "ToggleAntiSpam", "ToggleForum", "ToggleNoForwards", "ToggleAutotranslation"}:
        return {"after": action.new_value}
    if name == "ToggleGroupCallSetting":
        return {"join_muted": action.join_muted}
    if name in {"ParticipantJoin", "ParticipantLeave"}:
        return {}
    if name == "ChangeLinkedChat":
        def linked(value):
            return _peer(related, types.PeerChannel(value)) if value else None
        return pair(linked(action.prev_value), linked(action.new_value))
    if name == "ChangeAvailableReactions":
        return pair(reaction_policy(action.prev_value), reaction_policy(action.new_value))
    if name in {"ChangePeerColor", "ChangeProfilePeerColor"}:
        return pair(color_projection(action.prev_value), color_projection(action.new_value))
    if name in {"ChangeLocation", "ChangeWallpaper", "ChangeEmojiStatus"}:
        return pair(_reference(action.prev_value), _reference(action.new_value))
    if name == "ChangePhoto":
        return pair(_reference(action.prev_photo), _reference(action.new_photo))
    if name in {"ChangeStickerSet", "ChangeEmojiStickerSet"}:
        return pair(_reference(action.prev_stickerset), _reference(action.new_stickerset))
    if name == "DefaultBannedRights":
        return pair(rights_projection(action.prev_banned_rights, types.ChatBannedRights),
                    rights_projection(action.new_banned_rights, types.ChatBannedRights))
    if name == "EditMessage":
        before = _message(action.prev_message, peer.marked_id, related)
        after = _message(action.new_message, peer.marked_id, related)
        if (before["message_id"] is not None and after["message_id"] is not None
                and before["message_id"] != after["message_id"]):
            raise TelyxError("admin_log_message_identity_mismatch")
        return pair(before, after)
    if name in {"DeleteMessage", "SendMessage", "UpdatePinned", "StopPoll"}:
        return {"message": _message(action.message, peer.marked_id, related)}
    if name == "ParticipantInvite":
        return {"participant": _participant(action.participant, related)}
    if name in {"ParticipantToggleAdmin", "ParticipantToggleBan", "ParticipantSubExtend"}:
        before = _participant(action.prev_participant, related)
        after = _participant(action.new_participant, related)
        if before.get("participant_id") != after.get("participant_id"):
            raise TelyxError("admin_log_participant_identity_mismatch")
        return pair(before, after)
    if name == "ParticipantEditRank":
        return {"participant_id": _user(related, action.user_id),
                **pair(action.prev_rank, action.new_rank)}
    if name in {"ParticipantJoinByInvite", "ParticipantJoinByRequest",
                "ExportedInviteDelete", "ExportedInviteRevoke"}:
        result = {"invite": _invite(action.invite, related)}
        if name == "ParticipantJoinByRequest":
            result["approved_by"] = _user(related, action.approved_by)
        if name == "ParticipantJoinByInvite":
            result["via_chatlist"] = bool(action.via_chatlist)
        return result
    if name == "ExportedInviteEdit":
        return pair(_invite(action.prev_invite, related), _invite(action.new_invite, related))
    if name in {"CreateTopic", "DeleteTopic"}:
        return {"topic": _topic(action.topic, peer, related)}
    if name in {"EditTopic", "PinTopic"}:
        return pair(_topic(action.prev_topic, peer, related), _topic(action.new_topic, peer, related))
    if name in {"StartGroupCall", "DiscardGroupCall"}:
        return {"call": _reference(action.call)}
    if name in {"ParticipantMute", "ParticipantUnmute", "ParticipantVolume"}:
        value = action.participant
        return {"participant_id": _peer(related, value.peer), "muted": bool(value.muted),
                "left": bool(value.left), "volume": value.volume}
    # SDK additions remain observable by native kind without unsafe raw data.
    return None


def project_event(event, peer):
    if not isinstance(event, types.ChannelAdminLogEvent):
        raise TelyxError("admin_log_event_unconfirmed")
    related = set()
    actor = _user(related, event.user_id)
    details = action_details(event.action, peer, related)
    def partial(value):
        if isinstance(value, dict):
            return (value.get("snapshot_available") is False or value.get("kind") == "unrecognized"
                    or any(partial(child) for child in value.values()))
        if isinstance(value, list):
            return any(partial(child) for child in value)
        return False
    status = "unavailable" if details is None else "partial" if partial(details) else "projected"
    result = {"event_id": _positive(event.id), "date": _stamp(event.date),
              "actor_id": actor, "action": type(event.action).__name__,
              "detail_status": status,
              "details": details, "related_peer_ids": sorted(related)}
    return result


async def list_admin_log(client, entity, actor, req, check, authorize):
    from .models import normalize_invite
    peer, _, channel = chat_context(entity, actor)
    if channel is None:
        raise TelyxError("admin_log_channel_required")
    # Native permission is authoritative; avoid role/size heuristics.
    admins = []
    for mid in req.admin_ids or []:
        authorize(mid)
        admins.append(types.InputUserSelf() if mid == actor else
                      await contact_reference(client, actor, mid, check))
    check()
    authorize()
    selected = set(req.admin_ids or [])
    cursor = req.before_id or 0
    lower = req.after_id or 0
    remaining = req.limit
    rows, seen, private_invites = [], set(), set()
    complete = False
    event_filter = (types.ChannelAdminLogEventsFilter(**dict.fromkeys(req.filters, True))
                    if req.filters else None)
    while remaining:
        size = min(remaining, _PAGE_SIZE)
        response = await client(functions.channels.GetAdminLogRequest(
            channel, req.query or "", cursor, lower, size,
            events_filter=event_filter, admins=admins or None))
        check()
        authorize()
        for mid in selected:
            authorize(mid)
        if not isinstance(response, types.channels.AdminLogResults):
            raise TelyxError("admin_log_snapshot_unavailable")
        if len(response.events) > size:
            raise TelyxError("admin_log_page_unconfirmed", reason="native_window_exceeded",
                             requested_count=size, observed_count=len(response.events))
        page = []
        for event in response.events:
            if not isinstance(event, types.ChannelAdminLogEvent):
                raise TelyxError("admin_log_event_unconfirmed")
            event_id = _positive(event.id)
            # Distinguish a provider that ignores a requested event bound
            # from duplicate evidence or an inconsistent actor filter.
            # Never silently drop out-of-range rows or certify exhaustion.
            reason = ("duplicate_event" if event_id in seen else
                      "before_bound_not_honored" if cursor and event_id >= cursor else
                      "after_bound_not_honored" if event_id <= lower else
                      "admin_filter_not_honored" if selected and event.user_id not in selected else None)
            if reason is not None:
                raise TelyxError("admin_log_page_unconfirmed", reason=reason)
            seen.add(event_id)
            page.append(project_event(event, peer))
            # Existing invitation projection emits only digest references.
            # Protect the same private link if repeated in another field.
            for field in ("invite", "prev_invite", "new_invite"):
                invite = getattr(event.action, field, None)
                if isinstance(invite, types.ChatInviteExported):
                    private_invites.update((invite.link, normalize_invite(invite.link)))
        rows.extend(sorted(page, key=lambda row: row["event_id"], reverse=True))
        if page:
            cursor = min(row["event_id"] for row in page)
        remaining -= len(page)
        if len(page) < size:
            complete = True
            break
    # Grant filtering is applied by the Core, without changing the native
    # cursor. A fully hidden page must still be continuable.
    result = {"peer": asdict(peer), "events": rows,
              "selected_admin_ids": sorted(selected), "complete": complete,
              "next_before_id": None if complete else cursor, "basis": "native_admin_log"}
    projected = redact_json(redact_projected_links(result, known_secrets=private_invites,
        scan_text_urls=True, additional_text_fields=("before", "after", "rank", "address",
            "short_name", "from_name", "post_author", "saved_from_name", "psa_type")))
    # Formatting offsets remain provider offsets if text was redacted.
    def mark_offsets(original, safe):
        if isinstance(original, dict) and isinstance(safe, dict):
            if original.get("entities") and original.get("text") != safe.get("text"):
                safe["entity_offsets"] = "original_telegram_utf16_text_redacted"
            if original.get("question_entities") and original.get("question") != safe.get("question"):
                safe["question_entity_offsets"] = "original_telegram_utf16_text_redacted"
            if original.get("quote_entities") and original.get("quote_text") != safe.get("quote_text"):
                safe["quote_entity_offsets"] = "original_telegram_utf16_text_redacted"
            for key in original.keys() & safe.keys():
                mark_offsets(original[key], safe[key])
        elif isinstance(original, list) and isinstance(safe, list):
            for before, after in zip(original, safe):
                mark_offsets(before, after)
    mark_offsets(result, projected)
    return projected
