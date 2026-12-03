# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exact native chat photo identity, service history and replacement."""
from telethon import functions,types,utils
from .config import TelyxError
from .diagnostic import native_readback_error
from .native_chats import full_chat,chat_context
from .native_communities import community_snapshot,community_context
from .native_file_content import upload_native_file
from .peers import describe_peer,peer_id


def chat_photo_id(photo):
    if photo is None or isinstance(photo,types.ChatPhotoEmpty):
        return None
    if not isinstance(photo,types.ChatPhoto) or type(photo.photo_id) is not int or not photo.photo_id:
        raise TelyxError("chat_photo_identity_unconfirmed")
    return photo.photo_id


def photo_details(photo):
    if not isinstance(photo,types.Photo) or type(photo.id) is not int or not photo.id:
        raise TelyxError("chat_photo_identity_unconfirmed")
    return {"photo_id":photo.id,"has_video":bool(photo.video_sizes),
            "date":photo.date.isoformat() if photo.date is not None else None}


async def photo_state(client,entity,actor,check):
    identity=describe_peer(entity,actor_id=actor)
    if identity.kind=="community":
        actual,full,_=await community_snapshot(client,entity,actor,check)
    else:
        _,actual,full=await full_chat(client,entity,actor,check)
    current=chat_photo_id(actual.photo)
    photo=getattr(full,"chat_photo",None)
    if isinstance(photo,types.Photo):
        details=photo_details(photo)
        if details["photo_id"]!=current:
            raise TelyxError("chat_photo_identity_unconfirmed")
    elif photo is None or isinstance(photo,types.PhotoEmpty):
        if current is not None:
            raise TelyxError("chat_photo_details_unavailable")
        details=None
    else:
        raise TelyxError("chat_photo_identity_unconfirmed")
    return {"marked_id":identity.marked_id,"current_photo_id":current,
            "current":details,"basis":"native_chat_photo"},actual


def service_photo(message,marked):
    if not isinstance(message,types.MessageService) or peer_id(message.peer_id)!=marked:
        raise TelyxError("chat_photo_service_scope_mismatch")
    action=message.action
    if isinstance(action,types.MessageActionChatEditPhoto):
        return {"message_id":message.id,**photo_details(action.photo)},action.photo
    if isinstance(action,types.MessageActionChatDeletePhoto):
        return {"message_id":message.id,"photo_id":None,"cleared":True},None
    raise TelyxError("chat_photo_service_unconfirmed")


async def read_chat_photo(client,entity,actor,req,method,check):
    if method=="chat_photo_read":
        result,_=await photo_state(client,entity,actor,check)
        return result
    # Community has no ordinary message history; do not use channel history
    # for it. The current photo uses its own full snapshot instead.
    identity,_,_=chat_context(entity,actor)
    messages=await client.get_messages(entity,limit=req.limit,offset_id=req.before_id or 0,
                                       filter=types.InputMessagesFilterChatPhotos())
    check()
    rows=[]
    for message in messages:
        value,_=service_photo(message,identity.marked_id)
        if type(message.id) is not int or message.id<=0 or (req.before_id is not None and message.id>=req.before_id):
            raise TelyxError("chat_photo_history_unconfirmed")
        rows.append(value)
    ids=[row["message_id"] for row in rows]
    if len(ids)>req.limit or ids!=sorted(set(ids),reverse=True):
        raise TelyxError("chat_photo_history_unconfirmed")
    return {"marked_id":identity.marked_id,"photos":rows,"complete":len(rows)<req.limit,
            "next_before_id":ids[-1] if len(rows)==req.limit else None,
            "basis":"native_chat_photo_service_history"}


def acknowledged_photo(response,marked):
    if not isinstance(response,(types.Updates,types.UpdatesCombined)):
        raise TelyxError("chat_photo_ack_unconfirmed")
    ids=[]
    for item in response.chats:
        if peer_id(item)==marked and isinstance(item,(types.Chat,types.Channel,types.Community)) and not getattr(item,"min",False):
            ids.append(chat_photo_id(item.photo))
    for update in response.updates:
        message=getattr(update,"message",None)
        if isinstance(message,types.MessageService) and peer_id(message.peer_id)==marked and isinstance(
                message.action,(types.MessageActionChatEditPhoto,types.MessageActionChatDeletePhoto)):
            info,_=service_photo(message,marked)
            ids.append(info["photo_id"])
    if not ids or len(set(ids))!=1:
        raise TelyxError("chat_photo_ack_unconfirmed")
    return ids[0]


