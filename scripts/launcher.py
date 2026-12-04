#!/usr/bin/python3 -I
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Install and dispatch the native Linux command without importing Telyx as root."""
import argparse
import ast
import json
import os
from pathlib import Path
import pwd
import shlex
import shutil
import stat
import sys
import tempfile

# A generated launcher contains only this inert selection and the dispatcher.
# The template itself is executed only by the trusted source installer.
REGISTRATION = None
MARKER = "# Telyx native launcher registration v1\n"
SYSTEM = Path("/usr/local/bin/telyx")


class LauncherCollision(ValueError):
    """An unrelated command or an unsafe launcher location."""


class DamagedRegistration(ValueError):
    """A recognizable Telyx registration that cannot be trusted."""


def error(message):
    raise ValueError(message)


def owned_directory(path, uid, private=False):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid
            or info.st_mode & (0o077 if private else 0o022)):
        error(f"Incorrect ownership or permissions: {path}")


def protected_parent(path, *, allow_sticky=False):
    # System launchers require fully protected parents. An existing root
    # runtime may also be inside a root-owned sticky temporary directory.
    for parent in reversed(path.parents):
        if allow_sticky:
            info = parent.lstat()
            if stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and info.st_mode & stat.S_ISVTX:
                continue
        owned_directory(parent, 0)


def ensure_root_local_directory(path):
    # Create only missing components under protected root-owned ancestors.
    if not path.exists():
        ensure_root_local_directory(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
    protected_parent(path)
    owned_directory(path, 0)


def local_path(account):
    return Path(account.pw_dir) / ".local/bin/telyx"


def default_paths(account):
    return (Path(account.pw_dir) / ".local/share/telyx/venv",
            Path(account.pw_dir) / ".local/state/telyx")


def owner_base(account, value, fallback):
    # XDG base directories may legitimately be custom, absent or shared.
    # Only ignore an invalid relative value or a foreign directory which
    # the actual owner cannot traverse (e.g. an inherited root login path).
    path = Path(value) if value else Path(fallback)
    if not path.is_absolute():
        return Path(fallback)
    for part in (*reversed(path.parents), path):
        try:
            info = part.stat()
        except OSError:
            break
        if (stat.S_ISDIR(info.st_mode) and info.st_uid != account.pw_uid
                and not os.access(part, os.X_OK)):
            return Path(fallback)
    return path


def owner_runtime(account, value):
    # The generated launcher is self-contained, including before Telyx is
    # installed. Match TunnelManager's current-owner XDG runtime selection.
    if value:
        path = Path(value)
        if path.is_absolute():
            try:
                info = path.stat()
                if stat.S_ISDIR(info.st_mode) and info.st_uid == account.pw_uid:
                    return path
            except OSError:
                pass
    return Path("/run/user") / str(account.pw_uid)


def selection(account, venv, state, config=None, runtime=None):
    config = (config if config is not None else owner_base(
        account, os.environ.get("XDG_CONFIG_HOME"), Path(account.pw_dir) / ".config"))
    # Preserve an existing registration, including a temporarily absent
    # runtime. Resolve the effective directory again on each invocation.
    runtime = runtime if runtime is not None else owner_runtime(account, os.environ.get("XDG_RUNTIME_DIR"))
    return {"user": account.pw_name, "uid": account.pw_uid,
            "home": account.pw_dir, "venv": str(venv), "state": str(state),
            "config": str(Path(config).absolute()), "runtime": str(Path(runtime).absolute())}


def account_for(record):
    account = pwd.getpwnam(record["user"])
    if account.pw_uid != record["uid"] or account.pw_dir != record["home"]:
        error("Installation account changed. Register the intended owner again.")
    for key in ("home", "venv", "state", "config", "runtime"):
        if not Path(record[key]).is_absolute():
            error("Invalid installation path. Register the intended owner again.")
    return account


def resolve_path(value, default, account):
    if not value:
        return default
    if value.startswith("~/"):
        return Path(account.pw_dir) / value[2:]
    path = Path(value)
    if not path.is_absolute():
        return Path.cwd() / path
    return path


def read_registration(path, uid):
    """Read inert registration data, never execute the command."""
    if not path.exists() and not path.is_symlink():
        return None
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
        raise LauncherCollision(f"Launcher collision or unsafe ownership: {path}. Move or repair it explicitly.")
    with path.open(encoding="utf-8", errors="replace") as stream:
        shebang = stream.readline()
        if stream.readline() != MARKER:
            raise LauncherCollision(f"Unrelated executable at {path}; it was not overwritten.")
        line = stream.readline()
        try:
            if shebang == "#!/bin/sh\n":
                if not line.startswith("'''exec' ") or stream.readline() != "' '''\n":
                    raise ValueError("invalid launcher prologue")
                line = stream.readline()
            elif not shebang.startswith("#!"):
                raise ValueError("invalid shebang")
            if not line.startswith("REGISTRATION = "):
                raise ValueError("missing selection")
            record = ast.literal_eval(line[len("REGISTRATION = "):])
            account_for(record)
            # A truncated dispatcher is damaged even if its selection survived.
            body = stream.read()
            if ('\nif __name__ == "__main__":\n' not in body
                    or "\n            dispatch(REGISTRATION, sys.argv[1:])\n" not in body):
                raise ValueError("incomplete dispatcher")
            compile(body, str(path), "exec")
        except (ValueError, SyntaxError, KeyError, TypeError):
            raise DamagedRegistration(
                f"Damaged or obsolete Telyx registration at {path}. Restore or explicitly remove it."
            ) from None
    if record["uid"] != uid and uid != 0:
        raise DamagedRegistration(f"Unexpected installation owner in {path}.")
    return record


def shared_registration():
    if not SYSTEM.exists() and not SYSTEM.is_symlink():
        return None
    try:
        protected_parent(SYSTEM)
    except (OSError, ValueError) as exc:
        raise LauncherCollision(f"Unsafe shared launcher location: {SYSTEM}. {exc}") from None
    return read_registration(SYSTEM, 0)


def owner_environment(account):
    env = {key: value for key, value in os.environ.items()
           if key in ("TERM", "COLORTERM", "NO_COLOR", "LANG", "LANGUAGE")
           or key.startswith("LC_")}
    env.update(HOME=account.pw_dir, USER=account.pw_name, LOGNAME=account.pw_name,
               SHELL=account.pw_shell, PATH=str(Path(account.pw_dir) / ".local/bin")
               + ":/usr/local/bin:/usr/bin:/bin")
    return env


def switch_owner(account):
    if os.getuid() == 0 and account.pw_uid != 0:
        # Drop the real, effective and saved IDs before touching owner paths.
        os.initgroups(account.pw_name, account.pw_gid)
        os.setresgid(account.pw_gid, account.pw_gid, account.pw_gid)
        os.setresuid(account.pw_uid, account.pw_uid, account.pw_uid)
        if os.getresuid() != (account.pw_uid,) * 3 or os.getresgid() != (account.pw_gid,) * 3:
            error("Could not switch to the installation owner.")
        env = owner_environment(account)
        os.environ.clear()
        os.environ.update(env)
        if not os.access(".", os.X_OK):
            os.chdir(account.pw_dir)
    elif os.getuid() != account.pw_uid:
        error("This installation belongs to another user. Install Telyx as your own account.")


def apply_service_environment(record):
    # Both launch paths select the same unit directory and user manager.
    account = account_for(record)
    os.environ["XDG_CONFIG_HOME"] = str(owner_base(account, record["config"],
                                                   Path(account.pw_dir) / ".config"))
    runtime = owner_runtime(account, record["runtime"])
    os.environ["XDG_RUNTIME_DIR"] = str(runtime)
    # The application selects its own user-manager transport, including
    # headless managers. Do not probe or inherit another login's bus here.
    os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)


def validate_root_tree(root):
    """Validate only code reachable from the explicitly selected root runtime."""
    protected_parent(root, allow_sticky=True)
    owned_directory(root, 0)
    pending, seen = [root], set()
    while pending:
        directory = pending.pop()
        info = directory.stat()
        identity = (info.st_dev, info.st_ino)
        if identity in seen:
            continue
        seen.add(identity)
        for path in directory.iterdir():
            info = path.lstat()
            if info.st_uid != 0 or (not path.is_symlink() and info.st_mode & 0o022):
                error(f"Root-owned installation contains an untrusted path: {path}")
            if path.is_symlink():
                target = path.resolve(strict=True)
                protected_parent(target, allow_sticky=True)
                target_info = target.stat()
                if target_info.st_uid != 0 or target_info.st_mode & 0o022:
                    error(f"Root-owned installation contains an untrusted link: {path}")
                if target.is_dir():
                    pending.append(target)
            elif path.is_dir():
                pending.append(path)


def validate_root_location(path):
    # Check existing components even when an explicitly chosen private
    # state or service directory has not yet been initialized.
    existing = path
    while not existing.exists():
        existing = existing.parent
    protected_parent(existing, allow_sticky=True)
    owned_directory(existing, 0)


def validate_runtime(record):
    account = account_for(record)
    venv, state = Path(record["venv"]), Path(record["state"])
    if venv.resolve() != venv or state.resolve() != state:
        error("Selected installation path changed. Rerun the installer with the intended paths.")
    if not venv.is_dir():
        error(f"Registered environment is missing: {venv}. Rerun the installer as {account.pw_name}.")
    owned_directory(venv, account.pw_uid)
    if account.pw_uid == 0:
        # Only intentional continuity of an already existing root runtime.
        # Never load code writable by a non-root user in this path.
        validate_root_tree(venv)
        for key in ("state", "config", "runtime"):
            validate_root_location(Path(record[key]))
    if state.exists() or state.is_symlink():
        owned_directory(state, account.pw_uid, private=True)
    executable = venv / "bin/telyx"
    if not executable.exists():
        error(f"Registered Telyx executable is missing: {executable}. Rerun the installer as {account.pw_name}.")
    info = executable.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != account.pw_uid
            or info.st_mode & 0o022 or not os.access(executable, os.X_OK)
            or not (venv / "pyvenv.cfg").is_file()):
        error(f"Invalid Telyx runtime at {venv}. Rerun the installer as {account.pw_name}.")
    return executable


def dispatch(record, args):
    account = account_for(record)
    crossed = os.getuid() == 0 and account.pw_uid != 0
    switch_owner(account)
    executable = validate_runtime(record)
    os.environ.update(HOME=account.pw_dir, USER=account.pw_name, LOGNAME=account.pw_name)
    apply_service_environment(record)
    # Do not pass an administrator's extra inherited descriptors into the
    # application. Ordinary owner invocation retains existing CLI behavior.
    if crossed:
        for fd in os.listdir("/proc/self/fd"):
            if int(fd) > 2:
                try:
                    os.close(int(fd))
                except OSError:
                    pass
    # Explicit --state and explicit machine subcommands remain available.
    # Invoke the installed entry point with the private selected state.
    os.execv(str(executable), [str(executable), "--state", record["state"],
                             *(args or ["interactive"])])


def write_launcher(path, record, uid, interpreter):
    if uid == 0:
        if path == local_path(pwd.getpwuid(0)):
            ensure_root_local_directory(path.parent)
        protected_parent(path)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        owned_directory(path.parent, uid)
    old = read_registration(path, uid)
    if old is not None and old != record:
        error(f"Different installation already registered at {path}. "
              "Use the existing paths or explicitly remove its launcher before selecting another.")
    source = Path(__file__).read_text(encoding="utf-8")
    if uid == 0:
        header = f"#!{interpreter} -I\n" + MARKER
    else:
        # The selected Python path may contain whitespace and shell characters.
        # The POSIX shell/Python prologue encodes the path without evaluating it.
        encoded = "".join(f"\\0{byte:03o}" for byte in os.fsencode(interpreter))
        guard = ('if [ "$(/usr/bin/id -u)" != "$1" ]; then '
                 'echo "Telyx owner launcher: from root use the protected system command." >&2; '
                 'exit 1; fi; shift; exec "$@"')
        header = ("#!/bin/sh\n" + MARKER + "'''exec' /bin/sh -c "
                  + shlex.quote(guard) + f" telyx-owner {uid} "
                  + "\"$(printf '%b' '" + encoded + "')\" -I \"$0\" \"$@\"\n' '''\n")
    body = (header + f"REGISTRATION = {record!r}\n"
            + source.split("\n", 1)[1].replace("REGISTRATION = None\n", "", 1))
    if old == record and path.read_text(encoding="utf-8") == body and os.access(path, os.X_OK):
        return
    fd, temporary = tempfile.mkstemp(prefix=".telyx-launcher-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(body)
            os.fchmod(stream.fileno(), 0o755)
        # A new registration must not overwrite a concurrently created command.
        if old is None:
            os.link(temporary, path)
        else:
            os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def existing_default(paths, fallback, option, *, venv=False):
    """Reconcile only known applicable legacy paths, not arbitrary homes."""
    paths = list(dict.fromkeys(paths))
    existing = [p for p in paths if p.exists() or p.is_symlink()]
    if venv:
        # A Telyx runtime is stronger evidence than an otherwise unrelated
        # development environment. Interrupted Telyx installs count too.
        installed = [p for p in existing if (p / "bin/telyx").exists()
                     or (p / "bin/telyx").is_symlink()
                     or (p / ".telyx-install-fingerprint").exists()]
        existing = installed or existing
    if len(existing) > 1:
        error("Multiple applicable existing Telyx paths: "
              + ", ".join(map(str, existing)) + f". Select the intended {option} explicitly.")
    return existing[0] if existing else fallback


def selected_paths(account, venv, state, *, use_xdg=False, default_venv=None,
                   checkout_venv=None, private_install=False):
    local = None if private_install else read_registration(local_path(account), account.pw_uid)
    shared = None
    if not private_install:
        try:
            candidate = shared_registration()
            if candidate and candidate["uid"] == account.pw_uid:
                shared = candidate
        except LauncherCollision:
            # An unrelated global command does not prevent a private install.
            pass
        except DamagedRegistration as exc:
            # Never infer a new primary selection from broken metadata.
            if local is None and not (venv and state):
                raise
            print(f"Telyx launcher: {exc} Using the explicit/local selection only.", file=sys.stderr)
    if local and shared and local != shared:
        error("Local and shared launcher selections conflict. Repair registration before updating.")
    old = local or shared
    canonical_venv, canonical_state = default_paths(account)
    persistent, default_state = canonical_venv, canonical_state
    if use_xdg:
        data_home = os.environ.get("XDG_DATA_HOME")
        persistent = owner_base(account, data_home, canonical_venv.parents[1]) / "telyx/venv"
        default_state = owner_base(account, os.environ.get("XDG_STATE_HOME"),
                                   canonical_state.parent) / "telyx"
        # The bootstrap supplies its XDG-derived persistent fallback before
        # this owner-aware selection. Normalize that fallback too, but not
        # a separately selected checkout or an explicit --venv.
        if data_home and default_venv and Path(default_venv) == Path(data_home) / "telyx/venv":
            default_venv = persistent
    fallback = Path(default_venv) if default_venv else persistent
    if old:
        defaults = Path(old["venv"]), Path(old["state"])
    else:
        known = [persistent, canonical_venv, fallback]
        if checkout_venv:
            known.append(Path(checkout_venv))
        defaults = (
            fallback if venv else existing_default(known, fallback, "--venv", venv=True),
            default_state if state else existing_default(
                [default_state, canonical_state], default_state, "--state"),
        )
    raw = (resolve_path(venv, defaults[0], account),
           resolve_path(state, defaults[1], account))
    for path in raw:
        if path.is_symlink():
            error(f"Selected path is a symlink: {path}. Select its actual directory explicitly.")
    paths = tuple(path.resolve() for path in raw)
    for path, private in zip(paths, (False, True)):
        if path.exists():
            owned_directory(path, account.pw_uid, private=private)
    record = selection(account, *paths,
                       config=old["config"] if old else None,
                       runtime=old["runtime"] if old else None)
    if old and record != old:
        error("Selected paths differ from the registered installation. "
              "Use its existing paths, or --no-launcher for a separate explicitly selected environment.")
    return record


def command_diagnostic(record, resolved):
    """Verify PATH's selected command rather than merely its pathname."""
    local = local_path(account_for(record))
    if not resolved:
        return f"telyx is not on PATH. The owner launcher is {local}."
    path = Path(resolved).absolute()
    try:
        if path == local:
            actual = read_registration(local, record["uid"])
        elif path == SYSTEM:
            actual = shared_registration()
        else:
            return f"PATH resolves telyx to a different command: {path}."
    except (LauncherCollision, DamagedRegistration, OSError) as exc:
        return str(exc)
    if actual is None:
        return f"Resolved Telyx launcher is missing: {path}."
    if actual != record:
        return f"PATH resolves telyx to another installation at {path} (owner: {actual['user']})."
    if not os.access(path, os.X_OK):
        return f"Resolved Telyx launcher is not executable: {path}."
    return None


