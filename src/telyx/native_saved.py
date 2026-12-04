# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native Saved Messages buckets and reaction tags, separate from Monoforum."""
from telethon import functions, types

from .bot_api import redact_json
from .config import TelyxError
from .diagnostic import native_readback_error
from .native_updates import reaction_summary
from .peers import peer_id
from .values import digest

SAVED_READS = {"saved_dialogs_list", "saved_dialog_read", "saved_history", "saved_search",
               "saved_tags_read", "saved_tag_recommendations"}
SAVED_MUTATIONS = {"saved_dialog_pin", "saved_dialog_order", "saved_dialog_clear",
                   "saved_tag_title_set", "saved_message_tags_set"}
DIALOG_PAGES=(types.messages.SavedDialogs,types.messages.SavedDialogsSlice)
MESSAGE_PAGES=(types.messages.Messages,types.messages.MessagesSlice)
# Official Saved Messages schema's anonymous-source bucket. Not an original
# user identity or a guessed access hash. Resolve native reference as usual.
ANONYMOUS_SOURCE=2666000
PAGE_SIZE=100


def saved_source(message,actor):
    if not isinstance(message,(types.Message,types.MessageService)) or peer_id(message.peer_id)!=actor:
        raise TelyxError("saved_message_parent_mismatch")
    native=getattr(message,"saved_peer_id",None)
    if native is not None:
        return peer_id(native),"native_saved_peer"
    # Telegram documents this fallback for pre-layer-170 cached messages.
    # Also covers ordinary direct-to-self messages without an explicit field.
    header=getattr(message,"fwd_from",None)
    if isinstance(header,types.MessageFwdHeader):
        if header.saved_from_peer is not None:
            return peer_id(header.saved_from_peer),"legacy_saved_from_peer"
        if header.from_id is None and header.from_name is not None:
            return ANONYMOUS_SOURCE,"legacy_anonymous_source"
    return actor,"self_or_legacy_saved_message"


async def reference(client,actor,mid,check):
    if mid==actor:
        return types.InputPeerSelf()
    try:
        value=await client.get_input_entity(mid)
    except (ValueError,TypeError):
        raise TelyxError("saved_peer_reference_unavailable") from None
    check()
    if isinstance(value,types.InputPeerSelf) or peer_id(value)!=mid:
        raise TelyxError("saved_peer_reference_mismatch")
    return value


def dialog_rows(response,actor):
    if not isinstance(response,DIALOG_PAGES):
        raise TelyxError("saved_dialog_snapshot_unavailable")
    rows=[]
    seen=set()
    for row in response.dialogs:
        if not isinstance(row,types.SavedDialog) or type(row.top_message) is not int or row.top_message<=0:
            raise TelyxError("saved_dialog_identity_unconfirmed")
        mid=peer_id(row.peer)
        if mid in seen:
            raise TelyxError("saved_dialog_identity_unconfirmed")
        seen.add(mid)
        rows.append({"marked_id":mid,"saved_peer_id":mid,"top_message_id":row.top_message,
                     "pinned":bool(row.pinned),
                     "source_kind":"self" if mid==actor else "anonymous" if mid==ANONYMOUS_SOURCE else "peer"})
    if isinstance(response,types.messages.SavedDialogsSlice) and (
            type(response.count) is not int or response.count<len(rows)):
        raise TelyxError("saved_dialog_count_unconfirmed")
    return rows


async def pinned_snapshot(client,actor,check):
    response=await client(functions.messages.GetPinnedSavedDialogsRequest())
    check()
    rows=dialog_rows(response,actor)
    if any(not row["pinned"] for row in rows):
        raise TelyxError("saved_pinned_inventory_unconfirmed")
    complete=isinstance(response,types.messages.SavedDialogs) or response.count==len(rows)
    return rows,complete


