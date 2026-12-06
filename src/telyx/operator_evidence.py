# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Scoped local evidence browsing, export and explicit retention."""
import base64
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .artifacts import BUFFER
from .bot_api import redact_json
from .config import RetentionConfig, TelyxError, atomic_write, private_directory, private_stat
from .operator import integer
from .operator_content import ContentMenu
from .retention import cleanup
from .recovery import sync_directory
from .terminal import Back


class EvidenceMenu:
    def __init__(self, op):
        self.op,self.t = op,op.terminal

    def export_path(self, default):
        t = self.t
        directory = private_directory(self.op.state / "exports")
        name = t.ask(f"Export filename (blank: {default})",allow_empty=True,cancel=False) or default
        if Path(name).name != name or name in (".",".."):
            raise TelyxError("invalid_export_filename")
        path = directory / name
        if path.exists() or path.is_symlink():
            private_stat(path)
            if t.choice(["Replace this local export","Cancel"],prompt=name) != 0:
                raise Back()
        return path

    def export_json(self,result,default):
        path = self.export_path(default)
        atomic_write(path,(json.dumps(redact_json(result),ensure_ascii=False,indent=2,allow_nan=False)+"\n").encode())
        sync_directory(path.parent)
        self.t.line(f"Private export saved: {path}","success")
        self.t.pause()

    def show_or_export(self,result,title):
        if self.op.report(result,title):
            if self.t.choice(["Return","Export displayed evidence"]) == 1:
                self.export_json(result,title.lower().replace(" ","-")+".json")

    def pages(self, method, args, key, cursor_name, cursor_key, select):
        """Browse provider-owned pages without hiding records or inventing caps."""
        op,t = self.op,self.t
        cursor = args.get(cursor_name)
        while True:
            response = op.call(method,{**op.scope,**args,**({cursor_name:cursor} if cursor is not None else {})})
            if not response.get("ok"):
                op.report(response)
                return
            page = response["result"]
            rows = page[key]
            labels = [select("label",row) for row in rows]
            options = [*labels,"Export current page"]
            nxt = page.get(cursor_key)
            if nxt is not None:
                options.append("Next page")
            if not rows:
                t.line("No records on this page.","muted")
            action = t.choice(options,prompt=method.replace("_"," ").title())
            if action < len(rows):
                select("open",rows[action])
            elif action == len(rows):
                self.export_json(response,method+".json")
            elif nxt is not None:
                cursor = nxt

    def operations(self):
        t = self.t
        args = {}
        action = t.ask("Action filter (blank: all)",allow_empty=True,cancel=False)
        outcome = t.ask("Outcome filter (blank: all)",allow_empty=True,cancel=False)
        if action:
            args["action"] = action
        if outcome:
            args["outcome"] = outcome
        def select(mode,row):
            if mode == "label":
                return f"{row['operation_id']} | {row.get('action')} | {row['outcome']}"
            self.show_or_export(self.op.call("operation",{**self.op.scope,"operation_id":row["operation_id"]}),"Operation")
        self.pages("operation_list",args,"operations","offset","next_offset",select)

    def events(self):
        args = {"after":self.t.ask("After event cursor (0 for first)",integer)}
        args.update(ContentMenu(self.op).filter(optional=True))
        def select(mode,row):
            if mode == "label":
                return f"#{row['seq']} | {row.get('kind')} | message {row.get('message_id','-')}"
            self.show_or_export({"ok":True,"result":row},"Event")
        self.pages("event_search",args,"events","after","next_after",select)

    def download(self):
        result = self.op.call("download_artifact",{**self.op.scope,**self.op.topic_arguments(),
                            "message_id":self.t.ask("Attachment message ID",lambda v:integer(v,1))})
        if self.op.report(result,"Download to private artifact store") and result.get("ok"):
            if self.t.choice(["Keep in artifact store","Export local file"]) == 1:
                self.export_artifact(result["result"]["artifact"])

    def export_artifact(self,ref):
        op,t = self.op,self.t
        if ref["size"] == 0:
            info = op.call("artifact_info", {**op.scope,**op.topic_arguments(), "artifact": ref})
            if not info.get("ok") or info.get("result", {}).get("status") != "complete":
                op.report(info, "Artifact unavailable")
                return
        path = self.export_path(ref["sha256"]+"-"+str(ref["size"])+".bin")
        fd,name = tempfile.mkstemp(prefix=".export-",dir=path.parent)
        try:
            with os.fdopen(fd,"wb") as stream:
                offset = 0
                digest = hashlib.sha256()
                while offset < ref["size"]:
                    response = op.call("artifact_read",{**op.scope,**op.topic_arguments(),"artifact":ref,
                                                       "offset":offset,"length":BUFFER})
                    if not response.get("ok"):
                        op.report(response,"Artifact read")
                        return
                    result = response["result"]
                    try:
                        chunk = base64.b64decode(result["content_base64"],validate=True)
                        valid = (result["artifact"] == ref and result["offset"] == offset
                            and bool(chunk) and result["next_offset"] == offset+len(chunk)
                            and result["next_offset"] <= ref["size"]
                            and hashlib.sha256(chunk).hexdigest() == result["chunk_sha256"]
                            and result["eof"] == (result["next_offset"] == ref["size"]))
                    except (ValueError,KeyError,TypeError):
                        valid = False
                    if not valid:
                        raise TelyxError("artifact_integrity_mismatch")
                    stream.write(chunk)
                    digest.update(chunk)
                    offset += len(chunk)
                if digest.hexdigest() != ref["sha256"]:
                    raise TelyxError("artifact_integrity_mismatch")
                stream.flush()
                os.fsync(stream.fileno())
            if path.exists() or path.is_symlink():
                private_stat(path)
            os.replace(name,path)
            sync_directory(path.parent)
            t.line(f"Verified private export: {path}","success")
            t.pause()
        finally:
            Path(name).unlink(missing_ok=True)

    def artifacts(self):
        def select(mode,row):
            ref = row["artifact"]
            if mode == "label":
                return f"{ref['sha256']} | {ref['size']} bytes | {row['status']}"
            action = self.t.choice(["Inspect","Export verified bytes","Delete exact local artifact"])
            if action == 0:
                self.op.report(self.op.call("artifact_info",{**self.op.scope,**self.op.topic_arguments(),"artifact":ref}))
            elif action == 1:
                if row["status"] != "complete":
                    self.t.line("Artifact upload is incomplete.","warning")
                    self.t.pause()
                else:
                    self.export_artifact(ref)
            elif self.t.choice(["Delete local artifact bytes (journal retained)","Cancel"]) == 0:
                self.op.report(self.op.call("artifact_delete",{**self.op.scope,**self.op.topic_arguments(),"artifact":ref}))
        self.pages("artifact_list",self.op.topic_arguments(),"artifacts","after","next_after",select)

    def policy(self):
        op,t = self.op,self.t
        baseline = op.read_registry()
        policy = RetentionConfig.model_validate(baseline[0].get("retention") or {}).model_dump()
        names = list(policy)
        while True:
            choices = [f"{name}: {policy[name] if policy[name] is not None else 'No expiry'}" for name in names]+["Save policy"]
            index = t.choice(choices)
            if index == len(names):
                break
            name = names[index]
            if t.choice(["Set retention days","Disable expiry"],prompt=name) == 0:
                policy[name] = t.ask("Days",lambda v:integer(v,1))
            else:
                policy[name] = None
        if t.choice(["Save retention policy","Cancel"]) == 0:
            op.edit_registry(lambda data:data.update(retention=policy),baseline=baseline)

    def retention(self):
        op,t = self.op,self.t
        action = t.choice(["Edit retention policy","Preview / apply cleanup"])
        if action == 0:
            self.policy()
            return
        t.line("Cleanup needs the exclusive Core owner. Managed services will be restored when you leave. Credentials and authored scenario plans are not deleted.","warning")
        if t.choice(["Continue to retention preview","Cancel"]) != 0:
            return
        with op.offline_owner():
            stamp = datetime.now(timezone.utc)
            result = cleanup(op.state, stamp=stamp)
            if not op.report(result,"Retention preview",command="retention") or not result.get("ok"):
                return
            if t.choice(["Apply cleanup","Return without deleting data"],prompt="Remove only eligible retained evidence?") == 0:
                op.report(cleanup(op.state,apply=True,stamp=stamp,
                                  expected_preview=result["result"]["preview_id"]),"Retention cleanup",command="retention")

    def menu(self):
        op,t = self.op,self.t
        while True:
            op.snapshot()
            op.header("Evidence & retention")
            try:
                action = t.choice(["Search events","List operations","Inspect saved scenario runs",
                    "Browse local artifacts","Download message attachment","Retention policy / cleanup"])
                if action == 5:
                    self.retention()
                    continue
                if action == 2:
                    from .operator_scenarios import ScenarioMenu
                    ScenarioMenu(op).saved_runs()
                    continue
                op.scoped()
                (self.events,self.operations,None,self.artifacts,self.download)[action]()
            except Back:
                return
