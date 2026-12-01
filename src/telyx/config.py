"""Private operator-owned state and explicit account/target selection."""
from __future__ import annotations

import fcntl
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class TelyxError(Exception):
    def __init__(self, kind: str, **details):
        super().__init__(kind)
        self.details = {"kind": kind, **details}


def private_stat(path: Path, *, directory=False):
    try:
        info = path.lstat()
    except OSError:
        raise TelyxError("private_state_missing") from None
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected_type(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise TelyxError("private_state_permissions")
    return info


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
    except (OSError, UnicodeError, ValueError):
        raise TelyxError("invalid_private_json") from None


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Network = Literal["main", "test"]


class TargetConfig(StrictModel):
    username: str = Field(min_length=1)
    bot_id: int | None = Field(default=None, gt=0)


class AccountConfig(StrictModel):
    network: Network
    api_file: str
    session_file: str
    user_id: int | None = Field(default=None, gt=0)
    targets: dict[str, TargetConfig]


class Config(StrictModel):
    accounts: dict[str, AccountConfig]


class APIConfig(StrictModel):
    api_id: int = Field(gt=0)
    api_hash: str = Field(min_length=1)


@dataclass
class Account:
    network: Network
    api: APIConfig
    session: Path
    user_id: int | None
    targets: dict[str, TargetConfig]


def load_accounts(state: Path) -> dict[str, Account]:
    try:
        config = Config.model_validate(read_private_json(state / "config.json"))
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
            api = APIConfig.model_validate(read_private_json(locate(account.api_file)))
            accounts[name] = Account(account.network, api, session.resolve(),
                                     account.user_id, account.targets)
        return accounts
    except ValidationError:
        raise TelyxError("invalid_account_config") from None


class FileLease:
    """Advisory Linux flock on the actual file/inode, not on an alias."""
    def __init__(self, path: Path, *, create=False):
        flags = os.O_CLOEXEC | os.O_NOFOLLOW | os.O_RDWR
        if create:
            flags |= os.O_CREAT
        self.fd = None
        try:
            self.fd = os.open(path, flags, 0o600)
            info = os.fstat(self.fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise TelyxError("private_state_permissions")
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise TelyxError("session_owner_active") from None
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
