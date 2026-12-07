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
venv=""
default_venv="${XDG_DATA_HOME:-$HOME/.local/share}/telyx/venv"
register_owner=""
args=()
usage() {
    if [[ -n "$revision" ]]; then
        printf 'Usage: telyx-install.sh [--revision COMMIT] [--no-menu] [--no-launcher] [--state PATH] [--venv PATH] [--register-owner USER]\n'
        printf 'Release source commit: %s\n' "$revision"
    else
        printf 'Usage: bootstrap.sh --revision COMMIT [--no-menu] [--no-launcher] [--state PATH] [--venv PATH] [--register-owner USER]\n'
    fi
    printf 'Install/update an exact Telyx source commit. Default environment: %s\n' "$default_venv"
    printf 'Requires Git and the checkout installer prerequisites. No release or OS upgrade is performed.\n'
}
fail() { printf 'Telyx bootstrap: %s\n' "$*" >&2; exit 1; }
while (($#)); do
    case "$1" in
        --revision) [[ $# -ge 2 ]] || fail "Missing commit after --revision."; revision="$2"; shift 2 ;;
        --venv) [[ $# -ge 2 && -n "$2" ]] || fail "Missing path after --venv."; venv="$2"; shift 2 ;;
        --state) [[ $# -ge 2 && -n "$2" ]] || fail "Missing path after --state."; args+=("$1" "$2"); shift 2 ;;
        --register-owner) [[ $# -ge 2 && -n "$2" ]] || fail "Missing account after --register-owner."; register_owner="$2"; shift 2 ;;
        --no-menu|--no-launcher) args+=("$1"); shift ;;
        --help) usage; exit 0 ;;
        *) fail "Unknown option: $1. Use --help." ;;
    esac
done
# GitHub's current upstream repository uses SHA-1 commit IDs. Require the
# complete ID for this remote entry point, not a moving branch or tag.
[[ "$revision" =~ ^[0-9a-fA-F]{40}$ ]] || fail "Select the complete upstream commit ID with --revision."
revision="${revision,,}"
if (( EUID == 0 )); then
    export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
    unset PYTHONPATH PYTHONHOME
fi
if ! command -v git >/dev/null; then
    if command -v apt-get >/dev/null && command -v dpkg-query >/dev/null && [[ -t 0 && -t 1 ]]; then
        if [[ "$(dpkg-query -W -f='${Status}' git 2>/dev/null || true)" == "install ok installed" ]]; then
            fail "Git is installed but unavailable on PATH. Repair its setup, then rerun."
        fi
        printf 'Missing system package: git\n'
        printf 'Install this package with APT? [y/N] '
        read -r answer || fail "Installation cancelled."
        [[ "$answer" == [yY] || "$answer" == [yY][eE][sS] ]] || fail "Installation cancelled; no system packages changed."
        if ((EUID == 0)); then elevate=(); else command -v sudo >/dev/null || fail "Install Git as an administrator, then rerun."; elevate=(sudo); fi
        "${elevate[@]}" apt-get install --no-install-recommends --no-upgrade git ||
            fail "APT could not install Git. Check the package manager output; no automatic index refresh or OS upgrade was attempted."
        command -v git >/dev/null || fail "Git is still unavailable. Check PATH and the installation, then rerun."
    else
        fail "Install Git using your distribution, then rerun. No system changes were made."
    fi
fi
# Git hooks and callers may export repository-local paths. The temporary
# checkout must be independent of that repository, index and object store.
# Keep normal user/system Git configuration, including proxies and mirrors.
unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE GIT_OBJECT_DIRECTORY
unset GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_GRAFT_FILE GIT_SHALLOW_FILE GIT_PREFIX
unset GIT_IMPLICIT_WORK_TREE GIT_REPLACE_REF_BASE GIT_QUARANTINE_PATH
# Administrative registration executes only the pinned, root-owned source,
# not a checkout under another user's temporary-directory override.
scratch="${TMPDIR:-/tmp}"
if (( EUID == 0 )); then scratch=/tmp; fi
source_dir=$(mktemp -d "$scratch/telyx-source.XXXXXXXX") || fail "Could not create a temporary source directory."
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
if [[ -n "$register_owner" ]]; then
    [[ -f "$source_dir/scripts/launcher.py" ]] || fail "The selected revision does not support native registration."
    args+=(--register-owner "$register_owner")
elif [[ -f "$source_dir/scripts/launcher.py" ]]; then
    args=(--default-venv "$default_venv" "${args[@]}")
else
    # Older pinned releases know only the explicit --venv argument.
    [[ -n "$venv" ]] || venv="$default_venv"
fi
[[ -z "$venv" ]] || args=(--venv "$venv" "${args[@]}")
bash "$source_dir/install.sh" "${args[@]}"
