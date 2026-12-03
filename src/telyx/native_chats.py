# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native group/channel creation and individually verified settings."""
from dataclasses import asdict
from types import SimpleNamespace

from telethon import errors, functions, types, utils

from .bot_api import redact_json
from .config import TelyxError
from .native_membership import channel_reference, read_membership, basic_snapshot
from .native_participants import subject_reference, banned_fields
from .peers import describe_peer, peer_id
from .native_usernames import username_inventory,check_name,change_name

CHAT_KINDS = frozenset({"basic_group","supergroup","broadcast","gigagroup"})


def chat_context(entity, actor, *, allow_monoforum=False):
    peer = describe_peer(entity, actor_id=actor)
    if (peer.kind not in CHAT_KINDS and not (allow_monoforum and peer.kind=="monoforum")) or peer.representation != "full":
        raise TelyxError("chat_management_semantics_unavailable", peer_kind=peer.kind)
    if peer.namespace == "chat":
        if entity.migrated_to is not None or entity.deactivated:
            raise TelyxError("chat_management_identity_unavailable")
        return peer, utils.get_input_peer(entity), None
    channel = channel_reference(entity, peer)
    if channel is None:
        raise TelyxError("channel_reference_unavailable")
    return peer, utils.get_input_peer(entity), channel


def exact_chat_record(chats, marked_id):
    matches = [item for item in chats if peer_id(item) == marked_id]
    # Telegram may repeat the very same TL record for linked channel/monoforum
    # responses. Accept only identical duplicates, never conflicting snapshots.
    if not matches or any(type(row) is not type(matches[0]) or row.to_dict()!=matches[0].to_dict()
                          for row in matches[1:]):
        raise TelyxError("chat_readback_identity_mismatch",reason="peer_vector_identity",
                         matched_count=len(matches),native_types=[type(item).__name__ for item in matches])
    return matches[0]


async def full_chat(client, entity, actor, check, *, allow_monoforum=False, include_related=False):
    peer, _, channel = chat_context(entity, actor, allow_monoforum=allow_monoforum)
    request = (functions.channels.GetFullChannelRequest(channel) if channel is not None
               else functions.messages.GetFullChatRequest(entity.id))
    response = await client(request)
    check()
    if not isinstance(response, types.messages.ChatFull):
        raise TelyxError("chat_readback_unavailable")
    native = response.full_chat
    expected = types.ChannelFull if channel is not None else types.ChatFull
    if not isinstance(native, expected) or native.id != entity.id:
        raise TelyxError("chat_readback_identity_mismatch",reason="full_chat_identity",
                         native_type=type(native).__name__,expected_marked_id=peer.marked_id)
    actual = exact_chat_record(response.chats,peer.marked_id)
    current, _, _ = chat_context(actual, actor, allow_monoforum=allow_monoforum)
    if current.kind != peer.kind and not (peer.kind=="supergroup" and current.kind=="gigagroup"):
        raise TelyxError("chat_readback_identity_mismatch",reason="peer_kind_changed",
                         expected_kind=peer.kind,observed_kind=current.kind)
    return (current,actual,native,response.chats) if include_related else (current,actual,native)


def reaction_policy(native):
    if native is None:
        return None
    if isinstance(native,types.ChatReactionsNone):
        return {"mode":"none"}
    if isinstance(native,types.ChatReactionsAll):
        return {"mode":"all","allow_custom":bool(native.allow_custom)}
    if isinstance(native,types.ChatReactionsSome):
        choices=[]
        for item in native.reactions:
            if isinstance(item,types.ReactionEmoji):
                choices.append({"kind":"emoji","emoji":item.emoticon})
            elif isinstance(item,types.ReactionCustomEmoji):
                choices.append({"kind":"custom_emoji","document_id":item.document_id})
            else:
                raise TelyxError("chat_reaction_policy_unavailable")
        return {"mode":"some","reactions":choices}
    raise TelyxError("chat_reaction_policy_unavailable")


def native_reaction_policy(policy):
    if policy.mode=="none":
        return types.ChatReactionsNone()
    if policy.mode=="all":
        return types.ChatReactionsAll(allow_custom=policy.allow_custom)
    return types.ChatReactionsSome([
        types.ReactionEmoji(item.emoji) if item.kind=="emoji" else
        types.ReactionCustomEmoji(item.document_id) for item in policy.reactions])


def project_reactions(native):
    try:
        policy=reaction_policy(native.available_reactions)
    except TelyxError:
        policy=None
    return {"policy":policy,
            "reactions_limit":native.reactions_limit,
            "paid_enabled":bool(native.paid_reactions_available) if isinstance(native,types.ChannelFull) else None}


