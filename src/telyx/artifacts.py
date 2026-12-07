# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Private, scoped content-addressed files; no caller filesystem paths."""
from contextlib import contextmanager
import asyncio
from datetime import datetime, timezone
import hashlib
import os
import re
import stat
import tempfile

from pydantic import Field
from .config import StrictModel, TelyxError, private_stat

# Internal disk I/O buffer, not a file, API, or transport size quota.
BUFFER = 1024 * 1024
NAME = re.compile(r"([0-9a-f]{64})-([0-9]+)(\.part)?")


class ArtifactRef(StrictModel):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0)

    @property
    def name(self):
        return f"{self.sha256}-{self.size}"


async def disk_io(func, *args):
    # Finish a dispatched disk operation before closing its stream or
    # releasing the Core's artifact lock, including on caller cancellation.
    task = asyncio.create_task(asyncio.to_thread(func, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # A second cancellation must not cancel the thread's asyncio wrapper:
        # that would release the caller's lock/stream while the thread runs.
        settled = asyncio.gather(task, return_exceptions=True)
        while not settled.done():
            try:
                await asyncio.shield(settled)
            except asyncio.CancelledError:
                continue
        raise


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_dir(path):
    path.mkdir(mode=0o700, exist_ok=True)
    private_stat(path, directory=True)
    return path


@contextmanager
def opened(path, flags=os.O_RDONLY):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            raise TelyxError("private_state_permissions")
        with os.fdopen(fd, "rb" if flags == os.O_RDONLY else "r+b", closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def hash_stream(stream):
    stream.seek(0)
    digest = hashlib.sha256()
    while chunk := stream.read(BUFFER):
        digest.update(chunk)
    size = stream.tell()
    stream.seek(0)
    return ArtifactRef(sha256=digest.hexdigest(), size=size)


class NamedStream:
    """Keep native upload filenames independent from local storage paths."""
    def __init__(self, stream, name):
        self.stream = stream
        self.name = name

    def __getattr__(self, name):
        return getattr(self.stream, name)


class ArtifactStore:
    def __init__(self, state, key):
        # The scope key is generated from the configured identity association.
        self.root = private_dir(private_dir(state / "artifacts") / key)

    def paths(self, ref):
        return self.root / ref.name, self.root / (ref.name + ".part")

    def info(self, ref):
        complete, partial = self.paths(ref)
        for path, status in ((complete, "complete"), (partial, "partial")):
            if path.exists() or path.is_symlink():
                info = private_stat(path)
                if info.st_size > ref.size or status == "complete" and info.st_size != ref.size:
                    raise TelyxError("artifact_size_mismatch")
                return {"artifact": ref.model_dump(), "status": status, "received": info.st_size,
                        "modified_at": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(timespec="microseconds")}
        return {"artifact": ref.model_dump(), "status": "missing", "received": 0}

    @contextmanager
    def open_complete(self, ref):
        if self.info(ref)["status"] != "complete":
            raise TelyxError("artifact_incomplete")
        complete, _ = self.paths(ref)
        with opened(complete) as stream:
            yield stream

    @contextmanager
    def open_verified(self, ref):
        with self.open_complete(ref) as stream:
            if hash_stream(stream) != ref:
                raise TelyxError("artifact_integrity_mismatch")
            yield stream

    def put(self, ref, offset, content):
        if offset > ref.size or len(content) > ref.size - offset:
            raise TelyxError("artifact_chunk_outside_size")
        complete, partial = self.paths(ref)
        info = self.info(ref)
        if offset > info["received"]:
            raise TelyxError("artifact_offset_mismatch", received=info["received"])
        if info["status"] == "complete":
            # Exact replay of an already sealed chunk is harmless.
            with opened(complete) as stream:
                stream.seek(offset)
                if stream.read(len(content)) != content:
                    raise TelyxError("artifact_chunk_conflict")
            return info
        with opened(partial, os.O_RDWR | os.O_CREAT) as stream:
            stream.seek(offset)
            overlap = min(len(content), info["received"] - offset)
            if stream.read(overlap) != content[:overlap]:
                raise TelyxError("artifact_chunk_conflict")
            if overlap < len(content):
                stream.write(content[overlap:])
            stream.flush()
            os.fsync(stream.fileno())
            stream.seek(0, os.SEEK_END)
            if stream.tell() == ref.size:
                if hash_stream(stream) != ref:
                    raise TelyxError("artifact_integrity_mismatch")
                os.replace(partial, complete)
            sync_dir(self.root)
        return self.info(ref)

    def read(self, ref, offset, length):
        if self.info(ref)["status"] != "complete":
            raise TelyxError("artifact_incomplete")
        if offset > ref.size:
            raise TelyxError("artifact_chunk_outside_size")
        with opened(self.paths(ref)[0]) as stream:
            stream.seek(offset)
            # The sealed reference is the actual end of this read. Do not
            # allocate for a requested length beyond the remaining bytes.
            chunk = stream.read(min(length, ref.size - offset))
        return chunk

    def list(self, after, limit, modified_before=None):
        # Stable name cursor, no filesystem path or unrelated scope returned.
        items = []
        for name in sorted(p.name for p in self.root.iterdir()):
            match = NAME.fullmatch(name)
            if match and not match.group(3) and name > after:
                items.append(ArtifactRef(sha256=match.group(1), size=int(match.group(2))))
            elif match and match.group(3) and name[:-5] > after:
                ref = ArtifactRef(sha256=match.group(1), size=int(match.group(2)))
                if not self.paths(ref)[0].exists():
                    items.append(ref)
        items.sort(key=lambda item: item.name)
        page = []
        more = False
        for ref in items:
            info = self.info(ref)
            if modified_before is not None and info["modified_at"] >= modified_before:
                continue
            if len(page) == limit:
                more = True
                break
            page.append(info)
        last = f'{page[-1]["artifact"]["sha256"]}-{page[-1]["artifact"]["size"]}' if page else None
        return {"artifacts": page, "next_after": last if more else None}

    def delete(self, ref):
        removed = False
        # Explicit deletion only. Other durable journal/operation evidence
        # is not erased. An already open upload FD remains valid on Linux.
        for path in self.paths(ref):
            if path.exists() or path.is_symlink():
                private_stat(path)
                path.unlink()
                removed = True
        sync_dir(self.root)
        return {"artifact": ref.model_dump(), "removed": removed}

    @contextmanager
    def capture(self):
        # Unlinked private temporary storage; a failed/cancelled download
        # leaves no named partial artifact. Publication is a separate step.
        with tempfile.TemporaryFile(mode="w+b", dir=self.root) as stream:
            yield stream

    def publish(self, stream, ref):
        # Publish only after native download size/hash verification.
        if hash_stream(stream) != ref:
            raise TelyxError("artifact_integrity_mismatch")
        complete, partial = self.paths(ref)
        if self.info(ref)["status"] == "complete":
            with self.open_verified(ref):
                pass
            return self.info(ref)
        # A named partial from an independent upload is not silently
        # overwritten. Compare its existing prefix and finish it safely.
        with opened(partial, os.O_RDWR | os.O_CREAT) as target:
            existing = os.fstat(target.fileno()).st_size
            remaining = existing
            while remaining:
                chunk = stream.read(min(BUFFER, remaining))
                if not chunk or target.read(len(chunk)) != chunk:
                    raise TelyxError("artifact_chunk_conflict")
                remaining -= len(chunk)
            while chunk := stream.read(BUFFER):
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
            if hash_stream(target) != ref:
                raise TelyxError("artifact_integrity_mismatch")
            os.replace(partial, complete)
            sync_dir(self.root)
        return self.info(ref)
