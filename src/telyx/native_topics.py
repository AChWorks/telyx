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
from .native_dialogs import draft_projection,draft_matches
from .native_notifications import notification_projection,notification_patch,notification_ack_evidence
from .diagnostic import native_readback_error
from .message_content import native_entities,redact_projected_links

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


async def native_topic(client,entity,actor,topic_id,check):
    peer,input_peer=forum_context(entity,actor)
    response=await client(functions.messages.GetForumTopicsByIDRequest(input_peer,[topic_id]))
    check()
    if not isinstance(response,types.messages.ForumTopics):
        raise TelyxError("forum_topic_readback_unavailable")
    if len(response.topics)!=1 or response.topics[0].id!=topic_id:
        raise TelyxError("forum_topic_readback_unconfirmed")
    topic=response.topics[0]
    # Verify native identity before any projection or use.
    project_topic(topic,peer)
    return peer,topic


def topic_account_state(topic,peer,actor,*,method=None):
    if not isinstance(topic,types.ForumTopic) or topic.short:
        raise TelyxError("forum_topic_account_state_unavailable")
    result={}
    if method in (None,"topic_read_history"):
        result.update(read_inbox_max_id=topic.read_inbox_max_id,read_outbox_max_id=topic.read_outbox_max_id,
                      unread_mentions_count=topic.unread_mentions_count,
                      unread_reactions_count=topic.unread_reactions_count,
                      unread_poll_votes_count=topic.unread_poll_votes_count)
    if method in (None,"topic_notifications_set"):
        result.update(notification_projection(topic.notify_settings))
    if method in (None,"topic_draft_set"):
        result["draft"]=draft_projection(topic.draft,peer.marked_id,actor)
    return result


async def read_topic(client,entity,actor,topic_id,check,*,account_state=False):
    peer,topic=await native_topic(client,entity,actor,topic_id,check)
    result={"peer":asdict(peer),**project_topic(topic,peer),"basis":"native_forum_topic"}
    if account_state and result["state"]=="active":
        if topic.short:
            result["account_state_available"]=False
        else:
            result.update(topic_account_state(topic,peer,actor),account_state_available=True)
    return result


async def change_topic_account_state(client,entity,actor,req,method,check,authorize,progress):
    peer,input_peer=forum_context(entity,actor)
    observed_peer,topic=await native_topic(client,entity,actor,req.topic_id,check)
    if observed_peer.marked_id!=peer.marked_id or isinstance(topic,types.ForumTopicDeleted):
        raise TelyxError("forum_topic_deleted")
    if method=="topic_alerts_read":
        from .native_dialogs import clear_alerts
        before=topic_account_state(topic,peer,actor,method="topic_read_history")
        async def observe():
            after_peer,after_topic=await native_topic(client,entity,actor,req.topic_id,check)
            return topic_account_state(after_topic,after_peer,actor,method="topic_read_history")
        return redact_json({"peer":asdict(peer),"topic_id":req.topic_id,"state":"active",
                            "basis":"native_forum_topic",
                            **await clear_alerts(client,input_peer,req.kind,before,observe,check,authorize,
                                                 topic_id=req.topic_id)})
    before=topic_account_state(topic,peer,actor,method=method)
    authorize()
    if method=="topic_notifications_set":
        settings,matches=notification_patch(before,topic.notify_settings,req.notifications)
        native=functions.account.UpdateNotifySettingsRequest(
            types.InputNotifyForumTopic(input_peer,req.topic_id),settings)
    elif method=="topic_read_history":
        maximum=min(req.max_id,topic.top_message) if req.max_id is not None else topic.top_message
        native=functions.messages.ReadDiscussionRequest(input_peer,req.topic_id,maximum)
        def matches(actual):
            return actual["read_inbox_max_id"]>=maximum
    else:
        # For a non-General topic the root message is a routing anchor,
        # even when clearing a draft. Explicit replies are scoped as for send.
        reply=await topic_reply_header(client,entity,peer.marked_id,req.topic_id,req.reply_to,check)
        native=functions.messages.SaveDraftRequest(input_peer,req.text,reply_to=reply,
                    no_webpage=req.no_webpage,entities=native_entities(req.entities))
        def matches(actual):
            return draft_matches(actual["draft"],req,anchor=req.topic_id if req.topic_id!=1 else None)

    def evidence(snapshot,transition):
        result={"peer":asdict(peer),"topic_id":req.topic_id,"state":"active",
                "basis":"native_forum_topic","transition":transition}
        if method=="topic_notifications_set":
            result.update({k:snapshot[k] for k in ("notifications","notification_sound_fingerprints","notification_sounds")})
        elif method=="topic_draft_set":
            result["draft"]=snapshot["draft"]
        else:
            result.update(read_through=maximum,read_inbox_max_id=snapshot["read_inbox_max_id"])
        return redact_json(redact_projected_links(result))
    if matches(before):
        return evidence(before,"already_in_requested_state")
    check()
    authorize()
    ack=await client(native)
    try:
        check()
        if method=="topic_notifications_set":
            if ack is not True:
                raise TelyxError("notification_ack_unconfirmed")
            progress(notification_ack_evidence(before,req.notifications))
        after_peer,after_topic=await native_topic(client,entity,actor,req.topic_id,check)
        after=topic_account_state(after_topic,after_peer,actor,method=method)
        if not matches(after):
            raise TelyxError("forum_topic_effect_unconfirmed")
    except Exception as exc:
        raise native_readback_error("forum_topic_readback_unconfirmed",exc) from None
    return evidence(after,"requested_state_verified")


