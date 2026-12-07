# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Narrow native Bot API transport with redacted provider diagnostics."""
from __future__ import annotations

import asyncio
import http.client
import json
import os
import re
import secrets
import stat
from pathlib import Path
from urllib.parse import quote

from .config import TelyxError, private_stat
from .diagnostic import exception_details
from .artifacts import BUFFER, disk_io

# Known credential fields use the same structural check as private token
# adoption. Telegram, not a guessed ID/secret length, verifies authorization.
TOKEN_PATTERN = re.compile(r"[0-9]+:[A-Za-z0-9_-]+")
WEBHOOK_SECRET_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
# Unstructured text has no authoritative token grammar: retain the existing
# heuristic for long token-like strings, plus explicit credential contexts.
# Do not interpret ordinary times, ratios or colon-delimited values as tokens.
REDACT_PATTERN = re.compile(r"(?<![0-9])[0-9]{5,}(?::|%3[aA])[A-Za-z0-9_-]{25,}")
# Identify explicit fields independently of the action-specific success
# grammar and the value delimiter. A malformed field cannot disappear
# from the ambiguity check merely because its value cannot be extracted.
TOKEN_FIELD_PATTERN = re.compile(
    r"\b(?:use\s+this\s+token\s+to\s+access\s+(?:the\s+)?http\s+api|"
    r"(?:bot|http\s+api)\s+token)\s*:",
    re.IGNORECASE,
)
TOKEN_CONTEXT_PATTERN = re.compile(
    r"(?:https?://api\.telegram\.org/bot|" + TOKEN_FIELD_PATTERN.pattern
    + r"\s*)([0-9]+(?::|%3[aA])[A-Za-z0-9_-]+)",
    re.IGNORECASE,
)


def _context_credentials(value):
    if isinstance(value, str):
        for match in TOKEN_CONTEXT_PATTERN.finditer(value):
            yield re.sub(r"%3[aA]", ":", match.group(1))
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _context_credentials(key)
            yield from _context_credentials(item)
    elif isinstance(value, list):
        for item in value:
            yield from _context_credentials(item)


def _redactor(value, known_tokens):
    # Limit exact-value protection to this projection. No global credential
    # index, length restriction or new guessing about ordinary text.
    tokens = set(known_tokens).union(_context_credentials(value))
    forms = {form for token in tokens for form in (
        token, token.replace(":", "%3A"), token.replace(":", "%3a"))}
    forms = sorted(forms, key=lambda v: (-len(v), v))

    def project(text):
        if not isinstance(text, str):
            return text
        # Keep actual credentials out of Python's process-wide regex cache.
        text = REDACT_PATTERN.sub("[redacted bot token]", text)
        for form in forms:
            text = text.replace(form, "[redacted bot token]")
        return text
    return project


def redact(value, *, known_tokens=()):
    return _redactor(value, known_tokens)(value)


def contains_token(value):
    if isinstance(value, str):
        return (REDACT_PATTERN.search(value) is not None
                or TOKEN_CONTEXT_PATTERN.search(value) is not None)
    if isinstance(value, dict):
        return any(contains_token(key) or contains_token(item) for key, item in value.items())
    if isinstance(value, list):
        return any(contains_token(item) for item in value)
    return False


def redact_json(value, *, known_tokens=()):
    """Project JSON without modifying the source or losing ordinary keys.

    Discover explicitly identified credentials before projecting any field
    so their other occurrences, including encoded forms and keys, cannot
    survive elsewhere in the same result.
    """
    project = _redactor(value, known_tokens)

    def visit(item):
        if isinstance(item, dict):
            result = {}
            reserved = {key for key in item if project(key) == key}
            for key, child in item.items():
                projected = project(key)
                if projected != key:
                    base = projected
                    suffix = 2
                    while projected in reserved or projected in result:
                        projected = f"{base} #{suffix}"
                        suffix += 1
                result[projected] = visit(child)
            return result
        if isinstance(item, list):
            return [visit(child) for child in item]
        return project(item)
    return visit(value)


