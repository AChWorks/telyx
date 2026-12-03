# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Explicit journal-first polling through the ordinary private Core API."""
import asyncio
import time

from .config import TelyxError
from .local_api import request
from .models import BotActorUpdates


async def consume_updates(state,options,*,follow=False,acknowledge=False,emit,call=request):
    req=BotActorUpdates.model_validate(options)
    scope=req.model_dump(include={"network","account","target"})
    payload=req.model_dump(exclude_none=True)
    pages=events=acknowledged=0
    actor=None
    while True:
        started=time.monotonic()
        captured=await call(state,"bot_actor_updates_capture",payload)
        emit({"phase":"capture",**captured})
        if captured.get("ok") is not True:
            return {"ok":False,"error":captured["error"],"pages":pages,
                    "observations":events,"acknowledged":acknowledged}
        page=captured.get("result")
        if not isinstance(page,dict) or page.get("basis")!="durable_native_update_projection":
            raise TelyxError("bot_actor_poll_capture_unconfirmed")
        rows,keys=page.get("updates"),page.get("update_keys")
        bot_id=page.get("bot_id")
        if (not isinstance(rows,list) or not isinstance(keys,list) or type(bot_id) is not int
                or any(not isinstance(r,dict) for r in rows)
                or [r.get("update_key") for r in rows]!=keys
                or any(type(r.get("event_seq")) is not int for r in rows)):
            raise TelyxError("bot_actor_poll_capture_unconfirmed")
        if actor is None:
            actor=bot_id
        elif actor!=bot_id:
            raise TelyxError("bot_actor_identity_changed")
        pages+=1
        events+=len(rows)
        if page.get("peer_selection_partial"):
            # Never acknowledge past an unauthorized or unverified update.
            return {"ok":False,"error":{"kind":"bot_actor_queue_peer_selection_partial"},
                    "pages":pages,"observations":events,"acknowledged":acknowledged}
        if keys:
            if not acknowledge:
                # Capture-only may wait for an event but cannot advance the
                # native queue. Return the durable page without busy-looping.
                break
            if page.get("ack_recovery_required"):
                return {"ok":False,"error":{"kind":"bot_actor_queue_ack_recovery_required"},
                        "pages":pages,"observations":events,"acknowledged":acknowledged}
            operation=page.get("ack_operation_id")
            if not isinstance(operation,str) or not operation:
                raise TelyxError("bot_actor_poll_ack_plan_unconfirmed")
            emit({"phase":"ack_intent","operation_id":operation,"update_keys":keys,
                  "bot_id":bot_id})
            result=await call(state,"bot_actor_updates_ack",{**scope,
                    "operation_id":operation,"update_keys":keys,
                    "timeout_seconds":req.timeout_seconds})
            emit({"phase":"ack",**result})
            if not result.get("ok"):
                return {"ok":False,"error":result.get("error",{"kind":"bot_actor_queue_ack_unconfirmed"}),
                        "operation_id":operation,"outcome":result.get("outcome"),
                        "pages":pages,"observations":events,"acknowledged":acknowledged}
            evidence=result.get("result") or {}
            if (evidence.get("bot_id")!=bot_id or evidence.get("update_keys")!=keys or
                    evidence.get("acknowledged") is not True or evidence.get("acknowledged_count")!=len(keys)):
                raise TelyxError("bot_actor_poll_ack_unconfirmed")
            acknowledged+=len(keys)
        if not follow:
            break
        if not keys:
            # Native long polling usually supplies the idle wait. If the
            # provider returns immediately, avoid a tight request loop.
            delay=1.0-(time.monotonic()-started)
            if delay>0:
                await asyncio.sleep(delay)
    return {"ok":True,"pages":pages,"observations":events,"acknowledged":acknowledged,
            "basis":"durable_projection_then_explicit_native_ack" if acknowledge else "durable_capture_only"}