async def read_chat_usernames(client,entity,actor,check,*,include_chat=False):
    peer,actual,native=await full_chat(client,entity,actor,check)
    if not isinstance(actual,types.Channel):
        raise TelyxError("chat_usernames_unavailable",peer_kind=peer.kind)
    return {**(project_chat(peer,actual,native) if include_chat else {}),
            "marked_id":peer.marked_id,**username_inventory(actual),"basis":"native_chat_usernames"}


async def check_chat_username(client,entity,actor,req,check):
    peer,_,channel=chat_context(entity,actor)
    if channel is None:
        raise TelyxError("chat_usernames_unavailable",peer_kind=peer.kind)
    return {"marked_id":peer.marked_id,**await check_name(client,req,check,
                functions.channels.CheckUsernameRequest(channel,req.username))}


async def change_chat_username(client,entity,actor,req,action,check,authorize,*,include_chat=False):
    peer,_,channel=chat_context(entity,actor)
    if channel is None:
        raise TelyxError("chat_usernames_unavailable",peer_kind=peer.kind)
    def verify_ack(ack):
        if ack is not True:
            raise TelyxError("username_ack_unconfirmed")
    return await change_name(client,req,action,check,authorize,
        lambda:read_chat_usernames(client,entity,actor,check,include_chat=include_chat),functions.channels,(channel,),verify_ack)


def project_chat(current,actual,native):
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
    value["reactions"]=project_reactions(native)
    value["translations_disabled"]=bool(native.translations_disabled)
    if isinstance(native,types.ChannelFull):
        value.update(antispam=bool(native.antispam),autotranslation=bool(actual.autotranslation),
                     view_forum_as_messages=bool(native.view_forum_as_messages),
                     boosts_unrestrict=native.boosts_unrestrict or 0,
                     boosts_applied=native.boosts_applied,
                     join_to_send=bool(actual.join_to_send),join_request=bool(actual.join_request),
                     hidden_prehistory=bool(native.hidden_prehistory),
                     participants_hidden=bool(native.participants_hidden),
                     slowmode_seconds=native.slowmode_seconds or 0,
                     forum_tabs=bool(actual.forum_tabs),
                     signatures={"enabled":bool(actual.signatures),"profiles":bool(actual.signature_profiles)})
    return value


async def read_chat(client,entity,actor,check,*,project=True):
    value=project_chat(*await full_chat(client,entity,actor,check))
    return redact_json(value) if project else value


