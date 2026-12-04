# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native account consent/privacy inspection and exact dialog preferences.

These operations never resolve phone numbers, submit reports, accept terms,
send paid reactions or change authentication credentials.
"""
from telethon import functions,types,utils

from .bot_api import redact_json
from .config import TelyxError
from .diagnostic import native_readback_error
from .native_account import self_snapshot,contact_reference,status_projection
from .native_dialogs import dialog_context
from .message_content import projected_entities,redact_projected_links
from .peers import peer_id,describe_peer
from .values import digest

PRIVACY_READS={"account_content_policy_read","account_terms_read",
               "account_paid_reaction_privacy_read","contacts_ids_read",
               "contacts_statuses_read","contact_requirements_read"}
DIALOG_PRIVACY_MUTATIONS={"dialog_private_configure","dialog_contact_bar_dismiss"}

CONTACT_BAR_FLAGS=("report_spam","add_contact","block_contact","share_contact",
                   "need_contacts_exception")
ACTION_FLAGS=CONTACT_BAR_FLAGS+("report_geo","autoarchived","invite_members","request_chat_broadcast")
USER_FLAGS=("blocked","blocked_my_stories_from","phone_calls_available","phone_calls_private",
            "video_calls_available","voice_messages_forbidden","read_dates_private",
            "contact_require_premium","can_pin_message","translations_disabled",
            "noforwards_my_enabled","noforwards_peer_enabled","unofficial_security_risk")


def nonnegative(value,kind):
    if type(value) is not int or value<0:
        raise TelyxError(kind)
    return value


async def contact_ids(client,check):
    rows=await client(functions.contacts.GetContactIDsRequest(0))
    check()
    if not isinstance(rows,list) or any(type(mid) is not int or mid<0 for mid in rows):
        raise TelyxError("contact_id_inventory_unavailable")
    # Zero is an intentionally unresolved contact, not a Telegram identity.
    # Duplicate nonzero IDs may identify multiple phonebook entries for the
    # same user; preserve the count without returning duplicate peer rows.
    counts={}
    for mid in rows:
        if mid:
            counts[mid]=counts.get(mid,0)+1
    return {"peers":[{"marked_id":mid,"entry_count":count} for mid,count in counts.items()],
            "unresolved_entry_count":rows.count(0),"entry_count":len(rows),
            "complete":True,"basis":"native_contact_id_vector"}


async def contact_statuses(client,check):
    rows=await client(functions.contacts.GetStatusesRequest())
    check()
    if not isinstance(rows,list):
        raise TelyxError("contact_status_inventory_unavailable")
    peers=[]
    seen=set()
    for row in rows:
        if (not isinstance(row,types.ContactStatus) or type(row.user_id) is not int
                or row.user_id<=0 or row.user_id in seen):
            raise TelyxError("contact_status_identity_unconfirmed")
        seen.add(row.user_id)
        peers.append({"marked_id":row.user_id,**status_projection(row.status)})
    return {"peers":peers,"complete":True,"coverage":"provider_accessible_contacts",
            "transient":True,"basis":"native_contact_statuses"}


async def contact_requirements(client,actor,req,check):
    users=[]
    for mid in req.peer_ids:
        users.append(types.InputUserSelf() if mid==actor else await contact_reference(client,actor,mid,check))
    check()
    result=await client(functions.users.GetRequirementsToContactRequest(users))
    check()
    if not isinstance(result,list) or len(result)!=len(users):
        raise TelyxError("contact_requirements_correlation_unconfirmed")
    rows=[]
    complete=True
    for mid,native in zip(req.peer_ids,result):
        if isinstance(native,types.RequirementToContactEmpty):
            value={"kind":"none"}
        elif isinstance(native,types.RequirementToContactPremium):
            value={"kind":"premium"}
        elif isinstance(native,types.RequirementToContactPaidMessages):
            value={"kind":"paid_messages","stars":nonnegative(native.stars_amount,"contact_requirement_amount_invalid")}
        else:
            value={"kind":"unrecognized","native_type":type(native).__name__}
            complete=False
        rows.append({"marked_id":mid,"requirement":value})
    # The empty requirement means no requirement in this native check, not
    # proof of a successful send, lack of block, or permanent eligibility.
    return {"peers":rows,"affected_peer_ids":list(req.peer_ids),"complete":complete,
            "basis":"native_contact_requirements","message_delivery_verified":False}


def terms_projection(native):
    if isinstance(native,types.help.TermsOfServiceUpdateEmpty):
        return {"pending":False,"expires":native.expires.isoformat() if native.expires is not None else None,
                "basis":"native_terms_update"}
    if (not isinstance(native,types.help.TermsOfServiceUpdate) or
            not isinstance(native.terms_of_service,types.help.TermsOfService)):
        raise TelyxError("account_terms_snapshot_unavailable")
    terms=native.terms_of_service
    if not isinstance(terms.id,types.DataJSON) or not isinstance(terms.id.data,str) or not terms.id.data:
        raise TelyxError("account_terms_identity_unconfirmed")
    return redact_json(redact_projected_links({
        "pending":True,"expires":native.expires.isoformat() if native.expires is not None else None,
        "terms_ref":digest(["native_terms",terms.id.data]),"text":terms.text,
        "entities":projected_entities(terms.entities,terms.text),
        "popup":bool(terms.popup),"min_age_confirm":terms.min_age_confirm,
        "basis":"native_terms_update"}))


async def paid_reaction_privacy(client,actor,check):
    response=await client(functions.messages.GetPaidReactionPrivacyRequest())
    check()
    if isinstance(response,(types.Updates,types.UpdatesCombined)):
        updates=response.updates
    elif isinstance(response,types.UpdateShort):
        updates=[response.update]
    else:
        raise TelyxError("paid_reaction_privacy_snapshot_unavailable")
    rows=[u.private for u in updates if isinstance(u,types.UpdatePaidReactionPrivacy)]
    if len(rows)!=1:
        raise TelyxError("paid_reaction_privacy_snapshot_unavailable")
    native=rows[0]
    related=[]
    if isinstance(native,types.PaidReactionPrivacyDefault):
        value={"kind":"default"}
    elif isinstance(native,types.PaidReactionPrivacyAnonymous):
        value={"kind":"anonymous"}
    elif isinstance(native,types.PaidReactionPrivacyPeer):
        mid=actor if isinstance(native.peer,types.InputPeerSelf) else peer_id(native.peer)
        value={"kind":"peer","marked_id":mid}
        related.append(mid)
    else:
        raise TelyxError("paid_reaction_privacy_representation_unavailable")
    return {"privacy":value,"affected_peer_ids":related,"basis":"native_paid_reaction_privacy"}


async def read_privacy_state(client,actor,req,method,check):
    if method=="contacts_ids_read":
        return await contact_ids(client,check)
    if method=="contacts_statuses_read":
        return await contact_statuses(client,check)
    if method=="contact_requirements_read":
        return await contact_requirements(client,actor,req,check)
    if method=="account_content_policy_read":
        native=await client(functions.account.GetContentSettingsRequest())
        check()
        if not isinstance(native,types.account.ContentSettings):
            raise TelyxError("content_policy_snapshot_unavailable")
        return {"sensitive_enabled":bool(native.sensitive_enabled),
                "sensitive_can_change":bool(native.sensitive_can_change),"basis":"native_content_settings"}
    if method=="account_terms_read":
        native=await client(functions.help.GetTermsOfServiceUpdateRequest())
        check()
        return terms_projection(native)
    if method=="account_paid_reaction_privacy_read":
        return await paid_reaction_privacy(client,actor,check)
    raise TelyxError("unknown_privacy_inspection")


def action_bar(settings):
    if not isinstance(settings,types.PeerSettings):
        raise TelyxError("peer_settings_snapshot_unavailable")
    stars=settings.charge_paid_message_stars
    if stars is not None:
        nonnegative(stars,"peer_paid_message_amount_invalid")
    # A join request's title, management deep link, location distance and
    # phone-derived country are not necessary to establish action availability.
    # Do not return those potentially unrelated/private data fields.
    return {**{key:bool(getattr(settings,key)) for key in ACTION_FLAGS},
            "join_request_notice":settings.request_chat_title is not None and settings.request_chat_date is not None,
            "business_managed":settings.business_bot_id is not None and settings.business_bot_manage_url is not None,
            "business_bot_paused":bool(settings.business_bot_paused),
            "business_bot_can_reply":bool(settings.business_bot_can_reply),
            "charge_paid_message_stars":stars,
            "contact_bar_active":any(bool(getattr(settings,key)) for key in CONTACT_BAR_FLAGS)}


async def private_full_user(client,entity,actor,check):
    peer,_=dialog_context(entity,actor)
    if peer.namespace!="user":
        raise TelyxError("private_dialog_settings_not_applicable",peer_kind=peer.kind)
    if peer.marked_id==actor:
        actual,full=await self_snapshot(client,actor,check)
    else:
        response=await client(functions.users.GetFullUserRequest(utils.get_input_user(entity)))
        check()
        if (not isinstance(response,types.users.UserFull) or
                not isinstance(response.full_user,types.UserFull) or response.full_user.id!=peer.marked_id):
            raise TelyxError("private_dialog_snapshot_identity_unconfirmed")
        matches=[row for row in response.users if getattr(row,"id",None)==peer.marked_id]
        if len(matches)!=1:
            raise TelyxError("private_dialog_snapshot_identity_unconfirmed")
        actual,full=matches[0],response.full_user
        identity=describe_peer(actual,actor_id=actor)
        if identity.kind!=peer.kind or identity.representation!="full":
            raise TelyxError("private_dialog_snapshot_identity_unconfirmed")
    return peer,actual,full


async def private_snapshot(client,entity,actor,check):
    peer,actual,full=await private_full_user(client,entity,actor,check)
    ttl=full.ttl_period or 0
    nonnegative(ttl,"private_dialog_ttl_invalid")
    if full.send_paid_messages_stars is not None:
        nonnegative(full.send_paid_messages_stars,"peer_paid_message_amount_invalid")
    return {"marked_id":peer.marked_id,"peer_kind":peer.kind,
            "action_bar":action_bar(full.settings),
            "privacy":{**{key:bool(getattr(full,key)) for key in USER_FLAGS},
                       "ttl_period":ttl,"send_paid_messages_stars":full.send_paid_messages_stars},
            "trust":{"verified":bool(actual.verified),"scam":bool(actual.scam),
                     "fake":bool(actual.fake),"restricted":bool(actual.restricted)},
            "basis":"native_full_user_settings"}


async def read_peer_settings(client,entity,actor,check):
    peer,input_peer=dialog_context(entity,actor)
    if peer.namespace=="user":
        return await private_snapshot(client,entity,actor,check)
    response=await client(functions.messages.GetPeerSettingsRequest(input_peer))
    check()
    if not isinstance(response,types.messages.PeerSettings):
        raise TelyxError("peer_settings_snapshot_unavailable")
    return {"marked_id":peer.marked_id,"peer_kind":peer.kind,
            "action_bar":action_bar(response.settings),"basis":"native_peer_settings"}


async def verify_transfer_allowed(client,entity,actor,message,check,*,fresh_entity=False):
    """Honor native transfer protection; ordinary read metadata is separate.

    A protected private human chat has no message-level noforwards flag.
    For a group/channel use fresh peer flags, not a cached target binding.
    The exact message/context is already verified by the calling route.
    Telegram disallows private-chat-wide protection for bots and self.
    """
    check()
    if message.noforwards:
        raise TelyxError("provider_content_protected",basis="native_message_flag")
    peer=describe_peer(entity,actor_id=actor)
    if peer.kind in ("bot","self"):
        return
    if peer.namespace=="user":
        _,_,full=await private_full_user(client,entity,actor,check)
        if full.noforwards_my_enabled or full.noforwards_peer_enabled:
            raise TelyxError("provider_content_protected",basis="native_private_dialog_flag")
    else:
        actual=entity if fresh_entity else await client.get_entity(peer.marked_id)
        check()
        current=describe_peer(actual,actor_id=actor)
        if (current.marked_id!=peer.marked_id or current.kind!=peer.kind
                or current.representation!="full"):
            raise TelyxError("content_protection_identity_unconfirmed")
        if getattr(actual,"noforwards",False):
            raise TelyxError("provider_content_protected",basis="native_chat_flag")
    check()


async def change_dialog_privacy(client,entity,actor,req,method,check,authorize,progress):
    peer,input_peer=dialog_context(entity,actor)
    if method=="dialog_private_configure":
        before=await private_snapshot(client,entity,actor,check)
        field,desired=req.field,req.value
        prior=before["privacy"][field]
        native=(functions.messages.TogglePeerTranslationsRequest(input_peer,disabled=desired)
                if field=="translations_disabled" else
                functions.messages.SetHistoryTTLRequest(input_peer,desired))
        def matches(result):
            return result["privacy"][field]==desired
        info={"field":field,"prior":prior,"requested":desired}
        def read():
            return private_snapshot(client,entity,actor,check)
    elif method=="dialog_contact_bar_dismiss":
        before=await read_peer_settings(client,entity,actor,check)
        native=functions.messages.HidePeerSettingsBarRequest(input_peer)
        def matches(result):
            return not result["action_bar"]["contact_bar_active"]
        info={"prior_contact_bar_active":before["action_bar"]["contact_bar_active"]}
        def read():
            return read_peer_settings(client,entity,actor,check)
    else:
        raise TelyxError("unknown_dialog_privacy_action")
    authorize()
    check()
    if matches(before):
        return {**before,"transition":"already_in_requested_state"}
    ack=await client(native)
    try:
        check()
        updates_ack=method=="dialog_private_configure" and req.field=="ttl_period"
        if (not isinstance(ack,(types.Updates,types.UpdatesCombined,types.UpdateShort,types.UpdatesTooLong))
                if updates_ack else ack is not True):
            raise TelyxError("dialog_privacy_ack_unconfirmed")
        progress({"stage":"native_dialog_privacy_ack","marked_id":peer.marked_id,**info})
        after=await read()
        if not matches(after):
            raise TelyxError("dialog_privacy_effect_unconfirmed")
        authorize()
    except Exception as exc:
        raise native_readback_error("dialog_privacy_readback_unconfirmed",exc) from None
    return {**after,"transition":"requested_state_verified"}
