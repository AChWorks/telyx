# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Verified account settings, ordered privacy rules and contact exceptions."""
from copy import copy
from inspect import signature

from telethon import errors,functions,types,utils

from .bot_api import redact_json
from .config import TelyxError
from .native_account import verify_self,contact_snapshot,contact_reference,contact_projection
from .native_business import BUSINESS_READS,BUSINESS_MUTATIONS,read_business,change_business,business_related_ids
from .native_authorizations import read_authorizations,read_security,change_authorization
from .native_notifications import (notification_patch,notification_projection,notification_exceptions,
                                   notification_ack_evidence,NOTIFY_CATEGORIES)
from .diagnostic import native_readback_error
from .peers import peer_id
from .native_entitlements import ENTITLEMENT_READS, read_entitlement
from .native_business_links import LINK_READS, LINK_MUTATIONS, read_links, change_link
from .native_account_media import MEDIA_READS, MEDIA_MUTATIONS, read_media_setting, change_media_setting


PRIVACY_KEYS={name:getattr(types,"InputPrivacyKey"+suffix) for name,suffix in (
    ("status_timestamp","StatusTimestamp"),("chat_invite","ChatInvite"),
    ("phone_call","PhoneCall"),("phone_p2p","PhoneP2P"),("forwards","Forwards"),
    ("profile_photo","ProfilePhoto"),("phone_number","PhoneNumber"),
    ("added_by_phone","AddedByPhone"),("voice_messages","VoiceMessages"),
    ("about","About"),("birthday","Birthday"),("star_gifts_auto_save","StarGiftsAutoSave"),
    ("no_paid_messages","NoPaidMessages"),("saved_music","SavedMusic"))}
_RULE_NAMES=("allow_all","disallow_all","allow_contacts","disallow_contacts",
             "allow_users","disallow_users","allow_chat_participants","disallow_chat_participants",
             "allow_close_friends","allow_premium","allow_bots","disallow_bots")
_INPUT_RULES={name:getattr(types,"InputPrivacyValue"+name.title().replace("_","")) for name in _RULE_NAMES}
_OUTPUT_RULES={getattr(types,"PrivacyValue"+name.title().replace("_","")):name for name in _RULE_NAMES}


def project_privacy(response):
    if not isinstance(response,types.account.PrivacyRules):
        raise TelyxError("privacy_snapshot_unavailable")
    inventory={}
    for chat in response.chats:
        # Native privacy vectors contain unmarked chat IDs. Resolve from
        # this response's actual entity namespace, never guess by magnitude.
        inventory.setdefault(chat.id,set()).add(peer_id(chat))
    rules=[]
    complete=True
    for native in response.rules:
        kind=_OUTPUT_RULES.get(type(native))
        if kind is None:
            rules.append({"kind":"unrecognized","native_type":type(native).__name__})
            complete=False
            continue
        row={"kind":kind}
        if kind.endswith("_users"):
            values=list(native.users)
            if any(type(mid) is not int or mid<=0 for mid in values) or len(set(values))!=len(values):
                raise TelyxError("privacy_rule_identity_mismatch")
            row["peer_ids"]=values
        elif kind.endswith("_chat_participants"):
            values=[]
            unresolved=0
            if len(set(native.chats))!=len(native.chats):
                raise TelyxError("privacy_rule_identity_mismatch")
            for raw in native.chats:
                candidates=inventory.get(raw,set())
                if len(candidates)!=1:
                    unresolved+=1
                    continue
                values.append(next(iter(candidates)))
            row["peer_ids"]=values
            if unresolved:
                complete=False
                row["unresolved_peer_count"]=unresolved
        rules.append(row)
    return {"rules":rules,"complete":complete,"basis":"native_privacy_rules"}


def rule_ids(rules):
    return {mid for rule in rules for mid in (rule.get("peer_ids") or [])}


