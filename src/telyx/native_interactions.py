# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exact peer/thread message interactions and the separate scheduled queue."""
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import secrets

from telethon import errors, functions, types, utils

from .bot_api import redact_json
from .config import TelyxError
from .message_content import native_entities, projected_entities, verify_text, redact_projected_links, reply_context
from .native_file_content import prepare_file, verify_file_content, media_fidelity, message_fidelity
from .native_payload import native_media, verify_payload
from .native_topics import message_topic, native_topic, topic_reply_header
from .native_participants import subject_reference
from .native_chats import full_chat
from .native_updates import reaction_summary
from .peers import describe_peer, dialog_summary, peer_id, sent_by_actor

FILTERS = {
    "all": types.InputMessagesFilterEmpty,
    "photos": types.InputMessagesFilterPhotos,
    "videos": types.InputMessagesFilterVideo,
    "photo_video": types.InputMessagesFilterPhotoVideo,
    "documents": types.InputMessagesFilterDocument,
    "links": types.InputMessagesFilterUrl,
    "music": types.InputMessagesFilterMusic,
    "voice": types.InputMessagesFilterVoice,
    "gif": types.InputMessagesFilterGif,
    "round_video": types.InputMessagesFilterRoundVideo,
    "polls": types.InputMessagesFilterPoll,
    "pinned": types.InputMessagesFilterPinned,
}
MESSAGE_PAGES = (types.messages.Messages, types.messages.MessagesSlice, types.messages.ChannelMessages)
MODERATION_SUBMISSION_STAGE = "moderation_delete_submission"
MODERATION_BATCH_SIZE = 100  # Native deletion transport window; not a total quota.


def update_vector(response):
    if isinstance(response, (types.Updates, types.UpdatesCombined)):
        return response.updates
    if isinstance(response, types.UpdateShort):
        return [response.update]
    return []


async def owned_bots(client, actor, check):
    result = await client(functions.bots.GetAdminedBotsRequest())
    check()
    if not isinstance(result, list):
        raise TelyxError("owned_bot_inventory_unavailable")
    peers = []
    seen = set()
    for item in result:
        if not isinstance(item, types.User) or not item.bot:
            raise TelyxError("owned_bot_identity_unconfirmed")
        identity = describe_peer(item, actor_id=actor)
        if identity.marked_id in seen or identity.representation != "full":
            raise TelyxError("owned_bot_identity_unconfirmed")
        seen.add(identity.marked_id)
        peers.append({**asdict(dialog_summary(identity, item)),
                      "active_usernames": sorted({name.username for name in (item.usernames or [])
                                                   if name.active} | ({item.username} if item.username else set()))})
    return redact_json({"peers": peers, "complete": True, "basis": "native_owned_bots"})


async def interaction_context(client, entity, actor, req, check):
    peer = describe_peer(entity, actor_id=actor)
    if peer.representation != "full":
        raise TelyxError("message_peer_unavailable")
    if req.topic_id is not None:
        _, topic = await native_topic(client, entity, actor, req.topic_id, check)
        if not isinstance(topic, types.ForumTopic):
            raise TelyxError("forum_topic_deleted")
    subject = None
    if req.thread_peer_id is not None:
        if peer.kind != "monoforum":
            raise TelyxError("monoforum_required")
        from .native_routing import monoforum_route
        route=await monoforum_route(client,entity,actor,req.thread_peer_id,check,lambda mid:None)
        peer,subject=route.peer,route.subject
    elif peer.kind == "monoforum":
        # A monoforum message must identify its user-thread for authority
        # and replay; the selected account's own thread is also explicit.
        raise TelyxError("monoforum_thread_identity_required")
    return peer, utils.get_input_peer(entity), subject


def belongs(message, peer, req):
    if not isinstance(message, (types.Message, types.MessageService)) or message.id <= 0:
        return False
    if peer_id(message.peer_id) != peer.marked_id:
        return False
    if req.topic_id is not None and message_topic(message, peer.marked_id) != req.topic_id:
        return False
    if req.thread_peer_id is not None:
        return (isinstance(message.saved_peer_id, types.PeerUser)
                and peer_id(message.saved_peer_id) == req.thread_peer_id)
    return True


def selected_fields(req):
    return {k: getattr(req, k) for k in ("topic_id", "thread_peer_id") if getattr(req, k) is not None}


async def exact_message(client, entity, peer, req, check, *, message_id=None):
    mid = req.message_id if message_id is None else message_id
    message = await client.get_messages(entity, ids=mid)
    check()
    if not isinstance(message, types.Message) or message.id != mid or not belongs(message, peer, req):
        raise TelyxError("interaction_message_mismatch")
    return message


def reactions(message):
    native = message.reactions
    if native is None:
        return {"complete": True, "reactions": [], "selection_basis": "native_account_context"}
    if not isinstance(native, types.MessageReactions):
        return {"complete": False, "reactions": [], "selection_basis": "native_account_context"}
    rows = []
    complete = not bool(native.min)
    for item in native.results:
        if not isinstance(item, types.ReactionCount):
            complete = False
            continue
        value = reaction_summary(item.reaction)
        if value["kind"] == "unknown":
            complete = False
        rows.append({**value, "count": item.count, "chosen_order": item.chosen_order})
    return {"complete": complete, "reactions": rows, "selection_basis": "native_account_context"}


