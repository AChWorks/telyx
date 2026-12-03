# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Account-local dialog settings, read state and drafts on exact native peers."""
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256

from telethon import functions, types, utils

from .bot_api import redact_json
from .config import TelyxError
from .message_content import native_entities, projected_entities, redact_projected_links
from .native_membership import channel_reference
from .peers import describe_peer, peer_id


def dialog_context(entity,actor):
    peer=describe_peer(entity,actor_id=actor)
    try:
        input_peer=utils.get_input_peer(entity)
    except (ValueError,TypeError):
        raise TelyxError("dialog_peer_reference_unavailable") from None
    if peer.representation!="full":
        raise TelyxError("dialog_peer_reference_unavailable")
    return peer,input_peer


def mute_stamp(value):
    if value is None:
        return None
    if type(value) is int:
        return value
    return int(value.timestamp())


def draft_projection(draft,marked_id,actor):
    if draft is None or isinstance(draft,types.DraftMessageEmpty):
        return None
    if not isinstance(draft,types.DraftMessage):
        raise TelyxError("dialog_draft_representation_unavailable")
    reply=draft.reply_to
    result={"text":draft.message,"entities":projected_entities(draft.entities,draft.message),
            "no_webpage":bool(draft.no_webpage),"has_media":draft.media is not None,
            "has_rich_message":draft.rich_message is not None,
            "has_effect":draft.effect is not None,"has_suggested_post":draft.suggested_post is not None,
            "has_reply":reply is not None,
            "reply_to":reply.reply_to_msg_id if isinstance(reply,types.InputReplyToMessage) else None,
            "reply_topic_id":reply.top_msg_id if isinstance(reply,types.InputReplyToMessage) else None,
            "same_peer_reply":(reply.reply_to_peer_id is None or
                    (actor if isinstance(reply.reply_to_peer_id,types.InputPeerSelf)
                     else peer_id(reply.reply_to_peer_id))==marked_id)
                    if isinstance(reply,types.InputReplyToMessage) else None}
    mono=getattr(reply,"monoforum_peer_id",None)
    if mono is not None:
        result["reply_thread_peer_id"]=actor if isinstance(mono,types.InputPeerSelf) else peer_id(mono)
    return result


def draft_matches(draft,req,*,anchor=None):
    if draft is None:
        return not req.text and req.reply_to is None
    no_extra=not any(draft[k] for k in ("has_media","has_rich_message","has_effect","has_suggested_post"))
    anchored=(anchor is not None and draft["reply_to"]==anchor and
              draft["same_peer_reply"] and draft["reply_topic_id"] in (None,anchor))
    reply_matches=(not draft["has_reply"] or anchored) if req.reply_to is None else (
        draft["has_reply"] and draft["reply_to"]==req.reply_to and draft["same_peer_reply"] and
        (anchor is None or draft["reply_topic_id"] in (None,anchor)))
    if not req.text and req.reply_to is None:
        return no_extra and not draft["text"] and reply_matches
    return (no_extra and draft["text"]==req.text and reply_matches and
            draft["no_webpage"]==req.no_webpage and
            draft["entities"]==projected_entities(native_entities(req.entities),req.text))


SOUND_FIELDS=("ios_sound","android_sound","other_sound",
              "stories_ios_sound","stories_android_sound","stories_other_sound")


def sound_evidence(notify):
    return {name:sha256(bytes(value)).hexdigest() if value is not None else None
            for name in SOUND_FIELDS for value in (getattr(notify,name),)}


def notification_projection(notify):
    if not isinstance(notify,types.PeerNotifySettings):
        raise TelyxError("dialog_notification_snapshot_unavailable")
    return {"notifications":{"show_previews":notify.show_previews,"silent":notify.silent,
                            "mute_until":mute_stamp(notify.mute_until),
                            "stories_muted":notify.stories_muted,
                            "stories_hide_sender":notify.stories_hide_sender},
            "notification_sound_fingerprints":sound_evidence(notify)}