async def list_dialogs(client,actor,req,check):
    pinned,complete=await pinned_snapshot(client,actor,check)
    end=req.offset+req.limit
    def result(rows,finished,reason=None,next_offset=None):
        return {"peers":rows[req.offset:end],"complete":finished,
                "reason":reason,"next_offset":next_offset,"basis":"native_saved_dialogs",
                "pinned_only":req.pinned_only}
    if not complete:
        return result(pinned,False,"saved_pinned_inventory_incomplete",end if end<len(pinned) else None)
    if req.pinned_only:
        return result(pinned,end>=len(pinned),next_offset=end if end<len(pinned) else None)
    # Pinned order is separate from timestamp order. Do not start the
    # unpinned cursor at a pinned message's arbitrary old date.
    rows=list(pinned)
    if len(rows)>=end:
        return result(rows,False,next_offset=end)
    seen={row["marked_id"] for row in rows}
    cursor=(None,0,types.InputPeerEmpty())
    unpinned_count=0
    total=None
    while len(rows)<end:
        size=min(PAGE_SIZE,end-len(rows))
        response=await client(functions.messages.GetSavedDialogsRequest(
            *cursor,size,0,exclude_pinned=True))
        check()
        page=dialog_rows(response,actor)
        if len(page)>size or any(row["pinned"] or row["marked_id"] in seen for row in page):
            return result(rows,False,"saved_dialog_pagination_changed")
        if isinstance(response,types.messages.SavedDialogsSlice):
            if (total is not None and response.count!=total) or response.count<unpinned_count+len(page):
                return result(rows,False,"saved_dialog_pagination_changed")
            total=response.count
        rows.extend(page)
        seen.update(row["marked_id"] for row in page)
        unpinned_count+=len(page)
        if isinstance(response,types.messages.SavedDialogs) or unpinned_count==total:
            return result(rows,True)
        if not page:
            return result(rows,False,"saved_dialog_page_incomplete")
        if len(rows)>=end:
            return result(rows,False,next_offset=len(rows))
        last=page[-1]
        matches=[msg for msg in response.messages
                 if isinstance(msg,(types.Message,types.MessageService))
                 and msg.id==last["top_message_id"]]
        if len(matches)!=1 or matches[0].date is None:
            return result(rows,False,"saved_dialog_cursor_unavailable")
        source,_=saved_source(matches[0],actor)
        if source!=last["marked_id"]:
            raise TelyxError("saved_dialog_cursor_identity_mismatch")
        offset_peer=await reference(client,actor,source,check)
        cursor=(matches[0].date,last["top_message_id"],offset_peer)
    return result(rows,False,next_offset=len(rows))


async def dialog_snapshot(client,actor,mid,subject,check):
    response=await client(functions.messages.GetSavedDialogsByIDRequest([subject]))
    check()
    rows=dialog_rows(response,actor)
    if len(rows)>1 or (rows and rows[0]["marked_id"]!=mid):
        raise TelyxError("saved_dialog_identity_mismatch")
    if isinstance(response,types.messages.SavedDialogsSlice) and response.count!=len(rows):
        raise TelyxError("saved_dialog_snapshot_incomplete")
    return rows[0] if rows else None


def native_tag(choice):
    return (types.ReactionEmoji(choice.emoji) if choice.kind=="emoji"
            else types.ReactionCustomEmoji(choice.document_id))


def tag_key(value):
    return value["kind"],value.get("emoji"),value.get("document_id")


def tag_state(message):
    native=message.reactions
    if native is None:
        return {"mode":"none","complete":True,"tags":[]}
    if not isinstance(native,types.MessageReactions):
        return {"mode":"unknown","complete":False,"tags":[]}
    values=[]
    seen=set()
    complete=not bool(native.min)
    for row in native.results:
        if not isinstance(row,types.ReactionCount):
            complete=False
            continue
        value=reaction_summary(row.reaction)
        key=tag_key(value)
        if key in seen or value["kind"] not in ("emoji","custom_emoji") or row.count<=0:
            complete=False
        seen.add(key)
        values.append(value)
    if not native.reactions_as_tags and values:
        return {"mode":"legacy_reactions","complete":complete,"tags":[],"legacy_reactions":values}
    return {"mode":"tags" if native.reactions_as_tags else "none",
            "complete":complete,"tags":values}


