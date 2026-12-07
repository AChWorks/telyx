# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Account-owned native entitlement and Stars inspection, without financial effects."""
from hashlib import sha256

from telethon import functions, types

from .config import TelyxError
from .native_account import verify_self
from .peers import peer_id
from .bot_api import redact_json

ENTITLEMENT_READS = {
    "account_message_effects_list",
    "account_entitlements_read", "account_premium_options", "account_stars_balance",
    "account_stars_transactions", "account_stars_subscriptions",
    "account_stars_topup_options", "account_premium_gift_options", "account_star_gifts_catalog",
    "account_star_gifts_inventory",
}


def ref(value):
    if not isinstance(value, str) or not value:
        raise TelyxError("financial_reference_unconfirmed")
    return sha256(value.encode()).hexdigest()


def amount(value):
    if not isinstance(value, types.StarsAmount):
        raise TelyxError("stars_amount_unconfirmed")
    return {"stars": value.amount, "nanos": value.nanos}


def date(value):
    return value.isoformat() if value is not None else None


def money_option(value, kind, fields):
    if not isinstance(value, kind):
        raise TelyxError("financial_option_unconfirmed")
    return {key: getattr(value, key) for key in fields}


def app_config_projection(response):
    if not isinstance(response, types.help.AppConfig) or not isinstance(response.config, types.JsonObject):
        raise TelyxError("app_config_unconfirmed")
    rows = {}
    for item in response.config.value:
        if item.key in rows:
            raise TelyxError("app_config_duplicate_key")
        rows[item.key] = item.value
    # Return only native entitlement/limit metadata; config may also contain
    # URLs, opaque payment slugs and unrelated operational configuration.
    flags = {}
    for key in ("premium_purchase_blocked", "stars_purchase_blocked", "stars_gifts_enabled",
                "stars_paid_messages_available"):
        value = rows.get(key)
        if isinstance(value, types.JsonBool):
            flags[key] = value.value
    limits = {}
    for key, value in rows.items():
        if isinstance(value, types.JsonNumber) and (
            key.endswith(("_limit_default", "_limit_premium", "_max_default", "_max_premium"))
            or key in ("business_chat_links_limit", "quick_replies_limit", "quick_reply_messages_limit",
                       "ringtone_duration_max", "ringtone_size_max", "ringtone_saved_count_max",
                       "upload_max_fileparts_default", "upload_max_fileparts_premium")
        ):
            limits[key] = value.value
    features = {}
    for key in ("premium_promo_order", "business_promo_order"):
        value = rows.get(key)
        if isinstance(value, types.JsonArray) and all(isinstance(v, types.JsonString) for v in value.value):
            features[key] = [v.value for v in value.value]
    return {"flags": flags, "limits": limits, "features": features,
            "app_config_hash": response.hash}


def stars_status(response):
    if not isinstance(response, types.payments.StarsStatus):
        raise TelyxError("stars_snapshot_unconfirmed")
    return {"balance": amount(response.balance), "basis": "native_self_stars"}


def tx_projection(tx):
    if not isinstance(tx, types.StarsTransaction):
        raise TelyxError("stars_transaction_unconfirmed")
    counterparty = tx.peer
    # A native receipt ID can identify the original transaction and its
    # refund. Keep these separate; never expose raw payment payload or URL.
    value = {"transaction_ref": ref(tx.id), "amount": amount(tx.amount),
             "date": date(tx.date), "peer_type": type(counterparty).__name__,
             **{name: bool(getattr(tx, name)) for name in (
                 "refund", "pending", "failed", "gift", "reaction", "stargift_upgrade",
                 "business_transfer", "stargift_resale", "posts_search", "stargift_prepaid_upgrade",
                 "stargift_drop_original_details", "phonegroup_message", "stargift_auction_bid", "offer")},
             "subscription_period": tx.subscription_period, "premium_gift_months": tx.premium_gift_months}
    if isinstance(counterparty, types.StarsTransactionPeer):
        value["marked_id"] = peer_id(counterparty.peer)
    elif not isinstance(counterparty, (
            types.StarsTransactionPeerAppStore, types.StarsTransactionPeerPlayMarket,
            types.StarsTransactionPeerPremiumBot, types.StarsTransactionPeerFragment,
            types.StarsTransactionPeerAds, types.StarsTransactionPeerAPI, types.StarsTransactionPeerUnsupported)):
        raise TelyxError("stars_transaction_peer_unconfirmed")
    if tx.starref_peer is not None:
        value["affiliate_marked_id"] = peer_id(tx.starref_peer)
    return value


