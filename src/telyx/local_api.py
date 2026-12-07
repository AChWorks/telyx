# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Private Unix-socket HTTP API. No TCP listener or public exposure."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
import json
import os
import signal
import threading
import socket
import stat
from pathlib import Path

import httpx2 as httpx

from .config import TelyxError, state_directory, load_config
from .diagnostic import exception_details

API_SOCKET = "api.sock"
OPERATOR_SOCKET = "operator.sock"
MCP_SOCKET = "mcp.sock"
WEBHOOK_SOCKET = "webhook.sock"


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


def api_app(core, *, operator=False):
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    role = "operator" if operator else "delegated"

    async def status(request):
        return JSONResponse(await core.dispatch("status", {}, trusted_caller=role))

    async def invoke(request):
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError()
        except (ValueError, UnicodeError):
            return JSONResponse({"ok": False, "error": {"kind": "invalid_request"}}, status_code=400)
        return JSONResponse(await core.dispatch(request.path_params["method"], payload, trusted_caller=role))

    return Starlette(routes=[
        Route("/v1/status", status, methods=["GET"]),
        Route("/v1/{method}", invoke, methods=["POST"]),
    ])


async def run_private_http(app, path, *, lifespan="auto", on_shutdown=None, additional=()):
    import uvicorn

    class Server(uvicorn.Server):
        @contextmanager
        def capture_signals(self):
            # One process owns the shutdown of every private listener.
            yield

        async def shutdown(self, sockets=None):
            if on_shutdown is not None:
                on_shutdown()
            await super().shutdown(sockets)

    endpoints = ((app, path, lifespan), *additional)
    servers = [Server(uvicorn.Config(endpoint, lifespan=life,
                                     log_level="warning", access_log=False))
               for endpoint, _, life in endpoints]
    listeners, tasks, previous = [], [], {}

    def terminate(_signal=None, _frame=None):
        for server in servers:
            server.should_exit = True

    try:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT):
                previous[sig] = signal.signal(sig, terminate)
        for _, socket_path, _ in endpoints:
            listeners.append(PrivateSocket(socket_path))
        tasks = [asyncio.create_task(server.serve(sockets=[listener.sock]))
                 for server, listener in zip(servers, listeners)]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        terminate()
        await asyncio.gather(*tasks)
        if not all(server.started for server in servers):
            raise TelyxError("http_service_not_started")
    finally:
        terminate()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for listener in listeners:
            listener.close()
        for sig, handler in previous.items():
            signal.signal(sig, handler)


