# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Explicit, offline retention with atomic replay and event-cursor boundaries."""
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from uuid import uuid4

from .artifacts import ArtifactRef, ArtifactStore, NAME
from .config import FileLease, RetentionConfig, TelyxError, load_config, private_stat
from .models import DURABLE_OPERATIONS, FILE_MUTATIONS
from .peers import identity_peer
from .scenario import operation_id
from .store import encode, digest, OUTGOING_SINGLE_ACTIONS, OUTGOING_MULTI_ACTIONS
from .recovery import Recovery


def cutoff(stamp, days):
    if days is None:
        return None
    try:
        return (stamp - timedelta(days=days)).isoformat()
    except OverflowError:
        # A lifetime longer than the representable calendar cannot expire data.
        return datetime.min.replace(tzinfo=timezone.utc).isoformat()


def plan_journal(db, policy, stamp):
    """Plan from a single offline snapshot. Unknown outcomes are not settled."""
    ops = dict(db.execute("SELECT id,outcome FROM operations"))
    runs = db.execute("SELECT id,status FROM scenario_runs").fetchall()
    steps = {}
    for run_id, step_id, action, missing, completion, outcome in db.execute("""
            SELECT run_id,step_id,action,record IS NULL,
                   json_extract(record,'$.completed_at'),json_extract(record,'$.response.outcome')
            FROM scenario_steps ORDER BY run_id,position
        """):
        steps.setdefault(run_id, []).append((step_id, action, missing, completion, outcome))
    run_cutoff = cutoff(stamp, policy.scenarios_days)
    expired_runs, protected_ops = [], set()
    unresolved_runs = 0
    for run_id, status in runs:
        records = steps.get(run_id, [])
        linked = {operation_id(run_id, step_id) for step_id, action, *_ in records
                  if action in DURABLE_OPERATIONS}
        unsettled = (status not in ("passed", "failed", "cancelled")
                     or any(record[2] for record in records)
                     or any(ops[op] not in ("confirmed", "provider_rejected", "not_submitted")
                            for op in linked if op in ops)
                     or any(record[4] in ("pending", "outcome_unknown", "local_effect_unknown") for record in records))
        # Parallel plan positions do not imply completion order. Retire
        # from the latest known completion only when every record has one.
        # created_at is not a completion time.
        completion = None
        if (not unsettled and run_cutoff is not None and records
                and all(r[3] is not None for r in records)):
            completion = max(datetime.fromisoformat(r[3]) for r in records)
        if completion is not None and completion < datetime.fromisoformat(run_cutoff):
            expired_runs.append(run_id)
        else:
            protected_ops.update(linked)
        unresolved_runs += int(unsettled)
    op_cutoff = cutoff(stamp, policy.operations_days)
    expired_ops = [(op, scope) for op, scope, updated in db.execute(
        "SELECT id,scope,updated_at FROM operations WHERE outcome IN ('confirmed','provider_rejected','not_submitted')")
        if op_cutoff is not None and op not in protected_ops
        and datetime.fromisoformat(updated) < datetime.fromisoformat(op_cutoff)]
    # Retain all observations while any run is resumable/uncertain: the full
    # remaining scenario plan is caller-owned and may reference old cursors.
    event_cutoff = cutoff(stamp, policy.events_days)
    floors = []
    if event_cutoff is not None and not unresolved_runs:
        # Remove only a contiguous prefix in each scope, even if wall-clock
        # timestamps moved backwards. A stale cursor must never imply no match.
        floors = db.execute("""
            SELECT e.scope, MAX(e.seq) FROM events e
            LEFT JOIN (SELECT scope,MIN(seq) AS first_kept FROM events
                       WHERE julianday(observed_at)>=julianday(?)
                          OR julianday(observed_at) IS NULL GROUP BY scope) k
                ON k.scope=e.scope
            WHERE julianday(e.observed_at)<julianday(?)
                AND (k.first_kept IS NULL OR e.seq<k.first_kept)
            GROUP BY e.scope
        """, (event_cutoff, event_cutoff)).fetchall()
    if floors:
        # Preserve exact observations needed to reconcile unsettled effects.
        protected={}
        for scope,identity,raw in db.execute("""
            SELECT scope,identity,intent FROM operations
            WHERE outcome NOT IN ('confirmed','provider_rejected','not_submitted')
        """):
            intent=json.loads(raw) if raw else {}
            keys=list(intent.get("update_keys",[]))
            keys.extend(intent[k] for k in ("update_key","source_update_key","direct_messages_update_key") if intent.get(k))
            for key in keys:
                seq=db.execute("""
                    SELECT MIN(seq) FROM events
                    WHERE scope=? AND identity=? AND json_extract(payload,'$.kind')='bot_update'
                      AND json_extract(payload,'$.update_key')=?
                """,(scope,identity,key)).fetchone()[0]
                if seq is not None:
                    protected[scope]=min(seq,protected.get(scope,seq))
        safe_floors=[]
        for scope,seq in floors:
            if scope in protected and seq>=protected[scope]:
                seq=db.execute("SELECT MAX(seq) FROM events WHERE scope=? AND seq<?",
                               (scope,protected[scope])).fetchone()[0]
            if seq is not None:
                safe_floors.append((scope,seq))
        floors=safe_floors
    peer_cutoff = cutoff(stamp, policy.message_peers_days)
    peers = []
    if peer_cutoff is not None and not unresolved_runs:
        peers = db.execute("""
            SELECT network,account,user_id,message_id FROM message_peer_activity
            WHERE julianday(seen_at)<julianday(?)
        """, (peer_cutoff,)).fetchall()
    # Preserve referenced bytes of unresolved media operations; an unknown
    # historical intent cannot establish that no artifact is needed.
    protected_artifacts = set()
    hold_artifacts = bool(unresolved_runs)
    for raw_intent, raw_response in db.execute(
            "SELECT intent,response FROM operations WHERE outcome NOT IN ('confirmed','provider_rejected','not_submitted')"):
        intent = json.loads(raw_intent) if raw_intent else None
        if not intent:
            hold_artifacts = True
        elif intent.get("action") in ("operator_contacts_export", "operator_contacts_export_abort"):
            # A private export may already have sealed its data even when
            # native finalization or the terminal journal write was lost.
            progress = (json.loads(raw_response).get("progress") or {})
            if progress.get("artifact") is not None:
                protected_artifacts.add(ArtifactRef.model_validate(progress["artifact"]).name)
        elif "content_files" in intent:
            files=intent["content_files"]
            if not isinstance(files,list):
                hold_artifacts=True
                continue
            for item in files:
                if not isinstance(item,dict) or "artifact" not in item:
                    hold_artifacts=True
                elif item["artifact"] is not None:
                    protected_artifacts.add(ArtifactRef.model_validate(item["artifact"]).name)
        elif intent.get("action") in FILE_MUTATIONS:
            for item in intent.get("files", [intent]):
                sha, size = item.get("content_sha256"), item.get("content_size")
                if not isinstance(sha, str) or type(size) is not int:
                    hold_artifacts = True
                    continue
                protected_artifacts.add(ArtifactRef(sha256=sha, size=size).name)
        elif intent.get("action") in ("bot_actor_send_media","bot_actor_edit_media","bot_actor_send_album"):
            files=intent.get("files") if intent["action"]=="bot_actor_send_album" else [intent]
            if not isinstance(files,list) or not files:
                hold_artifacts=True
                continue
            for item in files:
                if not isinstance(item,dict) or "artifact" not in item:
                    hold_artifacts=True
                elif item["artifact"] is not None:
                    protected_artifacts.add(ArtifactRef.model_validate(item["artifact"]).name)
        elif intent.get("action") == "bot_configure" and intent.get("setting") in (
                "webhook", "profile_photo"):
            if "artifact" not in intent:
                # Older configuration intents contain only a value digest;
                # do not infer that the unresolved effect had no upload.
                hold_artifacts = True
            elif intent["artifact"] is not None:
                protected_artifacts.add(ArtifactRef.model_validate(intent["artifact"]).name)
    return expired_ops, expired_runs, floors, peers, protected_artifacts, hold_artifacts, unresolved_runs


