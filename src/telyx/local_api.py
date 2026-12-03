# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Private Unix-socket HTTP API. No TCP listener or public exposure."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import threading
import socket
import stat
from pathlib import Path

import httpx2 as httpx
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from .config import TelyxError, state_directory
from .core import Core
from .diagnostic import exception_details
from .models import DURABLE_OPERATIONS, CORE_METHODS

API_SOCKET = "api.sock"
MCP_SOCKET = "mcp.sock"


class PrivateSocket:
    """Bind a socket within an operator-owned private directory."""
    def __init__(self, path: Path):
        self.path = path
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.identity = None
        try:
            if path.exists() or path.is_symlink():
                info = path.lstat()
                if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                    raise TelyxError("socket_path_conflict")
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(1)
                    try:
                        probe.connect(str(path))
                    except ConnectionRefusedError:
                        current = path.lstat()
                        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                            raise TelyxError("socket_identity_changed") from None
                        path.unlink()
                    except OSError:
                        raise TelyxError("socket_state_unknown") from None
                    else:
                        raise TelyxError("socket_already_active")
            old_umask = os.umask(0o077)
            try:
                self.sock.bind(str(path))
            finally:
                os.umask(old_umask)
            info = path.lstat()
            self.identity = (info.st_dev, info.st_ino)
            path.chmod(0o600)
            self.sock.listen()
            self.sock.setblocking(False)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.sock.close()
        if self.identity is not None:
            try:
                info = self.path.lstat()
                if (info.st_dev, info.st_ino) == self.identity and stat.S_ISSOCK(info.st_mode):
                    self.path.unlink()
            except FileNotFoundError:
                pass


def api_app(core):
    async def status(request):
        return JSONResponse(await core.dispatch("status", {}))

    async def invoke(request):
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError()
        except (ValueError, UnicodeError):
            return JSONResponse({"ok": False, "error": {"kind": "invalid_request"}}, status_code=400)
        return JSONResponse(await core.dispatch(request.path_params["method"], payload))

    return Starlette(routes=[
        Route("/v1/status", status, methods=["GET"]),
        Route("/v1/{method}", invoke, methods=["POST"]),
    ])


async def run_private_http(app, path, *, lifespan="auto", on_shutdown=None):
    class Server(uvicorn.Server):
        async def shutdown(self, sockets=None):
            # Release read-only observation waits before Uvicorn drains
            # requests; never cancel already dispatched durable mutations.
            if on_shutdown is not None:
                on_shutdown()
            await super().shutdown(sockets)

    server = Server(uvicorn.Config(app, lifespan=lifespan,
                                   log_level="warning", access_log=False))
    # Uvicorn restores and re-raises a captured termination signal after its
    # own shutdown. A default SIGTERM would kill the process before our
    # outer socket/core/session cleanup. Give that signal a graceful owner.
    previous = None
    listener = None
    if threading.current_thread() is threading.main_thread():
        def terminate(_signal, _frame):
            server.should_exit = True
        previous = signal.signal(signal.SIGTERM, terminate)
    try:
        listener = PrivateSocket(path)
        await server.serve(sockets=[listener.sock])
        if not server.started:
            raise TelyxError("http_service_not_started")
    finally:
        if listener is not None:
            listener.close()
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


async def serve(state):
    core = Core(state)
    try:
        await run_private_http(api_app(core), core.state / API_SOCKET, lifespan="off",
                               on_shutdown=core.begin_shutdown)
    finally:
        await core.close()


class ResponseMismatch(ValueError):
    """The private transport did not return evidence for the requested call."""


def verify_response(method, payload, status, value):
    if not isinstance(value, dict) or type(value.get("ok")) is not bool:
        raise ResponseMismatch("invalid_envelope")
    # The private server uses HTTP 400 only for an undecodable request. All
    # dispatched application results, including rejections, use HTTP 200.
    error = value.get("error")
    if (status == 400 and value["ok"] is False and isinstance(error, dict)
            and error.get("kind") == "invalid_request"
            and not any(key in value for key in ("outcome", "status", "operation_id", "run_id"))):
        return
    if not 200 <= status < 300:
        raise ResponseMismatch("unexpected_http_status")
    if ("error" in value and (not isinstance(error, dict) or not isinstance(error.get("kind"), str))
            or not value["ok"] and not any(key in value for key in ("error", "outcome", "status"))):
        raise ResponseMismatch("invalid_envelope")
    if method in DURABLE_OPERATIONS or method == "operation":
        recorded = value["ok"] or "outcome" in value or "operation_id" in value
        if recorded:
            if value.get("operation_id") != payload.get("operation_id") or not isinstance(value.get("operation_id"), str):
                raise ResponseMismatch("operation_id_mismatch")
            if value["ok"] != (value.get("outcome") == "confirmed"):
                raise ResponseMismatch("operation_outcome_mismatch")
    if method == "target_reconcile" and (value["ok"] or "operation_id" in value):
        if value.get("operation_id") != payload.get("operation_id") or not isinstance(value.get("operation_id"), str):
            raise ResponseMismatch("operation_id_mismatch")
    if method in ("scenario_run", "scenario_status"):
        recorded = value["ok"] or "status" in value or "run_id" in value
        if recorded:
            # The scenario result is projected through the existing public
            # token redactor. Compare the corresponding public run ID.
            from .bot_api import redact
            expected = payload.get("run_id")
            if not isinstance(expected, str) or value.get("run_id") not in (expected, redact(expected)):
                raise ResponseMismatch("run_id_mismatch")
            if (value["ok"] or "status" in value) and value["ok"] != (value.get("status") == "passed"):
                raise ResponseMismatch("scenario_status_mismatch")


async def request(state, method, payload=None):
    payload = payload if payload is not None else {}
    fields = payload if isinstance(payload, dict) else {}
    # No retries across transport uncertainty. Mutations must retain their operation ID.
    unknown = method in DURABLE_OPERATIONS
    phase = "request"
    status = None
    try:
        async with httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(state / API_SOCKET), retries=0),
            base_url="http://localhost", timeout=httpx.Timeout(None, connect=5.0),
            trust_env=False,
        ) as client:
            response = (await client.get("/v1/status") if method == "status"
                        else await client.post("/v1/" + method, json=payload))
            status = response.status_code
            phase = "response_decode"
            value = response.json()
            phase = "response_verify"
            verify_response(method, fields, status, value)
            return value
    except (httpx.HTTPError, ValueError, OSError) as exc:
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
            phase = "connect"
        error = {"kind": "core_transport_unavailable", "stage": "local_transport",
                 "transport_phase": phase, **exception_details(exc)}
        if status is not None:
            error["http_status"] = status
        if isinstance(exc, ResponseMismatch):
            # Only our own static protocol reason; never echo response data.
            error["response_problem"] = exc.args[0]
        value = {"ok": False, "error": error}
        if unknown:
            value.update(outcome="outcome_unknown", operation_id=fields.get("operation_id"))
        if not unknown and method in CORE_METHODS and CORE_METHODS[method].effect == "local_write":
            value.update(outcome="local_effect_unknown")
            if method == "target_reconcile":
                value["operation_id"] = fields.get("operation_id")
        if method == "scenario_run":
            value.update(status="outcome_unknown", run_id=fields.get("run_id"))
        return value