def option_ref(option):
    return sha256(option).hexdigest()


def poll_state(message):
    media = message.media
    if not isinstance(media, types.MessageMediaPoll) or not isinstance(media.poll, types.Poll):
        return None
    poll, results = media.poll, media.results
    answers = {}
    for item in poll.answers:
        if not isinstance(item, types.PollAnswer) or not isinstance(item.text, types.TextWithEntities):
            raise TelyxError("poll_answer_identity_unconfirmed")
        key = option_ref(item.option)
        if key in answers:
            raise TelyxError("poll_answer_identity_unconfirmed")
        answers[key] = {"option_sha256": key, "text": item.text.text,
                        "entities": projected_entities(item.text.entities,item.text.text)}
    complete = isinstance(results, types.PollResults) and not results.min and results.results is not None
    seen = set()
    if isinstance(results, types.PollResults):
        for result in results.results or []:
            if not isinstance(result, types.PollAnswerVoters):
                complete = False
                continue
            key = option_ref(result.option)
            if key not in answers or key in seen:
                complete = False
                continue
            seen.add(key)
            answers[key].update(chosen=bool(result.chosen), voters=result.voters,
                                correct=True if result.correct else None)
    if complete:
        for answer in answers.values():
            answer.setdefault("chosen", False)
    return {"poll_id": poll.id, "question": poll.question.text,
            "question_entities": projected_entities(poll.question.entities,poll.question.text),
            "selection_basis": "native_account_context",
            "shuffle_answers": bool(poll.shuffle_answers),
            "closed": bool(poll.closed), "quiz": bool(poll.quiz),
            "public_voters": bool(poll.public_voters), "multiple_choice": bool(poll.multiple_choice),
            "open_answers": bool(poll.open_answers), "revoting_disabled": bool(poll.revoting_disabled),
            "hide_results_until_close": bool(poll.hide_results_until_close),
            "total_voters": results.total_voters if isinstance(results, types.PollResults) else None,
            "results_complete": complete, "answers": list(answers.values())}


def interaction_state(message, req):
    return redact_json(redact_projected_links({"message_id": message.id, **selected_fields(req), "pinned": bool(message.pinned),
                       "reaction_state": reactions(message), "poll": poll_state(message),
                       "basis": "native_message_readback"}))


async def search_messages(client, entity, peer, input_peer, subject, req, check, project):
    # Native page size is not a global result quota. Advance only using
    # identities actually observed; a partial slice is not exhaustive proof.
    cursor=req.before_id
    rows,seen=[],set()
    complete=False
    reason=None
    while len(rows)<req.limit:
        size=min(req.limit-len(rows),100)
        response=await client(functions.messages.SearchRequest(input_peer,req.query,
            FILTERS[req.filter](),None,None,cursor or 0,0,size,0,0,0,
            saved_peer_id=subject,top_msg_id=req.topic_id))
        check()
        if not isinstance(response,MESSAGE_PAGES):
            raise TelyxError("message_search_snapshot_unavailable")
        if len(response.messages)>size:
            raise TelyxError("message_search_window_mismatch")
        observed=[]
        partial=False
        for message in response.messages:
            if isinstance(message,types.MessageEmpty):
                if message.peer_id is not None and peer_id(message.peer_id)!=peer.marked_id:
                    raise TelyxError("message_search_scope_mismatch")
                partial=True
                continue
            if not belongs(message,peer,req):
                raise TelyxError("message_search_scope_mismatch")
            if message.id in seen or message.id<=0 or (cursor is not None and message.id>=cursor):
                raise TelyxError("message_search_cursor_mismatch")
            seen.add(message.id)
            observed.append(message.id)
            if isinstance(message,types.Message):
                rows.append({**project(message),**selected_fields(req)})
        if observed:
            cursor=min(observed)
        if partial:
            reason="native_search_partial"
            break
        if isinstance(response,types.messages.Messages) or (
                not response.messages and response.count==0 and not response.inexact):
            complete=True
            break
        if not observed:
            reason="native_search_partial"
            break
    return {"messages":rows,"complete":complete,
            "next_before_id":cursor if seen and not complete else None,
            "reason":reason,"basis":"native_peer_search",**selected_fields(req)}


def reaction_value(row):
    return (row["kind"], row.get("emoji"), row.get("document_id"))


def chosen_reactions(state):
    return {reaction_value(item) for item in state["reactions"] if item["chosen_order"] is not None}


def chosen_poll(state):
    return {row["option_sha256"] for row in state["answers"] if row.get("chosen") is True}


