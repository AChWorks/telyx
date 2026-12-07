# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from telyx.artifacts import ArtifactRef, ArtifactStore
from telyx.config import TelyxError, configure
from telyx.core import Core
from telyx.recovery import Recovery
from telyx.retention import cleanup
from telyx.scenario import operation_id
from telyx.store import encode
from fixture_core import config, private_write, FakeSession, SCOPE, send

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

    @contextmanager
    def database(self):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            yield db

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
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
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

    async def test_preview_changed_does_not_apply_cleanup(self):
        await self.core.dispatch("send", send("old"))
        with self.core.journal.db as db:
            db.execute("UPDATE operations SET updated_at=? WHERE id='old'", (OLD,))
        await self.stop()
        preview = cleanup(self.state, stamp=STAMP)
        self.assertEqual(preview["result"]["operations"], 1)
        self.set_policy(operations_days=None)
        with self.assertRaisesRegex(TelyxError, "retention_preview_changed"):
            cleanup(self.state, stamp=STAMP, apply=True, expected_preview=preview["result"]["preview_id"])
        with self.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM operations").fetchone()[0], 1)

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
        for view in ({}, {"result_view": {"mode": "summary"}},
                     {"result_view": {"mode": "selected", "step_ids": ["send"]}}):
            for method, payload in (("scenario_run", plan),
                                    ("scenario_status", {"run_id": plan["run_id"]})):
                result = await self.core.dispatch(method, {**payload, **view})
                self.assertEqual(result["error"]["kind"], "history_unavailable")
                self.assertNotIn("step_counts", result)
                self.assertNotIn("selected_steps", result)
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

    async def test_parallel_run_expires_from_latest_completion_not_plan_position(self):
        plan = {"run_id": "parallel-retention", "steps": [
            {"id": "slow", "action": "send", "scope": SCOPE, "args": {"text": "slow"},
             "parallel_group": "both"},
            {"id": "fast", "action": "send", "scope": {"network": "test", "account": "bob", "target": "probe"},
             "args": {"text": "fast"}, "parallel_group": "both"}]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(result["ok"], result)
        # A parallel step at a lower position can finish last. Model the
        # retention boundary without waiting for the configured lifetime.
        with self.core.journal.db as db:
            db.execute("UPDATE operations SET updated_at=?", (OLD,))
            db.execute("UPDATE scenario_steps SET record=json_set(record,'$.completed_at',?) WHERE step_id='slow'", (FRESH,))
            db.execute("UPDATE scenario_steps SET record=json_set(record,'$.completed_at',?) WHERE step_id='fast'", (OLD,))
        await self.stop()
        preview = cleanup(self.state, stamp=STAMP)
        self.assertEqual(preview["result"]["scenarios"], 0)
        self.assertEqual(preview["result"]["operations"], 0)
        retained = cleanup(self.state, stamp=STAMP, apply=True)
        self.assertFalse(retained["result"]["replay_generation_will_change"])
        await self.restart()
        replay = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(replay["ok"], replay)
        self.assertEqual([step["id"] for step in replay["steps"]], ["slow", "fast"])
        self.assertEqual(self.core.sessions["alice"].sent, [])
        self.assertEqual(self.core.sessions["bob"].sent, [])
        await self.stop()
        retired = cleanup(self.state, stamp=STAMP + timedelta(days=100), apply=True)
        self.assertEqual(retired["result"]["scenarios"], 1)
        self.assertEqual(retired["result"]["operations"], 2)

    async def test_locator_unlink_failure_does_not_strand_retired_evidence(self):
        original = await self.core.dispatch("send", send("old"))
        with self.core.journal.db:
            self.core.journal.db.execute("UPDATE operations SET updated_at=?", (OLD,))
        locator = Recovery(self.state).remember("operation", **SCOPE, operation_id="old")
        await self.stop()
        with patch.object(Recovery, "forget", side_effect=OSError("synthetic")):
            failed = cleanup(self.state, stamp=STAMP, apply=True)
        self.assertFalse(failed["ok"], failed)
        self.assertFalse(failed["result"]["journal_applied"])
        self.assertEqual(failed["result"]["operations"], 0)
        self.assertTrue(locator.exists())
        await self.restart()
        self.assertEqual(await self.core.dispatch("send", send("old")), original)
        self.assertEqual(self.core.sessions["alice"].sent, [])
        await self.stop()
        result = cleanup(self.state, stamp=STAMP, apply=True)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["result"]["journal_applied"])
        self.assertEqual(result["result"]["operations"], 1)
        self.assertFalse(locator.exists())

    async def test_unresolved_setting_upload_protects_exact_artifact(self):
        from types import SimpleNamespace
        from telyx.lifecycle import lifecycle_intent
        from telyx.models import BotConfigure

        contents = (b"required synthetic certificate", b"unrelated synthetic artifact")
        refs = [ArtifactRef(sha256=hashlib.sha256(b).hexdigest(), size=len(b)) for b in contents]
        store = ArtifactStore(self.state, "a"*64)
        for ref, content in zip(refs, contents):
            store.put(ref, 0, content)
            old_stamp = (STAMP-timedelta(days=100)).timestamp()
            os.utime(store.paths(ref)[0], (old_stamp, old_stamp))
        await self.core.sessions["alice"].identity("probe")
        request = BotConfigure.model_validate({**SCOPE, "operation_id": "uncertain-upload",
            "setting": "profile_photo", "value": {"type": "static", "artifact": refs[0].model_dump()}})
        target = SimpleNamespace(username="synthetic_bot", token_file="private.token")
        intent = lifecycle_intent("bot_configure", request, target)
        self.assertEqual(intent["artifact"], refs[0].model_dump())
        self.core.journal.begin(request.operation_id, SCOPE_KEY, "fingerprint", intent)
        self.core.journal.finish(request.operation_id,
                                 {"ok": False, "outcome": "outcome_unknown"})
        await self.stop()
        result = cleanup(self.state, stamp=STAMP, apply=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["artifact_files"], 1)
        self.assertTrue(store.paths(refs[0])[0].exists())
        self.assertFalse(store.paths(refs[1])[0].exists())
        # A legacy intent cannot prove which bytes, if any, were needed.
        store.put(refs[1], 0, contents[1])
        os.utime(store.paths(refs[1])[0], (old_stamp, old_stamp))
        with self.database() as db:
            db.execute("UPDATE operations SET intent=json_remove(intent,'$.artifact')")
        result = cleanup(self.state, stamp=STAMP, apply=True)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["result"]["artifact_cleanup_held"])
        self.assertTrue(store.paths(refs[1])[0].exists())

    async def test_unresolved_bot_actor_upload_protects_exact_artifact(self):
        contents=(b"required bot media",b"unrelated media")
        refs=[ArtifactRef(sha256=hashlib.sha256(raw).hexdigest(),size=len(raw)) for raw in contents]
        store=ArtifactStore(self.state,"a"*64)
        for ref,raw in zip(refs,contents):
            store.put(ref,0,raw)
            stamp=(STAMP-timedelta(days=100)).timestamp()
            os.utime(store.paths(ref)[0],(stamp,stamp))
        await self.core.sessions["alice"].identity("probe")
        self.core.journal.begin("bot-media",SCOPE_KEY,"fingerprint",
            {"action":"bot_actor_send_media","artifact":refs[0].model_dump()})
        self.core.journal.finish("bot-media",{"ok":False,"outcome":"outcome_unknown"})
        await self.stop()
        result=cleanup(self.state,stamp=STAMP,apply=True)
        self.assertTrue(result["ok"],result)
        self.assertTrue(store.paths(refs[0])[0].exists())
        self.assertFalse(store.paths(refs[1])[0].exists())

    async def test_unresolved_phonebook_export_protects_only_referenced_artifact(self):
        contents = (b"required private export", b"unrelated private export")
        refs = [ArtifactRef(sha256=hashlib.sha256(raw).hexdigest(), size=len(raw)) for raw in contents]
        store = ArtifactStore(self.state, "a"*64)
        for ref, raw in zip(refs, contents):
            store.put(ref, 0, raw)
            stamp = (STAMP-timedelta(days=100)).timestamp()
            os.utime(store.paths(ref)[0], (stamp, stamp))
        await self.core.sessions["alice"].identity("probe")
        scope = encode(["main", "alice", None])
        self.core.journal.begin("phonebook-export", scope, "fingerprint",
            {"action": "operator_contacts_export"}, account_only=True)
        self.core.journal.progress("phonebook-export", {
            "stage": "takeout_finish_submitted", "artifact": refs[0].model_dump()})
        self.core.journal.finish("phonebook-export", {"ok": False, "outcome": "outcome_unknown"})
        await self.stop()
        result = cleanup(self.state, stamp=STAMP, apply=True)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["result"]["artifact_cleanup_held"])
        self.assertTrue(store.paths(refs[0])[0].exists())
        self.assertFalse(store.paths(refs[1])[0].exists())

    async def test_unresolved_chat_photo_preserves_staged_content(self):
        refs=[ArtifactRef(sha256=hashlib.sha256(raw).hexdigest(),size=len(raw)) for raw in (b"photo",b"other")]
        store=ArtifactStore(self.state,"a"*64)
        for ref,raw in zip(refs,(b"photo",b"other")):
            store.put(ref,0,raw)
            stamp=(STAMP-timedelta(days=100)).timestamp()
            os.utime(store.paths(ref)[0],(stamp,stamp))
        await self.core.sessions["alice"].identity("probe")
        self.core.journal.begin("chat-photo",SCOPE_KEY,"fingerprint",
            {"action":"chat_photo_upload","content_sha256":refs[0].sha256,"content_size":refs[0].size})
        self.core.journal.finish("chat-photo",{"ok":False,"outcome":"outcome_unknown"})
        await self.stop()
        result=cleanup(self.state,stamp=STAMP,apply=True)
        self.assertTrue(result["ok"],result)
        self.assertTrue(store.paths(refs[0])[0].exists())
        self.assertFalse(store.paths(refs[1])[0].exists())

    async def test_unresolved_album_and_replacement_keep_every_referenced_artifact(self):
        contents=(b"album one",b"album two",b"edit",b"unrelated")
        refs=[ArtifactRef(sha256=hashlib.sha256(raw).hexdigest(),size=len(raw)) for raw in contents]
        store=ArtifactStore(self.state,"a"*64)
        for ref,raw in zip(refs,contents):
            store.put(ref,0,raw)
            stamp=(STAMP-timedelta(days=100)).timestamp()
            os.utime(store.paths(ref)[0],(stamp,stamp))
        await self.core.sessions["alice"].identity("probe")
        for op,intent in (("album",{"action":"bot_actor_send_album","files":[
                {"artifact":refs[0].model_dump()},{"artifact":None},{"artifact":refs[1].model_dump()}]}),
                ("edit",{"action":"bot_actor_edit_media","artifact":refs[2].model_dump()})):
            self.core.journal.begin(op,SCOPE_KEY,"fingerprint",intent)
            self.core.journal.finish(op,{"ok":False,"outcome":"outcome_unknown"})
        await self.stop()
        result=cleanup(self.state,stamp=STAMP,apply=True)
        self.assertTrue(result["ok"],result)
        self.assertTrue(all(store.paths(ref)[0].exists() for ref in refs[:3]))
        self.assertFalse(store.paths(refs[3])[0].exists())

    async def test_unresolved_rich_and_live_photo_keep_nested_artifacts(self):
        contents=(b"rich photo",b"live motion",b"unrelated")
        refs=[ArtifactRef(sha256=hashlib.sha256(raw).hexdigest(),size=len(raw)) for raw in contents]
        store=ArtifactStore(self.state,"a"*64)
        for ref,raw in zip(refs,contents):
            store.put(ref,0,raw)
            stamp=(STAMP-timedelta(days=100)).timestamp()
            os.utime(store.paths(ref)[0],(stamp,stamp))
        await self.core.sessions["alice"].identity("probe")
        for i,action in enumerate(("bot_actor_rich_send","bot_actor_live_photo_edit")):
            op="advanced-content-"+str(i)
            self.core.journal.begin(op,SCOPE_KEY,"fingerprint",{"action":action,
                "content_files":[{"artifact":refs[i].model_dump()},{"artifact":None}]})
            self.core.journal.finish(op,{"ok":False,"outcome":"outcome_unknown"})
        await self.stop()
        result=cleanup(self.state,stamp=STAMP,apply=True)
        self.assertTrue(result["ok"],result)
        self.assertTrue(all(store.paths(ref)[0].exists() for ref in refs[:2]))
        self.assertFalse(store.paths(refs[2])[0].exists())

    async def test_unknown_ack_observations_survive_epoch_rotation(self):
        await self.core.sessions["alice"].identity("probe")
        journal=self.core.journal
        keys=["1"*64,"2"*64,"3"*64]
        journal.capture_bot_updates(SCOPE_KEY,[
            {"kind":"message","update_key":key,"update_id":i,"related_peer_ids":[]}
            for i,key in enumerate(keys,1)])
        bot_id=journal.recorded_identity(SCOPE_KEY,verified=True)["bot_id"]
        operation=journal.bot_ack_plan(SCOPE_KEY,bot_id,keys[1:])["ack_operation_id"]
        journal.begin(operation,SCOPE_KEY,"fingerprint",{"action":"bot_actor_updates_ack","update_keys":keys[1:]})
        journal.progress(operation,{"stage":"bot_actor_queue_ack_intent","offset":4})
        journal.finish(operation,{"ok":False,"outcome":"outcome_unknown"})
        journal.begin("settled",SCOPE_KEY,"settled",{"action":"send"})
        journal.finish("settled",{"ok":True,"outcome":"confirmed"})
        with journal.db:
            journal.db.execute("UPDATE operations SET updated_at=?", (OLD,))
            journal.db.execute("UPDATE events SET observed_at=?", (OLD,))
        await self.stop()
        report=cleanup(self.state,stamp=STAMP,apply=True)
        self.assertTrue(report["ok"],report)
        self.assertEqual(report["result"]["events"],1)
        await self.restart()
        journal=self.core.journal
        self.assertIsNone(journal.bot_update(SCOPE_KEY,keys[0]))
        self.assertIsNotNone(journal.bot_update(SCOPE_KEY,keys[1]))
        self.assertEqual(journal.bot_ack_plan(SCOPE_KEY,bot_id,keys[1:]),{"ack_operation_id":operation})
        self.assertEqual(journal.bot_ack_plan(SCOPE_KEY,bot_id,keys[1:2]),{"ack_recovery_required":True})
        fresh=journal.bot_ack_plan(SCOPE_KEY,bot_id,["4"*64])["ack_operation_id"]
        self.assertTrue(fresh.startswith(report["result"]["new_id_prefix"]))
        journal.require_new_id(fresh)

    async def test_unresolved_rich_media_keeps_exact_artifact(self):
        contents=(b"scheduled",b"quick reply",b"suggestion",b"unrelated")
        refs=[ArtifactRef(sha256=hashlib.sha256(raw).hexdigest(),size=len(raw)) for raw in contents]
        store=ArtifactStore(self.state,"a"*64)
        for ref,raw in zip(refs,contents):
            store.put(ref,0,raw)
            stamp=(STAMP-timedelta(days=100)).timestamp()
            os.utime(store.paths(ref)[0],(stamp,stamp))
        await self.core.sessions["alice"].identity("probe")
        for i,action in enumerate(("scheduled_create_media","quick_reply_append_media","suggested_post_propose_media_free")):
            op="rich-"+str(i)
            self.core.journal.begin(op,SCOPE_KEY,"fingerprint",{"action":action,
                "content_sha256":refs[i].sha256,"content_size":refs[i].size})
            self.core.journal.finish(op,{"ok":False,"outcome":"outcome_unknown"})
        await self.stop()
        result=cleanup(self.state,stamp=STAMP,apply=True)
        self.assertTrue(result["ok"],result)
        self.assertTrue(all(store.paths(ref)[0].exists() for ref in refs[:3]))
        self.assertFalse(store.paths(refs[3])[0].exists())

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
