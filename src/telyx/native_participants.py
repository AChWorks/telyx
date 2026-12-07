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
ADMIN_SUBMISSION_STAGE = "participant_admin_submission"


def admin_fields():
    return tuple(signature(types.ChatAdminRights).parameters)


def equivalent_admin_rights(expected, observed):
    """Compare effective MTProto rights, including the implied other flag.

    Telegram may return other=True with any concrete administrative right.
    Preserve the actual readback and compare every concrete flag exactly.
    With no concrete right, other is independently significant.
    """
    if expected is None or observed is None:
        return expected == observed
    def effective(rights):
        return {**rights, "other":bool(rights.get("other") or
                    any(value for name,value in rights.items() if name!="other"))}
    return effective(expected)==effective(observed)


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
    if peer.kind=="monoforum":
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


async def change_admin(client, entity, actor, subject_id, subject, request, check_context, check_authority, *, progress):
    """Preserve actual native rights unless explicitly patched; verify readback."""
    check_context()
    check_authority()
    before=await read_participant(client,entity,actor,subject_id,check_context,subject=subject,project=False)
    check_authority()
    if before["state"] == "creator":
        raise TelyxError("ownership_transfer_required")
    peer=describe_peer(entity,actor_id=actor)
    # A Community may grant an administrative role to an exact user
    # without ordinary group membership. Native EditAdmin determines eligibility.
    if peer.kind=="community" and not request.is_admin and before["is_member"] is False:
        return redact_json({**before,"transition":"already_in_requested_state"})
    # Telegram broadcast channels only admit bots as administrators
    # (InviteToChannel rejects USER_BOT). Verify the exact native bot
    # and definite absence; EditAdmin is the supported admission path.
    admit_broadcast_bot=False
    if (peer.kind=="broadcast" and request.is_admin and before["state"]=="not_member"
            and before["is_member"] is False and before["banned_rights"] is None):
        native_user=await client.get_entity(subject_id)
        check_context()
        check_authority()
        if peer_id(native_user)!=subject_id:
            raise TelyxError("participant_identity_mismatch")
        admit_broadcast_bot=(isinstance(native_user,types.User) and native_user.bot is True
                             and not native_user.min and not native_user.deleted)
    if before["is_member"] is not True and not (admit_broadcast_bot or
            (peer.kind=="community" and request.is_admin and before["is_member"] is False)):
        raise TelyxError("participant_membership_unconfirmed")
    input_user=types.InputUserSelf() if subject_id==actor else utils.get_input_user(subject)
    if peer.namespace=="chat":
        if request.rights is not None or request.rank is not None:
            raise TelyxError("basic_group_admin_rights_unavailable")
        if (before["state"]=="admin") == request.is_admin:
            return redact_json({**before,"transition":"already_in_requested_state"})
        native=functions.messages.EditChatAdminRequest(entity.id,input_user,request.is_admin)
        desired_rights=None
        desired_rank=None
    elif peer.kind in ("supergroup","broadcast","gigagroup","community"):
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
        if ((before["state"]=="admin")==request.is_admin and equivalent_admin_rights(desired_rights,current)
                and (before.get("rank") or "")==desired_rank):
            return redact_json({**before,"transition":"already_in_requested_state"})
        native=functions.channels.EditAdminRequest(channel,input_user,types.ChatAdminRights(**desired_rights),
                                                   rank=desired_rank)
    else:
        raise TelyxError("membership_semantics_unqualified")
    progress({"stage":ADMIN_SUBMISSION_STAGE,"participant_id":subject_id})
    await client(native)
    try:
        check_context()
        after=await read_participant(client,entity,actor,subject_id,check_context,subject=subject,project=False)
    except Exception as exc:
        raise TelyxError("admin_readback_unavailable",error_type=type(exc).__name__) from None
    if ((after["state"]=="admin")!=request.is_admin or
            after["state"] in ("unknown","creator") or
            (after["is_member"] is not True and not (peer.kind=="community" and
             not request.is_admin and after["is_member"] is False))):
        raise TelyxError("admin_effect_unconfirmed")
    check_authority()
    if desired_rights is not None and request.is_admin:
        if not equivalent_admin_rights(desired_rights,after["admin_rights"]) or (after.get("rank") or "")!=desired_rank:
            raise TelyxError("admin_rights_readback_mismatch")
    return redact_json({**after,"transition":"requested_state_verified"})


def banned_fields():
    return tuple(name for name in signature(types.ChatBannedRights).parameters
                 if name != "until_date")


def expiry(value):
    """Telegram represents an unlimited duration as an absent/zero date."""
    from datetime import datetime, timezone
    if value is None:
        return None
    actual = datetime.fromisoformat(value) if isinstance(value,str) else value
    if actual.tzinfo is None:
        actual = actual.replace(tzinfo=timezone.utc)
    actual = actual.astimezone(timezone.utc).replace(microsecond=0)
    return None if actual.timestamp()==0 else actual


