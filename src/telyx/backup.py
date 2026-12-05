# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Operator-owned, offline private state snapshots and layout-aware recovery."""
from __future__ import annotations

from contextlib import ExitStack, closing
from datetime import datetime, timezone
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import stat
import tempfile
from uuid import uuid4

from .artifacts import BUFFER, NAME, opened
from .config import (FileLease, TelyxError, atomic_write, load_accounts, load_backend_hooks,
                     load_config, private_stat, read_private_json, registry_bytes, state_directory)
from .core import session_binding_key
from .lifecycle import token_stage_path
from .diagnostic import exception_details
from .surface import runtime_identity
from .recovery import sync_directory
from .scenario import ScenarioStore
from .store import Journal, binding_scope, digest, encode

FORMAT=2
MANIFEST="manifest.json"
PAYLOAD="state"
LOCKS={"core.lock","mcp.lock","tunnel/manager.lock","scenario-plans/.plans.lock"}
SOCKETS={"api.sock","operator.sock","mcp.sock","webhook.sock"}
SIDECARS=("-wal","-shm","-journal")


def present(path):
    return path.exists() or path.is_symlink()


def absolute(path):
    return Path(path).expanduser().absolute()


def canonical_destination(path):
    path=absolute(path)
    if present(path):
        raise TelyxError("backup_destination_exists")
    parent=path.parent.resolve(strict=True)
    return parent/path.name


def relative_name(value):
    if not isinstance(value,str) or not value:
        raise TelyxError("backup_manifest_invalid")
    p=PurePosixPath(value)
    if p.is_absolute() or p.as_posix()!=value or any(part in ("",".","..") for part in p.parts) or not p.parts:
        raise TelyxError("backup_manifest_invalid")
    return p


def regular_signature(info):
    return [info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns]


def file_record(path, *, copy_to=None, metadata=None):
    # Stream only the selected private file, never print its content or path.
    checksum=hashlib.sha256()
    with opened(path) as source:
        before=private_stat(path)
        if regular_signature(os.fstat(source.fileno()))!=regular_signature(before):
            raise TelyxError("backup_source_changed")
        if copy_to is None:
            while chunk:=source.read(BUFFER):
                checksum.update(chunk)
        else:
            fd=os.open(copy_to,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_CLOEXEC,0o600)
            with os.fdopen(fd,"wb") as output:
                while chunk:=source.read(BUFFER):
                    checksum.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fchmod(output.fileno(),metadata["mode"] if metadata is not None else stat.S_IMODE(before.st_mode)&0o700)
                os.utime(output.fileno(),ns=(before.st_atime_ns,
                    metadata["mtime_ns"] if metadata is not None else before.st_mtime_ns))
                os.fsync(output.fileno())
        after=private_stat(path)
        if regular_signature(before)!=regular_signature(after):
            raise TelyxError("backup_source_changed")
    return {"sha256":checksum.hexdigest(),"size":before.st_size,
            "mode":stat.S_IMODE(before.st_mode)&0o700,"mtime_ns":before.st_mtime_ns}


def check_sqlite(connection):
    try:
        valid=connection.execute("PRAGMA quick_check").fetchall()==[("ok",)]
    except sqlite3.Error as exc:
        raise TelyxError("backup_sqlite_integrity_failed",**exception_details(exc)) from None
    if not valid:
        raise TelyxError("backup_sqlite_integrity_failed")


