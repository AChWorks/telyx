# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Scoped native Stories: explicit observation, publication and read/view effects."""
from types import SimpleNamespace

from telethon import functions, types, utils

from .bot_api import redact_json
from .config import TelyxError
from .diagnostic import native_readback_error
from .message_content import native_entities, projected_entities, redact_projected_links, verify_content
from .native_account_settings import native_rules, project_privacy, rule_identity, rule_ids
from .native_file_content import media_fidelity, media_summary
from .native_interactions import update_vector
from .native_request import validate_native_request
from .peers import describe_peer, peer_id

STORY_SUBMISSION_STAGE = "native_story_submission_started"


def positive_id(value):
    if type(value) is not int or value <= 0:
        raise TelyxError("story_identity_unconfirmed")
    return value


def count(value):
    if type(value) is not int or value < 0:
        raise TelyxError("story_count_unconfirmed")
    return value


def context(entity, actor):
    peer = describe_peer(entity, actor_id=actor)
    if peer.representation != "full" or peer.kind not in ("self", "user", "broadcast", "supergroup", "gigagroup"):
        raise TelyxError("story_peer_unavailable", peer_kind=peer.kind)
    native = types.InputPeerSelf() if peer.kind == "self" else utils.get_input_peer(entity)
    return peer, native


def owner_required(peer):
    if peer.kind not in ("self", "broadcast", "supergroup", "gigagroup"):
        raise TelyxError("story_owner_required", peer_kind=peer.kind)


def projection(item, chats):
    identifier = positive_id(getattr(item, "id", None))
    if isinstance(item, types.StoryItemDeleted):
        return {"story_id": identifier, "state": "deleted"}
    if isinstance(item, types.StoryItemSkipped):
        return {"story_id": identifier, "state": "skipped",
                "date": item.date.isoformat() if item.date else None,
                "expire_date": item.expire_date.isoformat() if item.expire_date else None}
    if not isinstance(item, types.StoryItem):
        raise TelyxError("story_representation_unavailable")
    row = {"story_id": identifier, "state": "partial" if item.min else "available",
           "date": item.date.isoformat() if item.date else None,
           "expire_date": item.expire_date.isoformat() if item.expire_date else None,
           "caption": item.caption or "", "entities": projected_entities(item.entities, item.caption or ""),
           "media": media_summary(item.media),
           **{key: bool(getattr(item, key)) for key in
              ("pinned", "public", "close_friends", "contacts", "selected_contacts", "noforwards", "edited", "out")},
           "has_media_areas": bool(item.media_areas), "has_music": item.music is not None}
    if item.from_id is not None:
        row["sender_marked_id"] = peer_id(item.from_id)
    if item.privacy is not None:
        row["privacy"] = project_privacy(types.account.PrivacyRules(item.privacy, chats, []))
    if item.views is not None:
        row["views"] = views_projection(item.views)
    return row


def related_ids(row):
    ids = set(rule_ids(row.get("privacy", {}).get("rules", [])))
    if row.get("sender_marked_id") is not None:
        ids.add(row["sender_marked_id"])
    for entity in row.get("entities", []):
        if entity["kind"] == "MessageEntityMentionName" and entity.get("user_id") is not None:
            ids.add(entity["user_id"])
    return ids


def read_range_related_ids(rows, prior, maximum):
    # ReadStories advances a peer-wide pointer through maximum. Include
    # the selected story and all observed newly affected active stories,
    # but not unrelated older/already-read or later stories. Skipped and
    # minimal representations contribute only identities actually known.
    return {mid for row in rows
            if row["story_id"] == maximum or (prior or 0) < row["story_id"] <= maximum
            for mid in related_ids(row)}


def visible_rows(rows, authorize):
    visible = []
    affected = set()
    for row in rows:
        ids = related_ids(row)
        if row.get("marked_id") is not None:
            ids.add(row["marked_id"])
        try:
            for mid in ids:
                authorize(mid)
        except TelyxError as exc:
            if exc.details["kind"] != "authority_peer_denied":
                raise
        else:
            visible.append(row)
            affected.update(ids)
    authorize()
    return visible, sorted(affected)


def safe_result(value):
    return redact_json(redact_projected_links(value))


