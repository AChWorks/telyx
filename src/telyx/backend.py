# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Explicit, read-only product evidence; no caller-selected resource paths."""
from __future__ import annotations

import asyncio
import json
import math
import os
import stat
from pathlib import Path
from typing import Annotated

from pydantic import Field, JsonValue

from .bot_api import contains_token
from .config import StrictModel, TelyxError
from .store import digest, encode


class BackendAssertion(StrictModel):
    hook: str = Field(min_length=1)
    correlation: str = Field(min_length=1)
    path: list[str | Annotated[int, Field(ge=0)]]
    equals: JsonValue


def hook_for(core, scope, alias):
    if contains_token(alias):
        raise TelyxError("backend_sensitive_input")
    hook = core.backend_hooks.get(alias)
    if hook is None:
        raise TelyxError("backend_hook_unknown")
    if (hook.network, hook.account, hook.target) != (scope.network, scope.account, scope.target):
        raise TelyxError("backend_hook_scope_mismatch")
    return hook


def unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite JSON number")
    return number


def invalid_constant(value):
    raise ValueError("nonfinite JSON number")


def check_private(info, kind):
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise TelyxError("backend_evidence_permissions")


def open_canonical_directory(path: Path):
    """Traverse the configured canonical path without following any symlink."""
    # O_PATH permits lookup through execute-only ancestors. Each component
    # is resolved relative to an already opened directory, so replacing an
    # ancestor with a symlink cannot redirect a later pathname lookup.
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open(path.anchor, flags)
    try:
        for name in path.parts[1:]:
            child = os.open(name, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        return directory
    except BaseException:
        os.close(directory)
        raise


def read_evidence(path, correlation, fields):
    """Read a single atomic publisher snapshot through a checked file descriptor."""
    path = Path(path)
    directory = fd = None
    try:
        directory = open_canonical_directory(path.parent)
        check_private(os.fstat(directory), stat.S_ISDIR)
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     dir_fd=directory)
        check_private(os.fstat(fd), stat.S_ISREG)
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            fd = None
            snapshot = json.load(stream, object_pairs_hook=unique_object,
                                 parse_float=finite_float, parse_constant=invalid_constant)
    except FileNotFoundError:
        raise TelyxError("backend_evidence_unavailable") from None
    except (OSError, UnicodeError):
        raise TelyxError("backend_evidence_unreadable") from None
    except (ValueError, RecursionError):
        raise TelyxError("backend_evidence_invalid") from None
    finally:
        if fd is not None:
            os.close(fd)
        if directory is not None:
            os.close(directory)
    if (not isinstance(snapshot, dict) or set(snapshot) != {"version", "records"}
            or type(snapshot["version"]) is not int or snapshot["version"] != 1
            or not isinstance(snapshot["records"], dict)):
        raise TelyxError("backend_evidence_invalid")
    if correlation not in snapshot["records"]:
        raise TelyxError("backend_correlation_missing")
    value = snapshot["records"][correlation]
    for key in fields:
        if isinstance(value, dict) and type(key) is str and key in value:
            value = value[key]
        elif isinstance(value, list) and type(key) is int and 0 <= key < len(value):
            value = value[key]
        else:
            raise TelyxError("backend_evidence_path_missing")
    # No raw source document, provider exception, path or credential enters the journal.
    # Exporters are responsible for excluding other application-specific secrets.
    try:
        if contains_token(value):
            raise TelyxError("backend_sensitive_evidence")
        encode(value).encode("utf-8")
    except (UnicodeError, ValueError, RecursionError):
        raise TelyxError("backend_evidence_invalid") from None
    return value


async def assert_backend(core, scope, args):
    req = BackendAssertion.model_validate(args)
    if contains_token(args):
        raise TelyxError("backend_sensitive_input")
    hook = hook_for(core, scope, req.hook)
    core.guard_evidence(scope)
    actual = await asyncio.to_thread(read_evidence, hook.path, req.correlation, req.path)
    core.guard_evidence(scope)
    passed = encode(actual) == encode(req.equals)
    response = {"ok": passed, "result": {
        "hook": req.hook, "correlation": req.correlation, "path": req.path,
        "source_kind": hook.kind, "source_fingerprint": digest(hook.model_dump()),
        "actual": actual, "expected": req.equals,
    }}
    if not passed:
        response["error"] = {"kind": "assertion_failed"}
    return response
