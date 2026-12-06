# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Synthetic application-boundary qualification of a same-network role workflow."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
import tempfile
import unittest
from pathlib import Path

import uvicorn

from telyx.core import Core
from telyx.local_api import PrivateSocket, api_app, request
from telyx.scenario import operation_id
from fixture_core import FakeSession, SCOPE, config, private_write
from fixture_scenarios import ref, step


CUSTOMER = SCOPE
ADMIN = {**SCOPE, "account": "bob"}


def inputs(tag, expected=0):
    return {"tag": tag, "create": "create " + tag, "deny": "approve " + tag,
            "open": "review " + tag, "status": "status " + tag,
            "pending": "pending " + tag, "denied": "denied " + tag,
            "menu": "review " + tag, "approved": "approved " + tag,
            "before_admin": expected}


def role_matrix():
    def value(key):
        return ref("input", "result", key)

    def send(sid, role, text):
        return step(sid, "send", {"text": value(text)}, role)

    def wait(sid, role, after, sent, text):
        return step(sid, "wait_event", {
            "after": after,
            "match": {"kind": "message", "reply_to": ref(sent, "result", "message_id"),
                      "text": value(text), "outgoing": False},
            "timeout_seconds": 2,
        }, role)

    def check(sid, role, field, expected):
        return step(sid, "backend_assert", {
            "hook": role, "correlation": value("tag"), "path": [field], "equals": expected,
        }, role)

    return {"scopes": {"customer": CUSTOMER, "admin": ADMIN}, "parallel": True,
            "steps": [
                {"id": "input", "action": "fixture", "args": {"value": inputs("sample")}},
                step("customer-cursor", "checkpoint", scope="customer"),
                send("create", "customer", "create"),
                wait("created", "customer", ref("customer-cursor", "result", "cursor"),
                     "create", "pending"),
                check("created-state", "customer", "state", "pending"),
                send("denial", "customer", "deny"),
                wait("denied", "customer", ref("created", "result", "seq"), "denial", "denied"),
                check("deny-count", "customer", "denied_count", 1),
                check("before-admin", "customer", "approval_count", value("before_admin")),
                step("admin-cursor", "checkpoint", scope="admin"),
                send("open", "admin", "open"),
                wait("menu", "admin", ref("admin-cursor", "result", "cursor"), "open", "menu"),
                step("approve", "click", {
                    "message_id": ref("menu", "result", "message_id"), "row": 0, "column": 0,
                    "callback_key": ref("menu", "result", "buttons", 0, 0, "callback_key"),
                }, "admin"),
                step("edited", "wait_event", {
                    "after": ref("menu", "result", "seq"),
                    "match": {"kind": "edit", "message_id": ref("menu", "result", "message_id"),
                              "text": value("approved"), "buttons": []},
                    "timeout_seconds": 2,
                }, "admin"),
                step("ack", "assert", {
                    "actual": ref("approve", "result", "callback_acknowledged"), "equals": True,
                }),
                check("approved-count", "admin", "approval_count", 1),
                check("approved-by", "admin", "approved_by", 102),
                send("read", "customer", "status"),
                wait("readback", "customer", ref("denied", "result", "seq"), "read", "approved"),
                check("customer-readback", "customer", "state", "approved"),
            ],
            "cases": [
                {"run_id": "role-positive", "fixtures": {"input": inputs("synthetic-positive")}},
                {"run_id": "role-negative", "fixtures": {"input": inputs("synthetic-negative", 1)}},
            ]}


@asynccontextmanager
async def private_api(core, state):
    listener = PrivateSocket(state / "api.sock")
    server = uvicorn.Server(uvicorn.Config(api_app(core), lifespan="off",
                                           log_level="warning", access_log=False))
    task = asyncio.create_task(server.serve(sockets=[listener.sock]))
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("fixture API stopped before startup")
                await asyncio.sleep(.01)
        yield
    finally:
        server.should_exit = True
        try:
            await task
        finally:
            listener.close()


class Application:
    """Independent synthetic product; the scenario cannot write its records."""

    def __init__(self, state):
        self.state = state
        self.records = {}
        self.effects = []

    def publish(self):
        # One serialized application-side writer; independent scoped snapshots.
        for role in ("customer", "admin"):
            records = {key: {k: v for k, v in record.items()
                             if role == "admin" or k != "approved_by"}
                       for key, record in self.records.items()}
            tmp = self.state / (role + ".tmp")
            private_write(tmp, {"version": 1, "records": records})
            os.replace(tmp, self.state / (role + ".json"))

    def adapter(self, account, *args):
        return ApplicationSession(self, account, *args)


