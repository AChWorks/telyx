# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native seller-side evidence; never initiate or infer a financial settlement."""
from .config import TelyxError
from .store import digest, encode


def star_amount(value,*,signed=True):
    if not isinstance(value,dict):
        raise TelyxError("bot_actor_stars_amount_unconfirmed")
    stars,nanos=value.get("amount"),value.get("nanostar_amount",0)
    if (type(stars) is not int or type(nanos) is not int or not -999999999<=nanos<=999999999
            or (nanos<0 and (not signed or stars>0))):
        raise TelyxError("bot_actor_stars_amount_unconfirmed")
    return {"stars":stars,"nanos":nanos}


def paid_media_items(value):
    if not isinstance(value,list):
        raise TelyxError("bot_actor_paid_media_unconfirmed")
    items=[]
    for item in value:
        if not isinstance(item,dict) or not isinstance(item.get("type"),str):
            raise TelyxError("bot_actor_paid_media_unconfirmed")
        kind=item["type"]
        row={"type":kind}
        if kind=="preview":
            for name in ("width","height","duration"):
                if name in item:
                    if type(item[name]) is not int:
                        raise TelyxError("bot_actor_paid_media_unconfirmed")
                    row[name]=item[name]
        elif kind=="photo":
            photos=item.get("photo")
            if not isinstance(photos,list) or not photos or not all(isinstance(p,dict) for p in photos):
                raise TelyxError("bot_actor_paid_media_unconfirmed")
        elif kind=="video":
            if not isinstance(item.get("video"),dict):
                raise TelyxError("bot_actor_paid_media_unconfirmed")
        else:
            row["metadata_only"]=True
        items.append(row)
    return items


def paid_media_info(value):
    if (not isinstance(value,dict) or type(value.get("star_count")) is not int
            or value["star_count"]<=0 or not value.get("paid_media")):
        raise TelyxError("bot_actor_paid_media_unconfirmed")
    return {"star_count":value["star_count"],"items":paid_media_items(value["paid_media"])}


def partner_projection(value):
    from .bot_actor import user_id, require_id
    if not isinstance(value,dict) or not isinstance(value.get("type"),str):
        raise TelyxError("bot_actor_stars_partner_unconfirmed")
    row={"type":value["type"]}
    peers=set()
    if "user" in value:
        row["user_id"]=user_id(value["user"]); peers.add(row["user_id"])
    if "sponsor_user" in value:
        row["sponsor_user_id"]=user_id(value["sponsor_user"]); peers.add(row["sponsor_user_id"])
    if "chat" in value:
        chat=value["chat"]
        if not isinstance(chat,dict):
            raise TelyxError("bot_actor_stars_partner_unconfirmed")
        row["chat_id"]=require_id(chat.get("id"),"bot_actor_stars_partner_unconfirmed",positive=False)
        peers.add(row["chat_id"])
    if (row["type"]=="user" and "user_id" not in row or
            row["type"]=="chat" and "chat_id" not in row):
        raise TelyxError("bot_actor_stars_partner_unconfirmed")
    for name in ("transaction_type","invoice_payload","paid_media_payload"):
        if name in value:
            if not isinstance(value[name],str):
                raise TelyxError("bot_actor_stars_partner_unconfirmed")
            row[name if name=="transaction_type" else name+"_sha256"]=(value[name] if name=="transaction_type" else digest(value[name]))
    for name in ("subscription_period","premium_subscription_duration","commission_per_mille","request_count"):
        if name in value:
            if type(value[name]) is not int:
                raise TelyxError("bot_actor_stars_partner_unconfirmed")
            row[name]=value[name]
    if "affiliate" in value:
        affiliate=value["affiliate"]
        a=star_amount(affiliate)
        if "affiliate_user" in affiliate:
            a["user_id"]=user_id(affiliate["affiliate_user"]); peers.add(a["user_id"])
        if "affiliate_chat" in affiliate:
            chat=affiliate["affiliate_chat"]
            if not isinstance(chat,dict):
                raise TelyxError("bot_actor_stars_partner_unconfirmed")
            a["chat_id"]=require_id(chat.get("id"),"bot_actor_stars_partner_unconfirmed",positive=False)
            peers.add(a["chat_id"])
        if "commission_per_mille" in affiliate:
            if type(affiliate["commission_per_mille"]) is not int:
                raise TelyxError("bot_actor_stars_partner_unconfirmed")
            a["commission_per_mille"]=affiliate["commission_per_mille"]
        row["affiliate"]=a
    if "paid_media" in value:
        row["paid_media"]=paid_media_items(value["paid_media"])
    if "gift" in value:
        gift=value["gift"]
        if not isinstance(gift,dict) or not isinstance(gift.get("id"),str):
            raise TelyxError("bot_actor_stars_partner_unconfirmed")
        row["gift_id"]=gift["id"]
    if "withdrawal_state" in value:
        state=value["withdrawal_state"]
        if not isinstance(state,dict) or not isinstance(state.get("type"),str):
            raise TelyxError("bot_actor_stars_partner_unconfirmed")
        row["withdrawal_state"]=state["type"]
    return row,peers


