# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared assertion semantics, preflight, actual consumer paths and replay."""
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from telyx.core import Core
from telyx.models import WaitArgs
from telyx.predicates import Assertion
from fixture_backend import configure_hook
from fixture_core import SCOPE, config, private_write
from fixture_scenarios import JourneySession, ref, step


def compare(actual, predicate):
    return Assertion(actual=actual, predicate=predicate).compare(actual)["ok"]


class PredicateTests(unittest.TestCase):
    def test_strict_json_and_missing_are_distinct(self):
        for actual, expected, passed in [(True, 1, False), (1, 1.0, False),
                                         (None, None, True), ({"b": 2, "a": 1}, {"a": 1, "b": 2}, True)]:
            self.assertEqual(compare(actual, {"op": "equals", "value": expected}), passed)
            self.assertEqual(Assertion(actual=actual, equals=expected).compare(actual)["ok"], passed)
        self.assertFalse(compare({}, {"op": "equals", "path": ["x"], "value": None}))
        self.assertTrue(compare({"x": None}, {"op": "equals", "path": ["x"], "value": None}))
        self.assertTrue(compare({"x": None}, {"op": "exists", "path": ["x"]}))
        self.assertFalse(compare({}, {"op": "exists", "path": ["x"]}))
        self.assertFalse(compare({"1": 7}, {"op": "equals", "path": [1], "value": 7}))
        self.assertFalse(compare([7], {"op": "exists", "path": ["0"]}))

    def test_composite_type_contains_and_pattern(self):
        document = {"text": "Hello 123", "buttons": [[{"kind": "callback"}]],
                    "labels": [True, "ready"], "score": 12.5, "metadata": {"ok": None}}
        predicate = {"op": "all", "conditions": [
            {"op": "glob", "path": ["text"], "pattern": "Hello [0-9]*"},
            {"op": "contains", "path": ["text"], "value": "123"},
            {"op": "equals", "path": ["buttons", 0, 0, "kind"], "value": "callback"},
            {"op": "contains", "path": ["metadata"], "value": "ok"},
            {"op": "contains", "path": ["labels"], "value": "ready"},
            {"op": "type", "path": ["score"], "value": "number"},
            {"op": "gt", "path": ["score"], "value": 12},
            {"op": "lt", "path": ["score"], "value": 13},
            {"op": "any", "conditions": [
                {"op": "exists", "path": ["absent"]},
                {"op": "not", "condition": {"op": "contains", "path": ["labels"], "value": 1}},
            ]},
        ]}
        self.assertTrue(compare(document, predicate))
        self.assertFalse(compare({**document, "score": True}, predicate))
        self.assertFalse(compare({**document, "text": "hello 123"}, predicate))
        self.assertFalse(compare({**document, "labels": [True]}, predicate))

    def test_invalid_contracts(self):
        for predicate in [{"op": "unsupported"}, {"op": "all", "conditions": []},
                          {"op": "exists", "path": [-1]}, {"op": "exists", "path": [True]},
                          {"op": "glob", "pattern": 3}, {"op": "gte", "value": True},
                          {"op": "gte", "value": float("inf")},
                          {"op": "equals", "value": float("nan")}, {"op": "exists", "value": 1}]:
            with self.subTest(predicate=predicate), self.assertRaises(ValidationError):
                Assertion(actual={}, predicate=predicate)
        for kwargs in [{}, {"predicate": None}, {"equals": None, "predicate": {"op": "exists"}}]:
            with self.assertRaises(ValidationError):
                Assertion(actual=None, **kwargs)
        with self.assertRaises(ValidationError):
            WaitArgs(after=0, timeout_seconds=1)
        self.assertFalse(WaitArgs(after=0, timeout_seconds=1, match={"text": "wrong"},
                                  predicate={"op": "exists"}).matches({"text": "right"}))


class PredicateConsumerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        configure_hook(self.state)
        self.core = Core(self.state, adapter=JourneySession)

    async def asyncTearDown(self):
        await self.core.close()
        self.temp.cleanup()

    async def test_scenario_wait_and_backend_share_predicates_and_replay(self):
        private_write(self.state / "evidence.json",
                      {"version": 1, "records": {"challenge": {"count": 21, "status": "ok"}}})
        plan = {"run_id": "typed", "steps": [
            step("checkpoint", "checkpoint"),
            step("send", "send", {"text": "challenge"}),
            step("reply", "wait_event", {
                "after": ref("checkpoint", "result", "cursor"),
                "match": {"outgoing": False, "reply_to": ref("send", "result", "message_id")},
                "predicate": {"op": "all", "conditions": [
                    {"op": "glob", "path": ["text"], "pattern": "rea*"},
                    {"op": "exists", "path": ["buttons", 0, 0, "callback_key"]},
                ]}, "timeout_seconds": 1,
            }),
            step("backend", "backend_assert", {"hook": "probe", "correlation": "challenge", "path": [],
                 "predicate": {"op": "gte", "path": ["count"],
                               "value": ref("reply", "result", "message_id")}}),
            step("check", "assert", {"actual": ref("backend", "result", "actual"),
                 "predicate": {"op": "equals", "path": ["status"], "value": "ok"}}),
        ]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.core.sessions["alice"].sent), 1)
        self.assertEqual(result["steps"][3]["response"]["result"]["predicate"]["value"], 21)
        # Replay must use retained evidence, not the changed backend file.
        private_write(self.state / "evidence.json", {"version": 1, "records": {}})
        await self.core.close()
        self.core = Core(self.state, adapter=JourneySession)
        self.assertEqual(await self.core.dispatch("scenario_run", plan), result)
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_bad_known_predicates_fail_before_effects(self):
        first = step("send", "send", {"text": "do not send"})
        invalid = [
            step("bad", "assert", {"actual": ref("send", "result"), "predicate": None}),
            step("bad", "assert", {"actual": ref("send", "result"),
                                   "predicate": {"op": "glob", "pattern": [ref("send", "result")]}}),
            step("bad", "assert", {"actual": ref("send", "result"),
                                   "predicate": {"op": "exists", "path": [-1, ref("send", "result")]}}),
            step("bad", "wait_event", {"after": ref("send", "result"), "match": None,
                                       "timeout_seconds": 1}),
            step("bad", "backend_assert", {"hook": "probe", "correlation": ref("send", "result", "text"),
                    "path": [], "predicate": {"op": "any", "conditions": []}}),
        ]
        for i, last in enumerate(invalid):
            result = await self.core.dispatch("scenario_run", {"run_id": str(i), "steps": [first, last]})
            self.assertEqual(result["error"]["kind"], "invalid_request", result)
            self.assertEqual(self.core.sessions["alice"].sent, [])
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM operations").fetchone()[0], 0)

    async def test_direct_wait_returns_same_first_scoped_match(self):
        await self.core.dispatch("checkpoint", SCOPE)
        session = self.core.sessions["alice"]
        session.observe("probe", {"kind": "message", "text": "ready", "outgoing": True, "message_id": 20})
        session.observe("probe", {"kind": "message", "text": "not yet", "outgoing": False, "message_id": 21})
        session.observe("probe", {"kind": "message", "text": "ready!", "outgoing": False, "message_id": 22})
        result = await self.core.dispatch("wait_event", {
            **SCOPE, "after": 0, "timeout_seconds": 1, "match": {"outgoing": False},
            "predicate": {"op": "glob", "path": ["text"], "pattern": "ready*"},
        })
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["message_id"], 22)