def rule_identity(rules):
    # Rule order is semantic. Order inside one exception vector is not.
    return [(rule["kind"],tuple(sorted(rule.get("peer_ids") or []))) for rule in rules]


async def read_privacy(client,key,check):
    response=await client(functions.account.GetPrivacyRequest(PRIVACY_KEYS[key]()))
    check()
    return {"key":key,**project_privacy(response)}


async def native_rules(client,actor,rules,check,authorize):
    values=[]
    raw_namespaces={}
    for rule in rules:
        ids=rule.get("peer_ids",[])
        for mid in ids:
            authorize(mid)
        cls=_INPUT_RULES[rule["kind"]]
        if rule["kind"].endswith("_users"):
            users=[]
            for mid in ids:
                users.append(types.InputUserSelf() if mid==actor else
                             await contact_reference(client,actor,mid,check))
                check()
            values.append(cls(users))
        elif rule["kind"].endswith("_chat_participants"):
            raw_ids=[]
            for mid in ids:
                entity=await client.get_entity(mid)
                check()
                if peer_id(entity)!=mid:
                    raise TelyxError("privacy_rule_identity_mismatch")
                raw=utils.resolve_id(mid)[0]
                if raw in raw_namespaces and raw_namespaces[raw]!=mid:
                    raise TelyxError("privacy_rule_namespace_ambiguous")
                raw_namespaces[raw]=mid
                raw_ids.append(raw)
            values.append(cls(raw_ids))
        else:
            values.append(cls())
    return values