async def remove_channel_member(client, entity, actor, req, subject, channel, before, check, authorize, progress):
    """Remove, rather than permanently ban, an exact current member.

    Telegram's native kick is ban followed by clearing the access ban.
    Preserve the observed individual restrictions, journal the compensation
    parameters before submission, and never replay an uncertain phase.
    """
    current=before["banned_rights"]
    if before["state"]=="restricted" and current is None:
        raise TelyxError("participant_restrictions_unavailable")
    flags={name:bool((current or {}).get(name)) for name in banned_fields()}
    previous_expiry=expiry((current or {}).get("until_date"))
    if not any(flags.values()):
        previous_expiry=None
    restore={"rights":flags,"until_date":previous_expiry.isoformat() if previous_expiry else "forever"}
    progress({"stage":"participant_removal_ban_submitting","restore":restore})
    await client(functions.channels.EditBannedRequest(channel,subject,
                 types.ChatBannedRights(None,**{**flags,"view_messages":True})))
    try:
        check()
        removed=await read_participant(client,entity,actor,req.participant_id,check,
                                       subject=subject,project=False)
        if removed["is_member"] is not False or not (removed["banned_rights"] or {}).get("view_messages"):
            raise TelyxError("participant_removal_ban_unconfirmed")
        progress({"stage":"participant_removal_ban_verified","restore":restore})
        authorize()
        progress({"stage":"participant_removal_restore_submitting","restore":restore})
        await client(functions.channels.EditBannedRequest(channel,subject,
                     types.ChatBannedRights(previous_expiry,**flags)))
        check()
        after=await read_participant(client,entity,actor,req.participant_id,check,
                                     subject=subject,project=False)
        observed=after["banned_rights"] or {}
        if (after["is_member"] is not False
                or {name:bool(observed.get(name)) for name in banned_fields()}!=flags
                or expiry(observed.get("until_date"))!=previous_expiry):
            raise TelyxError("participant_removal_restore_unconfirmed")
        progress({"stage":"participant_removal_verified"})
    except Exception as exc:
        raise TelyxError("participant_removal_incomplete",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else type(exc).__name__) from None
    return redact_json({**after,"transition":"requested_state_verified"})


async def change_participant(client, entity, actor, req, subject, method, check, authorize, progress):
    """Native exact-member mutation with verified membership and rights."""
    peer=describe_peer(entity,actor_id=actor)
    before=await read_participant(client,entity,actor,req.participant_id,check,subject=subject,project=False)
    authorize()
    if method=="participant_invite" and before["is_member"] is True:
        return redact_json({**before,"transition":"already_in_requested_state"})
    if before["state"]=="creator":
        raise TelyxError("ownership_transfer_required")
    if before["is_member"] is None:
        raise TelyxError("participant_membership_unconfirmed")
    channel=channel_reference(entity,peer) if peer.namespace=="channel" else None
    if peer.namespace=="channel" and channel is None:
        raise TelyxError("channel_reference_unavailable")
    if method=="participant_invite":
        user=types.InputUserSelf() if req.participant_id==actor else utils.get_input_user(subject)
        native=(functions.channels.InviteToChannelRequest(channel,[user])
                if channel is not None else functions.messages.AddChatUserRequest(entity.id,user,req.history_limit))
    elif method=="participant_remove":
        if before["is_member"] is False:
            return redact_json({**before,"transition":"already_in_requested_state"})
        if channel is not None:
            if req.participant_id==actor:
                native=functions.channels.LeaveChannelRequest(channel)
            else:
                return await remove_channel_member(client,entity,actor,req,subject,channel,before,
                                                   check,authorize,progress)
        else:
            user=types.InputUserSelf() if req.participant_id==actor else utils.get_input_user(subject)
            native=functions.messages.DeleteChatUserRequest(entity.id,user,revoke_history=False)
    else:
        if channel is None:
            raise TelyxError("participant_restrictions_unavailable")
        # Patch the individual native rights, not the group's default
        # permissions. Omitted flags and expiry retain the observed state.
        current=before["banned_rights"]
        if before["state"]=="restricted" and current is None:
            raise TelyxError("participant_restrictions_unavailable")
        flags={name:bool((current or {}).get(name)) for name in banned_fields()}
        desired={**flags,**req.rights}
        before_expiry=expiry((current or {}).get("until_date"))
        desired_expiry=(before_expiry if req.until_date is None else
                        None if req.until_date=="forever" else expiry(req.until_date))
        if not any(desired.values()):
            desired_expiry=None
        if desired==flags and desired_expiry==before_expiry:
            return redact_json({**before,"transition":"already_in_requested_state"})
        native=functions.channels.EditBannedRequest(channel,subject,
                  types.ChatBannedRights(desired_expiry,**desired))

    response=await client(native)
    try:
        check()
        missing=False
        if method=="participant_invite":
            if not isinstance(response,types.messages.InvitedUsers):
                raise TelyxError("participant_invite_acknowledgement_unconfirmed")
            for item in response.missing_invitees:
                if not isinstance(item,types.MissingInvitee) or item.user_id!=req.participant_id:
                    raise TelyxError("participant_invite_acknowledgement_unconfirmed")
                missing=True
        after=await read_participant(client,entity,actor,req.participant_id,check,subject=subject,project=False)
        if method=="participant_invite":
            if after["is_member"] is not True:
                if missing and after["is_member"] is False:
                    # The provider explicitly reported that this exact user
                    # was not invited. Do not equate a missing invitee to success.
                    raise InviteNotAccepted("participant_invite_not_accepted")
                raise TelyxError("participant_invite_effect_unconfirmed")
        elif method=="participant_remove":
            if after["is_member"] is not False:
                raise TelyxError("participant_removal_effect_unconfirmed")
        else:
            if after["is_member"] is None:
                raise TelyxError("participant_restrictions_effect_unconfirmed")
            actual=after["banned_rights"] or {}
            actual_flags={name:bool(actual.get(name)) for name in banned_fields()}
            if actual_flags!=desired or expiry(actual.get("until_date"))!=desired_expiry:
                raise TelyxError("participant_restrictions_readback_mismatch")
    except InviteNotAccepted:
        raise
    except Exception as exc:
        raise TelyxError("participant_effect_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return redact_json({**after,"transition":"requested_state_verified"})


class InviteNotAccepted(TelyxError):
    """Explicit provider missing-invitee response, corroborated by readback."""