def notification_patch(before,notify,options):
    options=dict(options)
    if "mute_until" in options:
        raw=options["mute_until"]
        options["mute_until"]=0 if raw=="off" else 2147483647 if raw=="forever" else int(
            datetime.fromisoformat(raw).timestamp())
    expected={**before["notifications"],**options}
    # Optional native fields are ternary: retain observed explicit values.
    settings=types.InputPeerNotifySettings(**{k:v for k,v in expected.items() if v is not None},
        sound=notify.other_sound,stories_sound=notify.stories_other_sound)
    def matches(actual):
        return (all(actual["notifications"].get(k)==v or
                    (k=="mute_until" and v==0 and actual["notifications"].get(k) is None)
                    for k,v in expected.items()) and
                actual["notification_sound_fingerprints"]==before["notification_sound_fingerprints"])
    return settings,matches


async def read_dialog(client,entity,actor,check,*,project=True,include_native=False):
    peer,input_peer=dialog_context(entity,actor)
    community=peer.kind=="community"
    channel=channel_reference(entity,peer) if community else None
    if community and channel is None:
        raise TelyxError("dialog_peer_reference_unavailable")
    selector=types.InputDialogPeerCommunity(channel) if community else types.InputDialogPeer(input_peer)
    response=await client(functions.messages.GetPeerDialogsRequest([selector]))
    check()
    if not isinstance(response,types.messages.PeerDialogs):
        raise TelyxError("dialog_snapshot_unavailable")
    matches=([d for d in response.dialogs if isinstance(d,types.DialogCommunity)
              and d.community_id==entity.id] if community else
             [d for d in response.dialogs if isinstance(d,types.Dialog)
              and peer_id(d.peer)==peer.marked_id])
    if len(matches)!=1:
        raise TelyxError("dialog_snapshot_unconfirmed")
    dialog=matches[0]
    notify=dialog.notify_settings
    if community:
        value={"peer":asdict(peer),"pinned":bool(dialog.pinned),
               **notification_projection(notify),"basis":"native_community_dialog"}
        return (value,notify) if include_native else value
    value={"peer":asdict(peer),"top_message_id":dialog.top_message,
           "read_inbox_max_id":dialog.read_inbox_max_id,"read_outbox_max_id":dialog.read_outbox_max_id,
           "unread_count":dialog.unread_count,"unread_mentions_count":dialog.unread_mentions_count,
           "unread_reactions_count":dialog.unread_reactions_count,
           "unread_poll_votes_count":dialog.unread_poll_votes_count,
           "pinned":bool(dialog.pinned),"unread_mark":bool(dialog.unread_mark),
           "archived":dialog.folder_id==1,"folder_id":dialog.folder_id or 0,
           **notification_projection(notify),
           "draft":draft_projection(dialog.draft,peer.marked_id,actor),"basis":"native_peer_dialog"}
    result=redact_json(redact_projected_links(value)) if project else value
    return (result,notify) if include_native else result


ALERT_COUNTERS={"mentions":"unread_mentions_count","reactions":"unread_reactions_count",
                "poll_votes":"unread_poll_votes_count"}
ALERT_REQUESTS={"mentions":functions.messages.ReadMentionsRequest,
                "reactions":functions.messages.ReadReactionsRequest,
                "poll_votes":functions.messages.ReadPollVotesRequest}


async def clear_alerts(client,input_peer,kind,before,observe,check,authorize,*,topic_id=None,saved_peer_id=None):
    counter=ALERT_COUNTERS[kind]
    if before[counter]==0:
        return {"kind":kind,counter:0,"transition":"already_in_requested_state"}
    offset=None
    pages=0
    try:
        while True:
            check()
            authorize()
            selectors={"top_msg_id":topic_id}
            if saved_peer_id is not None:
                selectors["saved_peer_id"]=saved_peer_id
            ack=await client(ALERT_REQUESTS[kind](input_peer,**selectors))
            check()
            if not isinstance(ack,types.messages.AffectedHistory) or ack.offset<0:
                raise TelyxError("alert_read_ack_unconfirmed")
            pages+=1
            if ack.offset==0:
                break
            if offset is not None and ack.offset>=offset:
                raise TelyxError("alert_read_continuation_unconfirmed")
            offset=ack.offset
        after=await observe()
        authorize()
        if after[counter]!=0:
            raise TelyxError("alert_read_effect_unconfirmed")
    except Exception as exc:
        if pages==0:
            raise
        raise TelyxError("alert_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed",
                         acknowledged_pages=pages) from None
    return {"kind":kind,counter:0,"acknowledged_pages":pages,"transition":"requested_state_verified"}


