#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.
# Install/update this checkout only. Never upgrade the OS or fetch another checkout.
set -euo pipefail
caller="$PWD"
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
root="$PWD"
env_dir="$root/.venv"
menu=true
state=""
while (($#)); do
    case "$1" in
        --no-menu) menu=false; shift ;;
        --venv) [[ $# -ge 2 ]] || { echo "Missing path after --venv." >&2; exit 2; }; env_dir="$2"; shift 2 ;;
        --state) [[ $# -ge 2 ]] || { echo "Missing path after --state." >&2; exit 2; }; state="$2"; shift 2 ;;
        --help) printf 'Usage: bash install.sh [--no-menu] [--state PATH] [--venv PATH]\nInstall or update the current checkout; reuse its compatible virtual environment.\n'; exit 0 ;;
        *) printf 'Unknown option: %s. Use --help.\n' "$1" >&2; exit 2 ;;
    esac
done
if [[ "$env_dir" != /* ]]; then env_dir="$caller/$env_dir"; fi
if [[ -n "$state" && "$state" != /* && "$state" != "~/"* ]]; then state="$caller/$state"; fi
if [[ -t 1 && "${TERM:-dumb}" != dumb && -z "${NO_COLOR+x}" ]]; then
    green=$'\033[32m'; yellow=$'\033[33m'; red=$'\033[31m'; reset=$'\033[0m'
else
    green=""; yellow=""; red=""; reset=""
fi
info() { printf '%s%s%s\n' "$green" "$*" "$reset"; }
warn() { printf '%s%s%s\n' "$yellow" "$*" "$reset" >&2; }
fail() { printf '%sError: %s%s\n' "$red" "$*" "$reset" >&2; exit 1; }
usable_python() { "$1" -c 'import sys; raise SystemExit(sys.version_info < (3,11))' >/dev/null 2>&1; }
can_create_venv() { "$1" -c 'import venv,ensurepip; ensurepip.version()' >/dev/null 2>&1; }
find_python() {
    # Prefer the normal PATH interpreter, then installed versioned interpreters.
    local require_venv="${1:-yes}" candidate path
    if path=$(command -v python3 2>/dev/null) && usable_python "$path" &&
       { [[ "$require_venv" == no ]] || can_create_venv "$path"; }; then
        printf '%s\n' "$path"; return
    fi
    while IFS= read -r candidate; do
        [[ "$candidate" =~ ^python3\.[0-9]+$ ]] || continue
        path=$(command -v "$candidate") || continue
        if usable_python "$path" && { [[ "$require_venv" == no ]] || can_create_venv "$path"; }; then printf '%s\n' "$path"; return; fi
    done < <(compgen -c python3. | sort -Vu)
    return 1
}
printf '\nTelyx | Installation and update\nhttps://github.com/AChWorks/telyx\n\n'
[[ -f pyproject.toml && -d src/telyx ]] || fail "Run this installer from a complete Telyx source checkout."
if [[ -e "$env_dir" || -L "$env_dir" ]]; then
    [[ -d "$env_dir" && ! -L "$env_dir" && -f "$env_dir/pyvenv.cfg" ]] || fail "The selected path is not a normal virtual environment. It was left untouched. Choose another path with --venv."
    python="$env_dir/bin/python"
    usable_python "$python" || fail "Existing environment is incompatible or damaged (Python 3.11+ required). It was preserved; choose another path with --venv."
    "$python" -c 'import sys; assert sys.prefix != sys.base_prefix' || fail "Existing environment does not isolate Python packages."
    info "Reusing existing virtual environment."
else
    if ! python=$(find_python); then
        warn "No usable installed Python 3.11+ with venv/ensurepip was found."
        # Offer only missing Debian/Ubuntu packages, never upgrade the host.
        if command -v apt-cache >/dev/null && command -v apt-get >/dev/null && [[ -t 0 && -t 1 ]]; then
            packages=()
            if installed_python=$(find_python no); then
                # Request the matching venv package rather than another interpreter.
                version=$("$installed_python" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
                packages=("python$version-venv")
            else
                for candidate in $(apt-cache pkgnames python3. | grep -E '^python3\.[0-9]+$' | sort -Vr); do
                    minor=${candidate##*.}
                    ((minor >= 11)) || continue
                    apt-cache show "$candidate-venv" >/dev/null 2>&1 || continue
                    packages=("$candidate" "$candidate-venv")
                    break
                done
            fi
            (("${#packages[@]}" > 0)) || fail "No compatible package found in the current APT index. Install Python 3.11+ with its venv module, then rerun."
            missing=()
            for package in "${packages[@]}"; do
                if ! dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -qx 'install ok installed'; then
                    missing+=("$package")
                fi
            done
            (("${#missing[@]}" > 0)) || fail "Required packages are installed but unusable. Repair their Python/venv setup before retrying."
            printf 'Missing system packages: %s\n' "${missing[*]}"
            printf 'Install these packages with APT? [y/N] '
            read -r answer || fail "Installation cancelled."
            [[ "$answer" == [yY] || "$answer" == [yY][eE][sS] ]] || fail "Installation cancelled; no system packages changed."
            if ((EUID == 0)); then elevate=(); else command -v sudo >/dev/null || fail "Run the displayed package installation as an administrator."; elevate=(sudo); fi
            "${elevate[@]}" apt-get install --no-install-recommends --no-upgrade "${missing[@]}" || fail "APT could not install the missing packages. Check the package manager output; no automatic index refresh or OS upgrade was attempted."
            python=$(find_python) || fail "Installed Python is still unavailable. Check PATH and venv support."
        else
            fail "Install a supported Python 3.11+ interpreter with venv/ensurepip using your distribution, then rerun. No system changes were made."
        fi
    fi
    info "Using $("$python" --version). Creating a private project environment."
    "$python" -m venv "$env_dir" || fail "Virtual environment creation failed. Check disk space and Python venv support."
    python="$env_dir/bin/python"
fi
if ! "$python" -m pip --version >/dev/null 2>&1; then
    warn "pip is missing in the project environment; bootstrapping it with ensurepip."
    "$python" -m ensurepip || fail "Could not initialize pip in .venv. Existing environment was not removed."
fi
# Include all package inputs, not Git commit identity or unrelated docs/tests.
fingerprint=$("$python" - <<'PY'
import hashlib
from pathlib import Path
paths = [Path(p) for p in ("pyproject.toml", "README.md", "LICENSE", "NOTICE", "MANIFEST.in")]
paths += sorted(Path("src/telyx").rglob("*.py"))
h = hashlib.sha256()
for p in paths:
    h.update(str(p).encode() + b"\0" + p.read_bytes() + b"\0")
print(h.hexdigest())
PY
)
package_ready() {
    "$python" -m pip check >/dev/null 2>&1 &&
    "$python" - <<'PYTHON'
from importlib.util import find_spec
from pathlib import Path
spec = find_spec("telyx")
if spec is None or spec.origin is None:
    raise SystemExit(1)
source = Path("src/telyx")
installed = Path(spec.origin).parent
files = sorted(p.relative_to(source) for p in source.rglob("*.py"))
raise SystemExit(not (files == sorted(p.relative_to(installed) for p in installed.rglob("*.py"))
                      and all((source / f).read_bytes() == (installed / f).read_bytes() for f in files)))
PYTHON
}
stamp="$env_dir/.telyx-install-fingerprint"
args=()
if [[ -n "$state" ]]; then args+=(--state "$state"); fi
selected_state=$("$python" - "${state:-}" <<'PY_STATE'
import os, sys
from pathlib import Path
print(Path(sys.argv[1] or (Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "telyx")).expanduser().resolve())
PY_STATE
)
managed=false
ready_message=false
if [[ -e "$selected_state/tunnel/setup-pending.json" || -L "$selected_state/tunnel/setup-pending.json" ]]; then
    fail "An interrupted tunnel setup or removal is retained. Use the installed menu: MCP Tunnel Management > Configure / edit tunnel to recover it before updating."
fi
if [[ -e "$selected_state/tunnel/settings.json" || -L "$selected_state/tunnel/settings.json" ]]; then managed=true; fi
if [[ -f "$stamp" && "$(cat "$stamp")" == "$fingerprint" ]] &&
   package_ready &&
   "$python" -m telyx.cli --help >/dev/null 2>&1; then
    info "Telyx and its dependencies are already ready. Nothing to install."
else
    printf 'Installing/updating Telyx from this checkout (reuse satisfied dependencies)...\n'
    if $managed; then
        "$python" -I -m telyx.cli "${args[@]}" tunnel update-pause ||
            fail "Could not safely stop the selected Telyx-managed services. Existing package was not changed."
    fi
    # No --upgrade or force-reinstall for dependencies. pip's resolver installs
    # only packages needed to satisfy this source's declared requirements.
    "$python" -m pip install --disable-pip-version-check --upgrade-strategy only-if-needed . ||
        fail "Package installation failed. Review the pip output above; existing account state was not modified."
    "$python" -m pip check || fail "Installed package requirements are inconsistent. Resolve the dependency errors above."
    package_ready || fail "Installed package does not match this checkout. Check the virtual environment."
    "$python" -m telyx.cli --help >/dev/null || fail "Installed Telyx could not start."
    printf '%s\n' "$fingerprint" > "$stamp"
    ready_message=true
fi
if $managed && [[ -e "$selected_state/tunnel/update.json" || -L "$selected_state/tunnel/update.json" ]]; then
    if ! recovery=$("$python" -I -m telyx.cli "${args[@]}" tunnel update-resume); then
        printf '%s\n' "$recovery"
        fail "Package installed, but local service recovery is incomplete. Rerun the installer or use the installed menu to edit or remove the local tunnel."
    fi
    printf '%s\n' "$recovery"
    if "$python" -I -c 'import json,sys; raise SystemExit(not bool(json.load(sys.stdin).get("connection_error")))' <<< "$recovery"; then
        warn "Package and local services restored, but OpenAI rejected the tunnel connection. Use MCP Tunnel Management > Configure / edit tunnel to correct it."
    fi
    ready_message=true
fi
if $ready_message; then info "Telyx is ready."; fi
if $menu && [[ -t 0 && -t 1 ]]; then
    exec "$python" -m telyx.cli "${args[@]}" interactive --offer-tunnel
fi
printf 'Start the menu: %q -m telyx.cli' "$python"
printf ' %q' "${args[@]}" interactive
printf '\n'
