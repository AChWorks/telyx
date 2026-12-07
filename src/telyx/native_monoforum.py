# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native direct channel messages: user-peer threads, not forum message IDs."""
from dataclasses import asdict
from telethon import errors,functions,types,utils

from .bot_api import redact_json
from .config import TelyxError
from .native_chats import chat_context,full_chat,linked_channel_id
from .native_participants import subject_reference
from .peers import peer_id,describe_peer
from .native_dialogs import draft_projection,draft_matches,read_dialog,clear_alerts
from .message_content import native_entities,redact_projected_links

_PAGE_SIZE=100


def price(native,entity):
    # Full channel metadata reports the configured price, not the cost
    # applicable to this particular actor (who may be exempt).
    amount=native.send_paid_messages_stars
    if amount is None:
        amount=entity.send_paid_messages_stars
    if amount is not None and (type(amount) is not int or amount<0):
        raise TelyxError("direct_messages_price_unconfirmed")
    return amount or 0


async def direct_state(client,broadcast,actor,check,*,progress=None):
    parent,actual,_=await full_chat(client,broadcast,actor,check)
    if parent.kind!="broadcast":
        raise TelyxError("direct_messages_broadcast_required")
    enabled=bool(actual.broadcast_messages_allowed)
    if not enabled:
        return parent,actual,{"enabled":False,"price_stars":None,"monoforum_marked_id":None}
    mid=linked_channel_id(actual.linked_monoforum_id)
    if mid is None:
        raise TelyxError("direct_messages_link_unconfirmed")
    if progress is not None:
        progress({"stage":"direct_messages_parent_link","monoforum_marked_id":mid})
    entity=await client.get_entity(mid)
    check()
    if peer_id(entity)!=mid:
        raise TelyxError("direct_messages_link_identity_mismatch")
    mono,observed,native=await full_chat(client,entity,actor,check,allow_monoforum=True)
    if mono.kind!="monoforum" or linked_channel_id(observed.linked_monoforum_id)!=parent.marked_id:
        raise TelyxError("direct_messages_link_identity_mismatch")
    return parent,actual,{"enabled":True,"price_stars":price(native,observed),"monoforum_marked_id":mid}


async def read_direct_messages(client,entity,actor,check):
    peer,_,state=await direct_state(client,entity,actor,check)
    return {"marked_id":peer.marked_id,**state,"basis":"native_direct_messages"}


async def change_direct_messages(client,entity,actor,req,check,authorize,progress):
    peer,actual,before=await direct_state(client,entity,actor,check)
    expected={"enabled":req.enabled,"price_stars":req.price_stars if req.enabled else None}
    def matches(state):
        return all(state[k]==v for k,v in expected.items())
    authorize()
    if matches(before):
        return {"marked_id":peer.marked_id,**before,"transition":"already_in_requested_state",
                "basis":"native_direct_messages"}
    _,_,channel=chat_context(actual,actor)
    check()
    authorize()
    try:
        await client(functions.channels.UpdatePaidMessagesPriceRequest(channel,req.price_stars,
                                                                       broadcast_messages_allowed=req.enabled))
    except errors.ChatNotModifiedError:
        pass
    try:
        _,_,after=await direct_state(client,entity,actor,check,progress=progress)
        if not matches(after):
            raise TelyxError("direct_messages_effect_unconfirmed")
        authorize()
    except Exception as exc:
        raise TelyxError("direct_messages_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed",
                         **({"native_reason":exc.details["reason"]} if isinstance(exc,TelyxError) and "reason" in exc.details else {})) from None
    return {"marked_id":peer.marked_id,**after,"transition":"requested_state_verified",
            "basis":"native_direct_messages"}


def monoforum_context(entity,actor):
    peer,input_peer,_=chat_context(entity,actor,allow_monoforum=True)
    if peer.kind!="monoforum":
        raise TelyxError("monoforum_required")
    return peer,input_peer


def project_thread(row):
    if not isinstance(row,types.MonoForumDialog) or not isinstance(row.peer,types.PeerUser):
        raise TelyxError("monoforum_thread_identity_unconfirmed")
    return {"marked_id":peer_id(row.peer),"top_message_id":row.top_message,
            "read_inbox_max_id":row.read_inbox_max_id,"read_outbox_max_id":row.read_outbox_max_id,
            "unread_count":row.unread_count,"unread_reactions_count":row.unread_reactions_count,
            "unread_mark":bool(row.unread_mark),"no_paid_messages_exception":bool(row.nopaid_messages_exception),
            "has_draft":isinstance(row.draft,types.DraftMessage)}


def thread_message(message,monoforum,thread):
    return (isinstance(message,(types.Message,types.MessageService)) and message.id>0
            and peer_id(message.peer_id)==monoforum
            and isinstance(message.saved_peer_id,types.PeerUser)
            and peer_id(message.saved_peer_id)==thread)


