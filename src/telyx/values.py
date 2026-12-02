# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Canonical JSON identity and non-coercing field selection."""
import hashlib
import json

MISSING = object()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def same_json(left, right):
    return left is not MISSING and right is not MISSING and encode(left) == encode(right)


def select_path(value, path):
    for key in path:
        if isinstance(value, dict) and type(key) is str and key in value:
            value = value[key]
        elif isinstance(value, list) and type(key) is int and 0 <= key < len(value):
            value = value[key]
        else:
            return MISSING
    return value