def subscription_projection(row):
    if not isinstance(row, types.StarsSubscription) or not isinstance(row.pricing, types.StarsSubscriptionPricing):
        raise TelyxError("stars_subscription_unconfirmed")
    return {"subscription_ref": ref(row.id), "marked_id": peer_id(row.peer),
            "until": date(row.until_date), "period_seconds": row.pricing.period,
            "stars": row.pricing.amount, "canceled": bool(row.canceled),
            "bot_canceled": bool(row.bot_canceled), "can_refulfill": bool(row.can_refulfill),
            "missing_balance": bool(row.missing_balance)}


def page(rows, cursor, prior, key, *, identity):
    # A missing optional vector is a different observation from an explicit
    # empty page. Never certify completeness for an absent response field.
    if rows is None:
        return {key: [], "next_offset": cursor, "complete": False, "reason": "native_vector_absent"}
    ids = [identifier for row in rows if (identifier := identity(row)) is not None]
    if len(set(ids)) != len(ids):
        raise TelyxError("financial_page_identity_unconfirmed")
    if cursor and cursor == prior:
        return {key: rows, "next_offset": cursor, "complete": False, "reason": "native_cursor_unchanged"}
    return {key: rows, "next_offset": cursor or None, "complete": not bool(cursor)}


def saved_gift_projection(saved):
    if not isinstance(saved,types.SavedStarGift):
        raise TelyxError("native_saved_gift_unconfirmed")
    gift=saved.gift
    if not isinstance(gift,(types.StarGift,types.StarGiftUnique)):
        raise TelyxError("native_saved_gift_unconfirmed")
    unique=isinstance(gift,types.StarGiftUnique)
    row={"gift_id":str(gift.gift_id if unique else gift.id),"kind":"collectible" if unique else "regular",
         "date":date(saved.date),"hidden_from_profile":bool(saved.unsaved),
         "sender_name_hidden":bool(saved.name_hidden),"refunded":bool(saved.refunded),
         "can_upgrade":bool(saved.can_upgrade),"pinned_to_top":bool(saved.pinned_to_top)}
    if unique:
        row.update(collectible_id=str(gift.id),collectible_number=gift.num)
    else:
        row["catalog_stars"]=gift.stars
    # A catalog ID alone cannot identify an individual receipt.
    if saved.msg_id is not None:
        row["message_id"]=saved.msg_id
        row["receipt_ref"]="message:"+str(saved.msg_id)
    elif saved.saved_id is not None:
        row["receipt_ref"]="saved:"+str(saved.saved_id)
    elif unique:
        row["receipt_ref"]="collectible:"+str(gift.id)
    else:
        row["receipt_ref"]=None
    if saved.from_id is not None:
        row["marked_id"]=peer_id(saved.from_id)
    for key in ("convert_stars","upgrade_stars","transfer_stars","can_export_at","can_transfer_at","can_resell_at"):
        value=getattr(saved,key,None)
        if value is not None:
            row[key]=value
    # Do not project arbitrary gift message text, access hashes, blockchain
    # addresses, purchase/upgrade references or related users/chats vectors.
    return row


async def saved_gifts_inventory(client,req,check):
    response=await client(functions.payments.GetSavedStarGiftsRequest(
        types.InputPeerSelf(),req.offset,req.limit,exclude_hosted=True))
    check()
    if not isinstance(response,types.payments.SavedStarGifts) or type(response.count) is not int:
        raise TelyxError("native_saved_gifts_unconfirmed")
    rows=None if response.gifts is None else [saved_gift_projection(item) for item in response.gifts]
    # Missing receipt references are not fabricated or treated as duplicates.
    result=page(rows,response.next_offset,req.offset,"gifts",identity=lambda row:row["receipt_ref"])
    if rows is not None and any(row["receipt_ref"] is None for row in rows):
        result["receipt_identity_complete"]=False
    return {**result,"provider_count":response.count,"basis":"native_owned_received_star_gifts"}


