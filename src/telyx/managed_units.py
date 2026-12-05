# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Verified managed-unit ownership and update pause, without runtime dependencies.

The installed TunnelManager and the trusted source installer share this
transaction. The source recovery entry point can stop/disable ONLY the
units belonging to the selected environment and retained update intent,
even when the installed application package cannot import.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

from .private_state import (FileLease, TelyxError, atomic_write, private_stat,
                            read_private_json, sync_directory, xdg_base_directory)
from .diagnostic import exception_details


KEY_NAME = re.compile(r"key-[0-9a-f]{32}")
SAFE_CODE = re.compile(r"[a-zA-Z0-9_.-]{1,128}")


def exists(path):
    return path.exists() or path.is_symlink()


def supervisor_reason(output):
    output = output.lower()
    return ("permission_denied" if b"access denied" in output or b"permission denied" in output else
            "user_bus_unavailable" if (b"failed to connect to bus" in output or
                                       b"failed to connect to user scope bus" in output) else
            "unit_masked" if b"masked" in output else
            "unit_not_found" if b"not found" in output else "systemctl_failed")


def user_runtime_directory():
    """Resolve the current user's systemd runtime, not an inherited foreign session."""
    value = os.environ.get("XDG_RUNTIME_DIR")
    if value:
        path = Path(value)
        if path.is_absolute():
            try:
                info = path.stat()
                if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid():
                    return path
            except OSError:
                # runuser/su may retain an inaccessible administrator runtime.
                pass
    return Path("/run/user") / str(os.getuid())


def unit_arg(value):
    # systemd ExecStart syntax is not a shell. Prevent variable and specifier
    # expansion and preserve spaces, quotes and backslashes in actual paths.
    value = str(value)
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise TelyxError("tunnel_unit_path_invalid")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'


