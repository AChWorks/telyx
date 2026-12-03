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
import stat
import sys
import tempfile

# A generated launcher contains only this inert selection and the dispatcher.
# The template itself is executed only by the trusted source installer.
REGISTRATION = None
MARKER = "# Telyx native launcher registration v1\n"
SYSTEM = Path("/usr/local/bin/telyx")


def error(message):
    raise ValueError(message)


def owned_directory(path, uid, private=False):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid
            or info.st_mode & (0o077 if private else 0o022)):
        error(f"Incorrect ownership or permissions: {path}")


def protected_parent(path):
    # Never create a privileged executable through a user-controlled path.
    for parent in reversed(path.parents):
        owned_directory(parent, 0)


def local_path(account):
    return Path(account.pw_dir) / ".local/bin/telyx"


def default_paths(account):
    return (Path(account.pw_dir) / ".local/share/telyx/venv",
            Path(account.pw_dir) / ".local/state/telyx")


def selection(account, venv, state, config=None, runtime=None):
    config = config or os.environ.get("XDG_CONFIG_HOME") or Path(account.pw_dir) / ".config"
    runtime = runtime or os.environ.get("XDG_RUNTIME_DIR") or Path("/run/user") / str(account.pw_uid)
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
    """Read inert selection data only; do not evaluate launcher code."""
    if not path.exists() and not path.is_symlink():
        return None
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
        error(f"Launcher collision or unsafe ownership: {path}. Move or repair it explicitly.")
    # All callers reading user-owned registration run as that user.
    with path.open(encoding="utf-8") as stream:
        if not stream.readline().startswith("#!") or stream.readline() != MARKER:
            error(f"Unrelated executable at {path}; it was not overwritten.")
        line = stream.readline()
    if not line.startswith("REGISTRATION = "):
        error(f"Damaged Telyx registration at {path}. Restore or explicitly remove it.")
    try:
        record = ast.literal_eval(line[len("REGISTRATION = "):])
        account_for(record)
    except (ValueError, SyntaxError, KeyError, TypeError):
        error(f"Damaged or obsolete Telyx registration at {path}. Restore or explicitly remove it.")
    if record["uid"] != uid and uid != 0:
        error(f"Unexpected installation owner in {path}.")
    return record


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
    os.environ["XDG_CONFIG_HOME"] = record["config"]
    runtime = Path(record["runtime"])
    os.environ["XDG_RUNTIME_DIR"] = str(runtime)
    if (runtime / "bus").exists() and runtime.stat().st_uid == os.getuid():
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=" + str(runtime / "bus")
    else:
        os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)


def validate_runtime(record):
    account = account_for(record)
    venv, state = Path(record["venv"]), Path(record["state"])
    if venv.resolve() != venv or state.resolve() != state:
        error("Selected installation path changed. Rerun the installer with the intended paths.")
    if not venv.is_dir():
        error(f"Registered environment is missing: {venv}. Rerun the installer as {account.pw_name}.")
    owned_directory(venv, account.pw_uid)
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
        protected_parent(path)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        owned_directory(path.parent, uid)
    old = read_registration(path, uid)
    if old is not None and old != record:
        error(f"Different installation already registered at {path}. "
              "Use the existing paths or explicitly remove its launcher before selecting another.")
    source = Path(__file__).read_text(encoding="utf-8")
    body = (f"#!{interpreter} -I\n" + MARKER
            + f"REGISTRATION = {record!r}\n"
            + source.split("\n", 1)[1].replace("REGISTRATION = None\n", "", 1))
    if old == record and path.read_text(encoding="utf-8") == body:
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


def selected_paths(account, venv, state, *, use_xdg=False, default_venv=None,
                   private_install=False):
    local = None if private_install else read_registration(local_path(account), account.pw_uid)
    shared = None
    if not private_install and (SYSTEM.exists() or SYSTEM.is_symlink()):
        try:
            protected_parent(SYSTEM)
            candidate = read_registration(SYSTEM, 0)
            if candidate and candidate["uid"] == account.pw_uid:
                shared = candidate
        except (OSError, ValueError, SyntaxError, KeyError, TypeError):
            # An unrelated global command does not prevent a private install.
            # System registration itself will report the collision.
            pass
    if local and shared and local != shared:
        error("Local and shared launcher selections conflict. Repair registration before updating.")
    old = local or shared
    defaults = default_paths(account)
    if use_xdg:
        defaults = (Path(os.environ.get("XDG_DATA_HOME", defaults[0].parents[1])) / "telyx/venv",
                    Path(os.environ.get("XDG_STATE_HOME", defaults[1].parent)) / "telyx")
    if default_venv:
        defaults = Path(default_venv), defaults[1]
    if old:
        defaults = Path(old["venv"]), Path(old["state"])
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


def register_system(account, venv, state):
    if os.getuid() != 0:
        error("System registration requires an administrator. Install as the owner first.")
    if account.pw_uid == 0:
        error("Register the non-root owner of the shared installation, not root.")
    # Resolve and validate owner-writable files only in an unprivileged child.
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read_fd)
        try:
            switch_owner(account)
            record = selected_paths(account, venv, state)
            validate_runtime(record)
            registered = read_registration(local_path(account), account.pw_uid)
            if not registered and SYSTEM.exists():
                try:
                    registered = read_registration(SYSTEM, 0)
                except (OSError, ValueError, KeyError, TypeError):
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
    parser.add_argument("--no-launcher", action="store_true")
    args = parser.parse_args()
    account = pwd.getpwnam(args.owner) if args.owner else pwd.getpwuid(os.getuid())
    if args.action == "register-system":
        register_system(account, args.venv, args.state)
        return
    if account.pw_uid != os.getuid():
        error("Run installation as the selected owner, not as another account.")
    record = selected_paths(account, args.venv, args.state, use_xdg=True,
                            default_venv=args.default_venv, private_install=args.no_launcher)
    if args.action == "paths":
        # A NUL-delimited result preserves spaces and other shell characters.
        sys.stdout.buffer.write(b"".join(os.fsencode(record[k]) + b"\0"
                                         for k in ("venv", "state", "config", "runtime")))
        return
    validate_runtime(record)
    interpreter = str(Path(sys.executable).absolute())
    write_launcher(local_path(account), record, account.pw_uid, interpreter)
    print(f"Native launcher: {local_path(account)}")


if __name__ == "__main__":
    try:
        if REGISTRATION is None:
            installer()
        else:
            dispatch(REGISTRATION, sys.argv[1:])
    except (OSError, ValueError, SyntaxError, KeyError, TypeError) as exc:
        print(f"Telyx launcher: {exc}", file=sys.stderr)
        sys.exit(1)