async def serve(state):
    from .core import Core
    from .webhook_ingress import webhook_app
    core = Core(state)
    try:
        await run_private_http(api_app(core), core.state / API_SOCKET, lifespan="off",
                               on_shutdown=core.begin_shutdown,
                               additional=((api_app(core, operator=True),
                                            core.state / OPERATOR_SOCKET, "off"),
                                           (webhook_app(core),core.state / WEBHOOK_SOCKET,"off")))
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
        # The scenario request-decoding rejection has no execution evidence.
        if method in ("scenario_run", "scenario_status", "scenario_matrix_run") and value.keys() != {"ok", "error"}:
            raise ResponseMismatch("invalid_envelope")
        return
    if not 200 <= status < 300:
        raise ResponseMismatch("unexpected_http_status")
    if ("error" in value and (not isinstance(error, dict) or not isinstance(error.get("kind"), str))
            or not value["ok"] and not any(key in value for key in ("error", "outcome", "status"))):
        raise ResponseMismatch("invalid_envelope")
    # Status has no operation or scenario identity; the common envelope
    # checks above are sufficient, without constructing the whole registry.
    if method == "status":
        return
    from .models import DURABLE_OPERATIONS, PRIVATE_DURABLE_OPERATIONS
    if method=="operator_account_add" and value["ok"]:
        result=value.get("result")
        if (not isinstance(result,dict) or result.get("network")!=payload.get("network")
                or result.get("account")!=payload.get("account")
                or type(result.get("changed")) is not bool
                or result.get("native_identity_verified") is not False
                or result.get("basis")!="local_registry"):
            raise ResponseMismatch("account_registration_mismatch")
    if method == "operator_application_remove" and value["ok"]:
        result=value.get("result")
        if (not isinstance(result,dict) or result.get("application")!=payload.get("application")
                or type(result.get("changed")) is not bool or result.get("basis")!="local_registry"):
            raise ResponseMismatch("application_removal_mismatch")
    if method in ("operator_account_remove","operator_applications_reassign","operator_account_replace_session") and value["ok"]:
        result=value.get("result")
        if (not isinstance(result,dict) or type(result.get("changed")) is not bool
                or result.get("basis")!="local_registry"):
            raise ResponseMismatch("account_lifecycle_mismatch")
        if method=="operator_account_remove":
            if (result.get("account")!=payload.get("account")
                    or result.get("network")!=payload.get("network")
                    or result.get("remote_logout") is not False):
                raise ResponseMismatch("account_lifecycle_mismatch")
        elif method=="operator_account_replace_session":
            if (result.get("account")!=payload.get("account")
                    or result.get("network")!=payload.get("network")
                    or result.get("native_identity_verified") is not result["changed"]):
                raise ResponseMismatch("account_lifecycle_mismatch")
        else:
            selected=[{key:item.get(key) for key in ("network","account")}
                      for item in payload.get("assignments",[]) if isinstance(item,dict)]
            if result.get("accounts")!=selected or result.get("native_identity_verified") is not False:
                raise ResponseMismatch("account_lifecycle_mismatch")
    if method in DURABLE_OPERATIONS | PRIVATE_DURABLE_OPERATIONS or method in ("operation", "account_operation"):
        recorded = value["ok"] or "outcome" in value or "operation_id" in value
        if recorded:
            if value.get("operation_id") != payload.get("operation_id") or not isinstance(value.get("operation_id"), str):
                raise ResponseMismatch("operation_id_mismatch")
            if value["ok"] != (value.get("outcome") == "confirmed"):
                raise ResponseMismatch("operation_outcome_mismatch")
    if method=="operator_session_logout" and value["ok"]:
        result=value.get("result")
        if (not isinstance(result,dict)
                or result.get("authorization_ref")!=payload.get("authorization_ref")
                or result.get("remote_logout_acknowledged") is not True
                or result.get("session_file_retained") is not True
                or result.get("registry_retained") is not True
                or type(result.get("local_disconnect_confirmed")) is not bool
                or type(result.get("identity_invalidated")) is not bool
                or result.get("basis")!="native_logout_acknowledgement"):
            raise ResponseMismatch("session_logout_mismatch")
    if method in ("operator_contacts_export_read", "operator_contacts_export_delete") and value["ok"]:
        result = value.get("result")
        if not isinstance(result, dict) or result.get("artifact") != payload.get("artifact"):
            raise ResponseMismatch("phonebook_artifact_identity_mismatch")
        if method == "operator_contacts_export_read":
            from .native_phonebook import FORMAT
            if result.get("format") != FORMAT or not isinstance(result.get("contacts"), list):
                raise ResponseMismatch("phonebook_artifact_format_mismatch")
        elif type(result.get("removed")) is not bool:
            raise ResponseMismatch("phonebook_artifact_removal_mismatch")
    if method == "target_reconcile" and (value["ok"] or "operation_id" in value):
        if value.get("operation_id") != payload.get("operation_id") or not isinstance(value.get("operation_id"), str):
            raise ResponseMismatch("operation_id_mismatch")
    if method=="scenario_matrix_run":
        # Matrix execution evidence is carried by result.cases, not by a
        # top-level scenario or operation status/identity. A rejection before
        # execution has only the common error envelope.
        if not value["ok"] and value.keys() == {"ok", "error"}:
            return
        if value.keys() - {"ok", "result", "error"}:
            raise ResponseMismatch("scenario_matrix_envelope_mismatch")
        from .bot_api import redact
        cases=payload.get("cases")
        rows=(value.get("result") or {}).get("cases") if isinstance(value.get("result"),dict) else None
        if not isinstance(cases,list) or not cases or not isinstance(rows,list) or len(cases)!=len(rows):
            raise ResponseMismatch("scenario_matrix_cases_mismatch")
        for case,row in zip(cases,rows):
            expected=case.get("run_id") if isinstance(case,dict) else None
            if (not isinstance(expected,str) or not isinstance(row,dict)
                    or row.get("run_id") not in (expected,redact(expected))
                    or not isinstance(row.get("response"),dict)
                    or row.get("status")!=row["response"].get("status","rejected")
                    or ("status" not in row["response"] and "error" not in row["response"])):
                raise ResponseMismatch("scenario_matrix_case_mismatch")
            # A correlated outer row does not establish the identity or
            # outcome of its nested application response.
            verify_response("scenario_run", {"run_id": expected, "result_view": payload.get("result_view")},
                            status, row["response"])
        if value["ok"]!=all(row["status"]=="passed" and row["response"].get("ok") is True for row in rows):
            raise ResponseMismatch("scenario_matrix_outcome_mismatch")
    if method=="scenario_cancel" and value["ok"]:
        from .bot_api import redact
        result=value.get("result")
        expected=payload.get("run_id")
        if (not isinstance(expected,str) or not isinstance(result,dict)
                or result.get("run_id") not in (expected,redact(expected))
                or type(result.get("cancel_requested")) is not bool):
            raise ResponseMismatch("scenario_cancel_mismatch")
    if method in ("scenario_run", "scenario_status"):
        # A scenario envelope cannot also be a durable operation envelope.
        # Operation outcomes inside a correlated step response are distinct.
        if "outcome" in value or "operation_id" in value:
            raise ResponseMismatch("scenario_outcome_mismatch")
        rejection = (not value["ok"] and "error" in value
                     and value.keys() <= {"ok", "error", "run_id"})
        if rejection and "run_id" not in value:
            return
        # Any other envelope carries (or purports to carry) run evidence.
        # Require the exact run identity and compatible scenario state even
        # for unsuccessful responses. An error field alone is not sufficient.
        from .bot_api import redact
        expected = payload.get("run_id")
        if not isinstance(expected, str) or value.get("run_id") not in (expected, redact(expected)):
            raise ResponseMismatch("run_id_mismatch")
        if not rejection:
            from typing import get_args
            from .scenario import ScenarioState
            run_status = value.get("status")
            if (run_status not in (*get_args(ScenarioState), "outcome_unknown")
                    or value["ok"] != (run_status == "passed")):
                raise ResponseMismatch("scenario_status_mismatch")
            if ("result" in value or "case_run_ids" in value
                    or ("steps" in value and not isinstance(value["steps"], list))):
                raise ResponseMismatch("scenario_envelope_mismatch")
            from .scenario_results import verify_scenario_view
            try:
                verify_scenario_view(payload, value)
            except ValueError as exc:
                raise ResponseMismatch(exc.args[0]) from None


