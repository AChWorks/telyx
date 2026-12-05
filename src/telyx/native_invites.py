# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Scoped native invite administration and importers; private links and provider cursors stay in memory."""
from dataclasses import asdict

from telethon import functions, types, utils

from .config import TelyxError
from .native_chats import chat_context
from .native_participants import read_participant
from .peers import peer_id

# Transport batch size, not a total result cap.
_PAGE_SIZE = 100


async def importer_snapshot(client, entity, actor, check, *, offset=0, limit=None,
                            subject_id=None, link=None, mode="pending", detailed=False):
    peer, input_peer, _ = chat_context(entity, actor)
    cursor_date, cursor_user = None, types.InputUserEmpty()
    seen = set()
    rows = []
    consumed = 0
    error_prefix="invite_importer" if detailed else "join_request"

    def result(complete, next_offset=None, reason=None):
        return {"peer": asdict(peer), "participants": rows, "complete": complete,
                "next_offset": next_offset, "reason": reason,
                "basis": "native_invite_importers" if detailed else "native_join_requests"}

    while True:
        size = _PAGE_SIZE if limit is None else min(_PAGE_SIZE, offset + limit - consumed)
        response = await client(functions.messages.GetChatInviteImportersRequest(
            input_peer, cursor_date, cursor_user, size, requested=True if mode=="pending" else None,
            subscription_expired=True if mode=="expired_subscription" else None,link=link))
        check()
        if not isinstance(response, types.messages.ChatInviteImporters):
            return result(False, reason=error_prefix+"_snapshot_unavailable")
        items = response.importers
        if (len(items)>size or type(response.count) is not int or response.count<len(items)):
            raise TelyxError(error_prefix+"_page_unconfirmed")
        for item in items:
            if (not isinstance(item, types.ChatInviteImporter) or bool(item.requested)!=(mode=="pending")
                    or type(item.user_id) is not int or item.user_id <= 0
                    or item.date is None or item.user_id in seen
                    or (detailed and item.approved_by is not None and
                        (type(item.approved_by) is not int or item.approved_by<=0))):
                return result(False, reason=error_prefix+"_snapshot_incomplete")
            seen.add(item.user_id)
            if subject_id is not None:
                if item.user_id == subject_id:
                    rows.append({"participant_id": item.user_id, "requested_at": item.date.isoformat(),
                                 "via_chatlist": bool(item.via_chatlist)})
                    return result(False)
            elif consumed >= offset:
                if detailed:
                    rows.append({"participant_id":item.user_id,"imported_at":item.date.isoformat(),
                                 "requested":bool(item.requested),"via_chatlist":bool(item.via_chatlist),
                                 "approved_by":item.approved_by})
                else:
                    rows.append({"participant_id": item.user_id, "requested_at": item.date.isoformat(),
                                 "via_chatlist": bool(item.via_chatlist)})
            consumed += 1
        if consumed >= response.count:
            return result(True)
        if not items:
            return result(False, reason=error_prefix+"_snapshot_incomplete")
        if limit is not None and consumed >= offset + limit:
            return result(False, consumed)
        last = items[-1]
        matches = [user for user in response.users
                   if isinstance(user, types.User) and user.id == last.user_id]
        if len(matches) != 1:
            return result(False, reason=error_prefix+"_cursor_unavailable")
        try:
            cursor_user = utils.get_input_user(matches[0])
        except (ValueError, TypeError):
            return result(False, reason=error_prefix+"_cursor_unavailable")
        cursor_date = last.date


async def pending_requests(client,entity,actor,check,*,offset=0,limit=None,subject_id=None):
    return await importer_snapshot(client,entity,actor,check,offset=offset,limit=limit,
                                   subject_id=subject_id)


