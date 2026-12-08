# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.


"""Shared native message page and update constructors."""
from datetime import datetime, timezone
from telethon import types


STAMP=datetime(2026,12,3,tzinfo=timezone.utc)


def page(rows):
    return types.messages.Messages(rows,[],[],[])


def updates(*rows):
    return types.Updates(list(rows),[],[],STAMP,1)