def register_system(account, venv, state):
    if os.getuid() != 0:
        error("System registration requires an administrator. Install as the owner first.")
    if account.pw_uid == 0 and not (venv and state):
        error("For a pre-existing root-owned installation, explicitly select --venv and --state.")
    # Resolve non-root owner-writable files only after dropping privileges
    # in the child. An explicitly selected root runtime is validated as such.
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read_fd)
        try:
            switch_owner(account)
            record = selected_paths(account, venv, state)
            validate_runtime(record)
            registered = read_registration(local_path(account), account.pw_uid)
            if not registered:
                try:
                    registered = shared_registration()
                except LauncherCollision:
                    pass
            if not state and not Path(record["state"]).exists() and registered != record:
                # Legacy installs have no persisted state selection. Require an
                # explicit state when the default does not exist.
                error("No existing default state found. Supply the intended --state PATH explicitly.")
            with os.fdopen(write_fd, "w") as stream:
                json.dump(record, stream)
        except Exception as exc:
            print(f"Telyx registration: {exc}", file=sys.stderr, flush=True)
            os._exit(1)
        os._exit(0)
    os.close(write_fd)
    with os.fdopen(read_fd) as stream:
        payload = stream.read()
    _, status = os.waitpid(pid, 0)
    if status or not payload:
        error("Selected installation could not be validated; system launcher unchanged.")
    record = json.loads(payload)
    # The child selection cannot change the privilege target.
    if account_for(record) != account:
        error("Installation owner mismatch.")
    interpreter = str(Path(sys.executable).absolute())
    protected_parent(Path(interpreter))
    protected_parent(Path(interpreter).resolve())
    info = Path(interpreter).stat()
    if (Path(interpreter).lstat().st_uid != 0 or info.st_uid != 0
            or info.st_mode & 0o022):
        error("System registration requires a trusted system Python interpreter.")
    write_launcher(SYSTEM, record, 0, interpreter)
    print(f"Shared launcher: {SYSTEM} (owner: {account.pw_name})")