def history_request(subject,before,size,*,max_id=0):
    return functions.messages.GetSavedHistoryRequest(subject,before,None,0,size,max_id,0,0)


async def history(client,actor,req,subject,method,check,project):
    from .native_interactions import FILTERS
    mid=req.saved_peer_id
    cursor=req.before_id or 0
    seen=set()
    rows=[]
    consumed=0
    requested={tag_key(reaction_summary(native_tag(tag))) for tag in req.tags} if method=="saved_search" else set()
    def result(complete,reason=None):
        return {"marked_id":mid,"saved_peer_id":mid,"messages":rows,"complete":complete,
                "reason":reason,"next_before_id":cursor if seen and not complete else None,
                "basis":"native_saved_search" if method=="saved_search" else "native_saved_history"}
    while consumed<req.limit:
        size=min(PAGE_SIZE,req.limit-consumed)
        request=(functions.messages.SearchRequest(types.InputPeerSelf(),req.query,FILTERS[req.filter](),
                 None,None,cursor,0,size,0,0,0,saved_peer_id=subject,
                 saved_reaction=[native_tag(tag) for tag in req.tags] or None)
                 if method=="saved_search" else history_request(subject,cursor,size))
        response=await client(request)
        check()
        if not isinstance(response,MESSAGE_PAGES):
            raise TelyxError("saved_history_snapshot_unavailable")
        if len(response.messages)>size:
            raise TelyxError("saved_history_page_unconfirmed")
        ids=[]
        partial=False
        for msg in response.messages:
            if isinstance(msg,types.MessageEmpty):
                if msg.peer_id is not None and peer_id(msg.peer_id)!=actor:
                    raise TelyxError("saved_message_parent_mismatch")
                partial=True
                continue
            source,basis=saved_source(msg,actor)
            if source!=mid or type(msg.id) is not int or msg.id<=0 or msg.id in seen or (cursor and msg.id>=cursor):
                raise TelyxError("saved_message_scope_mismatch")
            seen.add(msg.id)
            ids.append(msg.id)
            consumed+=1
            if isinstance(msg,types.Message):
                item={**project(msg),"tag_state":tag_state(msg)}
            else:
                item={"message_id":msg.id,"service_action":type(msg.action).__name__}
            if requested:
                state=item.get("tag_state")
                if state is None or not state["complete"]:
                    item["tag_filter_evidence"]="provider_filter_only"
                else:
                    observed={tag_key(tag) for tag in state["tags"]}
                    matched=requested & observed
                    if state["mode"]!="tags" or not matched:
                        raise TelyxError("saved_search_tag_mismatch")
                    item["tag_filter_evidence"]="all_requested_present" if matched==requested else "some_requested_present"
            rows.append({**item,"saved_peer_id":mid,"saved_source_basis":basis})
        if ids:
            cursor=min(ids)
        if partial:
            return result(False,"saved_history_page_partial")
        if isinstance(response,types.messages.Messages) or (
                not response.messages and response.count==0 and not response.inexact):
            return result(True)
        if not ids:
            return result(False,"saved_history_page_incomplete")
    return result(False)


async def read_tags(client,subject,check):
    response=await client(functions.messages.GetSavedReactionTagsRequest(0,peer=subject))
    check()
    if isinstance(response,types.messages.SavedReactionTagsNotModified):
        # An empty server inventory may itself have hash zero. We have no
        # cached snapshot; ask with a different hash, never infer emptiness.
        response=await client(functions.messages.GetSavedReactionTagsRequest(1,peer=subject))
        check()
    if not isinstance(response,types.messages.SavedReactionTags):
        raise TelyxError("saved_tag_inventory_unavailable")
    seen=set()
    rows=[]
    complete=True
    for row in response.tags:
        if not isinstance(row,types.SavedReactionTag) or type(row.count) is not int or row.count<0:
            raise TelyxError("saved_tag_identity_unconfirmed")
        value=reaction_summary(row.reaction)
        key=tag_key(value)
        if key in seen:
            raise TelyxError("saved_tag_identity_unconfirmed")
        seen.add(key)
        complete=complete and value["kind"] in ("emoji","custom_emoji")
        rows.append({"reaction":value,"count":row.count,"title":row.title or None})
    return {"tags":rows,"complete":complete,"basis":"native_saved_reaction_tags"}