async def list_topics(client,entity,actor,req,check):
    peer,input_peer=forum_context(entity,actor)
    seen=set()
    rows=[]
    consumed=0
    end=req.offset+req.limit
    cursor=(None,0,0)
    def result(complete,next_offset=None,reason=None):
        return redact_json({"peer":asdict(peer),"topics":rows,"complete":complete,
                            "next_offset":next_offset,"reason":reason,
                            "basis":"native_forum_topics"})
    while True:
        size=min(_PAGE_SIZE,end-consumed)
        response=await client(functions.messages.GetForumTopicsRequest(
            input_peer,*cursor,size,q=req.query))
        check()
        if not isinstance(response,types.messages.ForumTopics):
            return result(False,reason="forum_topic_snapshot_unavailable")
        # Native forums can return more topics than the requested window.
        # Verify every returned identity, but expose only the logical page.
        # The next call scans from the beginning, so resume at the end of
        # the logical page, not after the extra unreturned rows.
        for item in response.topics:
            if item.id in seen:
                return result(False,reason="forum_topic_snapshot_incomplete")
            seen.add(item.id)
            value=project_topic(item,peer)
            if req.offset<=consumed<end:
                rows.append(value)
            consumed+=1
        if consumed>end:
            return result(False,end)
        if consumed>=response.count:
            return result(True)
        if not response.topics:
            return result(False,reason="forum_topic_snapshot_incomplete")
        if consumed==end:
            return result(False,end)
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
    if method in ("topic_notifications_set","topic_draft_set","topic_read_history","topic_alerts_read"):
        return await change_topic_account_state(client,entity,actor,req,method,check,authorize,progress)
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
        raise native_readback_error("forum_topic_readback_unconfirmed",exc) from None
    return redact_json({**after,"transition":"requested_state_verified"})


async def delete_next(client,native):
    # Earlier batches may already have deleted data; even a definitive
    # rejection of this request is not a rejection of the whole operation.
    try:
        return await client(native)
    except Exception as exc:
        raise TelyxError("forum_topic_delete_incomplete",error_type=type(exc).__name__) from None


def message_topic(message,marked_id):
    """Return a native forum thread identity, given an already verified forum."""
    if message.chat_id!=marked_id:
        raise TelyxError("forum_message_peer_mismatch")
    header=getattr(message,"reply_to",None)
    if isinstance(header,types.MessageReplyHeader) and header.forum_topic:
        if header.reply_to_peer_id is not None and peer_id(header.reply_to_peer_id)!=marked_id:
            raise TelyxError("forum_message_thread_unconfirmed")
        topic=header.reply_to_top_id or header.reply_to_msg_id
        if type(topic) is not int or topic<=0:
            raise TelyxError("forum_message_thread_unconfirmed")
        return topic
    if isinstance(message,types.MessageService) and isinstance(message.action,types.MessageActionTopicCreate):
        return message.id
    return 1


async def topic_reply(client,entity,actor,topic_id,reply_to,check):
    peer,input_peer=forum_context(entity,actor)
    topic=await read_topic(client,entity,actor,topic_id,check)
    if topic["state"]!="active":
        raise TelyxError("forum_topic_deleted")
    native=await topic_reply_header(client,entity,peer.marked_id,topic_id,reply_to,check)
    return peer,input_peer,native


async def topic_reply_header(client,entity,marked_id,topic_id,reply_to,check):
    if reply_to is not None and not (reply_to==topic_id and topic_id!=1):
        reply=await client.get_messages(entity,ids=reply_to)
        check()
        if (not isinstance(reply,types.Message) or reply.id!=reply_to
                or message_topic(reply,marked_id)!=topic_id):
            raise TelyxError("forum_reply_message_mismatch")
    if reply_to is None:
        return None if topic_id==1 else types.InputReplyToMessage(topic_id)
    return types.InputReplyToMessage(reply_to,
        top_msg_id=topic_id if topic_id!=1 and reply_to!=topic_id else None)


