# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Reusable synthetic test fixtures; no collected tests."""
from fixture_core import FakeSession, SCOPE

def ref(step, *path):
    return {"$ref": step, "path": list(path)}


def step(step_id, action, args=None, scope=SCOPE):
    result = {"id": step_id, "action": action, "args": args or {}}
    if action != "assert":
        result["scope"] = scope
    return result


def journey(run_id="journey", scope=SCOPE):
    return {"run_id": run_id, "steps": [
        step("before", "checkpoint", scope=scope),
        step("send", "send", {"text": "synthetic challenge"}, scope),
        step("reply", "wait_event", {
            "after": ref("before", "result", "cursor"),
            "match": {"kind": "message", "reply_to": ref("send", "result", "message_id"),
                      "text": "ready", "outgoing": False},
            "timeout_seconds": 1,
        }, scope),
        step("click", "click", {
            "message_id": ref("reply", "result", "message_id"),
            "row": 0, "column": 0,
            "callback_key": ref("reply", "result", "buttons", 0, 0, "callback_key"),
        }, scope),
        step("edit", "wait_event", {
            "after": ref("reply", "result", "seq"),
            "match": {"kind": "edit", "message_id": ref("reply", "result", "message_id"),
                      "text": "confirmed", "buttons": []},
            "timeout_seconds": 1,
        }, scope),
        step("assert", "assert", {"actual": ref("click", "result", "callback_acknowledged"),
                                   "equals": True}),
    ]}


class JourneySession(FakeSession):
    def __init__(self, account, bind, observe, deleted, invalidate):
        super().__init__(account, bind, observe, deleted, invalidate)
        self.user_id = 101 if account.network == "main" else 102
        self.bot_id = 202 if account.network == "main" else 203

    async def prepare(self, action, req, *, authorize=lambda: None):
        await self.identity(req.target)

        async def invoke():
            self.sent.append(req.operation_id)
            self.entered.set()
            await self.release.wait()
            if self.failure is not None:
                raise self.failure
            if action == "send":
                self.observe(req.target, {"kind": "message", "message_id": 21,
                    "reply_to": 20, "text": "ready", "outgoing": False,
                    "buttons": [[{"callback_key": "v2:synthetic", "text": "Confirm"}]]})
                return {"message_id": 20, "text": req.text}
            self.observe(req.target, {"kind": "edit", "message_id": req.message_id,
                "text": "confirmed", "buttons": [], "outgoing": False})
            return {"message_id": req.message_id, "callback_acknowledged": True}
        return invoke
