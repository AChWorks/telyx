# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.
"""Offline lifecycle and fault injection with no real account or control plane."""
import hashlib
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import socket
from socketserver import UnixStreamServer
import subprocess
import sys
import threading
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from telyx.config import TelyxError
from telyx.operator import Operator
from telyx.tunnel import (TunnelManager, atomic_write, install_native, native_env,
                          private_directory, unit_arg)
from test_core import private_write
from test_operator import scripted


class SimulatedManager(TunnelManager):
    """Fake only the service manager/native network observation boundary."""
    def __init__(self, state):
        super().__init__(state, unit_dir=state / "units", runtime_dir=state / "runtime")
        self.running = set()
        self.enabled = set()
        self.actions = []
        self.external = False
        self.permit = True
        self.doctor_ok = True
        self.fail_start = False
        self.poll_code = None
        self.poll_ok = True
        self.interrupt_stop = False
        self.unit_dir.mkdir()
        self.binary = state / "official-client"
        self.binary.touch(mode=0o700)

    def ensure_supervisor(self, *, allow_linger=False):
        if not self.permit:
            raise TelyxError("tunnel_linger_required", stage="linger")

    def linger(self):
        return self.permit

    def ctl(self, *args, check=True):
        self.actions.append(args)
        action = args[0]
        name = args[1] if len(args) > 1 else None
        if action == "start":
            if name == self.tunnel_unit and self.fail_start:
                self.fail_start = False
                raise TelyxError("tunnel_supervisor_failed", stage="systemd")
            self.running.add(name)
        elif action == "stop":
            self.running.discard(name)
            if self.interrupt_stop:
                self.interrupt_stop = False
                raise KeyboardInterrupt()
        elif action == "enable":
            self.enabled.add(name)
        elif action == "disable":
            self.enabled.discard(name)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    def service_state(self, name):
        return {"LoadState": "loaded" if (self.unit_dir / name).is_file() else "not-found",
                "ActiveState": "active" if name in self.running else "inactive",
                "UnitFileState": "enabled" if name in self.enabled else "disabled",
                "MainPID": "71" if name in self.running else "0"}

    def core_peer_pid(self):
        return 99 if self.external else 71 if self.core_unit in self.running else None

    def core_live(self):
        return self.core_peer_pid() is not None

    def doctor(self, data=None):
        return {"ok": self.doctor_ok, "checks": [{"id": "tunnel_id", "status":
                "PASS" if self.doctor_ok else "FAIL"}]}

    def health(self):
        status = "ok" if self.poll_ok else "degraded"
        return {"live": True, "ready": True, "control_plane": {
            "status": status, "poll_success_observed": self.poll_ok,
            "poll_observations": {"http_status": self.poll_code}}}

    def configure_fixture(self, key="synthetic-test-key", **kwargs):
        with patch("telyx.tunnel.shutil.which", return_value=str(self.binary)):
            return self.configure("synthetic-tunnel-id", key, **kwargs)


class TunnelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="telyx-test-")
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.manager = SimulatedManager(self.state)
        private_write(self.state / "config.json", {"accounts": {}})

    def test_setup_stop_restart_autostart_remove_preserves_core_state(self):
        m = self.manager
        self.assertEqual(m.status(), {"ok": True, "configured": False})
        value = m.configure_fixture()
        self.assertTrue(value["health"]["control_plane"]["poll_success_observed"])
        self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})
        self.assertEqual(m.enabled, {m.tunnel_unit})
        settings = m.load()
        key = m.root / settings["key_file"]
        self.assertEqual(key.stat().st_mode & 0o777, 0o600)
        self.assertEqual(m.root.stat().st_mode & 0o777, 0o700)
        self.assertNotIn("synthetic-test-key", m.settings.read_text())
        for name in m.unit_contents():
            self.assertNotIn("synthetic-test-key", (m.unit_dir / name).read_text())
        profile = m.native_profile(settings, health_socket=m.health_socket)
        self.assertEqual(profile["control_plane"]["api_key"], "file:" + str(key))
        self.assertNotIn("synthetic-test-key", json.dumps(profile))
        self.assertEqual(profile["health"]["unix_socket"], str(m.health_socket))
        self.assertEqual(m.action("stop")["tunnel_service"]["ActiveState"], "inactive")
        self.assertEqual(m.running, {m.core_unit})
        m.action("start")
        m.action("disable")
        self.assertNotIn(m.tunnel_unit, m.enabled)
        m.action("restart")
        self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})
        before = (self.state / "config.json").read_bytes()
        self.assertFalse(m.action("remove")["configured"])
        self.assertFalse(key.exists())
        self.assertFalse(m.running)
        self.assertEqual((self.state / "config.json").read_bytes(), before)
        self.assertTrue(m.binary.exists())
        self.assertEqual(list(m.unit_dir.iterdir()), [])

    def test_invalid_doctor_preserves_old_key_and_running_service(self):
        m = self.manager
        m.configure_fixture()
        old = m.load()
        old_key = m.root / old["key_file"]
        m.doctor_ok = False
        start = len(m.actions)
        with self.assertRaisesRegex(TelyxError, "tunnel_doctor_failed"):
            m.configure_fixture("replacement-key")
        self.assertEqual(m.load(), old)
        self.assertEqual(old_key.read_text(), "synthetic-test-key\n")
        self.assertFalse(any(x[0] == "stop" for x in m.actions[start:]))
        self.assertEqual(list(m.root.glob("key-*")), [old_key])
        self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})

    def test_failed_replacement_start_rolls_back_exact_prior_state(self):
        m = self.manager
        m.configure_fixture()
        old = m.load()
        m.fail_start = True
        with self.assertRaisesRegex(TelyxError, "tunnel_supervisor_failed"):
            m.configure_fixture("replacement-key", auto_start=False)
        self.assertEqual(m.load(), old)
        self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})
        self.assertEqual(m.enabled, {m.tunnel_unit})
        self.assertEqual([p.name for p in m.root.glob("key-*")], [old["key_file"]])

    def test_first_start_failure_does_not_leave_orphan_service_or_key(self):
        m = self.manager
        m.fail_start = True
        with self.assertRaises(TelyxError):
            m.configure_fixture()
        self.assertFalse(m.configured())
        self.assertFalse(m.running)
        self.assertFalse(m.enabled)
        self.assertEqual(list(m.root.glob("key-*")), [])
        self.assertEqual(list(m.unit_dir.iterdir()), [])

    def test_interrupted_stop_recovers_previous_active_service(self):
        m = self.manager
        m.configure_fixture()
        old = m.load()
        m.interrupt_stop = True
        with self.assertRaises(KeyboardInterrupt):
            m.configure_fixture("replacement-key")
        self.assertEqual(m.load(), old)
        self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})
        self.assertFalse(m.recovery_required())

    def test_reopen_recovers_durable_interrupted_setup_record(self):
        m = self.manager
        m.configure_fixture()
        old = m.load()
        new = {**old, "tunnel_id": "candidate", "key_file": "key-" + "f"*32}
        atomic_write(m.root / new["key_file"], b"synthetic-pending")
        record = {"old": old, "candidate": new, "previous_active": True,
                  "previous_core": True, "previous_enabled": True,
                  "new_units": [], "new_key": new["key_file"]}
        atomic_write(m.pending, json.dumps(record).encode())
        m.ctl("stop", m.tunnel_unit)
        m.ctl("disable", m.tunnel_unit)
        atomic_write(m.settings, json.dumps(new).encode())
        self.assertFalse(m.status()["ok"])
        with self.assertRaisesRegex(TelyxError, "tunnel_setup_recovery_required"):
            m.action("start")
        self.assertTrue(m.action("recover")["ok"])
        self.assertEqual(m.load(), old)
        self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})
        self.assertFalse((m.root / new["key_file"]).exists())
        self.assertFalse(m.pending.exists())

    def test_first_setup_record_recovers_partial_unit_install(self):
        m = self.manager
        private_directory(m.root)
        data = {"tunnel_id": "candidate", "key_file": "key-" + "f"*32, "client": str(m.binary)}
        atomic_write(m.root / data["key_file"], b"synthetic-pending")
        record = {"old": None, "candidate": data, "previous_active": False,
                  "previous_core": False, "previous_enabled": False,
                  "new_units": list(m.unit_contents()), "new_key": data["key_file"]}
        atomic_write(m.pending, json.dumps(record).encode())
        atomic_write(m.unit_dir / m.core_unit, m.unit_contents()[m.core_unit].encode())
        self.assertFalse(m.status()["ok"])
        self.assertEqual(m.action("recover"), {"ok": True, "configured": False})
        self.assertFalse(m.configured())
        self.assertFalse(list(m.unit_dir.iterdir()))

    def test_control_plane_rejection_restores_previous_config(self):
        m = self.manager
        m.configure_fixture()
        old = m.load()
        m.poll_ok = False
        m.poll_code = 403
        with self.assertRaises(TelyxError) as caught:
            m.configure_fixture("replacement-key")
        self.assertEqual(caught.exception.details["http_status"], 403)
        self.assertEqual(m.load(), old)

    def test_update_pause_resume_retains_previous_active_and_boot_state(self):
        m = self.manager
        m.configure_fixture()
        original = m.load()
        m.action("update-pause")
        self.assertFalse(m.running)
        self.assertFalse(m.enabled)
        marker = m.update_marker.read_bytes()
        m.action("update-pause")
        self.assertEqual(m.update_marker.read_bytes(), marker)
        with self.assertRaisesRegex(TelyxError, "tunnel_update_pending"):
            m.action("start")
        m.action("update-resume")
        self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})
        self.assertEqual(m.enabled, {m.tunnel_unit})
        self.assertEqual(m.load(), original)
        self.assertFalse(m.update_marker.exists())

    def test_external_core_and_conflicting_unit_are_not_stopped_or_overwritten(self):
        m = self.manager
        m.external = True
        with self.assertRaisesRegex(TelyxError, "session_owner_active"):
            m.configure_fixture()
        self.assertEqual(m.actions, [])
        m.external = False
        path = m.unit_dir / m.core_unit
        atomic_write(path, b"unrelated unit")
        with self.assertRaisesRegex(TelyxError, "tunnel_unit_conflict"):
            m.configure_fixture()
        self.assertEqual(path.read_bytes(), b"unrelated unit")
        self.assertEqual(m.actions, [])

    def test_reuse_private_key_without_echo_or_copy(self):
        m = self.manager
        m.configure_fixture()
        old = m.load()
        m.configure("new-synthetic-id", None)
        self.assertEqual(m.load()["key_file"], old["key_file"])
        self.assertEqual(len(list(m.root.glob("key-*"))), 1)
        self.assertEqual(m.load()["tunnel_id"], "new-synthetic-id")

    def test_operator_install_skip_and_menu_status_do_not_provision(self):
        m = self.manager
        t, out = scripted("2\n8\n1\n\n0\n0\n")
        op = Operator(self.state, t, invoke=Mock(side_effect=AssertionError("no Core calls")),
                      tunnel_manager=m)
        self.assertEqual(op.run(offer_tunnel=True), 0)
        self.assertFalse(m.configured())
        self.assertEqual(m.actions, [])
        self.assertIn("Optional MCP Tunnel Setup", out.getvalue())
        self.assertIn("MCP Tunnel Management", out.getvalue())
        self.assertIn("Not configured", out.getvalue())

    def test_menu_exit_does_not_stop_persistent_services(self):
        m = self.manager
        m.configure_fixture()
        t, _ = scripted("0\n")
        op = Operator(self.state, t, invoke=Mock(side_effect=AssertionError("no Core calls")),
                      tunnel_manager=m)
        self.assertEqual(op.run(), 0)
        self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})

    def test_linger_failure_preserves_optional_local_use(self):
        m = self.manager
        m.permit = False
        with self.assertRaisesRegex(TelyxError, "tunnel_linger_required"):
            m.configure_fixture()
        self.assertFalse(m.configured())
        self.assertEqual(m.actions, [])

    def test_headless_user_manager_private_bus_without_session_bus(self):
        m = self.manager
        # Exercise the actual ctl environment construction, not the fake manager.
        manager = TunnelManager(self.state, unit_dir=m.unit_dir, runtime_dir=m.runtime_dir)
        private = manager.runtime_dir / "systemd/private"
        private.parent.mkdir(parents=True)
        private.touch()
        with patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unrelated"}, clear=True), \
             patch("telyx.tunnel.subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"", b"")) as run:
            manager.ctl("show-environment")
            env = run.call_args.kwargs["env"]
            self.assertEqual(env["XDG_RUNTIME_DIR"], str(manager.runtime_dir))
            self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", env)
            (manager.runtime_dir / "bus").touch()
            manager.ctl("show-environment")
            self.assertEqual(run.call_args.kwargs["env"]["DBUS_SESSION_BUS_ADDRESS"],
                             "unix:path=" + str(manager.runtime_dir / "bus"))

    def test_native_env_removes_ambient_configuration_and_key(self):
        with patch.dict(os.environ, {"CONTROL_PLANE_API_KEY": "synthetic-secret",
                                    "OPENAI_API_KEY": "another-secret",
                                    "MCP_COMMAND": "unrelated-command", "HTTPS_PROXY": "https://example.invalid"}):
            env = native_env()
        self.assertNotIn("CONTROL_PLANE_API_KEY", env)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("MCP_COMMAND", env)
        self.assertEqual(env["HTTPS_PROXY"], "https://example.invalid")
        self.assertEqual(unit_arg('/path with "quotes" $x %t'), '"/path with \\"quotes\\" $$x %%t"')

    def test_official_archive_digest_and_extraction_no_path_escape(self):
        m = self.manager
        private_directory(m.root)
        destination = m.root / "tunnel-client"
        stream = io.BytesIO()
        with ZipFile(stream, "w") as z:
            z.writestr("distribution/tunnel-client", b"fixture binary")
            z.writestr("../unrelated", b"not extracted")
        content = stream.getvalue()
        digest = hashlib.sha256(content).hexdigest()
        class Response(io.BytesIO):
            def geturl(self):
                return "https://github.com/openai/tunnel-client/releases/download/synthetic"
        with patch("telyx.tunnel.release_asset", return_value=("https://example.invalid", "0"*64)), \
             patch("telyx.tunnel.urlopen", return_value=Response(content)), \
             patch("telyx.tunnel.verify_native", return_value="fixture"):
            with self.assertRaisesRegex(TelyxError, "tunnel_release_digest_mismatch"):
                install_native(destination)
        self.assertFalse(destination.exists())
        with patch("telyx.tunnel.release_asset", return_value=("https://example.invalid", digest)), \
             patch("telyx.tunnel.urlopen", return_value=Response(content)), \
             patch("telyx.tunnel.verify_native", return_value="fixture"):
            install_native(destination)
        self.assertEqual(destination.read_bytes(), b"fixture binary")
        self.assertEqual(destination.stat().st_mode & 0o777, 0o700)
        self.assertFalse((self.state / "unrelated").exists())
        self.assertEqual(list(m.root.glob(".native-*")), [])

    def test_native_health_distinguishes_ready_from_successful_poll_and_catalog(self):
        from telyx.surface import PUBLIC_METHODS
        with tempfile.TemporaryDirectory(prefix="th-") as short:
            manager = TunnelManager(self.state, runtime_dir=Path(short))
            manager.health_socket.parent.mkdir(mode=0o700)
            state = {"poll_ok": False, "http_status": 403, "ready": True}
            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass
                def do_GET(self):
                    status = 200
                    if self.path == "/healthz":
                        body = b"live"
                    elif self.path == "/readyz":
                        status = 200 if state["ready"] else 503
                        body = b"ready" if state["ready"] else b"unready"
                    elif self.path == "/health/control-plane":
                        body = json.dumps({"schema_version": 1, "status": "ok" if state["poll_ok"] else "degraded",
                            "state": "polling", "details": {"http_status": state["http_status"],
                            "consecutive_failures": 0 if state["poll_ok"] else 1, "raw_text": "synthetic-private"}}).encode()
                    else:
                        body = json.dumps({"schema_version": 1, "status": "ok", "state": "discovered",
                            "details": {"tools_list": {"complete": True, "tool_names":
                            ["telyx_" + name for name in PUBLIC_METHODS]}}}).encode()
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
            with UnixStreamServer(str(manager.health_socket), Handler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    result = manager.health()
                    self.assertTrue(result["ready"])
                    self.assertFalse(result["control_plane"]["poll_success_observed"])
                    self.assertEqual(result["control_plane"]["poll_observations"]["http_status"], 403)
                    self.assertNotIn("synthetic-private", json.dumps(result))
                    self.assertTrue(result["mcp"]["catalog_matches"])
                    state.update(poll_ok=True, http_status=0)
                    self.assertTrue(manager.health()["control_plane"]["poll_success_observed"])
                    state["ready"] = False
                    self.assertFalse(manager.health()["ready"])
                finally:
                    server.shutdown()
                    thread.join(timeout=5)

    def test_native_peer_credentials_verify_actual_unix_socket_owner(self):
        manager = TunnelManager(self.state, unit_dir=self.state/"units2")
        path = self.state / "api.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(path))
            listener.listen(1)
            self.assertEqual(manager.core_peer_pid(), os.getpid())
        path.unlink()
        self.assertIsNone(manager.core_peer_pid())