async def native_thread(client,entity,actor,thread_id,check,*,route=None):
    from .native_routing import monoforum_route
    if route is None:
        route=await monoforum_route(client,entity,actor,thread_id,check,lambda mid:None)
    peer,parent,subject=route.peer,route.input_peer,route.subject
    if subject is None:
        row=await read_dialog(client,entity,actor,check,project=False)
        return peer,parent,None,{"marked_id":thread_id,**{k:row[k] for k in
            ("top_message_id","read_inbox_max_id","read_outbox_max_id","unread_count",
             "unread_reactions_count","unread_mark","draft")},"has_draft":row["draft"] is not None,
            "no_paid_messages_exception":None}
    check()
    response=await client(functions.messages.GetSavedDialogsByIDRequest([subject],parent_peer=parent))
    check()
    if not isinstance(response,(types.messages.SavedDialogs,types.messages.SavedDialogsSlice)):
        raise TelyxError("monoforum_thread_snapshot_unavailable")
    if len(response.dialogs)!=1:
        raise TelyxError("monoforum_thread_readback_unconfirmed")
    row=project_thread(response.dialogs[0])
    if row["marked_id"]!=thread_id:
        raise TelyxError("monoforum_thread_identity_unconfirmed")
    row["draft"]=draft_projection(response.dialogs[0].draft,peer.marked_id,actor)
    return peer,parent,subject,row


async def read_thread(client,entity,actor,thread_id,check):
    peer,_,_,row=await native_thread(client,entity,actor,thread_id,check)
    return redact_json(redact_projected_links({"monoforum":asdict(peer),"thread_peer_id":thread_id,"thread":row,
            "basis":"native_monoforum_thread"}))


async def list_threads(client,entity,actor,req,check):
    from .native_routing import monoforum_role
    peer,parent,admin,_=await monoforum_role(client,entity,actor,check)
    if not admin:
        _,_,_,row=await native_thread(client,entity,actor,actor,check)
        row.pop("draft",None)
        return {"marked_id":peer.marked_id,"peers":[row] if req.offset==0 else [],
                "complete":True,"next_offset":None,"reason":None,"basis":"native_own_monoforum_dialog"}
    rows=[]
    seen=set()
    cursor=(None,0,types.InputPeerEmpty())
    consumed=0
    def result(complete,reason=None,next_offset=None):
        return {"marked_id":peer.marked_id,"peers":rows,"complete":complete,
                "reason":reason,"next_offset":next_offset,"basis":"native_monoforum_dialogs"}
    while True:
        size=min(_PAGE_SIZE,req.offset+req.limit-consumed)
        response=await client(functions.messages.GetSavedDialogsRequest(
            *cursor,size,0,parent_peer=parent))
        check()
        if not isinstance(response,(types.messages.SavedDialogs,types.messages.SavedDialogsSlice)):
            return result(False,"monoforum_dialog_snapshot_unavailable")
        if len(response.dialogs)>size:
            raise TelyxError("monoforum_dialog_page_unconfirmed")
        if isinstance(response,types.messages.SavedDialogsSlice) and response.count<consumed+len(response.dialogs):
            return result(False,"monoforum_dialog_snapshot_incomplete")
        for item in response.dialogs:
            row=project_thread(item)
            mid=row["marked_id"]
            if mid in seen:
                return result(False,"monoforum_dialog_snapshot_incomplete")
            seen.add(mid)
            if consumed>=req.offset:
                rows.append(row)
            consumed+=1
        if isinstance(response,types.messages.SavedDialogs) or consumed>=response.count:
            return result(True)
        if not response.dialogs:
            return result(False,"monoforum_dialog_snapshot_incomplete")
        if consumed>=req.offset+req.limit:
            return result(False,next_offset=consumed)
        last=response.dialogs[-1]
        mid=peer_id(last.peer)
        matches=[m for m in response.messages if thread_message(m,peer.marked_id,mid) and m.id==last.top_message]
        users=[u for u in response.users if isinstance(u,types.User) and u.id==mid]
        if len(matches)!=1 or matches[0].date is None or len(users)!=1:
            return result(False,"monoforum_dialog_cursor_unavailable")
        try:
            offset_peer=utils.get_input_peer(users[0])
        except (ValueError,TypeError):
            return result(False,"monoforum_dialog_cursor_unavailable")
        cursor=(matches[0].date,last.top_message,offset_peer)