def artifact_plan(state, policy, stamp, protected, hold):
    threshold = cutoff(stamp, policy.artifacts_days)
    root = state / "artifacts"
    if hold or threshold is None or (not root.exists() and not root.is_symlink()):
        return []
    private_stat(root, directory=True)
    result = []
    for folder in root.iterdir():
        # Only canonical scope-hash directories and generated artifact names.
        if len(folder.name) != 64 or any(c not in "0123456789abcdef" for c in folder.name):
            continue
        private_stat(folder, directory=True)
        store = ArtifactStore(state, folder.name)
        for path in folder.iterdir():
            match = NAME.fullmatch(path.name)
            if match is None:
                continue
            ref = ArtifactRef(sha256=match[1], size=int(match[2]))
            if ref.name in protected:
                continue
            info = private_stat(path)
            # Use each exact file, not a compound delete that could erase a
            # newer sealed/partial sibling.
            if datetime.fromtimestamp(info.st_mtime, timezone.utc) < datetime.fromisoformat(threshold):
                result.append((store, path, info.st_size))
    return result


def preserve_ownership(db, row, deleted_messages):
    """Minimal live authorization evidence, not historical content/replay."""
    _, scope, raw_identity, raw_intent, raw_response, outcome, _ = row
    if outcome != "confirmed" or raw_identity is None or raw_intent is None:
        return
    identity, intent, response = json.loads(raw_identity), json.loads(raw_intent), json.loads(raw_response)
    peer = identity_peer(identity)
    if type(peer) is not int or peer >= 0:
        return
    action = intent.get("action")
    result = response.get("result")
    if not isinstance(result, dict):
        return
    if action in OUTGOING_MULTI_ACTIONS:
        messages = result.get("messages", [])
    elif action in OUTGOING_SINGLE_ACTIONS or (
            action == "click" and result.get("button_action") == "reply_text"):
        messages = [result]
    else:
        return
    for message in messages:
        if not isinstance(message, dict) or message.get("outgoing") is not True:
            continue
        message_id = message.get("message_id")
        if type(message_id) is not int or message_id <= 0:
            continue
        if (scope, raw_identity, message_id) in deleted_messages:
            continue
        db.execute("INSERT OR IGNORE INTO owned_messages VALUES (?,?,?)",
                   (scope, raw_identity, message_id))


