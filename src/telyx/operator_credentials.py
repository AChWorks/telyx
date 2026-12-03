# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Local operator credential provisioning; the registry still stores file references."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile

from .bot_api import TOKEN_PATTERN, WEBHOOK_SECRET_PATTERN
from .config import (APIConfig, TelyxError, atomic_write, load_api_config,
                     private_directory, private_stat)
from .diagnostic import exception_details
from .recovery import sync_directory
from .terminal import Back
from .values import digest


class CredentialFiles:
    def __init__(self, state):
        self.state = Path(state)

    def group(self, name, *, create=False):
        # Validate each managed directory, not just its leaf. Never follow a
        # symlink or use a user-supplied label as a filesystem component.
        path = self.state
        private_stat(path, directory=True)
        for part in ("credentials", name):
            path = path / part
            if create:
                private_directory(path)
                sync_directory(path.parent)
            elif path.exists() or path.is_symlink():
                private_stat(path, directory=True)
            else:
                return None
        return path

    def applications(self):
        root = self.group("api-applications")
        valid, invalid = {}, 0
        if root is None:
            return valid, invalid
        for directory in sorted(root.glob("app-*")):
            try:
                private_stat(directory, directory=True)
                label = directory / "name"
                private_stat(label)
                name = label.read_text(encoding="utf-8")
                if not name.strip():
                    raise ValueError()
                path = directory / "api.json"
                api = load_api_config(path)
            except (TelyxError, OSError, UnicodeError, ValueError):
                invalid += 1
                continue
            valid[str(path)] = f"{name} (API ID {api.api_id})"
        return valid, invalid

    def allocate(self, group, prefix):
        root = self.group(group, create=True)
        directory = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
        private_stat(directory, directory=True)
        sync_directory(root)
        return directory

    def create_application(self, name, api_id, api_hash):
        api = APIConfig(api_id=api_id, api_hash=api_hash)
        try:
            directory = self.allocate("api-applications", "app-")
            atomic_write(directory / "name", name.encode("utf-8"))
            path = directory / "api.json"
            # Publish the credentials last. An interrupted/incomplete record
            # is not offered for reuse; a completed record survives enrollment
            # cancellation or removal of its last account reference.
            atomic_write(path, (json.dumps(api.model_dump()) + "\n").encode())
            sync_directory(directory)
        except OSError as exc:
            raise TelyxError("credential_storage_failed", **exception_details(exc)) from None
        return str(path)

    def planned_bot_token(self, operation_id):
        # Reserve the *name* in the journal before any filesystem allocation.
        # Exact replay uses the same private destination, not another directory.
        return self.state / "credentials" / "bot-tokens" / (
            "bot-" + digest(["target_prepare", operation_id])) / "token"

    def prepare_bot_token(self, operation_id):
        path = self.planned_bot_token(operation_id)
        root = self.group("bot-tokens", create=True)
        private_directory(path.parent)
        sync_directory(root)
        if path.exists() or path.is_symlink():
            raise TelyxError("private_token_already_exists")
        return path

    def secret_path(self, field, value=None):
        if field == "token_file":
            group, prefix, filename = "bot-tokens", "bot-", "token"
            pattern = TOKEN_PATTERN
        elif field == "webhook_secret_file":
            group, prefix, filename = "webhook-secrets", "webhook-", "secret"
            pattern = WEBHOOK_SECRET_PATTERN
        else:
            raise ValueError("Unknown private credential field.")
        if value is not None and not pattern.fullmatch(value):
            raise TelyxError("invalid_private_token" if field == "token_file" else "invalid_webhook_secret")
        if value is None and field != "token_file":
            raise ValueError("A webhook secret value is required.")
        try:
            directory = self.allocate(group, prefix)
            path = directory / filename
            if value is not None:
                atomic_write(path, (value + "\n").encode())
                sync_directory(directory)
        except OSError as exc:
            raise TelyxError("credential_storage_failed", **exception_details(exc)) from None
        # An empty destination for a future bot is intentionally absent.
        # The existing bot lifecycle owns actual token creation/rotation.
        return str(path)


def hidden_value(terminal, prompt, validate, message):
    while True:
        try:
            value = terminal.secret(prompt).strip()
        except ValueError as exc:
            # Terminal.secret raises only safe local input/TTY messages.
            terminal.line(str(exc), "error")
            raise Back() from None
        if validate(value):
            return value
        terminal.line(message, "error")


def secret_entry(terminal, field):
    if field == "token_file":
        return hidden_value(terminal, "Bot Token (hidden)", TOKEN_PATTERN.fullmatch,
                            "Enter a Telegram bot token in ID:secret format.")
    if field == "webhook_secret_file":
        return hidden_value(terminal, "Webhook Secret (hidden)", WEBHOOK_SECRET_PATTERN.fullmatch,
                            "Use letters, digits, underscore or hyphen for the webhook secret.")
    raise ValueError("Unknown private credential field.")