class ManagedUnits:
    def __init__(self, state, *, python=None, unit_dir=None, runtime_dir=None):
        self.state = Path(state).resolve()
        self.python = str(Path(python or sys.executable).absolute())
        self.root = self.state / "tunnel"
        self.settings = self.root / "settings.json"
        self.update_marker = self.root / "update.json"
        self.pending = self.root / "setup-pending.json"
        suffix = hashlib.sha256(os.fsencode(self.state)).hexdigest()[:24]
        self.core_unit = f"telyx-core-{suffix}.service"
        self.tunnel_unit = f"telyx-tunnel-{suffix}.service"
        self.runtime_name = f"telyx-tunnel-{suffix}"
        self.unit_dir = (Path(unit_dir) if unit_dir is not None else
                         xdg_base_directory("XDG_CONFIG_HOME", ".config") / "systemd/user")
        self.runtime_dir = Path(runtime_dir) if runtime_dir is not None else user_runtime_directory()
        self.health_socket = self.runtime_dir / self.runtime_name / "health.sock"

    def configured(self):
        return exists(self.settings)

    def validate_settings(self, data, *, require_key=True):
        if (not isinstance(data, dict) or set(data) != {"tunnel_id", "key_file", "client"}
                or not all(isinstance(v, str) and v for v in data.values())
                or not KEY_NAME.fullmatch(data["key_file"])
                or not Path(data["client"]).is_absolute()):
            raise TelyxError("tunnel_configuration_invalid", stage="tunnel_config")
        if require_key:
            private_stat(self.root / data["key_file"])
        return data

    def load(self):
        if not self.configured():
            raise TelyxError("tunnel_not_configured", stage="tunnel_config")
        private_stat(self.root, directory=True)
        return self.validate_settings(read_private_json(self.settings))

    def recovery_required(self):
        return exists(self.pending)

    def pending_operation(self):
        if not self.recovery_required():
            return None
        private_stat(self.root, directory=True)
        record = read_private_json(self.pending)
        return "remove" if isinstance(record, dict) and record.get("operation") == "remove" else "setup"

    def require_no_pending(self):
        operation = self.pending_operation()
        if operation == "remove":
            raise TelyxError("tunnel_removal_recovery_required", stage="removal_recovery")
        if operation == "setup":
            raise TelyxError("tunnel_setup_recovery_required", stage="setup_recovery")

    def ctl(self, *args, check=True):
        # Only the current user's manager. Never run a user-writable service
        # as root on behalf of another account.
        env = os.environ.copy()
        # Never reuse another login's bus address, including while logind
        # is still creating the selected runtime. systemctl can use the
        # private manager socket when the optional session bus is absent.
        env["XDG_RUNTIME_DIR"] = str(self.runtime_dir)
        env.pop("DBUS_SESSION_BUS_ADDRESS", None)
        try:
            bus = self.runtime_dir / "bus"
            if bus.exists():
                env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=" + str(bus)
            r = subprocess.run(["systemctl", "--user", *args], env=env,
                               capture_output=True, check=False)
        except OSError as exc:
            raise TelyxError("tunnel_supervisor_unavailable", stage="systemd",
                             **exception_details(exc)) from None
        if check and r.returncode:
            raise TelyxError("tunnel_supervisor_failed", stage="systemd", reason=supervisor_reason(r.stderr),
                             action=args[0], exit_code=r.returncode)
        return r

    def unit_contents(self):
        command = " ".join(unit_arg(a) for a in (self.python, "-I", "-m", "telyx.cli", "--state", self.state))
        base = "[Service]\nType=simple\nUMask=0077\nRestart=on-failure\nRestartSec=5s\n"
        return {
            self.core_unit: ("# Managed by Telyx\n[Unit]\nDescription=Telyx private core\n\n"
                + base + "ExecStart=" + command + " serve\n"
                "TimeoutStopSec=infinity\n\n[Install]\nWantedBy=default.target\n"),
            self.tunnel_unit: ("# Managed by Telyx\n[Unit]\nDescription=Telyx Secure MCP Tunnel\n"
                f"Wants={self.core_unit}\nAfter={self.core_unit}\n\n"
                + base + "ExecStart=" + command + " tunnel run\n"
                f"RuntimeDirectory={self.runtime_name}\nRuntimeDirectoryMode=0700\n"
                "TimeoutStopSec=90s\n\n[Install]\nWantedBy=default.target\n"),
        }

    def verify_units(self, *, allow_missing=False):
        try:
            for name, content in self.unit_contents().items():
                path = self.unit_dir / name
                if not exists(path):
                    if allow_missing:
                        continue
                    raise TelyxError("tunnel_unit_missing", stage="unit_validation")
                private_stat(path)
                if path.read_bytes() != content.encode():
                    raise TelyxError("tunnel_unit_conflict", stage="unit_validation")
        except OSError as exc:
            raise TelyxError("tunnel_supervisor_unavailable", stage="unit_validation",
                             reason="unit_access_failed", **exception_details(exc)) from None

    def service_state(self, name):
        r = self.ctl("show", name, "-p", "LoadState", "-p", "ActiveState", "-p", "SubState",
                     "-p", "UnitFileState", "-p", "Result", "-p", "ExecMainStatus",
                     "-p", "FragmentPath", "-p", "MainPID", "-p", "DropInPaths", check=False)
        values = dict(line.split("=", 1) for line in r.stdout.decode(errors="replace").splitlines() if "=" in line)
        if r.returncode and values.get("LoadState") != "not-found":
            raise TelyxError("tunnel_supervisor_unavailable", stage="systemd_status",
                             reason=supervisor_reason(r.stderr), exit_code=r.returncode)
        path = values.pop("FragmentPath", "")
        if values.get("LoadState") not in ("loaded", "not-found"):
            raise TelyxError("tunnel_unit_conflict", stage="systemd_status")
        if values.get("LoadState") == "loaded" and (Path(path) != self.unit_dir / name or values.get("DropInPaths")):
            raise TelyxError("tunnel_unit_conflict", stage="systemd_status")
        return {k: v for k, v in values.items()
                if k in {"LoadState", "ActiveState", "SubState", "UnitFileState", "Result", "ExecMainStatus", "MainPID"}
                and SAFE_CODE.fullmatch(v)}

    def active(self, name):
        # Potentially running: used to decide whether a stop is needed, not
        # as proof that a start or restoration has completed.
        return self.service_state(name).get("ActiveState") in ("active", "activating", "reloading", "deactivating", "refreshing")

    @staticmethod
    def running_service(state):
        return state.get("LoadState") == "loaded" and state.get("ActiveState") == "active"

    @staticmethod
    def stopped_service(state):
        return (state.get("ActiveState") in ("inactive", "failed") or
                state.get("LoadState") == "not-found" and state.get("ActiveState") is None)

    @staticmethod
    def boot_enabled(state):
        return state.get("UnitFileState", "").startswith("enabled")

    @staticmethod
    def validate_update(record):
        if (not isinstance(record, dict) or set(record) - {"active", "enabled", "restoring"}
                or not {"active", "enabled"} <= record.keys()
                or any(not isinstance(record[k], list) or len(record[k]) != 2
                       or any(type(x) is not bool for x in record[k]) for k in ("active", "enabled"))
                or ("restoring" in record and type(record["restoring"]) is not bool)):
            raise TelyxError("tunnel_update_state_invalid", stage="package_update")
        return record

    def read_update(self):
        if not exists(self.update_marker):
            return None
        private_stat(self.root, directory=True)
        return self.validate_update(read_private_json(self.update_marker))

    def write_update(self, record):
        atomic_write(self.update_marker, json.dumps(record).encode())
        sync_directory(self.root)

    def pause_core(self):
        self.verify_units()
        self.service_state(self.core_unit)
        self.service_state(self.tunnel_unit)
        tunnel_active = self.active(self.tunnel_unit)
        core_active = self.active(self.core_unit)
        if tunnel_active:
            self.ctl("stop", self.tunnel_unit)
        if core_active:
            self.ctl("stop", self.core_unit)
        return core_active, tunnel_active

    def pause_update(self):
        # The durable intent survives a cancelled/failed installer. A retry
        # must not forget which services were running before it stopped them.
        self.verify_units()
        # Verify the loaded identities (including fragment path and absence
        # of drop-ins) before changing either unit, also on retained retries.
        for name in (self.core_unit, self.tunnel_unit):
            self.service_state(name)
        previous = self.read_update()
        if previous is None:
            previous = {"active": [self.active(self.core_unit), self.active(self.tunnel_unit)],
                        "enabled": [self.service_state(name).get("UnitFileState") == "enabled"
                                    for name in (self.core_unit, self.tunnel_unit)]}
            self.write_update(previous)
        elif "restoring" in previous:
            # A subsequent package replacement must close the correction
            # window first without losing the original running/boot intent.
            self.write_update({k: v for k, v in previous.items() if k != "restoring"})
        else:
            sync_directory(self.root)
        # Prevent automatic boot of a partly updated environment. The marker
        # records the original enable state before either service changes.
        self.ctl("disable", self.tunnel_unit)
        self.ctl("disable", self.core_unit)
        self.pause_core()
        for name in (self.core_unit, self.tunnel_unit):
            service = self.service_state(name)
            if not self.stopped_service(service) or service.get("UnitFileState") != "disabled":
                raise TelyxError("tunnel_update_pause_incomplete", stage="package_update", service=service)
        return {"ok": True, "update_pending": True}

    def pause_for_install(self, *, require_existing_update=False):
        # Same manager lease, setup exclusion, private settings and exact
        # unit ownership checks as all native service mutations.
        private_stat(self.root, directory=True)
        lease = FileLease(self.root / "manager.lock", create=True)
        try:
            self.require_no_pending()
            self.load()
            if require_existing_update and self.read_update() is None:
                raise TelyxError("tunnel_update_state_invalid", stage="package_update")
            return self.pause_update()
        finally:
            lease.close()
