# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Account-local Business profile and Quick Reply resources.

Template message IDs never enter the normal message index. Operations
reuse the enrolled native actor, authority and durable Core journal.
"""
from dataclasses import asdict
from hashlib import sha256
import secrets

from telethon import errors,functions,types,utils

from .bot_api import redact_json
from .config import TelyxError
from .message_content import native_entities,projected_entities,redact_projected_links,verify_text
from .native_account import self_snapshot
from .native_interactions import update_vector
from .peers import describe_peer,dialog_summary,peer_id


BUSINESS_READS={"business_profile_read","business_connected_bots_list","account_extended_profile_read",
                "quick_reply_list","quick_reply_read"}
BUSINESS_MUTATIONS={"business_hours_set","business_location_set","account_birthday_set","quick_reply_append",
                    "quick_reply_edit","quick_reply_rename","quick_reply_order","quick_reply_delete",
                    "quick_reply_delete_messages"}
RECIPIENT_FLAGS=("existing_chats","new_chats","contacts","non_contacts","exclude_selected")
BOT_RIGHTS=("reply","read_messages","delete_sent_messages","delete_received_messages","edit_name",
            "edit_bio","edit_profile_photo","edit_username","view_gifts","sell_gifts","change_gift_settings",
            "transfer_and_upgrade_gifts","transfer_stars","manage_stories")


def safe(value):
    return redact_json(redact_projected_links(value))


def recipient_projection(native):
    if not isinstance(native,(types.BusinessRecipients,types.BusinessBotRecipients)):
        raise TelyxError("business_recipients_unconfirmed")
    result={k:bool(getattr(native,k)) for k in RECIPIENT_FLAGS}
    for source,destination in (("users","recipient_peer_ids"),("exclude_users","excluded_peer_ids")):
        ids=list(getattr(native,source,None) or [])
        if any(type(i) is not int or i<=0 for i in ids) or len(set(ids))!=len(ids):
            raise TelyxError("business_recipient_identity_unconfirmed")
        if source=="users" or isinstance(native,types.BusinessBotRecipients):
            result[destination]=ids
    return result


def weekly_intervals(intervals):
    """Canonical weekly coverage, including overlaps across Sunday/Monday."""
    week=7*24*60
    covered=[]
    for row in intervals:
        start,end=row.start_minute,row.end_minute
        if not 0<=start<=week or not start<end<=week+1440:
            raise TelyxError("business_hours_interval_invalid")
        length=min(end-start,week)
        start%=week
        if start+length>week:
            covered.extend(((start,week),(0,start+length-week)))
        else:
            covered.append((start,start+length))
    merged=[]
    for start,end in sorted(covered):
        if merged and start<=merged[-1][1]:
            merged[-1]=(merged[-1][0],max(merged[-1][1],end))
        else:
            merged.append((start,end))
    if len(merged)>1 and merged[0][0]==0 and merged[-1][1]==week and merged[0][1]<1440:
        merged=[*merged[1:-1],(merged[-1][0],week+merged[0][1])]
    return [{"start_minute":start,"end_minute":end} for start,end in merged]


def hours_projection(native):
    if native is None:
        return None
    if not isinstance(native,types.BusinessWorkHours):
        raise TelyxError("business_hours_unconfirmed")
    return {"timezone_id":native.timezone_id,"weekly_open":weekly_intervals(native.weekly_open),
            "open_now":bool(native.open_now)}


def location_projection(native):
    if native is None:
        return None
    if not isinstance(native,types.BusinessLocation):
        raise TelyxError("business_location_unconfirmed")
    point=native.geo_point
    if point is not None and not isinstance(point,types.GeoPoint):
        raise TelyxError("business_location_unconfirmed")
    return {"address":native.address,"latitude":point.lat if point is not None else None,
            "longitude":point.long if point is not None else None}


def automated_projection(native):
    if native is None:
        return None
    if not isinstance(native,(types.BusinessGreetingMessage,types.BusinessAwayMessage)):
        raise TelyxError("business_automation_unconfirmed")
    result={"shortcut_id":native.shortcut_id,"recipients":recipient_projection(native.recipients)}
    if isinstance(native,types.BusinessGreetingMessage):
        result["no_activity_days"]=native.no_activity_days
    else:
        schedule=native.schedule
        if isinstance(schedule,types.BusinessAwayMessageScheduleAlways):
            result["schedule"]={"kind":"always"}
        elif isinstance(schedule,types.BusinessAwayMessageScheduleOutsideWorkHours):
            result["schedule"]={"kind":"outside_work_hours"}
        elif isinstance(schedule,types.BusinessAwayMessageScheduleCustom):
            result["schedule"]={"kind":"custom","start":schedule.start_date.isoformat(),"end":schedule.end_date.isoformat()}
        else:
            raise TelyxError("business_schedule_unconfirmed")
        result["offline_only"]=bool(native.offline_only)
    return result


def birthday_projection(native):
    if native is None:
        return None
    if not isinstance(native,types.Birthday):
        raise TelyxError("birthday_unconfirmed")
    return {"day":native.day,"month":native.month,"year":native.year}


def emoji_projection(native):
    if native is None or isinstance(native,types.EmojiStatusEmpty):
        return None
    if not isinstance(native,(types.EmojiStatus,types.EmojiStatusCollectible)):
        raise TelyxError("emoji_status_unconfirmed")
    return {"kind":"collectible" if isinstance(native,types.EmojiStatusCollectible) else "document",
            "document_id":native.document_id,"until":native.until.isoformat() if native.until else None,
            **({"collectible_id":native.collectible_id} if isinstance(native,types.EmojiStatusCollectible) else {})}


async def connected_bots(client,actor,check):
    result=await client(functions.account.GetConnectedBotsRequest())
    check()
    if not isinstance(result,types.account.ConnectedBots):
        raise TelyxError("business_connections_unconfirmed")
    users={}
    for item in result.users:
        if isinstance(item,types.User):
            if item.id in users:
                raise TelyxError("business_connection_identity_unconfirmed")
            users[item.id]=item
    rows=[]
    seen=set()
    for item in result.connected_bots:
        if not isinstance(item,types.ConnectedBot) or item.bot_id in seen:
            raise TelyxError("business_connection_identity_unconfirmed")
        user=users.get(item.bot_id)
        if user is None or not user.bot or not isinstance(item.rights,types.BusinessBotRights):
            raise TelyxError("business_connection_identity_unconfirmed")
        peer=describe_peer(user,actor_id=actor)
        if peer.representation!="full":
            raise TelyxError("business_connection_identity_unconfirmed")
        seen.add(item.bot_id)
        rows.append({**asdict(dialog_summary(peer,user)),
                     "rights":{k:bool(getattr(item.rights,k)) for k in BOT_RIGHTS},
                     "recipients":recipient_projection(item.recipients)})
    return safe({"peers":rows,"complete":True,"basis":"native_connected_business_bots"})


async def business_profile(client,actor,check):
    user,full=await self_snapshot(client,actor,check)
    intro=full.business_intro
    if intro is not None and not isinstance(intro,types.BusinessIntro):
        raise TelyxError("business_intro_unconfirmed")
    return safe({"user_id":actor,"premium":bool(user.premium),
                 "hours":hours_projection(full.business_work_hours),
                 "location":location_projection(full.business_location),
                 "greeting":automated_projection(full.business_greeting_message),
                 "away":automated_projection(full.business_away_message),
                 "intro":({"title":intro.title,"description":intro.description,
                           "sticker_document_id":getattr(intro.sticker,"id",None)} if intro else None),
                 "basis":"native_full_user"})


async def extended_profile(client,actor,check):
    user,full=await self_snapshot(client,actor,check)
    return safe({"user_id":actor,"premium":bool(user.premium),"birthday":birthday_projection(full.birthday),
                 "emoji_status":emoji_projection(user.emoji_status),
                 "personal_channel_id":peer_id(types.PeerChannel(full.personal_channel_id)) if full.personal_channel_id else None,
                 "personal_channel_message_id":full.personal_channel_message,
                 "basis":"native_full_user"})


def shortcut_projection(row):
    if (not isinstance(row,types.QuickReply) or row.shortcut_id<=0 or row.top_message<=0
            or row.count<=0):
        raise TelyxError("quick_reply_identity_unconfirmed")
    return {"shortcut_id":row.shortcut_id,"shortcut":row.shortcut,"top_shortcut_message_id":row.top_message,
            "count":row.count}


async def shortcut_inventory(client,check):
    native=await client(functions.messages.GetQuickRepliesRequest(0))
    check()
    if not isinstance(native,types.messages.QuickReplies):
        raise TelyxError("quick_reply_inventory_unconfirmed")
    rows={}
    for row in native.quick_replies:
        item=shortcut_projection(row)
        if item["shortcut_id"] in rows:
            raise TelyxError("quick_reply_identity_unconfirmed")
        rows[item["shortcut_id"]]=item
    return rows


async def shortcut_messages(client,actor,shortcut_id,check,ids=None):
    native=await client(functions.messages.GetQuickReplyMessagesRequest(shortcut_id,0,id=ids))
    check()
    if not isinstance(native,types.messages.Messages):
        raise TelyxError("quick_reply_messages_unconfirmed")
    rows={}
    for message in native.messages:
        if isinstance(message,types.MessageEmpty):
            if (ids is not None and message.id not in ids) or (
                    message.peer_id is not None and peer_id(message.peer_id)!=actor):
                raise TelyxError("quick_reply_message_identity_mismatch")
            continue
        if (not isinstance(message,types.Message) or message.id<=0 or message.id in rows
                or message.quick_reply_shortcut_id!=shortcut_id
                or peer_id(message.peer_id)!=actor or (ids is not None and message.id not in ids)):
            raise TelyxError("quick_reply_message_identity_mismatch")
        rows[message.id]=message
    return rows


def template_projection(message):
    return safe({"shortcut_id":message.quick_reply_shortcut_id,"shortcut_message_id":message.id,
                 "text":message.message or "","entities":projected_entities(message.entities,message.message or ""),
                 "has_media":message.media is not None and not isinstance(message.media,types.MessageMediaEmpty),
                 "media_kind":type(message.media).__name__ if message.media else None,
                 "edit_date":message.edit_date.isoformat() if message.edit_date else None})


async def read_shortcut(client,actor,shortcut_id,check):
    inventory=await shortcut_inventory(client,check)
    row=inventory.get(shortcut_id)
    if row is None:
        raise TelyxError("quick_reply_shortcut_unavailable")
    messages=await shortcut_messages(client,actor,shortcut_id,check)
    complete=len(messages)==row["count"] and row["top_shortcut_message_id"] in messages
    return safe({**row,"messages":[template_projection(m) for m in messages.values()],
                 "complete":complete,"basis":"native_quick_reply"})


async def read_business(client,actor,req,method,check):
    if method=="business_profile_read":
        return await business_profile(client,actor,check)
    if method=="business_connected_bots_list":
        return await connected_bots(client,actor,check)
    if method=="account_extended_profile_read":
        return await extended_profile(client,actor,check)
    if method=="quick_reply_list":
        rows=await shortcut_inventory(client,check)
        return safe({"shortcuts":list(rows.values()),"complete":True,"basis":"native_quick_replies"})
    if method=="quick_reply_read":
        return await read_shortcut(client,actor,req.shortcut_id,check)
    raise TelyxError("unknown_business_read")


async def change_profile(client,actor,req,method,check,authorize):
    user,full=await self_snapshot(client,actor,check)
    if method=="business_hours_set":
        name="hours"
        value=req.hours
        native=(None if value is None else types.BusinessWorkHours(value.timezone_id,
                  [types.BusinessWeeklyOpen(**r) for r in weekly_intervals(value.weekly_open)]))
        request=functions.account.UpdateBusinessWorkHoursRequest(native)
        def observe(full):
            return hours_projection(full.business_work_hours)
        def equivalent(actual):
            return ((actual is None and native is None) or (actual is not None and native is not None
                    and actual["timezone_id"]==native.timezone_id and actual["weekly_open"]==weekly_intervals(native.weekly_open)))
    elif method=="business_location_set":
        name="location"
        value=req.location
        native=(None if value is None or value.latitude is None else types.InputGeoPoint(value.latitude,value.longitude))
        request=functions.account.UpdateBusinessLocationRequest(geo_point=native,address=value.address if value else None)
        def observe(full):
            return location_projection(full.business_location)
        def equivalent(actual):
            if actual is None or value is None:
                return actual is None and value is None
            return (actual["address"]==value.address
                    and all((actual[key] is None and getattr(value,key) is None)
                            or (actual[key] is not None and getattr(value,key) is not None
                                and abs(actual[key]-getattr(value,key))<1e-6) for key in ("latitude","longitude")))
    else:
        name="birthday"
        value=req.birthday
        request=functions.account.UpdateBirthdayRequest(types.Birthday(**value.model_dump()) if value is not None else None)
        def observe(full):
            return birthday_projection(full.birthday)
        def equivalent(actual):
            return actual==(value.model_dump() if value is not None else None)
    authorize(None)
    if equivalent(observe(full)):
        return safe({name:observe(full),"transition":"already_in_requested_state","basis":"native_full_user"})
    check()
    response=await client(request)
    try:
        check()
        if response is not True:
            raise TelyxError("business_profile_acknowledgement_unconfirmed")
        _,after=await self_snapshot(client,actor,check)
        actual=observe(after)
        if not equivalent(actual):
            raise TelyxError("business_profile_effect_unconfirmed")
        authorize(None)
        return safe({name:actual,"transition":"requested_state_verified","basis":"native_full_user"})
    except Exception as exc:
        raise TelyxError("business_profile_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None


async def change_shortcut(client,actor,req,method,check,authorize,progress):
    before=await shortcut_inventory(client,check)
    sid=getattr(req,"shortcut_id",None)
    if method=="quick_reply_append":
        if sid is not None:
            if sid not in before:
                raise TelyxError("quick_reply_shortcut_unavailable")
            selector=types.InputQuickReplyShortcutId(sid)
        else:
            if await client(functions.messages.CheckQuickReplyShortcutRequest(req.shortcut)) is not True:
                raise TelyxError("quick_reply_shortcut_unavailable")
            check()
            selector=types.InputQuickReplyShortcut(req.shortcut)
            matching=[key for key,row in before.items() if row["shortcut"]==req.shortcut]
            if len(matching)>1:
                raise TelyxError("quick_reply_identity_mismatch")
            sid=matching[0] if matching else None
        old_ids=set(await shortcut_messages(client,actor,sid,check)) if sid is not None else set()
        request=functions.messages.SendMessageRequest(types.InputPeerSelf(),req.text,entities=native_entities(req.entities),
                                                       quick_reply_shortcut=selector,random_id=secrets.randbits(63) or 1)
    elif method=="quick_reply_order":
        if set(req.order)!=set(before):
            raise TelyxError("quick_reply_order_inventory_mismatch")
        if list(before)==req.order:
            return safe({"shortcuts":list(before.values()),"transition":"already_in_requested_state","basis":"native_quick_replies"})
        request=functions.messages.ReorderQuickRepliesRequest(req.order)
    elif method=="quick_reply_delete":
        if sid not in before:
            return {"shortcut_id":sid,"absence_confirmed":True,"transition":"already_in_requested_state"}
        request=functions.messages.DeleteQuickReplyShortcutRequest(sid)
    else:
        if sid not in before:
            raise TelyxError("quick_reply_shortcut_unavailable")
        if method=="quick_reply_rename":
            if before[sid]["shortcut"]==req.shortcut:
                return safe({**before[sid],"transition":"already_in_requested_state"})
            request=functions.messages.EditQuickReplyShortcutRequest(sid,req.shortcut)
        elif method=="quick_reply_edit":
            selected=await shortcut_messages(client,actor,sid,check,[req.shortcut_message_id])
            if req.shortcut_message_id not in selected:
                raise TelyxError("quick_reply_message_unavailable")
            request=functions.messages.EditMessageRequest(types.InputPeerSelf(),req.shortcut_message_id,
                message=req.text,entities=native_entities(req.entities),quick_reply_shortcut_id=sid)
        elif method=="quick_reply_delete_messages":
            selected=await shortcut_messages(client,actor,sid,check,req.shortcut_message_ids)
            if set(selected)!=set(req.shortcut_message_ids):
                raise TelyxError("quick_reply_message_unavailable")
            request=functions.messages.DeleteQuickReplyMessagesRequest(sid,req.shortcut_message_ids)
        else:
            raise TelyxError("unknown_quick_reply_action")
    check()
    authorize(None)
    try:
        response=await client(request)
    except errors.MessageNotModifiedError:
        if method!="quick_reply_edit":
            raise
        response=None
    try:
        check()
        if method in ("quick_reply_append","quick_reply_edit"):
            if method=="quick_reply_append":
                candidates=[u.message for u in update_vector(response) if isinstance(u,types.UpdateQuickReplyMessage)
                            and isinstance(u.message,types.Message) and peer_id(u.message.peer_id)==actor
                            and u.message.quick_reply_shortcut_id is not None]
                if len(candidates)!=1:
                    raise TelyxError("quick_reply_acknowledgement_unconfirmed")
                m=candidates[0]
                if sid is not None and m.quick_reply_shortcut_id!=sid:
                    raise TelyxError("quick_reply_identity_mismatch")
                sid=m.quick_reply_shortcut_id
                mid=m.id
                correlations=[u.id for u in update_vector(response) if isinstance(u,types.UpdateMessageID)
                              and u.random_id==request.random_id]
                if mid in old_ids or (correlations and correlations!=[mid]):
                    raise TelyxError("quick_reply_identity_mismatch")
            else:
                mid=req.shortcut_message_id
            progress({"stage":"quick_reply_acknowledged","shortcut_id":sid,"shortcut_message_id":mid})
            after=await shortcut_inventory(client,check)
            if sid not in after or (method=="quick_reply_append" and req.shortcut is not None
                                    and after[sid]["shortcut"]!=req.shortcut):
                raise TelyxError("quick_reply_identity_mismatch")
            if method=="quick_reply_append" and after[sid]["count"]!=len(old_ids)+1:
                raise TelyxError("quick_reply_append_count_unconfirmed")
            selected=await shortcut_messages(client,actor,sid,check,[mid])
            if mid not in selected:
                raise TelyxError("quick_reply_message_unconfirmed")
            verify_text(selected[mid],req,error_kind="quick_reply_text_mismatch")
            result={**after[sid],"template":template_projection(selected[mid]),"shortcut_message_id":mid}
        else:
            if method in ("quick_reply_order","quick_reply_rename","quick_reply_delete") and response is not True:
                raise TelyxError("quick_reply_acknowledgement_unconfirmed")
            after=await shortcut_inventory(client,check)
            if method=="quick_reply_order":
                if list(after)!=req.order:
                    raise TelyxError("quick_reply_order_unconfirmed")
                result={"shortcuts":list(after.values())}
            elif method=="quick_reply_rename":
                if sid not in after or after[sid]["shortcut"]!=req.shortcut:
                    raise TelyxError("quick_reply_rename_unconfirmed")
                result=after[sid]
            elif method=="quick_reply_delete":
                if sid in after:
                    raise TelyxError("quick_reply_delete_unconfirmed")
                result={"shortcut_id":sid,"absence_confirmed":True}
            else:
                # Removing the last message may remove the shortcut itself.
                remaining=await shortcut_messages(client,actor,sid,check,req.shortcut_message_ids) if sid in after else {}
                if remaining:
                    raise TelyxError("quick_reply_delete_unconfirmed")
                result={"shortcut_id":sid,"deleted_shortcut_message_ids":req.shortcut_message_ids,
                        "absence_confirmed":True,"shortcut_remaining":sid in after}
        authorize(None)
        return safe({**result,"transition":"requested_state_verified","basis":"native_quick_replies"})
    except Exception as exc:
        raise TelyxError("quick_reply_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None


async def change_business(client,actor,req,method,check,authorize,progress):
    if method.startswith("quick_reply_"):
        return await change_shortcut(client,actor,req,method,check,authorize,progress)
    return await change_profile(client,actor,req,method,check,authorize)


def message_fidelity(message):
    # Compare native content semantics without retaining file references.
    media=message.media
    if isinstance(media,types.MessageMediaDocument):
        media_value=("document",getattr(media.document,"id",None))
    elif isinstance(media,types.MessageMediaPhoto):
        media_value=("photo",getattr(media.photo,"id",None))
    elif media is None or isinstance(media,types.MessageMediaEmpty):
        media_value=("none",None)
    else:
        # Do not certify arbitrary rich content from a matching class name.
        media_value=(type(media).__name__,sha256(bytes(media)).hexdigest())
    return (message.message or "",projected_entities(message.entities,message.message or ""),media_value)


async def quick_reply_selection(client,actor,req,check):
    inventory=await shortcut_inventory(client,check)
    row=inventory.get(req.shortcut_id)
    if row is None:
        raise TelyxError("quick_reply_shortcut_unavailable")
    ids=req.shortcut_message_ids or None
    selected=await shortcut_messages(client,actor,req.shortcut_id,check,ids)
    if (not selected or (ids is not None and set(selected)!=set(ids))
            or (ids is None and (len(selected)!=row["count"] or row["top_shortcut_message_id"] not in selected))):
        raise TelyxError("quick_reply_selection_unconfirmed")
    return selected


async def deliver_shortcut(client,entity,actor,req,check,authorize,progress,project):
    peer=describe_peer(entity,actor_id=actor)
    if peer.kind!="user" or peer.representation!="full":
        raise TelyxError("quick_reply_private_user_required")
    selected=await quick_reply_selection(client,actor,req,check)
    ids=list(req.shortcut_message_ids or sorted(selected))
    random_ids=[secrets.randbits(63) or 1 for _ in ids]
    if len(set(random_ids))!=len(random_ids):
        raise TelyxError("quick_reply_random_identity_collision")
    request=functions.messages.SendQuickReplyMessagesRequest(utils.get_input_peer(entity),req.shortcut_id,ids,random_id=random_ids)
    check()
    authorize()
    response=await client(request)
    try:
        check()
        mapped={}
        for update in update_vector(response):
            if isinstance(update,types.UpdateMessageID) and update.random_id in random_ids:
                if update.random_id in mapped:
                    raise TelyxError("quick_reply_delivery_identity_unconfirmed")
                mapped[update.random_id]=update.id
        if set(mapped)!=set(random_ids) or len(set(mapped.values()))!=len(ids):
            raise TelyxError("quick_reply_delivery_identity_unconfirmed")
        mids=[mapped[key] for key in random_ids]
        progress({"stage":"quick_reply_delivery_acknowledged","shortcut_id":req.shortcut_id,
                  "shortcut_message_ids":ids,"message_ids":mids})
        actual=await client.get_messages(entity,ids=mids)
        check()
        by_id={m.id:m for m in actual if isinstance(m,types.Message)}
        if len(actual)!=len(ids) or set(by_id)!=set(mids):
            raise TelyxError("quick_reply_delivery_readback_unconfirmed")
        rows=[]
        for source,mid in zip(ids,mids):
            message=by_id[mid]
            if (not message.out or peer_id(message.peer_id)!=peer.marked_id
                    or message_fidelity(message)!=message_fidelity(selected[source])):
                raise TelyxError("quick_reply_delivery_readback_unconfirmed")
            rows.append({**project(message),"shortcut_message_id":source})
        authorize()
        return {"shortcut_id":req.shortcut_id,"messages":rows,"basis":"native_quick_reply_delivery"}
    except Exception as exc:
        raise TelyxError("quick_reply_delivery_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