async def interaction_plan(client, entity, peer, input_peer, req, method, check):
    before = await exact_message(client, entity, peer, req, check)
    if method == "message_reactions_set":
        expected = {reaction_value(item.model_dump()) for item in req.reactions}
        def matches(message):
            state = reactions(message)
            return state["complete"] and chosen_reactions(state) == expected
        request = functions.messages.SendReactionRequest(input_peer, req.message_id, reaction=[
            types.ReactionEmoji(item.emoji) if item.kind == "emoji" else types.ReactionCustomEmoji(item.document_id)
            for item in req.reactions])
    elif method == "message_pin_set":
        def matches(message):
            return bool(message.pinned) == req.pinned
        request = functions.messages.UpdatePinnedMessageRequest(input_peer, req.message_id,
            silent=req.silent, unpin=not req.pinned, pm_oneside=req.one_side)
    else:
        state = poll_state(before)
        if state is None or state["poll_id"] != req.poll_id:
            raise TelyxError("poll_identity_mismatch")
        if method == "poll_vote":
            expected = set(req.option_sha256)
            options = {option_ref(item.option): item.option for item in before.media.poll.answers}
            if expected - options.keys():
                raise TelyxError("poll_option_mismatch")
            def matches(message):
                current = poll_state(message)
                return (current is not None and current["poll_id"] == req.poll_id
                        and current["results_complete"] and chosen_poll(current) == expected)
            request = functions.messages.SendVoteRequest(input_peer, req.message_id,
                [options[ref] for ref in req.option_sha256])
        elif method == "poll_close":
            def matches(message):
                current = poll_state(message)
                return current is not None and current["poll_id"] == req.poll_id and current["closed"]
            # Send the native poll descriptor with its closed flag; never
            # synthesize a replacement poll or invent answer identifiers.
            poll = before.media.poll
            closed = types.Poll(poll.id, poll.question, poll.answers, poll.hash, closed=True,
                public_voters=poll.public_voters, multiple_choice=poll.multiple_choice, quiz=poll.quiz,
                open_answers=poll.open_answers, revoting_disabled=poll.revoting_disabled,
                shuffle_answers=poll.shuffle_answers, hide_results_until_close=poll.hide_results_until_close,
                subscribers_only=poll.subscribers_only, close_period=poll.close_period,
                close_date=poll.close_date, countries_iso2=poll.countries_iso2)
            request = functions.messages.EditMessageRequest(input_peer, req.message_id,
                media=types.InputMediaPoll(closed))
        else:
            raise TelyxError("unknown_native_interaction")
    return before, request, matches


async def change_interaction(client, entity, peer, input_peer, req, method, check, authorize):
    before, request, matches = await interaction_plan(client, entity, peer, input_peer, req, method, check)
    authorize()
    # Pin notification/one-sided flags describe the request, not a
    # postcondition visible in this account's own message snapshot.
    request_options = ({"requested_one_side": req.one_side, "requested_silent": req.silent,
                        "counterparty_state_verified": False} if method == "message_pin_set" else {})
    if matches(before) and method != "message_pin_set":
        return {**interaction_state(before, req), **request_options, "transition": "already_in_requested_state"}
    try:
        await client(request)
    except errors.MessageNotModifiedError:
        pass
    try:
        after = await exact_message(client, entity, peer, req, check)
        if not matches(after):
            raise TelyxError("interaction_effect_unconfirmed")
        authorize()
    except Exception as exc:
        raise TelyxError("interaction_readback_unconfirmed", error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc, TelyxError) else "native_readback_failed") from None
    return {**interaction_state(after, req), **request_options, "transition": "requested_state_verified"}


def schedule_projection(message, req, project):
    result = project(message)
    result["scheduled_id"] = result.pop("message_id")
    # Callback references derived from a scheduled ID are not ordinary
    # message callbacks and must not be published as such.
    result.pop("buttons", None)
    return {**result, **selected_fields(req), "schedule_at": result["date"],
            "repeat_period": message.schedule_repeat_period,
            "video_processing_pending": bool(message.video_processing_pending)}


async def scheduled_snapshot(client, peer, input_peer, req, check, project, *, selected=None):
    request = (functions.messages.GetScheduledHistoryRequest(input_peer, 0) if selected is None
               else functions.messages.GetScheduledMessagesRequest(input_peer, [selected]))
    response = await client(request)
    check()
    if not isinstance(response, MESSAGE_PAGES):
        raise TelyxError("scheduled_snapshot_unavailable",response_type=type(response).__name__)
    complete=(isinstance(response,types.messages.Messages) or
              (not response.inexact and response.count==len(response.messages)))
    rows, seen = [], set()
    for message in response.messages:
        if isinstance(message, types.MessageEmpty):
            if (selected is None or message.id != selected or
                    (message.peer_id is not None and peer_id(message.peer_id)!=peer.marked_id)):
                raise TelyxError("scheduled_snapshot_incomplete")
            continue
        if not isinstance(message, types.Message) or peer_id(message.peer_id) != peer.marked_id:
            raise TelyxError("scheduled_message_identity_mismatch")
        if message.id in seen or message.id <= 0 or (selected is not None and message.id != selected):
            raise TelyxError("scheduled_message_identity_mismatch")
        seen.add(message.id)
        if not belongs(message, peer, req):
            if selected is not None:
                raise TelyxError("scheduled_message_scope_mismatch")
            continue
        rows.append(message)
    if selected is not None and not rows and not complete and not any(
            isinstance(message,types.MessageEmpty) and message.id==selected for message in response.messages):
        raise TelyxError("scheduled_snapshot_incomplete")
    return rows,complete


