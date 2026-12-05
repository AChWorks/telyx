# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native authorization inventory and exact-reference lifecycle operations."""
import asyncio
from hashlib import sha256

from telethon import functions,types

from .bot_api import redact_json
from .config import TelyxError
from .diagnostic import exception_details, failure_log
from .native_account import verify_self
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


def authorization_ref(req,actor,kind,identifier,*,current_key=None):
    # Other native selectors are stable for the verified actor. The current
    # session may instead have hash zero for multiple distinct devices.
    parts=["native_authorization_v1",req.network,req.account,actor,kind,identifier]
    if current_key is not None:
        parts=["native_current_authorization_v2",*parts[1:],current_key]
    return sha256(encode(parts).encode()).hexdigest()


def project(req,actor,kind,row,*,current_key=None):
    identifier=row.id if kind=="passkey" else row.hash
    if kind=="passkey":
        if not isinstance(identifier,str) or not identifier:
            raise TelyxError("authorization_identity_unconfirmed")
    elif type(identifier) is not int:
        raise TelyxError("authorization_identity_unconfirmed")
    if kind=="session" and row.current:
        if current_key is None:
            raise TelyxError("authorization_current_session_unconfirmed")
    else:
        current_key=None
    value={"authorization_ref":authorization_ref(req,actor,kind,identifier,current_key=current_key)}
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


async def snapshot(client,actor,req,kind,check,*,current_key=None):
    getter,response_type,field,row_type=_GETTERS[kind]
    # A native call may reconnect or migrate a DC. Bind current-session
    # selectors to the authorization that actually owned the whole read.
    key=current_key() if kind=="session" and current_key is not None else None
    response=await client(getter())
    check()
    if kind=="session" and current_key is not None and current_key()!=key:
        raise TelyxError("authorization_reference_changed")
    if not isinstance(response,response_type):
        raise TelyxError("authorization_snapshot_unavailable")
    rows={}
    selectors=set()
    for row in getattr(response,field):
        if not isinstance(row,row_type):
            raise TelyxError("authorization_snapshot_incomplete")
        value=project(req,actor,kind,row,current_key=key)
        ref=value["authorization_ref"]
        selector=row.id if kind=="passkey" else row.hash
        if ref in rows or selector in selectors:
            raise TelyxError("authorization_identity_unconfirmed")
        selectors.add(selector)
        rows[ref]=(row,value)
    if kind=="session":
        if sum(row[1]["current"] for row in rows.values())!=1:
            raise TelyxError("authorization_current_session_unconfirmed")
    return rows,response


async def read_authorizations(client,actor,req,check,*,current_key=None):
    rows,native=await snapshot(client,actor,req,req.kind,check,current_key=current_key)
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


async def change_authorization(client,actor,req,method,check,authorize,progress,*,current_key=None):
    kind="session" if method=="account_authorization_set" else req.kind
    rows,_=await snapshot(client,actor,req,kind,check,current_key=current_key)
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
    # Never apply a reference to the current device after its authorization
    # key changed, even when the native selector remains zero.
    if kind=="session" and before["current"]:
        if authorization_ref(req,actor,kind,native.hash,current_key=current_key())!=req.authorization_ref:
            raise TelyxError("authorization_reference_changed")
    ack=await client(request)
    try:
        check()
        if ack is not True:
            raise TelyxError("authorization_acknowledgement_unconfirmed")
        after,_=await snapshot(client,actor,req,kind,check,current_key=current_key)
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

def is_logout_acknowledgement(result,ref):
    return (isinstance(ref,str) and isinstance(result,dict)
            and result.get("authorization_ref")==ref
            and result.get("remote_logout_acknowledged") is True
            and result.get("basis")=="native_logout_acknowledgement")


def logout_acknowledgement_result(ref):
    # Native acknowledgement and local cleanup are distinct evidence. False
    # local flags mean unconfirmed, not proof that cleanup did not occur.
    return {"authorization_ref":ref,"remote_logout_acknowledged":True,
            "session_file_retained":True,"registry_retained":True,
            "local_disconnect_confirmed":False,"identity_invalidated":False,
            "basis":"native_logout_acknowledgement"}


async def prepare_current_logout(client,actor,req,check,guard,progress,*,
                                 current_key,invalidate,retire):
    """Select the exact current authorization and submit a single effect.

    The adapter owns native retirement and its physical file. Do not use
    Telethon.log_out(), which deletes the session file, or serialize a
    returned future-auth token.
    """
    verify_self(await client.get_me(),actor)
    check()
    guard()
    rows,_=await snapshot(client,actor,req,"session",check,current_key=current_key)
    selected=rows.get(req.authorization_ref)
    if selected is None:
        raise TelyxError("authorization_reference_not_found")
    if not selected[1]["current"]:
        raise TelyxError("current_session_required")
    expected_key=current_key()
    if authorization_ref(req,actor,"session",selected[0].hash,current_key=expected_key)!=req.authorization_ref:
        raise TelyxError("authorization_reference_changed")
    guard()
    intent={"action":"operator_session_logout","authorization_ref":req.authorization_ref}

    async def invoke():
        check()
        guard()
        if current_key()!=expected_key:
            raise TelyxError("authorization_reference_changed")
        try:
            progress({"stage":"native_logout_intent","authorization_ref":req.authorization_ref})
        except Exception as exc:
            raise TelyxError("logout_intent_unconfirmed",logout_submitted=False,
                             **exception_details(exc)) from None
        try:
            ack=await client(functions.auth.LogOutRequest())
            if not isinstance(ack,types.auth.LoggedOut):
                raise TelyxError("logout_acknowledgement_unconfirmed")
        except BaseException as primary:
            # Transport failure can follow an accepted effect. Retire this
            # client so later requests verify authorization; never retry RPC.
            try:
                await retire()
            except (Exception,asyncio.CancelledError) as cleanup:
                detail=(cleanup.details if isinstance(cleanup,TelyxError)
                        else {"kind":"session_close_failed",**exception_details(cleanup)})
                if isinstance(primary,TelyxError):
                    primary.details["cleanup_error"]=detail
                elif isinstance(primary,Exception):
                    failure_log("session_close_failed",detail,correlation=req.operation_id)
            raise

        # A typed native acknowledgement is positive remote evidence. Local
        # journal/retirement errors cannot undo it. Persist the milestone
        # before disconnect; original-operation recovery can use it after
        # interruption without another provider request.
        result=logout_acknowledgement_result(req.authorization_ref)
        try:
            progress({"stage":"native_logout_acknowledged","authorization_ref":req.authorization_ref})
        except Exception as exc:
            result["local_evidence_error"]={"kind":"journal_write_failed",**exception_details(exc)}
        try:
            invalidate()
            result["identity_invalidated"]=True
        except Exception as exc:
            result["identity_error"]={"kind":"identity_invalidation_failed",**exception_details(exc)}
        try:
            await retire()
            result["local_disconnect_confirmed"]=True
        except Exception as exc:
            result["cleanup_error"]=(exc.details if isinstance(exc,TelyxError)
                else {"kind":"session_close_failed",**exception_details(exc)})
        return result
    return invoke,intent
