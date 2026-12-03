# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Read and patch one native account blocklist, not a remote chat ban."""
from telethon import functions,types,utils

from .config import TelyxError
from .peers import peer_id,describe_peer,dialog_summary

# Per-request paging window, never a total blocklist quota.
_PAGE_SIZE=100


async def blocked_snapshot(client,actor,kind,check,*,offset=0,limit=None,subject=None):
    rows=[]
    seen=set()
    consumed=offset
    expected_count=None
    def result(complete,reason=None,next_offset=None):
        return {"kind":kind,"peers":rows,"complete":complete,"reason":reason,
                "next_offset":next_offset,"basis":"native_blocklist"}
    while True:
        size=_PAGE_SIZE if limit is None else min(_PAGE_SIZE,offset+limit-consumed)
        response=await client(functions.contacts.GetBlockedRequest(
            consumed,size,my_stories_from=kind=="stories"))
        check()
        if not isinstance(response,(types.contacts.Blocked,types.contacts.BlockedSlice)):
            return result(False,"blocklist_snapshot_unavailable")
        if len(response.blocked)>size:
            return result(False,"blocklist_page_unconfirmed")
        if isinstance(response,types.contacts.BlockedSlice):
            count=response.count
            if type(count) is not int or count<0 or (
                    expected_count is not None and expected_count!=count):
                return result(False,"blocklist_snapshot_changed")
            if expected_count is None and consumed==offset and not response.blocked and offset>=count:
                return result(True)
            if count<consumed+len(response.blocked):
                return result(False,"blocklist_snapshot_changed")
            expected_count=count
        inventory={}
        if subject is None:
            for entity in (*response.chats,*response.users):
                mid=peer_id(entity)
                if mid in inventory:
                    return result(False,"blocklist_peer_identity_mismatch")
                inventory[mid]=entity
        for item in response.blocked:
            if not isinstance(item,types.PeerBlocked):
                return result(False,"blocklist_peer_unavailable")
            mid=peer_id(item.peer_id)
            if mid in seen:
                return result(False,"blocklist_snapshot_changed")
            seen.add(mid)
            consumed+=1
            if subject is None or subject==mid:
                entity=inventory.get(mid)
                metadata=(vars(dialog_summary(describe_peer(entity,actor_id=actor),entity))
                          if entity is not None else {"marked_id":mid,"representation":"reference"})
                rows.append({**metadata,"blocked_at":item.date.isoformat() if item.date else None})
            if subject==mid:
                return result(False)
        if isinstance(response,types.contacts.Blocked):
            if expected_count is not None and consumed!=expected_count:
                return result(False,"blocklist_snapshot_incomplete")
            return result(True)
        if consumed==expected_count:
            return result(True)
        if not response.blocked:
            return result(False,"blocklist_snapshot_incomplete")
        if limit is not None and consumed>=offset+limit:
            return result(False,next_offset=consumed)


async def read_block(client,actor,req,check):
    snapshot=await blocked_snapshot(client,actor,req.kind,check,subject=req.marked_id)
    return {"kind":req.kind,"marked_id":req.marked_id,
            "blocked":True if snapshot["peers"] else False if snapshot["complete"] else None,
            "basis":"native_blocklist","reason":snapshot["reason"]}


async def change_block(client,actor,req,check,authorize):
    before=await read_block(client,actor,req,check)
    authorize(req.marked_id)
    if before["blocked"] is req.blocked:
        return {**before,"transition":"already_in_requested_state"}
    entity=await client.get_entity(req.marked_id)
    check()
    if peer_id(entity)!=req.marked_id:
        raise TelyxError("blocklist_peer_identity_mismatch")
    try:
        ref=types.InputPeerSelf() if req.marked_id==actor else utils.get_input_peer(entity)
    except (ValueError,TypeError):
        raise TelyxError("blocklist_peer_reference_unavailable") from None
    if not isinstance(ref,types.InputPeerSelf) and peer_id(ref)!=req.marked_id:
        raise TelyxError("blocklist_peer_identity_mismatch")
    authorize(req.marked_id)
    check()
    request=(functions.contacts.BlockRequest if req.blocked else functions.contacts.UnblockRequest)(
        ref,my_stories_from=req.kind=="stories")
    await client(request)
    try:
        after=await read_block(client,actor,req,check)
        if after["blocked"] is not req.blocked:
            raise TelyxError("blocklist_effect_unconfirmed")
        authorize(req.marked_id)
    except Exception as exc:
        raise TelyxError("blocklist_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return {**after,"transition":"requested_state_verified"}
