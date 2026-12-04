# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Optional operator-local Secure MCP Tunnel lifecycle on systemd Linux.

The native OpenAI client owns the transport; systemd owns process supervision.
There is no inbound listener, remote administration or independent session owner.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import httpx2 as httpx

from .config import (FileLease, TelyxError, atomic_write, private_directory,
                     private_stat, read_private_json, xdg_base_directory)
from .diagnostic import exception_details
from .local_api import request as core_request
from .recovery import sync_directory
from .surface import PUBLIC_METHODS

RELEASES = "https://api.github.com/repos/openai/tunnel-client/releases/latest"
DOWNLOAD_PREFIX = "https://github.com/openai/tunnel-client/releases/download/"
KEY_NAME = re.compile(r"key-[0-9a-f]{32}")
SAFE_CODE = re.compile(r"[a-zA-Z0-9_.-]{1,128}")


def exists(path):
    return path.exists() or path.is_symlink()


def connection_rejection(status):
    code = status.get("health", {}).get("control_plane", {}).get("poll_observations", {}).get("http_status")
    return code if code in (401, 403, 404) else None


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


def native_env():
    # Do not inherit another tunnel, credential, trace, HTTP target, or
    # configuration from the caller. Keep ordinary network/TLS and locale
    # settings; the selected private profile is the source of truth.
    exact = {"PATH", "HOME", "USER", "LOGNAME", "LANG", "TZ", "TMPDIR",
             "SSL_CERT_FILE", "SSL_CERT_DIR", "XDG_RUNTIME_DIR",
             "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY"}
    return {k: v for k, v in os.environ.items()
            if k.upper() in exact or k.startswith("LC_")}


def unit_arg(value):
    # systemd ExecStart syntax is not a shell. Prevent variable and specifier
    # expansion and preserve spaces, quotes and backslashes in actual paths.
    value = str(value)
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise TelyxError("tunnel_unit_path_invalid")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'


def native_command(args, *, stage, timeout=30):
    try:
        return subprocess.run([str(x) for x in args], capture_output=True,
                              env=native_env(), timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TelyxError("tunnel_command_failed", stage=stage, **exception_details(exc)) from None


def release_asset():
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    if platform.system() != "Linux" or not arch:
        raise TelyxError("tunnel_native_binary_required", stage="install_client")
    req = Request(RELEASES, headers={"Accept": "application/vnd.github+json",
                                    "User-Agent": "Telyx-tunnel-installer"})
    try:
        with urlopen(req, timeout=30) as response:
            release = json.load(response)
        tag = release["tag_name"]
        name = f"tunnel-client-{tag}-linux-{arch}.zip"
        asset, = [a for a in release["assets"] if a["name"] == name]
        url, digest = asset["browser_download_url"], asset["digest"]
        if url != DOWNLOAD_PREFIX + tag + "/" + name or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("unexpected release metadata")
        return url, digest[7:]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise TelyxError("tunnel_release_unavailable", stage="install_client",
                         **exception_details(exc)) from None


def install_native(destination):
    """Fetch the official platform asset only on explicit optional setup."""
    url, expected = release_asset()
    try:
        with tempfile.TemporaryDirectory(prefix=".native-", dir=destination.parent) as tmp:
            archive = Path(tmp) / "client.zip"
            digest = hashlib.sha256()
            with urlopen(Request(url, headers={"User-Agent": "Telyx-tunnel-installer"}), timeout=60) as response:
                if not response.geturl().startswith("https://"):
                    raise ValueError("unexpected download scheme")
                with archive.open("wb") as out:
                    while chunk := response.read(256 * 1024):
                        digest.update(chunk)
                        out.write(chunk)
            if digest.hexdigest() != expected:
                raise TelyxError("tunnel_release_digest_mismatch", stage="install_client")
            with ZipFile(archive) as package:
                entries = [i for i in package.infolist()
                           if not i.is_dir() and Path(i.filename).name == "tunnel-client"]
                if len(entries) != 1:
                    raise ValueError("unexpected archive layout")
                binary = Path(tmp) / "tunnel-client"
                with package.open(entries[0]) as source, binary.open("wb") as out:
                    shutil.copyfileobj(source, out)
                binary.chmod(0o700)
                verify_native(binary)
                if exists(destination):
                    raise TelyxError("tunnel_client_already_exists", stage="install_client")
                os.replace(binary, destination)
    except TelyxError:
        raise
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, BadZipFile) as exc:
        raise TelyxError("tunnel_install_failed", stage="install_client",
                         **exception_details(exc)) from None


