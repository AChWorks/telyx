# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native group/channel creation and individually verified settings."""
from dataclasses import asdict

from telethon import errors, functions, types, utils

from .bot_api import redact_json
from .config import TelyxError
from .native_membership import channel_reference, read_membership, basic_snapshot
from .native_participants import subject_reference, banned_fields
from .peers import describe_peer, peer_id

CHAT_KINDS = frozenset({"basic_group","supergroup","broadcast","gigagroup"})


def chat_context(entity, actor):
    peer = describe_peer(entity, actor_id=actor)
    if peer.kind not in CHAT_KINDS or peer.representation != "full":
        raise TelyxError("chat_management_semantics_unavailable", peer_kind=peer.kind)
    if peer.namespace == "chat":
        if entity.migrated_to is not None or entity.deactivated:
            raise TelyxError("chat_management_identity_unavailable")
        return peer, utils.get_input_peer(entity), None
    channel = channel_reference(entity, peer)
    if channel is None:
        raise TelyxError("channel_reference_unavailable")
    return peer, utils.get_input_peer(entity), channel


async def read_chat(client, entity, actor, check, *, project=True):
    peer, _, channel = chat_context(entity, actor)
    request = (functions.channels.GetFullChannelRequest(channel) if channel is not None
               else functions.messages.GetFullChatRequest(entity.id))
    response = await client(request)
    check()
    if not isinstance(response, types.messages.ChatFull):
        raise TelyxError("chat_readback_unavailable")
    native = response.full_chat
    expected = types.ChannelFull if channel is not None else types.ChatFull
    if not isinstance(native, expected) or native.id != entity.id:
        raise TelyxError("chat_readback_identity_mismatch")
    matches = [item for item in response.chats if peer_id(item) == peer.marked_id]
    if len(matches) != 1:
        raise TelyxError("chat_readback_identity_mismatch")
    actual = matches[0]
    current, _, _ = chat_context(actual, actor)
    if current.kind != peer.kind:
        raise TelyxError("chat_readback_identity_mismatch")
    value = {"peer":asdict(current), "marked_id":current.marked_id,
             "title":actual.title, "about":native.about,
             "creator":bool(actual.creator),
             "username":getattr(actual,"username",None),
             "forum":current.forum,
             "participants_count":getattr(native,"participants_count",
                                           getattr(actual,"participants_count",None)),
             "basis":"native_full_chat"}
    value.update(no_forwards=bool(actual.noforwards),
                 ttl_period=native.ttl_period or 0,
                 default_restrictions={name:bool(getattr(actual.default_banned_rights,name,None))
                                       for name in banned_fields()})
    if channel is not None:
        value.update(join_to_send=bool(actual.join_to_send),join_request=bool(actual.join_request),
                     hidden_prehistory=bool(native.hidden_prehistory),
                     participants_hidden=bool(native.participants_hidden),
                     slowmode_seconds=native.slowmode_seconds or 0,
                     forum_tabs=bool(actual.forum_tabs),
                     signatures={"enabled":bool(actual.signatures),"profiles":bool(actual.signature_profiles)})
    return redact_json(value) if project else value


async def change_chat(client, entity, actor, req, check, authorize):
    """One native setter per durable operation; no silent partial patch."""
    peer, input_peer, channel = chat_context(entity,actor)
    before = await read_chat(client,entity,actor,check,project=False)
    authorize()
    field,value=req.field,req.value
    expected=value
    channel_methods={
        "username":functions.channels.UpdateUsernameRequest,
        "join_to_send":functions.channels.ToggleJoinToSendRequest,
        "join_request":functions.channels.ToggleJoinRequestRequest,
        "hidden_prehistory":functions.channels.TogglePreHistoryHiddenRequest,
        "participants_hidden":functions.channels.ToggleParticipantsHiddenRequest,
        "slowmode_seconds":functions.channels.ToggleSlowModeRequest,
    }
    if field in channel_methods or field in ("signatures","forum"):
        if channel is None:
            raise TelyxError("chat_setting_not_supported_for_peer",field=field)
    observed=before.get(field)
    if field=="title":
        native=(functions.channels.EditTitleRequest(channel,value) if channel is not None
                else functions.messages.EditChatTitleRequest(entity.id,value))
    elif field=="about":
        native=functions.messages.EditChatAboutRequest(input_peer,value)
    elif field=="no_forwards":
        native=functions.messages.ToggleNoForwardsRequest(input_peer,value)
    elif field=="ttl_period":
        native=functions.messages.SetHistoryTTLRequest(input_peer,value)
    elif field=="default_restrictions":
        expected={**before[field],**value}
        native=functions.messages.EditChatDefaultBannedRightsRequest(
            input_peer,types.ChatBannedRights(None,**expected))
    elif field=="signatures":
        expected={**before[field],**value}
        # The native profiles flag depends on signatures being enabled.
        # Preserve omitted fields except the provider's dependent flag.
        if value.get("enabled") is False and "profiles" not in value:
            expected["profiles"]=False
        if value.get("profiles") is True and "enabled" not in value:
            expected["enabled"]=True
        native=functions.channels.ToggleSignaturesRequest(
            channel,signatures_enabled=expected["enabled"],profiles_enabled=expected["profiles"])
    elif field=="forum":
        observed={"enabled":before["forum"],"tabs":before["forum_tabs"]}
        expected={**observed,**value}
        if value.get("enabled") is False and "tabs" not in value:
            expected["tabs"]=False
        if value.get("tabs") is True and "enabled" not in value:
            expected["enabled"]=True
        native=functions.channels.ToggleForumRequest(channel,expected["enabled"],expected["tabs"])
    else:
        native=channel_methods[field](channel,value)
        if field=="username":
            observed=observed or ""
    if observed==expected:
        return redact_json({**before,"transition":"already_in_requested_state"})
    try:
        await client(native)
    except errors.ChatNotModifiedError:
        # Provider no-change is not proof until actual readback.
        pass
    try:
        check()
        after=await read_chat(client,entity,actor,check,project=False)
    except Exception as exc:
        raise TelyxError("chat_readback_unavailable",error_type=type(exc).__name__) from None
    actual=after.get(field)
    if field=="username":
        actual=actual or ""
        expected=expected.casefold()
        actual=actual.casefold()
    elif field=="forum":
        actual={"enabled":after["forum"],"tabs":after["forum_tabs"]}
    if actual!=expected:
        raise TelyxError("chat_effect_unconfirmed",field=field)
    return redact_json({**after,"transition":"requested_state_verified"})


