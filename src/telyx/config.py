# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Private operator-owned state and explicit account/target selection."""
from __future__ import annotations

import fcntl
import json
import os
import pwd
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator, model_serializer

from .diagnostic import exception_details, validation_issues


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


def atomic_write(path, content, mode=0o600):
    if path.exists() or path.is_symlink():
        private_stat(path)
    fd, tmp = tempfile.mkstemp(prefix=".telyx-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
        os.replace(tmp, path)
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


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Network = Literal["main", "test"]


class TargetConfig(StrictModel):
    kind: Literal["bot","group","channel","user","self","community","monoforum"] = "bot"
    username: str | None = Field(default=None, min_length=1)
    peer_id: int | None = None
    bot_id: int | None = Field(default=None, gt=0)
    token_file: str | None = Field(default=None, min_length=1)
    webhook_secret_file: str | None = Field(default=None, min_length=1)
    provision_id: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def target_identity(self):
        if self.provision_id is not None and (self.kind != "bot" or self.token_file is None):
            raise ValueError("provisioned target requires a managed bot token destination")
        if self.kind == "bot":
            if self.peer_id is not None or (self.username is None and
                    (self.bot_id is None or any(v is not None for v in
                     (self.token_file, self.webhook_secret_file, self.provision_id)))):
                raise ValueError("bot target requires a username or a verified ID-only association without credentials")
        else:
            if self.peer_id is None or any(value is not None for value in
                                           (self.bot_id,self.token_file,self.webhook_secret_file)):
                raise ValueError("non-bot target requires a marked peer ID, not bot credentials")
            if self.kind in ("user", "self"):
                if self.peer_id <= 0:
                    raise ValueError("user context requires a positive native peer ID")
            elif self.peer_id >= 0:
                raise ValueError("group/channel context requires a negative marked peer ID")
        return self

    @model_serializer(mode="wrap")
    def compatible_shape(self, handler):
        result = handler(self)
        if self.kind == "bot":
            result.pop("kind",None)
            result.pop("peer_id",None)
        return result


class AccountAccess(StrictModel):
    """Opt-in application-level delegation on one enrolled account.

    Without an account-wide grant, access is scoped to registered peers.
    Custom null peer_ids is account-wide; an empty list permits no peers.
    """
    mode: Literal["full_management", "custom_access", "read_only"]
    methods: list[str] | None = None
    peer_ids: list[int] | None = None

    @model_validator(mode="after")
    def validate_selection(self):
        if self.mode != "custom_access":
            if self.methods is not None or self.peer_ids is not None:
                raise ValueError("method and peer selections belong to custom access")
        else:
            if self.methods is None or any(not name for name in self.methods):
                raise ValueError("custom access requires an explicit method selection")
            if len(set(self.methods)) != len(self.methods):
                raise ValueError("duplicate method selection")
            if self.peer_ids is not None and (any(mid == 0 for mid in self.peer_ids)
                    or len(set(self.peer_ids)) != len(self.peer_ids)):
                raise ValueError("peer selection requires distinct marked IDs")
        return self


class AccountConfig(StrictModel):
    network: Network
    api_file: str
    session_file: str
    user_id: int | None = Field(default=None, gt=0)
    targets: dict[str, TargetConfig]
    ai_access: AccountAccess | None = None


class BackendHookConfig(StrictModel):
    kind: Literal["json_file"]
    network: Network
    account: str = Field(min_length=1)
    target: str = Field(min_length=1)
    path: str = Field(min_length=1)


class RetentionConfig(StrictModel):
    # null disables expiry for that class; cleanup is explicitly operator-run.
    events_days: int | None = Field(default=30, gt=0)
    operations_days: int | None = Field(default=90, gt=0)
    scenarios_days: int | None = Field(default=90, gt=0)
    artifacts_days: int | None = Field(default=30, gt=0)
    message_peers_days: int | None = Field(default=90, gt=0)


class Config(StrictModel):
    accounts: dict[str, AccountConfig]
    backend_hooks: dict[str, BackendHookConfig] = Field(default_factory=dict)
    retention: RetentionConfig | None = None

    def registry_data(self):
        data = self.model_dump(exclude_none=True)
        if not self.backend_hooks:
            data.pop("backend_hooks", None)
        if self.retention is not None:
            # Null lifetime values mean deliberately disabled, not omitted.
            data["retention"] = self.retention.model_dump()
        return data


def config_validation_error(exc, model):
    issues = validation_issues(exc, model)
    if model is Config:
        for item, error in zip(issues, exc.errors(include_input=False, include_context=False, include_url=False)):
            loc = error["loc"]
            # Project only declared field names, never dictionary aliases,
            # rejected values or arbitrary extra fields.
            if len(loc) >= 3 and loc[0] == "accounts" and loc[2] in AccountConfig.model_fields:
                item["account_field"] = loc[2]
                if loc[2] == "targets" and len(loc) >= 5 and loc[4] in TargetConfig.model_fields:
                    item["target_field"] = loc[4]
            elif len(loc) >= 3 and loc[0] == "backend_hooks" and loc[2] in BackendHookConfig.model_fields:
                item["hook_field"] = loc[2]
            elif len(loc) >= 2 and loc[0] == "retention" and loc[1] in RetentionConfig.model_fields:
                item["retention_field"] = loc[1]
    return TelyxError("invalid_account_config",
                      stage="registry_validation" if model is Config else "api_config_validation",
                      issues=issues)


def validate_registry(value) -> Config:
    try:
        config = Config.model_validate(value)
        # Local import avoids coupling the base configuration models to
        # the action catalog at module import time.
        from .models import CORE_METHODS
        from .peers import peer_namespace
        supported = set(CORE_METHODS) | {"scenario_run", "scenario_status",
                                         "scenario_list", "scenario_cancel", "backend_assert", "status"}
        for account in config.accounts.values():
            grant = account.ai_access
            if grant is not None and grant.mode == "custom_access":
                if set(grant.methods) - supported:
                    raise TelyxError("authority_method_unknown")
                for marked in grant.peer_ids or ():
                    peer_namespace(marked)
        return config
    except ValidationError as exc:
        raise config_validation_error(exc, Config) from None


def load_config(path: Path) -> Config:
    return validate_registry(read_private_json(path))


def load_backend_hooks(state: Path, config: Config):
    hooks = {}
    for alias, hook in config.backend_hooks.items():
        account = config.accounts.get(hook.account)
        if (not alias or account is None or account.network != hook.network
                or hook.target not in account.targets):
            raise TelyxError("invalid_backend_hook_scope")
        path = (state / Path(hook.path).expanduser()).absolute()
        if not path.name:
            raise TelyxError("invalid_backend_hook_source")
        # The publisher may not have created the evidence file yet.
        private_stat(path.parent, directory=True)
        hooks[alias] = hook.model_copy(update={"path": str(path.parent.resolve() / path.name)})
    return hooks


class APIConfig(StrictModel):
    api_id: int = Field(gt=0)
    api_hash: str = Field(min_length=1)


def load_api_config(path: Path) -> APIConfig:
    try:
        return APIConfig.model_validate(read_private_json(path))
    except ValidationError as exc:
        raise config_validation_error(exc, APIConfig) from None


@dataclass
class Account:
    network: Network
    api: APIConfig
    session: Path
    user_id: int | None
    targets: dict[str, TargetConfig]
    ai_access: AccountAccess | None = None


def load_accounts(state: Path, config: Config | None = None) -> dict[str, Account]:
    try:
        if config is None:
            config = load_config(state / "config.json")
        accounts = {}
        inodes = set()
        for name, account in config.accounts.items():
            if not name or any(not key for key in account.targets):
                raise TelyxError("empty_identity_alias")
            def locate(value):
                return (state / Path(value).expanduser()).absolute()
            session = locate(account.session_file)
            info = private_stat(session)
            if session.suffix != ".session":
                raise TelyxError("session_file_extension")
            identity = (info.st_dev, info.st_ino)
            if identity in inodes:
                raise TelyxError("duplicate_session")
            inodes.add(identity)
            api = load_api_config(locate(account.api_file))
            targets = {}
            for alias, target in account.targets.items():
                if target.token_file is not None:
                    token = locate(target.token_file)
                    private_stat(token.parent, directory=True)
                    if token.exists() or token.is_symlink():
                        private_stat(token)
                    target = target.model_copy(update={"token_file": str(token.parent.resolve() / token.name)})
                if target.webhook_secret_file is not None:
                    secret = locate(target.webhook_secret_file)
                    private_stat(secret.parent, directory=True)
                    if secret.exists() or secret.is_symlink():
                        private_stat(secret)
                    target = target.model_copy(update={"webhook_secret_file": str(secret.parent.resolve() / secret.name)})
                targets[alias] = target
            accounts[name] = Account(account.network, api, session.resolve(),
                                     account.user_id, targets, account.ai_access)
        return accounts
    except ValidationError as exc:
        raise config_validation_error(exc, Config) from None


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


def registry_bytes(config):
    return (json.dumps(config.registry_data(), indent=2, ensure_ascii=False) + "\n").encode()


def session_replacement_matches(config, alias, network, session_file,
                                expected_user_id, desired_registry_sha256):
    """Match a committed replacement allowing only the verified actor pin."""
    account=config.accounts.get(alias)
    if (account is None or account.network!=network or account.session_file!=session_file
            or account.user_id is None
            or (expected_user_id is not None and account.user_id!=expected_user_id)):
        return False
    intended=config.model_copy(deep=True)
    intended.accounts[alias].user_id=expected_user_id
    import hashlib
    return hashlib.sha256(registry_bytes(intended)).hexdigest()==desired_registry_sha256


def publish_registry(state, config):
    atomic_write(state / "config.json", registry_bytes(config))
    directory = os.open(state, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def configure(state: Path, source: Path, *, expected_config=..., verify=None):
    """Validate and atomically install an operator-provided configuration offline.

    By default never authenticate, copy, rewrite or remove a session/token.
    The trusted operator may supply an identity verification callback under
    the same exclusive leases, before publishing a replacement registration. The same
    owner locks used by the core prevent conflicting local configuration work.
    An optional expected_config snapshot (bytes, or None for absent) detects
    concurrent registry changes before applying an interactive edit.
    """
    leases = []
    try:
        leases.append(FileLease(state / "core.lock", create=True))
        destination = state / "config.json"
        if expected_config is not ...:
            if destination.exists() or destination.is_symlink():
                private_stat(destination)
                current = destination.read_bytes()
            else:
                current = None
            if current != expected_config:
                raise TelyxError("registry_changed")
        config = load_config(source)
        accounts = load_accounts(state, config)
        load_backend_hooks(state, config)
        for account in accounts.values():
            leases.append(FileLease(account.session))
        if destination.exists() or destination.is_symlink():
            private_stat(destination)
        if verify is not None:
            verify(config, accounts)
        publish_registry(state, config)
        return {"ok": True, "accounts": {
            alias: {"network": account.network, "targets": list(account.targets)}
            for alias, account in accounts.items()}}
    finally:
        for lease in reversed(leases):
            lease.close()
