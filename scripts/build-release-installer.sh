#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.
# Build the release asset from the selected, reviewed Git commit.
set -euo pipefail
fail() { printf 'Telyx release installer: %s\n' "$*" >&2; exit 1; }
[[ $# == 1 ]] || fail "Usage: bash scripts/build-release-installer.sh COMMIT > telyx-install.sh"
revision=$(git rev-parse --verify --end-of-options "$1^{commit}") ||
    fail "The selected revision does not resolve to a commit."
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || fail "Expected a complete Git commit ID."
source=$(git show "$revision:bootstrap.sh") ||
    fail "The selected commit does not contain bootstrap.sh."
[[ $(grep -xc 'revision=""' <<< "$source") == 1 ]] ||
    fail "The selected bootstrap does not contain exactly one unpinned revision marker."
printf '%s\n' "$source" | sed "s/^revision=\"\"$/revision=\"$revision\"/"
