# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native Community management, distinct from ordinary group membership."""
from dataclasses import asdict
from telethon import functions,types,utils
from telethon.tl.types import communities

from .bot_api import redact_json
from .config import TelyxError
from .peers import describe_peer,peer_id
from .native_chats import full_chat
from .native_membership import Membership
from .native_folders import resolve_inputs

_PAGE_SIZE=100


def community_context(entity,actor):
    identity=describe_peer(entity,actor_id=actor)
    if identity.kind!="community" or identity.representation!="full":
        raise TelyxError("community_identity_unavailable")
    try:
        channel=utils.get_input_channel(entity)
    except (TypeError,ValueError):
        raise TelyxError("community_reference_unavailable") from None
    if peer_id(channel)!=identity.marked_id:
        raise TelyxError("community_identity_mismatch")
    return identity,channel


async def community_snapshot(client,entity,actor,check):
    identity,channel=community_context(entity,actor)
    response=await client(functions.channels.GetFullChannelRequest(channel))
    check()
    if not isinstance(response,types.messages.ChatFull) or not isinstance(response.full_chat,types.CommunityFull):
        raise TelyxError("community_snapshot_unavailable")
    matches=[row for row in response.chats if isinstance(row,types.Community) and row.id==entity.id]
    if len(matches)!=1 or response.full_chat.id!=entity.id:
        raise TelyxError("community_identity_mismatch")
    actual=matches[0]
    current,_=community_context(actual,actor)
    if current.marked_id!=identity.marked_id:
        raise TelyxError("community_identity_mismatch")
    links={}
    for row in response.full_chat.linked_peers:
        if not isinstance(row,types.CommunityPeer):
            raise TelyxError("community_link_snapshot_unavailable")
        marked=peer_id(row.peer)
        if marked==identity.marked_id or marked in links:
            raise TelyxError("community_link_identity_mismatch")
        links[marked]={"marked_id":marked,"visible":bool(row.visible),"can_view_history":bool(row.can_view_history)}
    return actual,response.full_chat,links


async def list_communities(client,actor,check):
    response=await client(functions.communities.GetJoinedCommunitiesRequest())
    check()
    if not isinstance(response,(types.messages.Chats,types.messages.ChatsSlice)):
        raise TelyxError("community_joined_snapshot_unavailable")
    seen=set()
    rows=[]
    for row in response.chats:
        identity=describe_peer(row,actor_id=actor)
        if identity.kind!="community" or identity.marked_id in seen:
            raise TelyxError("community_joined_identity_mismatch")
        seen.add(identity.marked_id)
        rows.append({**asdict(identity),"title":row.title,
                     "creator":bool(row.creator) if isinstance(row,types.Community) else None,
                     "collapsed":bool(row.collapsed_in_dialogs) if isinstance(row,types.Community) else None,
                     "left":bool(row.left) if isinstance(row,types.Community) else None,
                     "role":("not_member" if row.left else "creator" if row.creator else
                             "admin" if row.admin_rights is not None else "member")
                             if isinstance(row,types.Community) and not row.min else "unknown"})
    count=response.count if isinstance(response,types.messages.ChatsSlice) else len(rows)
    if type(count) is not int or count<len(rows):
        raise TelyxError("community_joined_snapshot_unavailable")
    return redact_json({"peers":rows,"complete":count==len(rows),"basis":"native_joined_communities"})


async def community_membership(client,entity,actor,check):
    identity,_=community_context(entity,actor)
    joined=await list_communities(client,actor,check)
    match=next((row for row in joined["peers"] if row["marked_id"]==identity.marked_id),None)
    role=(match["role"] if match is not None else
          "not_member" if joined["complete"] else "unknown")
    member=None if role=="unknown" else role!="not_member"
    return Membership(identity,actor,role,member,"native_joined_communities")