async def change_chat_photo(client,entity,actor,req,method,check,authorize,progress):
    before,actual=await photo_state(client,entity,actor,check)
    current=before["current_photo_id"]
    marked=before["marked_id"]
    identity=describe_peer(actual,actor_id=actor)
    if identity.kind=="community":
        _,channel=community_context(actual,actor)
    else:
        _,_,channel=chat_context(actual,actor)
    if method=="chat_photo_upload":
        uploaded=await upload_native_file(client,req,check,authorize)
        options={"file":uploaded} if req.kind=="photo" else {"video":uploaded,"video_start_ts":req.video_start_ts}
        native=types.InputChatUploadedPhoto(**options)
        expected=None
        # Staged bytes may have taken time. Revalidate the actual current
        # photo for recovery evidence immediately before the remote effect.
        before,_=await photo_state(client,entity,actor,check)
        current=before["current_photo_id"]
    elif method=="chat_photo_select":
        if identity.kind=="community":
            raise TelyxError("community_photo_history_unavailable")
        message=await client.get_messages(entity,ids=req.message_id)
        check()
        info,photo=service_photo(message,marked)
        if message.id!=req.message_id or photo is None:
            raise TelyxError("chat_photo_service_unconfirmed")
        expected=info["photo_id"]
        native=types.InputChatPhoto(utils.get_input_photo(photo))
        if current==expected:
            authorize()
            return {**before,"source_message_id":req.message_id,"source_photo_id":expected,
                    "identity_preserved":True,"transition":"already_in_requested_state"}
    else:
        if req.photo_id is not None and current is not None and current!=req.photo_id:
            raise TelyxError("chat_photo_current_changed",effect_dispatched=False)
        expected=None
        if current is None:
            authorize()
            return {**before,"transition":"already_in_requested_state"}
        native=types.InputChatPhotoEmpty()
    authorize()
    check()
    progress({"stage":"native_chat_photo_intent","prior_photo_id":current,"marked_id":marked,
              **({"source_message_id":req.message_id,"requested_photo_id":expected}
                 if method=="chat_photo_select" else {})})
    response=await client(functions.channels.EditPhotoRequest(channel,native) if channel is not None
                          else functions.messages.EditChatPhotoRequest(actual.id,native))
    try:
        check()
        observed=acknowledged_photo(response,marked)
        selection=({"source_message_id":req.message_id,"source_photo_id":expected}
                   if method=="chat_photo_select" else {})
        progress({"stage":"native_chat_photo_ack","marked_id":marked,"prior_photo_id":current,
                  "photo_id":observed,**selection})
        if method in ("chat_photo_upload","chat_photo_select"):
            # EditPhoto(InputChatPhoto) can copy the selected historical
            # photo to a fresh native ID. Its exact request and returned
            # current identity are the selection evidence, not ID equality
            # with the source (nor a claim of byte-identical media).
            if observed is None or observed==current:
                raise TelyxError("chat_photo_ack_unconfirmed")
        elif observed is not None:
            raise TelyxError("chat_photo_ack_unconfirmed")
        after,_=await photo_state(client,entity,actor,check)
        if after["current_photo_id"]!=observed:
            raise TelyxError("chat_photo_effect_unconfirmed")
        if method=="chat_photo_upload" and after["current"]["has_video"]!=(req.kind=="video"):
            raise TelyxError("chat_photo_kind_unconfirmed")
        if method=="chat_photo_select" and after["current"]["has_video"]!=info["has_video"]:
            raise TelyxError("chat_photo_kind_unconfirmed")
        authorize()
    except Exception as exc:
        raise native_readback_error("chat_photo_readback_unconfirmed",exc) from None
    return {**after,**selection,
            **({"identity_preserved":observed==expected} if method=="chat_photo_select" else {}),
            "transition":"requested_state_verified"}