async def history_thread(client,entity,actor,req,check,project,*,ordinary_limit=False):
    peer,parent,subject,_=await native_thread(client,entity,actor,req.thread_peer_id,check)
    rows=[]
    seen=set()
    consumed=0
    cursor=req.before_id or 0
    def result(complete,reason=None,next_before_id=None):
        return redact_json({"monoforum":asdict(peer),"thread_peer_id":req.thread_peer_id,
                            "messages":rows,"complete":complete,"reason":reason,
                            "next_before_id":next_before_id,"basis":"native_monoforum_history"})
    def remaining():
        # Keep explicit monoforum_history native-record pagination intact.
        # Only the ordinary history facade needs a logical message limit.
        return req.limit-(len(rows) if ordinary_limit else consumed)
    while True:
        size=min(_PAGE_SIZE,remaining())
        request=(functions.messages.GetSavedHistoryRequest(subject,cursor,None,0,size,0,0,0,parent_peer=parent)
                 if subject is not None else functions.messages.GetHistoryRequest(parent,cursor,None,0,size,0,0,0))
        response=await client(request)
        check()
        if not isinstance(response,(types.messages.Messages,types.messages.MessagesSlice,types.messages.ChannelMessages)):
            return result(False,"monoforum_history_snapshot_unavailable")
        if len(response.messages)>size:
            raise TelyxError("monoforum_history_page_unconfirmed")
        for message in response.messages:
            if not thread_message(message,peer.marked_id,req.thread_peer_id) or message.id in seen or (cursor and message.id>=cursor):
                raise TelyxError("monoforum_history_message_mismatch")
            seen.add(message.id)
            consumed+=1
            if isinstance(message,types.Message):
                rows.append(project(message))
        if isinstance(response,types.messages.Messages):
            return result(True)
        if not response.messages:
            return result(False,"monoforum_history_snapshot_incomplete")
        cursor=min(m.id for m in response.messages)
        if remaining()==0:
            return result(False,next_before_id=cursor)


async def read_thread_reactions(client,entity,actor,req,check,authorize):
    peer,parent,subject,before=await native_thread(client,entity,actor,req.thread_peer_id,check)
    def verify():
        authorize(req.thread_peer_id)
    async def observe():
        _,_,_,row=await native_thread(client,entity,actor,req.thread_peer_id,check)
        return row
    verify()
    result=await clear_alerts(client,parent,"reactions",before,observe,check,verify,saved_peer_id=subject)
    return {"marked_id":peer.marked_id,"thread_peer_id":req.thread_peer_id,
            "basis":"native_monoforum_thread",**result}


async def read_thread_history(client,entity,actor,req,check,authorize):
    peer,parent,subject,before=await native_thread(client,entity,actor,req.thread_peer_id,check)
    maximum=min(req.max_id,before["top_message_id"]) if req.max_id is not None else before["top_message_id"]
    def result(row,transition):
        return {"marked_id":peer.marked_id,"thread_peer_id":req.thread_peer_id,"read_through":maximum,
                "read_inbox_max_id":row["read_inbox_max_id"],"transition":transition,"basis":"native_monoforum_thread"}
    authorize(req.thread_peer_id)
    if before["read_inbox_max_id"]>=maximum:
        return result(before,"already_in_requested_state")
    check()
    authorize(req.thread_peer_id)
    request=(functions.messages.ReadSavedHistoryRequest(parent,subject,maximum) if subject is not None
             else functions.channels.ReadHistoryRequest(utils.get_input_channel(parent),maximum))
    await client(request)
    try:
        _,_,_,after=await native_thread(client,entity,actor,req.thread_peer_id,check)
        if after["read_inbox_max_id"]<maximum:
            raise TelyxError("monoforum_read_effect_unconfirmed")
        authorize(req.thread_peer_id)
    except Exception as exc:
        raise TelyxError("monoforum_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return result(after,"requested_state_verified")


async def change_thread_state(client,entity,actor,req,method,check,authorize):
    from .native_routing import message_route
    route=await message_route(client,entity,actor,req,check,authorize)
    _,_,_,before=await native_thread(client,entity,actor,req.thread_peer_id,check,route=route)
    if method=="monoforum_unread_set":
        selector=types.InputDialogPeer(route.subject if route.subject is not None else route.input_peer)
        native=functions.messages.MarkDialogUnreadRequest(selector,unread=req.unread,
            parent_peer=route.input_peer if route.subject is not None else None)
        def matches(row):
            return row["unread_mark"]==req.unread
    else:
        native=functions.messages.SaveDraftRequest(route.input_peer,req.text,no_webpage=req.no_webpage,
                    entities=native_entities(req.entities),reply_to=route.reply)
        def matches(row):
            draft=row["draft"]
            if draft is not None:
                draft=dict(draft)
                thread=draft.get("reply_thread_peer_id")
                if thread is not None and thread!=req.thread_peer_id:
                    return False
                if thread==req.thread_peer_id and draft["reply_to"] is None:
                    draft["has_reply"]=False
            return draft_matches(draft,req)
    def evidence(row,transition):
        # For an unread toggle, do not disclose the unrelated current draft.
        result=dict(row)
        if method!="monoforum_draft_set":
            result.pop("draft",None)
        return redact_json(redact_projected_links({"marked_id":route.peer.marked_id,
            "thread_peer_id":req.thread_peer_id,"thread":result,"transition":transition,
            "basis":"native_monoforum_thread"}))
    route.authorize(authorize)
    if matches(before):
        return evidence(before,"already_in_requested_state")
    await client(native)
    try:
        check()
        _,_,_,after=await native_thread(client,entity,actor,req.thread_peer_id,check,route=route)
        if not matches(after):
            raise TelyxError("monoforum_thread_effect_unconfirmed")
        route.authorize(authorize)
    except Exception as exc:
        raise TelyxError("monoforum_thread_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return evidence(after,"requested_state_verified")
