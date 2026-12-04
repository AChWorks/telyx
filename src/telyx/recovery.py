# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Private operator-side locators, not a second operation/result journal."""
from pathlib import Path
import json
import os
import tempfile
from uuid import uuid4

from .config import TelyxError, private_stat, read_private_json

FIELDS = {
    "operation": {"network", "account", "target", "operation_id"},
    "scenario": {"run_id"},
    "enrollment": {"network", "session"},
}


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def valid(record):
    if not isinstance(record, dict):
        return False
    kind = record.get("kind")
    return (isinstance(kind, str) and kind in FIELDS
            and (set(record) == FIELDS[kind] | {"kind"} or
                 (kind == "operation" and set(record) == (FIELDS[kind] - {"target"}) | {"kind"}) or
                 (kind == "enrollment" and set(record) == FIELDS[kind] | {"kind", "api_file"}))
            and all(isinstance(v, str) and v for v in record.values())
            and record.get("network", "main") in ("main", "test")
            and ("api_file" not in record or
                 (Path(record["api_file"]).is_absolute() and ".." not in Path(record["api_file"]).parts)))


class Recovery:
    def __init__(self, state):
        self.path = Path(state) / "operator-recovery"

    def directory(self, *, create=False):
        if create:
            self.path.mkdir(mode=0o700, exist_ok=True)
        elif not self.path.exists() and not self.path.is_symlink():
            return False
        private_stat(self.path, directory=True)
        return True

    def remember(self, kind, **fields):
        record = {"kind": kind, **fields}
        if not valid(record):
            raise TelyxError("invalid_recovery_locator")
        self.directory(create=True)
        sync_directory(self.path.parent)
        fd, name = tempfile.mkstemp(prefix=".pending-", dir=self.path)
        destination = self.path / (uuid4().hex + ".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(record, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, destination)
            sync_directory(self.path)
        finally:
            Path(name).unlink(missing_ok=True)
        return destination

    def records(self, kind=None):
        entries, invalid = [], 0
        if not self.directory():
            return entries, invalid
        for path in sorted(self.path.glob("*.json")):
            try:
                record = read_private_json(path)
                if not valid(record):
                    raise TelyxError("invalid_recovery_locator")
            except TelyxError:
                # A competing menu may have acknowledged the record.
                if path.exists() or path.is_symlink():
                    invalid += 1
                continue
            if kind is None or record["kind"] == kind:
                entries.append((path, record))
        return entries, invalid

    def forget(self, path):
        if path.parent != self.path:
            raise TelyxError("invalid_recovery_locator")
        self.directory()
        path.unlink(missing_ok=True)
        sync_directory(self.path)

    def forget_session(self, network, session):
        for path, record in self.records("enrollment")[0]:
            if record["network"] == network and record["session"] == str(session):
                self.forget(path)
