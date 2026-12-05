# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Reusable synthetic test fixtures; no collected tests."""
import asyncio
import json

def private_write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o600)


def config(state):
    accounts = {}
    for alias, network in (("alice", "main"), ("bob", "test")):
        session = state / (alias + ".session")
        session.touch(mode=0o600)
        api = state / (alias + ".json")
        private_write(api, {"api_id": 1, "api_hash": "synthetic"})
        accounts[alias] = {
            "network": network, "api_file": api.name, "session_file": session.name,
            "targets": {"probe": {"username": "synthetic_bot"},
                        "other": {"username": "other_bot"}},
        }
    private_write(state / "config.json", {"accounts": accounts})


class FakeSession:
    def __init__(self, account, bind, observe, deleted, invalidate):
        self.account = account
        self.bind, self.observe, self.deleted = bind, observe, deleted
        self.invalidate = invalidate
        self.sent = []
        self.release = asyncio.Event()
        self.release.set()
        self.entered = asyncio.Event()
        self.failure = None
        self.closed = False
        self.user_id = 101
        self.bot_id = 202
        self.identity_calls = 0

    async def identity(self, target):
        self.identity_calls += 1
        self.bind("user", self.user_id)
        self.bind(("target", target), self.bot_id)
        return {"user_id": self.user_id, "bot_id": self.bot_id}

    def local_status(self, target):
        return {"transport_connected": False, "account_cached": False,
                "target_cached": False, "last_observation_failure": None}

    async def history(self, target, limit, before_id):
        await self.identity(target)
        return [{"text": target, "limit": limit, "before_id": before_id}]

    async def prepare(self, action, req, *, authorize=lambda: None):
        await self.identity(req.target)
        async def invoke():
            self.sent.append(req.operation_id)
            self.entered.set()
            await self.release.wait()
            if self.failure is not None:
                raise self.failure
            self.observe(req.target, {"kind": "message", "message_id": 12})
            return {"message_id": 12, "text": getattr(req, "text", "")}
        return invoke

    async def prepare_context_click(self,req,authorize,*,progress):
        return await self.prepare("click",req),{}

    async def close(self):
        self.closed = True


SCOPE = {"network": "main", "account": "alice", "target": "probe"}


def send(op="one", text="test", **scope):
    return {**SCOPE, **scope, "operation_id": op, "text": text}