async def read_community(client,entity,actor,check):
    actual,native,links=await community_snapshot(client,entity,actor,check)
    identity=describe_peer(actual,actor_id=actor)
    membership=await community_membership(client,actual,actor,check)
    return redact_json({"marked_id":identity.marked_id,"peer":asdict(identity),"title":actual.title,
              "about":native.about,"is_joined":membership.is_member,"role":membership.state,
              "collapsed":bool(actual.collapsed_in_dialogs),"admins_count":native.admins_count,
              "kicked_count":native.kicked_count,"pending_link_requests":native.peer_link_requests_pending,
              "peers":list(links.values()),"basis":"native_community_snapshot"})


async def link_requests(client,entity,actor,check,*,offset=0,limit=None):
    identity,channel=community_context(entity,actor)
    rows=[]
    seen=set()
    cursors=set()
    cursor=""
    consumed=0
    def result(complete,reason=None,next_offset=None):
        return {"marked_id":identity.marked_id,"peers":rows,"complete":complete,
                "next_offset":next_offset,"reason":reason,"basis":"native_community_link_requests"}
    while True:
        size=_PAGE_SIZE if limit is None else min(_PAGE_SIZE,offset+limit-consumed)
        response=await client(functions.communities.GetPeerLinkRequestsRequest(channel,cursor,size))
        check()
        if not isinstance(response,communities.PeerLinkRequests):
            return result(False,"community_request_snapshot_unavailable")
        if (type(response.total_count) is not int or response.total_count<len(response.requests)
                or len(response.requests)>size):
            return result(False,"community_request_page_unconfirmed")
        for row in response.requests:
            if (not isinstance(row,types.CommunityPeerRequest) or row.date is None or
                    type(row.requested_by) is not int or row.requested_by<=0):
                return result(False,"community_request_snapshot_incomplete")
            marked=peer_id(row.peer)
            if marked==identity.marked_id or marked in seen:
                return result(False,"community_request_identity_mismatch")
            seen.add(marked)
            if consumed>=offset:
                rows.append({"marked_id":marked,"requested_by":row.requested_by,
                             "requested_at":row.date.isoformat(),"visible":bool(row.visible)})
            consumed+=1
        if not response.next_offset:
            return result(consumed==response.total_count,
                          None if consumed==response.total_count else "community_request_snapshot_incomplete")
        if not response.requests or response.next_offset in cursors or response.next_offset==cursor:
            return result(False,"community_request_cursor_unavailable")
        if limit is not None and consumed>=offset+limit:
            return result(False,next_offset=consumed)
        cursors.add(response.next_offset)
        cursor=response.next_offset


async def participant_chats(client,entity,actor,req,check,authorize):
    identity,channel=community_context(entity,actor)
    authorize(req.participant_id)
    subject=(await resolve_inputs(client,[req.participant_id],actor,check,authorize))[0]
    response=await client(functions.communities.GetParticipantJoinedChatsRequest(channel,subject))
    check()
    if not isinstance(response,communities.ParticipantJoinedChats):
        raise TelyxError("community_participant_chats_unavailable")
    entities={}
    for row in response.chats:
        if not isinstance(row,(types.Chat,types.ChatForbidden,types.Channel,types.ChannelForbidden)):
            raise TelyxError("community_participant_chat_identity_unconfirmed")
        entities.setdefault(row.id,[]).append(row)
    found={}
    for relation,ids in (("creator",response.creator_chat_ids),("joined",response.joined_chat_ids)):
        if len(set(ids))!=len(ids):
            raise TelyxError("community_participant_chat_identity_unconfirmed")
        for raw in ids:
            matches=entities.get(raw,[])
            if len(matches)!=1:
                raise TelyxError("community_participant_chat_identity_unconfirmed")
            mid=peer_id(matches[0])
            record=found.setdefault(mid,{"marked_id":mid,"creator":False,"joined":False})
            record[relation]=True
    return {"marked_id":identity.marked_id,"participant_id":req.participant_id,
            "peers":list(found.values()),"basis":"native_community_participant_chats"}


