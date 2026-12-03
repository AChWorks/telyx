# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native participant inspection and explicitly selected administrator rights."""
from dataclasses import asdict
from inspect import signature

from telethon import functions, types, utils

from .bot_api import redact_json
from .config import TelyxError
from .native_membership import (relationship, basic_snapshot, channel_reference,
                                _basic_state, _channel_state, Membership)
from .peers import describe_peer, peer_id, peer_namespace

# Native SDK's GetParticipants per-request window, not a total listing cap.
_PARTICIPANTS_PAGE_SIZE = 200


def admin_fields():
    return tuple(signature(types.ChatAdminRights).parameters)


def rights_projection(value, expected):
    if not isinstance(value,expected):
        return None
    return {name: (getattr(value,name).isoformat() if name == "until_date" and getattr(value,name) else
                   None if name == "until_date" else bool(getattr(value,name)))
            for name in signature(expected).parameters}


def participant_projection(membership, native, *, project=True):
    value=asdict(membership)
    value["participant_id"]=value.pop("user_id")
    value.update(admin_rights=rights_projection(getattr(native,"admin_rights",None),types.ChatAdminRights),
                 banned_rights=rights_projection(getattr(native,"banned_rights",None),types.ChatBannedRights),
                 rank=getattr(native,"rank",None), can_edit=getattr(native,"can_edit",None))
    return redact_json(value) if project else value


async def subject_reference(client, subject_id, actor):
    if subject_id == actor:
        return types.InputPeerSelf()
    entity = await client.get_entity(subject_id)
    if peer_id(entity) != subject_id:
        raise TelyxError("participant_identity_mismatch")
    try:
        return utils.get_input_peer(entity)
    except (ValueError,TypeError):
        raise TelyxError("participant_reference_unavailable") from None


async def read_participant(client, entity, actor, subject_id, check_context, *, subject=None, project=True):
    peer = describe_peer(entity,actor_id=actor)
    if peer.namespace == "chat" and peer_namespace(subject_id) != "user":
        raise TelyxError("basic_group_user_required")
    if peer.namespace == "channel" and subject is None:
        subject = await subject_reference(client,subject_id,actor)
        check_context()
    result,native=await relationship(client,entity,actor,subject_id,subject)
    check_context()
    return participant_projection(result,native,project=project)


def participant_id(native):
    if isinstance(native,(types.ChannelParticipantBanned,types.ChannelParticipantLeft)):
        return peer_id(native.peer)
    value=getattr(native,"user_id",None)
    return value if type(value) is int and value > 0 else None


async def list_participants(client, entity, actor, offset, limit, mode, query, check_context):
    peer=describe_peer(entity,actor_id=actor)
    def page(rows,complete,next_offset=None,reason=None):
        return {"peer":asdict(peer),"participants":rows,"complete":complete,
                "next_offset":next_offset,"reason":reason,"basis":"native_participants"}
    if peer.namespace == "user":
        raise TelyxError("membership_chat_required")
    if peer.kind in ("community","monoforum"):
        return page([],False,reason="membership_semantics_unqualified")
    if peer.namespace == "chat":
        snapshot=await basic_snapshot(client,peer,actor)
        check_context()
        if mode not in ("recent","admins"):
            raise TelyxError("basic_group_filter_unavailable")
        rows=[]
        for item in snapshot.participants:
            state,member=_basic_state(item,item.user_id)
            if mode=="admins" and state not in ("admin","creator"):
                continue
            rows.append(participant_projection(Membership(peer,item.user_id,state,member,snapshot.basis),item))
        selection=rows[offset:offset+limit]
        next_offset=offset+len(selection) if offset+len(selection)<len(rows) else None
        return page(selection,snapshot.complete and next_offset is None,next_offset,
                    None if snapshot.complete else snapshot.basis)

    channel=channel_reference(entity,peer)
    if channel is None:
        return page([],False,reason="channel_reference_unavailable")
    filter_class={"recent":types.ChannelParticipantsRecent,"admins":types.ChannelParticipantsAdmins,
                  "search":types.ChannelParticipantsSearch,"restricted":types.ChannelParticipantsBanned,
                  "kicked":types.ChannelParticipantsKicked}[mode]
    provider_filter=filter_class(query or "") if mode in ("search","restricted","kicked") else filter_class()
    rows,seen=[],set()
    cursor=offset
    remaining=limit
    complete=False
    incomplete=False
    while remaining:
        size=min(remaining,_PARTICIPANTS_PAGE_SIZE)
        response=await client(functions.channels.GetParticipantsRequest(
            channel,provider_filter,cursor,size,0))
        check_context()
        if not isinstance(response,types.channels.ChannelParticipants):
            return page(rows,False,None,"participants_snapshot_unavailable")
        count=len(response.participants)
        if count>size:
            raise TelyxError("participants_page_unconfirmed")
        for native in response.participants:
            marked=participant_id(native)
            if marked is None or marked in seen:
                incomplete=True
                continue
            seen.add(marked)
            state,member,basis=_channel_state(native,marked)
            if state=="unknown":
                incomplete=True
                continue
            rows.append(participant_projection(Membership(peer,marked,state,member,basis),native))
        cursor+=count
        remaining-=count
        if count==0:
            complete=cursor>=response.count
            return page(rows,complete and not incomplete,None,
                        "participant_snapshot_incomplete" if incomplete or not complete else None)
        if cursor>=response.count:
            complete=True
            break
    return page(rows,complete and not incomplete,None if complete else cursor,
                "participant_snapshot_incomplete" if incomplete else None)