def installer():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("paths", "register-local", "register-system"))
    parser.add_argument("--owner")
    parser.add_argument("--venv")
    parser.add_argument("--state")
    parser.add_argument("--default-venv")
    parser.add_argument("--checkout-venv")
    parser.add_argument("--no-launcher", action="store_true")
    args = parser.parse_args()
    account = pwd.getpwnam(args.owner) if args.owner else pwd.getpwuid(os.getuid())
    if args.action == "register-system":
        register_system(account, args.venv, args.state)
        return
    if account.pw_uid != os.getuid():
        error("Run installation as the selected owner, not as another account.")
    record = selected_paths(account, args.venv, args.state, use_xdg=True,
                            default_venv=args.default_venv, checkout_venv=args.checkout_venv,
                            private_install=args.no_launcher)
    if account.pw_uid == 0:
        if not (args.venv and args.state):
            error("To upgrade an existing root-owned installation, explicitly select --venv and --state. "
                  "Use --register-owner USER for a shared non-root installation.")
        # Do not create a fresh root-owned runtime.
        validate_runtime(record)
    if args.action == "paths":
        # A NUL-delimited result preserves spaces and other shell characters.
        selected = {**record,
                    "config": str(owner_base(account, record["config"], Path(account.pw_dir) / ".config")),
                    "runtime": str(owner_runtime(account, record["runtime"]))}
        sys.stdout.buffer.write(b"".join(os.fsencode(selected[k]) + b"\0"
                                         for k in ("venv", "state", "config", "runtime")))
        return
    validate_runtime(record)
    interpreter = (str(Path(sys.executable).absolute()) if account.pw_uid == 0
                   else str(Path(record["venv"]) / "bin/python"))
    write_launcher(local_path(account), record, account.pw_uid, interpreter)
    native = local_path(account)
    print(f"Native launcher: {native}")
    diagnostic = command_diagnostic(record, shutil.which("telyx"))
    if diagnostic:
        print(f"Telyx launcher: {diagnostic} Use the owner launcher directly or correct PATH precedence.",
              file=sys.stderr)
    print("Start the menu: " + (shlex.quote(str(native)) if diagnostic else "telyx"))


if __name__ == "__main__":
    try:
        if REGISTRATION is None:
            installer()
        else:
            dispatch(REGISTRATION, sys.argv[1:])
    except (OSError, ValueError, SyntaxError, KeyError, TypeError) as exc:
        print(f"Telyx launcher: {exc}", file=sys.stderr)
        sys.exit(1)
