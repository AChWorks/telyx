# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared scoped event observation for interactive clients and scenarios."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime

from .config import TelyxError
from .store import now,encode
from .models import Scope


class Observations:
    def __init__(self, core):
        self.core = core
        self.stopping = asyncio.Event()
        self.active = set()

    def selection(self,scope):
        if isinstance(scope,Scope):
            return self.core.select(scope)
        return self.core.select_account(scope),encode([scope.network,scope.account,None])

    def checked_scope(self, scope):
        _, key = self.selection(scope)
        (self.core.guard_evidence if isinstance(scope,Scope) else self.core.guard_account)(scope)
        return key

    def diagnostics(self, scope):
        session, key = self.selection(scope)
        account_only=not isinstance(scope,Scope)
        result = {"basis": "local_runtime", "scope": scope.model_dump(),
                  "connection": session.local_status(getattr(scope,"target",None))}
        try:
            self.checked_scope(scope)
        except TelyxError as exc:
            result["association"] = "verification_required"
            result["association_error"] = exc.details
            # Do not attach prior scoped observation evidence to an
            # incompatible identity configuration.
            result["connection"].pop("last_observation_failure", None)
            return result
        identity = self.core.journal.recorded_identity(key,account_only=account_only)
        result["association"] = "historical" if identity is not None else "unbound"
        if identity is not None:
            result["event_cursor"] = self.core.journal.event_cursor(key)
        return result

    async def scan(self, req, method, *, matches=lambda event: True):
        key = self.checked_scope(req)
        upper = self.core.journal.event_cursor(key)
        cursor, scanned, rows = req.after, 0, []
        grant = self.core.authority.account(req).ai_access
        while True:
            self.checked_scope(req)
            self.core.authority.check(req, method)
            current = self.core.authority.account(req).ai_access
            # A grant change can remove accumulated evidence or make
            # earlier skipped evidence visible. Restart within the original
            # upper bound instead of filtering an incomplete prefix.
            if current != grant:
                grant = current
                cursor, scanned, rows = req.after, 0, []
            # Query even an empty snapshot to preserve journal failure
            # diagnostics and cursor validation at the storage boundary.
            page = self.core.journal.events(key, cursor, 100)
            exhausted = False
            for event in page:
                if event["seq"] > upper:
                    exhausted = True
                    break
                cursor = event["seq"]
                scanned += 1
                if self.core.authority.event_visible(req, method, event) and matches(event):
                    rows.append(event)
                    if len(rows) == req.limit:
                        break
            exhausted = exhausted or len(page) < 100 or cursor >= upper
            if len(rows) == req.limit or exhausted:
                # A related binding (e.g. an inline source) may have
                # changed independently of the grant. Recheck the returned
                # rows once, not the whole accumulated prefix on every page.
                if any(not self.core.authority.event_visible(req, method, row) for row in rows):
                    cursor, scanned, rows = req.after, 0, []
                    continue
                next_after = cursor if len(rows) == req.limit and cursor < upper else None
                return rows, scanned, next_after, upper
            # Final construction is synchronous with the latest check.
            await asyncio.sleep(0)

    async def page(self, req, method):
        rows, _, _, _ = await self.scan(req, method)
        return rows

    async def search(self, req):
        method = "event_search" if isinstance(req, Scope) else "account_event_search"
        rows, scanned, next_after, upper = await self.scan(req, method, matches=req.matches)
        return {"ok": True, "result": {"events": rows, "scanned": scanned,
                "next_after": next_after, "upper_cursor": upper}}

    async def recover(self,scope,method):
        session,key=self.selection(scope)
        self.checked_scope(scope)
        before=self.core.journal.event_cursor(key)
        result=await session.recover_observation(getattr(scope,"target",None))
        self.checked_scope(scope)
        self.core.authority.check(scope,method)
        return {"ok":True,"result":{**result,"cursor_before":before,
                    "cursor_after":self.core.journal.event_cursor(key)}}

    async def checkpoint(self, scope):
        method = "checkpoint" if isinstance(scope,Scope) else "account_checkpoint"
        identity = await self.core.verify_identity(scope,method)
        if not identity["ok"]:
            return identity
        key = self.checked_scope(scope)
        return {"ok": True, "result": {"cursor": self.core.journal.event_cursor(key),
                                       **identity["result"]}}

    async def wait(self, scope, args, *, stamp=None):
        method = "wait_event" if isinstance(scope, Scope) else "account_wait_event"
        task = asyncio.create_task(self._wait(scope, args, stamp if stamp is not None else now(), method))
        self.active.add(task)
        try:
            response = await task
            # The child can finish before the caller resumes. A runnable
            # operator CAS may change authority in that handoff, including
            # for result-bearing timeout diagnostics. Do not return stale
            # evidence or restart the original wait budget.
            if "result" in response:
                self.core.authority.check(scope, method)
                self.checked_scope(scope)
                if response["ok"]:
                    self.core.authority.check_event(scope, method, response["result"])
            return response
        finally:
            self.active.discard(task)

    async def _establish(self, scope, remaining, method):
        # Both stop and timeout may cancel only the read-side identity
        # verification; no durable Telegram mutation is dispatched here.
        verify = asyncio.create_task(self.core.verify_identity(scope,method))
        stopping = asyncio.create_task(self.stopping.wait())
        try:
            done, _ = await asyncio.wait((verify, stopping), timeout=remaining,
                                         return_when=asyncio.FIRST_COMPLETED)
            if self.stopping.is_set():
                return "stopping", None
            if verify in done:
                return "completed", verify.result()
            return "timeout", None
        finally:
            for task in (verify, stopping):
                if not task.done():
                    task.cancel()
            await asyncio.gather(verify, stopping, return_exceptions=True)

    async def _wait(self, scope, args, stamp, method):
        start = datetime.fromisoformat(stamp).timestamp()
        loop = asyncio.get_running_loop()
        # Retain the original wall-clock budget across a durable restart.
        # Within this invocation, elapsed waiting is monotonic. The durable
        # event cutoff still uses recorded UTC timestamps.
        elapsed_before = max(0.0, time.time() - start)
        deadline = loop.time() + max(0.0, args.timeout_seconds - elapsed_before)
        cursor = args.after
        phase = "not_attempted"
        counts = {"scanned": 0, "identity_mismatch": 0, "after_deadline": 0, "nonmatching": 0}
        while not self.stopping.is_set():
            self.core.authority.check(scope,method)
            key = self.checked_scope(scope)
            identity = self.core.journal.recorded_identity(key,account_only=not isinstance(scope,Scope))
            upper = self.core.journal.event_cursor(key)
            while cursor < upper and not self.stopping.is_set():
                self.checked_scope(scope)
                self.core.authority.check(scope,method)
                page = self.core.journal.events(key, cursor, 100)
                if not page:
                    break
                for event in page:
                    if event["seq"] > upper:
                        break
                    cursor = event["seq"]
                    counts["scanned"] += 1
                    if identity is None or event["identity"] != identity:
                        counts["identity_mismatch"] += 1
                    elif datetime.fromisoformat(event["observed_at"]).timestamp() - start > args.timeout_seconds:
                        counts["after_deadline"] += 1
                    elif self.core.authority.event_visible(scope,method,event) and args.matches(event):
                        return {"ok": True, "result": event}
                    else:
                        counts["nonmatching"] += 1
                if len(page) < 100:
                    break
                # Internal pagination; never truncate eligible evidence.
                await asyncio.sleep(0)
            if self.stopping.is_set():
                break
            remaining = deadline - loop.time()
            if remaining <= 0 or phase == "identity_timeout":
                return {"ok": False, "error": {"kind": "event_timeout", "stage": "wait_event"},
                        "result": {"after": args.after, "last_cursor": cursor,
                                   "diagnostics": {"timeout_seconds": args.timeout_seconds,
                                                   "identity_probe": phase, **counts,
                                                   "local": self.diagnostics(scope)}}}
            if phase == "not_attempted":
                outcome, verified = await self._establish(scope, remaining, method)
                if outcome == "stopping":
                    break
                if outcome == "timeout":
                    # Scan the original budget once more after a connection
                    # timeout; do not restart the observation clock.
                    phase = "identity_timeout"
                    continue
                if not verified["ok"]:
                    return verified
                phase = "established"
            else:
                try:
                    await asyncio.wait_for(self.stopping.wait(), min(0.2, remaining))
                except TimeoutError:
                    pass
        return {"ok": False, "error": {"kind": "core_stopping", "stage": "wait_event"}}

    def stop(self):
        self.stopping.set()

    async def close(self):
        self.stop()
        tasks = [task for task in self.active if task is not asyncio.current_task()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