async def change_admin(client, entity, actor, subject_id, subject, request, check_context, check_authority):
    """Preserve actual native rights unless explicitly patched; verify readback."""
    check_context()
    check_authority()
    before=await read_participant(client,entity,actor,subject_id,check_context,subject=subject,project=False)
    check_authority()
    if before["state"] == "creator":
        raise TelyxError("ownership_transfer_required")
    if before["is_member"] is not True:
        raise TelyxError("participant_membership_unconfirmed")
    peer=describe_peer(entity,actor_id=actor)
    input_user=types.InputUserSelf() if subject_id==actor else utils.get_input_user(subject)
    if peer.namespace=="chat":
        if request.rights is not None or request.rank is not None:
            raise TelyxError("basic_group_admin_rights_unavailable")
        if (before["state"]=="admin") == request.is_admin:
            return redact_json({**before,"transition":"already_in_requested_state"})
        native=functions.messages.EditChatAdminRequest(entity.id,input_user,request.is_admin)
        desired_rights=None
        desired_rank=None
    elif peer.kind in ("supergroup","broadcast","gigagroup"):
        channel=channel_reference(entity,peer)
        if channel is None:
            raise TelyxError("channel_reference_unavailable")
        current=before["admin_rights"]
        if before["state"]=="admin" and current is None:
            raise TelyxError("admin_rights_unavailable")
        current=current or dict.fromkeys(admin_fields(),False)
        desired_rights=({**current,**(request.rights or {})} if request.is_admin
                        else dict.fromkeys(admin_fields(),False))
        if request.is_admin and not any(desired_rights.values()):
            raise TelyxError("admin_rights_required")
        desired_rank=(request.rank if request.rank is not None else before.get("rank") or "") if request.is_admin else ""
        if ((before["state"]=="admin")==request.is_admin and current==desired_rights
                and (before.get("rank") or "")==desired_rank):
            return redact_json({**before,"transition":"already_in_requested_state"})
        native=functions.channels.EditAdminRequest(channel,input_user,types.ChatAdminRights(**desired_rights),
                                                   rank=desired_rank)
    else:
        raise TelyxError("membership_semantics_unqualified")
    await client(native)
    try:
        check_context()
        after=await read_participant(client,entity,actor,subject_id,check_context,subject=subject,project=False)
    except Exception as exc:
        raise TelyxError("admin_readback_unavailable",error_type=type(exc).__name__) from None
    if after["is_member"] is not True or (after["state"]=="admin")!=request.is_admin:
        raise TelyxError("admin_effect_unconfirmed")
    if desired_rights is not None and request.is_admin:
        if after["admin_rights"]!=desired_rights or (after.get("rank") or "")!=desired_rank:
            raise TelyxError("admin_rights_readback_mismatch")
    return redact_json({**after,"transition":"requested_state_verified"})
