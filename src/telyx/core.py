"""Shared session owner and durable mutation/observation semantics."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from pydantic import ValidationError

from .config import FileLease, TelyxError, load_accounts, state_directory
from .models import REQUESTS
from .store import Journal, digest, encode
from .telegram import TelegramAccount, provider_error


class Core:
    def __init__(self, state: Path, *, adapter=TelegramAccount):
        self.state = state_directory(state)
        self.leases = []
        self.journal = None
        self.sessions = {}
        self.mutations = set()
        self.accepting = True
        try:
            self.leases.append(FileLease(self.state / "core.lock", create=True))
            self.accounts = load_accounts(self.state)
            for account in self.accounts.values():
                self.leases.append(FileLease(account.session))
            # The directory is private; ensure all newly created SQLite sidecars are too.
            old_umask = os.umask(0o077)
            try:
                self.journal = Journal(self.state / "journal.sqlite3")
            finally:
                os.umask(old_umask)
            for alias, account in self.accounts.items():
                def bind(kind, remote_id, alias=alias, account=account):
                    self.journal.bind_identity(encode([account.network, alias, kind]), remote_id)
                def observe(target, payload, alias=alias, account=account):
                    self.journal.observe(encode([account.network, alias, target]), payload)
                self.sessions[alias] = adapter(account, bind, observe)
        except BaseException:
            if self.journal is not None:
                self.journal.close()
            for lease in reversed(self.leases):
                lease.close()
            raise

    def status(self):
        return {"ok": True, "accounts": {
            name: {"network": account.network, "targets": list(account.targets)}
            for name, account in self.accounts.items()}}

    def select(self, req):
        account = self.accounts.get(req.account)
        if account is None or account.network != req.network:
            raise TelyxError("account_network_mismatch")
        if req.target not in account.targets:
            raise TelyxError("unknown_target")
        return self.sessions[req.account], encode([req.network, req.account, req.target])

    async def dispatch(self, method, payload):
        try:
            if not self.accepting:
                raise TelyxError("core_stopping")
            if method == "status":
                return self.status()
            model = REQUESTS.get(method)
            if model is None:
                raise TelyxError("unknown_method")
            req = model.model_validate(payload)
            session, scope = self.select(req)
            if method == "identity":
                return {"ok": True, "result": await session.identity(req.target)}
            if method == "history":
                return {"ok": True, "result": await session.history(req.target, req.limit, req.before_id)}
            if method == "events":
                return {"ok": True, "result": self.journal.events(scope, req.after, req.limit)}
            if method == "operation":
                result = self.journal.lookup(req.operation_id, scope)
                if result is None:
                    raise TelyxError("unknown_operation")
                return result
            if method in ("send", "click"):
                return await self.mutate(method, req, session, scope)
            raise TelyxError("unknown_method")
        except ValidationError:
            return {"ok": False, "error": {"kind": "invalid_request"}}
        except TelyxError as exc:
            return {"ok": False, "error": exc.details}
        except Exception as exc:
            error = provider_error(exc)
            error["kind"] = "request_unavailable"
            return {"ok": False, "error": error}

    async def mutate(self, method, req, session, scope):
        fingerprint = digest([method, req.model_dump()])
        existing = self.journal.lookup(req.operation_id, scope, fingerprint)
        if existing is not None:
            return existing
        # Preparation is read-only, so failures here cannot be remote mutations.
        invoke = await session.prepare(method, req)
        if not self.accepting:
            raise TelyxError("core_stopping")
        existing = self.journal.begin(req.operation_id, scope, fingerprint)
        if existing is not None:
            return existing
        # Keep a started mutation alive across a transport/client cancellation.
        task = asyncio.create_task(self._run_mutation(req.operation_id, invoke))
        self.mutations.add(task)
        task.add_done_callback(self.mutations.discard)
        return await asyncio.shield(task)

    async def _run_mutation(self, op_id, invoke):
        response = {"ok": False, "operation_id": op_id, "outcome": "outcome_unknown"}
        try:
            value = await invoke()
            response.update(ok=True, outcome="confirmed", result=value)
        except asyncio.CancelledError:
            response["error"] = {"kind": "interrupted_operation"}
            self.journal.finish(op_id, response)
            raise
        except TelyxError as exc:
            response["error"] = exc.details
        except Exception as exc:
            error = provider_error(exc)
            response.update(outcome=error["kind"], error=error)
        try:
            return self.journal.finish(op_id, response)
        except Exception:
            # The provider may have applied the effect even if local persistence failed.
            return {"ok": False, "operation_id": op_id, "outcome": "outcome_unknown",
                    "error": {"kind": "journal_write_failed"}}

    async def close(self):
        self.accepting = False
        if self.mutations:
            await asyncio.gather(*list(self.mutations), return_exceptions=True)
        results = await asyncio.gather(*(session.close() for session in self.sessions.values()),
                                       return_exceptions=True)
        self.journal.close()
        for lease in reversed(self.leases):
            lease.close()
        if any(isinstance(value, BaseException) for value in results):
            raise TelyxError("session_close_failed")
