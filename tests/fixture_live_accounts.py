# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.


"""Shared local Core and registration fixture without collected tests."""

import hashlib
import tempfile
from pathlib import Path
from telyx.config import FileLease
from telyx.core import Core
from fixture_core import config, FakeSession


class LiveAccountFixture:
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.state=Path(self.temp.name)
        config(self.state)
        self.core=Core(self.state,adapter=FakeSession)

    async def asyncTearDown(self):
        await self.core.close()
        self.temp.cleanup()

    def payload(self,alias="charlie",network="test"):
        path=self.state/(alias+".session")
        path.touch(mode=0o600,exist_ok=True)
        return {"network":network,"account":alias,"api_file":"alice.json",
                "session_file":path.name,"user_id":101,
                "expected_registry_sha256":hashlib.sha256(
                    (self.state/"config.json").read_bytes()).hexdigest()}

    async def add(self,p):
        return await self.core.dispatch("operator_account_add",p,trusted_caller="operator")


class FileLeaseContext:
    def __init__(self,path,*,create=False):
        self.lease=FileLease(path,create=create)
    def __enter__(self):
        return self.lease
    def __exit__(self,*args):
        self.lease.close()