async def change_chat(client, entity, actor, req, check, authorize):
    """One native setter per durable operation; no silent partial patch."""
    peer, input_peer, channel = chat_context(entity,actor)
    field,value=req.field,req.value
    if field=="username":
        if channel is None:
            raise TelyxError("chat_setting_not_supported_for_peer",field=field)
        return redact_json(await change_chat_username(client,entity,actor,SimpleNamespace(username=value),
                                          "set",check,authorize,include_chat=True))
    before=await read_chat(client,entity,actor,check,project=False)
    authorize()
    expected=value
    channel_methods={
        "join_to_send":functions.channels.ToggleJoinToSendRequest,
        "join_request":functions.channels.ToggleJoinRequestRequest,
        "hidden_prehistory":functions.channels.TogglePreHistoryHiddenRequest,
        "participants_hidden":functions.channels.ToggleParticipantsHiddenRequest,
        "slowmode_seconds":functions.channels.ToggleSlowModeRequest,
        "antispam":functions.channels.ToggleAntiSpamRequest,
        "autotranslation":functions.channels.ToggleAutotranslationRequest,
        "view_forum_as_messages":functions.channels.ToggleViewForumAsMessagesRequest,
        "boosts_unrestrict":functions.channels.SetBoostsToUnblockRestrictionsRequest,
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
    elif field=="translations_disabled":
        native=functions.messages.TogglePeerTranslationsRequest(input_peer,disabled=value)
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
    if field=="forum":
        actual={"enabled":after["forum"],"tabs":after["forum_tabs"]}
    if actual!=expected:
        raise TelyxError("chat_effect_unconfirmed",field=field)
    return redact_json({**after,"transition":"requested_state_verified"})


async def change_reactions(client,entity,actor,req,check,authorize):
    peer,input_peer,_=chat_context(entity,actor)
    _,_,before=await full_chat(client,entity,actor,check)
    current=project_reactions(before)
    if req.policy is None:
        policy=before.available_reactions
        if policy is None or current["policy"] is None:
            raise TelyxError("chat_reaction_policy_unavailable")
    else:
        policy=native_reaction_policy(req.policy)
    expected={"policy":reaction_policy(policy),
              "reactions_limit":req.reactions_limit if req.reactions_limit is not None else current["reactions_limit"],
              "paid_enabled":req.paid_enabled if req.paid_enabled is not None else current["paid_enabled"]}
    if current==expected:
        return {"marked_id":peer.marked_id,"reactions":current,"transition":"already_in_requested_state"}
    authorize()
    check()
    try:
        await client(functions.messages.SetChatAvailableReactionsRequest(input_peer,policy,
            reactions_limit=req.reactions_limit,paid_enabled=req.paid_enabled))
    except errors.ChatNotModifiedError:
        pass
    try:
        _,_,after=await full_chat(client,entity,actor,check)
        observed=project_reactions(after)
        if observed!=expected:
            raise TelyxError("chat_reactions_effect_unconfirmed")
    except Exception as exc:
        raise TelyxError("chat_reactions_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return {"marked_id":peer.marked_id,"reactions":observed,"transition":"requested_state_verified"}


async def exact_basic_chat(client,chat_id,check):
    response=await client(functions.messages.GetChatsRequest([chat_id]))
    check()
    if not isinstance(response,(types.messages.Chats,types.messages.ChatsSlice)):
        raise TelyxError("chat_conversion_source_unavailable")
    matches=[row for row in response.chats if isinstance(row,types.Chat) and row.id==chat_id]
    if len(matches)!=1:
        raise TelyxError("chat_conversion_source_unavailable")
    return matches[0]


async def migrated_destination(client,source,actor,check):
    # Only the native migration pointer establishes the destination; never
    # infer it from title, a chat list entry, or a newly registered alias.
    reference=source.migrated_to
    if not isinstance(reference,types.InputChannel):
        raise TelyxError("chat_migration_destination_unavailable")
    expected=peer_id(reference)
    response=await client(functions.channels.GetFullChannelRequest(reference))
    check()
    if not isinstance(response,types.messages.ChatFull) or not isinstance(response.full_chat,types.ChannelFull):
        raise TelyxError("chat_migration_destination_unavailable")
    full=response.full_chat
    matches=[row for row in response.chats if isinstance(row,types.Channel) and peer_id(row)==expected]
    if (len(matches)!=1 or peer_id(types.PeerChannel(full.id))!=expected or
            full.migrated_from_chat_id!=source.id):
        raise TelyxError("chat_migration_identity_mismatch")
    destination=describe_peer(matches[0],actor_id=actor)
    if destination.representation!="full" or destination.kind not in ("supergroup","gigagroup"):
        raise TelyxError("chat_migration_identity_mismatch")
    return {"source_marked_id":peer_id(source),"destination_marked_id":expected,
            "destination_kind":destination.kind,"migrated_from_max_id":full.migrated_from_max_id,
            "basis":"native_reciprocal_migration","local_association_changed":False}


async def convert_chat(client,entity,actor,req,check,authorize,progress):
    peer=describe_peer(entity,actor_id=actor)
    authorize()
    if req.kind=="supergroup":
        if peer.kind!="basic_group" or peer.representation!="full":
            raise TelyxError("chat_conversion_source_kind_mismatch")
        source=await exact_basic_chat(client,entity.id,check)
        if source.migrated_to is not None:
            return {**await migrated_destination(client,source,actor,check),
                    "transition":"already_in_requested_state"}
        if source.deactivated:
            raise TelyxError("chat_conversion_source_unavailable")
        authorize()
        check()
        await client(functions.messages.MigrateChatRequest(source.id))
        try:
            check()
            after=await exact_basic_chat(client,entity.id,check)
            if not isinstance(after.migrated_to,types.InputChannel):
                raise TelyxError("chat_migration_identity_unconfirmed")
            progress({"stage":"chat_migration_source_pointer","source_marked_id":peer.marked_id,
                      "destination_marked_id":peer_id(after.migrated_to)})
            result=await migrated_destination(client,after,actor,check)
        except Exception as exc:
            raise TelyxError("chat_migration_readback_unconfirmed",error_type=type(exc).__name__,
                             reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
        return {**result,"transition":"requested_state_verified"}
    if peer.kind not in ("supergroup","gigagroup") or peer.representation!="full":
        raise TelyxError("chat_conversion_source_kind_mismatch")
    current,actual,_=await full_chat(client,entity,actor,check)
    result={"source_marked_id":current.marked_id,"destination_marked_id":current.marked_id,
            "destination_kind":"gigagroup","basis":"native_full_chat","local_association_changed":False}
    if current.kind=="gigagroup":
        return {**result,"transition":"already_in_requested_state"}
    _,_,channel=chat_context(actual,actor)
    authorize()
    check()
    await client(functions.channels.ConvertToGigagroupRequest(channel))
    try:
        after,_,_=await full_chat(client,actual,actor,check)
        if after.kind!="gigagroup":
            raise TelyxError("chat_conversion_effect_unconfirmed")
    except Exception as exc:
        raise TelyxError("chat_conversion_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return {**result,"transition":"requested_state_verified"}


def linked_channel_id(raw):
    return peer_id(types.PeerChannel(raw)) if raw is not None else None


async def read_chat_links(client,entity,actor,check):
    identity=describe_peer(entity,actor_id=actor)
    if identity.kind=="basic_group":
        actual=await exact_basic_chat(client,entity.id,check)
        links=[] if actual.migrated_to is None else [
            {"relation":"migrated_to","marked_id":peer_id(actual.migrated_to)}]
        return {"marked_id":identity.marked_id,"peers":links,"basis":"native_chat_links"}
    peer,actual,native=await full_chat(client,entity,actor,check,allow_monoforum=True)
    links=[]
    for relation,raw in (("discussion",native.linked_chat_id),
                         ("monoforum_parent" if peer.kind=="monoforum" else "monoforum",actual.linked_monoforum_id),
                         ("community",actual.linked_community_id)):
        if raw is not None:
            links.append({"relation":relation,"marked_id":linked_channel_id(raw)})
    if native.migrated_from_chat_id is not None:
        links.append({"relation":"migrated_from","marked_id":peer_id(types.PeerChat(native.migrated_from_chat_id))})
    return {"marked_id":peer.marked_id,"peers":links,"basis":"native_chat_links"}


async def resolve_chat(client,marked,actor,check):
    entity=await client.get_entity(marked)
    check()
    if peer_id(entity)!=marked:
        raise TelyxError("chat_related_identity_mismatch")
    return await full_chat(client,entity,actor,check)


async def change_discussion(client,entity,actor,req,check,authorize,progress):
    peer,broadcast,before=await full_chat(client,entity,actor,check)
    if peer.kind!="broadcast":
        raise TelyxError("chat_discussion_broadcast_required")
    previous=linked_channel_id(before.linked_chat_id)
    desired=req.group_id
    affected={mid for mid in (previous,desired) if mid is not None}
    for mid in affected:
        authorize(mid)
    group=types.InputChannelEmpty()
    previous_broadcast=None
    if desired is not None:
        related,actual,group_full=await resolve_chat(client,desired,actor,check)
        if related.kind!="supergroup":
            raise TelyxError("chat_discussion_supergroup_required")
        _,_,group=chat_context(actual,actor)
        previous_broadcast=linked_channel_id(group_full.linked_chat_id)
        if previous_broadcast is not None and previous_broadcast!=peer.marked_id:
            authorize(previous_broadcast)
            affected.add(previous_broadcast)
    result={"marked_id":peer.marked_id,"group_id":desired,
            "affected_peer_ids":sorted(affected),"basis":"native_discussion_links"}
    if previous==desired and (desired is None or previous_broadcast==peer.marked_id):
        return {**result,"transition":"already_in_requested_state"}
    _,_,channel=chat_context(broadcast,actor)
    authorize()
    for mid in affected:
        authorize(mid)
    check()
    # Retain the complete authorized affected set, including former
    # counterparts, before an ambiguous provider response can interrupt.
    progress({"stage":"discussion_effect_intent","affected_peer_ids":sorted(affected)})
    try:
        response=await client(functions.channels.SetDiscussionGroupRequest(channel,group))
        if response is not True:
            raise TelyxError("chat_discussion_acknowledgement_unconfirmed")
    except errors.LinkNotModifiedError:
        pass
    try:
        check()
        _,_,after=await full_chat(client,broadcast,actor,check)
        if linked_channel_id(after.linked_chat_id)!=desired:
            raise TelyxError("chat_discussion_effect_unconfirmed")
        if desired is not None:
            _,_,actual=await resolve_chat(client,desired,actor,check)
            if linked_channel_id(actual.linked_chat_id)!=peer.marked_id:
                raise TelyxError("chat_discussion_effect_unconfirmed")
        if previous is not None and previous!=desired:
            _,_,actual=await resolve_chat(client,previous,actor,check)
            if linked_channel_id(actual.linked_chat_id)==peer.marked_id:
                raise TelyxError("chat_discussion_effect_unconfirmed")
        if previous_broadcast is not None and previous_broadcast!=peer.marked_id:
            _,_,actual=await resolve_chat(client,previous_broadcast,actor,check)
            if linked_channel_id(actual.linked_chat_id)==desired:
                raise TelyxError("chat_discussion_effect_unconfirmed")
        for mid in affected:
            authorize(mid)
    except Exception as exc:
        raise TelyxError("chat_discussion_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return {**result,"transition":"requested_state_verified"}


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