class ApplicationSession(FakeSession):
    def __init__(self, app, account, *args):
        super().__init__(account, *args)
        self.app = app
        self.user_id = account.user_id
        self.bot_id = 202
        self.next_message = 0
        self.menus = {}

    async def prepare(self, action, req, *, authorize=lambda: None):
        await self.identity(req.target)

        async def effect():
            self.sent.append(req.operation_id)
            self.app.effects.append((self.user_id, req.operation_id))
            if action == "send":
                verb, tag = req.text.split(" ", 1)
                self.next_message += 2
                message = self.next_message
                buttons = []
                if verb == "create" and self.user_id == 101:
                    if tag in self.app.records:
                        raise AssertionError("duplicate application create")
                    self.app.records[tag] = {"state": "pending", "approval_count": 0,
                                        "denied_count": 0, "approved_by": None}
                    text = "pending " + tag
                elif verb == "approve" and self.user_id == 101:
                    self.app.records[tag]["denied_count"] += 1
                    text = "denied " + tag
                elif verb == "review" and self.user_id == 102:
                    self.menus[message + 1] = tag
                    buttons = [[{"callback_key": "v2:" + tag, "text": "Approve"}]]
                    text = "review " + tag
                elif verb == "status" and self.user_id == 101:
                    text = self.app.records[tag]["state"] + " " + tag
                else:
                    raise AssertionError("unexpected application action")
                self.app.publish()
                self.observe(req.target, {
                    "kind": "message", "message_id": message + 1, "reply_to": message,
                    "text": text, "buttons": buttons, "outgoing": False,
                })
                return {"message_id": message, "text": req.text}

            if action != "click" or self.user_id != 102:
                raise AssertionError("unexpected approval actor")
            tag = self.menus[req.message_id]
            if req.callback_key != "v2:" + tag:
                raise AssertionError("wrong correlated button")
            record = self.app.records[tag]
            record.update(state="approved", approval_count=record["approval_count"] + 1,
                          approved_by=self.user_id)
            self.app.publish()
            self.observe(req.target, {"kind": "edit", "message_id": req.message_id,
                "text": "approved " + tag, "buttons": [], "outgoing": False})
            return {"message_id": req.message_id, "callback_acknowledged": True}

        return effect


class RoleWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_network_customer_admin_matrix_and_exact_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            config(state)
            registry = json.loads((state / "config.json").read_text())
            registry["accounts"]["bob"]["network"] = "main"
            registry["accounts"]["alice"]["user_id"] = 101
            registry["accounts"]["bob"]["user_id"] = 102
            registry["backend_hooks"] = {
                role: {"kind": "json_file", **scope, "path": role + ".json"}
                for role, scope in (("customer", CUSTOMER), ("admin", ADMIN))
            }
            private_write(state / "config.json", registry)
            app = Application(state)
            matrix = role_matrix()
            core = Core(state, adapter=app.adapter)
            try:
                async with private_api(core, state):
                    result = await request(state, "scenario_matrix_run", matrix)
                    self.assertIn("result", result, result)
                    cases = result["result"]["cases"]
                    self.assertFalse(result["ok"], result)
                    self.assertEqual([case["status"] for case in cases], ["passed", "failed"], result)
                    positive, negative = (case["response"] for case in cases)
                    passed = {s["id"]: s for s in positive["steps"]}
                    self.assertEqual(passed["create"]["identity"]["user_id"], 101)
                    self.assertEqual(passed["approve"]["identity"]["user_id"], 102)
                    self.assertEqual(passed["create"]["identity"]["bot_id"], 202)
                    self.assertEqual(passed["approve"]["identity"]["bot_id"], 202)
                    self.assertEqual(passed["approved-by"]["response"]["result"]["actual"], 102)
                    self.assertEqual(passed["customer-readback"]["response"]["result"]["actual"], "approved")
                    customer_evidence = passed["customer-readback"]["response"]["result"]
                    admin_evidence = passed["approved-by"]["response"]["result"]
                    self.assertEqual((customer_evidence["hook"], admin_evidence["hook"]),
                                     ("customer", "admin"))
                    self.assertEqual(customer_evidence["correlation"], "synthetic-positive")
                    self.assertEqual(admin_evidence["correlation"], "synthetic-positive")
                    self.assertNotEqual(customer_evidence["source_fingerprint"],
                                        admin_evidence["source_fingerprint"])
                    self.assertNotIn("approved_by", json.loads(
                        (state / "customer.json").read_text())["records"]["synthetic-positive"])
                    failed = next(s for s in negative["steps"] if s["id"] == "before-admin")
                    self.assertEqual(failed["response"]["error"]["kind"], "assertion_failed")
                    self.assertEqual(failed["response"]["result"]["actual"], 0)
                    self.assertEqual(app.records, {
                        "synthetic-positive": {"state": "approved", "approval_count": 1,
                                               "denied_count": 1, "approved_by": 102},
                        "synthetic-negative": {"state": "pending", "approval_count": 0,
                                               "denied_count": 1, "approved_by": None},
                    })
                    expected = (
                        [(101, operation_id("role-positive", sid)) for sid in ("create", "denial", "read")]
                        + [(102, operation_id("role-positive", sid)) for sid in ("open", "approve")]
                        + [(101, operation_id("role-negative", sid)) for sid in ("create", "denial")]
                    )
                    self.assertCountEqual(app.effects, expected)
                    for case in cases:
                        self.assertEqual(await request(state, "scenario_status",
                            {"run_id": case["run_id"]}), case["response"])
                    self.assertEqual(await request(state, "scenario_matrix_run", matrix), result)
                    self.assertCountEqual(app.effects, expected)

                await core.close()
                core = None
                for role in ("customer", "admin"):
                    (state / (role + ".json")).unlink()
                core = Core(state, adapter=app.adapter)
                async with private_api(core, state):
                    self.assertEqual(await request(state, "scenario_matrix_run", matrix), result)
                    self.assertCountEqual(app.effects, expected)
            finally:
                if core is not None:
                    await core.close()
