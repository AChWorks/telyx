# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native forum-topic operations with scoped identities and durable readback."""
from dataclasses import asdict
import secrets

from telethon import errors, functions, types, utils

from .bot_api import redact_json
from .config import TelyxError
from .native_chats import chat_context
from .peers import peer_id, describe_peer

# Native paging window, not a limit on total discoverable topics.
_PAGE_SIZE = 100


def forum_context(entity,actor):
    peer=describe_peer(entity,actor_id=actor)
    # A forum-enabled bot's private conversation is also a native forum.
    # Do not gate on a cached forum flag; let the provider decide eligibility.
    if peer.kind=="bot" and peer.representation=="full":
        try:
            return peer,utils.get_input_peer(entity)
        except (TypeError,ValueError):
            raise TelyxError("forum_peer_reference_unavailable") from None
    peer,input_peer,channel=chat_context(entity,actor)
    if channel is None:
        raise TelyxError("forum_peer_required")
    return peer,input_peer


def project_topic(topic,peer):
    if isinstance(topic,types.ForumTopicDeleted):
        return {"topic_id":topic.id,"state":"deleted"}
    if not isinstance(topic,types.ForumTopic) or peer_id(topic.peer)!=peer.marked_id:
        raise TelyxError("forum_topic_identity_mismatch")
    return {"topic_id":topic.id,"state":"active","title":topic.title,
            "icon_color":topic.icon_color,"icon_emoji_id":topic.icon_emoji_id or 0,
            "closed":bool(topic.closed),"hidden":bool(topic.hidden),"pinned":bool(topic.pinned),
            "top_message_id":topic.top_message,"unread_count":topic.unread_count,
            "created_at":topic.date.isoformat() if topic.date else None}


async def read_topic(client,entity,actor,topic_id,check):
    peer,input_peer=forum_context(entity,actor)
    response=await client(functions.messages.GetForumTopicsByIDRequest(input_peer,[topic_id]))
    check()
    if not isinstance(response,types.messages.ForumTopics):
        raise TelyxError("forum_topic_readback_unavailable")
    if len(response.topics)!=1 or response.topics[0].id!=topic_id:
        raise TelyxError("forum_topic_readback_unconfirmed")
    return {"peer":asdict(peer),**project_topic(response.topics[0],peer),
            "basis":"native_forum_topic"}


async def list_topics(client,entity,actor,req,check):
    peer,input_peer=forum_context(entity,actor)
    seen=set()
    rows=[]
    consumed=0
    cursor=(None,0,0)
    def result(complete,next_offset=None,reason=None):
        return redact_json({"peer":asdict(peer),"topics":rows,"complete":complete,
                            "next_offset":next_offset,"reason":reason,
                            "basis":"native_forum_topics"})
    while True:
        size=min(_PAGE_SIZE,req.offset+req.limit-consumed)
        response=await client(functions.messages.GetForumTopicsRequest(
            input_peer,*cursor,size,q=req.query))
        check()
        if not isinstance(response,types.messages.ForumTopics):
            return result(False,reason="forum_topic_snapshot_unavailable")
        if len(response.topics)>size:
            raise TelyxError("forum_topic_page_unconfirmed")
        for item in response.topics:
            if item.id in seen:
                return result(False,reason="forum_topic_snapshot_incomplete")
            seen.add(item.id)
            value=project_topic(item,peer)
            if consumed>=req.offset:
                rows.append(value)
            consumed+=1
        if consumed>=response.count:
            return result(True)
        if not response.topics:
            return result(False,reason="forum_topic_snapshot_incomplete")
        if consumed>=req.offset+req.limit:
            return result(False,consumed)
        last=response.topics[-1]
        if not isinstance(last,types.ForumTopic):
            return result(False,reason="forum_topic_cursor_unavailable")
        if response.order_by_create_date:
            date=last.date
        else:
            matches=[m for m in response.messages
                     if isinstance(m,(types.Message,types.MessageService))
                     and m.id==last.top_message and peer_id(m.peer_id)==peer.marked_id]
            if len(matches)!=1:
                return result(False,reason="forum_topic_cursor_unavailable")
            date=matches[0].date
        if date is None:
            return result(False,reason="forum_topic_cursor_unavailable")
        next_cursor=(date,last.top_message,last.id)
        if next_cursor==cursor:
            return result(False,reason="forum_topic_cursor_unavailable")
        cursor=next_cursor


