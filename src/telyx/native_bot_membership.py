# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native Bot API admission, member roles and permissions.

The bot API is the authority for actual actor rights and eligibility.
A successful write acknowledgement is distinct from post-effect readback.
"""
from .config import TelyxError
from .values import digest

# Documented promoteChatMember and ChatPermissions fields. Use explicit
# booleans for replacement so native defaults cannot silently grant a right.
ADMIN_FIELDS = (
    "is_anonymous","can_manage_chat","can_delete_messages","can_manage_video_chats",
    "can_restrict_members","can_promote_members","can_change_info","can_invite_users",
    "can_post_stories","can_edit_stories","can_delete_stories","can_post_messages",
    "can_edit_messages","can_pin_messages","can_manage_topics","can_manage_direct_messages",
    "can_manage_tags","can_send_welcome_messages",
)
PERMISSION_FIELDS = (
    "can_send_messages","can_send_audios","can_send_documents","can_send_photos",
    "can_send_videos","can_send_video_notes","can_send_voice_notes","can_send_polls",
    "can_send_other_messages","can_add_web_page_previews","can_react_to_messages",
    "can_edit_tag","can_change_info","can_invite_users","can_pin_messages","can_manage_topics",
)

MEMBERSHIP_MUTATIONS=frozenset({
    "bot_actor_join_request_decide","bot_actor_join_query_answer","bot_actor_join_query_webapp",
    "bot_actor_member_admin_set","bot_actor_member_permissions_set","bot_actor_member_ban_set",
    "bot_actor_member_label_set","bot_actor_chat_permissions_set",
})


def complete_rights(value, fields):
    if set(value)-set(fields):
        raise ValueError("unknown native rights field")
    return {name:value.get(name,False) for name in fields}


def effective_admin(value):
    result=dict(value)
    if any(result[name] for name in ADMIN_FIELDS if name!="can_manage_chat"):
        result["can_manage_chat"]=True
    return result


def effective_permissions(value, independent):
    result=dict(value)
    if not independent:
        if result["can_send_other_messages"] or result["can_add_web_page_previews"]:
            for key in PERMISSION_FIELDS[:7]:
                result[key]=True
        if result["can_send_polls"]:
            result["can_send_messages"]=True
    return result


ADMIN_REQUIRED = frozenset(ADMIN_FIELDS)-{
    "can_post_messages","can_edit_messages","can_pin_messages","can_manage_topics",
    "can_manage_direct_messages","can_manage_tags",
}


def observed_rights(expected, observed, *, required=()):
    if not isinstance(observed,dict):
        return "not_observed"
    if set(required)-set(observed):
        return "provider_fields_missing"
    # Native optional fields may be absent when not applicable. Missing
    # documented required flags are never interpreted as verified false.
    if any(type(observed.get(name,False)) is not bool or observed.get(name,False)!=value
           for name,value in expected.items()):
        return "provider_fields_differ"
    if any(k.startswith("can_") and v is True and k not in expected
           for k,v in observed.items() if k!="can_be_edited"):
        return "unprojected_provider_rights"
    return "matched"


def membership_value(member):
    status=member["status"]
    if status in ("creator","administrator","member"):
        return True
    if status in ("left","kicked"):
        return False
    if status=="restricted":
        return member["rights"].get("is_member")
    return None


async def execute_membership(owner,method,req,api,actor,prepared):
    # Shared update/readback projection also owns tag/title observations.
    from .bot_actor import member_state,chat_projection
    result={"chat_id":req.chat_id,"basis":"native_bot_api_acknowledgement"}
    params={"chat_id":req.chat_id}
    user=getattr(req,"user_id",None)
    if user is not None:
        params["user_id"]=user
        result["user_id"]=user
    if method=="bot_actor_join_request_decide":
        native="approveChatJoinRequest" if req.decision=="approve" else "declineChatJoinRequest"
    elif method in ("bot_actor_join_query_answer","bot_actor_join_query_webapp"):
        params={"chat_join_request_query_id":prepared["join_query_id"]}
        if method=="bot_actor_join_query_answer":
            native="answerChatJoinRequestQuery"
            params["result"]=req.decision
        else:
            native="sendChatJoinRequestWebApp"
            params["web_app_url"]=req.web_app_url
    elif method=="bot_actor_member_admin_set":
        native="promoteChatMember"
        params.update(req.rights)
    elif method in ("bot_actor_member_permissions_set","bot_actor_chat_permissions_set"):
        native="restrictChatMember" if user is not None else "setChatPermissions"
        params.update(permissions=req.permissions,use_independent_chat_permissions=req.independent)
        if user is not None and req.until_date is not None:
            params["until_date"]=req.until_date
    elif method=="bot_actor_member_label_set":
        if req.kind=="tag":
            native="setChatMemberTag"
            params["tag"]=req.label
        else:
            native="setChatAdministratorCustomTitle"
            params["custom_title"]=req.label
    elif method=="bot_actor_member_ban_set":
        native="banChatMember" if req.banned else "unbanChatMember"
        if req.banned:
            if req.until_date is not None:
                params["until_date"]=req.until_date
            if req.revoke_messages is not None:
                if not req.revoke_messages:
                    chat=chat_projection(await api.call("getChat",chat_id=req.chat_id),req.chat_id)
                    if chat["chat_type"] in ("supergroup","channel"):
                        raise TelyxError("provider_requires_message_revocation",effect_dispatched=False)
                params["revoke_messages"]=req.revoke_messages
        else:
            params["only_if_banned"]=req.only_if_banned
    else:
        raise TelyxError("unknown_bot_actor_membership_method",effect_dispatched=False)
    affected=prepared["membership_affected_peer_ids"]
    owner.authorize(req,method,*affected)
    if await api.call(native,**params) is not True:
        raise TelyxError("bot_actor_membership_effect_unconfirmed")
    ack={"stage":"native_membership_acknowledged","bot_actor_id":actor["bot_id"],
         "affected_peer_ids":affected,"effect_acknowledged":True,
         **{k:result[k] for k in ("chat_id","user_id") if k in result}}
    owner.core.journal.progress(req.operation_id,ack)
    result["effect_acknowledged"]=True
    if method=="bot_actor_join_query_webapp":
        return {**result,"web_app_requested":True,"web_app_url_sha256":digest(req.web_app_url),
                "decision_made":False,"client_render_verified":False}
    if method in ("bot_actor_join_request_decide","bot_actor_join_query_answer"):
        result.update(decision=req.decision,decision_acknowledged=True)
        if req.decision=="queue":
            return {**result,"membership_verified":False,"membership_state":"not_observed"}
    # A successful effect must not become a definitive provider rejection
    # because its subsequent read failed. Grant recheck is outside the
    # provider-error handler and remains mandatory.
    try:
        if method=="bot_actor_chat_permissions_set":
            value=await api.call("getChat",chat_id=req.chat_id)
            chat_projection(value,req.chat_id)
            observed=value.get("permissions")
            if isinstance(observed,dict):
                observed=dict(observed)
                observed.setdefault("can_react_to_messages",observed.get("can_send_messages",False))
                observed.setdefault("can_edit_tag",observed.get("can_pin_messages",False))
            expected=effective_permissions(req.permissions,req.independent)
            state=observed_rights(expected,observed)
            result.update(permissions_verification=state,permissions_verified=state=="matched")
            if isinstance(observed,dict):
                result["permissions"]={k:v for k,v in observed.items() if type(v) is bool}
        else:
            member=member_state(await api.call("getChatMember",chat_id=req.chat_id,user_id=user))
            if member["user_id"]!=user:
                raise TelyxError("bot_actor_member_identity_mismatch")
            joined=membership_value(member)
            result.update(membership_state=member["status"],membership_observed=True,
                          is_member=joined,member=member)
            if method in ("bot_actor_join_request_decide","bot_actor_join_query_answer"):
                # Decline acknowledgement is not a proof that no future
                # pending request exists. Only positive current membership.
                result["membership_verified"]=req.decision=="approve" and joined is True
            elif method=="bot_actor_member_admin_set":
                expected=effective_admin(req.rights)
                if any(expected.values()):
                    state=observed_rights(expected,member["rights"],required=ADMIN_REQUIRED) if member["status"]=="administrator" else "provider_fields_differ"
                else:
                    state="matched" if member["status"] in ("member","restricted","left","kicked") else "provider_fields_differ"
                result.update(rights_verification=state,rights_verified=state=="matched")
            elif method=="bot_actor_member_permissions_set":
                expected=effective_permissions(req.permissions,req.independent)
                if member["status"]=="restricted":
                    state=observed_rights(expected,member["rights"],required=PERMISSION_FIELDS)
                elif all(expected.values()) and member["status"]=="member":
                    state="restrictions_lifted"
                    result["restrictions_lifted"]=True
                else:
                    state="not_observed"
                result.update(permissions_verification=state,permissions_verified=state=="matched")
                if req.until_date is not None and not result.get("restrictions_lifted"):
                    result["until_date_verified"]=member.get("until_date")==req.until_date
            elif method=="bot_actor_member_label_set":
                field="tag" if req.kind=="tag" else "custom_title"
                eligible=("member","restricted") if field=="tag" else ("administrator","creator")
                result["label_verified"]=member["status"] in eligible and member.get(field,"")==req.label
            elif method=="bot_actor_member_ban_set":
                status=member["status"]
                result["ban_verified"]=(status=="kicked" if req.banned else
                    status in ("member","restricted","left","administrator","creator") if req.only_if_banned
                    else status in ("left","restricted") and joined is False)
                if req.banned and req.until_date is not None:
                    result["until_date_verified"]=member.get("until_date")==req.until_date
    except TelyxError as exc:
        result.update(readback_error=exc.details["kind"],readback_available=False)
        if "provider_code" in exc.details:
            result["readback_provider_code"]=exc.details["provider_code"]
    else:
        result["readback_available"]=True
    owner.authorize(req,method,*affected)
    if method not in ("bot_actor_join_request_decide","bot_actor_join_query_answer"):
        verified={
            "bot_actor_member_admin_set":result.get("rights_verified"),
            "bot_actor_member_permissions_set":result.get("permissions_verified") or result.get("restrictions_lifted"),
            "bot_actor_chat_permissions_set":result.get("permissions_verified"),
            "bot_actor_member_label_set":result.get("label_verified"),
            "bot_actor_member_ban_set":result.get("ban_verified"),
        }[method]
        if not verified or result.get("until_date_verified") is False:
            # Keep dispatch acknowledgement and safe readback evidence
            # even when current state cannot be confirmed.
            fields=("membership_state","membership_observed","is_member","readback_available",
                    "rights_verified","rights_verification","permissions_verified","permissions_verification",
                    "restrictions_lifted","label_verified","ban_verified","until_date_verified",
                    "readback_error","readback_provider_code","permissions")
            evidence={k:result[k] for k in fields if k in result}
            member=result.get("member",{})
            if member:
                evidence["member"]={k:member[k] for k in ("user_id","status","rights","until_date") if k in member}
            owner.core.journal.progress(req.operation_id,{**ack,"readback":evidence})
            raise TelyxError("bot_actor_membership_readback_unconfirmed")
    return result