async def create_community(client,entity,actor,req,check,authorize,progress):
    peer,source,native=await full_chat(client,entity,actor,check)
    # A create starts from an existing exact native chat. The provider
    # decides eligibility; the new identity is never inferred by title search.
    prior=getattr(source,"linked_community_id",None)
    affected=[]
    if prior is not None:
        affected.append(peer_id(types.PeerChannel(prior)))
        authorize(affected[0])
    authorize()
    check()
    if affected:
        progress({"stage":"community_create_intent","affected_peer_ids":affected})
    response=await client(functions.communities.CreateRequest(req.title,utils.get_input_peer(source),
                         hidden=req.hidden,about=req.about))
    try:
        check()
        if not isinstance(response,(types.Updates,types.UpdatesCombined)):
            raise TelyxError("community_creation_acknowledgement_unconfirmed")
        candidates=[row for row in response.chats if isinstance(row,types.Community)
                    and row.creator and not row.min and row.title==req.title
                    and row.id!=prior]
        if len(candidates)!=1:
            raise TelyxError("community_creation_acknowledgement_unconfirmed")
        created=candidates[0]
        mid=peer_id(created)
        progress({"stage":"community_create_acknowledgement","marked_id":mid,
                  "affected_peer_ids":affected})
        actual,full,links=await community_snapshot(client,created,actor,check)
        link=links.get(peer.marked_id)
        if (not actual.creator or actual.title!=req.title or
                full.about!=(req.about or "") or link is None or link["visible"]==req.hidden):
            raise TelyxError("community_creation_effect_unconfirmed")
        if isinstance(source,types.Channel):
            _,new_source,_=await full_chat(client,source,actor,check)
            if new_source.linked_community_id!=created.id:
                raise TelyxError("community_creation_effect_unconfirmed")
        if prior is not None:
            old=await client.get_entity(affected[0])
            check()
            if peer_id(old)!=affected[0]:
                raise TelyxError("community_identity_mismatch")
            _,_,old_links=await community_snapshot(client,old,actor,check)
            if peer.marked_id in old_links:
                raise TelyxError("community_creation_effect_unconfirmed")
        return redact_json({"marked_id":mid,"source_marked_id":peer.marked_id,
                            "kind":"community","title":actual.title,"about":full.about,
                            "affected_peer_ids":affected,
                            "transition":"created_and_verified","basis":"native_community_snapshot"})
    except Exception as exc:
        raise TelyxError("community_creation_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None


async def change_community(client,entity,actor,req,method,check,authorize,progress):
    identity,channel=community_context(entity,actor)
    actual,_,links=await community_snapshot(client,entity,actor,check)
    result={"marked_id":identity.marked_id,"basis":"native_community_snapshot"}
    if method=="community_collapsed_set":
        if bool(actual.collapsed_in_dialogs)==req.collapsed:
            return {**result,"collapsed":req.collapsed,"transition":"already_in_requested_state"}
        authorize()
        check()
        await client(functions.communities.ToggleCommunityCollapsedInDialogsRequest(channel,collapsed=req.collapsed))
        try:
            observed,_,_=await community_snapshot(client,entity,actor,check)
            if bool(observed.collapsed_in_dialogs)!=req.collapsed:
                raise TelyxError("community_effect_unconfirmed")
        except Exception as exc:
            raise TelyxError("community_readback_unconfirmed",error_type=type(exc).__name__,
                             reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
        return {**result,"collapsed":req.collapsed,"transition":"requested_state_verified"}

    mid=req.marked_id
    authorize(mid)
    related=links.get(mid)
    affected={mid}
    requests=None
    if method=="community_link_set":
        expected=None if req.state=="deleted" else req.state=="visible"
        if expected is None and related is None:
            pending=await link_requests(client,entity,actor,check)
            if pending["complete"] and not any(row["marked_id"]==mid for row in pending["peers"]):
                return {**result,"related_marked_id":mid,"state":req.state,
                        "affected_peer_ids":[mid],"transition":"already_in_requested_state"}
        elif related is not None and expected==related["visible"]:
            return {**result,"related_marked_id":mid,"state":req.state,
                    "affected_peer_ids":[mid],"transition":"already_in_requested_state"}
    else:
        requests=await link_requests(client,entity,actor,check)
        if not requests["complete"] or not any(row["marked_id"]==mid for row in requests["peers"]):
            raise TelyxError("community_request_not_verified")
        expected=(next(row["visible"] for row in requests["peers"] if row["marked_id"]==mid)
                  if req.approve else related["visible"] if related is not None else None)
    other=await client.get_entity(mid)
    check()
    if peer_id(other)!=mid:
        raise TelyxError("community_link_identity_mismatch")
    try:
        selected=utils.get_input_peer(other)
    except (TypeError,ValueError):
        raise TelyxError("community_link_reference_unavailable") from None
    if peer_id(selected)!=mid:
        raise TelyxError("community_link_identity_mismatch")
    # A link may replace a relationship to another Community. Scope it
    # through the same existing peer grant and retain it for readback.
    previous=None
    if isinstance(other,types.Channel):
        _,other,_=await full_chat(client,other,actor,check,allow_monoforum=True)
        if expected is not None and (method=="community_link_set" or req.approve) and other.linked_community_id is not None:
            previous=peer_id(types.PeerChannel(other.linked_community_id))
            if previous!=identity.marked_id:
                authorize(previous)
                affected.add(previous)
    native=(functions.communities.TogglePeerLinkRequest(channel,selected,**{req.state:True})
            if method=="community_link_set" else
            functions.communities.TogglePeerLinkRequestApprovalRequest(channel,selected,reject=not req.approve))
    authorize()
    for item in affected:
        authorize(item)
    check()
    progress({"stage":"community_link_effect_intent","affected_peer_ids":sorted(affected)})
    response=await client(native)
    try:
        check()
        if response is not True:
            raise TelyxError("community_acknowledgement_unconfirmed")
        _,_,after=await community_snapshot(client,entity,actor,check)
        observed=after.get(mid)
        if (expected is None and observed is None) or (observed is not None and observed["visible"]==expected):
            if isinstance(other,types.Channel):
                _,after_peer,_=await full_chat(client,other,actor,check,allow_monoforum=True)
                if (after_peer.linked_community_id==entity.id)!=(expected is not None):
                    raise TelyxError("community_link_effect_unconfirmed")
            if method=="community_request_decide" or (expected is None and related is None):
                pending=await link_requests(client,entity,actor,check)
                if not pending["complete"] or any(row["marked_id"]==mid for row in pending["peers"]):
                    raise TelyxError("community_request_decision_unconfirmed")
            if previous is not None and previous!=identity.marked_id:
                old=await client.get_entity(previous)
                check()
                if peer_id(old)!=previous:
                    raise TelyxError("community_identity_mismatch")
                _,_,old_links=await community_snapshot(client,old,actor,check)
                if mid in old_links:
                    raise TelyxError("community_link_effect_unconfirmed")
            for identifier in affected:
                authorize(identifier)
            outcome={**result,"related_marked_id":mid,
                     "affected_peer_ids":sorted(affected),"transition":"requested_state_verified"}
            if method=="community_request_decide":
                return {**outcome,"approved":req.approve,"pending":False,
                        "linked_state":"not_linked" if expected is None else "visible" if expected else "hidden"}
            return {**outcome,"state":"deleted" if expected is None else "visible" if expected else "hidden"}
        if method=="community_link_set" and expected is not None and observed is None:
            # Link request submission is not successful linkage.
            pending=await link_requests(client,entity,actor,check)
            matching=[row for row in pending["peers"] if row["marked_id"]==mid and row["visible"]==expected]
            if len(matching)==1:
                for identifier in affected:
                    authorize(identifier)
                return {**result,"related_marked_id":mid,"state":"pending",
                        "affected_peer_ids":sorted(affected),"transition":"pending_approval_verified"}
        raise TelyxError("community_link_effect_unconfirmed")
    except Exception as exc:
        raise TelyxError("community_link_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