def uncertain(kind,exc):
    return TelyxError(kind,error_type=type(exc).__name__,
                      reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed")


async def change_privacy(client,actor,req,check,authorize,progress):
    before=await read_privacy(client,req.key,check)
    desired=[rule.model_dump(exclude_none=True) for rule in req.rules]
    if not before["complete"]:
        raise TelyxError("privacy_snapshot_incomplete")
    affected=sorted(rule_ids(before["rules"])|rule_ids(desired))
    for mid in affected:
        authorize(mid)
    authorize(None)
    if rule_identity(before["rules"])==rule_identity(desired):
        return {**before,"affected_peer_ids":affected,"transition":"already_in_requested_state"}
    native=await native_rules(client,actor,desired,check,authorize)
    for mid in affected:
        authorize(mid)
    authorize(None)
    check()
    progress({"stage":"privacy_rule_effect_intent","affected_peer_ids":affected})
    ack=await client(functions.account.SetPrivacyRequest(PRIVACY_KEYS[req.key](),native))
    try:
        check()
        observed=project_privacy(ack)
        if not observed["complete"] or rule_identity(observed["rules"])!=rule_identity(desired):
            raise TelyxError("privacy_acknowledgement_unconfirmed")
        after=await read_privacy(client,req.key,check)
        if not after["complete"] or rule_identity(after["rules"])!=rule_identity(desired):
            raise TelyxError("privacy_effect_unconfirmed")
        for mid in affected:
            authorize(mid)
        authorize(None)
    except Exception as exc:
        raise uncertain("privacy_readback_unconfirmed",exc) from None
    return {**after,"affected_peer_ids":affected,"transition":"requested_state_verified"}


_GLOBAL_FLAGS=tuple(name for name in signature(types.GlobalPrivacySettings).parameters
                    if name not in ("noncontact_peers_paid_stars","disallowed_gifts"))
_GIFT_FLAGS=tuple(signature(types.DisallowedGiftsSettings).parameters)


def project_global(native):
    if not isinstance(native,types.GlobalPrivacySettings):
        raise TelyxError("global_privacy_snapshot_unavailable")
    gifts=native.disallowed_gifts
    if gifts is not None and not isinstance(gifts,types.DisallowedGiftsSettings):
        raise TelyxError("global_privacy_gift_settings_unavailable")
    return {**{name:bool(getattr(native,name)) for name in _GLOBAL_FLAGS},
            "noncontact_peers_paid_stars":native.noncontact_peers_paid_stars or 0,
            "disallowed_gifts":{name:bool(getattr(gifts,name,None)) for name in _GIFT_FLAGS}}


async def read_global_privacy(client,check):
    native=await client(functions.account.GetGlobalPrivacySettingsRequest())
    check()
    return project_global(native),native


async def change_global_privacy(client,req,check,authorize):
    before,native=await read_global_privacy(client,check)
    settings=copy(native)
    patch=req.model_dump(exclude={"network","account","operation_id"},exclude_none=True)
    if "disallowed_gifts" in patch:
        gifts=copy(native.disallowed_gifts) if native.disallowed_gifts is not None else types.DisallowedGiftsSettings()
        for field,value in patch.pop("disallowed_gifts").items():
            setattr(gifts,field,value)
        settings.disallowed_gifts=gifts
    for field,value in patch.items():
        setattr(settings,field,value)
    expected=project_global(settings)
    authorize(None)
    if before==expected:
        return {**before,"transition":"already_in_requested_state","basis":"native_global_privacy"}
    check()
    ack=await client(functions.account.SetGlobalPrivacySettingsRequest(settings))
    try:
        check()
        if project_global(ack)!=expected:
            raise TelyxError("global_privacy_acknowledgement_unconfirmed")
        after,_=await read_global_privacy(client,check)
        if after!=expected:
            raise TelyxError("global_privacy_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise uncertain("global_privacy_readback_unconfirmed",exc) from None
    return {**after,"transition":"requested_state_verified","basis":"native_global_privacy"}


async def read_account_notification(client,req,check):
    native=await client(functions.account.GetNotifySettingsRequest(NOTIFY_CATEGORIES[req.category]()))
    check()
    return {"category":req.category,**notification_projection(native),"basis":"native_account_notification"},native


async def change_account_notification(client,req,check,authorize,progress):
    before,native=await read_account_notification(client,req,check)
    settings,matches=notification_patch(before,native,req.value)
    authorize(None)
    if matches(before):
        return {**before,"transition":"already_in_requested_state"}
    check()
    ack=await client(functions.account.UpdateNotifySettingsRequest(NOTIFY_CATEGORIES[req.category](),settings))
    try:
        check()
        if ack is not True:
            raise TelyxError("notification_ack_unconfirmed")
        progress(notification_ack_evidence(before,req.value))
        after,_=await read_account_notification(client,req,check)
        if not matches(after):
            raise TelyxError("account_notification_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise native_readback_error("account_notification_readback_unconfirmed",exc) from None
    return {**after,"transition":"requested_state_verified"}


async def read_status(client,actor,check):
    response=await client(functions.users.GetUsersRequest([types.InputUserSelf()]))
    check()
    if not isinstance(response,list) or len(response)!=1:
        raise TelyxError("account_status_identity_unconfirmed")
    user=response[0]
    verify_self(user,actor)
    native=user.status
    value={"user_id":actor,"basis":"native_own_user_status","transient":True}
    if isinstance(native,types.UserStatusOnline):
        value.update(status="online",expires=native.expires.isoformat() if native.expires is not None else None)
    elif isinstance(native,types.UserStatusOffline):
        value.update(status="offline",was_online=native.was_online.isoformat() if native.was_online is not None else None)
    elif isinstance(native,(types.UserStatusRecently,types.UserStatusLastWeek,types.UserStatusLastMonth)):
        value.update(status={types.UserStatusRecently:"recently",types.UserStatusLastWeek:"last_week",
                             types.UserStatusLastMonth:"last_month"}[type(native)])
    elif native is None or isinstance(native,types.UserStatusEmpty):
        value.update(status="unknown")
    else:
        value.update(status="unknown",native_type=type(native).__name__)
    return value


async def change_status(client,actor,req,check,authorize,progress):
    before=await read_status(client,actor,check)
    desired="offline" if req.offline else "online"
    authorize(None)
    # Online is a time-limited native state; submitting an explicit online
    # request refreshes it even when the prior snapshot was online.
    if req.offline and before["status"]==desired:
        return {**before,"transition":"already_in_requested_state"}
    check()
    ack=await client(functions.account.UpdateStatusRequest(req.offline))
    try:
        check()
        if ack is not True:
            raise TelyxError("account_status_ack_unconfirmed")
        progress({"stage":"native_presence_ack","requested_status":desired,
                  "prior_status":before["status"]})
        after=await read_status(client,actor,check)
        if after["status"]!=desired:
            raise TelyxError("account_status_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise native_readback_error("account_status_readback_unconfirmed",exc) from None
    return {**after,"transition":"requested_state_verified"}


_PREFERENCES={
    # Telegram Desktop's own reloadContactSignupSilent maps BoolTrue to silent.
    "contact_signup_silent":(functions.account.GetContactSignUpNotificationRequest,bool,None,
                            functions.account.SetContactSignUpNotificationRequest),
    "default_history_ttl_seconds":(functions.messages.GetDefaultHistoryTTLRequest,types.DefaultHistoryTTL,"period",
                                   functions.messages.SetDefaultHistoryTTLRequest),
    "account_ttl_days":(functions.account.GetAccountTTLRequest,types.AccountDaysTTL,"days",
                        lambda value:functions.account.SetAccountTTLRequest(types.AccountDaysTTL(value))),
    "authorization_ttl_days":(functions.account.GetAuthorizationsRequest,types.account.Authorizations,
                              "authorization_ttl_days",functions.account.SetAuthorizationTTLRequest),
}


async def read_preference(client,req,check):
    getter,kind,field,_=_PREFERENCES[req.field]
    native=await client(getter())
    check()
    if not isinstance(native,kind):
        raise TelyxError("account_preference_snapshot_unavailable")
    value=native if field is None else getattr(native,field)
    if (type(value) is not bool if field is None else type(value) is not int or value<0):
        raise TelyxError("account_preference_snapshot_unavailable")
    return {"field":req.field,"value":value,"basis":"native_account_preference"}


async def change_preference(client,req,check,authorize):
    before=await read_preference(client,req,check)
    authorize(None)
    if before["value"]==req.value:
        return {**before,"transition":"already_in_requested_state"}
    _,_,_,setter=_PREFERENCES[req.field]
    check()
    await client(setter(req.value))
    try:
        after=await read_preference(client,req,check)
        if after["value"]!=req.value:
            raise TelyxError("account_preference_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise uncertain("account_preference_readback_unconfirmed",exc) from None
    return {**after,"transition":"requested_state_verified"}


def username_projection(user,actor):
    verify_self(user,actor)
    if user.usernames is None:
        rows=[{"username":user.username,"active":True,"editable":True}] if user.username else []
    else:
        rows=[]
        for entry in user.usernames:
            if not isinstance(entry,types.Username) or not entry.username:
                raise TelyxError("username_snapshot_unavailable")
            rows.append({"username":entry.username,"active":bool(entry.active),"editable":bool(entry.editable)})
        if user.username and not any(row["username"].casefold()==user.username.casefold() for row in rows):
            raise TelyxError("username_snapshot_inconsistent")
    if len({row["username"].casefold() for row in rows})!=len(rows) or sum(row["editable"] for row in rows)>1:
        raise TelyxError("username_snapshot_inconsistent")
    active=[row["username"] for row in rows if row["active"]]
    return {"user_id":actor,"editable_username":next((row["username"] for row in rows if row["editable"]),None),
            "primary_username":active[0] if active else None,"active_usernames":active,
            "usernames":rows,"basis":"native_self_usernames"}


async def read_usernames(client,actor,check):
    response=await client(functions.users.GetUsersRequest([types.InputUserSelf()]))
    check()
    if not isinstance(response,list) or len(response)!=1:
        raise TelyxError("username_snapshot_unavailable")
    return username_projection(response[0],actor)


async def check_username(client,req,check):
    try:
        available=await client(functions.account.CheckUsernameRequest(req.username))
    except (errors.UsernameInvalidError,errors.UsernameOccupiedError,errors.UsernamePurchaseAvailableError) as exc:
        check()
        state={errors.UsernameInvalidError:"invalid",errors.UsernameOccupiedError:"occupied",
               errors.UsernamePurchaseAvailableError:"purchase_available"}[type(exc)]
        return {"username":req.username,"available":False,"state":state,"basis":"native_username_check"}
    check()
    if type(available) is not bool:
        raise TelyxError("username_check_unavailable")
    return {"username":req.username,"available":available,
            "state":"available" if available else "unavailable","basis":"native_username_check"}


def collectible_state(snapshot):
    return {row["username"].casefold():row["active"] for row in snapshot["usernames"] if not row["editable"]}


async def change_username(client,actor,req,method,check,authorize):
    before=await read_usernames(client,actor,check)
    names={row["username"].casefold():row for row in before["usernames"]}
    collect=collectible_state(before)
    if method=="account_username_set":
        requested=req.username.casefold()
        def matches(observed):
            return ((observed["editable_username"] or "").casefold()==requested
                    and collectible_state(observed)==collect)
        native=functions.account.UpdateUsernameRequest(req.username)
    elif method=="account_username_toggle":
        key=req.username.casefold()
        if key not in collect:
            raise TelyxError("collectible_username_not_associated")
        expected={**collect,key:req.active}
        def matches(observed):
            return (collectible_state(observed)==expected and
                    observed["editable_username"]==before["editable_username"])
        native=functions.account.ToggleUsernameRequest(names[key]["username"],req.active)
    else:
        desired=[name.casefold() for name in req.order]
        if set(desired)!={name.casefold() for name in before["active_usernames"]}:
            raise TelyxError("username_order_requires_active_inventory")
        def matches(observed):
            return ([name.casefold() for name in observed["active_usernames"]]==desired and
                    collectible_state(observed)==collect and
                    observed["editable_username"]==before["editable_username"])
        native=functions.account.ReorderUsernamesRequest([names[key]["username"] for key in desired])
    authorize(None)
    if matches(before):
        return {**before,"transition":"already_in_requested_state"}
    check()
    try:
        ack=await client(native)
    except errors.UsernameNotModifiedError:
        ack=None
    try:
        check()
        if method=="account_username_set" and ack is not None:
            verify_self(ack,actor)
        after=await read_usernames(client,actor,check)
        if not matches(after):
            raise TelyxError("username_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise uncertain("username_readback_unconfirmed",exc) from None
    return {**after,"transition":"requested_state_verified"}


async def read_close_friends(client,actor,check):
    entries,complete=await contact_snapshot(client,actor,check)
    rows=[contact_projection(entry) for entry in entries.values() if entry[1].close_friend]
    return {"peers":rows,"complete":complete,"basis":"native_close_friend_contacts"}


async def change_close_friends(client,actor,req,check,authorize,progress):
    before=await read_close_friends(client,actor,check)
    if not before["complete"]:
        raise TelyxError("close_friends_snapshot_incomplete")
    prior={row["marked_id"] for row in before["peers"]}
    desired=set(req.peer_ids)
    affected=sorted(prior|desired)
    for mid in affected:
        authorize(mid)
    authorize(None)
    if prior==desired:
        return {**before,"affected_peer_ids":affected,"transition":"already_in_requested_state"}
    check()
    progress({"stage":"close_friends_effect_intent","affected_peer_ids":affected})
    await client(functions.contacts.EditCloseFriendsRequest(req.peer_ids))
    try:
        after=await read_close_friends(client,actor,check)
        if not after["complete"] or {row["marked_id"] for row in after["peers"]}!=desired:
            raise TelyxError("close_friends_effect_unconfirmed")
        for mid in affected:
            authorize(mid)
        authorize(None)
    except Exception as exc:
        raise uncertain("close_friends_readback_unconfirmed",exc) from None
    return {**after,"affected_peer_ids":affected,"transition":"requested_state_verified"}


SETTINGS_READS={"account_authorizations_list","account_security_read","account_privacy_read","account_global_privacy_read","account_notification_read",
                "account_preference_read","account_usernames_read","account_username_check","close_friends_read",
                "account_notification_exceptions","account_status_read"} | BUSINESS_READS | ENTITLEMENT_READS | LINK_READS | MEDIA_READS
SETTINGS_MUTATIONS={"account_authorization_set","account_authorization_revoke","account_privacy_set","account_global_privacy_set","account_notification_set",
                    "account_preference_set","account_username_set","account_username_toggle",
                    "account_username_order","close_friends_set","account_status_set"} | BUSINESS_MUTATIONS | LINK_MUTATIONS | MEDIA_MUTATIONS


def setting_peer_ids(method,req):
    if method=="account_privacy_set":
        return sorted(rule_ids(rule.model_dump() for rule in req.rules))
    if method=="close_friends_set":
        return list(req.peer_ids)
    if method=="account_autosave_set":
        return [] if req.marked_id is None else [req.marked_id]
    return business_related_ids(method,req)


async def read_account_setting(client,actor,req,method,check):
    if method in ENTITLEMENT_READS:
        return await read_entitlement(client,actor,req,method,check)
    if method in LINK_READS:
        return await read_links(client,req,method,check)
    if method in MEDIA_READS:
        return await read_media_setting(client,actor,req,method,check)
    if method in BUSINESS_READS:
        return await read_business(client,actor,req,method,check)
    if method=="account_authorizations_list":
        return await read_authorizations(client,actor,req,check)
    if method=="account_security_read":
        return await read_security(client,check)
    if method=="account_privacy_read":
        return await read_privacy(client,req.key,check)
    if method=="account_global_privacy_read":
        result,_=await read_global_privacy(client,check)
        return {**result,"basis":"native_global_privacy"}
    if method=="account_notification_read":
        result,_=await read_account_notification(client,req,check)
        return result
    if method=="account_notification_exceptions":
        return await notification_exceptions(client,req,check)
    if method=="account_status_read":
        return await read_status(client,actor,check)
    if method=="account_preference_read":
        return await read_preference(client,req,check)
    if method=="account_usernames_read":
        return redact_json(await read_usernames(client,actor,check))
    if method=="account_username_check":
        return await check_username(client,req,check)
    if method=="close_friends_read":
        return await read_close_friends(client,actor,check)
    raise TelyxError("unknown_account_setting")


async def change_account_setting(client,actor,req,method,check,authorize,progress):
    if method in LINK_MUTATIONS:
        return await change_link(client,req,method,check,authorize,progress)
    if method in MEDIA_MUTATIONS:
        return await change_media_setting(client,actor,req,method,check,authorize,progress)
    if method in BUSINESS_MUTATIONS:
        return await change_business(client,actor,req,method,check,authorize,progress)
    if method in ("account_authorization_set","account_authorization_revoke"):
        return await change_authorization(client,actor,req,method,check,authorize,progress)
    if method=="account_privacy_set":
        return await change_privacy(client,actor,req,check,authorize,progress)
    if method=="account_global_privacy_set":
        return await change_global_privacy(client,req,check,authorize)
    if method=="account_notification_set":
        return await change_account_notification(client,req,check,authorize,progress)
    if method=="account_status_set":
        return await change_status(client,actor,req,check,authorize,progress)
    if method=="account_preference_set":
        return await change_preference(client,req,check,authorize)
    if method.startswith("account_username_"):
        return redact_json(await change_username(client,actor,req,method,check,authorize))
    if method=="close_friends_set":
        return await change_close_friends(client,actor,req,check,authorize,progress)
    raise TelyxError("unknown_account_setting")