async def scheduled_read(client, peer, input_peer, req, check, project):
    rows,complete = await scheduled_snapshot(client, peer, input_peer, req, check, project)
    return {"messages": [schedule_projection(row, req, project) for row in rows],
            "complete": complete, "basis": "native_scheduled_queue", **selected_fields(req)}


async def scheduled_one(client, peer, input_peer, req, check, project, mid):
    rows,_ = await scheduled_snapshot(client, peer, input_peer, req, check, project, selected=mid)
    return rows[0] if rows else None


def verify_schedule(message, req, method, before=None):
    if message.date is None or int(message.date.timestamp()) != int(req.schedule_date.timestamp()):
        raise TelyxError("scheduled_date_mismatch")
    if message.schedule_repeat_period != req.repeat_period:
        raise TelyxError("scheduled_repeat_mismatch")
    if method.endswith("_media"):
        verify_file_content(message,req,req,"scheduled_media_mismatch")
    elif method.endswith("_payload"):
        if message.raw_text:
            raise TelyxError("scheduled_payload_text_mismatch")
        return verify_payload(message.media,req.payload)
    else:
        verify_text(message,req,error_kind="scheduled_text_mismatch")
        # A caption/timing edit must not silently replace an attached file
        # or native payload. Link previews may be regenerated from new text.
        if before is not None and isinstance(before.media,(types.MessageMediaDocument,
                types.MessageMediaPhoto,types.MessageMediaContact,types.MessageMediaGeo)):
            if media_fidelity(before.media)!=media_fidelity(message.media):
                raise TelyxError("scheduled_media_mismatch")
    return {}


async def scope_reply(client, entity, peer, subject, req, check):
    if req.topic_id is not None:
        return await topic_reply_header(client, entity, peer.marked_id, req.topic_id, None, check)
    if subject is not None:
        return types.InputReplyToMonoForum(subject)
    return None


def schedule_date_check(req, method):
    if method.startswith(("scheduled_create","scheduled_edit")) and (req.schedule_date-datetime.now(timezone.utc)).total_seconds() < 10:
        raise TelyxError("schedule_date_would_send_immediately")


async def interaction_preflight(client, entity, peer, input_peer, subject, req, method, check, project):
    if method.startswith("scheduled_"):
        schedule_date_check(req, method)
        if not method.startswith("scheduled_create"):
            if await scheduled_one(client, peer, input_peer, req, check, project, req.scheduled_id) is None:
                raise TelyxError("scheduled_message_unavailable")
    elif method != "poll_create":
        await interaction_plan(client, entity, peer, input_peer, req, method, check)


