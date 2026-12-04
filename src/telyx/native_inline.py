# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native inline query evidence and exact selected-result delivery."""
import hashlib
import secrets
from collections import Counter

from telethon import functions, types, utils

from .bot_api import redact_json
from .config import TelyxError
from .diagnostic import native_readback_error
from .message_content import projected_entities, redact_projected_links, reply_context
from .native_payload import comparable_contact, payload_metadata, geo_fields, evidence
from .native_routing import message_route
from .values import digest


def text_hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def markup_hash(markup):
    return hashlib.sha256(bytes(markup)).hexdigest() if markup is not None else None


def bot_reference(bot, authorize):
    if not isinstance(bot,types.User) or not bot.bot or type(bot.id) is not int or bot.id<=0:
        raise TelyxError("inline_bot_required")
    authorize(bot.id)
    return utils.get_input_user(bot)


def result_evidence(result, query_id):
    if not isinstance(result,(types.BotInlineResult,types.BotInlineMediaResult)) or not result.id:
        raise TelyxError("inline_result_identity_unconfirmed")
    message=result.send_message
    row={"native_result_id":result.id,"result_ref":digest([query_id,result.id]),
         "result_type":result.type,"send_kind":type(message).__name__}
    preview={k:getattr(result,k,None) for k in ("title","description","url")}
    for k in list(preview):
        if preview[k] is None:
            del preview[k]
    if isinstance(message,(types.BotInlineMessageText,types.BotInlineMessageMediaAuto)):
        row["text_sha256"]=text_hash(message.message)
        entities=projected_entities(message.entities)
        row["entity_sha256s"]=[digest(e) for e in entities]
        preview.update(text=message.message,entities=entities)
    if isinstance(message,types.BotInlineMessageRichMessage):
        from .message_content import native_rich_metadata
        rich=native_rich_metadata(message.rich_message)
        if rich is not None:
            row["native_rich_content"]=rich
    if isinstance(message,types.BotInlineMessageMediaContact):
        row["payload"]={"kind":"contact","fields_sha256":digest(comparable_contact(
            message.phone_number,message.first_name,message.last_name,message.vcard))}
    if isinstance(message,(types.BotInlineMessageMediaGeo,types.BotInlineMessageMediaVenue)) and isinstance(message.geo,types.GeoPoint):
        data={"kind":"location",**geo_fields(message.geo)}
        if isinstance(message,types.BotInlineMessageMediaVenue):
            data.update(kind="venue",title=message.title,address=message.address,
                provider=message.provider,venue_id=message.venue_id,venue_type=message.venue_type)
        elif message.period is not None:
            data.update(kind="live_location",period=message.period,heading=message.heading,
                        proximity_radius=message.proximity_notification_radius)
        row["payload"]=evidence(data)
    if isinstance(result,types.BotInlineMediaResult):
        for kind,cls in (("photo",types.Photo),("document",types.Document)):
            media=getattr(result,kind,None)
            if isinstance(media,cls):
                row["media_kind"]=kind
                row["media_id"]=media.id
    row["markup_sha256"]=markup_hash(getattr(message,"reply_markup",None))
    # URLs may contain credentials. Use them only for redaction, not as
    # actionable download selectors. Keep raw native result IDs privately.
    preview=redact_json(redact_projected_links(preview))
    preview.pop("url",None)
    row.update(preview)
    return row


async def query_results(client,entity,bot,actor,req,check,authorize):
    source=bot_reference(bot,authorize)
    route=await message_route(client,entity,actor,req,check,authorize,for_read=True)
    route.authorize(authorize)
    geo=types.InputGeoPoint(lat=req.latitude,long=req.longitude) if req.latitude is not None else None
    response=await client(functions.messages.GetInlineBotResultsRequest(
        source,route.input_peer,req.query,req.offset,geo_point=geo))
    check()
    route.authorize(authorize)
    authorize(bot.id)
    if not isinstance(response,types.messages.BotResults) or type(response.query_id) is not int:
        raise TelyxError("inline_query_response_unconfirmed")
    results=[result_evidence(r,response.query_id) for r in response.results]
    if len({r["result_ref"] for r in results})!=len(results):
        raise TelyxError("inline_result_identity_ambiguous")
    evidence={"kind":"inline_query_results","source_target":req.source_target,
              "source_marked_id":bot.id,"destination_marked_id":route.peer.marked_id,
              **route.fields(),"native_query_id":response.query_id,
              "query_sha256":text_hash(req.query),"offset_sha256":text_hash(req.offset),
              "results":results,"next_offset":response.next_offset,
              "cache_time":response.cache_time,"gallery":bool(response.gallery),
              "switch_pm_available":response.switch_pm is not None,
              "switch_webview_available":response.switch_webview is not None,
              "basis":"native_inline_query"}
    evidence["query_ref"]=digest([actor,evidence])
    return evidence