async def send_topic_message(client,entity,actor,req,check,authorize,progress,project,*,payload=False,file=False,suggested=None):
    from .message_content import (native_entities,verify_text,reply_context,native_preview,
                                  native_send_options,native_delivery_evidence)
    from .native_payload import native_media, verify_payload
    from .native_file_content import prepare_file,verify_file_content
    from .native_routing import message_route
    route=await message_route(client,entity,actor,req,check,authorize)
    peer,input_peer,reply=route.peer,route.input_peer,route.reply
    if suggested is not None and peer.kind!="monoforum":
        raise TelyxError("suggested_post_monoforum_required")
    prefix="forum" if route.topic_id is not None else "monoforum" if route.thread_peer_id is not None else "native"
    random_id=secrets.randbits(63) or 1
    options=native_send_options(req)
    if payload:
        request=functions.messages.SendMediaRequest(input_peer,native_media(req.payload),"",
            random_id=random_id,reply_to=reply,send_as=route.send_as,suggested_post=suggested,**options)
    elif file:
        media=await prepare_file(client,req,req,check,lambda:route.authorize(authorize))
        request=functions.messages.SendMediaRequest(input_peer,media,req.caption,
            random_id=random_id,reply_to=reply,entities=native_entities(req.entities),
            send_as=route.send_as,suggested_post=suggested,**options)
    else:
        flags,webpage=native_preview(getattr(req,"link_preview_options",None))
        arguments=dict(random_id=random_id,reply_to=reply,entities=native_entities(req.entities),
                       send_as=route.send_as,suggested_post=suggested,**options)
        if webpage is None:
            request=functions.messages.SendMessageRequest(input_peer,req.text,**arguments,**flags)
        else:
            flags.pop("no_webpage",None)
            request=functions.messages.SendMediaRequest(input_peer,webpage,req.text,**arguments,**flags)
    route.authorize(authorize)
    if route.fields():
        progress({"stage":prefix+"_message_prepared",**route.fields()})
    response=await client(request)
    try:
        check()
        if isinstance(response,types.UpdateShortSentMessage):
            mid=response.id
        elif isinstance(response,(types.Updates,types.UpdatesCombined)):
            ids=[u.id for u in response.updates if isinstance(u,types.UpdateMessageID)
                 and u.random_id==random_id]
            if len(ids)!=1:
                raise TelyxError(prefix+"_send_acknowledgement_unconfirmed")
            mid=ids[0]
        else:
            raise TelyxError(prefix+"_send_acknowledgement_unconfirmed")
        if type(mid) is not int or mid<=0:
            raise TelyxError(prefix+"_send_acknowledgement_unconfirmed")
        progress({"stage":prefix+"_message_acknowledged",**route.fields(),"message_id":mid})
        message=await client.get_messages(entity,ids=mid)
        check()
        if (not isinstance(message,types.Message) or message.id!=mid
                or not route.outgoing(message)):
            raise TelyxError(prefix+"_send_message_mismatch")
        verification={}
        if payload:
            if message.raw_text:
                raise TelyxError("unconfirmed_native_payload")
            verification=verify_payload(message.media,req.payload)
            if getattr(req,"button",None) is not None:
                verification["button_message_id"]=req.button.message_id
        elif file:
            verify_file_content(message,req,req,prefix+"_send_content_mismatch")
        else:
            verify_text(message,req,error_kind=prefix+"_send_content_mismatch")
        if suggested is not None:
            from .native_suggested import verify_proposal
            verification["suggested_post"]=verify_proposal(message,suggested)
        if req.reply_to is not None:
            context=reply_context(message,peer.marked_id)
            if (message.reply_to_msg_id!=req.reply_to or context is None or
                    not context["same_chat"]):
                raise TelyxError(prefix+"_send_reply_mismatch")
        verification.update(native_delivery_evidence(req,message,reply))
        route.authorize(authorize)
    except Exception as exc:
        raise TelyxError(prefix+"_send_readback_unconfirmed",error_type=type(exc).__name__,
            reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return {**project(message),**route.fields(),**verification}


async def history_topic(client,entity,actor,req,check,project):
    peer,_=forum_context(entity,actor)
    topic=await read_topic(client,entity,actor,req.topic_id,check)
    if topic["state"]!="active":
        raise TelyxError("forum_topic_deleted")
    # Native thread pagination is delegated to the installed SDK; verify
    # every message belongs to the exact selected thread.
    result=await client.get_messages(entity,limit=req.limit,offset_id=req.before_id or 0,
                                     reply_to=req.topic_id)
    check()
    rows=[]
    for message in result:
        if not isinstance(message,types.Message):
            if isinstance(message,types.MessageService) and message_topic(message,peer.marked_id)!=req.topic_id:
                raise TelyxError("forum_history_message_mismatch")
            continue
        if message.id<=0 or message_topic(message,peer.marked_id)!=req.topic_id:
            raise TelyxError("forum_history_message_mismatch")
        rows.append({**project(message),"topic_id":req.topic_id})
    return rows