def created_chat(response, expected, title, actor):
    """Correlate the creation service update to the exact new entity.

    An arbitrary response.chats entry or a later title search is not
    sufficient evidence to repeat, or to claim, a non-idempotent create.
    """
    if not isinstance(response,(types.Updates,types.UpdatesCombined)):
        raise TelyxError("chat_creation_acknowledgement_unconfirmed")
    candidates = []
    action_type = (types.MessageActionChatCreate if expected == "basic_group"
                   else types.MessageActionChannelCreate)
    for update in response.updates:
        if not isinstance(update,(types.UpdateNewMessage,types.UpdateNewChannelMessage)):
            continue
        msg = update.message
        if isinstance(msg,types.MessageService) and isinstance(msg.action,action_type):
            if msg.action.title != title:
                raise TelyxError("chat_creation_acknowledgement_unconfirmed")
            candidates.append(peer_id(msg.peer_id))
    if len(set(candidates)) != 1:
        raise TelyxError("chat_creation_acknowledgement_unconfirmed")
    marked = candidates[0]
    matches = [item for item in response.chats if peer_id(item)==marked]
    if len(matches)!=1:
        raise TelyxError("chat_creation_acknowledgement_unconfirmed")
    actual=matches[0]
    identity,_,_=chat_context(actual,actor)
    if identity.kind != expected or actual.title != title or not actual.creator:
        raise TelyxError("chat_creation_acknowledgement_unconfirmed")
    return actual,identity


async def prepare_creation(client,actor,req,check,authorize):
    authorize(None)
    members=[]
    for identifier in req.initial_member_ids:
        authorize(identifier)
        subject=await subject_reference(client,identifier,actor)
        check()
        members.append(utils.get_input_user(subject))
    authorize(None)
    if req.kind=="basic_group":
        native=functions.messages.CreateChatRequest(members,req.title)
        expected="basic_group"
    else:
        expected="broadcast" if req.kind=="broadcast" else "supergroup"
        native=functions.channels.CreateChannelRequest(req.title,req.about or "",
            broadcast=expected=="broadcast",megagroup=expected=="supergroup",
            forum=req.kind=="forum")

    async def invoke(progress):
        check()
        authorize(None)
        for identifier in req.initial_member_ids:
            authorize(identifier)
        response=await client(native)
        try:
            check()
            missing=[]
            if req.kind=="basic_group":
                if not isinstance(response,types.messages.InvitedUsers):
                    raise TelyxError("chat_creation_acknowledgement_unconfirmed")
                for item in response.missing_invitees:
                    if (not isinstance(item,types.MissingInvitee)
                            or item.user_id not in req.initial_member_ids):
                        raise TelyxError("chat_creation_acknowledgement_unconfirmed")
                    missing.append(item.user_id)
                response=response.updates
            entity,identity=created_chat(response,expected,req.title,actor)
            # This is verified acknowledgement identity, not yet full
            # readback. Retain it if the next native read fails.
            progress({"stage":"chat_created_acknowledgement",
                      "marked_id":identity.marked_id})
            after=await read_chat(client,entity,actor,check,project=False)
            if req.kind=="basic_group":
                snapshot=await basic_snapshot(client,identity,actor)
                check()
                creator=any(isinstance(member,types.ChatParticipantCreator)
                            and member.user_id==actor for member in snapshot.participants)
                member_ids={member.user_id for member in snapshot.participants}
                initial_members=[{"participant_id":identifier,
                    "is_member":True if identifier in member_ids else False if snapshot.complete else None}
                    for identifier in req.initial_member_ids]
            else:
                own=await read_membership(client,entity,actor)
                check()
                creator=own.state=="creator"
                initial_members=[]
            if (after["title"]!=req.title or not creator
                    or (req.kind!="basic_group" and after["about"]!=(req.about or ""))
                    or after["forum"]!=(req.kind=="forum")):
                raise TelyxError("chat_creation_readback_mismatch")
        except Exception as exc:
            raise TelyxError("chat_creation_readback_unconfirmed",
                             error_type=type(exc).__name__,
                             reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
        return redact_json({**after,"transition":"created_and_verified",
                            "missing_invitee_ids":missing,
                            "initial_members":initial_members,
                            "initial_invites_complete":not missing and all(
                                member["is_member"] is True for member in initial_members)})
    return invoke
