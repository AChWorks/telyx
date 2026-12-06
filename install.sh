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
env_dir=""
default_venv="$root/.venv"
register_owner=""
register_local=true
menu=true
state=""
while (($#)); do
    case "$1" in
        --register-owner) [[ $# -ge 2 && -n "$2" ]] || { echo "Missing account after --register-owner." >&2; exit 2; }; register_owner="$2"; shift 2 ;;
        --default-venv) [[ $# -ge 2 && -n "$2" ]] || { echo "Missing default environment path." >&2; exit 2; }; default_venv="$2"; shift 2 ;;
        --no-launcher) register_local=false; shift ;;
        --no-menu) menu=false; shift ;;
        --venv) [[ $# -ge 2 && -n "$2" ]] || { echo "Missing path after --venv." >&2; exit 2; }; env_dir="$2"; shift 2 ;;
        --state) [[ $# -ge 2 && -n "$2" ]] || { echo "Missing path after --state." >&2; exit 2; }; state="$2"; shift 2 ;;
        --help) printf 'Usage: bash install.sh [--no-menu] [--no-launcher] [--state PATH] [--venv PATH] [--register-owner USER]\nInstall or update the current checkout; reuse its compatible virtual environment.\n'; exit 0 ;;
        *) printf 'Unknown option: %s. Use --help.\n' "$1" >&2; exit 2 ;;
    esac
done
if [[ -n "$env_dir" && "$env_dir" != /* && "$env_dir" != "~/"* ]]; then env_dir="$caller/$env_dir"; fi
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
# Root registration and explicit legacy-root upgrades only use a trusted
# system interpreter. The normal owner install may use any supported Python.
trusted_system_python() {
    system_python=""
    for candidate in /usr/bin/python3 /usr/local/bin/python3 /usr/bin/python3.[0-9]* /usr/local/bin/python3.[0-9]*; do
        [[ -x "$candidate" ]] || continue
        actual=$(/usr/bin/readlink -f -- "$candidate") || continue
        trusted=true
        [[ $(/usr/bin/stat -c '%u' -- "$candidate") == 0 ]] || continue
        for check in "$actual" "${candidate%/*}"; do
            while [[ "$check" != / ]]; do
                metadata=$(/usr/bin/stat -Lc '%u %a' -- "$check") || { trusted=false; break; }
                read -r owner mode <<< "$metadata"
                if [[ "$owner" != 0 ]] || (( (8#$mode & 022) != 0 )); then trusted=false; break; fi
                check="${check%/*}"; [[ -n "$check" ]] || check=/
            done
            $trusted || break
        done
        $trusted || continue
        if "$actual" -I -c 'import sys; raise SystemExit(sys.version_info < (3,11))'; then
            system_python="$candidate"; break
        fi
    done

    [[ -n "$system_python" ]] || return 1
    printf '%s\n' "$system_python"
}
if (( EUID == 0 )); then
    # Never select an interpreter or subprocess from an activated user venv.
    export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
    unset PYTHONPATH PYTHONHOME
    if [[ -z "$register_owner" && ( -z "$env_dir" || -z "$state" ) ]]; then
        fail "For an existing root-owned installation, explicitly select --venv and --state. For a shared non-root installation use --register-owner USER. No root runtime was created."
    fi
    selection_python=$(trusted_system_python) || fail "Administrative operations require a trusted system Python 3.11+."
    # The operator executes a trusted release or checkout; verify its source
    # paths before loading the helper or installing application code as root.
    "$selection_python" -I - "$root" <<'PY_TRUST' || fail "Use a trusted root-owned release or checkout for administrative operations."
import os, stat, sys
from pathlib import Path
root = Path(sys.argv[1])
def check(path, *, ancestor=False):
    info = path.lstat()
    if info.st_uid != 0 or stat.S_ISLNK(info.st_mode):
        raise SystemExit(f"Untrusted root source path: {path}")
    if info.st_mode & 0o022 and not (ancestor and stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX):
        raise SystemExit(f"Writable root source path: {path}")
for parent in reversed(root.parents):
    check(parent, ancestor=True)
check(root)
for item in (root / "install.sh", root / "scripts", root / "scripts/launcher.py"):
    check(item)
# Registration-only does not require the package sources.
if (root / "src").exists():
    for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE", "MANIFEST.in", "src"):
        check(root / name)
    for directory, dirs, files in os.walk(root / "src", followlinks=False):
        for name in dirs + files:
            check(Path(directory) / name)
PY_TRUST
fi
if [[ -n "$register_owner" ]]; then
    (( EUID == 0 )) || fail "Run system registration from a trusted checkout/release as an administrator."
    registration=(register-system --owner "$register_owner")
    [[ -z "$env_dir" ]] || registration+=(--venv "$env_dir")
    [[ -z "$state" ]] || registration+=(--state "$state")
    exec "$selection_python" -I "$root/scripts/launcher.py" "${registration[@]}"
fi

printf '\nTelyx | Installation and update\nhttps://github.com/AChWorks/telyx\n\n'
[[ -f pyproject.toml && -d src/telyx ]] || fail "Run this installer from a complete Telyx source checkout."
provision_python() {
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
}

# Resolve the selection before modifying any runtime, including legacy custom
# paths explicitly provided by the owner. The registered paths win as defaults.
if (( EUID != 0 )); then
    if ! selection_python=$(find_python no); then
        provision_python
        selection_python="$python"
    fi
fi
selection_args=(paths --default-venv "$default_venv")
# A bootstrap's temporary checkout does not conceal an applicable caller
# checkout. Only recognize a caller directory that is actually Telyx source.
if [[ "$caller" != "$root" && -f "$caller/pyproject.toml" &&
      -f "$caller/src/telyx/cli.py" && -f "$caller/install.sh" ]] &&
   grep -Eq '^[[:space:]]*name[[:space:]]*=[[:space:]]*"telyx"' "$caller/pyproject.toml"; then
    selection_args+=(--checkout-venv "$caller/.venv")
fi
$register_local || selection_args+=(--no-launcher)
[[ -z "$env_dir" ]] || selection_args+=(--venv "$env_dir")
[[ -z "$state" ]] || selection_args+=(--state "$state")
# NUL-delimited absolute paths; propagate helper failure.
selection_file=$(mktemp)
trap 'rm -f -- "$selection_file"' EXIT
"$selection_python" -I "$root/scripts/launcher.py" "${selection_args[@]}" > "$selection_file" ||
    fail "Could not select the intended installation; no runtime was changed."
mapfile -d '' -t selected_paths < "$selection_file"
rm -f -- "$selection_file"
trap - EXIT
[[ ${#selected_paths[@]} == 4 ]] || fail "Invalid installation selection."
env_dir="${selected_paths[0]}"
state="${selected_paths[1]}"
export XDG_CONFIG_HOME="${selected_paths[2]}"
export XDG_RUNTIME_DIR="${selected_paths[3]}"
# Old installed versions also need a clean current-owner service environment.
unset DBUS_SESSION_BUS_ADDRESS
# Publish a fresh directory only AFTER acquiring its lease and recording
# installer-owned initialization. A competing installer can never observe
# an unleased, markerless destination. The venv is initialized at its final
# path (Python virtual environments are not relocatable).
stage=""
cleanup_stage() {
    if [[ -n "$stage" && -d "$stage" && ! -L "$stage" ]]; then
        rm -f -- "$stage/.telyx-initializing"
        rmdir -- "$stage" 2>/dev/null || true
    fi
}
if [[ -e "$env_dir" || -L "$env_dir" ]]; then
    [[ -d "$env_dir" && ! -L "$env_dir" ]] || fail "The selected path is not a normal virtual environment. It was left untouched. Choose another path with --venv."
    lease_dir="$env_dir"
else
    # Confirm prerequisites before publishing a new environment.
    if ! python=$(find_python); then
        provision_python
    fi
    mkdir -p -- "$(dirname -- "$env_dir")" || fail "Could not create the environment parent directory."
    stage=$(mktemp -d -- "$(dirname -- "$env_dir")/.telyx-init.XXXXXXXX") ||
        fail "Could not prepare the environment directory."
    trap cleanup_stage EXIT
    (umask 077; printf 'Telyx environment initialization\n%s\n' "$env_dir" > "$stage/.telyx-initializing") ||
        fail "Could not record environment initialization."
    lease_dir="$stage"
fi
exec {install_fd}<"$lease_dir" || fail "Could not open the selected environment for installation."
"$selection_python" -I - "$install_fd" "$lease_dir" <<'PY_LEASE' || fail "Could not acquire the installation lock. If another installer is active, retry after it finishes."
import fcntl, os, stat, sys
try:
    fd = int(sys.argv[1])
    info, path = os.fstat(fd), os.lstat(sys.argv[2])
    if (not stat.S_ISDIR(path.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o022 or (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino)):
        raise OSError("Invalid installation directory")
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print("Another installer is using the selected environment.", file=sys.stderr)
    raise SystemExit(1)
except OSError as exc:
    print(f"Installation lock unavailable (errno {exc.errno}).", file=sys.stderr)
    raise SystemExit(1)
PY_LEASE
if [[ -n "$stage" ]]; then
    # Linux/coreutils no-clobber rename within one parent: do not replace
    # another installer's directory (or even an unrelated empty directory).
    # Retain the already acquired directory-inode lock across publication.
    mv -T --no-clobber -- "$stage" "$env_dir" ||
        fail "Could not publish the selected environment directory."
    [[ ! -e "$stage" ]] ||
        fail "Another installer or existing path won environment creation. Retry using the intended path."
    stage=""
    trap - EXIT
fi
initializing="$env_dir/.telyx-initializing"
if [[ -e "$initializing" || -L "$initializing" ]]; then
    # Recover ONLY a matching, private initialization marker. Existing
    # unrelated directories and damaged user-managed venvs remain untouched.
    "$selection_python" -I - "$env_dir" <<'PY_INITIALIZING' || fail "Invalid environment initialization record. The directory was preserved."
import os, stat, sys
from pathlib import Path
root = Path(sys.argv[1])
record = root / ".telyx-initializing"
info = record.lstat()
if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
        or record.read_bytes() != b"Telyx environment initialization\n" + os.fsencode(root) + b"\n"):
    raise SystemExit(1)
PY_INITIALIZING
    if ! python=$(find_python); then
        provision_python
    fi
    info "Using $("$python" --version). Initializing the private project environment."
    "$python" -m venv "$env_dir" || fail "Virtual environment initialization failed. Retry this installer after correcting the cause."
    python="$env_dir/bin/python"
    usable_python "$python" || fail "Virtual environment initialization is incomplete. Correct the cause and retry."
    "$python" -I -c 'import sys; assert sys.prefix != sys.base_prefix' ||
        fail "Virtual environment initialization is incomplete. Correct the cause and retry."
    "$python" -I -m pip --version >/dev/null 2>&1 ||
        fail "Virtual environment pip initialization is incomplete. Correct the cause and retry."
    rm -- "$initializing" || fail "Could not retire the initialization record. Retry the installer."
else
    [[ -f "$env_dir/pyvenv.cfg" ]] || fail "The selected path is not a normal virtual environment. It was left untouched. Choose another path with --venv."
    python="$env_dir/bin/python"
    usable_python "$python" || fail "Existing environment is incompatible or damaged (Python 3.11+ required). It was preserved; choose another path with --venv."
    "$python" -I -c 'import sys; assert sys.prefix != sys.base_prefix' || fail "Existing environment does not isolate Python packages."
    info "Reusing existing virtual environment."
fi
if ! "$python" -I -m pip --version >/dev/null 2>&1; then
    warn "pip is missing in the project environment; bootstrapping it with ensurepip."
    "$python" -I -m ensurepip || fail "Could not initialize pip in .venv. Existing environment was not removed."
fi
# Include all package inputs, not Git commit identity or unrelated docs/tests.
fingerprint=$("$python" -I - <<'PY'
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
    "$python" -I -m pip check >/dev/null 2>&1 &&
    "$python" -I - <<'PYTHON'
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
selected_state=$("$python" -I - "${state:-}" <<'PY_STATE'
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
if ! $managed && [[ -e "$selected_state/tunnel/update.json" || -L "$selected_state/tunnel/update.json" ]]; then
    fail "Managed update recovery record exists without tunnel settings. Preserve the state and recover the intended configuration before updating."
fi
if [[ -f "$stamp" && "$(cat "$stamp")" == "$fingerprint" ]] &&
   package_ready &&
   "$python" -I -m telyx.cli --help >/dev/null 2>&1; then
    info "Telyx and its dependencies are already ready. Nothing to install."
else
    printf 'Installing/updating Telyx from this checkout (reuse satisfied dependencies)...\n'
    # Advisory remediation is scoped to the selected venv and only to actual
    # package installs. No forced upgrade of already sufficient tooling.
    # Keep the operator's index/wheelhouse/constraints and offline choices.
    # The last fixed version among the reviewed pip advisories is 26.2
    # (CVE-2026-13346); see docs/TERMINAL.md. This is not a runtime minimum.
    if ! "$python" -I -m pip install --disable-pip-version-check --no-deps --only-binary=pip 'pip>=26.2'; then
        warn "Could not obtain the advisory-remediated pip version from the configured package sources. Continuing with the existing usable pip; review the installer security guidance in docs/TERMINAL.md."
    fi
    "$python" -I -m pip --version >/dev/null 2>&1 ||
        fail "pip could not start after the tooling check. Repair the selected environment before retrying; no managed services were paused by this attempt."
    if $managed; then
        if [[ -e "$selected_state/tunnel/update.json" || -L "$selected_state/tunnel/update.json" ]]; then
            # The previous package may be partly replaced or missing its
            # dependencies. Use the same verified managed-unit transaction
            # directly from trusted source, with stdlib only, to reestablish
            # the original stopped/disabled invariant before repairing it.
            "$selection_python" -I -S - "$root/src" "$selected_state" "$python" <<'PY_PAUSE' || fail "Could not verify and pause the retained managed update. The Telyx package was not changed."
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from telyx.managed_units import ManagedUnits
from telyx.private_state import TelyxError, state_directory
from telyx.diagnostic import exception_details
os.umask(0o077)
try:
    state = state_directory(Path(sys.argv[2]))
    manager = ManagedUnits(state, python=sys.argv[3])
    result = manager.pause_for_install(require_existing_update=True)
    print(json.dumps(result))
except Exception as exc:
    error = exc.details if isinstance(exc, TelyxError) else exception_details(exc)
    print(json.dumps({"ok": False, "error": error}), file=sys.stderr)
    raise SystemExit(1)
PY_PAUSE
        else
            "$python" -I -m telyx.cli "${args[@]}" tunnel update-pause ||
                fail "Could not safely stop the selected Telyx-managed services. The Telyx package was not changed."
        fi
    fi
    # No --upgrade or force-reinstall for dependencies. pip's resolver installs
    # only packages needed to satisfy this source's declared requirements.
    "$python" -I -m pip install --disable-pip-version-check --upgrade-strategy only-if-needed . ||
        fail "Package installation failed. Review the pip output above; the environment may be partly updated. Private account state is retained. Rerun the installer after correcting the failure to complete any pending service recovery."
    "$python" -I -m pip check || fail "Installed package requirements are inconsistent. Resolve the dependency errors above."
    package_ready || fail "Installed package does not match this checkout. Check the virtual environment."
    "$python" -I -m telyx.cli --help >/dev/null || fail "Installed Telyx could not start."
    printf '%s\n' "$fingerprint" > "$stamp"
    ready_message=true
fi
if $managed && [[ -e "$selected_state/tunnel/update.json" || -L "$selected_state/tunnel/update.json" ]]; then
    show_recovery() {
        # The verified new package can render the already captured result.
        # Keep unattended output and the original recovery decision intact.
        if [[ -t 1 ]]; then
            "$python" -I -c 'import json,sys; from telyx.presentation import write_cli_report; write_cli_report(json.load(sys.stdin), "tunnel", action="update-resume")' <<< "$recovery" ||
                printf '%s\n' "$recovery"
        else
            printf '%s\n' "$recovery"
        fi
    }
    if ! recovery=$("$python" -I -m telyx.cli "${args[@]}" tunnel update-resume --json); then
        show_recovery
        fail "Package installed, but local service recovery is incomplete. Rerun the installer or use the installed menu to edit or remove the local tunnel."
    fi
    show_recovery
    if "$python" -I -c 'import json,sys; raise SystemExit(not bool(json.load(sys.stdin).get("connection_error")))' <<< "$recovery"; then
        warn "Package and local services restored, but OpenAI rejected the tunnel connection. Use MCP Tunnel Management > Configure / edit tunnel to correct it."
    fi
    ready_message=true
fi
if $register_local; then
    "$selection_python" -I "$root/scripts/launcher.py" register-local --venv "$env_dir" --state "$state" ||
        fail "Package is installed, but native launcher registration failed. Resolve the reported collision and rerun."
fi
if $ready_message; then info "Telyx is ready."; fi
# Do not hold the installer lease while the operator uses the menu.
exec {install_fd}<&-
if $menu && [[ -t 0 && -t 1 ]]; then
    exec "$python" -I -m telyx.cli "${args[@]}" interactive --offer-tunnel
fi
if ! $register_local; then
    printf 'Start the menu: %q --state %q\n' "$env_dir/bin/telyx" "$state"
fi