async def read_recommendations(client,check):
    response=await client(functions.messages.GetDefaultTagReactionsRequest(0))
    check()
    if not isinstance(response,types.messages.Reactions):
        raise TelyxError("saved_tag_recommendations_unavailable")
    values=[reaction_summary(item) for item in response.reactions]
    return {"reactions":values,"complete":all(v["kind"] in ("emoji","custom_emoji") for v in values),
            "basis":"native_default_tag_reactions"}


async def read_saved(client,actor,req,method,check,project):
    if method=="saved_dialogs_list":
        return await list_dialogs(client,actor,req,check)
    if method=="saved_tag_recommendations":
        return await read_recommendations(client,check)
    mid=req.saved_peer_id
    subject=await reference(client,actor,mid,check) if mid is not None else None
    if method=="saved_tags_read":
        return redact_json({**await read_tags(client,subject,check),
                            **({"marked_id":mid,"saved_peer_id":mid} if mid is not None else {})})
    if method=="saved_dialog_read":
        row=await dialog_snapshot(client,actor,mid,subject,check)
        return {"marked_id":mid,"saved_peer_id":mid,"present":row is not None,
                "dialog":row,"basis":"native_saved_dialog"}
    if method in ("saved_history","saved_search"):
        return redact_json(await history(client,actor,req,subject,method,check,project))
    raise TelyxError("unknown_saved_message_action")


async def change_pin(client,actor,req,subject,check,authorize,progress):
    mid=req.saved_peer_id
    before=await dialog_snapshot(client,actor,mid,subject,check)
    if before is None:
        raise TelyxError("saved_dialog_not_present")
    authorize(mid)
    if before["pinned"]==req.pinned:
        return {**before,"transition":"already_in_requested_state"}
    check()
    ack=await client(functions.messages.ToggleSavedDialogPinRequest(types.InputDialogPeer(subject),pinned=req.pinned))
    try:
        check()
        if ack is not True:
            raise TelyxError("saved_pin_ack_unconfirmed")
        progress({"stage":"saved_pin_ack","affected_peer_ids":[mid],"pinned":req.pinned})
        after=await dialog_snapshot(client,actor,mid,subject,check)
        if after is None or after["pinned"]!=req.pinned:
            raise TelyxError("saved_pin_effect_unconfirmed")
        authorize(mid)
    except Exception as exc:
        raise native_readback_error("saved_pin_readback_unconfirmed",exc) from None
    return {**after,"transition":"requested_state_verified"}


async def change_order(client,actor,req,check,authorize,progress):
    rows,complete=await pinned_snapshot(client,actor,check)
    before=[row["marked_id"] for row in rows]
    if not complete:
        raise TelyxError("saved_pinned_inventory_incomplete")
    affected=sorted(set(before)|set(req.peer_ids))
    for mid in affected:
        authorize(mid)
    if set(before)!=set(req.peer_ids):
        raise TelyxError("saved_order_requires_current_pinned_inventory")
    result={"peer_ids":list(req.peer_ids),"affected_peer_ids":affected,"basis":"native_saved_pinned_order"}
    if before==req.peer_ids:
        return {**result,"transition":"already_in_requested_state"}
    refs=[types.InputDialogPeer(await reference(client,actor,mid,check)) for mid in req.peer_ids]
    for mid in affected:
        authorize(mid)
    check()
    ack=await client(functions.messages.ReorderPinnedSavedDialogsRequest(refs,force=False))
    try:
        check()
        if ack is not True:
            raise TelyxError("saved_order_ack_unconfirmed")
        progress({"stage":"saved_order_ack","affected_peer_ids":affected,"prior_order":before})
        rows,complete=await pinned_snapshot(client,actor,check)
        if not complete or [row["marked_id"] for row in rows]!=req.peer_ids:
            raise TelyxError("saved_order_effect_unconfirmed")
        for mid in affected:
            authorize(mid)
    except Exception as exc:
        raise native_readback_error("saved_order_readback_unconfirmed",exc) from None
    return {**result,"transition":"requested_state_verified"}


