# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.
"""Offline lifecycle and fault injection with no real account or control plane."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from copy import deepcopy
import errno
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

from telyx.cli import main
from telyx.config import TelyxError
from telyx.operator import Operator
from telyx.presentation import tunnel_lines, tunnel_summary
from telyx.tunnel import (TunnelManager, atomic_write, install_native, native_env,
                          private_directory, unit_arg)
from fixture_core import private_write
from fixture_terminal import scripted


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

    def test_committed_configuration_cleanup_failure_remains_visible_in_original_report(self):
        m = self.manager
        m.configure_fixture()
        old = m.load()
        old_key = m.root / old["key_file"]
        unlink = Path.unlink

        def fail_old_key(path, *args, **kwargs):
            if path == old_key:
                raise PermissionError(errno.EACCES, "synthetic unlink failure")
            return unlink(path, *args, **kwargs)

        # Exercise the real configure producer, using only the existing
        # isolated synthetic service manager and its disposable key files.
        with patch.object(Path, "unlink", fail_old_key):
            result = m.configure_fixture("replacement-synthetic-key")
        self.assertTrue(result["ok"])
        self.assertTrue(result["connection_confirmed"])
        self.assertNotEqual(m.load()["key_file"], old["key_file"])
        self.assertTrue(old_key.exists())
        self.assertFalse(m.pending.exists())
        self.assertEqual(result["cleanup_error"]["errno_name"], "EACCES")
        before = deepcopy(result)
        label, color = tunnel_summary(result, action="configure")
        self.assertIn("Configuration committed; previous runtime key cleanup failed", label)
        self.assertEqual(color, "warning")
        compact = "\n".join(line[0] if isinstance(line, tuple) else line
                            for line in tunnel_lines(result))
        self.assertIn("Cleanup error:", compact)
        self.assertIn("errno_name: EACCES", compact)

        terminal, out = scripted("\n" * 150, tty=True, columns=80, rows=12)
        op = Operator(m.state, terminal, invoke=Mock(side_effect=AssertionError("no Core calls")),
                      tunnel_manager=m)
        actions = list(m.actions)
        with patch.object(m, "status", side_effect=AssertionError("do not fetch a new snapshot")), \
             patch.object(m, "action", side_effect=AssertionError("do not repeat the operation")), \
             terminal.screen():
            self.assertTrue(op.tunnel_result(result, action="configure"))
        rendered = out.getvalue()
        self.assertIn("Configuration committed; previous runtime key cleanup failed", rendered.replace("\\n", " "))
        self.assertIn("errno_name: EACCES", rendered)
        self.assertIn("cleanup_error:", rendered)
        self.assertIn("doctor:", rendered)
        self.assertIn("basis: local_service_and_native_health_observations", rendered)
        self.assertIn("ok: true", rendered)
        self.assertIn("More (", rendered)
        self.assertNotIn("replacement-synthetic-key", rendered)
        self.assertNotIn("synthetic-test-key", rendered)
        self.assertEqual(m.actions, actions)
        self.assertEqual(result, before)

    def test_status_summary_tracks_real_producer_service_transitions(self):
        m = self.manager
        m.configure_fixture()
        for state, expected, color in (
                ("activating", "Starting", "warning"),
                ("reloading", "Reloading", "warning"),
                ("deactivating", "Stopping", "warning"),
                ("refreshing", "Refreshing", "warning"),
                ("failed", "Failed", "error"),
                ("inactive", "Stopped", "muted")):
            with self.subTest(state=state), self.observe_tunnel_state(state):
                result = m.status()
                self.assertTrue(result["ok"])
                self.assertEqual(result["tunnel_service"]["ActiveState"], state)
                self.assertFalse(result["health"]["ready"])
                label, role = tunnel_summary(result)
                self.assertEqual(label, f"Tunnel service: {expected}.")
                self.assertEqual(role, color)
                self.assertIn((f"Tunnel service: {expected}", color), tunnel_lines(result))
        stopped = m.action("stop")
        self.assertEqual(tunnel_summary(stopped, action="stop"), ("Stop completed. Tunnel service: Stopped.", "success"))
        self.assertTrue(stopped["ok"])
        m.poll_ok = False
        m.poll_code = 503
        with self.expire_start_wait():
            started = m.action("start")
        self.assertTrue(started["ok"])
        self.assertFalse(started["connection_confirmed"])
        label, role = tunnel_summary(started, action="start")
        self.assertIn("Local service startup completed.", label)
        self.assertIn("connection not yet verified", label)
        self.assertEqual(role, "warning")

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

    def cli(self, action, manager=None):
        manager = manager or self.manager
        out, err = io.StringIO(), io.StringIO()
        previous_umask = os.umask(0o077)
        try:
            with patch("telyx.tunnel.TunnelManager", return_value=manager), \
                 patch.object(sys, "argv", ["telyx", "--state", str(manager.state), "tunnel", action]), \
                 redirect_stdout(out), redirect_stderr(err):
                code = main()
        finally:
            os.umask(previous_umask)
        self.assertEqual(err.getvalue(), "")
        return code, json.loads(out.getvalue())

    @contextmanager
    def expire_start_wait(self):
        clock = [0.0]
        def advance(_seconds):
            clock[0] += 41
        with patch("telyx.tunnel.time.monotonic", side_effect=lambda: clock[0]), \
             patch("telyx.tunnel.time.sleep", side_effect=advance):
            yield

    @contextmanager
    def observe_tunnel_state(self, state):
        m = self.manager
        original = m.service_state
        def observe(name):
            result = original(name)
            if name == m.tunnel_unit and name in m.running:
                result["ActiveState"] = state
            return result
        with patch.object(m, "service_state", side_effect=observe):
            yield

    def test_cli_start_restart_distinguish_action_from_inspection(self):
        m = self.manager
        m.configure_fixture()
        for action in ("start", "restart"):
            with self.subTest(action=action):
                code, result = self.cli(action)
                self.assertEqual(code, 0)
                self.assertTrue(result["connection_confirmed"])
                for state in ("inactive", "failed"):
                    with self.observe_tunnel_state(state):
                        code, result = self.cli(action)
                        self.assertEqual(code, 1)
                        self.assertFalse(result["ok"])
                        self.assertEqual(result["error"]["kind"], "tunnel_start_failed")
                        self.assertEqual(result["tunnel_service"]["ActiveState"], state)
                        code, status = self.cli("status")
                        self.assertEqual(code, 0)
                        self.assertTrue(status["ok"])
                        self.assertEqual(status["tunnel_service"]["ActiveState"], state)
                for status_code in (401, 403, 404):
                    m.poll_code = status_code
                    # Even inconsistent positive readiness must not hide a
                    # native explicit rejection in the same observation.
                    code, result = self.cli(action)
                    self.assertEqual(code, 1)
                    self.assertEqual(result["error"]["kind"], "tunnel_control_plane_rejected")
                    self.assertEqual(result["error"]["http_status"], status_code)
                    self.assertFalse(result["connection_confirmed"])
                m.poll_code = None

    def test_restart_does_not_start_after_unconfirmed_stop(self):
        m = self.manager
        m.configure_fixture()
        original = m.ctl
        def incomplete_stop(*args, **kwargs):
            result = original(*args, **kwargs)
            if args == ("stop", m.tunnel_unit):
                m.running.add(m.tunnel_unit)
            return result
        before = len(m.actions)
        with patch.object(m, "ctl", side_effect=incomplete_stop):
            code, result = self.cli("restart")
        self.assertEqual(code, 1)
        self.assertEqual(result["error"]["kind"], "tunnel_stop_unconfirmed")
        self.assertNotIn(("start", m.tunnel_unit), m.actions[before:])

    def test_start_wait_distinguishes_transition_and_unconfirmed_remote_polling(self):
        m = self.manager
        m.configure_fixture()
        for state in ("activating", "deactivating", "reloading"):
            with self.subTest(state=state), self.observe_tunnel_state(state), self.expire_start_wait():
                code, result = self.cli("start")
                self.assertEqual(code, 1)
                self.assertEqual(result["error"]["kind"], "tunnel_start_unconfirmed")
                self.assertEqual(result["outcome"], "outcome_unknown")
                self.assertEqual(result["tunnel_service"]["ActiveState"], state)
        m.poll_ok = False
        m.poll_code = 503
        with self.expire_start_wait():
            code, result = self.cli("restart")
        self.assertEqual(code, 0)
        self.assertFalse(result["connection_confirmed"])
        self.assertEqual(result["tunnel_service"]["ActiveState"], "active")
        self.assertIn(m.core_unit, m.running)

    def test_start_wait_observes_transition_to_active_without_second_dispatch(self):
        m = self.manager
        m.configure_fixture()
        m.action("stop")
        original = m.service_state
        states = iter(("activating", "active"))
        def observe(name):
            state = original(name)
            if name == m.tunnel_unit and name in m.running:
                state["ActiveState"] = next(states)
            return state
        before = len(m.actions)
        with patch.object(m, "service_state", side_effect=observe), \
             patch("telyx.tunnel.time.sleep"):
            code, result = self.cli("start")
        self.assertEqual(code, 0)
        self.assertTrue(result["connection_confirmed"])
        self.assertEqual(m.actions[before:].count(("start", m.tunnel_unit)), 1)

    def test_update_recovery_preserves_original_intent_on_local_failure_and_retries(self):
        m = self.manager
        m.configure_fixture()
        original = m.load()
        for state in ("inactive", "failed", "activating", "deactivating"):
            with self.subTest(state=state):
                self.assertTrue(m.action("update-pause")["ok"])
                intent = m.read_update()
                with self.observe_tunnel_state(state), self.expire_start_wait():
                    code, result = self.cli("update-resume")
                expected = "tunnel_start_failed" if state in ("inactive", "failed") else "tunnel_start_unconfirmed"
                self.assertEqual(result["error"]["kind"], expected)
                self.assertEqual(code, 1)
                self.assertTrue(result["update_pending"])
                self.assertEqual(m.read_update(), {**intent, "restoring": True})
                self.assertEqual(m.action("status")["update_phase"], "restoring_services")
                code, result = self.cli("update-resume")
                self.assertEqual(code, 0)
                self.assertTrue(result["local_services_restored"])
                self.assertFalse(result["update_pending"])
                self.assertFalse(m.update_marker.exists())
                self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})
                self.assertEqual(m.enabled, {m.tunnel_unit})
                self.assertEqual(m.load(), original)

    def test_persistent_remote_rejection_allows_existing_menu_correction(self):
        for rejected_code in (401, 403, 404):
            with self.subTest(code=rejected_code), tempfile.TemporaryDirectory() as tmp:
                m = SimulatedManager(Path(tmp))
                private_write(m.state / "config.json", {"accounts": {}})
                m.configure_fixture()
                m.ctl("enable", m.core_unit)
                old = m.load()
                old_key = m.root / old["key_file"]
                def health():
                    current = m.load()
                    rejected = (current["tunnel_id"] == old["tunnel_id"] if rejected_code == 404 else
                                (m.root / current["key_file"]).read_text().strip() != "corrected-synthetic-key")
                    return {"live": True, "ready": not rejected, "control_plane": {
                        "poll_success_observed": not rejected,
                        "poll_observations": {"http_status": rejected_code if rejected else 200}}}
                m.action("update-pause")
                with patch.object(m, "health", side_effect=health):
                    code, result = self.cli("update-resume", m)
                    self.assertEqual(code, 0)
                    self.assertTrue(result["local_services_restored"])
                    self.assertFalse(result["connection_confirmed"])
                    self.assertEqual(result["connection_error"]["http_status"], rejected_code)
                    self.assertFalse(result["update_pending"])
                    self.assertFalse(m.update_marker.exists())
                    self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})
                    self.assertEqual(m.enabled, {m.core_unit, m.tunnel_unit})
                    self.assertTrue(m.core_live())
                    terminal, out = scripted("\n0\n", columns=110, rows=100)
                    op = Operator(m.state, terminal, invoke=Mock(side_effect=AssertionError("no Core calls")),
                                  tunnel_manager=m)
                    op.tunnel_result(m.action("status"))
                    op.tunnel_menu()
                    self.assertIn(f"OpenAI rejected the connection (HTTP {rejected_code})", out.getvalue())
                    self.assertIn(f"Connection rejected (HTTP {rejected_code})", out.getvalue())
                    self.assertNotIn("Ready; polling observed", out.getvalue())
                    # The same invalid connection is still rejected by ordinary
                    # lifecycle actions; we did not fake a provider recovery.
                    code, result = self.cli("restart", m)
                    self.assertEqual(code, 1)
                    self.assertEqual(result["error"]["http_status"], rejected_code)
                    terminal, out = scripted(
                        "1\ncorrected-tunnel-id\n1\n2\n\n" if rejected_code == 404 else
                        "1\n\n2\n2\n\n", columns=110, rows=100)
                    op = Operator(m.state, terminal, invoke=Mock(side_effect=AssertionError("no Core calls")),
                                  tunnel_manager=m)
                    with patch.object(terminal, "secret", return_value="corrected-synthetic-key"):
                        op.configure_tunnel()
                    self.assertIn("Ready; successful OpenAI polling observed", out.getvalue())
                    self.assertNotIn("corrected-synthetic-key", out.getvalue())
                    self.assertTrue(m.action("start")["connection_confirmed"])
                    self.assertEqual(m.enabled, {m.core_unit})
                    if rejected_code == 404:
                        self.assertEqual(m.load()["tunnel_id"], "corrected-tunnel-id")
                        self.assertTrue(old_key.exists())
                    else:
                        self.assertNotEqual(m.load()["key_file"], old["key_file"])
                        self.assertFalse(old_key.exists())

    def test_verified_local_failure_can_be_corrected_without_discarding_original_intent(self):
        m = self.manager
        m.configure_fixture()
        m.ctl("enable", m.core_unit)
        old = m.load()
        m.action("update-pause")
        original = m.read_update()
        before = len(m.actions)
        # Package replacement is still protected, even for corrective actions.
        for operation in (lambda: m.configure("corrected-id"), lambda: m.action("remove"), m.start_core):
            with self.assertRaisesRegex(TelyxError, "tunnel_update_pending"):
                operation()
        self.assertEqual(len(m.actions), before)
        ctl = m.ctl
        def local_exit(*args, **kwargs):
            result = ctl(*args, **kwargs)
            if args == ("start", m.tunnel_unit) and m.load()["tunnel_id"] != "corrected-id":
                m.running.discard(m.tunnel_unit)
            return result
        with patch.object(m, "ctl", side_effect=local_exit):
            code, result = self.cli("update-resume")
            self.assertEqual(code, 1)
            self.assertEqual(result["error"]["kind"], "tunnel_start_failed")
            self.assertEqual(m.read_update(), {**original, "restoring": True})
            marker = m.update_marker.read_bytes()
            # A valid installed package can still operate the independent Core.
            m.start_core()
            terminal, _ = scripted("")
            op = Operator(m.state, terminal, invoke=Mock(side_effect=AssertionError("no Core calls")),
                          tunnel_manager=m)
            def snapshot():
                op.running = m.core_unit in m.running
            with patch.object(op, "snapshot", side_effect=snapshot):
                op.edit_registry(lambda registry: None)
            self.assertTrue(m.core_live())
            self.assertEqual(m.update_marker.read_bytes(), marker)
            # An unsuccessful edit restores the prior profile and the same
            # intent, without requiring the unusable prior tunnel to start.
            with self.assertRaisesRegex(TelyxError, "tunnel_start_failed"):
                m.configure("another-invalid-id", "bad-synthetic-key", auto_start=False)
            self.assertEqual(m.load(), old)
            self.assertFalse(m.pending.exists())
            self.assertEqual(m.update_marker.read_bytes(), marker)
            self.assertEqual([p.name for p in m.root.glob("key-*")], [old["key_file"]])
            self.assertTrue(m.core_live())
            # A new package replacement closes the correction phase, but
            # cannot overwrite the saved original active/boot state.
            self.assertTrue(m.action("update-pause")["ok"])
            self.assertEqual(m.read_update(), original)
            with self.assertRaisesRegex(TelyxError, "tunnel_update_pending"):
                m.configure("corrected-id")
            self.assertEqual(self.cli("update-resume")[0], 1)
            result = m.configure("corrected-id", auto_start=False)
        self.assertTrue(result["ok"])
        self.assertTrue(result["connection_confirmed"])
        self.assertTrue(result["local_services_restored"])
        self.assertFalse(m.update_marker.exists())
        self.assertFalse(m.pending.exists())
        self.assertEqual(m.load()["tunnel_id"], "corrected-id")
        self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})
        self.assertEqual(m.enabled, {m.core_unit})

    def test_rejection_then_local_failure_keeps_intent_and_scoped_removal_resumes(self):
        m = self.manager
        m.configure_fixture()
        old_key = m.root / m.load()["key_file"]
        m.action("update-pause")
        intent = m.read_update()
        m.poll_code, m.poll_ok = 403, False
        ctl = m.ctl
        def fail_after_rejection(*args, **kwargs):
            result = ctl(*args, **kwargs)
            if args == ("enable", m.tunnel_unit):
                m.running.discard(m.tunnel_unit)
            return result
        with patch.object(m, "ctl", side_effect=fail_after_rejection):
            code, result = self.cli("update-resume")
        self.assertEqual(code, 1)
        self.assertEqual(result["error"]["kind"], "tunnel_update_restore_incomplete")
        self.assertEqual(result["connection_error"]["http_status"], 403)
        self.assertEqual(m.read_update(), {**intent, "restoring": True})
        marker = m.update_marker.read_bytes()
        unrelated = m.state / "unrelated.session"
        atomic_write(unrelated, b"retained")
        original = Path.unlink
        def interrupt(path, *args, **kwargs):
            original(path, *args, **kwargs)
            if path == m.unit_dir / m.tunnel_unit:
                raise KeyboardInterrupt
        with patch.object(Path, "unlink", interrupt):
            self.assertEqual(self.cli("remove")[0], 1)
        self.assertEqual(m.update_marker.read_bytes(), marker)
        self.assertTrue(m.pending.exists())
        self.assertEqual(self.cli("recover"), (0, {"ok": True, "configured": False}))
        self.assertFalse(m.update_marker.exists())
        self.assertFalse(m.pending.exists())
        self.assertFalse(old_key.exists())
        self.assertEqual(unrelated.read_bytes(), b"retained")
        self.assertTrue((m.state / "config.json").exists())
        self.assertTrue(m.binary.exists())

    def test_correction_commit_boundary_preserves_selected_or_original_intent(self):
        m = self.manager
        m.configure_fixture()
        old = m.load()
        m.action("update-pause")
        m.fail_start = True
        self.assertEqual(self.cli("update-resume")[0], 1)
        intent = m.read_update()
        marker = m.update_marker.read_bytes()
        writer = m.write_update
        def interrupt_target(record):
            writer(record)
            if record["enabled"][1] is False:
                raise KeyboardInterrupt
        # Keep the durable record as if rollback was interrupted too;
        # recovery must work in a newly opened manager, not rely on memory.
        with patch.object(m, "write_update", side_effect=interrupt_target), \
             patch.object(m, "restore_setup", side_effect=TelyxError("synthetic_rollback_interrupted")):
            with self.assertRaises(TelyxError) as caught:
                m.configure("corrected-id", "replacement-key", auto_start=False)
        self.assertIn("rollback_error", caught.exception.details)
        self.assertTrue(m.pending.exists())
        self.assertEqual(m.read_update()["enabled"], [False, False])
        reopened = TunnelManager(m.state, unit_dir=m.unit_dir, runtime_dir=m.runtime_dir)
        with patch.object(reopened, "ctl", side_effect=m.ctl), \
             patch.object(reopened, "service_state", side_effect=m.service_state), \
             patch.object(reopened, "linger", return_value=True):
            code, result = self.cli("recover", reopened)
        self.assertEqual(code, 0)
        self.assertTrue(result["update_pending"])
        self.assertEqual(m.update_marker.read_bytes(), marker)
        self.assertEqual(m.load(), old)
        self.assertFalse(m.pending.exists())
        self.assertEqual(m.read_update(), intent)
        # A failure to retire the update marker after the setup commit must
        # retain the new verified profile and newly selected boot policy.
        unlink = Path.unlink
        def cannot_retire(path, *args, **kwargs):
            if path == m.update_marker:
                raise PermissionError(13, "synthetic marker cleanup failure")
            return unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", cannot_retire):
            result = m.configure("corrected-id", "replacement-key", auto_start=False)
        self.assertFalse(result["ok"])
        self.assertTrue(result["update_pending"])
        self.assertEqual(m.load()["tunnel_id"], "corrected-id")
        self.assertFalse(m.pending.exists())
        self.assertEqual(m.read_update(), {"active": [True, True], "enabled": [False, False], "restoring": True})
        self.assertFalse((m.root / old["key_file"]).exists())
        self.assertEqual(self.cli("update-resume")[0], 0)
        self.assertFalse(m.update_marker.exists())
        self.assertEqual(m.enabled, set())

    def test_update_checks_pause_and_boot_restoration_without_requiring_remote_poll(self):
        m = self.manager
        m.configure_fixture()
        original = m.ctl
        def incomplete_stop(*args, **kwargs):
            result = original(*args, **kwargs)
            if args == ("stop", m.tunnel_unit):
                m.running.add(m.tunnel_unit)
            return result
        with patch.object(m, "ctl", side_effect=incomplete_stop):
            code, result = self.cli("update-pause")
        self.assertEqual(code, 1)
        self.assertEqual(result["error"]["kind"], "tunnel_update_pause_incomplete")
        marker = m.update_marker.read_bytes()
        self.assertTrue(m.action("update-pause")["ok"])
        self.assertEqual(m.update_marker.read_bytes(), marker)
        def incomplete_enable(*args, **kwargs):
            result = original(*args, **kwargs)
            if args == ("enable", m.tunnel_unit):
                m.enabled.discard(m.tunnel_unit)
            return result
        m.poll_ok = False
        m.poll_code = 503
        with patch.object(m, "ctl", side_effect=incomplete_enable), self.expire_start_wait():
            code, result = self.cli("update-resume")
        self.assertEqual(code, 1)
        self.assertEqual(result["error"]["kind"], "tunnel_update_restore_incomplete")
        self.assertEqual(m.read_update(), {**json.loads(marker), "restoring": True})
        with self.expire_start_wait():
            code, result = self.cli("update-resume")
        self.assertEqual(code, 0)
        self.assertFalse(result["connection_confirmed"])
        self.assertFalse(m.update_marker.exists())
        self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})
        self.assertEqual(m.enabled, {m.tunnel_unit})

    def test_update_restores_core_only_and_stopped_service_states(self):
        m = self.manager
        m.configure_fixture()
        m.action("stop")
        m.action("update-pause")
        code, result = self.cli("update-resume")
        self.assertEqual(code, 0)
        self.assertEqual(m.running, {m.core_unit})
        self.assertEqual(m.enabled, {m.tunnel_unit})
        self.assertTrue(result["local_services_restored"])
        self.assertEqual(tunnel_summary(result, action="update-resume"),
                         ("Local services restored to intended running and boot state. Tunnel service: Stopped.", "success"))
        m.pause_core()
        m.action("disable")
        m.action("update-pause")
        code, result = self.cli("update-resume")
        self.assertEqual(code, 0)
        self.assertFalse(m.running)
        self.assertFalse(m.enabled)
        self.assertTrue(result["local_services_restored"])
        self.assertEqual(tunnel_summary(result, action="update-resume"),
                         ("Local services restored to intended running and boot state. Tunnel service: Stopped.", "success"))
        lines = tunnel_lines(result, action="update-resume")
        self.assertIn(("Core service: Stopped", "muted"), lines)
        self.assertIn(("Local readiness: Not ready (tunnel stopped)", "muted"), lines)
        self.assertIn(("OpenAI polling: Not observed", "muted"), lines)

    def test_first_setup_can_retain_unconfirmed_activation_without_claiming_success(self):
        m = self.manager
        with self.observe_tunnel_state("activating"), self.expire_start_wait():
            result = m.configure_fixture()
        self.assertFalse(result["ok"])
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.assertTrue(m.configured())
        self.assertFalse(m.recovery_required())
        self.assertTrue(m.action("start")["connection_confirmed"])

    def test_registry_pause_failure_restores_prior_services_without_commit(self):
        m = self.manager
        m.configure_fixture()
        before = (m.state / "config.json").read_bytes()
        op = Operator(self.state, scripted("")[0],
                      invoke=Mock(side_effect=AssertionError("no Core calls")),
                      tunnel_manager=m)
        def snapshot():
            op.running = m.core_unit in m.running
        ctl = m.ctl
        def stop_failure(*args, **kwargs):
            if args == ("stop", m.core_unit):
                raise TelyxError("tunnel_supervisor_failed", stage="systemd")
            return ctl(*args, **kwargs)
        with patch.object(op, "snapshot", side_effect=snapshot), \
             patch.object(m, "ctl", side_effect=stop_failure):
            with self.assertRaisesRegex(TelyxError, "tunnel_supervisor_failed"):
                op.edit_registry(lambda registry: None)
        self.assertEqual((m.state / "config.json").read_bytes(), before)
        self.assertEqual(m.running, {m.core_unit, m.tunnel_unit})

    def test_registry_saved_with_warning_if_managed_tunnel_restore_fails(self):
        m = self.manager
        m.configure_fixture()
        t, _ = scripted("")
        op = Operator(self.state, t, invoke=Mock(side_effect=AssertionError("no Core calls")),
                      tunnel_manager=m)
        def snapshot():
            op.running = m.core_unit in m.running
        m.poll_ok, m.poll_code = False, 403
        with patch.object(op, "snapshot", side_effect=snapshot):
            op.edit_registry(lambda registry: None)
        self.assertEqual(op.notice[1], "warning")
        self.assertIn("Registry saved, but tunnel restoration is incomplete", op.notice[0])
        self.assertTrue(m.core_unit in m.running)

    def test_removal_recovers_each_interrupted_cleanup_step(self):
        for stage in ("first-unit", "second-unit", "daemon-reload", "key", "settings"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory(prefix="telyx-removal-") as tmp:
                m = SimulatedManager(Path(tmp))
                private_write(m.state / "config.json", {"accounts": {}})
                m.configure_fixture()
                key = m.root / m.load()["key_file"]
                preserved = [m.state / "config.json", m.state / "other.session",
                             m.state / "journal.sqlite3", m.root / ("key-" + "f" * 32),
                             m.unit_dir / "unrelated.service", m.binary]
                for path in preserved[1:-1]:
                    atomic_write(path, b"unrelated fixture bytes")
                snapshots = {path: path.read_bytes() for path in preserved}
                m.running.add("unrelated.service")
                m.enabled.add("unrelated.service")
                target = {"first-unit": m.unit_dir / m.tunnel_unit,
                          "second-unit": m.unit_dir / m.core_unit,
                          "key": key, "settings": m.settings}.get(stage)
                unlink, ctl, observe = Path.unlink, m.ctl, m.service_state
                def interrupt(path, *args, **kwargs):
                    unlink(path, *args, **kwargs)
                    if path == target:
                        raise KeyboardInterrupt()
                def fail_reload(*args, **kwargs):
                    result = ctl(*args, **kwargs)
                    if stage == "daemon-reload" and args == ("daemon-reload",):
                        raise TelyxError("tunnel_supervisor_failed", stage="systemd")
                    return result
                with patch.object(Path, "unlink", interrupt), patch.object(m, "ctl", side_effect=fail_reload):
                    with self.assertRaises(TelyxError if stage == "daemon-reload" else KeyboardInterrupt):
                        m.action("remove")
                self.assertTrue(m.recovery_required())
                record = json.loads(m.pending.read_text())
                self.assertEqual(record["operation"], "remove")
                self.assertEqual(record["configuration"]["key_file"], key.name)
                self.assertNotIn("synthetic-test-key", m.pending.read_text())
                self.assertEqual(m.action("status")["error"]["kind"], "tunnel_removal_recovery_required")
                # Reopen the real manager with only its supervisor boundary
                # simulated; no in-memory transaction from the failed call.
                reopened = TunnelManager(m.state, unit_dir=m.unit_dir, runtime_dir=m.runtime_dir)
                with patch.object(reopened, "ctl", side_effect=ctl), \
                     patch.object(reopened, "service_state", side_effect=observe):
                    if stage == "settings":
                        t, out = scripted("9\n2\n1\n\n0\n0\n")
                        op = Operator(m.state, t, invoke=Mock(side_effect=AssertionError("no Core calls")),
                                      tunnel_manager=reopened)
                        self.assertEqual(op.run(), 0)
                        self.assertIn("Finish removing local tunnel configuration", out.getvalue())
                    else:
                        action = "remove" if stage in ("first-unit", "key") else "recover"
                        self.assertEqual(self.cli(action, reopened),
                                         (0, {"ok": True, "configured": False}))
                    before = len(m.actions)
                    self.assertEqual(self.cli("remove", reopened),
                                     (0, {"ok": True, "configured": False}))
                    self.assertEqual(len(m.actions), before)
                self.assertFalse(m.recovery_required())
                self.assertFalse(m.configured())
                self.assertFalse(key.exists())
                self.assertEqual(set(m.unit_dir.iterdir()), {m.unit_dir / "unrelated.service"})
                self.assertEqual(m.running, {"unrelated.service"})
                self.assertEqual(m.enabled, {"unrelated.service"})
                self.assertEqual({path: path.read_bytes() for path in preserved}, snapshots)
                self.assertTrue(m.linger())

    def test_removal_filesystem_error_reports_recovery_and_retains_intent(self):
        m = self.manager
        m.configure_fixture()
        key = m.root / m.load()["key_file"]
        original = Path.unlink
        def denied(path, *args, **kwargs):
            if path == key:
                raise PermissionError(13, "synthetic filesystem rejection")
            return original(path, *args, **kwargs)
        with patch.object(Path, "unlink", denied):
            code, result = self.cli("remove")
        self.assertEqual(code, 1)
        self.assertEqual(result["error"]["kind"], "tunnel_removal_incomplete")
        self.assertEqual(result["error"]["errno"], 13)
        self.assertTrue(m.pending.exists())
        self.assertTrue(key.exists())
        self.assertEqual(self.cli("recover"), (0, {"ok": True, "configured": False}))

    def test_removal_recovery_refuses_conflicts_without_touching_remaining_files(self):
        m = self.manager
        m.configure_fixture()
        old = m.load()
        key = m.root / old["key_file"]
        unit = m.unit_dir / m.tunnel_unit
        unlink = Path.unlink
        def interrupt(path, *args, **kwargs):
            unlink(path, *args, **kwargs)
            if path == unit:
                raise KeyboardInterrupt()
        with patch.object(Path, "unlink", interrupt), self.assertRaises(KeyboardInterrupt):
            m.action("remove")
        marker = m.pending.read_bytes()
        actions = len(m.actions)
        atomic_write(unit, b"unrelated replacement unit")
        with self.assertRaisesRegex(TelyxError, "tunnel_unit_conflict"):
            m.action("recover")
        self.assertEqual(unit.read_bytes(), b"unrelated replacement unit")
        self.assertEqual(len(m.actions), actions)
        unit.unlink()
        atomic_write(m.settings, json.dumps({**old, "tunnel_id": "another configuration"}).encode())
        with self.assertRaisesRegex(TelyxError, "tunnel_removal_recovery_conflict"):
            m.action("remove")
        self.assertEqual(len(m.actions), actions)
        self.assertEqual(m.pending.read_bytes(), marker)
        self.assertTrue(key.exists())
        self.assertTrue((m.unit_dir / m.core_unit).exists())
        atomic_write(m.settings, json.dumps(old).encode())
        self.assertEqual(m.action("recover"), {"ok": True, "configured": False})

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
        t, out = scripted("2\n9\n1\n\n0\n0\n")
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

    def test_foreign_inherited_runtime_is_ignored(self):
        # Model the inaccessible directory left by root's runuser/su session.
        foreign = Path("/run/user/0")
        original_stat = Path.stat

        def denied(path, *args, **kwargs):
            if path == foreign:
                raise PermissionError(13, "foreign runtime")
            return original_stat(path, *args, **kwargs)

        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(foreign),
                                     "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/0/bus"}), \
             patch.object(Path, "stat", denied):
            manager = TunnelManager(self.state)
        self.assertEqual(manager.runtime_dir, Path("/run/user") / str(os.getuid()))
        self.assertEqual(manager.health_socket.parent.parent, manager.runtime_dir)

    def test_runtime_selection_preserves_owned_directory_and_rejects_foreign_owner(self):
        owned = self.state / "custom-runtime"
        owned.mkdir(mode=0o700)
        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(owned)}):
            self.assertEqual(TunnelManager(self.state).runtime_dir, owned)
            with patch("telyx.tunnel.os.getuid", return_value=owned.stat().st_uid + 1):
                self.assertEqual(TunnelManager(self.state).runtime_dir,
                                 Path("/run/user") / str(owned.stat().st_uid + 1))
        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": "relative-runtime"}):
            self.assertEqual(TunnelManager(self.state).runtime_dir, Path("/run/user") / str(os.getuid()))

    def test_no_manager_socket_does_not_reuse_inherited_bus(self):
        manager = TunnelManager(self.state, runtime_dir=self.state / "not-created")
        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/foreign",
                                     "DBUS_SESSION_BUS_ADDRESS": "unix:path=/foreign/bus"}), \
             patch("telyx.tunnel.subprocess.run", return_value=subprocess.CompletedProcess([], 1, b"", b"")) as run:
            manager.ctl("show-environment", check=False)
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["XDG_RUNTIME_DIR"], str(manager.runtime_dir))
        self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", env)

    def test_systemd_bus_errors_are_typed_across_native_wording(self):
        manager = TunnelManager(self.state, runtime_dir=self.state / "missing")
        for message, reason in (
            (b"Failed to connect to bus: No such file or directory", "user_bus_unavailable"),
            (b"Failed to connect to user scope bus via local transport", "user_bus_unavailable"),
            (b"Failed to connect to user scope bus: Permission denied", "permission_denied"),
        ):
            with self.subTest(message=message), patch("telyx.tunnel.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 1, b"", message)):
                with self.assertRaises(TelyxError) as failure:
                    manager.ctl("show-environment")
                self.assertEqual(failure.exception.details["kind"], "tunnel_supervisor_failed")
                self.assertEqual(failure.exception.details["reason"], reason)

    def test_unavailable_user_manager_and_unit_directory_keep_typed_evidence(self):
        manager = TunnelManager(self.state, runtime_dir=self.state / "missing")
        with patch.object(manager, "ctl", return_value=subprocess.CompletedProcess(
                [], 1, b"", b"Failed to connect to user scope bus via local transport")):
            with self.assertRaises(TelyxError) as failure:
                manager.service_state(manager.core_unit)
            self.assertEqual(failure.exception.details["kind"], "tunnel_supervisor_unavailable")
            self.assertEqual(failure.exception.details["stage"], "systemd_status")
            self.assertEqual(failure.exception.details["reason"], "user_bus_unavailable")
        with patch("telyx.managed_units.exists", side_effect=PermissionError(13, "private path")):
            with self.assertRaises(TelyxError) as failure:
                manager.verify_units()
            self.assertEqual(failure.exception.details["kind"], "tunnel_supervisor_unavailable")
            self.assertEqual(failure.exception.details["stage"], "unit_validation")
            self.assertEqual(failure.exception.details["reason"], "unit_access_failed")
            self.assertEqual(failure.exception.details["errno"], 13)

    def test_runtime_socket_probe_permission_error_is_typed(self):
        manager = TunnelManager(self.state, runtime_dir=self.state / "denied")
        with patch.object(Path, "exists", side_effect=PermissionError(13, "private path")), \
             patch("telyx.tunnel.subprocess.run") as run:
            with self.assertRaises(TelyxError) as failure:
                manager.ctl("show-environment")
        self.assertEqual(failure.exception.details["kind"], "tunnel_supervisor_unavailable")
        self.assertEqual(failure.exception.details["stage"], "systemd")
        self.assertEqual(failure.exception.details["errno"], 13)
        run.assert_not_called()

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