def transaction_projection(value):
    if (not isinstance(value,dict) or not isinstance(value.get("id"),str)
            or not value["id"] or type(value.get("date")) is not int):
        raise TelyxError("bot_actor_stars_transaction_unconfirmed")
    row={"transaction_ref":digest(value["id"]),"amount":star_amount(value,signed=False),"date":value["date"]}
    directions=[k for k in ("source","receiver") if k in value]
    if len(directions)>1:
        raise TelyxError("bot_actor_stars_transaction_unconfirmed")
    if not directions:
        return {**row,"direction":"unknown"},set()
    direction=directions[0]
    partner,peers=partner_projection(value[direction])
    return {**row,"direction":"inbound" if direction=="source" else "outbound","partner":partner},peers


def transaction_peer_unverified(row):
    # The same peer-specific grant decision applies to a fresh native row
    # and to its retained projection. Platform counterparties without an
    # identified peer are not inherently unverified peer transactions.
    partner=row.get("partner",{})
    return (row["direction"]=="unknown" or
            partner.get("type") in ("user","chat") and not partner_peer_ids(partner))


async def transaction_page(service,method,req,api):
    value=await api.call("getStarTransactions",offset=req.offset,limit=req.limit)
    if not isinstance(value,dict):
        raise TelyxError("bot_actor_stars_transactions_unconfirmed")
    if value.get("transactions") is None:
        return {"transactions":[],"next_offset":req.offset,"complete":False,
                "reason":"native_vector_absent","peer_selection_partial":False,
                "affected_peer_ids":[],"basis":"native_bot_stars_transactions"}
    if not isinstance(value["transactions"],list):
        raise TelyxError("bot_actor_stars_transactions_unconfirmed")
    rows=[]; seen=set(); affected=set(); partial=False
    for native in value["transactions"]:
        row,peers=transaction_projection(native)
        identity=(row["transaction_ref"],row["direction"])
        if identity in seen:
            raise TelyxError("bot_actor_stars_transaction_identity_unconfirmed")
        seen.add(identity)
        try:
            service.authorize(req,method,*peers)
            if transaction_peer_unverified(row):
                service.core.authority.check_peer_result(req,method,None)
        except TelyxError as exc:
            if exc.details["kind"] not in ("authority_peer_denied","authority_peer_unverified"):
                raise
            partial=True
            continue
        affected.update(peers); rows.append(row)
    # Native offset advances by provider rows, never by the visible subset.
    count=len(value["transactions"])
    # The native offset API has no total/cursor: only an explicit empty
    # page demonstrates exhaustion at the observed offset.
    complete=count==0
    return {"transactions":rows,"next_offset":None if complete else req.offset+count,
            "complete":complete,"peer_selection_partial":partial,
            "affected_peer_ids":sorted(affected),"basis":"native_bot_stars_transactions"}


async def read_commerce(service,method,req,api):
    if method=="bot_actor_stars_balance":
        return {"balance":star_amount(await api.call("getMyStarBalance")),"basis":"native_bot_stars_balance"}
    if method=="bot_actor_stars_transactions":
        return await transaction_page(service,method,req,api)
    scope=encode([req.network,req.account,req.target])
    record=service.core.journal.bot_update(scope,req.update_key)
    event=(record or {}).get("update",{})
    buyer=event.get("sender_id"); payload=event.get("paid_media_payload_sha256")
    if event.get("kind")!="purchased_paid_media" or type(buyer) is not int or not isinstance(payload,str):
        raise TelyxError("bot_actor_paid_media_purchase_not_observed")
    from .bot_actor import update_related_peers
    service.authorize(req,method,buyer,*update_related_peers(event))
    page=await transaction_page(service,method,req,api)
    selected=[row for row in page["transactions"] if row["transaction_ref"]==req.transaction_ref]
    matches=[row for row in selected if row["direction"]=="inbound"]
    matched=next((row for row in matches if row.get("partner",{}).get("type")=="user"
                  and row["partner"].get("transaction_type")=="paid_media_payment"
                  and row["partner"].get("user_id")==buyer
                  and row["partner"].get("paid_media_payload_sha256")==payload),None)
    related={buyer,*update_related_peers(event)}
    # Even a mismatch or same-reference outbound observation is retained
    # evidence about a selected transaction; preserve all its peer grants.
    for row in selected:
        related.update(partner_peer_ids(row.get("partner",{})))
    return {"update_key":req.update_key,"event_seq":record["seq"],"sender_id":buyer,"paid_media_payload_sha256":payload,
            "transaction_ref":req.transaction_ref,"purchase_observed":True,
            "transaction_match":matched is not None,
            "same_reference_outbound_observed":any(row["direction"]=="outbound" for row in selected),
            "purchase_transaction_link_verified":False,"transaction":matched,"next_offset":page["next_offset"],
            "complete":page["complete"],"peer_selection_partial":page["peer_selection_partial"],
            "reason":None if matched is not None else ("selected_transaction_mismatch" if matches else
                       page.get("reason","selected_transaction_not_observed_on_page")),
            "settlement_verified":False,"message_identity_verified":False,
            "affected_peer_ids":sorted(related),"basis":"native_purchase_update_and_selected_seller_transaction"}


def partner_peer_ids(row):
    peers={row[k] for k in ("user_id","chat_id","sponsor_user_id") if k in row}
    affiliate=row.get("affiliate",{})
    peers.update(affiliate[k] for k in ("user_id","chat_id") if k in affiliate)
    return peers