async def bounded_present(client,actor,mid,subject,bound,check):
    # max_id is exclusive; handle the native signed int maximum without
    # overflow. At that maximum every valid positive message ID is in range.
    response=await client(history_request(subject,0,1,max_id=bound+1 if bound<2**31-1 else 0))
    check()
    if not isinstance(response,MESSAGE_PAGES):
        raise TelyxError("saved_clear_readback_unavailable")
    if len(response.messages)>1:
        raise TelyxError("saved_clear_readback_unavailable")
    if response.messages:
        msg=response.messages[0]
        if isinstance(msg,types.MessageEmpty):
            raise TelyxError("saved_clear_readback_incomplete")
        source,_=saved_source(msg,actor)
        if source!=mid or not 0<msg.id<=bound:
            raise TelyxError("saved_clear_readback_scope_mismatch")
        return True
    if isinstance(response,types.messages.Messages) or (response.count==0 and not response.inexact):
        return False
    raise TelyxError("saved_clear_readback_incomplete")


async def clear_dialog(client,actor,req,subject,check,authorize,progress):
    mid=req.saved_peer_id
    before=await dialog_snapshot(client,actor,mid,subject,check)
    # Anchor to the current top message; a later arrival must not become
    # part of this logical effect. Never pass a native unbounded zero.
    bound=min(req.max_id,before["top_message_id"]) if before and req.max_id is not None else (
        before["top_message_id"] if before else 0)
    result={"marked_id":mid,"saved_peer_id":mid,"max_id":bound,"basis":"native_saved_history_clear"}
    authorize(mid)
    if not bound or not await bounded_present(client,actor,mid,subject,bound,check):
        return {**result,"transition":"already_in_requested_state","absence_confirmed":True}
    pages=0
    seen=set()
    progress({"stage":"saved_clear_intent","affected_peer_ids":[mid],"max_id":bound})
    try:
        while True:
            authorize(mid)
            check()
            ack=await client(functions.messages.DeleteSavedHistoryRequest(subject,bound))
            check()
            if not isinstance(ack,types.messages.AffectedHistory) or ack.offset<0:
                raise TelyxError("saved_clear_ack_unconfirmed")
            pages+=1
            progress({"stage":"saved_clear_ack","affected_peer_ids":[mid],"max_id":bound,
                      "acknowledged_pages":pages,"native_offset":ack.offset})
            if ack.offset==0:
                break
            key=(ack.pts,ack.offset)
            if key in seen:
                raise TelyxError("saved_clear_continuation_unconfirmed")
            seen.add(key)
        if await bounded_present(client,actor,mid,subject,bound,check):
            raise TelyxError("saved_clear_effect_unconfirmed")
        authorize(mid)
    except Exception as exc:
        if not pages:
            raise
        raise native_readback_error("saved_clear_readback_unconfirmed",exc) from None
    return {**result,"acknowledged_pages":pages,"absence_confirmed":True,
            "transition":"requested_state_verified"}