def read_private_text(path: Path, *, unavailable_kind):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            meta = os.fstat(stream.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
                raise TelyxError("private_state_permissions")
            token = stream.read().strip()
    except (OSError, UnicodeError) as exc:
        raise TelyxError(unavailable_kind, **exception_details(exc)) from None
    return token


def read_token(path: Path):
    token = read_private_text(path, unavailable_kind="private_token_unavailable")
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


class MultipartFiles:
    """Native multipart fields with known sizes and streamed file content."""
    def __init__(self,params,files):
        boundary=secrets.token_hex(24)
        self.content_type="multipart/form-data; boundary="+boundary
        start=b""
        for name,value in params.items():
            if value is None:
                continue
            data=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False)
            start+=(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
                    +data+"\r\n").encode("utf-8")
        self.start=start
        self.parts=[]
        fields=set(params)
        for index,(field,filename,stream,size) in enumerate(files):
            if field in fields:
                raise TelyxError("duplicate_multipart_field")
            fields.add(field)
            if any(ord(char)<32 or ord(char)==127 for char in filename):
                raise TelyxError("invalid_multipart_filename")
            filename=filename.replace(chr(92),chr(92)*2).replace('"',chr(92)+'"')
            header=((b"\r\n" if index else b"")+
                (f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8"))
            self.parts.append((header,stream,size))
        self.end=f"\r\n--{boundary}--\r\n".encode("ascii")
        self.length=len(self.start)+sum(len(header)+size for header,_,size in self.parts)+len(self.end)

    def __iter__(self):
        yield self.start
        for header,stream,size in self.parts:
            yield header
            remaining=size
            while remaining:
                chunk=stream.read(min(BUFFER,remaining))
                if not chunk:
                    raise TelyxError("artifact_read_incomplete")
                remaining-=len(chunk)
                yield chunk
        yield self.end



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
        # A cancelled observation must not release the consumer lock while
        # its native getUpdates HTTP request is still running in a thread.
        if method=="getUpdates":
            return await disk_io(self._request,method,params)
        return await asyncio.to_thread(self._request, method, params)

    async def call_file(self, method, field, filename, stream, size, **params):
        # No caller-supplied HTTP method, URL, filename or arbitrary file
        # path. The lifecycle contracts choose these multipart fields.
        return await self.call_files(method,[(field,filename,stream,size)],**params)

    async def call_files(self,method,files,**params):
        # Files are opened by the typed actor/setting contract, not by an
        # arbitrary local path or provider URL. Keep streams alive until the
        # native HTTP request actually exits, including cancellation.
        return await disk_io(self._request,method,params,MultipartFiles(params,files))

    def _request(self, method, params, upload=None):
        # A provider long poll can legitimately occupy the socket for its
        # full native wait. Preserve the caller's separate transport budget.
        wait=params.get("timeout",0) if method=="getUpdates" else 0
        conn = http.client.HTTPSConnection("api.telegram.org", timeout=self.timeout+wait)
        phase = "request"
        status = None
        try:
            route = "/test/" if self.network == "test" else "/"
            body = json.dumps(params).encode() if upload is None else upload
            headers = ({"Content-Type": "application/json"} if upload is None else
                       {"Content-Type": upload.content_type, "Content-Length": str(upload.length)})
            conn.request("POST", "/bot" + quote(self._token, safe=":") + route + method,
                         body=body, headers=headers)
            phase = "response_headers"
            response = conn.getresponse()
            status = response.status
            phase = "response_body"
            data = json.loads(response.read())
        except (OSError, http.client.HTTPException, ValueError) as exc:
            details = {"method": method, "transport_phase": phase, **exception_details(exc)}
            if status is not None:
                details["http_status"] = status
            raise TelyxError("outcome_unknown", **details) from None
        finally:
            conn.close()
        if isinstance(data, dict):
            if 200 <= status < 300 and data.get("ok") is True and "result" in data:
                return data["result"]
            if 400 <= status < 500 and data.get("ok") is False:
                details = {"method": method, "http_status": status}
                if type(data.get("error_code")) is int:
                    details["provider_code"] = data["error_code"]
                description = data.get("description")
                if isinstance(description, str):
                    # Protect the exact credential and configured webhook
                    # secret, including short values; error URLs may carry
                    # credentials/secret paths. Never emit these in logs.
                    # Capture contextual credentials before removing URLs.
                    # Redact URLs before inserting space-containing credential
                    # markers, otherwise a URL's remaining path could survive.
                    known = (self._token, *_context_credentials(description))
                    description = re.sub(r"https?(?:://|%3a%2f%2f)[^\s<>]+",
                                         "[redacted URL]", description, flags=re.IGNORECASE)
                    description = redact(description, known_tokens=known)
                    secret = params.get("secret_token")
                    if isinstance(secret, str) and secret:
                        for form in {secret, quote(secret, safe="")}:
                            description = description.replace(form, "[redacted webhook secret]")
                    if method=="sendInvoice":
                        payload=params.get("payload")
                        if isinstance(payload,str) and payload:
                            for form in sorted({payload,quote(payload,safe="")},key=len,reverse=True):
                                description=description.replace(form,"[redacted invoice payload]")
                    # Invalid Unicode from a provider must not break the local journal.
                    details["provider_description"] = description.encode("utf-8", "replace").decode("utf-8")
                retry = data.get("parameters")
                if isinstance(retry, dict) and type(retry.get("retry_after")) is int:
                    details["retry_after"] = retry["retry_after"]
                raise TelyxError("provider_rejected", **details)
        raise TelyxError("outcome_unknown", method=method, http_status=status)
