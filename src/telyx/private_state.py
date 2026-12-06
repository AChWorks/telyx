# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Dependency-free private state, shared with pre-install recovery."""
from __future__ import annotations

import fcntl
import json
import os
import pwd
import stat
import tempfile
from pathlib import Path

from .diagnostic import exception_details


class TelyxError(Exception):
    def __init__(self, kind: str, **details):
        super().__init__(kind)
        self.details = {"kind": kind, **details}


def _owner_base(value, fallback, uid):
    path = Path(value) if value else fallback
    if not path.is_absolute():
        return fallback
    # Match the independent pre-install launcher. Existing, shared and
    # not-yet-created custom directories remain supported.
    for part in (*reversed(path.parents), path):
        try:
            info = part.stat()
        except OSError:
            break
        if (stat.S_ISDIR(info.st_mode) and info.st_uid != uid
                and not os.access(part, os.X_OK)):
            return fallback
    return path


def xdg_base_directory(name, relative_default):
    """Retain usable owner HOME/XDG paths, not an inaccessible foreign login."""
    uid = os.getuid()
    try:
        default_home = Path(pwd.getpwuid(uid).pw_dir)
    except KeyError:
        # A process may legitimately run under a numeric UID without an
        # NSS/passwd record. Preserve the existing HOME-based selection.
        default_home = Path.home()
    home = _owner_base(os.environ.get("HOME"), default_home, uid)
    return _owner_base(os.environ.get(name), home / relative_default, uid)


def private_stat(path: Path, *, directory=False):
    try:
        info = path.lstat()
    except OSError as exc:
        raise TelyxError("private_state_missing", **exception_details(exc)) from None
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected_type(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise TelyxError("private_state_permissions")
    return info


def private_directory(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    private_stat(path, directory=True)
    return path


def atomic_write(path, content, mode=0o600, *, replace=True):
    if replace and (path.exists() or path.is_symlink()):
        private_stat(path)
    fd, tmp = tempfile.mkstemp(prefix=".telyx-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
        if replace:
            os.replace(tmp, path)
        else:
            os.link(tmp, path, follow_symlinks=False)
    finally:
        Path(tmp).unlink(missing_ok=True)


def state_directory(path: Path, *, create=False) -> Path:
    path = path.expanduser().absolute()
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_stat(path, directory=True)
    return path.resolve()


def read_private_json(path: Path):
    private_stat(path)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise TelyxError("invalid_private_json", **exception_details(exc)) from None


class FileLease:
    """Advisory Linux flock on the actual file/inode, not on an alias."""
    def __init__(self, path: Path, *, create=False, shared=False, read_only=False):
        flags = os.O_CLOEXEC | os.O_NOFOLLOW | (os.O_RDONLY if shared or read_only else os.O_RDWR)
        if create:
            flags |= os.O_CREAT
        self.fd = None
        try:
            self.fd = os.open(path, flags, 0o600)
            info = os.fstat(self.fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise TelyxError("private_state_permissions")
            try:
                fcntl.flock(self.fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            except BlockingIOError:
                raise TelyxError("session_owner_active") from None
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
