# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Keep native Telethon DC discovery caches isolated by network."""
from telethon import TelegramClient, functions

from .config import TelyxError


async def verify_network(client, network):
    config = await client(functions.help.GetConfigRequest())
    if bool(config.test_mode) != (network == "test"):
        raise TelyxError("network_mismatch")
    return config


class NetworkClient(TelegramClient):
    """Native lookup, with a verified cache before delegating DC selection.

    Telethon 1.x stores the DC configuration on the concrete client class.
    A single class shared across Main/Test can otherwise select a DC from
    the other network (for example when fetching media from another DC).
    """
    async def _get_dc(self, dc_id, cdn=False):
        cls = type(self)
        if cls._config is None:
            cls._config = await verify_network(self, self.network)
        return await super()._get_dc(dc_id, cdn=cdn)


class MainClient(NetworkClient):
    network = "main"
    _config = None
    _cdn_config = None


class TestClient(NetworkClient):
    network = "test"
    _config = None
    _cdn_config = None


def native_client(network, *args, **kwargs):
    if network == "main":
        return MainClient(*args, **kwargs)
    if network == "test":
        return TestClient(*args, **kwargs)
    raise TelyxError("account_network_mismatch")
