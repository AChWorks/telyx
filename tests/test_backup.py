# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from telyx.backup import create, verify, restore
from telyx.config import FileLease, TelyxError
from telyx.core import Core
from telyx.models import Scope
from telyx.operator_scenarios import ScenarioFiles
from telyx.recovery import Recovery
from telyx.retention import cleanup
from telyx.scenario import ScenarioRun, operation_id
from telyx.store import digest, encode
from fixture_core import config, private_write, FakeSession, SCOPE, send

DATA=b"synthetic backup media"
REF={"sha256":hashlib.sha256(DATA).hexdigest(),"size":len(DATA)}


class BackupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.state=self.root/"state"
        self.state.mkdir(mode=0o700)
        config(self.state)
        self.archive=self.root/"snapshot"
        self.core=None

    async def asyncTearDown(self):
        if self.core is not None:
            await self.core.close()
        self.temp.cleanup()

    async def start(self):
        self.core=Core(self.state,adapter=FakeSession)
        return self.core

    async def stop(self):
        if self.core is not None:
            await self.core.close()
            self.core=None

    def move_original(self,name="previous"):
        previous=self.root/name
        self.state.rename(previous)
        return previous

    async def call(self,method,**fields):
        return await self.core.dispatch(method,{**SCOPE,**fields})

    async def test_restore_identity_namespace_replay_and_recovery_chain(self):
        core=await self.start()
        # Artifact operations can precede remote identity binding. Preserve
        # the physical association even for initially unbound scopes.
        self.assertTrue((await self.call("artifact_put",artifact=REF,offset=0,
            content_base64=base64.b64encode(DATA).decode()))["ok"])
        req=Scope.model_validate(SCOPE)
        key=encode(["main","alice","probe"])
        namespace=core.artifact_namespace(req,key)
        original=await core.dispatch("send",send("confirmed"))
        self.assertTrue(original["ok"])
        core.sessions["alice"].failure=TimeoutError()
        uncertain=await core.dispatch("send",send("unknown"))
        self.assertEqual(uncertain["outcome"],"outcome_unknown")
        recovery=Recovery(self.state).remember("operation",**SCOPE,operation_id="unknown")
        recovery_name=recovery.relative_to(self.state)
        enrollment=Recovery(self.state).remember("enrollment",network="main",
                                                 session=str(self.state/"alice.session"),
                                                 api_file=str(self.state/"alice.json"))
        enrollment_name=enrollment.relative_to(self.state)
        # Mix relative and absolute in-root references.
        cfg=json.loads((self.state/"config.json").read_text())
        cfg["accounts"]["bob"]["api_file"]=str(self.state/"bob.json")
        cfg["accounts"]["bob"]["session_file"]=str(self.state/"bob.session")
        # Leave registry unchanged while the Core is active; the identical
        # resolved references are written only after closing the owner.
        plan={"run_id":"settled","steps":[{"id":"send","action":"send","scope":SCOPE,
                                               "args":{"text":"fixture"}}]}
        core.sessions["alice"].failure=None
        settled=await core.dispatch("scenario_run",plan)
        self.assertTrue(settled["ok"],settled)
        ScenarioFiles(self.state).retain_run(plan)
        await self.stop()
        private_write(self.state/"config.json",cfg)
        report=create(self.state,self.archive)
        self.assertTrue(report["result"]["self_contained"])
        self.assertEqual(verify(self.archive)["result"]["snapshot_id"],report["result"]["snapshot_id"])
        previous=self.move_original()
        self.state=self.root/"moved-state"
        restored=restore(self.state,self.archive)
        self.assertTrue(restored["result"]["layout_changed"])
        self.assertFalse(restored["result"]["provider_identity_verified"])
        self.assertNotEqual((self.state/"alice.session").stat().st_ino,(previous/"alice.session").stat().st_ino)
        core=await self.start()
        self.assertEqual(core.journal.db.execute("PRAGMA user_version").fetchone()[0],4)
        self.assertEqual(core.artifact_namespace(req,key),namespace)
        self.assertEqual((await self.call("artifact_info",artifact=REF))["result"]["status"],"complete")
        self.assertEqual(await core.dispatch("send",send("confirmed")),original)
        self.assertEqual(await core.dispatch("send",send("unknown")),uncertain)
        self.assertEqual(await core.dispatch("scenario_run",plan),settled)
        self.assertEqual(core.sessions["alice"].sent,[])
        self.assertTrue((self.state/recovery_name).exists())
        self.assertEqual(json.loads((self.state/enrollment_name).read_text()), {
            "kind":"enrollment","network":"main","session":str(self.state/"alice.session"),
            "api_file":str(self.state/"alice.json")})
        relocated_cfg=json.loads((self.state/"config.json").read_text())
        self.assertEqual(relocated_cfg["accounts"]["bob"]["api_file"],str(self.state/"bob.json"))
        self.assertEqual(relocated_cfg["accounts"]["bob"]["session_file"],str(self.state/"bob.session"))
        self.assertEqual(ScenarioFiles(self.state).original("settled"),plan)
        self.assertEqual((await core.dispatch("send",send("lost-newer")))["error"]["kind"],"history_unavailable")
        prefix=restored["result"]["new_id_prefix"]
        self.assertTrue((await core.dispatch("send",send(prefix+"new")) )["ok"])
        self.assertEqual(core.artifact_namespace(req,key),namespace)
        await self.stop()
        # A subsequent backup of the restored environment preserves the
        # original namespace anchor, not an accumulating alias chain.
        second=self.root/"second"
        create(self.state,second)
        self.move_original("first-restored")
        restore(self.state,second)
        core=await self.start()
        self.assertEqual(core.artifact_namespace(req,key),namespace)
        self.assertEqual((await self.call("artifact_info",artifact=REF))["result"]["status"],"complete")
        await self.stop()
        # An unrelated replacement cannot inherit the restored binding.
        (self.state/"alice.session").rename(self.state/"retired.session")
        (self.state/"alice.session").touch(mode=0o600)
        core=await self.start()
        result=await self.call("artifact_info",artifact=REF)
        self.assertEqual(result["error"]["kind"],"identity_configuration_changed")
        await core.sessions["alice"].identity("probe")
        self.assertNotEqual(core.artifact_namespace(req,key),namespace)
        self.assertEqual((await self.call("artifact_info",artifact=REF))["result"]["status"],"missing")

    async def test_committed_wal_and_incomplete_scenario(self):
        core=await self.start()
        await core.sessions["alice"].identity("probe")
        plan={"run_id":"interrupted","steps":[
            {"id":"one","action":"send","scope":SCOPE,"args":{"text":"one"}},
            {"id":"two","action":"send","scope":SCOPE,"args":{"text":"two"}}]}
        model=ScenarioRun.model_validate(plan)
        core.scenarios.store.reserve(model)
        core.scenarios.store.start_step(model.run_id,0,model.steps[0])
        first=operation_id(model.run_id,"one")
        self.assertTrue((await core.dispatch("send",send(first,text="one")))["ok"])
        await self.stop()
        # Keep committed data in WAL with the DB owner's connection open,
        # but no transaction or Telyx Core. Backup must consolidate WAL.
        path=self.state/"alice.session"
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.execute("CREATE TABLE fixture(id INTEGER)")
            db.execute("INSERT INTO fixture VALUES (42)")
            db.commit()
            for suffix in ("-wal","-shm"):
                Path(str(path)+suffix).chmod(0o600)
            self.assertGreater(Path(str(path)+"-wal").stat().st_size,0)
            create(self.state,self.archive)
            self.assertFalse((self.archive/"state/alice.session-wal").exists())
        self.move_original()
        result=restore(self.state,self.archive)
        self.assertEqual(result["result"]["interrupted_scenarios"],1)
        with closing(sqlite3.connect(self.state/"alice.session")) as db:
            self.assertEqual(db.execute("SELECT id FROM fixture").fetchall(),[(42,)])
        core=await self.start()
        retained=await core.dispatch("scenario_status",{"run_id":"interrupted"})
        self.assertEqual(retained["status"],"interrupted")
        self.assertEqual(retained["error"]["kind"],"restored_snapshot_requires_reconciliation")
        rejected=await core.dispatch("scenario_run",plan)
        self.assertEqual(rejected["error"]["kind"],"restored_snapshot_requires_reconciliation")
        self.assertEqual(core.sessions["alice"].sent,[])
        self.assertTrue((await core.dispatch("operation",{**SCOPE,"operation_id":first}))["ok"])

    async def test_fresh_registry_and_private_metadata(self):
        # Before initial Core startup there need not be a journal.
        api=self.state/"alice.json"
        os.utime(api,ns=(123456789000,123456789000))
        create(self.state,self.archive)
        # Transfer files through storage without exact mtime preservation.
        os.utime(self.archive/"state/alice.json",None)
        self.assertTrue(verify(self.archive)["ok"])
        self.move_original()
        result=restore(self.state,self.archive)
        self.assertTrue(result["ok"])
        self.assertEqual((self.state/"alice.json").stat().st_mtime_ns,123456789000)
        self.assertEqual((self.state/"alice.json").stat().st_mode&0o777,0o600)
        self.assertEqual(self.state.stat().st_mode&0o777,0o700)
        self.assertTrue((self.state/"journal.sqlite3").exists())
        core=await self.start()
        self.assertEqual(core.journal.replay_policy()["new_id_prefix"],result["result"]["new_id_prefix"])
        await self.stop()
        self.assertTrue(cleanup(self.state)["ok"])

    async def test_active_owners_and_no_overwrite(self):
        await self.start()
        with self.assertRaisesRegex(TelyxError,"session_owner_active"):
            create(self.state,self.archive)
        self.assertFalse(self.archive.exists())
        await self.stop()
        lease=FileLease(self.state/"alice.session")
        try:
            with self.assertRaisesRegex(TelyxError,"session_owner_active"):
                create(self.state,self.archive)
        finally:
            lease.close()
        create(self.state,self.archive)
        with self.assertRaisesRegex(TelyxError,"backup_destination_exists"):
            create(self.state,self.archive)
        with self.assertRaisesRegex(TelyxError,"backup_destination_exists"):
            restore(self.state,self.archive)
        with self.assertRaisesRegex(TelyxError,"backup_destination_inside_state"):
            restore(self.archive/"nested",self.archive)
        with self.assertRaisesRegex(TelyxError,"backup_destination_inside_state"):
            create(self.state,self.state/"nested")
        self.assertTrue((self.state/"config.json").exists())

    async def test_corruption_symlinks_and_failed_publication(self):
        create(self.state,self.archive)
        saved=(self.archive/"state/alice.json").read_bytes()
        (self.archive/"state/alice.json").write_bytes(saved+b"changed")
        with self.assertRaisesRegex(TelyxError,"backup_file_integrity_failed"):
            verify(self.archive)
        self.move_original()
        with self.assertRaisesRegex(TelyxError,"backup_file_integrity_failed"):
            restore(self.state,self.archive)
        self.assertFalse(self.state.exists())
        (self.archive/"state/alice.json").write_bytes(saved)
        (self.archive/"state/api.sock").touch(mode=0o600)
        with self.assertRaisesRegex(TelyxError,"backup_unexpected_state_entry"):
            verify(self.archive)
        (self.archive/"state/api.sock").unlink()
        (self.archive/"state/link").symlink_to(self.root/"previous")
        with self.assertRaisesRegex(TelyxError,"backup_unexpected_state_entry"):
            verify(self.archive)
        (self.archive/"state/link").unlink()
        # Failed final publication leaves neither a usable-looking partial
        # state nor a changed original archive.
        with patch("telyx.backup.publish_directory",side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                restore(self.state,self.archive)
        self.assertFalse(self.state.exists())
        self.assertEqual(list(self.root.glob(".telyx-restore-*")),[])
        self.assertTrue(verify(self.archive)["ok"])

    async def test_external_dependency_and_exact_private_content(self):
        external=self.root/"external"
        external.mkdir(mode=0o700)
        api=external/"api.json"
        private_write(api,{"api_id":1,"api_hash":"synthetic_external"})
        registry=json.loads((self.state/"config.json").read_text())
        registry["accounts"]["alice"]["api_file"]=str(api)
        private_write(self.state/"config.json",registry)
        create(self.state,self.archive)
        result=verify(self.archive)["result"]
        self.assertFalse(result["self_contained"])
        self.assertEqual(result["external_dependencies"],1)
        self.assertNotIn("synthetic_external",json.dumps(result))
        self.move_original()
        self.state=self.root/"relocated"
        saved=api.read_bytes()
        private_write(api,{"api_id":2,"api_hash":"different_fixture"})
        with self.assertRaisesRegex(TelyxError,"backup_external_dependency_changed"):
            restore(self.state,self.archive)
        self.assertFalse(self.state.exists())
        api.write_bytes(saved)
        self.assertTrue(restore(self.state,self.archive)["ok"])
        self.assertEqual(api.read_bytes(),saved)
        await self.start()

    async def test_retained_application_recovery_dependency(self):
        external=self.root/"external"
        external.mkdir(mode=0o700)
        api=external/"api.json"
        private_write(api,{"api_id":17,"api_hash":"synthetic-recovery"})
        record=Recovery(self.state).remember("enrollment",network="main",
            session=str(self.state/"alice.session"),api_file=str(api))
        legacy=Recovery(self.state).remember("enrollment",network="test",
            session=str(self.state/"bob.session"))
        original=api.read_bytes()
        self.assertEqual(create(self.state,self.archive)["result"]["external_dependencies"],1)
        self.assertFalse(verify(self.archive)["result"]["self_contained"])
        self.move_original()
        self.state=self.root/"relocated"
        private_write(api,{"api_id":18,"api_hash":"changed-synthetic"})
        with self.assertRaisesRegex(TelyxError,"backup_external_dependency_changed"):
            restore(self.state,self.archive)
        self.assertFalse(self.state.exists())
        api.write_bytes(original)
        self.assertTrue(restore(self.state,self.archive)["ok"])
        self.assertEqual(api.read_bytes(),original)
        rows={p.name:row for p,row in Recovery(self.state).records("enrollment")[0]}
        self.assertEqual(rows[record.name],{"kind":"enrollment","network":"main",
            "session":str(self.state/"alice.session"),"api_file":str(api)})
        self.assertEqual(rows[legacy.name],{"kind":"enrollment","network":"test",
            "session":str(self.state/"bob.session")})

    async def test_external_registry_alias_does_not_retarget_snapshot(self):
        external=self.root/"external"
        external.mkdir(mode=0o700)
        one=external/"one"
        two=external/"two"
        one.mkdir(mode=0o700)
        two.mkdir(mode=0o700)
        for folder,value in ((one,1),(two,2)):
            private_write(folder/"api.json",{"api_id":value,"api_hash":"synthetic"})
        alias=self.root/"alias"
        alias.symlink_to(one,target_is_directory=True)
        registry=json.loads((self.state/"config.json").read_text())
        registry["accounts"]["alice"]["api_file"]=str(alias/"api.json")
        registry["accounts"]["bob"]["api_file"]=str(two/"api.json")
        private_write(self.state/"config.json",registry)
        create(self.state,self.archive)
        alias.unlink()
        alias.symlink_to(two,target_is_directory=True)
        self.move_original()
        # Even if both files are valid captured dependencies, only the
        # originally associated file may be used for this account.
        restore(self.state,self.archive)
        core=await self.start()
        self.assertEqual(core.accounts["alice"].api.api_id,1)
        await self.stop()
        self.state=self.root/"relocated"
        restore(self.state,self.archive)
        core=await self.start()
        self.assertEqual(core.accounts["alice"].api.api_id,1)
        self.assertEqual(core.accounts["bob"].api.api_id,2)

    async def test_format_one_snapshot_remains_readable_and_recoverable(self):
        create(self.state,self.archive)
        path=self.archive/"manifest.json"
        data=json.loads(path.read_text())
        data.pop("registry_paths")
        data["format"]=1
        data["snapshot_id"]=digest({k:v for k,v in data.items() if k!="snapshot_id"})
        private_write(path,data)
        self.assertEqual(verify(self.archive)["result"]["format"],1)
        self.move_original()
        self.assertTrue(restore(self.state,self.archive)["ok"])
        await self.start()

    async def test_external_session_owner_and_rebinding(self):
        external=self.root/"external"
        external.mkdir(mode=0o700)
        session=external/"outside.session"
        (self.state/"alice.session").rename(session)
        registry=json.loads((self.state/"config.json").read_text())
        registry["accounts"]["alice"]["session_file"]=str(session)
        private_write(self.state/"config.json",registry)
        await self.start()
        original=await self.core.dispatch("send",send("external"))
        await self.stop()
        create(self.state,self.archive)
        self.move_original()
        lease=FileLease(session)
        try:
            with self.assertRaisesRegex(TelyxError,"session_owner_active"):
                restore(self.state,self.archive)
        finally:
            lease.close()
        # An owner-restored byte-identical external session is a new inode.
        session.rename(external/"old.session")
        session.write_bytes((external/"old.session").read_bytes())
        session.chmod(0o600)
        result=restore(self.state,self.archive)
        self.assertTrue(result["ok"])
        await self.start()
        self.assertEqual(await self.core.dispatch("send",send("external")),original)
        self.assertEqual(self.core.sessions["alice"].sent,[])

    async def test_cli_entrypoint_and_no_delegated_backup_surface(self):
        import asyncio,sys
        from telyx.surface import PUBLIC_METHODS
        self.assertNotIn("backup",PUBLIC_METHODS)
        async def cli(action):
            process=await asyncio.create_subprocess_exec(sys.executable,"-m","telyx.cli","--state",
                str(self.state),"backup",action,str(self.archive),stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
            stdout,stderr=await process.communicate()
            self.assertEqual(process.returncode,0,stderr)
            self.assertNotIn(b"synthetic",stdout)
            return json.loads(stdout)["result"]
        first=await cli("create")
        self.move_original()
        self.state=self.root/"relocated-cli"
        checked=await cli("verify")
        self.assertEqual(checked["snapshot_id"],first["snapshot_id"])
        restored=await cli("restore")
        self.assertEqual(restored["restored_journal_schema"],4)
        self.assertTrue(restored["layout_changed"])
        self.assertTrue(restored["reacquire_event_checkpoints"])
        self.assertFalse(restored["services_started"])
        await self.start()

    async def test_relocate_tunnel_settings_without_activating_services(self):
        tunnel=self.state/"tunnel"
        tunnel.mkdir(mode=0o700)
        client=tunnel/"tunnel-client"
        client.write_bytes(b"synthetic executable")
        client.chmod(0o700)
        key=tunnel/("key-"+"a"*32)
        key.write_text("synthetic credential")
        key.chmod(0o600)
        private_write(tunnel/"settings.json",{"tunnel_id":"fixture","key_file":key.name,
                                             "client":str(client)})
        create(self.state,self.archive)
        original=self.move_original()
        self.state=self.root/"relocated"
        result=restore(self.state,self.archive)["result"]
        self.assertFalse(result["services_started"])
        settings=json.loads((self.state/"tunnel/settings.json").read_text())
        self.assertEqual(settings["client"],str(self.state/"tunnel/tunnel-client"))
        self.assertEqual(settings["key_file"],key.name)
        self.assertEqual((self.state/"tunnel/tunnel-client").stat().st_mode&0o777,0o700)
        self.assertEqual(json.loads((original/"tunnel/settings.json").read_text())["client"],str(client))

    async def test_pending_supervisor_transaction_requires_reconciliation_for_relocation(self):
        tunnel=self.state/"tunnel"
        tunnel.mkdir(mode=0o700)
        private_write(tunnel/"update.json",{"active":[True,False],"enabled":[True,False]})
        create(self.state,self.archive)
        new=self.root/"relocated"
        with self.assertRaisesRegex(TelyxError,"backup_tunnel_reconciliation_required"):
            restore(new,self.archive)
        self.assertFalse(new.exists())
        self.assertTrue(verify(self.archive)["ok"])
        self.move_original()
        self.assertTrue(restore(self.state,self.archive)["ok"])

    async def test_invalid_artifact_prevents_misleading_snapshot(self):
        await self.start()
        self.assertTrue((await self.call("artifact_put",artifact=REF,offset=0,
            content_base64=base64.b64encode(DATA).decode()))["ok"])
        await self.stop()
        file=next((self.state/"artifacts").glob("*/*"))
        file.write_bytes(b"corrupt")
        with self.assertRaisesRegex(TelyxError,"backup_artifact_integrity_failed"):
            create(self.state,self.archive)
        self.assertFalse(self.archive.exists())
        self.assertEqual(list(self.root.glob(".telyx-backup-*")),[])

    async def test_unbound_partial_artifact_preserved(self):
        await self.start()
        self.assertTrue((await self.call("artifact_put",artifact=REF,offset=0,
            content_base64=base64.b64encode(DATA[:5]).decode()))["ok"])
        await self.stop()
        create(self.state,self.archive)
        self.move_original()
        restore(self.state,self.archive)
        await self.start()
        self.assertEqual((await self.call("artifact_info",artifact=REF))["result"]["received"],5)
        result=await self.call("artifact_put",artifact=REF,offset=5,
            content_base64=base64.b64encode(DATA[5:]).decode())
        self.assertEqual(result["result"]["status"],"complete")