def cleanup(state, *, apply=False, stamp=None, expected_preview=None):
    """Local operator only; never start a Telegram session or touch credentials."""
    stamp = stamp or datetime.now(timezone.utc)
    lease = FileLease(state / "core.lock", create=True)
    db = None
    try:
        policy = load_config(state / "config.json").retention or RetentionConfig()
        path = state / "journal.sqlite3"
        private_stat(path)
        db = sqlite3.connect(path.as_uri() + ("?mode=rw" if apply else "?mode=ro"), uri=True)
        # Require the installed Core to have initialized the additive schema.
        # A preview does not migrate, recover, or delete anything.
        if apply:
            db.execute("PRAGMA synchronous=FULL")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if version not in (1, 2, 3, 4) or not {
            "scenario_runs", "scenario_steps", "scenario_hook_bindings", "retention_epoch",
            "event_floors", "message_peer_activity", "owned_messages"
        }.issubset(tables):
            raise TelyxError("retention_initialization_required")
        expired_ops, runs, floors, peers, protected, hold, unresolved = plan_journal(db, policy, stamp)
        artifacts = artifact_plan(state, policy, stamp, protected, hold)
        event_count = sum(db.execute("SELECT count(*) FROM events WHERE scope=? AND seq<=?",
                                      (scope, seq)).fetchone()[0] for scope, seq in floors)
        # Only locators whose exact settled journal evidence is being retired
        # are removed; unknown/enrollment or malformed locators stay untouched.
        expired_by_id = dict(expired_ops)
        expired_runs = set(runs)
        recovery = Recovery(state)
        entries, invalid_locators = recovery.records()
        locators = [path for path, record in entries if
                    (record["kind"] == "scenario" and record["run_id"] in expired_runs) or
                    (record["kind"] == "operation" and
                     expired_by_id.get(record["operation_id"]) ==
                     encode([record["network"], record["account"], record["target"]]))]
        report = {"recovery_locators": len(locators), "unreadable_locators": invalid_locators,
                  "operations": len(expired_ops), "scenarios": len(runs), "events": event_count,
                  "message_peer_groups": len(peers), "artifact_files": len(artifacts),
                  "artifact_bytes": sum(size for _, _, size in artifacts),
                  "unresolved_scenarios": unresolved, "artifact_cleanup_held": hold,
                  "replay_generation_will_change": bool(expired_ops or runs),
                  "policy": policy.model_dump(), "applied": apply}
        report["preview_id"] = digest([
            policy.model_dump(), sorted(expired_ops), sorted(runs), sorted(floors),
            sorted(peers), sorted((str(path), size) for _, path, size in artifacts),
            sorted(str(path) for path in locators), event_count, unresolved, hold])
        if not apply:
            return {"ok": True, "result": report}
        if expected_preview is not None and report["preview_id"] != expected_preview:
            raise TelyxError("retention_preview_changed")
        removed_locators = 0
        # Retire only locators with exact settled evidence, while that evidence
        # still exists. A failed unlink remains eligible on the next attempt;
        # never strand a locator by deleting its identifying journal row first.
        try:
            for path in locators:
                recovery.forget(path)
                removed_locators += 1
        except (OSError, TelyxError) as exc:
            report.update(operations=0, scenarios=0, events=0,
                          message_peer_groups=0, artifact_files=0, artifact_bytes=0,
                          recovery_locators=removed_locators, journal_applied=False,
                          storage_reclamation="incomplete")
            return {"ok": False, "result": report,
                    "error": {"kind": "retention_cleanup_incomplete", "error_type": type(exc).__name__}}
        with db:
            # All evidence removals and the replay/cursor boundary commit together.
            if expired_ops or runs:
                prefix = "epoch:" + uuid4().hex + ":"
                db.execute("INSERT OR REPLACE INTO retention_epoch VALUES (1,?)", (prefix,))
                report["new_id_prefix"] = prefix
            if expired_ops:
                # Evaluate confirmed deletions once against the same
                # pre-retirement snapshot. Per-message queries repeatedly
                # scanned retained operations in busy group/channel scopes.
                deleted_messages = set(db.execute("""
                    SELECT scope,identity,json_extract(intent,'$.message_id')
                    FROM operations WHERE outcome='confirmed'
                    AND json_extract(intent,'$.action')='delete_message'
                """))
                for op_id, _ in expired_ops:
                    row = db.execute(
                        "SELECT id,scope,identity,intent,response,outcome,updated_at FROM operations WHERE id=?",
                        (op_id,)).fetchone()
                    preserve_ownership(db, row, deleted_messages)
            db.executemany("DELETE FROM operations WHERE id=?", [(row[0],) for row in expired_ops])
            for run_id in runs:
                db.execute("DELETE FROM scenario_steps WHERE run_id=?", (run_id,))
                db.execute("DELETE FROM scenario_hook_bindings WHERE run_id=?", (run_id,))
                db.execute("DELETE FROM scenario_runs WHERE id=?", (run_id,))
            for scope, seq in floors:
                db.execute("""
                    INSERT INTO event_floors VALUES (?,?)
                    ON CONFLICT(scope) DO UPDATE SET seq=MAX(seq,excluded.seq)
                """, (scope, seq))
                db.execute("DELETE FROM events WHERE scope=? AND seq<=?", (scope, seq))
            for group in peers:
                # Keep/remove a whole collision group; never turn ambiguous
                # old associations into a false positive by removing one peer.
                db.execute("DELETE FROM message_peers WHERE network=? AND account=? AND user_id=? AND message_id=?", group)
                db.execute("DELETE FROM message_peer_activity WHERE network=? AND account=? AND user_id=? AND message_id=?", group)
            if expired_ops or runs or floors or peers:
                # Older binaries must not ignore the replay/cursor boundary.
                db.execute("PRAGMA user_version=" + str(max(version, 2)))
        report["journal_applied"] = True
        removed, removed_bytes = 0, 0
        from .artifacts import sync_dir
        try:
            for store, path, size in artifacts:
                private_stat(path)
                path.unlink()
                removed += 1
                removed_bytes += size
                sync_dir(store.root)
            # Reclaim any outstanding free pages and WAL even when a prior
            # invocation already committed retirement before reclamation failed.
            if expired_ops or runs or floors or peers or db.execute(
                    "PRAGMA freelist_count").fetchone()[0]:
                db.execute("VACUUM")
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise TelyxError("journal_checkpoint_busy")
        except (OSError, sqlite3.Error, TelyxError) as exc:
            # Journal commit may already be durable; report partial completion.
            report.update(artifact_files=removed, artifact_bytes=removed_bytes,
                          recovery_locators=removed_locators, storage_reclamation="incomplete")
            return {"ok": False, "result": report,
                    "error": {"kind": "retention_cleanup_incomplete", "error_type": type(exc).__name__}}
        report.update(artifact_files=removed, artifact_bytes=removed_bytes,
                      storage_reclamation="completed")
        return {"ok": True, "result": report}
    finally:
        if db is not None:
            db.close()
        lease.close()