def verify_native(binary):
    version = native_command([binary, "--version"], stage="client_version")
    help_result = native_command([binary, "run", "--help"], stage="client_capabilities")
    required = (b"--profile-file", b"--health.unix-socket", b"--control-plane.api-key")
    if version.returncode or help_result.returncode or not all(f in help_result.stdout + help_result.stderr for f in required):
        raise TelyxError("tunnel_client_incompatible", stage="client_capabilities",
                         exit_code=help_result.returncode)
    # Version output is process data, not a command or a credential.
    match = re.search(rb"\b[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.-]+)?", version.stdout)
    return match.group().decode("ascii") if match else "unknown"


class TunnelManager:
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

    def linger(self):
        try:
            r = subprocess.run(["loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value"],
                               capture_output=True, check=False)
        except OSError as exc:
            raise TelyxError("tunnel_supervisor_unavailable", stage="linger",
                             **exception_details(exc)) from None
        return r.returncode == 0 and r.stdout.strip() == b"yes"

    def ensure_supervisor(self, *, allow_linger=False):
        if not self.linger():
            if not allow_linger:
                raise TelyxError("tunnel_linger_required", stage="linger")
            # Operator explicitly approves the user-wide systemd linger setting.
            # Let loginctl use its ordinary local authorization mechanism.
            try:
                command = ["loginctl", "enable-linger", str(os.getuid())]
                r = subprocess.run(command, check=False)
                if r.returncode and os.getuid() and sys.stdin.isatty() and shutil.which("sudo"):
                    # Local interactive elevation only after the operator
                    # approved this exact loginctl change.
                    r = subprocess.run(["sudo", "--", *command], check=False)
            except OSError as exc:
                raise TelyxError("tunnel_linger_failed", stage="linger", **exception_details(exc)) from None
            if r.returncode or not self.linger():
                raise TelyxError("tunnel_linger_failed", stage="linger", exit_code=r.returncode)
        # logind may still be bringing up the manager after enable-linger.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = self.ctl("show-environment", check=False)
            if result.returncode == 0:
                return
            time.sleep(.2)
        raise TelyxError("tunnel_supervisor_unavailable", stage="systemd",
                         reason=supervisor_reason(result.stderr), exit_code=result.returncode)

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

    def install_units(self):
        self.verify_units(allow_missing=True)
        for name in self.unit_contents():
            state = self.service_state(name)
            if not exists(self.unit_dir / name) and state.get("LoadState") != "not-found":
                raise TelyxError("tunnel_unit_conflict", stage="unit_validation")
        self.unit_dir.mkdir(parents=True, exist_ok=True)
        for name, content in self.unit_contents().items():
            path = self.unit_dir / name
            if not exists(path):
                atomic_write(path, content.encode())
        self.ctl("daemon-reload")
        self.verify_units()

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

    def core_peer_pid(self):
        path = self.state / "api.sock"
        if not exists(path):
            return None
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(3)
            try:
                probe.connect(str(path))
            except (ConnectionRefusedError, FileNotFoundError):
                return None
            pid, uid, _ = struct.unpack("3i", probe.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != os.getuid():
                raise TelyxError("session_owner_active", stage="core_owner")
            return pid

    def core_owned(self):
        if not self.configured():
            return False
        self.verify_units()
        state = self.service_state(self.core_unit)
        peer = self.core_peer_pid()
        return peer is not None and str(peer) == state.get("MainPID") and state.get("ActiveState") == "active"

    def core_live(self):
        if not exists(self.state / "api.sock"):
            return False
        try:
            result = asyncio.run(asyncio.wait_for(core_request(self.state, "status"), timeout=5))
        except TimeoutError:
            raise TelyxError("tunnel_core_status_unconfirmed", stage="core_status") from None
        if result.get("ok"):
            return True
        return False

    def native_profile(self, data, *, health_socket=None):
        profile = {"config_version": 1,
                   "control_plane": {"base_url": "https://api.openai.com",
                                     "tunnel_id": data["tunnel_id"],
                                     "api_key": "file:" + str(self.root / data["key_file"])},
                   "health": {"listen_addr": "127.0.0.1:0"},
                   "log": {"level": "warn", "format": "json"},
                   "mcp": {"commands": [{"channel": "main", "command": shlex.join(
                       [self.python, "-I", "-m", "telyx.cli", "--state", str(self.state), "mcp", "--transport", "stdio"])}]}}
        if health_socket is not None:
            profile["health"]["unix_socket"] = str(health_socket)
        return profile

    def doctor(self, data=None):
        data = self.load() if data is None else data
        version = verify_native(data["client"])
        # Doctor binds a trial listener; use a distinct ephemeral local port.
        with tempfile.TemporaryDirectory(prefix=".doctor-", dir=self.root) as tmp:
            path = Path(tmp) / "profile.yaml"
            atomic_write(path, json.dumps(self.native_profile(data)).encode())
            r = native_command([data["client"], "doctor", "--profile-file", path, "--json", "--explain"],
                               stage="tunnel_doctor")
        try:
            result = json.loads(r.stdout)
            checks = [{"id": c["id"], "status": c["status"]} for c in result["checks"]
                      if isinstance(c.get("id"), str) and SAFE_CODE.fullmatch(c["id"])
                      and c.get("status") in ("pass", "warn", "fail", "skip", "PASS", "WARN", "FAIL", "SKIP")]
            required = {"config_source", "profile_load", "tunnel_id", "control_plane_api_key",
                        "mcp_target", "mcp_command_executable", "health_listener"}
            passed = {c["id"] for c in checks if c["status"].lower() == "pass"}
            ok = r.returncode == 0 and required <= passed and not any(c["status"].lower() == "fail" for c in checks)
        except (ValueError, KeyError, TypeError):
            raise TelyxError("tunnel_doctor_invalid", stage="tunnel_doctor",
                             exit_code=r.returncode) from None
        return {"ok": ok, "client_version": version, "checks": checks, "exit_code": r.returncode,
                "basis": "local_configuration_not_remote_authentication",
                **({} if ok else {"error": {"kind": "tunnel_doctor_failed", "stage": "tunnel_doctor"}})}

    def health(self):
        async def inspect():
            async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(self.health_socket)),
                                        base_url="http://localhost", timeout=3, trust_env=False) as client:
                live = await client.get("/healthz")
                ready = await client.get("/readyz")
                result = {"live": live.status_code == 200, "ready": ready.status_code == 200,
                          "ready_http_status": ready.status_code}
                for name in ("control-plane", "mcp"):
                    response = await client.get("/health/" + name)
                    if response.status_code != 200:
                        continue
                    value = response.json()
                    if value.get("schema_version") != 1:
                        continue
                    item = {k: v for k, v in value.items() if k in ("status", "state", "reason_code")
                            and isinstance(v, str) and SAFE_CODE.fullmatch(v)}
                    details = value.get("details", {})
                    if name == "mcp":
                        listing = details.get("tools_list", {})
                        names = listing.get("tool_names", [])
                        if listing.get("complete") is True and isinstance(names, list):
                            expected = {"telyx_" + method for method in PUBLIC_METHODS}
                            item["discovered_tools"] = len(set(n for n in names if isinstance(n, str)) & expected)
                            item["catalog_matches"] = set(n for n in names if isinstance(n, str)) == expected
                    else:
                        # Preserve only native typed health evidence, not raw
                        # URLs, request IDs, provider text or arbitrary values.
                        item["poll_observations"] = {k: v for k, v in details.items()
                            if k in ("consecutive_failures", "http_status", "current_poll_age_seconds",
                                     "configured_wait_seconds", "effective_wait_seconds", "deadline_seconds")
                            and type(v) in (int, float)}
                        item["poll_success_observed"] = item.get("status") == "ok"
                    result[name.replace("-", "_")] = item
                return result
        try:
            return asyncio.run(inspect())
        except (OSError, httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
            return {"live": False, "ready": False, "error": {"kind": "tunnel_health_unavailable",
                                                              **exception_details(exc)}}

    def status(self):
        try:
            self.require_no_pending()
        except TelyxError as exc:
            # A partially committed setup/removal is not an ordinary status.
            # Recovery remains discoverable even without a user service bus.
            return {"ok": False, "configured": self.configured(), "error": exc.details}
        result = self.current_status()
        update = self.read_update()
        if update is not None:
            result.update(update_pending=True,
                          update_phase="restoring_services" if update.get("restoring") else "package_update")
        return result

    def current_status(self):
        if not self.configured():
            return {"ok": True, "configured": False}
        self.load()
        self.verify_units()
        core = self.service_state(self.core_unit)
        tunnel = self.service_state(self.tunnel_unit)
        health = self.health() if tunnel.get("ActiveState") == "active" else {"live": False, "ready": False}
        return {"ok": True, "configured": True, "core_service": core, "tunnel_service": tunnel,
                "auto_start": tunnel.get("UnitFileState") == "enabled", "linger": self.linger(),
                "health": health, "basis": "local_service_and_native_health_observations"}

    def require_no_update(self):
        if exists(self.update_marker):
            raise TelyxError("tunnel_update_pending", stage="package_update")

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

    def verified_update(self):
        # update-resume is the installer's handoff after package integrity
        # checks. No service startup/correction during package replacement.
        update = self.read_update()
        if update is not None and not update.get("restoring"):
            self.require_no_update()
        return update

    def start_core(self, *, configuring=False):
        self.verified_update()
        if not configuring:
            self.require_no_pending()
        self.verify_units()
        peer = self.core_peer_pid()
        state = self.service_state(self.core_unit)
        if peer is not None and str(peer) != state.get("MainPID"):
            raise TelyxError("session_owner_active", stage="tunnel_core_start")
        self.ctl("start", self.core_unit)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.core_owned() and self.core_live():
                return
            if not self.active(self.core_unit):
                break
            time.sleep(.1)
        raise TelyxError("tunnel_core_not_ready", stage="tunnel_core_start",
                         service=self.service_state(self.core_unit))

    def start_observation(self, status, *, final=False):
        """Interpret one status snapshot as a start action, not an inspection."""
        control = status["health"].get("control_plane", {})
        code = connection_rejection(status)
        core, tunnel = status["core_service"], status["tunnel_service"]
        failure = None
        if code is not None:
            failure = {"kind": "tunnel_control_plane_rejected", "http_status": code}
        elif tunnel.get("LoadState") == "not-found" or self.stopped_service(tunnel):
            failure = {"kind": "tunnel_start_failed"}
        elif core.get("LoadState") == "not-found" or self.stopped_service(core):
            failure = {"kind": "tunnel_core_not_ready"}
        if failure:
            return {**status, "ok": False, "connection_confirmed": False,
                    "error": {"stage": "tunnel_start", **failure}}
        running = self.running_service(core) and self.running_service(tunnel)
        confirmed = running and status["health"].get("ready") and control.get("poll_success_observed")
        if confirmed or final and running:
            # Local service startup does not require continuous remote
            # connectivity. The health evidence separately reports polling.
            return {**status, "connection_confirmed": bool(confirmed)}
        if final:
            return {**status, "ok": False, "connection_confirmed": False,
                    "outcome": "outcome_unknown",
                    "error": {"kind": "tunnel_start_unconfirmed", "stage": "tunnel_start"}}
        return None

    def start(self, *, updating=False, configuring=False):
        if updating:
            self.verified_update()
        else:
            self.require_no_update()
        if not configuring:
            self.require_no_pending()
        self.ensure_supervisor()
        self.start_core(configuring=configuring)
        self.service_state(self.tunnel_unit)
        self.ctl("start", self.tunnel_unit)
        # Native initial long poll normally waits up to 30s. This is a
        # management wait, not a restriction on subsequent tool calls.
        deadline = time.monotonic() + 40
        while True:
            status = self.current_status()
            result = self.start_observation(status, final=time.monotonic() >= deadline)
            if result is not None:
                return result
            time.sleep(.2)

    def stop(self):
        self.verify_units()
        self.service_state(self.tunnel_unit)
        self.ctl("stop", self.tunnel_unit)
        status = self.status()
        if status["ok"] and not self.stopped_service(status["tunnel_service"]):
            return {**status, "ok": False, "outcome": "outcome_unknown",
                    "error": {"kind": "tunnel_stop_unconfirmed", "stage": "tunnel_stop"}}
        return status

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

    def resume_core(self, previous, *, updating=False):
        core_active, tunnel_active = previous
        if tunnel_active:
            return self.start(updating=updating)
        if core_active:
            self.start_core()

    def pause_update(self):
        # The durable intent survives a cancelled/failed installer. A retry
        # must not forget which services were running before it stopped them.
        self.verify_units()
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

    def update_service_error(self, previous, status):
        expected_active = (any(previous["active"]), previous["active"][1])
        for name, service, active, enabled in zip(
                ("core", "tunnel"), (status["core_service"], status["tunnel_service"]),
                expected_active, previous["enabled"]):
            restored = self.running_service(service) if active else (
                service.get("LoadState") == "loaded" and self.stopped_service(service))
            boot_restored = service.get("UnitFileState") == ("enabled" if enabled else "disabled")
            if not restored or not boot_restored:
                return {"kind": "tunnel_update_restore_incomplete", "stage": "package_update",
                        "service": name, "expected_active": active, "expected_enabled": enabled}
        return None

    def resume_update(self):
        previous = self.read_update()
        if previous is None:
            return {"ok": True, "update_pending": False}
        if not previous.get("restoring"):
            previous = {**previous, "restoring": True}
            self.write_update(previous)
        result = self.resume_core(previous["active"], updating=True)
        rejection = None
        if result is not None and not result["ok"]:
            if result["error"]["kind"] != "tunnel_control_plane_rejected":
                return {**result, "update_pending": True}
            rejection = result["error"]
        for name, enabled in zip((self.core_unit, self.tunnel_unit), previous["enabled"]):
            self.ctl("enable" if enabled else "disable", name)
        status = self.current_status()
        error = self.update_service_error(previous, status)
        if error:
            return {**status, "ok": False, "update_pending": True, "error": error,
                    **({"connection_error": rejection} if rejection else {})}
        if previous["active"][1]:
            observation = self.start_observation(status, final=True)
            if observation["ok"]:
                status = observation
                if status["connection_confirmed"]:
                    rejection = None
            elif observation["error"]["kind"] == "tunnel_control_plane_rejected":
                rejection = observation["error"]
            else:
                return {**observation, "update_pending": True}
            if rejection:
                # Package and local running/boot state are restored, even
                # when remote authentication needs operator correction.
                # This is NOT a successful tunnel start/restart outcome.
                status = {**status, "connection_confirmed": False, "connection_error": rejection}
        self.update_marker.unlink()
        sync_directory(self.root)
        return {**status, "local_services_restored": True, "update_pending": False}

    def action(self, action):
        if action == "status":
            return self.status()
        if action == "doctor":
            self.require_no_pending()
            return self.doctor()
        if not exists(self.root):
            if action == "remove":
                return {"ok": True, "configured": False}
            if action != "recover":
                self.load()
        private_stat(self.root, directory=True)
        lease = FileLease(self.root / "manager.lock", create=True)
        try:
            if action in ("remove", "recover") and self.pending_operation() == "remove":
                return self.finish_removal()
            if action == "recover":
                self.restore_setup()
                return self.status()
            self.require_no_pending()
            if action == "remove" and not self.configured():
                return {"ok": True, "configured": False}
            self.load()
            if action not in ("update-pause", "update-resume", "stop", "remove"):
                self.require_no_update()
            return {
                "start": self.start, "stop": self.stop, "restart": self.restart,
                "enable": lambda: self.auto_start(True), "disable": lambda: self.auto_start(False),
                "remove": self.remove, "update-pause": self.pause_update,
                "update-resume": self.resume_update,
            }[action]()
        finally:
            lease.close()

    def remove(self):
        self.verified_update()
        data = self.load()
        self.verify_units()
        for name in self.unit_contents():
            self.service_state(name)
        # Reuse the private manager transaction/lease. Record the exact
        # selected configuration before stopping or deleting anything.
        atomic_write(self.pending, json.dumps({"operation": "remove", "configuration": data}).encode())
        sync_directory(self.root)
        return self.finish_removal()

    def finish_removal(self):
        record = read_private_json(self.pending)
        if (not isinstance(record, dict) or set(record) != {"operation", "configuration"}
                or record["operation"] != "remove"):
            raise TelyxError("tunnel_removal_recovery_invalid", stage="removal_recovery")
        data = self.validate_settings(record["configuration"], require_key=False)
        update = self.verified_update()
        if self.configured() and read_private_json(self.settings) != data:
            raise TelyxError("tunnel_removal_recovery_conflict", stage="removal_recovery")
        key = self.root / data["key_file"]
        if exists(key):
            private_stat(key)
        # A missing unit/key is allowed only after this exact removal intent.
        # Verify all remaining files and manager ownership before any action.
        self.verify_units(allow_missing=True)
        names = (self.tunnel_unit, self.core_unit)
        states = {name: self.service_state(name) for name in names}
        for name in names:
            if not exists(self.unit_dir / name) and (
                    not self.stopped_service(states[name]) or self.boot_enabled(states[name])):
                raise TelyxError("tunnel_removal_recovery_conflict", stage="removal_recovery",
                                 service=states[name])
        for name in names:
            if not exists(self.unit_dir / name):
                continue
            if not self.stopped_service(states[name]):
                self.ctl("stop", name)
            self.ctl("disable", name)
            service = self.service_state(name)
            if not self.stopped_service(service) or service.get("UnitFileState") != "disabled":
                raise TelyxError("tunnel_removal_incomplete", stage="removal_recovery", service=service)
        try:
            self.verify_units(allow_missing=True)
            for name in names:
                (self.unit_dir / name).unlink(missing_ok=True)
            if self.unit_dir.exists():
                sync_directory(self.unit_dir)
            # Retry reload even if both files disappeared before the interruption.
            self.ctl("daemon-reload")
            for name in names:
                service = self.service_state(name)
                if not self.stopped_service(service) or self.boot_enabled(service):
                    raise TelyxError("tunnel_removal_incomplete", stage="removal_recovery", service=service)
            if exists(key):
                private_stat(key)
                key.unlink()
            self.settings.unlink(missing_ok=True)
            # Explicit removal supersedes the optional service restoration.
            # Never retire the update record before exact cleanup completes.
            if update is not None:
                self.update_marker.unlink(missing_ok=True)
            # Commit the cleanup before retiring the intent; an interruption
            # before this point can always resume with the original record.
            sync_directory(self.root)
            self.pending.unlink()
        except OSError as exc:
            raise TelyxError("tunnel_removal_incomplete", stage="removal_recovery",
                             **exception_details(exc)) from None
        # Registry, Telegram sessions, journals, shared client and user-wide
        # linger are deliberately outside this selected removal transaction.
        return {"ok": True, "configured": False}

    def restart(self):
        stopped = self.stop()
        return self.start() if stopped["ok"] else stopped

    def auto_start(self, enabled):
        self.verify_units()
        self.service_state(self.tunnel_unit)
        self.ctl("enable" if enabled else "disable", self.tunnel_unit)
        return self.status()

    def restore_setup(self):
        """Roll back the exact private transaction, including after a lost TTY."""
        record = read_private_json(self.pending)
        fields = {"old", "candidate", "previous_active", "previous_core", "previous_enabled", "new_units", "new_key"}
        if (not isinstance(record, dict) or not fields <= record.keys() or set(record) - fields - {"update"}
                or any(type(record[k]) is not bool for k in
                       ("previous_active", "previous_core", "previous_enabled"))
                or not isinstance(record["new_units"], list)
                or any(name not in self.unit_contents() for name in record["new_units"])):
            raise TelyxError("tunnel_setup_recovery_invalid", stage="setup_recovery")
        update = record.get("update")
        if update is not None:
            if not isinstance(update, dict) or set(update) != {"previous", "target"}:
                raise TelyxError("tunnel_setup_recovery_invalid", stage="setup_recovery")
            previous, target = (self.validate_update(update[k]) for k in ("previous", "target"))
            if (not previous.get("restoring") or not target.get("restoring")
                    or self.read_update() not in (previous, target)):
                raise TelyxError("tunnel_setup_recovery_conflict", stage="setup_recovery")
        old = self.validate_settings(record["old"]) if record["old"] is not None else None
        candidate = record["candidate"]
        # After interrupted rollback the new key may already be gone. The
        # candidate metadata still identifies the only removable reference.
        if (not isinstance(candidate, dict) or set(candidate) != {"tunnel_id", "key_file", "client"}
                or not isinstance(candidate.get("key_file"), str)
                or not KEY_NAME.fullmatch(candidate["key_file"])
                or record["new_key"] not in (None, candidate["key_file"])
                or old is not None and record["new_key"] == old["key_file"]):
            raise TelyxError("tunnel_setup_recovery_invalid", stage="setup_recovery")
        current = read_private_json(self.settings) if self.configured() else None
        if current not in (old, candidate):
            raise TelyxError("tunnel_setup_recovery_conflict", stage="setup_recovery")
        self.verify_units(allow_missing=True)
        self.ctl("daemon-reload")
        # Only act on exact managed units still present. An absent newly
        # created file can mean rollback already removed it.
        for name in (self.tunnel_unit, self.core_unit):
            if exists(self.unit_dir / name):
                self.service_state(name)
        if exists(self.unit_dir / self.tunnel_unit):
            self.ctl("stop", self.tunnel_unit)
            self.ctl("disable", self.tunnel_unit)
        if not record["previous_core"] and exists(self.unit_dir / self.core_unit):
            self.ctl("stop", self.core_unit)
        if old is not None:
            atomic_write(self.settings, json.dumps(old).encode())
        elif self.configured():
            self.settings.unlink()
        for name in record["new_units"]:
            path = self.unit_dir / name
            if exists(path):
                private_stat(path)
                if path.read_bytes() != self.unit_contents()[name].encode():
                    raise TelyxError("tunnel_unit_conflict", stage="setup_recovery")
                path.unlink()
        self.ctl("daemon-reload")
        if update is not None:
            # A rejected/failed old connection may not be restartable. The
            # update record already owns restoration; finish configuration
            # rollback without requiring that rejected connection to work.
            self.ctl("disable", self.core_unit)
            self.write_update(previous)
        else:
            if record["previous_core"]:
                self.start_core(configuring=True)
            if record["previous_enabled"]:
                self.ctl("enable", self.tunnel_unit)
            if record["previous_active"]:
                self.ctl("start", self.tunnel_unit)
                service = self.service_state(self.tunnel_unit)
                if not self.running_service(service):
                    kind = "tunnel_start_failed" if self.stopped_service(service) else "tunnel_start_unconfirmed"
                    raise TelyxError(kind, stage="setup_recovery", service=service)
        if record["new_key"] is not None:
            path = self.root / record["new_key"]
            if exists(path):
                private_stat(path)
                path.unlink()
        self.pending.unlink()

    def configure(self, tunnel_id, key=None, *, auto_start=True, allow_linger=False):
        if not isinstance(tunnel_id, str) or not tunnel_id.strip() or (key is not None and
                (not isinstance(key, str) or not key.strip())):
            raise TelyxError("tunnel_configuration_invalid", stage="tunnel_input")
        private_directory(self.root)
        lease = FileLease(self.root / "manager.lock", create=True)
        new_key = self.root / ("key-" + uuid4().hex) if key is not None else None
        old = None
        transaction = None
        previous_active = False
        previous_enabled = False
        previous_core = False
        new_units = []
        try:
            self.require_no_pending()
            update = self.verified_update()
            self.ensure_supervisor(allow_linger=allow_linger)
            self.verify_units(allow_missing=True)
            if self.configured():
                old = self.load()
                self.verify_units()
                previous_active = self.active(self.tunnel_unit)
                previous_core = self.active(self.core_unit)
                previous_enabled = self.service_state(self.tunnel_unit).get("UnitFileState") == "enabled"
            elif self.core_peer_pid() is not None:
                raise TelyxError("session_owner_active", stage="tunnel_core_start")
            elif any(exists(self.unit_dir / name) for name in self.unit_contents()):
                raise TelyxError("tunnel_unit_conflict", stage="unit_validation")
            new_units = [name for name in self.unit_contents() if not exists(self.unit_dir / name)]
            binary = Path(old["client"]) if old else None
            if binary is None:
                installed = self.root / "tunnel-client"
                if exists(installed):
                    private_stat(installed)
                    binary = installed
                elif found := shutil.which("tunnel-client"):
                    binary = Path(found).absolute()
                else:
                    install_native(installed)
                    binary = installed
            if new_key is not None:
                atomic_write(new_key, (key.strip() + "\n").encode())
            elif old is None:
                raise TelyxError("tunnel_configuration_invalid", stage="tunnel_input")
            data = {"tunnel_id": tunnel_id.strip(), "key_file": new_key.name if new_key else old["key_file"],
                    "client": str(binary)}
            doctor = self.doctor(data)
            if not doctor["ok"]:
                raise TelyxError("tunnel_doctor_failed", stage="tunnel_doctor", checks=doctor["checks"])
            transaction = {"old": old, "candidate": data, "previous_active": previous_active,
                           "previous_core": previous_core, "previous_enabled": previous_enabled,
                           "new_units": new_units, "new_key": new_key.name if new_key else None}
            if update is not None:
                # An explicit connection edit starts the selected services
                # now and sets the chosen tunnel boot policy. Preserve the
                # original intent until that new local state is verified.
                target = {"active": [True, True], "enabled": [update["enabled"][0], auto_start],
                          "restoring": True}
                transaction["update"] = {"previous": update, "target": target}
            atomic_write(self.pending, json.dumps(transaction).encode())
            if update is not None:
                sync_directory(self.root)
            self.install_units()
            # Do not automatically boot an uncommitted replacement.
            self.ctl("disable", self.tunnel_unit)
            if previous_active:
                self.ctl("stop", self.tunnel_unit)
            atomic_write(self.settings, json.dumps(data).encode())
            result = self.start(updating=update is not None, configuring=True)
            # A local readiness timeout is not proof of credential rejection.
            # First setup may remain unconfirmed. During managed update
            # correction the original restoration intent must stay recoverable.
            if not result["ok"] and (update is not None or result.get("outcome") != "outcome_unknown"):
                error = result["error"]
                raise TelyxError(error["kind"], **{k: v for k, v in error.items() if k != "kind"},
                                 service=result["tunnel_service"], core_service=result["core_service"])
            if previous_active and not result["connection_confirmed"]:
                raise TelyxError("tunnel_new_connection_unconfirmed", stage="tunnel_start")
            self.ctl("enable" if auto_start else "disable", self.tunnel_unit)
            if update is not None:
                self.ctl("enable" if target["enabled"][0] else "disable", self.core_unit)
                status = self.current_status()
                error = self.update_service_error(target, status)
                if error:
                    raise TelyxError(error["kind"], **{k: v for k, v in error.items() if k != "kind"})
                result = self.start_observation(status, final=True)
                if not result["ok"]:
                    error = result["error"]
                    raise TelyxError(error["kind"], **{k: v for k, v in error.items() if k != "kind"})
                # If interrupted before the setup transaction commits,
                # rollback restores the previous intent; after commit, any
                # update retry sees the verified, explicitly selected intent.
                self.write_update(target)
            # Commit only after the service and boot policy are established.
            # Keep the old key until the recovery record is retired.
            self.pending.unlink()
            transaction = None
            if update is not None:
                sync_directory(self.root)
                try:
                    self.update_marker.unlink()
                except OSError as exc:
                    # The explicit edit has committed. Keep the updated
                    # restoration intent for retry, not the rejected profile.
                    result.update(ok=False, update_pending=True,
                                  error={"kind": "tunnel_update_restore_incomplete",
                                         "stage": "package_update", **exception_details(exc)})
                else:
                    result.update(local_services_restored=True, update_pending=False)
            # The new configuration is committed. A later read failure must
            # not pretend the old configuration was restored.
            result["auto_start"] = auto_start
            result["tunnel_service"]["UnitFileState"] = "enabled" if auto_start else "disabled"
            if old and new_key is not None:
                # Remove only the now-unreferenced old key after successful
                # switch. A cleanup failure must not invalidate the new service.
                try:
                    (self.root / old["key_file"]).unlink()
                except OSError as exc:
                    result["cleanup_error"] = exception_details(exc)
            return {**result, "doctor": doctor}
        except BaseException as primary:
            rollback = None
            try:
                if transaction is not None and self.recovery_required():
                    self.restore_setup()
                elif new_key is not None and exists(new_key):
                    # Never remove a key now referenced by committed settings.
                    current = read_private_json(self.settings) if self.configured() else {}
                    if current.get("key_file") != new_key.name:
                        new_key.unlink()
            except (TelyxError, OSError) as exc:
                rollback = exc.details if isinstance(exc, TelyxError) else exception_details(exc)
            if rollback is None and not isinstance(primary, (TelyxError, OSError)):
                raise
            error = dict(primary.details) if isinstance(primary, TelyxError) else {
                "kind": "tunnel_configuration_failed", **exception_details(primary)}
            if rollback is not None:
                error["rollback_error"] = rollback
            raise TelyxError(error.pop("kind"), **error) from None
        finally:
            lease.close()

    def run_native(self):
        data = self.load()
        # Only the process launched by the exact managed user unit can
        # become its native tunnel runtime. Do not start competing pollers.
        state = self.service_state(self.tunnel_unit)
        if state.get("MainPID") != str(os.getpid()):
            raise TelyxError("tunnel_unit_owner_required", stage="tunnel_runtime")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.core_owned() and self.core_live():
                break
            time.sleep(.1)
        else:
            raise TelyxError("tunnel_core_not_ready", stage="tunnel_runtime")
        directory = private_directory(self.health_socket.parent)
        profile = directory / "profile.yaml"
        atomic_write(profile, json.dumps(self.native_profile(data, health_socket=self.health_socket)).encode())
        client = data["client"]
        env = native_env()
        env["XDG_RUNTIME_DIR"] = str(self.runtime_dir)
        os.execve(client, [client, "run", "--profile-file", str(profile)], env)
