#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.
# Fetch an exact upstream source commit, then delegate to the checkout installer.
set -euo pipefail
umask 077
repository=https://github.com/AChWorks/telyx.git
revision=""
venv="${XDG_DATA_HOME:-$HOME/.local/share}/telyx/venv"
args=()
usage() {
    if [[ -n "$revision" ]]; then
        printf 'Usage: telyx-install.sh [--revision COMMIT] [--no-menu] [--state PATH] [--venv PATH]\n'
        printf 'Release source commit: %s\n' "$revision"
    else
        printf 'Usage: bootstrap.sh --revision COMMIT [--no-menu] [--state PATH] [--venv PATH]\n'
    fi
    printf 'Install/update an exact Telyx source commit. Default environment: %s\n' "$venv"
    printf 'Requires Git and the checkout installer prerequisites. No release or OS upgrade is performed.\n'
}
fail() { printf 'Telyx bootstrap: %s\n' "$*" >&2; exit 1; }
while (($#)); do
    case "$1" in
        --revision) [[ $# -ge 2 ]] || fail "Missing commit after --revision."; revision="$2"; shift 2 ;;
        --venv) [[ $# -ge 2 && -n "$2" ]] || fail "Missing path after --venv."; venv="$2"; shift 2 ;;
        --state) [[ $# -ge 2 && -n "$2" ]] || fail "Missing path after --state."; args+=("$1" "$2"); shift 2 ;;
        --no-menu) args+=("$1"); shift ;;
        --help) usage; exit 0 ;;
        *) fail "Unknown option: $1. Use --help." ;;
    esac
done
# GitHub's current upstream repository uses SHA-1 commit IDs. Require the
# complete ID for this remote entry point, not a moving branch or tag.
[[ "$revision" =~ ^[0-9a-fA-F]{40}$ ]] || fail "Select the complete upstream commit ID with --revision."
revision="${revision,,}"
command -v git >/dev/null || fail "Install Git using your distribution, then rerun."
source_dir=$(mktemp -d "${TMPDIR:-/tmp}/telyx-source.XXXXXXXX") || fail "Could not create a temporary source directory."
trap 'rm -rf -- "$source_dir"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
git -C "$source_dir" init --quiet
git -C "$source_dir" remote add origin "$repository"
printf 'Fetching Telyx source %s\n' "$revision"
git -C "$source_dir" fetch --quiet --no-tags --depth=1 origin "$revision" ||
    fail "Could not fetch that upstream commit. Verify the revision and network access; existing environment and account state were not touched."
actual=$(git -C "$source_dir" rev-parse --verify 'FETCH_HEAD^{commit}') ||
    fail "The fetched source did not resolve to a commit."
[[ "$actual" == "$revision" ]] || fail "Fetched commit does not match the requested revision."
git -C "$source_dir" checkout --quiet --detach "$actual" || fail "Could not check out the verified source."
[[ -f "$source_dir/install.sh" ]] || fail "The selected commit has no checkout installer."
# Keep the persistent environment outside the disposable source, including
# when reusing a previously selected --venv. Preserve the caller's cwd/TTY.
bash "$source_dir/install.sh" --venv "$venv" "${args[@]}"