def story_rows(items, chats):
    rows = [projection(item, chats) for item in items]
    ids = [row["story_id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise TelyxError("story_inventory_identity_unconfirmed")
    return rows


def checked_peer_stories(response, marked):
    if not isinstance(response, types.stories.PeerStories) or not isinstance(response.stories, types.PeerStories):
        raise TelyxError("story_inventory_unavailable")
    if peer_id(response.stories.peer) != marked:
        raise TelyxError("story_owner_mismatch")
    pointer = response.stories.max_read_id
    if pointer is not None:
        count(pointer)
    return response.stories, pointer


async def active(client, peer, native, check):
    response = await client(functions.stories.GetPeerStoriesRequest(native))
    check()
    snapshot, pointer = checked_peer_stories(response, peer.marked_id)
    return story_rows(snapshot.stories, response.chats), pointer


async def exact(client, peer, native, identifier, check):
    response = await client(functions.stories.GetStoriesByIDRequest(native, [identifier]))
    check()
    if not isinstance(response, types.stories.Stories):
        raise TelyxError("story_snapshot_unavailable")
    if not response.stories:
        # Empty response is unavailable, not proof of global deletion.
        return None, {"story_id": identifier, "state": "unavailable"}
    if len(response.stories) != 1 or response.stories[0].id != identifier:
        raise TelyxError("story_identity_unconfirmed")
    item = response.stories[0]
    return item, projection(item, response.chats)


def require_available(item, row):
    if not isinstance(item, types.StoryItem) or row["state"] != "available":
        raise TelyxError("story_snapshot_incomplete", story_state=row["state"])


async def can_send(client, peer, native, check):
    owner_required(peer)
    response = await client(functions.stories.CanSendStoryRequest(native))
    check()
    if not isinstance(response, types.stories.CanSendStoryCount):
        raise TelyxError("story_eligibility_unconfirmed")
    remaining = count(response.count_remains)
    return {"eligible": remaining > 0, "remaining_active_slots": remaining}


def reaction_value(reaction):
    if isinstance(reaction, types.ReactionEmoji):
        return {"kind": "emoji", "emoji": reaction.emoticon}
    if isinstance(reaction, types.ReactionCustomEmoji):
        return {"kind": "custom_emoji", "document_id": str(reaction.document_id)}
    if isinstance(reaction, types.ReactionPaid):
        return {"kind": "paid"}
    return {"kind": "unrecognized", "native_type": type(reaction).__name__}


def views_projection(views):
    if not isinstance(views, types.StoryViews):
        raise TelyxError("story_views_unavailable")
    row = {"views_count": count(views.views_count), "has_viewers": bool(views.has_viewers)}
    for key in ("forwards_count", "reactions_count"):
        value = getattr(views, key)
        if value is not None:
            row[key] = count(value)
    if views.reactions is not None:
        row["reactions"] = []
        for reaction in views.reactions:
            if not isinstance(reaction, types.ReactionCount):
                raise TelyxError("story_reaction_count_unconfirmed")
            row["reactions"].append({**reaction_value(reaction.reaction), "count": count(reaction.count)})
    # Viewer identities use the explicit paginated interaction method, not
    # the aggregate snapshot (recent_viewers is not a full viewer list).
    return row


def interaction_row(item):
    if isinstance(item, types.StoryView):
        marked = peer_id(types.PeerUser(item.user_id))
        row = {"kind": "view", "marked_id": marked,
               "date": item.date.isoformat() if item.date else None}
        if item.reaction is not None:
            row["reaction"] = reaction_value(item.reaction)
        return row
    if isinstance(item, types.StoryReaction):
        return {"kind": "reaction", "marked_id": peer_id(item.peer_id),
                "date": item.date.isoformat() if item.date else None,
                "reaction": reaction_value(item.reaction)}
    if isinstance(item, (types.StoryViewPublicForward, types.StoryReactionPublicForward)):
        if not isinstance(item.message, types.Message):
            raise TelyxError("story_forward_identity_unconfirmed")
        return {"kind": "public_forward", "marked_id": peer_id(item.message.peer_id),
                "message_id": positive_id(item.message.id)}
    if isinstance(item, (types.StoryViewPublicRepost, types.StoryReactionPublicRepost)):
        return {"kind": "public_repost", "marked_id": peer_id(item.peer_id),
                "story_id": positive_id(item.story.id)}
    raise TelyxError("story_interaction_unrecognized")


async def read_story(client, entity, actor, req, method, check, authorize):
    peer, native = context(entity, actor)
    authorize()
    base = {"marked_id": peer.marked_id, "basis": "native_story"}
    if method == "story_can_send":
        result = await can_send(client, peer, native, check)
    elif method == "story_active_list":
        rows, pointer = await active(client, peer, native, check)
        visible, ids = visible_rows(rows, authorize)
        result = {"stories": visible, "max_read_id": pointer, "complete": len(visible) == len(rows),
                  "details_complete": all(row["state"] in ("available", "deleted") for row in visible),
                  "affected_peer_ids": ids}
        if len(visible) != len(rows):
            result["peer_selection_partial"] = True
    elif method in ("story_archive_list", "story_pinned_list"):
        archive = method == "story_archive_list"
        if archive:
            owner_required(peer)
        getter = functions.stories.GetStoriesArchiveRequest if archive else functions.stories.GetPinnedStoriesRequest
        response = await client(getter(native, req.offset_id, req.limit))
        check()
        if not isinstance(response, types.stories.Stories):
            raise TelyxError("story_inventory_unavailable")
        rows = story_rows(response.stories, response.chats)
        total = count(response.count)
        top = [positive_id(i) for i in (response.pinned_to_top or [])]
        if len(top) != len(set(top)):
            raise TelyxError("story_pinned_identity_unconfirmed")
        # Profile-top pins can appear before the ordinary ID-ordered page.
        # Continue from the ordinary portion; never assume a short page
        # proves completeness against a contradictory native count.
        ordinary = [row["story_id"] for row in rows
                    if archive or req.offset_id or row["story_id"] not in top]
        advancing = [i for i in ordinary if not req.offset_id or i < req.offset_id]
        cursor = min(advancing) if advancing else None
        complete = (not rows or (not req.offset_id and len(rows) == total))
        if not rows and total and not req.offset_id:
            complete = False
        visible, ids = visible_rows(rows, authorize)
        result = {"stories": visible, "offset_id": req.offset_id,
                  "next_offset_id": None if complete else cursor, "total": total,
                  "complete": complete and len(visible) == len(rows),
                  "details_complete": all(row["state"] in ("available", "deleted") for row in visible),
                  "affected_peer_ids": ids}
        if not archive:
            result["pinned_to_top"] = [i for i in top if i in {row["story_id"] for row in visible}]
            if len(result["pinned_to_top"]) != len(top):
                result["pinned_to_top_partial"] = True
        if not complete and cursor is None:
            result["reason"] = "native_story_cursor_unavailable"
        if len(visible) != len(rows):
            result["peer_selection_partial"] = True
    elif method == "story_read":
        _, row = await exact(client, peer, native, req.story_id, check)
        ids = related_ids(row)
        for mid in ids:
            authorize(mid)
        result = {"story": row, "affected_peer_ids": sorted(ids)}
    elif method == "story_views_read":
        response = await client(functions.stories.GetStoriesViewsRequest(native, [req.story_id]))
        check()
        if not isinstance(response, types.stories.StoryViews) or len(response.views) != 1:
            raise TelyxError("story_views_unavailable")
        result = {"story_id": req.story_id, **views_projection(response.views[0])}
    elif method == "story_interactions_list":
        owner_required(peer)
        if peer.kind == "self":
            response = await client(functions.stories.GetStoryViewsListRequest(native, req.story_id, req.offset, req.limit))
            check()
            if not isinstance(response, types.stories.StoryViewsList):
                raise TelyxError("story_interactions_unavailable")
            native_rows = response.views
            counters = {key: count(getattr(response, key)) for key in
                        ("views_count", "forwards_count", "reactions_count")}
            coverage = "native_owner_viewers"
        else:
            response = await client(functions.stories.GetStoryReactionsListRequest(native, req.story_id, req.limit,
                                                                                   offset=req.offset or None))
            check()
            if not isinstance(response, types.stories.StoryReactionsList):
                raise TelyxError("story_interactions_unavailable")
            native_rows = response.reactions
            counters = {}
            coverage = "native_channel_reactions_not_viewers"
        rows = [interaction_row(item) for item in native_rows]
        visible, ids = visible_rows(rows, authorize)
        cursor = response.next_offset or None
        total = count(response.count)
        result = {"story_id": req.story_id, "interactions": visible, **counters,
                  "total": total, "next_offset": cursor, "coverage": coverage,
                  "complete": cursor is None and len(visible) == len(rows),
                  "affected_peer_ids": ids}
        if cursor and cursor == req.offset:
            result.update(complete=False, reason="native_story_cursor_unchanged")
        if not req.offset and cursor is None and len(rows) != total:
            result.update(complete=False, reason="native_story_count_unconfirmed")
        if len(visible) != len(rows):
            result["peer_selection_partial"] = True
    else:
        raise TelyxError("unknown_story_read")
    authorize()
    return safe_result({**base, **result})


def desired_privacy(req, peer):
    rules = getattr(req, "privacy_rules", None)
    if rules is None:
        return None
    if peer.kind == "self":
        if not rules:
            raise TelyxError("story_personal_audience_required")
    elif rules:
        # Channel/supergroup story visibility belongs to that peer;
        # Telegram ignores per-user story audience on channel stories.
        raise TelyxError("story_channel_audience_not_personal")
    return [rule.model_dump(exclude_none=True) for rule in rules]


async def upload_story(client, req, check, authorize):
    check()
    authorize()
    async with req.open_content() as stream:
        # Use existing FileContent integrity/streaming. Telethon's inferred
        # fallback for video is 0 seconds and 1x1; never send invented
        # dimensions. Explicit metadata can be supplied by any caller.
        if req.kind == "video":
            meta = req.video_metadata
            overrides = ([types.DocumentAttributeVideo(meta.duration_seconds, meta.width, meta.height,
                                                       supports_streaming=True)] if meta is not None else None)
            attributes, mime = utils.get_attributes(stream, attributes=overrides, mime_type=req.mime_type,
                                                     supports_streaming=True)
            videos = [item for item in attributes if isinstance(item, types.DocumentAttributeVideo)]
            if len(videos) != 1 or videos[0].duration <= 0 or videos[0].w <= 0 or videos[0].h <= 0:
                raise TelyxError("story_video_metadata_required")
            stream.seek(0)
        uploaded = await client.upload_file(stream, file_name=req.filename, file_size=req.content_ref.size)
    check()
    authorize()
    if not isinstance(uploaded, (types.InputFile, types.InputFileBig)):
        raise TelyxError("story_upload_unconfirmed")
    if req.kind == "photo":
        return types.InputMediaUploadedPhoto(uploaded)
    return types.InputMediaUploadedDocument(uploaded, mime, attributes, nosound_video=True)


def verify_caption(item, caption, entities):
    verify_content(SimpleNamespace(raw_text=item.caption or "", entities=item.entities),
                   caption, entities, error_kind="story_caption_unconfirmed")


def verify_privacy(peer, row, desired):
    if desired is None:
        return
    if peer.kind != "self":
        # The channel's native audience is selected, not a private rule set.
        return
    observed = row.get("privacy")
    if observed is None or not observed["complete"] or rule_identity(observed["rules"]) != rule_identity(desired):
        raise TelyxError("story_privacy_unconfirmed")


def ack_story(response, marked, identifier, *, required=True):
    rows = [u.story for u in update_vector(response)
            if isinstance(u, types.UpdateStory) and peer_id(u.peer) == marked and u.story.id == identifier]
    if not rows and not required:
        return None
    if len(rows) != 1 or not isinstance(rows[0], types.StoryItem):
        raise TelyxError("story_ack_unconfirmed")
    return rows[0]


def verify_media(item, kind):
    summary = media_summary(item.media)
    if summary is None or summary["kind"] != kind:
        raise TelyxError("story_media_kind_unconfirmed")


async def change_story(client, entity, actor, req, method, check, authorize, progress):
    peer, native = context(entity, actor)
    marked = peer.marked_id
    authorize()
    result = {"marked_id": marked, "basis": "native_story"}
    if method == "story_mark_read":
        rows, prior = await active(client, peer, native, check)
        already_read = prior is not None and prior >= req.max_story_id
        if not already_read and not any(row["story_id"] == req.max_story_id and row["state"] in ("available", "partial", "skipped") for row in rows):
            raise TelyxError("story_read_selection_unavailable")
        affected = read_range_related_ids(rows, prior, req.max_story_id)
        for mid in affected:
            authorize(mid)
        authorize()
        if already_read:
            return {**result, "max_read_id": prior, "transition": "already_in_requested_state",
                    "affected_peer_ids": sorted(affected)}
        request = functions.stories.ReadStoriesRequest(native, req.max_story_id)
        check()
        receipt = {"max_story_id": req.max_story_id, "affected_peer_ids": sorted(affected)}
        progress({"stage": STORY_SUBMISSION_STAGE, **receipt})
        ack = await client(request)
        try:
            check()
            if not isinstance(ack, list) or any(type(i) is not int or not 0 < i <= req.max_story_id for i in ack):
                raise TelyxError("story_read_ack_unconfirmed")
            progress({"stage": "native_story_read_ack", **receipt})
            after_rows, after = await active(client, peer, native, check)
            if after is None or after < req.max_story_id:
                raise TelyxError("story_read_pointer_unconfirmed")
            affected.update(read_range_related_ids(after_rows, prior, req.max_story_id))
            for mid in affected:
                authorize(mid)
            authorize()
        except Exception as exc:
            raise native_readback_error("story_readback_unconfirmed", exc) from None
        return {**result, "max_read_id": after, "transition": "requested_state_verified",
                "affected_peer_ids": sorted(affected)}

    if method != "story_record_view":
        owner_required(peer)
    before, before_row = (None, {}) if method == "story_send" else await exact(client, peer, native, req.story_id, check)
    if method != "story_send":
        require_available(before, before_row)
    affected = related_ids(before_row)
    desired = desired_privacy(req, peer)
    affected.update(rule_ids(desired or []))
    if method in ("story_edit", "story_edit_media") and peer.kind == "self" and desired is not None:
        if not before_row.get("privacy", {}).get("complete", False):
            raise TelyxError("privacy_snapshot_incomplete")
    for mid in affected:
        authorize(mid)
    if method == "story_record_view":
        authorize()
        check()
        progress({"stage": STORY_SUBMISSION_STAGE, "story_id": req.story_id, "affected_peer_ids": sorted(affected)})
        ack = await client(functions.stories.IncrementStoryViewsRequest(native, [req.story_id]))
        if ack is not True:
            raise TelyxError("story_view_ack_unconfirmed")
        progress({"stage": "native_story_view_ack", "story_id": req.story_id, "affected_peer_ids": sorted(affected)})
        try:
            check()
            authorize()
            for mid in affected:
                authorize(mid)
        except Exception as exc:
            raise native_readback_error("story_readback_unconfirmed", exc) from None
        return {**result, "story_id": req.story_id, "view_acknowledged": True,
                "counter_delta_verified": False, "affected_peer_ids": sorted(affected)}

    media = None
    if method == "story_send":
        # Native eligibility is a preparation read, not a published effect.
        eligibility = await can_send(client, peer, native, check)
        if not eligibility["eligible"]:
            raise TelyxError("story_publication_unavailable", remaining_active_slots=eligibility["remaining_active_slots"])
    if method in ("story_send", "story_edit_media"):
        media = await upload_story(client, req, check, authorize)
    rules = None if desired is None else await native_rules(client, actor, desired, check, authorize)
    if method == "story_send":
        request = functions.stories.SendStoryRequest(native, media, rules, pinned=req.pinned,
            noforwards=req.protect_content, caption=req.caption, entities=native_entities(req.entities),
            period=req.period_seconds)
    elif method in ("story_edit", "story_edit_media"):
        request = functions.stories.EditStoryRequest(native, req.story_id, media=media,
            caption=req.caption, entities=(native_entities(req.entities or []) if req.caption is not None else None),
            privacy_rules=rules)
    elif method == "story_pin_set":
        if bool(before.pinned) == req.pinned:
            return safe_result({**result, "story": before_row, "affected_peer_ids": sorted(affected),
                                "transition": "already_in_requested_state"})
        request = functions.stories.TogglePinnedRequest(native, [req.story_id], req.pinned)
    elif method == "story_delete":
        request = functions.stories.DeleteStoriesRequest(native, [req.story_id])
    else:
        raise TelyxError("unknown_story_mutation")

    validate_native_request(client, request, serialization_error="story_request_encoding_failed",
                            capacity_error="story_request_capacity_exceeded")
    for mid in affected:
        authorize(mid)
    authorize()
    check()
    receipt = {"affected_peer_ids": sorted(affected)}
    if method == "story_send":
        receipt["random_id"] = str(request.random_id)
    else:
        receipt["story_id"] = req.story_id
    progress({"stage": STORY_SUBMISSION_STAGE, **receipt})
    response = await client(request)
    try:
        check()
        acknowledged = None
        if method == "story_send":
            ids = [u.id for u in update_vector(response)
                   if isinstance(u, types.UpdateStoryID) and u.random_id == request.random_id]
            if len(ids) != 1:
                raise TelyxError("story_ack_unconfirmed")
            identifier = positive_id(ids[0])
            # The random-id correlation is valuable even if the later
            # update or exact readback is unavailable.
            progress({"stage": "native_story_id_ack", **receipt, "story_id": identifier})
            # Telegram documents the ID mapping as the send acknowledgement;
            # UpdateStory may be delivered independently of this response.
            acknowledged = ack_story(response, marked, identifier, required=False)
        else:
            identifier = req.story_id
            if method in ("story_edit", "story_edit_media"):
                acknowledged = ack_story(response, marked, identifier)
            elif response != [identifier]:
                raise TelyxError("story_ack_unconfirmed")
        progress({"stage": "native_story_ack", **receipt, "story_id": identifier})
        item, row = await exact(client, peer, native, identifier, check)
        if method == "story_delete":
            if row["state"] not in ("deleted", "unavailable"):
                raise TelyxError("story_delete_readback_unconfirmed")
            result.update(story_id=identifier, absent_from_exact_native_read=True)
        else:
            require_available(item, row)
            affected.update(related_ids(row))
            for mid in affected:
                authorize(mid)
            if acknowledged is not None and media_fidelity(acknowledged.media) != media_fidelity(item.media):
                raise TelyxError("story_media_identity_unconfirmed")
            if method == "story_send":
                verify_media(item, req.kind)
                verify_caption(item, req.caption, req.entities)
                verify_privacy(peer, row, desired)
                if bool(item.pinned) != req.pinned or bool(item.noforwards) != req.protect_content:
                    raise TelyxError("story_flags_unconfirmed")
                if req.period_seconds is not None and (item.date is None or item.expire_date is None or
                        (item.expire_date - item.date).total_seconds() != req.period_seconds):
                    raise TelyxError("story_expiry_unconfirmed")
            elif method in ("story_edit", "story_edit_media"):
                if req.caption is not None:
                    verify_caption(item, req.caption, req.entities or [])
                elif (item.caption or "", projected_entities(item.entities)) != (before.caption or "", projected_entities(before.entities)):
                    raise TelyxError("story_caption_preservation_unconfirmed")
                if media is None:
                    if media_fidelity(before.media) != media_fidelity(item.media):
                        raise TelyxError("story_media_preservation_unconfirmed")
                else:
                    verify_media(item, req.kind)
                if desired is not None:
                    verify_privacy(peer, row, desired)
                elif peer.kind == "self":
                    prior_privacy, current_privacy = before_row.get("privacy"), row.get("privacy")
                    if (prior_privacy and prior_privacy["complete"] and
                            current_privacy and current_privacy["complete"]):
                        if rule_identity(prior_privacy["rules"]) != rule_identity(current_privacy["rules"]):
                            raise TelyxError("story_privacy_preservation_unconfirmed")
                        result["privacy_preserved_verified"] = True
                    else:
                        # No privacy change was requested; don't invent a
                        # provider assertion about an omitted audience.
                        result["privacy_preserved_verified"] = False
                if (bool(before.pinned), bool(before.noforwards), before.expire_date) != (
                        bool(item.pinned), bool(item.noforwards), item.expire_date):
                    raise TelyxError("story_metadata_preservation_unconfirmed")
            elif bool(item.pinned) != req.pinned:
                raise TelyxError("story_pin_readback_unconfirmed")
            result["story"] = row
        authorize()
    except Exception as exc:
        raise native_readback_error("story_readback_unconfirmed", exc) from None
    return safe_result({**result, "affected_peer_ids": sorted(affected),
                        "transition": "requested_state_verified"})