def snapshot_sqlite(source,destination):
    # SQLite's backup API consolidates committed WAL pages; copying a
    # database and its WAL independently is not a consistent snapshot.
    info=private_stat(source)
    for suffix in SIDECARS:
        sidecar=Path(str(source)+suffix)
        if present(sidecar):
            private_stat(sidecar)
    fd=os.open(destination,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_CLOEXEC,0o600)
    os.close(fd)
    try:
        with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True)) as src, closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
            check_sqlite(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            dst.commit()
    except sqlite3.Error as exc:
        raise TelyxError("backup_sqlite_snapshot_failed",**exception_details(exc)) from None
    os.chmod(destination,stat.S_IMODE(info.st_mode)&0o700)
    os.utime(destination,ns=(info.st_atime_ns,info.st_mtime_ns))
    with opened(destination) as stream:
        os.fsync(stream.fileno())
    return file_record(destination)


def source_paths(state,config):
    """Resolve exact configured references; external publishers stay external."""
    accounts=load_accounts(state,config)
    hooks=load_backend_hooks(state,config)
    paths=set()
    references={}
    sessions={}
    for alias,account in accounts.items():
        declared=config.accounts[alias]
        sessions[alias]=account.session
        paths.add(account.session)
        references[declared.session_file]=str(account.session)
        api=(state/Path(declared.api_file).expanduser()).resolve(strict=True)
        paths.add(api)
        references[declared.api_file]=str(api)
        for target_alias,target in account.targets.items():
            for name in ("token_file","webhook_secret_file"):
                value=getattr(target,name)
                if value is not None:
                    paths.add(Path(value))
                    references[getattr(declared.targets[target_alias],name)]=value
    for alias,hook in hooks.items():
        references[config.backend_hooks[alias].path]=hook.path
    # Enrollment recovery and unresolved lifecycle credentials can refer
    # to files no longer selected by the current registry. Do not lose them.
    from .recovery import Recovery
    for _,row in Recovery(state).records("enrollment")[0]:
        for key in ("session", "api_file"):
            if key in row:
                path=Path(row[key])
                if path.is_absolute():
                    paths.add(path)
    journal=state/"journal.sqlite3"
    if present(journal):
        private_stat(journal)
        with closing(sqlite3.connect(journal.as_uri()+"?mode=ro",uri=True)) as db:
            columns={r[1] for r in db.execute("PRAGMA table_info(operations)")}
            if "intent" in columns:
                for raw, in db.execute("SELECT intent FROM operations WHERE outcome NOT IN ('confirmed','provider_rejected','not_submitted') AND intent IS NOT NULL"):
                    intent=json.loads(raw)
                    for value in [*(intent.get("credential") or {}).values(),intent.get("webhook_secret_reference")]:
                        if isinstance(value,str) and Path(value).is_absolute():
                            paths.add(Path(value))
    external={p for p in paths if not p.is_relative_to(state)}
    # External backend hook files are mutable product-owned evidence, not
    # authoritative Telyx credentials or state.
    return accounts,sessions,external,len([h for h in hooks.values() if not Path(h.path).is_relative_to(state)]),references


def inventory(root, *, sealed=False):
    dirs=[]
    files={}
    def visit(directory):
        private_stat(directory,directory=True)
        for path in sorted(directory.iterdir()):
            rel=path.relative_to(root).as_posix()
            info=path.lstat()
            if rel in LOCKS or rel in SOCKETS:
                if sealed:
                    raise TelyxError("backup_unexpected_state_entry")
                if rel in LOCKS:
                    private_stat(path)
                elif not stat.S_ISSOCK(info.st_mode) or info.st_uid!=os.getuid():
                    raise TelyxError("backup_unexpected_state_entry")
                continue
            if stat.S_ISDIR(info.st_mode):
                private_stat(path,directory=True)
                dirs.append(rel)
                visit(path)
            elif stat.S_ISREG(info.st_mode):
                private_stat(path)
                files[rel]=regular_signature(info)
            else:
                # Never follow symlinks, devices or arbitrary special files.
                raise TelyxError("backup_unexpected_state_entry")
    visit(root)
    databases={name for name in files if name=="journal.sqlite3" or name.endswith(".session")}
    sidecars={}
    for name in databases:
        for suffix in SIDECARS:
            value=files.pop(name+suffix,None)
            if value is not None:
                if sealed:
                    raise TelyxError("backup_unexpected_state_entry")
                if suffix!="-shm" and value[2]:
                    sidecars[name+suffix]=value
    return sorted(dirs),files,databases,sidecars


def external_records(paths):
    # References outside the chosen state root are explicit dependencies.
    # Do not copy or write external credentials behind the operator's back.
    records={}
    for path in sorted(paths):
        records[str(path)]=file_record(path) if present(path) else None
        if path.suffix==".session":
            for suffix in SIDECARS:
                sidecar=Path(str(path)+suffix)
                if suffix!="-shm":
                    records[str(sidecar)]=file_record(sidecar) if present(sidecar) else None
    return records


def publish_directory(stage,destination):
    # Linux renameat2 publishes the complete directory atomically without
    # replacing even an empty destination created by another process.
    libc=ctypes.CDLL(None,use_errno=True)
    rename=getattr(libc,"renameat2",None)
    if rename is None:
        raise TelyxError("backup_atomic_publish_unavailable")
    rename.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
    rename.restype=ctypes.c_int
    if rename(-100,os.fsencode(stage),-100,os.fsencode(destination),1)!=0:
        number=ctypes.get_errno()
        if number==errno.EEXIST:
            raise TelyxError("backup_destination_exists")
        raise OSError(number,os.strerror(number))
    try:
        sync_directory(destination.parent)
    except OSError as exc:
        raise TelyxError("backup_publish_unconfirmed",**exception_details(exc)) from None


def summary(manifest):
    return {"format":manifest["format"],"snapshot_id":manifest["snapshot_id"],
            "created_at":manifest["created_at"],"files":len(manifest["files"]),
            "directories":len(manifest["directories"]),"bytes":sum(r["size"] for r in manifest["files"].values()),
            "accounts":len(manifest["sessions"]),
            "external_dependencies":len(manifest["external"]),
            "external_backend_hooks":manifest["external_backend_hooks"],
            "self_contained":not manifest["external"] and not manifest["external_backend_hooks"],
            "runtime":manifest["runtime"],"journal_schema":manifest["journal_schema"],
            "basis":"private_offline_state_snapshot"}


def create(state,destination):
    state=state_directory(state)
    destination=canonical_destination(destination)
    if destination.is_relative_to(state):
        raise TelyxError("backup_destination_inside_state")
    with ExitStack() as stack:
        def lock(path, *, create=False):
            lease=FileLease(path,create=create)
            stack.callback(lease.close)
            return lease
        lock(state/"core.lock",create=True)
        lock(state/"mcp.lock",create=True)
        for relative in ("tunnel/manager.lock","scenario-plans/.plans.lock"):
            path=state/relative
            if present(path.parent):
                private_stat(path.parent,directory=True)
                lock(path,create=True)
        config=load_config(state/"config.json")
        accounts,sessions,external,external_hooks,references=source_paths(state,config)
        dirs,files,databases,sidecars=inventory(state)
        # Retained enrollment sessions are also owned via their actual file.
        session_paths={state/name for name in databases if name.endswith(".session")}
        session_paths.update(sessions.values())
        session_paths.update(path for path in external if path.suffix==".session" and present(path))
        seen=set()
        for path in sorted(session_paths):
            info=private_stat(path)
            inode=(info.st_dev,info.st_ino)
            if inode not in seen:
                lease=lock(path)
                seen.add(inode)
                if regular_signature(os.fstat(lease.fd))!=regular_signature(info):
                    raise TelyxError("backup_source_changed")
        baseline=inventory(state)
        if baseline!=(dirs,files,databases,sidecars):
            raise TelyxError("backup_source_changed")
        external_before=external_records(external)
        stage=Path(tempfile.mkdtemp(prefix=".telyx-backup-",dir=destination.parent))
        try:
            payload=stage/PAYLOAD
            payload.mkdir(mode=0o700)
            for directory in sorted(dirs,key=lambda p:(len(PurePosixPath(p).parts),p)):
                (payload/directory).mkdir(mode=0o700)
            copied={}
            for name in sorted(files):
                source=state/name
                out=payload/name
                copied[name]=snapshot_sqlite(source,out) if name in databases else file_record(source,copy_to=out)
                verify_artifact(name,copied[name])
            session_map={}
            for alias,path in sessions.items():
                info=private_stat(path)
                session_map[alias]={"path":str(path),"network":accounts[alias].network,
                    "file_key":session_binding_key(path,(info.st_dev,info.st_ino))}
            if (inventory(state)!=baseline or external_records(external)!=external_before
                    or source_paths(state,config)[4]!=references):
                raise TelyxError("backup_source_changed")
            journal_schema=None
            if "journal.sqlite3" in databases:
                with closing(sqlite3.connect((payload/"journal.sqlite3").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
                    journal_schema=db.execute("PRAGMA user_version").fetchone()[0]
            manifest={"format":FORMAT,"source_state":str(state),"runtime":runtime_identity(),
                "journal_schema":journal_schema,
                "created_at":datetime.now(timezone.utc).isoformat(),
                "directories":dirs,"files":copied,"databases":sorted(databases),
                "sessions":session_map,"external":external_before,
                "external_backend_hooks":external_hooks,"registry_paths":references}
            manifest["snapshot_id"]=digest(manifest)
            atomic_write(stage/MANIFEST,(json.dumps(manifest,ensure_ascii=False,sort_keys=True)+"\n").encode())
            read_manifest(stage)
            sealed_dirs,sealed_files,sealed_databases,_=inventory(payload,sealed=True)
            if sealed_dirs!=dirs or set(sealed_files)!=set(copied) or sealed_databases!=databases:
                raise TelyxError("backup_inventory_mismatch")
            for directory in sorted(dirs,key=lambda p:(-len(PurePosixPath(p).parts),p)):
                sync_directory(payload/directory)
            sync_directory(payload)
            sync_directory(stage)
            publish_directory(stage,destination)
            return {"ok":True,"result":summary(manifest)}
        finally:
            if stage.exists():
                shutil.rmtree(stage)


def verify_artifact(name,record):
    parts=PurePosixPath(name).parts
    if len(parts)!=3 or parts[0]!="artifacts":
        return
    match=NAME.fullmatch(parts[2])
    if match is None:
        return
    size=int(match[2])
    if record["size"]>size or (not match[3] and
            (record["size"]!=size or record["sha256"]!=match[1])):
        raise TelyxError("backup_artifact_integrity_failed")


def valid_record(record):
    return (isinstance(record,dict) and set(record)=={"sha256","size","mode","mtime_ns"}
            and isinstance(record["sha256"],str) and len(record["sha256"])==64
            and all(c in "0123456789abcdef" for c in record["sha256"])
            and type(record["size"]) is int and record["size"]>=0
            and type(record["mode"]) is int and 0<=record["mode"]<=0o700
            and record["mode"]&0o077==0 and type(record["mtime_ns"]) is int)


def read_manifest(snapshot):
    snapshot=state_directory(snapshot)
    manifest=read_private_json(snapshot/MANIFEST)
    fields={"format","source_state","created_at","directories","files","databases","sessions","external","external_backend_hooks","snapshot_id","runtime","journal_schema"}
    if not isinstance(manifest,dict) or type(manifest.get("format")) is not int or manifest["format"] not in (1,FORMAT):
        raise TelyxError("backup_manifest_invalid")
    if manifest["format"]==2:
        fields.add("registry_paths")
    if set(manifest)!=fields:
        raise TelyxError("backup_manifest_invalid")
    if manifest["format"]==2:
        references=manifest["registry_paths"]
        if not isinstance(references,dict) or any(
                not isinstance(k,str) or not isinstance(v,str) or not Path(v).is_absolute()
                or str(Path(v))!=v or ".." in Path(v).parts for k,v in references.items()):
            raise TelyxError("backup_manifest_invalid")
    if digest({k:v for k,v in manifest.items() if k!="snapshot_id"})!=manifest["snapshot_id"]:
        raise TelyxError("backup_manifest_integrity_failed")
    if (not isinstance(manifest["created_at"],str) or not isinstance(manifest["runtime"],dict)
            or set(manifest["runtime"])!={"version","source_sha256","source_basis","telethon_version","mcp_version"}
            or any(v is not None and not isinstance(v,str) for v in manifest["runtime"].values())
            or (manifest["journal_schema"] is not None and
                (type(manifest["journal_schema"]) is not int or manifest["journal_schema"]<0))):
        raise TelyxError("backup_manifest_invalid")
    source=manifest["source_state"]
    if not isinstance(source,str) or not Path(source).is_absolute() or str(Path(source))!=source or ".." in Path(source).parts:
        raise TelyxError("backup_manifest_invalid")
    dirs,files,databases=manifest["directories"],manifest["files"],manifest["databases"]
    if not isinstance(dirs,list) or not isinstance(files,dict) or not isinstance(databases,list):
        raise TelyxError("backup_manifest_invalid")
    for name in [*dirs,*files,*databases]:
        relative_name(name)
    if (len(set(dirs))!=len(dirs) or len(set(databases))!=len(databases) or set(dirs)&set(files)
            or not set(databases)<=set(files) or "config.json" not in files
            or any(not valid_record(r) for r in files.values())
            or not isinstance(manifest["sessions"],dict) or not isinstance(manifest["external"],dict)
            or type(manifest["external_backend_hooks"]) is not int or manifest["external_backend_hooks"]<0):
        raise TelyxError("backup_manifest_invalid")
    for name in manifest["external"]:
        if not isinstance(name,str) or not Path(name).is_absolute() or ".." in Path(name).parts or Path(name).is_relative_to(source):
            raise TelyxError("backup_manifest_invalid")
        if manifest["external"][name] is not None and not valid_record(manifest["external"][name]):
            raise TelyxError("backup_manifest_invalid")
    for row in manifest["sessions"].values():
        if (not isinstance(row,dict) or set(row)!={"path","network","file_key"}
                or row["network"] not in ("main","test") or not isinstance(row["path"],str)
                or not Path(row["path"]).is_absolute() or not isinstance(row["file_key"],str)
                or len(row["file_key"])!=64 or any(c not in "0123456789abcdef" for c in row["file_key"])):
            raise TelyxError("backup_manifest_invalid")
    if {p.name for p in snapshot.iterdir()}!={MANIFEST,PAYLOAD}:
        raise TelyxError("backup_manifest_invalid")
    return snapshot,manifest


def verify_files(snapshot,manifest,*,destination=None):
    payload=snapshot/PAYLOAD
    dirs,files,databases,_=inventory(payload,sealed=True)
    if dirs!=sorted(manifest["directories"]) or set(files)!=set(manifest["files"]) or databases!=set(manifest["databases"]):
        raise TelyxError("backup_inventory_mismatch")
    if destination is not None:
        for directory in sorted(dirs,key=lambda p:(len(PurePosixPath(p).parts),p)):
            (destination/directory).mkdir(mode=0o700)
    for name in sorted(files):
        expected=manifest["files"][name]
        actual=file_record(payload/name,copy_to=destination/name if destination is not None else None,
                           metadata=expected)
        # A private archive copied to another filesystem need not preserve
        # nanosecond timestamps. Restore original retention metadata from
        # the checked manifest rather than from the transport filesystem.
        if any(actual[k]!=expected[k] for k in ("sha256","size")):
            raise TelyxError("backup_file_integrity_failed")
        verify_artifact(name,actual)
        if name in databases:
            # Snapshot SQLite files are standalone; immutable prevents
            # creating WAL/SHM sidecars in a verified backup.
            with closing(sqlite3.connect((payload/name).as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
                check_sqlite(db)
                if name=="journal.sqlite3" and db.execute("PRAGMA user_version").fetchone()[0]!=manifest["journal_schema"]:
                    raise TelyxError("backup_manifest_invalid")
    if "journal.sqlite3" not in databases and manifest["journal_schema"] is not None:
        raise TelyxError("backup_manifest_invalid")
    return manifest


def verify(snapshot):
    snapshot,manifest=read_manifest(snapshot)
    verify_files(snapshot,manifest)
    return {"ok":True,"result":{**summary(manifest),"integrity_verified":True}}


def mapped_reference(value,source,destination):
    # Durable references are already canonical. Never re-resolve an old
    # external path through a newly changed alias.
    path=Path(value)
    if path.is_relative_to(source):
        return str(destination/path.relative_to(source))
    return str(path)


def mapped_config(config,source,destination,manifest,*,preserve_layout=False):
    adjusted=config.model_copy(deep=True)
    references=manifest.get("registry_paths")
    def remap(value):
        if references is not None:
            if value not in references:
                raise TelyxError("backup_registry_association_invalid")
            path=Path(references[value])
        else:
            # Version 1 did not capture raw-to-canonical associations.
            path=Path(os.path.normpath(source/Path(value).expanduser()))
            if not path.is_relative_to(source):
                path=path.resolve(strict=False)
        if preserve_layout and Path(os.path.normpath(source/Path(value).expanduser()))==path:
            return value
        return mapped_reference(path,source,destination)
    for account in adjusted.accounts.values():
        account.api_file=remap(account.api_file)
        account.session_file=remap(account.session_file)
        for target in account.targets.values():
            for field in ("token_file","webhook_secret_file"):
                if getattr(target,field) is not None:
                    setattr(target,field,remap(getattr(target,field)))
    for hook in adjusted.backend_hooks.values():
        hook.path=remap(hook.path)
    return adjusted


def staged_registry(stage,source,manifest,config):
    adjusted=mapped_config(config,source,stage,manifest)
    accounts=load_accounts(stage,adjusted)
    load_backend_hooks(stage,adjusted)
    for alias,account in accounts.items():
        paths=[account.session,Path(adjusted.accounts[alias].api_file)]
        for target in account.targets.values():
            paths.extend(Path(v) for v in (target.token_file,target.webhook_secret_file) if v is not None)
        for path in paths:
            if not path.is_relative_to(stage) and str(path) not in manifest["external"]:
                raise TelyxError("backup_external_dependency_missing")
    if set(accounts)!=set(manifest["sessions"]):
        raise TelyxError("backup_session_association_invalid")
    return accounts


def relocate_state_references(stage,source,destination,config,manifest):
    """Transform declared local references only; never rewrite opaque data."""
    old_bytes=(stage/"config.json").read_bytes()
    adjusted=mapped_config(config,source,destination,manifest,preserve_layout=source==destination)
    new_bytes=old_bytes if adjusted==config else registry_bytes(adjusted)
    if source==destination:
        if new_bytes!=old_bytes:
            atomic_write(stage/"config.json",new_bytes)
        return hashlib.sha256(old_bytes).hexdigest(),hashlib.sha256(new_bytes).hexdigest()
    def remap(value):
        return mapped_reference(value,source,destination)
    # Pending supervisor transactions refer to the original systemd units.
    # Those are not part of the archive. Preserve same-layout recovery and
    # require reconciliation before moving an interrupted supervisor setup.
    for name in ("tunnel/setup-pending.json","tunnel/update.json"):
        if present(stage/name):
            raise TelyxError("backup_tunnel_reconciliation_required")
    settings=stage/"tunnel/settings.json"
    if present(settings):
        from .tunnel import TunnelManager
        data=TunnelManager(stage).validate_settings(read_private_json(settings))
        data["client"]=remap(data["client"])
        atomic_write(settings,encode(data).encode())
    from .recovery import Recovery
    # Invalid historical locators remain retained and invalid, rather
    # than blocking relocation of otherwise usable state.
    records,_=Recovery(stage).records("enrollment")
    for path,row in records:
        row["session"]=remap(row["session"])
        if "api_file" in row:
            row["api_file"]=remap(row["api_file"])
        atomic_write(path,encode(row).encode())
    atomic_write(stage/"config.json",new_bytes)
    return hashlib.sha256(old_bytes).hexdigest(),hashlib.sha256(new_bytes).hexdigest()


def relocate_journal_references(journal,stage,source,destination,registry_hashes):
    # Operation IDs, fingerprints, outcomes and remote identities are
    # unchanged. Rebase only typed local associations, including the staged
    # file name derived from the exact destination and original operation ID.
    old_hash,new_hash=registry_hashes
    cursor=journal.db.execute("SELECT id,intent FROM operations WHERE intent IS NOT NULL")
    for op_id,raw in cursor:
        intent=json.loads(raw)
        credential=intent.get("credential")
        if credential is not None:
            old=Path(credential["destination"])
            if not old.is_absolute() or ".." in old.parts:
                raise TelyxError("backup_credential_association_invalid")
            if old.is_relative_to(source):
                new=destination/old.relative_to(source)
                if "staged" in credential:
                    previous=Path(credential["staged"])
                    if previous!=token_stage_path(old,op_id):
                        raise TelyxError("backup_credential_association_invalid")
                    relocated=token_stage_path(new,op_id)
                    old_file=stage/previous.relative_to(source)
                    new_file=stage/relocated.relative_to(destination)
                    if present(old_file) and old_file!=new_file:
                        if present(new_file):
                            raise TelyxError("backup_credential_association_conflict")
                        os.rename(old_file,new_file)
                    credential["staged"]=str(relocated)
                credential["destination"]=str(new)
        if "webhook_secret_reference" in intent:
            intent["webhook_secret_reference"]=mapped_reference(
                intent["webhook_secret_reference"],source,destination)
        transaction=intent.get("registry_transaction")
        if transaction and transaction.get("after")==old_hash and new_hash!=old_hash:
            # Only the exact captured post-commit registry can be recognized
            # after relocation. Do not invent a new pre-commit inode/version
            # or mark an uncertain transaction as applied.
            transaction.setdefault("original_after",old_hash)
            transaction["after"]=new_hash
        if encode(intent)!=raw:
            journal.db.execute("UPDATE operations SET intent=? WHERE id=?",(encode(intent),op_id))


def verify_external(manifest):
    for raw,record in manifest["external"].items():
        path=Path(raw)
        if path.resolve(strict=False)!=path or present(path)!=(record is not None):
            raise TelyxError("backup_external_dependency_changed")
        if record is not None:
            actual=file_record(path)
            if any(actual[k]!=record[k] for k in ("sha256","size")):
                raise TelyxError("backup_external_dependency_changed")


def restore(state,snapshot):
    snapshot,manifest=read_manifest(snapshot)
    destination=canonical_destination(state)
    source=Path(manifest["source_state"])
    layout_changed=destination!=source
    if snapshot.is_relative_to(destination) or destination.is_relative_to(snapshot):
        raise TelyxError("backup_destination_inside_state")
    # Verify external references explicitly. Never write external paths.
    stage=Path(tempfile.mkdtemp(prefix=".telyx-restore-",dir=destination.parent))
    leases=[]
    try:
        verify_files(snapshot,manifest,destination=stage)
        config=load_config(stage/"config.json")
        accounts=staged_registry(stage,source,manifest,config)
        registry_hashes=relocate_state_references(stage,source,destination,config,manifest)
        seen=set()
        for raw,record in manifest["external"].items():
            path=Path(raw)
            if record is not None and path.suffix==".session":
                info=private_stat(path)
                inode=(info.st_dev,info.st_ino)
                if inode not in seen:
                    leases.append(FileLease(path))
                    seen.add(inode)
        verify_external(manifest)
        journal_path=stage/"journal.sqlite3"
        if not present(journal_path):
            journal_path.touch(mode=0o600,exist_ok=False)
        journal=Journal(journal_path)
        try:
            ScenarioStore(journal.db)
            with journal.db:
                for alias,account in accounts.items():
                    row=manifest["sessions"][alias]
                    info=private_stat(account.session)
                    original=source/account.session.relative_to(stage) if account.session.is_relative_to(stage) else account.session
                    if row["path"]!=str(original) or row["network"]!=account.network:
                        raise TelyxError("backup_session_association_invalid")
                    final=(destination/account.session.relative_to(stage)
                           if account.session.is_relative_to(stage) else account.session)
                    new_key=session_binding_key(final,(info.st_dev,info.st_ino))
                    journal.restore_session_binding(binding_scope(account.network,alias,"user"),row["file_key"],new_key)
                if layout_changed or registry_hashes[0]!=registry_hashes[1]:
                    relocate_journal_references(journal,stage,source,destination,registry_hashes)
                # A restore cannot prove what happened after the snapshot.
                # Keep exact retained IDs but do not allow stale missing IDs
                # or incomplete scenario steps to be dispatched implicitly.
                prefix="epoch:"+uuid4().hex+":"
                journal.db.execute("INSERT OR REPLACE INTO retention_epoch VALUES (1,?)",(prefix,))
                interrupted=journal.db.execute("SELECT id,error FROM scenario_runs WHERE status IN ('running','interrupted')").fetchall()
                for run_id,previous in interrupted:
                    error={"kind":"restored_snapshot_requires_reconciliation","snapshot_id":manifest["snapshot_id"]}
                    if previous is not None:
                        error["previous_error"]=json.loads(previous)
                    journal.db.execute("UPDATE scenario_runs SET status='interrupted',error=? WHERE id=?",(encode(error),run_id))
                # Older runtimes must not ignore the restored artifact anchor
                # and scenario/replay boundary.
                journal.db.execute("PRAGMA user_version=4")
            check_sqlite(journal.db)
            if journal.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise TelyxError("journal_checkpoint_busy")
        finally:
            journal.close()
        for directory in sorted(manifest["directories"],key=lambda p:(-len(PurePosixPath(p).parts),p)):
            sync_directory(stage/directory)
        verify_external(manifest)
        sync_directory(stage)
        publish_directory(stage,destination)
        return {"ok":True,"result":{**summary(manifest),"restored":True,
            "new_id_prefix":prefix,"restored_journal_schema":4,"interrupted_scenarios":len(interrupted),
            "layout_changed":layout_changed,
            "reacquire_event_checkpoints":True,"provider_identity_verified":False,
            "services_started":False}}
    finally:
        for lease in reversed(leases):
            lease.close()
        if stage.exists():
            shutil.rmtree(stage)