async def change_dialog(client,entity,actor,req,method,check,authorize):
    peer,input_peer=dialog_context(entity,actor)
    before,notify=await read_dialog(client,entity,actor,check,project=False,include_native=True)
    authorize()
    community=peer.kind=="community"
    if community:
        channel=channel_reference(entity,peer)
        if channel is None:
            raise TelyxError("dialog_peer_reference_unavailable")
        # Community rows expose pin and notifications, not an independent
        # message history, archive folder or text draft.
        if method!="dialog_configure" or req.field not in ("pinned","notifications"):
            raise TelyxError("dialog_setting_not_applicable_to_community")
        dialog_peer=types.InputDialogPeerCommunity(channel)
        notify_peer=types.InputNotifyCommunity(channel)
    else:
        dialog_peer=types.InputDialogPeer(input_peer)
        notify_peer=types.InputNotifyPeer(input_peer)

    if method=="dialog_alerts_read":
        if peer.kind=="monoforum":
            raise TelyxError("dialog_alerts_require_ordinary_peer")
        async def observe():
            return await read_dialog(client,entity,actor,check,project=False)
        return redact_json({"peer":asdict(peer),"basis":"native_peer_dialog",
                            **await clear_alerts(client,input_peer,req.kind,before,observe,check,authorize)})
    if method=="dialog_configure":
        field,value=req.field,req.value
        if field=="archived":
            native=functions.folders.EditPeerFoldersRequest([types.InputFolderPeer(input_peer,int(value))])
        elif field=="pinned":
            native=functions.messages.ToggleDialogPinRequest(dialog_peer,pinned=value)
        elif field=="unread_mark":
            native=functions.messages.MarkDialogUnreadRequest(dialog_peer,unread=value)
        else:
            settings,match_notifications=notification_patch(before,notify,value)
            native=functions.account.UpdateNotifySettingsRequest(notify_peer,settings)
        def matches(actual):
            return match_notifications(actual) if field=="notifications" else actual[field]==value
    elif method=="dialog_read_history":
        maximum=(min(req.max_id,before["top_message_id"]) if req.max_id is not None
                 else before["top_message_id"])
        if maximum==0:
            return redact_json({**{k:v for k,v in before.items() if k!="draft"},
                                "transition":"already_in_requested_state","read_through":0})
        if peer.namespace=="channel":
            channel=channel_reference(entity,peer)
            if channel is None:
                raise TelyxError("dialog_peer_reference_unavailable")
            native=functions.channels.ReadHistoryRequest(channel,maximum)
        else:
            native=functions.messages.ReadHistoryRequest(input_peer,maximum)
        def matches(actual):
            return actual["read_inbox_max_id"]>=maximum
    else:
        reply=None
        if req.reply_to is not None:
            message=await client.get_messages(entity,ids=req.reply_to)
            check()
            if (not isinstance(message,types.Message) or message.id!=req.reply_to
                    or message.chat_id!=peer.marked_id):
                raise TelyxError("draft_reply_message_mismatch")
            reply=types.InputReplyToMessage(req.reply_to)
        native=functions.messages.SaveDraftRequest(input_peer,req.text,no_webpage=req.no_webpage,
                    entities=native_entities(req.entities),reply_to=reply)
        def matches(actual):
            return draft_matches(actual["draft"],req)
    def evidence(snapshot,transition):
        result={**snapshot,"transition":transition}
        if method!="dialog_draft_set":
            result.pop("draft",None)
        if method=="dialog_read_history":
            result["read_through"]=maximum
        return redact_json(redact_projected_links(result))

    if matches(before):
        return evidence(before,"already_in_requested_state")
    authorize()
    await client(native)
    try:
        check()
        after=await read_dialog(client,entity,actor,check,project=False)
        if not matches(after):
            raise TelyxError("dialog_effect_unconfirmed")
    except Exception as exc:
        raise TelyxError("dialog_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return evidence(after,"requested_state_verified")