async def create_poll(client, entity, peer, input_peer, subject, actor, req, check, authorize, progress, project):
    from .native_routing import message_route
    route=await message_route(client,entity,actor,req,check,authorize)
    reply=route.reply
    # The server allocates the poll ID. Answer bytes are opaque identifiers;
    # quiz indices belong to InputMediaPoll, not these opaque identifiers.
    options = [types.PollAnswer(types.TextWithEntities(item.text, native_entities(item.entities) or []),
                                i.to_bytes(4, "big")) for i,item in enumerate(req.answers)]
    flags = ("public_voters", "multiple_choice", "quiz", "open_answers", "revoting_disabled",
             "shuffle_answers", "hide_results_until_close")
    poll = types.Poll(0, types.TextWithEntities(req.question.text, native_entities(req.question.entities) or []),
                      options, 0, **{name:getattr(req,name) for name in flags})
    request = functions.messages.SendMediaRequest(input_peer,types.InputMediaPoll(poll,correct_answers=req.correct_answers),
        "",reply_to=reply,send_as=route.send_as,random_id=secrets.randbits(63) or 1)
    check()
    route.authorize(authorize)
    if route.fields():
        progress({"stage":"poll_prepared",**route.fields()})
    response = await client(request)
    try:
        check()
        if isinstance(response,types.UpdateShortSentMessage):
            mid=response.id
        else:
            ids=[u.id for u in update_vector(response) if isinstance(u,types.UpdateMessageID) and u.random_id==request.random_id]
            if len(ids)!=1:
                raise TelyxError("poll_acknowledgement_unconfirmed")
            mid=ids[0]
        progress({"stage":"poll_acknowledged","message_id":mid,**selected_fields(req)})
        message=await exact_message(client,entity,peer,req,check,message_id=mid)
        state=poll_state(message)
        if (not message.out or (route.send_as_id is not None or route.thread_peer_id is not None) and not route.outgoing(message)
                or state is None or not state["poll_id"]):
            raise TelyxError("poll_identity_unconfirmed")
        actual=message.media.poll
        def text_value(item):
            return (item.text,projected_entities(item.entities,item.text))
        if (text_value(actual.question)!=text_value(poll.question)
                or sorted((item.option for item in actual.answers))!=sorted(item.option for item in options)
                or {item.option:text_value(item.text) for item in actual.answers}
                    != {item.option:text_value(item.text) for item in options}
                or any(bool(getattr(actual,k))!=getattr(req,k) for k in flags)):
            raise TelyxError("poll_content_mismatch")
        visible={row["option_sha256"] for row in state["answers"] if row.get("correct") is True}
        expected={option_ref(options[i].option) for i in (req.correct_answers or [])}
        if visible and visible!=expected:
            raise TelyxError("poll_correct_answers_mismatch")
        route.authorize(authorize)
        return {**project(message),**route.fields(),"poll":redact_json(redact_projected_links(state)),
                "correct_answers_verified": visible==expected if req.quiz and visible else None,
                "basis":"native_poll_readback"}
    except Exception as exc:
        raise TelyxError("poll_effect_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None


async def change_schedule(client, entity, peer, input_peer, subject, actor, req, method, check, authorize, progress, project):
    route=None
    creation=method.startswith("scheduled_create")
    editing=method.startswith("scheduled_edit")
    if creation:
        from .native_routing import message_route
        route=await message_route(client,entity,actor,req,check,authorize)
        before=None
        options={"reply_to":route.reply,"schedule_date":req.schedule_date,
                 "schedule_repeat_period":req.repeat_period,"send_as":route.send_as,
                 "random_id":secrets.randbits(63) or 1}
        if method.endswith("_media"):
            media=await prepare_file(client,req,req,check,lambda:route.authorize(authorize))
            request=functions.messages.SendMediaRequest(input_peer,media,req.caption,
                        entities=native_entities(req.entities),**options)
        elif method.endswith("_payload"):
            request=functions.messages.SendMediaRequest(input_peer,native_media(req.payload),"",**options)
        else:
            request=functions.messages.SendMessageRequest(input_peer,req.text,
                        entities=native_entities(req.entities),**options)
    else:
        before=await scheduled_one(client,peer,input_peer,req,check,project,req.scheduled_id)
        if before is None:
            raise TelyxError("scheduled_message_unavailable")
        if editing:
            options={"schedule_date":req.schedule_date,"schedule_repeat_period":req.repeat_period}
            if method.endswith("_media"):
                media=await prepare_file(client,req,req,check,authorize)
                options.update(message=req.caption,entities=native_entities(req.entities),media=media)
            elif method.endswith("_payload"):
                options.update(message="",entities=[],media=native_media(req.payload))
            else:
                options.update(message=req.text,entities=native_entities(req.entities))
            request=functions.messages.EditMessageRequest(input_peer,req.scheduled_id,**options)
        elif method=="scheduled_cancel":
            request=functions.messages.DeleteScheduledMessagesRequest(input_peer,[req.scheduled_id])
        elif method=="scheduled_send":
            request=functions.messages.SendScheduledMessagesRequest(input_peer,[req.scheduled_id])
        else:
            raise TelyxError("unknown_scheduled_action")
    # Telegram sends immediately when a schedule is <10 seconds away. A
    # queue-only operation must not deliberately invoke that different effect.
    schedule_date_check(req, method)
    check()
    if route is not None:
        route.authorize(authorize)
        if route.fields():
            progress({"stage":"scheduled_prepared",**route.fields()})
    authorize()
    response = await client(request)
    try:
        updates = update_vector(response)
        if creation or editing:
            matches = [u.message for u in updates if isinstance(u, types.UpdateNewScheduledMessage)
                       and belongs(u.message, peer, req)]
            if editing:
                matches = [m for m in matches if m.id == req.scheduled_id]
            if len(matches) != 1 or not isinstance(matches[0], types.Message):
                raise TelyxError("scheduled_acknowledgement_unconfirmed")
            mid = matches[0].id
            correlated = [u.id for u in updates if isinstance(u, types.UpdateMessageID)
                          and creation and u.random_id == request.random_id]
            if correlated and correlated != [mid]:
                raise TelyxError("scheduled_acknowledgement_mismatch")
            progress({"stage": "scheduled_acknowledged", "scheduled_id": mid, **selected_fields(req)})
            after = await scheduled_one(client, peer, input_peer, req, check, project, mid)
            if after is None or not after.out or (route is not None and not route.outgoing(after)):
                raise TelyxError("scheduled_readback_unconfirmed")
            verification=verify_schedule(after,req,method,before)
            if route is not None and getattr(req,"reply_to",None) is not None:
                context=reply_context(after,peer.marked_id)
                if after.reply_to_msg_id!=req.reply_to or context is None or not context["same_chat"]:
                    raise TelyxError("scheduled_reply_mismatch")
            if method.endswith(("_media","_payload")) and media_fidelity(matches[0].media)!=media_fidelity(after.media):
                raise TelyxError("scheduled_media_identity_mismatch")
            if before is not None and before.sender_id!=after.sender_id:
                raise TelyxError("scheduled_sender_mismatch")
            if route is not None:
                route.authorize(authorize)
            authorize()
            return {**schedule_projection(after,req,project),**(route.fields() if route is not None else {}),
                    **verification,"transition":("provider_payload_fields_differ" if verification.get("payload_verified") is False
                                                else "requested_state_verified")}
        matching = [u for u in updates if isinstance(u, types.UpdateDeleteScheduledMessages)
                    and peer_id(u.peer) == peer.marked_id and req.scheduled_id in u.messages]
        if len(matching) != 1:
            raise TelyxError("scheduled_removal_acknowledgement_unconfirmed")
        update = matching[0]
        sent_ids = update.sent_messages
        if method == "scheduled_cancel":
            if sent_ids:
                raise TelyxError("scheduled_message_was_sent")
            if await scheduled_one(client, peer, input_peer, req, check, project, req.scheduled_id) is not None:
                raise TelyxError("scheduled_removal_unconfirmed")
            authorize()
            return {"scheduled_id": req.scheduled_id, **selected_fields(req),
                    "cancelled": True, "absence_confirmed": True}
        if sent_ids is None or len(sent_ids) != len(update.messages) or len(set(update.messages)) != len(update.messages):
            raise TelyxError("scheduled_send_identity_unconfirmed")
        mid = sent_ids[update.messages.index(req.scheduled_id)]
        progress({"stage": "scheduled_send_acknowledged", "scheduled_id": req.scheduled_id,
                  "message_id": mid, **selected_fields(req)})
        actual = await exact_message(client, entity, peer, req, check, message_id=mid)
        # The explicit native deletion-update mapping is the delivery
        # identity. Telegram can omit from_scheduled on subsequent history
        # reads, even when that exact mapped outgoing message was delivered.
        if (not actual.out or actual.id<=0
                or (before.sender_id is not None and actual.sender_id!=before.sender_id)
                or message_fidelity(actual)!=message_fidelity(before)):
            raise TelyxError("scheduled_send_readback_unconfirmed")
        remaining=await scheduled_one(client,peer,input_peer,req,check,project,req.scheduled_id)
        if remaining is not None and before.schedule_repeat_period is None:
            raise TelyxError("scheduled_removal_unconfirmed")
        authorize()
        return {"scheduled_id": req.scheduled_id, **project(actual), **selected_fields(req),
                "sent": True, "delivery_basis":"native_scheduled_update_mapping_and_readback",
                "from_scheduled_observed":bool(actual.from_scheduled),
                "repeat_period": before.schedule_repeat_period,
                "original_queue_entry_remaining": remaining is not None,
                "repeat_queue_requires_readback": before.schedule_repeat_period is not None}
    except Exception as exc:
        raise TelyxError("scheduled_effect_unconfirmed", error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc, TelyxError) else "native_readback_failed") from None