async def change_tag_title(client,req,check,authorize,progress):
    reaction=native_tag(req.reaction)
    value=reaction_summary(reaction)
    desired=req.title or None
    def selected(snapshot):
        row=next((row for row in snapshot["tags"] if row["reaction"]==value),None)
        if row is None and not snapshot["complete"]:
            raise TelyxError("saved_tag_inventory_incomplete")
        return row
    prior=selected(await read_tags(client,None,check))
    result={"reaction":value,"title_sha256":digest(desired),"title_present":desired is not None,
            "basis":"native_saved_reaction_tag_title"}
    authorize(None)
    if (prior or {}).get("title")==desired:
        return {**result,"transition":"already_in_requested_state"}
    check()
    ack=await client(functions.messages.UpdateSavedReactionTagRequest(reaction,title=desired))
    try:
        check()
        if ack is not True:
            raise TelyxError("saved_tag_title_ack_unconfirmed")
        progress({"stage":"saved_tag_title_ack","reaction":value,"title_sha256":digest(desired)})
        after=selected(await read_tags(client,None,check))
        if (after or {}).get("title")!=desired:
            raise TelyxError("saved_tag_title_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise native_readback_error("saved_tag_title_readback_unconfirmed",exc) from None
    return {**result,"transition":"requested_state_verified"}


async def exact_saved_message(client,actor,req,check):
    response=await client(functions.messages.GetMessagesRequest([types.InputMessageID(req.message_id)]))
    check()
    if not isinstance(response,MESSAGE_PAGES) or len(response.messages)!=1:
        raise TelyxError("saved_message_readback_unavailable")
    message=response.messages[0]
    if not isinstance(message,types.Message) or isinstance(message,types.MessageEmpty) or message.id!=req.message_id:
        raise TelyxError("saved_message_scope_mismatch")
    source,_=saved_source(message,actor)
    if source!=req.saved_peer_id:
        raise TelyxError("saved_message_scope_mismatch")
    return message


async def change_message_tags(client,actor,req,check,authorize,progress):
    mid=req.saved_peer_id
    before=tag_state(await exact_saved_message(client,actor,req,check))
    if not before["complete"]:
        raise TelyxError("saved_message_tags_incomplete")
    if before["mode"]=="legacy_reactions":
        # Provider requires explicit clearing of old ordinary reactions first.
        # Do not implicitly remove legacy reactions while changing tags.
        raise TelyxError("saved_legacy_reactions_present")
    values=[native_tag(tag) for tag in req.tags]
    desired={tag_key(reaction_summary(value)) for value in values}
    def matches(state):
        return (state["complete"] and state["mode"] in ("none","tags") and
                (not desired or state["mode"]=="tags") and
                {tag_key(row) for row in state["tags"]}==desired)
    result={"marked_id":mid,"saved_peer_id":mid,"message_id":req.message_id,
            "basis":"native_saved_message_tags"}
    authorize(mid)
    if matches(before):
        return {**result,"tag_state":before,"transition":"already_in_requested_state"}
    check()
    ack=await client(functions.messages.SendReactionRequest(types.InputPeerSelf(),req.message_id,reaction=values))
    try:
        check()
        if not isinstance(ack,(types.Updates,types.UpdatesCombined,types.UpdateShort,types.UpdatesTooLong)):
            raise TelyxError("saved_message_tags_ack_unconfirmed")
        progress({"stage":"saved_message_tags_ack","affected_peer_ids":[mid],"message_id":req.message_id})
        after=tag_state(await exact_saved_message(client,actor,req,check))
        if not matches(after):
            raise TelyxError("saved_message_tags_effect_unconfirmed")
        authorize(mid)
    except Exception as exc:
        raise native_readback_error("saved_message_tags_readback_unconfirmed",exc) from None
    return {**result,"tag_state":after,"transition":"requested_state_verified"}


async def change_saved(client,actor,req,method,check,authorize,progress):
    if method=="saved_dialog_order":
        return await change_order(client,actor,req,check,authorize,progress)
    if method=="saved_tag_title_set":
        return await change_tag_title(client,req,check,authorize,progress)
    mid=req.saved_peer_id
    authorize(mid)
    if method=="saved_message_tags_set":
        return await change_message_tags(client,actor,req,check,authorize,progress)
    subject=await reference(client,actor,mid,check)
    if method=="saved_dialog_pin":
        return await change_pin(client,actor,req,subject,check,authorize,progress)
    if method=="saved_dialog_clear":
        return await clear_dialog(client,actor,req,subject,check,authorize,progress)
    raise TelyxError("unknown_saved_message_action")