async def decide_request(client, entity, actor, req, subject, check, authorize):
    peer, input_peer, _ = chat_context(entity, actor)
    check()
    authorize()
    before = await pending_requests(client, entity, actor, check, subject_id=req.participant_id)
    if not before["participants"]:
        if not before["complete"]:
            raise TelyxError("join_request_snapshot_incomplete")
        # Absence is not evidence of who approved or declined a request.
        raise TelyxError("join_request_not_pending")
    authorize()
    user = utils.get_input_user(subject)
    await client(functions.messages.HideChatJoinRequestRequest(input_peer, user, approved=req.approve))
    try:
        check()
        after = await pending_requests(client, entity, actor, check, subject_id=req.participant_id)
        if not after["complete"] or after["participants"]:
            raise TelyxError("join_request_decision_unconfirmed")
        participant = await read_participant(client, entity, actor, req.participant_id, check, subject=subject)
        if participant["is_member"] is not req.approve:
            raise TelyxError("join_request_membership_unconfirmed")
    except Exception as exc:
        raise TelyxError("join_request_readback_unconfirmed", error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return {"peer": asdict(peer), "participant_id": req.participant_id,
            "pending": False, "approved": req.approve, "is_member": participant["is_member"],
            "transition": "requested_state_verified"}


def invite_ref(invite):
    from hashlib import sha256
    from .models import normalize_invite
    if not isinstance(invite, types.ChatInviteExported):
        raise TelyxError("exported_invite_unavailable")
    try:
        value=normalize_invite(invite.link)
    except (ValueError,TypeError):
        raise TelyxError("exported_invite_identity_unavailable") from None
    return sha256(value.encode()).hexdigest()


def invite_stamp(value):
    from datetime import timezone
    return value.astimezone(timezone.utc).isoformat() if value is not None and value.timestamp()!=0 else None


def invite_projection(invite):
    from .models import normalize_invite
    from .bot_api import redact
    ref=invite_ref(invite)
    title=invite.title
    if title is not None:
        title=redact(title,known_tokens=(invite.link,normalize_invite(invite.link)))
    pricing=invite.subscription_pricing
    return {"invite_ref":ref,"admin_id":invite.admin_id,"created_at":invite_stamp(invite.date),
            "revoked":bool(invite.revoked),"permanent":bool(invite.permanent),
            "request_needed":bool(invite.request_needed),"expires_at":invite_stamp(invite.expire_date),
            "usage_limit":invite.usage_limit or 0,"usage":invite.usage,"requested":invite.requested,
            "title":title,"paid_subscription":pricing is not None}


async def exported_invites(client, entity, actor, req, check, *, find=False, subject=None):
    peer, input_peer, _=chat_context(entity,actor)
    admin_id=req.admin_id if req.admin_id is not None else actor
    admin=utils.get_input_user(subject) if subject is not None else types.InputUserSelf()
    offset_date, offset_link=None,None
    seen=set()
    rows=[]
    consumed=0
    offset=0 if find else req.offset
    limit=None if find else req.limit
    while True:
        size=_PAGE_SIZE if limit is None else min(_PAGE_SIZE,offset+limit-consumed)
        response=await client(functions.messages.GetExportedChatInvitesRequest(
            input_peer,admin,size,revoked=req.revoked,offset_date=offset_date,offset_link=offset_link))
        check()
        if not isinstance(response,types.messages.ExportedChatInvites):
            raise TelyxError("exported_invite_snapshot_unavailable")
        if (len(response.invites)>size or type(response.count) is not int or
                response.count<len(response.invites)):
            raise TelyxError("exported_invite_page_unconfirmed")
        for invite in response.invites:
            ref=invite_ref(invite)
            if (ref in seen or invite.admin_id!=admin_id or bool(invite.revoked)!=req.revoked
                    or invite.date is None):
                raise TelyxError("exported_invite_snapshot_incomplete")
            seen.add(ref)
            if find:
                if ref==req.invite_ref:
                    return invite
            elif consumed>=offset:
                rows.append(invite_projection(invite))
            consumed+=1
        if consumed>=response.count:
            if find:
                raise TelyxError("exported_invite_not_found")
            return {"peer":asdict(peer),"selected_admin_id":req.admin_id,
                    "invites":rows,"complete":True,"next_offset":None,"basis":"native_exported_invites"}
        if not response.invites:
            raise TelyxError("exported_invite_snapshot_incomplete")
        if limit is not None and consumed>=offset+limit:
            return {"peer":asdict(peer),"selected_admin_id":req.admin_id,
                    "invites":rows,"complete":False,"next_offset":consumed,"basis":"native_exported_invites"}
        last=response.invites[-1]
        offset_date,offset_link=last.date,last.link


async def invite_owners(client,entity,actor,check):
    peer,input_peer,_=chat_context(entity,actor)
    response=await client(functions.messages.GetAdminsWithInvitesRequest(input_peer))
    check()
    if not isinstance(response,types.messages.ChatAdminsWithInvites):
        raise TelyxError("exported_invite_owners_unavailable")
    rows=[]
    seen=set()
    for admin in response.admins:
        if (not isinstance(admin,types.ChatAdminWithInvites) or type(admin.admin_id) is not int
                or admin.admin_id<=0 or admin.admin_id in seen
                or any(type(n) is not int or n<0 for n in (admin.invites_count,admin.revoked_invites_count))):
            raise TelyxError("exported_invite_owners_unconfirmed")
        seen.add(admin.admin_id)
        rows.append({"admin_id":admin.admin_id,"invites_count":admin.invites_count,
                     "revoked_invites_count":admin.revoked_invites_count})
    return {"peer":asdict(peer),"administrators":rows,"basis":"native_invite_owners"}


async def invite_importers(client,entity,actor,req,check,subject=None):
    invite=await exported_invites(client,entity,actor,req,check,find=True,subject=subject)
    result=await importer_snapshot(client,entity,actor,check,offset=req.offset,limit=req.limit,
                                   link=invite.link,mode=req.mode,detailed=True)
    return {**result,"basis":"native_invite_importers","invite_ref":invite_ref(invite),
            "selected_admin_id":req.admin_id,"mode":req.mode}


async def verify_exported(client,input_peer,invite,check):
    response=await client(functions.messages.GetExportedChatInviteRequest(input_peer,invite.link))
    check()
    if (not isinstance(response,types.messages.ExportedChatInvite)
            or invite_ref(response.invite)!=invite_ref(invite)
            or response.invite.admin_id!=invite.admin_id):
        raise TelyxError("exported_invite_readback_unconfirmed")
    return response.invite


def invite_options(req):
    from datetime import datetime
    options={}
    if req.expires_at is not None:
        options["expire_date"]=0 if req.expires_at=="never" else datetime.fromisoformat(req.expires_at)
    for name in ("title","request_needed","usage_limit"):
        if getattr(req,name) is not None:
            options[name]=getattr(req,name)
    return options


def check_invite_options(invite,req):
    if req.expires_at is not None:
        from datetime import datetime
        expected=None if req.expires_at=="never" else datetime.fromisoformat(req.expires_at).replace(microsecond=0)
        if invite_stamp(invite.expire_date)!=invite_stamp(expected):
            raise TelyxError("exported_invite_effect_unconfirmed")
    for name in ("title","request_needed","usage_limit"):
        expected=getattr(req,name)
        if expected is not None:
            observed=getattr(invite,name)
            if observed is None:
                observed={"title":"","request_needed":False,"usage_limit":0}[name]
            if observed!=expected:
                raise TelyxError("exported_invite_effect_unconfirmed")


async def remove_revoked_invites(client,entity,actor,req,method,check,authorize,progress,subject):
    from .models import InviteAdminList
    peer,input_peer,_=chat_context(entity,actor)
    single=method=="invite_admin_delete"
    inventory=InviteAdminList(network=req.network,account=req.account,target=req.target,
                              admin_id=req.admin_id,revoked=True,limit=1)
    before=await exported_invites(client,entity,actor,req if single else inventory,
                                  check,find=single,subject=subject)
    result={"peer":asdict(peer),"selected_admin_id":req.admin_id,
            "basis":"native_revoked_invites"}
    if single:
        result["invite_ref"]=invite_ref(before)
        native=functions.messages.DeleteExportedChatInviteRequest(input_peer,before.link)
    else:
        native=functions.messages.DeleteRevokedExportedChatInvitesRequest(input_peer,
                utils.get_input_user(subject) if subject is not None else types.InputUserSelf())
        if before["complete"] and not before["invites"]:
            return {**result,"revoked_inventory_empty":True,"transition":"already_in_requested_state"}
    check()
    authorize()
    response=await client(native)
    try:
        check()
        if response is not True:
            raise TelyxError("exported_invite_deletion_acknowledgement_unconfirmed")
        progress({"stage":"revoked_invite_deletion_acknowledged",**({"invite_ref":result["invite_ref"]} if single else {})})
        if single:
            try:
                await exported_invites(client,entity,actor,req,check,find=True,subject=subject)
            except TelyxError as exc:
                if exc.details["kind"]!="exported_invite_not_found":
                    raise
            else:
                raise TelyxError("exported_invite_deletion_unconfirmed")
            result["deleted"]=True
        else:
            after=await exported_invites(client,entity,actor,inventory,check,subject=subject)
            if not after["complete"] or after["invites"]:
                raise TelyxError("exported_invite_deletion_unconfirmed")
            result["revoked_inventory_empty"]=True
        return {**result,"transition":"requested_state_verified"}
    except Exception as exc:
        raise TelyxError("exported_invite_deletion_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None


async def change_exported_invite(client,entity,actor,req,method,check,authorize,progress,subject=None):
    peer,input_peer,_=chat_context(entity,actor)
    check()
    authorize()
    if method in ("invite_admin_delete","invite_admin_clear_revoked"):
        return await remove_revoked_invites(client,entity,actor,req,method,check,authorize,progress,subject)
    if method=="invite_admin_create":
        expected_admin=actor
        request=functions.messages.ExportChatInviteRequest(input_peer,**invite_options(req))
        old=None
    else:
        old=await exported_invites(client,entity,actor,req,check,find=True,subject=subject)
        expected_admin=old.admin_id
        if method=="invite_admin_revoke" and old.revoked:
            return {"peer":asdict(peer),"selected_admin_id":req.admin_id,
                    "invite":invite_projection(old),"transition":"already_in_requested_state"}
        options={"revoked":True} if method=="invite_admin_revoke" else invite_options(req)
        request=functions.messages.EditExportedChatInviteRequest(input_peer,old.link,**options)
    authorize()
    response=await client(request)
    try:
        check()
        replacement=None
        if method=="invite_admin_create":
            invite=response
        elif isinstance(response,types.messages.ExportedChatInviteReplaced):
            invite=response.invite
            replacement=response.new_invite
        elif isinstance(response,types.messages.ExportedChatInvite):
            invite=response.invite
        else:
            raise TelyxError("exported_invite_acknowledgement_unconfirmed")
        ref=invite_ref(invite)
        if invite.admin_id!=expected_admin or (old is not None and ref!=invite_ref(old)):
            raise TelyxError("exported_invite_acknowledgement_unconfirmed")
        progress({"stage":"exported_invite_acknowledgement","invite_ref":ref})
        actual=await verify_exported(client,input_peer,invite,check)
        result={"peer":asdict(peer),"selected_admin_id":getattr(req,"admin_id",None),
                "invite":invite_projection(actual),"transition":"requested_state_verified"}
        if method=="invite_admin_revoke":
            if not actual.revoked:
                raise TelyxError("exported_invite_revocation_unconfirmed")
            if replacement is not None:
                if replacement.admin_id!=expected_admin or invite_ref(replacement)==ref:
                    raise TelyxError("exported_invite_replacement_unconfirmed")
                verified=await verify_exported(client,input_peer,replacement,check)
                if verified.revoked:
                    raise TelyxError("exported_invite_replacement_unconfirmed")
                result["replacement"]=invite_projection(verified)
        else:
            if replacement is not None or bool(actual.revoked)!=bool(old and old.revoked):
                raise TelyxError("exported_invite_effect_unconfirmed")
            check_invite_options(actual,req)
        return result
    except Exception as exc:
        raise TelyxError("exported_invite_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