async def change_topic(client,entity,actor,req,method,check,authorize,progress):
    peer,input_peer=forum_context(entity,actor)
    check()
    authorize()
    if method=="topic_create":
        random_id=secrets.randbits(63)
        native=functions.messages.CreateForumTopicRequest(
            input_peer,req.title,icon_color=req.icon_color,
            icon_emoji_id=req.icon_emoji_id,random_id=random_id)
        response=await client(native)
        try:
            check()
            if not isinstance(response,(types.Updates,types.UpdatesCombined)):
                raise TelyxError("forum_topic_acknowledgement_unconfirmed")
            ids={u.id for u in response.updates if isinstance(u,types.UpdateMessageID)
                 and u.random_id==random_id}
            candidates={u.message.id for u in response.updates
                        if isinstance(u,(types.UpdateNewChannelMessage,types.UpdateNewMessage))
                        and isinstance(u.message,types.MessageService)
                        and peer_id(u.message.peer_id)==peer.marked_id
                        and isinstance(u.message.action,types.MessageActionTopicCreate)
                        and u.message.action.title==req.title}
            # The random-ID mapping itself is a provider correlation;
            # the subsequent exact topic readback does not require that
            # every acknowledgement also carry the service message.
            if len(ids)!=1 or (candidates and not ids.issubset(candidates)):
                raise TelyxError("forum_topic_acknowledgement_unconfirmed")
            topic_id=ids.pop()
            progress({"stage":"forum_topic_created_acknowledgement","topic_id":topic_id})
            after=await read_topic(client,entity,actor,topic_id,check)
            expected={"title":req.title}
            for name in ("icon_color","icon_emoji_id"):
                if getattr(req,name) is not None:
                    expected[name]=getattr(req,name)
            if after["state"]!="active" or any(after[k]!=v for k,v in expected.items()):
                raise TelyxError("forum_topic_effect_unconfirmed")
        except Exception as exc:
            raise TelyxError("forum_topic_creation_readback_unconfirmed",
                             error_type=type(exc).__name__,
                             reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
        return redact_json({**after,"transition":"created_and_verified"})

    before=await read_topic(client,entity,actor,req.topic_id,check)
    authorize()
    if before["state"]=="deleted":
        if method=="topic_delete":
            return {**before,"transition":"already_in_requested_state"}
        raise TelyxError("forum_topic_deleted")
    if method=="topic_delete":
        native=functions.messages.DeleteTopicHistoryRequest(input_peer,req.topic_id)
        # AffectedHistory can require further batches. Each successful
        # response has a provider cursor; do not replay a failed request.
        seen_progress=set()
        while True:
            response=await client(native) if not seen_progress else await delete_next(client,native)
            try:
                check()
                if (not isinstance(response,types.messages.AffectedHistory)
                        or response.offset<0):
                    raise TelyxError("forum_topic_delete_acknowledgement_unconfirmed")
                progress({"stage":"forum_topic_delete_acknowledged","topic_id":req.topic_id,
                          "remaining_offset":response.offset,"pts":response.pts})
                if not response.offset:
                    break
                marker=(response.pts,response.offset)
                if marker in seen_progress:
                    raise TelyxError("forum_topic_delete_no_progress")
                seen_progress.add(marker)
                authorize()
            except Exception as exc:
                raise TelyxError("forum_topic_delete_incomplete",
                                 error_type=type(exc).__name__,
                                 reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
        expected={"state":"deleted"}
    else:
        if method=="topic_pin":
            expected={"pinned":req.pinned}
            requests=[(expected,functions.messages.UpdatePinnedForumTopicRequest(
                input_peer,req.topic_id,req.pinned))]
        else:
            expected={name:getattr(req,name) for name in ("title","icon_emoji_id","closed","hidden")
                      if getattr(req,name) is not None}
            # Telegram requires close/reopen to be a standalone native call.
            # Handle this within one caller operation instead of imposing
            # separate manual operations. Hidden is native General-only.
            if "hidden" in expected and req.topic_id!=1:
                raise TelyxError("forum_topic_hidden_general_only")
            patch={k:v for k,v in expected.items() if k!="closed" and before[k]!=v}
            requests=[]
            if patch:
                requests.append((patch,functions.messages.EditForumTopicRequest(input_peer,req.topic_id,**patch)))
            if "closed" in expected and before["closed"]!=expected["closed"]:
                close={"closed":expected["closed"]}
                requests.append((close,functions.messages.EditForumTopicRequest(input_peer,req.topic_id,**close)))
        if all(before[k]==v for k,v in expected.items()):
            return redact_json({**before,"transition":"already_in_requested_state"})
        applied=[]
        for fields,native in requests:
            try:
                check()
                authorize()
                await client(native)
            except errors.RPCError as exc:
                # Installed Telethon may not yet have a named class for
                # this new provider error; exact code, not guessed text.
                if exc.message!="TOPIC_NOT_MODIFIED":
                    if applied:
                        raise TelyxError("forum_topic_edit_incomplete",
                                         error_type=type(exc).__name__) from None
                    raise
            except Exception as exc:
                if applied:
                    raise TelyxError("forum_topic_edit_incomplete",
                                     error_type=type(exc).__name__) from None
                raise
            try:
                check()
                actual=await read_topic(client,entity,actor,req.topic_id,check)
                if any(actual.get(k)!=v for k,v in fields.items()):
                    raise TelyxError("forum_topic_effect_unconfirmed")
                applied.extend(fields)
                progress({"stage":"forum_topic_fields_verified","topic_id":req.topic_id,
                          "fields":applied})
            except Exception as exc:
                raise TelyxError("forum_topic_readback_unconfirmed",error_type=type(exc).__name__,
                                 reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    try:
        check()
        after=await read_topic(client,entity,actor,req.topic_id,check) if method=="topic_delete" else actual
        if any(after.get(k)!=v for k,v in expected.items()):
            raise TelyxError("forum_topic_effect_unconfirmed")
    except Exception as exc:
        raise TelyxError("forum_topic_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return redact_json({**after,"transition":"requested_state_verified"})


async def delete_next(client,native):
    # Earlier batches may already have deleted data; even a definitive
    # rejection of this request is not a rejection of the whole operation.
    try:
        return await client(native)
    except Exception as exc:
        raise TelyxError("forum_topic_delete_incomplete",error_type=type(exc).__name__) from None