def _http_client(state, socket_name, *, reuse=False):
    transport_options = {"uds": str(state / socket_name), "retries": 0}
    if reuse:
        # Independent calls previously had no shared active-connection limit.
        # Retain HTTPX's normal idle-cache size, not a request/concurrency quota.
        transport_options["limits"] = httpx.Limits(
            max_connections=None, max_keepalive_connections=20)
    return httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(**transport_options),
        base_url="http://localhost", timeout=httpx.Timeout(None, connect=5.0),
        trust_env=False,
    )


async def request(state, method, payload=None, *, operator=False):
    socket_name = OPERATOR_SOCKET if operator else API_SOCKET
    if operator and not (state / OPERATOR_SOCKET).exists():
        # Old, unconfigured installations can still serve the local operator.
        # Never downgrade to the delegated surface after an opt-in grant.
        try:
            config = load_config(state / "config.json")
            if all(account.ai_access is None for account in config.accounts.values()):
                socket_name = API_SOCKET
        except TelyxError:
            pass

    @asynccontextmanager
    async def connection():
        async with _http_client(state, socket_name) as client:
            yield client

    return await _request(method, payload, connection())


@asynccontextmanager
async def delegated_requests(state):
    """Reuse only the delegated Core transport for a single adapter lifetime."""
    client = None

    @asynccontextmanager
    async def connection():
        nonlocal client
        if client is None:
            # Construction stays inside the common request error path. There
            # is no await before assignment, so concurrent calls share one pool.
            client = _http_client(state, API_SOCKET, reuse=True)
        yield client

    async def call(method, payload=None):
        return await _request(method, payload, connection())

    try:
        yield call
    finally:
        if client is not None:
            await client.aclose()


async def _request(method, payload, connection):
    payload = payload if payload is not None else {}
    fields = payload if isinstance(payload, dict) else {}
    # No retries across transport uncertainty. Mutations must retain their operation ID.
    unknown = local_write = False
    if method != "status":
        from .models import DURABLE_OPERATIONS, PRIVATE_DURABLE_OPERATIONS, CORE_METHODS, PRIVATE_PHONEBOOK_METHODS
        unknown = method in DURABLE_OPERATIONS | PRIVATE_DURABLE_OPERATIONS
        spec = CORE_METHODS.get(method) or PRIVATE_PHONEBOOK_METHODS.get(method)
        local_write = spec is not None and spec.effect == "local_write"
    phase = "request"
    status = None
    try:
        async with connection as client:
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
        if not unknown and (method in ("operator_account_add","operator_account_remove","operator_applications_reassign","operator_account_replace_session","operator_application_remove","operator_access_set","scenario_cancel") or
                            local_write):
            value.update(outcome="local_effect_unknown")
            if method == "target_reconcile":
                value["operation_id"] = fields.get("operation_id")
        if method == "scenario_run":
            value.update(status="outcome_unknown", run_id=fields.get("run_id"))
        if method=="scenario_matrix_run":
            value.update(status="outcome_unknown",case_run_ids=[case.get("run_id") for case in fields.get("cases",[]) if isinstance(case,dict)] if isinstance(fields.get("cases"),list) else [])
        return value