def content_readback(message,selected):
    kind=selected["send_kind"]
    checks=[]
    if "text_sha256" in selected:
        checks.append(text_hash(message.raw_text or "")==selected["text_sha256"])
        actual=Counter(digest(e) for e in projected_entities(message.entities))
        expected=Counter(selected["entity_sha256s"])
        checks.append(all(actual[key]>=count for key,count in expected.items()))
    if "media_kind" in selected and kind=="BotInlineMessageMediaAuto":
        media=getattr(message.media,selected["media_kind"],None)
        checks.append(getattr(media,"id",None)==selected["media_id"])
    if "native_rich_content" in selected:
        from .message_content import native_rich_metadata
        checks.append(native_rich_metadata(getattr(message,"rich_message",None))==selected["native_rich_content"])
    if "payload" in selected:
        checks.append(payload_metadata(message.media)==selected["payload"])
    checks.append(markup_hash(message.reply_markup)==selected["markup_sha256"])
    if not all(checks):
        return {"content_verified":False,"content_verification":"provider_fields_differ"}
    # External media, venue, invoice and live location content may have no
    # exact identity available in the result. Delivery is independently
    # verified; do not present unobservable content as an exact match.
    supported=(kind=="BotInlineMessageText" or "payload" in selected or
               "native_rich_content" in selected and not selected["native_rich_content"]["partial"]
               and not selected["native_rich_content"].get("has_embedded_media",False) or
               kind=="BotInlineMessageMediaAuto" and "media_id" in selected)
    return {"content_verified":supported,
            "content_verification":"matched_observed_fields" if supported else "partial_native_fields"}


async def prepare_result(client,entity,bot,actor,req,observation,check,authorize,progress,project):
    bot_reference(bot,authorize)
    route=await message_route(client,entity,actor,req,check,authorize)
    fields=route.fields()
    if (observation.get("source_target")!=req.source_target
            or observation.get("source_marked_id")!=bot.id
            or observation.get("destination_marked_id")!=route.peer.marked_id
            or any(observation.get(k)!=fields.get(k) for k in ("topic_id","thread_peer_id"))):
        raise TelyxError("inline_query_context_mismatch")
    matches=[r for r in observation["results"] if r["result_ref"]==req.result_ref]
    if len(matches)!=1:
        raise TelyxError("inline_result_not_observed")
    selected=matches[0]
    context={"source_target":req.source_target,"source_marked_id":bot.id,
             "destination_marked_id":route.peer.marked_id,"query_ref":req.query_ref,
             "result_ref":req.result_ref,**fields}
    async def invoke():
        check()
        route.authorize(authorize)
        authorize(bot.id)
        random_id=secrets.randbits(63) or 1
        response=await client(functions.messages.SendInlineBotResultRequest(
            route.input_peer,observation["native_query_id"],selected["native_result_id"],
            random_id=random_id,reply_to=route.reply,send_as=route.send_as,silent=req.silent))
        try:
            check()
            if isinstance(response,types.UpdateShortSentMessage):
                ids=[response.id]
            elif isinstance(response,(types.Updates,types.UpdatesCombined)):
                ids=[u.id for u in response.updates if isinstance(u,types.UpdateMessageID)
                     and u.random_id==random_id]
            else:
                ids=[]
            if len(ids)!=1 or type(ids[0]) is not int or ids[0]<=0:
                raise TelyxError("inline_send_acknowledgement_unconfirmed")
            mid=ids[0]
            progress({"stage":"native_inline_ack","message_id":mid,**context})
            message=await client.get_messages(entity,ids=mid)
            check()
            route.authorize(authorize)
            authorize(bot.id)
            if (not isinstance(message,types.Message) or message.id!=mid
                    or not route.outgoing(message) or message.via_bot_id!=bot.id):
                raise TelyxError("inline_message_identity_unconfirmed")
            if req.reply_to is not None:
                reply=reply_context(message,route.peer.marked_id)
                if not reply or not reply["same_chat"] or message.reply_to_msg_id!=req.reply_to:
                    raise TelyxError("inline_reply_unconfirmed")
            return {**project(message),**context,**content_readback(message,selected),
                    "basis":"native_inline_message_readback"}
        except Exception as exc:
            raise native_readback_error("inline_result_readback_unconfirmed",exc) from None
    return invoke
