# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from telyx.artifacts import ArtifactRef, ArtifactStore
from telyx.config import TelyxError, configure
from telyx.core import Core
from telyx.recovery import Recovery
from telyx.retention import cleanup
from telyx.scenario import operation_id
from telyx.store import encode
from test_core import config, private_write, FakeSession, SCOPE, send

STAMP = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
OLD = (STAMP - timedelta(days=100)).isoformat()
FRESH = (STAMP - timedelta(days=1)).isoformat()
SCOPE_KEY = encode(["main", "alice", "probe"])


class RetentionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        config(self.state)
        self.core = Core(self.state, adapter=FakeSession)

    async def asyncTearDown(self):
        if self.core is not None:
            await self.core.close()
        self.temp.cleanup()

    async def stop(self):
        await self.core.close()
        self.core = None

    async def restart(self):
        self.core = Core(self.state, adapter=FakeSession)

    def database(self):
        return sqlite3.connect(self.state / "journal.sqlite3")

    def set_policy(self, **fields):
        registry = self.state / "config.json"
        data = json.loads(registry.read_text())
        data["retention"] = fields
        private_write(registry, data)

    async def test_replay_expiration_cursor_restart_and_repeated_cleanup(self):
        old = await self.core.dispatch("send", send("old"))
        fresh = await self.core.dispatch("send", send("fresh"))
        db = self.core.journal.db
        with db:
            db.execute("UPDATE operations SET updated_at=? WHERE id='old'", (OLD,))
            db.execute("UPDATE operations SET updated_at=? WHERE id='fresh'", (FRESH,))
            db.execute("UPDATE events SET observed_at=? WHERE seq=1", (OLD,))
            db.execute("UPDATE events SET observed_at=? WHERE seq=2", (FRESH,))
        recovery = Recovery(self.state)
        expired_ref = recovery.remember("operation", **SCOPE, operation_id="old")
        kept_ref = recovery.remember("operation", **SCOPE, operation_id="fresh")
        await self.stop()
        preview = cleanup(self.state, stamp=STAMP)
        self.assertEqual(preview["result"]["operations"], 1)
        self.assertEqual(preview["result"]["events"], 1)
        self.assertTrue(expired_ref.exists())
        with self.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM operations").fetchone()[0], 2)
        applied = cleanup(self.state, stamp=STAMP, apply=True)
        self.assertTrue(applied["ok"], applied)
        prefix = applied["result"]["new_id_prefix"]
        self.assertFalse(expired_ref.exists())
        self.assertTrue(kept_ref.exists())
        with self.database() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertFalse(cleanup(self.state, stamp=STAMP, apply=True)["result"]["replay_generation_will_change"])
        await self.restart()
        self.assertEqual(await self.core.dispatch("send", send("fresh")), fresh)
        for method, args in (("send", send("old")), ("operation", {**SCOPE, "operation_id": "old"})):
            result = await self.core.dispatch(method, args)
            self.assertEqual(result["error"]["kind"], "history_unavailable")
        self.assertEqual(self.core.sessions["alice"].sent, [])
        replay = (await self.core.dispatch("capabilities", {}))["result"]["replay"]
        self.assertEqual(replay["new_id_prefix"], prefix)
        result = await self.core.dispatch("events", SCOPE)
        self.assertEqual(result["error"]["kind"], "event_cursor_expired")
        self.assertEqual(result["error"]["retained_after"], 1)
        kept = await self.core.dispatch("events", {**SCOPE, "after": 1})
        self.assertEqual([r["seq"] for r in kept["result"]], [2])
        self.assertTrue((await self.core.dispatch("send", send(prefix + "new")))["ok"])
        self.assertEqual(self.core.sessions["alice"].sent, [prefix + "new"])

    async def test_active_unknown_and_interrupted_are_retained(self):
        plan = {"run_id": "interrupted", "steps": [
            {"id": "first", "action": "send", "scope": SCOPE, "args": {"text": "first"}},
            {"id": "second", "action": "send", "scope": SCOPE, "args": {"text": "second"}}]}
        from telyx.scenario import ScenarioRun
        model = ScenarioRun.model_validate(plan)
        # Simulate a crash after the first confirmed effect but before the
        # scenario records its step response.
        self.core.scenarios.store.reserve(model)
        self.core.scenarios.store.start_step(model.run_id, 0, model.steps[0])
        first = operation_id(model.run_id, "first")
        await self.core.dispatch("send", send(first, text="first"))
        fake = self.core.sessions["alice"]
        fake.failure = TimeoutError()
        await self.core.dispatch("send", send("unknown"))
        fake.failure = None
        await self.core.dispatch("send", send("expired"))
        with self.core.journal.db:
            self.core.journal.db.execute("UPDATE operations SET updated_at=?", (OLD,))
            self.core.journal.db.execute("UPDATE events SET observed_at=?", (OLD,))
        with self.assertRaises(TelyxError) as caught:
            cleanup(self.state, apply=True, stamp=STAMP)
        self.assertEqual(caught.exception.details["kind"], "session_owner_active")
        await self.stop()
        result = cleanup(self.state, apply=True, stamp=STAMP)
        self.assertEqual(result["result"]["operations"], 1)
        self.assertEqual(result["result"]["events"], 0)
        self.assertTrue(result["result"]["artifact_cleanup_held"])
        await self.restart()
        unknown = await self.core.dispatch("operation", {**SCOPE, "operation_id": "unknown"})
        self.assertEqual(unknown["outcome"], "outcome_unknown")
        complete = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(complete["ok"], complete)
        self.assertEqual(self.core.sessions["alice"].sent, [operation_id("interrupted", "second")])

    async def test_settled_scenario_and_epoch_rotation(self):
        plan = {"run_id": "old-run", "steps": [
            {"id": "send", "action": "send", "scope": SCOPE, "args": {"text": "a"}}]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(result["ok"], result)
        with self.core.journal.db:
            self.core.journal.db.execute("UPDATE operations SET updated_at=?", (OLD,))
            self.core.journal.db.execute("UPDATE scenario_steps SET record=json_set(record,'$.completed_at',?)", (OLD,))
        await self.stop()
        result = cleanup(self.state, stamp=STAMP, apply=True)
        self.assertEqual(result["result"]["scenarios"], 1)
        self.assertEqual(result["result"]["operations"], 1)
        prefix = result["result"]["new_id_prefix"]
        await self.restart()
        result = await self.core.dispatch("scenario_run", plan)
        self.assertEqual(result["error"]["kind"], "history_unavailable")
        self.assertEqual(self.core.sessions["alice"].sent, [])
        new_plan = {**plan, "run_id": prefix+"fresh-run"}
        self.assertTrue((await self.core.dispatch("scenario_run", new_plan))["ok"])
        self.assertTrue((await self.core.dispatch("send", send(prefix+"standalone")))["ok"])
        with self.core.journal.db:
            self.core.journal.db.execute("UPDATE operations SET updated_at=?", (OLD,))
        await self.stop()
        # The newer terminal run keeps its operation evidence despite age.
        result = cleanup(self.state, stamp=STAMP, apply=True)
        self.assertEqual(result["result"]["operations"], 1)
        self.assertNotEqual(result["result"]["new_id_prefix"], prefix)
        await self.restart()
        self.assertTrue((await self.core.dispatch("scenario_run", new_plan))["ok"])
        self.assertEqual(self.core.sessions["alice"].sent, [])

    async def test_artifacts_disabled_policy_and_exact_age_boundary(self):
        content = b"synthetic artifact"
        ref = ArtifactRef(sha256=hashlib.sha256(content).hexdigest(), size=len(content))
        store = ArtifactStore(self.state, "a"*64)
        store.put(ref, 0, content)
        path = store.paths(ref)[0]
        cutoff = (STAMP-timedelta(days=30)).timestamp()
        os.utime(path, (cutoff, cutoff))
        await self.stop()
        self.assertEqual(cleanup(self.state, stamp=STAMP)["result"]["artifact_files"], 0)
        os.utime(path, (cutoff-1, cutoff-1))
        self.set_policy(artifacts_days=None, events_days=None)
        # Registry serialization must not convert explicit null into defaults.
        source = self.state/"config.json"
        cfg = self.state/"replacement.json"
        private_write(cfg,json.loads(source.read_text()))
        configure(self.state,cfg)
        self.assertIsNone(json.loads(source.read_text())["retention"]["artifacts_days"])
        self.assertEqual(cleanup(self.state, stamp=STAMP, apply=True)["result"]["artifact_files"], 0)
        self.set_policy(artifacts_days=30)
        self.assertEqual(cleanup(self.state, stamp=STAMP)["result"]["artifact_files"], 1)
        self.assertTrue(path.exists())
        result = cleanup(self.state, stamp=STAMP, apply=True)
        self.assertEqual(result["result"]["artifact_bytes"], len(content))
        self.assertFalse(path.exists())

if __name__ == "__main__":
    unittest.main()