async def read_entitlement(client, actor, req, method, check):
    if method=="account_message_effects_list":
        response=await client(functions.messages.GetAvailableEffectsRequest(0))
        check()
        if not isinstance(response,types.messages.AvailableEffects):
            raise TelyxError("message_effect_catalog_unconfirmed")
        rows=[]
        seen=set()
        for item in response.effects:
            if (not isinstance(item,types.AvailableEffect) or type(item.id) is not int
                    or item.id==0 or item.id in seen):
                raise TelyxError("message_effect_catalog_unconfirmed")
            seen.add(item.id)
            rows.append({"message_effect_id":str(item.id),"emoji":item.emoticon,
                         "premium_required":bool(item.premium_required),
                         "effect_sticker_id":item.effect_sticker_id,
                         **{k:getattr(item,k) for k in ("static_icon_id","effect_animation_id")
                            if getattr(item,k) is not None}})
        return {"effects":rows,"complete":True,"basis":"native_message_effect_catalog"}
    if method == "account_entitlements_read":
        users = await client(functions.users.GetUsersRequest([types.InputUserSelf()]))
        check()
        if not isinstance(users, list) or len(users) != 1:
            raise TelyxError("account_identity_changed")
        verify_self(users[0], actor)
        native = await client(functions.help.GetAppConfigRequest(0))
        check()
        return redact_json({"user_id": actor, "premium": bool(users[0].premium),
                            **app_config_projection(native), "basis": "native_self_and_app_config"})
    if method == "account_premium_options":
        response = await client(functions.help.GetPremiumPromoRequest())
        check()
        if not isinstance(response, types.help.PremiumPromo):
            raise TelyxError("premium_options_unconfirmed")
        users = await client(functions.users.GetUsersRequest([types.InputUserSelf()]))
        check()
        if not isinstance(users,list) or len(users)!=1:
            raise TelyxError("premium_identity_unconfirmed")
        verify_self(users[0],actor)
        options = [money_option(v, types.PremiumSubscriptionOption,
                    ("months", "currency", "amount", "current", "can_purchase_upgrade"))
                   for v in response.period_options]
        return {"user_id": actor, "premium": bool(users[0].premium), "options": options,
                "basis": "native_premium_promo", "complete": True}
    if method == "account_stars_balance":
        native = await client(functions.payments.GetStarsStatusRequest(types.InputPeerSelf()))
        check()
        return stars_status(native)
    if method == "account_stars_transactions":
        native = await client(functions.payments.GetStarsTransactionsRequest(
            types.InputPeerSelf(), req.offset, req.limit,
            inbound=True if req.direction == "inbound" else None,
            outbound=True if req.direction == "outbound" else None, ascending=req.ascending or None))
        check()
        result = stars_status(native)
        rows = None if native.history is None else [tx_projection(tx) for tx in native.history]
        return {**result, "direction": req.direction, "ascending": req.ascending,
                **page(rows, native.next_offset, req.offset, "transactions",
                       identity=lambda row: (row["transaction_ref"], row["refund"]))}
    if method == "account_stars_subscriptions":
        native = await client(functions.payments.GetStarsSubscriptionsRequest(
            types.InputPeerSelf(), req.offset, missing_balance=req.missing_balance or None))
        check()
        result = stars_status(native)
        rows = None if native.subscriptions is None else [subscription_projection(v) for v in native.subscriptions]
        return {**result, "missing_balance_filter": req.missing_balance,
                "subscriptions_missing_balance": native.subscriptions_missing_balance,
                **page(rows, native.subscriptions_next_offset, req.offset, "subscriptions",
                       identity=lambda row: row["subscription_ref"])}
    if method in ("account_stars_topup_options", "account_premium_gift_options"):
        stars = method == "account_stars_topup_options"
        request = functions.payments.GetStarsTopupOptionsRequest() if stars else functions.payments.GetPremiumGiftCodeOptionsRequest()
        response = await client(request)
        check()
        if not isinstance(response, list):
            raise TelyxError("financial_options_unconfirmed")
        cls = types.StarsTopupOption if stars else types.PremiumGiftCodeOption
        fields = ("stars", "currency", "amount", "extended") if stars else ("users", "months", "currency", "amount")
        return {"options": [money_option(v, cls, fields) for v in response],
                "complete": True, "basis": "native_stars_topup_options" if stars else "native_premium_gift_options"}
    if method == "account_star_gifts_inventory":
        return await saved_gifts_inventory(client,req,check)
    if method == "account_star_gifts_catalog":
        response = await client(functions.payments.GetStarGiftsRequest(0))
        check()
        if not isinstance(response, types.payments.StarGifts):
            raise TelyxError("star_gift_catalog_unconfirmed")
        rows = []
        complete = True
        for item in response.gifts:
            if not isinstance(item, types.StarGift):
                complete = False
                continue
            rows.append({"gift_id": item.id, "stars": item.stars, "convert_stars": item.convert_stars,
                         "sold_out": bool(item.sold_out), "limited": bool(item.limited),
                         "require_premium": bool(item.require_premium), "auction": bool(item.auction),
                         "availability_remains": item.availability_remains, "availability_total": item.availability_total,
                         "upgrade_stars": item.upgrade_stars, "resell_min_stars": item.resell_min_stars,
                         "per_user_remains": item.per_user_remains, "locked_until": date(item.locked_until_date)})
        if len({r["gift_id"] for r in rows}) != len(rows):
            raise TelyxError("star_gift_catalog_identity_unconfirmed")
        return {"gifts": rows, "complete": complete, "basis": "native_star_gift_catalog"}
    raise TelyxError("unknown_entitlement_read")
