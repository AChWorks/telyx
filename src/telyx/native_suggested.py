# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native proposed-post metadata and explicit free proposal transitions."""
from datetime import datetime, timezone

from telethon import functions, types

from .config import TelyxError
from .peers import peer_id


def utc_date(date):
    return date.astimezone(timezone.utc).isoformat() if date is not None else None


def price_metadata(price):
    if price is None:
        return None
    if isinstance(price,types.StarsAmount):
        return {"currency":"XTR","amount":price.amount,"nanos":price.nanos}
    if isinstance(price,types.StarsTonAmount):
        return {"currency":"TON","nanograms":price.amount}
    raise TelyxError("suggested_post_price_unconfirmed")


def suggested_metadata(message):
    proposal=getattr(message,"suggested_post",None)
    if proposal is None:
        return None
    if not isinstance(proposal,types.SuggestedPost) or (proposal.accepted and proposal.rejected):
        raise TelyxError("suggested_post_state_unconfirmed")
    return {"state":"accepted" if proposal.accepted else "rejected" if proposal.rejected else "pending",
            "price":price_metadata(proposal.price),"schedule_at":utc_date(proposal.schedule_date)}


def free_proposal(req):
    return types.SuggestedPost(schedule_date=datetime.fromisoformat(req.schedule_at) if req.schedule_at else None)


def verify_proposal(message,expected):
    actual=suggested_metadata(message)
    if (actual is None or actual["state"]!="pending" or actual["price"] is not None
            or actual["schedule_at"]!=utc_date(expected.schedule_date)):
        raise TelyxError("suggested_post_proposal_unconfirmed")
    return actual


async def selected_proposal(client,entity,route,mid,check,authorize):
    message=await client.get_messages(entity,ids=mid)
    check()
    route.authorize(authorize)
    if not isinstance(message,types.Message) or message.id!=mid or not route.belongs(message):
        raise TelyxError("suggested_post_message_mismatch")
    actual=suggested_metadata(message)
    if actual is None:
        raise TelyxError("suggested_post_required")
    return message,actual


async def suggestion_route(client,entity,actor,req,check,authorize,*,for_read=True):
    from .native_routing import message_route
    route=await message_route(client,entity,actor,req,check,authorize,for_read=for_read)
    if route.peer.kind!="monoforum":
        raise TelyxError("suggested_post_monoforum_required")
    route.authorize(authorize)
    return route


async def read_proposal(client,entity,actor,req,check,authorize):
    route=await suggestion_route(client,entity,actor,req,check,authorize)
    message,actual=await selected_proposal(client,entity,route,req.message_id,check,authorize)
    return {"message_id":message.id,**route.fields(),"outgoing":bool(message.out),
            "suggested_post":actual,"basis":"native_message_readback"}


def exact_proposal_reply(service,route,message_id):
    header=getattr(service,"reply_to",None)
    return (isinstance(header,types.MessageReplyHeader)
            and header.reply_to_msg_id==message_id
            and (header.reply_to_peer_id is None or peer_id(header.reply_to_peer_id)==route.peer.marked_id))


async def prepare_decision(client,entity,actor,req,check,authorize,progress):
    route=await suggestion_route(client,entity,actor,req,check,authorize)
    desired="accepted" if req.approve else "rejected"

    async def selected():
        message,actual=await selected_proposal(client,entity,route,req.message_id,check,authorize)
        if message.out:
            raise TelyxError("suggested_post_incoming_required")
        if actual["price"] is not None:
            raise TelyxError("suggested_post_paid_effect_not_in_free_method")
        if actual["state"]!="pending" and actual["state"]!=desired:
            raise TelyxError("suggested_post_already_decided")
        return actual

    await selected()
    async def invoke():
        before=await selected()
        fields={"message_id":req.message_id,**route.fields()}
        if before["state"]==desired:
            if (req.schedule_at is not None and before["schedule_at"]!=req.schedule_at
                    or req.reject_comment is not None):
                raise TelyxError("suggested_post_decision_details_unconfirmed")
            return {**fields,"suggested_post":before,"transition":"already_in_requested_state",
                    "basis":"native_message_readback"}
        progress({"stage":"suggested_post_prepared",**fields})
        response=await client(functions.messages.ToggleSuggestedPostApprovalRequest(
            route.input_peer,req.message_id,reject=not req.approve,
            schedule_date=datetime.fromisoformat(req.schedule_at) if req.schedule_at else None,
            reject_comment=req.reject_comment))
        try:
            check()
            if not isinstance(response,(types.Updates,types.UpdatesCombined,types.UpdateShort,types.UpdatesTooLong)):
                raise TelyxError("suggested_post_acknowledgement_unconfirmed")
            _,after=await selected_proposal(client,entity,route,req.message_id,check,authorize)
            if (after["state"]!=desired or after["price"] is not None
                    or (req.schedule_at is not None and after["schedule_at"]!=req.schedule_at)):
                raise TelyxError("suggested_post_decision_unconfirmed")
            if req.reject_comment is not None:
                # Verify the exact service reply if a comment was requested.
                # No raw comments are retained in result or progress.
                from .native_interactions import update_vector
                candidates=[]
                for update in update_vector(response):
                    service=getattr(update,"message",None)
                    if (isinstance(service,types.MessageService) and route.belongs(service)
                            and isinstance(service.action,types.MessageActionSuggestedPostApproval)
                            and service.action.rejected and exact_proposal_reply(service,route,req.message_id)):
                        candidates.append(service.id)
                if len(candidates)!=1:
                    raise TelyxError("suggested_post_comment_unconfirmed")
                service=await client.get_messages(entity,ids=candidates[0])
                check()
                if (not isinstance(service,types.MessageService) or service.id!=candidates[0]
                        or not route.belongs(service) or not exact_proposal_reply(service,route,req.message_id)
                        or not isinstance(service.action,types.MessageActionSuggestedPostApproval)
                        or not service.action.rejected or service.action.reject_comment!=req.reject_comment):
                    raise TelyxError("suggested_post_comment_unconfirmed")
                fields["decision_service_message_id"]=service.id
                fields["reject_comment_verified"]=True
            route.authorize(authorize)
            return {**fields,"suggested_post":after,"transition":"requested_state_verified",
                    "basis":"native_message_readback"}
        except Exception as exc:
            raise TelyxError("suggested_post_readback_unconfirmed",error_type=type(exc).__name__,
                             reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return invoke
