# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native authorization inventory and exact-reference lifecycle operations."""
from hashlib import sha256

from telethon import functions,types

from .bot_api import redact_json
from .config import TelyxError
from .store import encode

_GETTERS={
    "session":(functions.account.GetAuthorizationsRequest,types.account.Authorizations,
               "authorizations",types.Authorization),
    "web":(functions.account.GetWebAuthorizationsRequest,types.account.WebAuthorizations,
           "authorizations",types.WebAuthorization),
    "passkey":(functions.account.GetPasskeysRequest,types.account.Passkeys,
               "passkeys",types.Passkey),
}
_FLAGS=("current","official_app","password_pending","unconfirmed",
        "encrypted_requests_disabled","call_requests_disabled")


def timestamp(value):
    return value.isoformat() if value is not None else None


def authorization_ref(req,actor,kind,identifier):
    # The provider's selector stays in memory. References are scoped to the
    # actual enrolled actor, network and local session alias; the current
    # session may be represented by hash zero for different devices.
    return sha256(encode(["native_authorization_v1",req.network,req.account,actor,
                          kind,identifier]).encode()).hexdigest()


def project(req,actor,kind,row):
    identifier=row.id if kind=="passkey" else row.hash
    if kind=="passkey":
        if not isinstance(identifier,str) or not identifier:
            raise TelyxError("authorization_identity_unconfirmed")
    elif type(identifier) is not int:
        raise TelyxError("authorization_identity_unconfirmed")
    value={"authorization_ref":authorization_ref(req,actor,kind,identifier)}
    if kind=="session":
        value.update({field:bool(getattr(row,field)) for field in _FLAGS})
        value.update({field:getattr(row,field) for field in
                      ("device_model","platform","system_version","api_id","app_name","app_version")})
        value.update(date_created=timestamp(row.date_created),date_active=timestamp(row.date_active))
    elif kind=="web":
        if type(row.bot_id) is not int or row.bot_id<=0:
            raise TelyxError("authorization_identity_unconfirmed")
        value.update(marked_id=row.bot_id,domain=row.domain,browser=row.browser,
                     platform=row.platform,date_created=timestamp(row.date_created),
                     date_active=timestamp(row.date_active))
    else:
        value.update(name=row.name,date_created=timestamp(row.date),
                     last_usage_date=timestamp(row.last_usage_date),software_emoji_id=row.software_emoji_id)
    # Deliberately project fields instead of serializing the native object.
    # IP/region, raw hashes, passkey IDs and credential material are not returned.
    return redact_json(value)


async def snapshot(client,actor,req,kind,check):
    getter,response_type,field,row_type=_GETTERS[kind]
    response=await client(getter())
    check()
    if not isinstance(response,response_type):
        raise TelyxError("authorization_snapshot_unavailable")
    rows={}
    for row in getattr(response,field):
        if not isinstance(row,row_type):
            raise TelyxError("authorization_snapshot_incomplete")
        value=project(req,actor,kind,row)
        ref=value["authorization_ref"]
        if ref in rows:
            raise TelyxError("authorization_identity_unconfirmed")
        rows[ref]=(row,value)
    if kind=="session":
        if sum(row[1]["current"] for row in rows.values())!=1:
            raise TelyxError("authorization_current_session_unconfirmed")
    return rows,response


async def read_authorizations(client,actor,req,check):
    rows,native=await snapshot(client,actor,req,req.kind,check)
    result={"kind":req.kind,"authorizations":[value for _,value in rows.values()],
            "complete":True,"basis":"native_authorizations"}
    if req.kind=="session":
        result["authorization_ttl_days"]=native.authorization_ttl_days
    return result


async def read_security(client,check):
    response=await client(functions.account.GetPasswordRequest())
    check()
    if not isinstance(response,types.account.Password):
        raise TelyxError("account_security_snapshot_unavailable")
    return {"has_password":bool(response.has_password),
            "has_recovery":bool(response.has_recovery),
            "has_secure_values":bool(response.has_secure_values),
            "recovery_email_confirmation_pending":bool(response.email_unconfirmed_pattern),
            "login_email_configured":bool(response.login_email_pattern),
            "pending_reset_date":timestamp(response.pending_reset_date),
            "basis":"native_password_configuration"}


async def change_authorization(client,actor,req,method,check,authorize,progress):
    kind="session" if method=="account_authorization_set" else req.kind
    rows,_=await snapshot(client,actor,req,kind,check)
    selected=rows.get(req.authorization_ref)
    if selected is None:
        # An absent reference is not proof that it ever belonged to this
        # account. Original operation recovery is through the durable journal.
        raise TelyxError("authorization_reference_not_found")
    native,before=selected
    affected=[native.bot_id] if kind=="web" else []
    for mid in affected:
        authorize(mid)
    authorize(None)
    check()
    result={"kind":kind,"authorization_ref":req.authorization_ref,
            "affected_peer_ids":affected,"basis":"native_authorizations"}
    if method=="account_authorization_set":
        patch=req.model_dump(exclude={"network","account","operation_id","authorization_ref"},exclude_none=True)
        expected={field:before[field] for field in ("unconfirmed","encrypted_requests_disabled","call_requests_disabled")}
        if patch.get("confirmed"):
            expected["unconfirmed"]=False
        for field in ("encrypted_requests_disabled","call_requests_disabled"):
            if field in patch:
                expected[field]=patch[field]
        def matches(value):
            return all(value[field]==setting for field,setting in expected.items())
        if matches(before):
            return {**result,"authorization":before,"transition":"already_in_requested_state"}
        request=functions.account.ChangeAuthorizationSettingsRequest(native.hash,**patch)
    else:
        if kind=="session" and before["current"]:
            # Current-session logout removes the very connection needed for
            # readback and must reconcile the local enrolled-session lifecycle.
            raise TelyxError("current_session_logout_requires_lifecycle")
        request=(functions.account.ResetAuthorizationRequest(native.hash) if kind=="session" else
                 functions.account.ResetWebAuthorizationRequest(native.hash) if kind=="web" else
                 functions.account.DeletePasskeyRequest(native.id))
    progress({**result,"stage":"authorization_effect_intent"})
    ack=await client(request)
    try:
        check()
        if ack is not True:
            raise TelyxError("authorization_acknowledgement_unconfirmed")
        after,_=await snapshot(client,actor,req,kind,check)
        actual=after.get(req.authorization_ref)
        for mid in affected:
            authorize(mid)
        authorize(None)
        if method=="account_authorization_set":
            if actual is None or not matches(actual[1]) or actual[1]["current"]!=before["current"]:
                raise TelyxError("authorization_effect_unconfirmed")
            value={"authorization":actual[1]}
        else:
            if actual is not None:
                raise TelyxError("authorization_effect_unconfirmed")
            value={"revoked":True}
        progress({**result,"stage":"authorization_effect_verified"})
        return {**result,**value,"transition":"requested_state_verified"}
    except Exception as exc:
        raise TelyxError("authorization_readback_unconfirmed",error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