async def send_as_snapshot(client,entity,actor,check):
    peer,actual,full=await full_chat(client,entity,actor,check,allow_monoforum=True)
    if not isinstance(full,types.ChannelFull):
        raise TelyxError("native_send_as_unavailable")
    input_peer=utils.get_input_peer(actual)
    response=await client(functions.channels.GetSendAsRequest(input_peer))
    check()
    if not isinstance(response,types.channels.SendAsPeers):
        raise TelyxError("send_as_inventory_unavailable")
    inventory={}
    for item in [*response.chats,*response.users]:
        mid=peer_id(item)
        if mid in inventory:
            raise TelyxError("send_as_identity_unconfirmed")
        inventory[mid]=item
    choices={}
    for row in response.peers:
        if not isinstance(row,types.SendAsPeer):
            raise TelyxError("send_as_identity_unconfirmed")
        mid=peer_id(row.peer)
        item=inventory.get(mid)
        if item is None or mid in choices:
            raise TelyxError("send_as_identity_unconfirmed")
        identity=describe_peer(item,actor_id=actor)
        if identity.representation!="full":
            raise TelyxError("send_as_identity_unconfirmed")
        choices[mid]=(item,{**asdict(dialog_summary(identity,item)),
                           "premium_required":bool(row.premium_required)})
    default=peer_id(full.default_send_as) if full.default_send_as is not None else None
    return input_peer,choices,default


async def read_send_as(client,entity,actor,check):
    _,choices,default=await send_as_snapshot(client,entity,actor,check)
    return redact_json({"peers":[row for _,row in choices.values()],
                        "stored_default_send_as_id":default,"complete":True,
                        "basis":"native_send_as_inventory"})


