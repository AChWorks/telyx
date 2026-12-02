# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Narrow native Bot API transport; never return provider text or token-bearing URLs."""
from __future__ import annotations

import asyncio
import http.client
import json
import os
import re
import stat
from pathlib import Path
from urllib.parse import quote

from .config import TelyxError, private_stat

# Known credential fields use the same structural check as private token
# adoption. Telegram, not a guessed ID/secret length, verifies authorization.
TOKEN_PATTERN = re.compile(r"[0-9]+:[A-Za-z0-9_-]+")
# Unstructured text has no authoritative token grammar: retain the existing
# heuristic for long token-like strings, plus explicit credential contexts.
# Do not interpret ordinary times, ratios or colon-delimited values as tokens.
REDACT_PATTERN = re.compile(r"(?<![0-9])[0-9]{5,}(?::|%3[aA])[A-Za-z0-9_-]{25,}")
TOKEN_CONTEXT_PATTERN = re.compile(
    r"(https?://api\.telegram\.org/bot|(?:use this token to access (?:the )?http api|"
    r"(?:bot |http api )token):\s*)([0-9]+(?::|%3[aA])[A-Za-z0-9_-]+)",
    re.IGNORECASE,
)


def redact(value):
    if not isinstance(value, str):
        return value
    value = TOKEN_CONTEXT_PATTERN.sub(r"\1[redacted bot token]", value)
    return REDACT_PATTERN.sub("[redacted bot token]", value)


def contains_token(value):
    if isinstance(value, str):
        return (REDACT_PATTERN.search(value) is not None
                or TOKEN_CONTEXT_PATTERN.search(value) is not None)
    if isinstance(value, dict):
        return any(contains_token(key) or contains_token(item) for key, item in value.items())
    if isinstance(value, list):
        return any(contains_token(item) for item in value)
    return False


def redact_json(value):
    """Project JSON results without modifying the underlying evidence.

    Sensitive keys in arbitrary assertion data must be redacted as well;
    preserve ordinary keys and avoid collisions with other projected keys.
    """
    if isinstance(value, dict):
        result = {}
        reserved = {key for key in value if not contains_token(key)}
        for key, item in value.items():
            projected = redact(key)
            if projected != key:
                base = projected
                suffix = 2
                while projected in reserved or projected in result:
                    projected = f"{base} #{suffix}"
                    suffix += 1
            result[projected] = redact_json(item)
        return result
    if isinstance(value, list):
        return [redact_json(item) for item in value]
    return redact(value)


def read_token(path: Path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            meta = os.fstat(stream.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
                raise TelyxError("private_state_permissions")
            token = stream.read().strip()
    except (OSError, UnicodeError):
        raise TelyxError("private_token_unavailable") from None
    # Do not send accidentally referenced API JSON/session/other secrets
    # to Telegram as a URL. Validate the intrinsic token shape, not a length.
    if not TOKEN_PATTERN.fullmatch(token):
        raise TelyxError("invalid_private_token")
    return token


def sync_directory(path: Path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stage_token(path: Path, token: str):
    private_stat(path.parent, directory=True)
    if not TOKEN_PATTERN.fullmatch(token):
        raise TelyxError("unconfirmed_token_format")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(token + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(path.parent)


class BotAPI:
    def __init__(self, token, network, timeout_seconds):
        if network not in ("main", "test"):
            raise TelyxError("network_mismatch")
        self._token = token
        self.network = network
        self.timeout = timeout_seconds

    async def call(self, method, **params):
        # The shared owner waits for mutation tasks on shutdown. No application
        # retries or redirects; http.client does not log token-bearing paths.
        return await asyncio.to_thread(self._request, method, params)

    def _request(self, method, params):
        conn = http.client.HTTPSConnection("api.telegram.org", timeout=self.timeout)
        try:
            route = "/test/" if self.network == "test" else "/"
            conn.request("POST", "/bot" + quote(self._token, safe=":") + route + method,
                         body=json.dumps(params).encode(),
                         headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            status = response.status
            data = json.loads(response.read())
        except (OSError, http.client.HTTPException, ValueError):
            raise TelyxError("outcome_unknown", method=method) from None
        finally:
            conn.close()
        if isinstance(data, dict):
            if 200 <= status < 300 and data.get("ok") is True and "result" in data:
                return data["result"]
            if 400 <= status < 500 and data.get("ok") is False:
                details = {"method": method, "http_status": status}
                if type(data.get("error_code")) is int:
                    details["provider_code"] = data["error_code"]
                retry = data.get("parameters")
                if isinstance(retry, dict) and type(retry.get("retry_after")) is int:
                    details["retry_after"] = retry["retry_after"]
                raise TelyxError("provider_rejected", **details)
        raise TelyxError("outcome_unknown", method=method, http_status=status)
