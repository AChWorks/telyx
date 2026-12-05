# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Narrow authenticated webhook ingress on the shared Core's private socket.

No public listener, endpoint provisioning, setWebhook, or external forwarding.
An operator can route only this ingress socket through their approved HTTPS
deployment. Neither the owner nor delegated management API is exposed.
"""
import hmac
import json

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from .authority import caller
from .config import TelyxError
from .diagnostic import failure_log, exception_details
from .models import BotActorRead


def authenticate(core,req,header):
    try:
        if not core.accepting:
            return False
        core.select(req)
        if core.lifecycle.target(req).kind!="bot" or not isinstance(header,str):
            return False
        secret=core.lifecycle.configured_webhook_secret(req)
        return hmac.compare_digest(secret.encode("utf-8"),header.encode("utf-8"))
    except (TelyxError,OSError,UnicodeError):
        return False


async def receive(core,req,header,update):
    if not core.accepting:
        raise TelyxError("core_stopping")
    session,scope=core.select(req)
    core.hold_scope(scope)
    context=caller.set("operator")
    try:
        if not authenticate(core,req,header):
            raise TelyxError("webhook_authentication_failed")
        await session.connect()
        account_lock,bot_lock=core.lifecycle.locks(req,session)
        async with account_lock,bot_lock:
            if not authenticate(core,req,header):
                raise TelyxError("webhook_authentication_failed")
            token,api,bot=await core.lifecycle.existing(req,session)
            # The auth header is never copied into any result, journal or log.
            # Recheck identity/secret after native awaits before committing.
            if not authenticate(core,req,header):
                raise TelyxError("webhook_authentication_failed")
            result=await core.bot_actor.capture_page("bot_actor_updates_capture",
                        req,api,bot,token,scope,[update],transport="authenticated_webhook")
            if len(result["updates"])!=1 or result["peer_selection_partial"]:
                raise TelyxError("webhook_capture_unconfirmed")
            if not authenticate(core,req,header):
                # Durable event can remain; provider retry deduplicates it.
                raise TelyxError("webhook_authentication_failed")
            return result["updates"][0]["event_seq"]
    finally:
        caller.reset(context)
        core.release_scope(scope)


def webhook_app(core):
    async def ingest(request):
        if not core.accepting:
            return JSONResponse({"ok":False},status_code=503)
        try:
            req=BotActorRead.model_validate(request.path_params)
        except ValidationError:
            return JSONResponse({"ok":False},status_code=401)
        headers=request.headers.getlist("x-telegram-bot-api-secret-token")
        if len(headers)!=1 or not authenticate(core,req,headers[0]):
            return JSONResponse({"ok":False},status_code=401)
        try:
            update=await request.json()
            if not isinstance(update,dict):
                raise ValueError()
            json.dumps(update,allow_nan=False)
        except (ValueError,UnicodeError,TypeError):
            return JSONResponse({"ok":False},status_code=400)
        try:
            await receive(core,req,headers[0],update)
            # Return no projected message/private evidence on the ingress
            # transport. Journal commit is complete before acknowledging.
            return JSONResponse({"ok":True})
        except TelyxError as exc:
            if exc.details["kind"]=="webhook_authentication_failed":
                return JSONResponse({"ok":False},status_code=401)
            failure_log("webhook_capture_failed",exc.details,method="webhook_receive")
            return JSONResponse({"ok":False},status_code=503)
        except Exception as exc:
            failure_log("webhook_capture_failed",{"kind":"webhook_capture_failed",
                        **exception_details(exc)},method="webhook_receive")
            return JSONResponse({"ok":False},status_code=503)

    return Starlette(routes=[Route("/v1/webhook/{network}/{account}/{target}",ingest,methods=["POST"])])