async def change_send_as(client,entity,actor,req,check,authorize):
    input_peer,choices,default=await send_as_snapshot(client,entity,actor,check)
    choice=choices.get(req.send_as_id)
    if choice is None:
        raise TelyxError("send_as_peer_not_eligible")
    authorize(req.send_as_id)
    if default==req.send_as_id:
        return {"send_as_id":default,"transition":"already_in_requested_state",
                "basis":"native_send_as_default"}
    selected=types.InputPeerSelf() if req.send_as_id==actor else utils.get_input_peer(choice[0])
    check()
    authorize(req.send_as_id)
    response=await client(functions.messages.SaveDefaultSendAsRequest(input_peer,selected))
    try:
        check()
        if response is not True:
            raise TelyxError("send_as_acknowledgement_unconfirmed")
        # The stored default is read from the native full-channel object,
        # not from an echo of the request or a local setting.
        _,_,full=await full_chat(client,entity,actor,check)
        if not isinstance(full,types.ChannelFull) or full.default_send_as is None or peer_id(full.default_send_as)!=req.send_as_id:
            raise TelyxError("send_as_effect_unconfirmed")
        authorize(req.send_as_id)
    except Exception as exc:
        raise TelyxError("send_as_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return {"send_as_id":req.send_as_id,"transition":"requested_state_verified","basis":"native_send_as_default"}


async def prepare_live_location(client,entity,actor,req,method,check,authorize,progress,project):
    """Edit/stop the exact outgoing native message, without inventing a location source."""
    from .native_routing import message_route
    from .native_payload import native_live_media,observed_payload,compare_payload,LiveLocationFields
    from .diagnostic import native_readback_error
    route=await message_route(client,entity,actor,req,check,authorize,for_read=True)

    async def observe():
        message=await client.get_messages(entity,ids=req.message_id)
        check()
        route.authorize(authorize)
        if not isinstance(message,types.Message) or message.id!=req.message_id or not route.outgoing(message):
            raise TelyxError("live_location_message_mismatch")
        return message

    before=await observe()
    if not isinstance(before.media,types.MessageMediaGeoLive):
        raise TelyxError("live_location_required")
    stopping=method=="live_location_stop"
    media=(types.InputMediaGeoLive(types.InputGeoPointEmpty(),stopped=True)
           if stopping else native_live_media(req))

    async def invoke():
        current=await observe()
        if not isinstance(current.media,types.MessageMediaGeoLive):
            raise TelyxError("live_location_required")
        response=await client(functions.messages.EditMessageRequest(route.input_peer,req.message_id,media=media))
        if not isinstance(response,(types.Updates,types.UpdatesCombined,types.UpdateShort)):
            raise TelyxError("live_location_edit_acknowledgement_unconfirmed")
        progress({"stage":"native_live_location_edit_acknowledged","message_id":req.message_id,**route.fields()})
        try:
            after=await observe()
            actual=observed_payload(after.media)
            if stopping:
                # Telegram may keep a GeoLive message with a shortened period.
                # Accept a static result or an expired native period, not mere class equality.
                now=datetime.now(timezone.utc)
                expired=(isinstance(after.media,types.MessageMediaGeoLive) and after.date is not None
                         and after.date.timestamp()+after.media.period<=now.timestamp())
                if actual is None or not (actual["kind"]=="location" or expired):
                    raise TelyxError("live_location_stop_unconfirmed")
                verification={"live_location_stopped":True}
            else:
                expected={"kind":"live_location",**{k:getattr(req,k) for k in LiveLocationFields.model_fields}}
                verification=compare_payload(actual,expected)
            return {**project(after),**route.fields(),**verification,"basis":"native_live_location_readback"}
        except Exception as exc:
            raise native_readback_error("live_location_readback_unconfirmed",exc) from None
    return invoke


async def read_receipts(client,entity,actor,req,check,authorize):
    """Observe provider read evidence without marking a message as read."""
    from .native_routing import message_route
    route=await message_route(client,entity,actor,req,check,authorize,for_read=True)
    route.authorize(authorize)
    message=await client.get_messages(entity,ids=req.message_id)
    check()
    if not isinstance(message,types.Message) or message.id!=req.message_id or not route.belongs(message):
        raise TelyxError("interaction_message_mismatch")
    base={"message_id":req.message_id,**route.fields(),"basis":"native_read_receipts"}
    kind=route.peer.kind
    if kind in ("user","bot"):
        if not route.outgoing(message):
            raise TelyxError("outgoing_message_required")
        request=functions.messages.GetOutboxReadDateRequest(route.input_peer,req.message_id)
    elif kind in ("basic_group","supergroup","gigagroup"):
        request=functions.messages.GetMessageReadParticipantsRequest(route.input_peer,req.message_id)
    else:
        return {**base,"read_state":"unavailable","reason":"native_receipts_not_available_for_peer",
                "complete":False}
    try:
        response=await client(request)
    except errors.RPCError as exc:
        check()
        route.authorize(authorize)
        reason={"UserPrivacyRestrictedError":"USER_PRIVACY_RESTRICTED",
                "ChatTooBigError":"CHAT_TOO_BIG","MsgTooOldError":"MSG_TOO_OLD"}.get(type(exc).__name__,exc.message)
        if kind=="bot" and isinstance(exc,errors.PeerIdInvalidError):
            return {**base,"read_state":"unavailable","reason":"PEER_ID_INVALID",
                    "complete":False,"provider_code":exc.code}
        if reason=="MESSAGE_NOT_READ_YET":
            return {**base,"read_state":"not_read","complete":True,"reason":reason}
        if reason in ("MESSAGE_TOO_OLD","MSG_TOO_OLD","CHAT_TOO_BIG","USER_PRIVACY_RESTRICTED","YOUR_PRIVACY_RESTRICTED"):
            return {**base,"read_state":"unavailable","reason":reason,"complete":False}
        raise
    check()
    route.authorize(authorize)
    if kind in ("user","bot"):
        if not isinstance(response,types.OutboxReadDate) or response.date is None:
            raise TelyxError("message_read_receipt_unconfirmed")
        return {**base,"read_state":"read","read_at":response.date.isoformat(),"complete":True}
    if not isinstance(response,list):
        raise TelyxError("message_read_receipt_unconfirmed")
    rows=[]
    seen=set()
    for row in response:
        if (not isinstance(row,types.ReadParticipantDate) or row.user_id<=0
                or row.user_id in seen or row.date is None):
            raise TelyxError("message_read_receipt_unconfirmed")
        seen.add(row.user_id)
        rows.append({"participant_id":row.user_id,"read_at":row.date.isoformat()})
    return {**base,"read_state":"participants_observed","participants":rows,"complete":True}


async def prepare_moderate_delete(client,entity,actor,req,check,authorize,progress):
    """Separate explicit administrative deletion from ordinary outgoing delete."""
    from .native_routing import message_route,monoforum_role
    from .native_participants import read_participant
    from .diagnostic import native_readback_error
    route=await message_route(client,entity,actor,req,check,authorize,for_read=True)
    if route.peer.kind not in ("basic_group","supergroup","gigagroup","broadcast","monoforum"):
        raise TelyxError("chat_moderation_required")
    async def permission():
        route.authorize(authorize)
        if route.peer.kind=="monoforum":
            # The native moderation role belongs to the linked broadcast.
            # Require the same verified reciprocal link and DM admin right
            # on every permission check, not merely an accessible self-thread.
            peer,_,admin,parent=await monoforum_role(client,entity,actor,check)
            if not admin or peer.marked_id!=route.peer.marked_id or parent!=route.parent_id:
                raise TelyxError("native_moderation_right_unavailable",effect_dispatched=False)
            route.authorize(authorize)
            return
        own=await read_participant(client,entity,actor,actor,check,project=False)
        if not (own["state"]=="creator" or own["state"]=="admin" and
                (route.peer.namespace=="chat" or (own.get("admin_rights") or {}).get("delete_messages"))):
            raise TelyxError("native_moderation_right_unavailable",effect_dispatched=False)

    async def selected(ids):
        rows=await client.get_messages(entity,ids=ids)
        check()
        if (not isinstance(rows,(list,tuple)) or len(rows)!=len(ids)
                or any(not isinstance(m,(types.Message,types.MessageService)) or m.id!=mid
                       or not route.belongs(m) for m,mid in zip(rows,ids))):
            raise TelyxError("moderation_message_scope_mismatch",effect_dispatched=False)
        return rows
    if route.peer.kind=="monoforum":
        # message_route already verified the native linked-broadcast role.
        if route.parent_id is None:
            raise TelyxError("native_moderation_right_unavailable",effect_dispatched=False)
    else:
        await permission()
    await selected(req.message_ids)

    async def invoke():
        # Revalidate the entire selection under the resource lock before
        # dispatch. The first batch is checked just below, after permission;
        # only the later batches need this additional upfront scope check.
        if len(req.message_ids)>MODERATION_BATCH_SIZE:
            await selected(req.message_ids[MODERATION_BATCH_SIZE:])
        removed=[]
        for start in range(0,len(req.message_ids),MODERATION_BATCH_SIZE):
            ids=req.message_ids[start:start+MODERATION_BATCH_SIZE]
            try:
                await permission()
                await selected(ids)
                route.authorize(authorize)
                if not removed:
                    # Mark only the first dispatch boundary. A later failure
                    # must retain the exact already-verified batch evidence.
                    progress({"stage":MODERATION_SUBMISSION_STAGE,
                              "batch_message_ids":ids,**route.fields()})
                response=await client.delete_messages(entity,ids,revoke=True)
            except Exception as exc:
                if removed:
                    raise native_readback_error("moderation_delete_incomplete",exc) from None
                raise
            try:
                check()
                if (not isinstance(response,(list,tuple)) or len(response)!=1
                        or not isinstance(response[0],types.messages.AffectedMessages)):
                    raise TelyxError("moderation_delete_acknowledgement_unconfirmed")
                progress({"stage":"moderation_delete_acknowledged","acknowledged_ids":removed+ids,
                          "deleted_message_ids":list(removed),**route.fields()})
                after=await client.get_messages(entity,ids=ids)
                check()
                if (not isinstance(after,(list,tuple)) or len(after)!=len(ids)
                        or any(m is not None and not (isinstance(m,types.MessageEmpty) and m.id==mid) for mid,m in zip(ids,after))):
                    raise TelyxError("moderation_delete_absence_unconfirmed")
                removed.extend(ids)
                route.authorize(authorize)
                progress({"stage":"moderation_delete_verified","deleted_message_ids":removed,**route.fields()})
            except Exception as exc:
                raise native_readback_error("moderation_delete_readback_unconfirmed",exc) from None
        return {"message_ids":removed,"absence_confirmed":True,"revoke":True,
                "basis":"native_admin_delete_readback",**route.fields()}
    return invoke
