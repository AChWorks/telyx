# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Human presentation and unchanged machine contracts, using offline fixtures."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fixture_terminal import TTY, pty_run, scripted
from telyx.cli import main
from telyx.config import TelyxError
from telyx.presentation import detail_lines, report_lines, tunnel_lines, tunnel_summary
from telyx.terminal import cell_width


def healthy():
    service = {"MainPID": "1234", "Result": "success", "ExecMainStatus": "0",
               "LoadState": "loaded", "ActiveState": "active", "SubState": "running",
               "UnitFileState": "disabled"}
    return {"ok": True, "configured": True, "core_service": service,
            "tunnel_service": {**service, "MainPID": "5678", "UnitFileState": "enabled"},
            "auto_start": True, "linger": True,
            "health": {"live": True, "ready": True, "ready_http_status": 200,
                       "control_plane": {"status": "ok", "state": "polling",
                           "poll_success_observed": True,
                           "poll_observations": {"consecutive_failures": 0,
                               "current_poll_age_seconds": 4.812345,
                               "configured_wait_seconds": 30, "effective_wait_seconds": 30,
                               "deadline_seconds": 35}},
                       "mcp": {"status": "unknown", "state": "not_observed"}},
            "basis": "local_service_and_native_health_observations"}


def text(lines):
    return "\n".join(item[0] if isinstance(item, tuple) else item for item in lines)


class PresentationTests(unittest.TestCase):
    def test_effect_semantics_and_uncertain_recovery_keep_evidence(self):
        cases=[
            ({"ok":True,"outcome":"confirmed","operation_id":"media-1",
              "result":{"basis":"native_bot_api_paid_media_acknowledgement","message_id":42}},
             "Purchase and settlement are not verified"),
            ({"ok":True,"result":{"complete":False,"items":[1,2]}}, "Partial result"),
            ({"ok":False,"outcome":"outcome_unknown","operation_id":"original-2",
              "error":{"kind":"story_edit_unconfirmed","provider_code":503}},
             "Diagnostics > Inspect operation"),
        ]
        for result,expected in cases:
            with self.subTest(expected=expected):
                original=deepcopy(result)
                lines=report_lines(result)
                rendered="\n".join(str(line) for line in lines)
                self.assertIn(expected,rendered)
                self.assertNotIn("Completed successfully.",rendered)
                self.assertEqual(original,result)
                self.assertEqual(lines[0][1],"warning")
                if "operation_id" in result:
                    self.assertIn(result["operation_id"],rendered)

    def test_tunnel_ready_is_not_hosted_mcp_proof_and_details_retained(self):
        value = healthy()
        value["extra_evidence"] = {"attempt": 0, "observed": False, "result": None}
        before = deepcopy(value)
        label, role = tunnel_summary(value)
        self.assertEqual(role, "success")
        self.assertIn("successful OpenAI polling observed", label)
        compact = text(tunnel_lines(value))
        for expected in ("Services", "Core service: Running", "Tunnel service: Running",
                         "Auto-start: Enabled", "Local readiness: Ready (HTTP 200)",
                         "Consecutive failures: 0", "MCP verification: Not observed",
                         "Core PID: 1234", "Effective poll wait: 30 s"):
            self.assertIn(expected, compact)
        self.assertNotIn("extra_evidence", compact)
        detail = text(tunnel_lines(value, verbose=True))
        for expected in ("extra_evidence:", "attempt: 0", "observed: false", "result: null",
                         "current_poll_age_seconds: 4.812345"):
            self.assertIn(expected, detail)
        self.assertEqual(value, before)

    def test_nonideal_tunnel_states_and_recovery(self):
        value = healthy()
        value["tunnel_service"].update(ActiveState="failed", SubState="failed", ExecMainStatus="3", Result="exit-code")
        self.assertNotEqual(tunnel_summary(value)[1], "success")
        output = text(tunnel_lines(value))
        self.assertIn("Tunnel service: Failed", output)
        self.assertIn("Exit status: 3", output)
        self.assertIn("Service result: exit-code", output)
        self.assertEqual(tunnel_summary({"ok": True, "configured": False})[0], "Tunnel is not configured.")
        value = healthy()
        value.update(update_pending=True, update_phase="restoring_services")
        self.assertEqual(tunnel_summary(value)[1], "warning")
        self.assertIn("Service recovery incomplete", text(tunnel_lines(value)))
        paused = {"ok": True, "update_pending": True}
        self.assertIn("Managed services paused", tunnel_summary(paused, action="update-pause")[0])
        self.assertEqual(tunnel_summary(paused)[1], "warning")
        for code in (401, 403, 404):
            with self.subTest(code=code):
                value = healthy()
                value.update(update_pending=False, local_services_restored=True,
                             connection_confirmed=False, connection_error={"kind": "tunnel_control_plane_rejected", "http_status": code})
                value["health"]["control_plane"]["poll_observations"]["http_status"] = code
                output = text(tunnel_lines(value))
                self.assertIn(f"OpenAI rejected the connection (HTTP {code})", output)
                self.assertIn("Local services restored: true", output)
                self.assertIn("Connection confirmed: false", output)
                self.assertNotIn("Ready; successful OpenAI polling observed", output)
        failed = {"ok": False, "error": {"kind": "tunnel_update_restore_incomplete", "stage": "restore",
                                        "service": {"ExecMainStatus": "7"}}}
        output = text(tunnel_lines(failed))
        self.assertIn("Code: tunnel_update_restore_incomplete", output)
        self.assertIn("ExecMainStatus: 7", output)

    def test_doctor_only_local_and_mixed_checks(self):
        value = {"ok": True, "client_version": "fixture",
                 "checks": [{"id": "profile_load", "status": "pass"},
                            {"id": "health_listener", "status": "warn"}],
                 "exit_code": 0, "basis": "local_configuration_not_remote_authentication"}
        self.assertEqual(tunnel_summary(value)[1], "warning")
        output = text(tunnel_lines(value))
        self.assertIn("profile_load: PASS", output)
        self.assertIn("health_listener: WARN", output)
        self.assertIn("not proof of remote authentication", output)

    def test_general_reports_preserve_nested_values_and_redaction(self):
        token = "123456:" + "a" * 30
        result = {"ok": True, "operation_id": "job-01",
                  "result": {"empty": [], "mapping": {}, "zero": 0, "flag": False,
                             "null": None, "text": "first\nsecond", "literal": "false",
                             "key": {"bot token: " + token: token}}}
        before = deepcopy(result)
        output = text(report_lines(result))
        for expected in ("Operation id: job-01", "empty: [] (empty list)", "mapping: {} (empty object)",
                         "zero: 0", "flag: false", "null: null", "second", 'literal: "false" (text)'):
            self.assertIn(expected, output)
        self.assertNotIn(token, output)
        self.assertEqual(result, before)
        self.assertEqual(detail_lines(""), ['"" (empty text)'])
        self.assertEqual(detail_lines([False, 0, None], "Values"),
                         ["Values (3 items):", "  [1]: false", "  [2]: 0", "  [3]: null"])

    def test_scenario_step_status_is_runner_semantics_not_raw_ok(self):
        result = {"ok": False, "run_id": "fixture-run", "status": "failed", "steps": [
            {"id": "skip", "action": "assert", "disposition": "skipped", "response": {"ok": False}},
            {"id": "expected", "action": "assert", "expectation": {"matched": True}, "response": {"ok": False}},
            {"id": "mismatch", "action": "assert", "expectation": {"matched": False}, "response": {"ok": True}},
            {"id": "uncertain", "action": "send", "response": {"ok": False, "outcome": "outcome_unknown"}},
            {"id": "unfinished", "action": "assert", "response": None},
            {"id": "pass", "action": "fixture", "response": {"ok": True}},
        ]}
        output = text(report_lines(result))
        for line in ("skip | assert | Skipped", "expected | assert | Expected error matched",
                     "mismatch | assert | Failed", "uncertain | send | Unconfirmed",
                     "unfinished | assert | Not completed", "pass | fixture | Passed"):
            self.assertIn(line, output)
        self.assertIn("Run id: fixture-run", output)
        self.assertIn("Scenario cancelled", text(report_lines({"ok": False, "status": "cancelled", "steps": []})))

    def test_scenario_lifecycle_independent_of_pass_boolean(self):
        stamp = "2026-12-06T01:00:00Z"
        unfinished = {"id": "work", "action": "send", "scope": None,
                      "started_at": stamp, "response": None, "operation_id": "original-effect-id"}
        expected = {"id": "expected", "action": "assert", "scope": None, "started_at": stamp,
                    "completed_at": stamp, "expectation": {"matched": True},
                    "response": {"ok": False, "error": {"kind": "assertion_failed"}}}
        for status, error, steps, message, color in (
                ("running", None, [unfinished], "Scenario running.", "warning"),
                ("interrupted", {"kind": "inactive_run"}, [unfinished], "Scenario interrupted.", "warning"),
                ("cancelled", {"kind": "scenario_cancelled"}, [], "Scenario cancelled.", "warning"),
                ("cancelled", None, [], "Scenario cancelled.", "warning"),
                ("failed", {"kind": "assertion_failed"}, [], "Scenario failed.", "error"),
                ("failed", None, [], "Scenario failed.", "error"),
                ("passed", None, [expected], "Scenario passed.", "success"),
                ("outcome_unknown", None, [unfinished], "Scenario outcome is not confirmed.", "warning"),
                ("future_state", None, [], "Scenario status is unknown.", "warning")):
            with self.subTest(status=status, error=error):
                result = {"ok": status == "passed", "run_id": "original-run", "status": status,
                          "created_at": stamp, "steps": steps}
                if error is not None:
                    result["error"] = error
                before = deepcopy(result)
                lines = report_lines(result)
                rendered = text(lines)
                self.assertIn(message, lines[0][0])
                self.assertEqual(lines[0][1], color)
                self.assertIn("Run id: original-run", rendered)
                self.assertIn("Status: " + status, rendered)
                self.assertNotIn("unknown_error", rendered)
                self.assertNotIn("Unknown error.", rendered)
                if error:
                    self.assertIn("Code: " + error["kind"], rendered)
                else:
                    self.assertNotIn("Code:", rendered)
                if status == "running":
                    self.assertNotIn("recover with", rendered)
                    self.assertIn("Not completed", rendered)
                    self.assertIn("original-effect-id", rendered)
                if status == "passed":
                    self.assertIn("Expected error matched", rendered)
                self.assertEqual(result, before)

    def test_pending_without_reported_error_preserves_uncertainty(self):
        result = {"ok": False, "outcome": "pending", "operation_id": "original-intent"}
        lines = report_lines(result)
        self.assertEqual(lines[0][1], "warning")
        self.assertIn("Result is not confirmed", text(lines))
        self.assertIn("Operation id: original-intent", text(lines))
        self.assertNotIn("Code:", text(lines))

    def test_tunnel_status_distinguishes_absent_unknown_and_core_transition(self):
        for state, expected in (
                ({"LoadState": "not-found", "ActiveState": "inactive"}, "Unavailable (unit not found)"),
                ({"LoadState": "loaded"}, "Unknown"),
                ({"LoadState": "loaded", "ActiveState": "future_state"}, "Unknown (future_state)")):
            with self.subTest(state=state):
                result = healthy()
                result["tunnel_service"] = state
                result["health"] = {"live": False, "ready": False}
                label, role = tunnel_summary(result)
                self.assertIn(expected, label)
                self.assertEqual(role, "warning")
                self.assertNotIn("Stopped", label)
        result = healthy()
        result["core_service"].update(ActiveState="activating", SubState="start")
        label, role = tunnel_summary(result)
        self.assertIn("Core service: Starting", label)
        self.assertNotIn("Ready;", label)
        self.assertEqual(role, "warning")
        result = healthy()
        result["core_service"].update(SubState="exited")
        label, role = tunnel_summary(result)
        self.assertIn("Core service: Active (exited)", label)
        self.assertNotIn("Ready;", label)
        self.assertEqual(role, "warning")

    def test_core_and_retention_and_diagnostic_semantics(self):
        value = {"ok": True, "accounts": {"fixture-main": {"network": "main", "targets": ["fixture-bot"],
                            "ai_access": {"mode": "full_management", "methods": None}}}}
        output = text(report_lines(value, command="status"))
        for expected in ("Accounts (1)", "fixture-main | Main Network", "fixture-bot",
                         "Configured AI access", "not a live Telegram login check"):
            self.assertIn(expected, output)
        self.assertIn("No accounts returned", text(report_lines({"ok": True, "accounts": {}}, command="status")))
        output = text(report_lines({"ok": True, "result": {"applied": False, "artifact_cleanup_held": True}},
                                   command="retention"))
        self.assertIn("No cleanup applied", output)
        self.assertIn("Artifact cleanup held", output)
        output = text(report_lines({"ok": True, "result": {"basis": "local_runtime",
                                     "connection": {"transport_connected": False}, "association": "verification_required"}}))
        self.assertIn("Transport: Not connected", output)
        self.assertIn("Identity verification required", output)
        output = text(report_lines({"ok": True, "result": {"status": "partial", "complete": False, "records": []}}))
        self.assertIn("Partial result.", output)
        self.assertEqual(report_lines({"ok": True, "result": {"complete": False}})[0][1], "warning")
        self.assertIn("    [1]: fixture-bot", text(report_lines(value, command="status")))

    def test_real_pty_narrow_no_color_and_safe_text(self):
        value = healthy()
        value["extra_evidence"] = {"text": "provider\x1b[2J\x9b31m\u202e\n" + "\u754c" * 50,
                                    "token": "123456:" + "a" * 30}
        command = [sys.executable, "-c",
                   "import json,sys; from telyx.presentation import write_cli_report; "
                   "write_cli_report(json.loads(sys.argv[1]),'tunnel',action='status',verbose=True)",
                   json.dumps(value)]
        for term, no_color in (("xterm-256color", False), ("xterm-256color", True), ("dumb", False)):
            with self.subTest(term=term, no_color=no_color):
                env = dict(os.environ, TERM=term)
                env.pop("NO_COLOR", None)
                if no_color:
                    env["NO_COLOR"] = ""
                code, out = pty_run(command, columns=44, env=env)
                self.assertEqual(code, 0, out)
                self.assertIn("MCP verification: Not observed", out)
                for unsafe in ("\x1b[2J", "\x1b[?1049", "\x9b", "\u202e", "123456:"):
                    self.assertNotIn(unsafe, out)
                self.assertEqual("\x1b[" in out, term != "dumb" and not no_color)
                plain = re.sub(r"\x1b\[[0-9;]*m", "", out)
                self.assertTrue(all(sum(map(cell_width, line)) <= 43 for line in plain.splitlines()), plain)

    def test_interactive_report_keeps_pagination_and_header(self):
        t, out = scripted("\n" * 100, tty=True, columns=42, rows=12)
        value = {"ok": True, "result": {"records": [{"id": f"entry-{i}"} for i in range(13)]}}
        with t.screen():
            self.assertTrue(t.show("Evidence", report_lines(value)))
        output = out.getvalue()
        self.assertIn("Telyx | Evidence", output)
        self.assertIn("More (", output)
        for i in range(13):
            self.assertIn(f"entry-{i}", output)
        self.assertTrue(output.endswith("\x1b[0m\x1b[?1049l"))


class CLIFormatTests(unittest.TestCase):
    def execute(self, args, *, tty=False, stdin="{}"):
        output = TTY() if tty else io.StringIO()
        errors = io.StringIO()
        with patch.object(sys, "argv", ["telyx", "--state", "/fixture", *args]), \
                patch.object(sys, "stdin", io.StringIO(stdin)), \
                patch.dict(os.environ, {"TERM": "xterm", "NO_COLOR": ""}, clear=False), \
                patch("telyx.cli.state_directory", return_value=Path("/fixture")), \
                redirect_stdout(output), redirect_stderr(errors):
            code = main()
        return code, output.getvalue(), errors.getvalue()

    def test_all_tunnel_actions_preserve_original_machine_result_and_once_only(self):
        for action in ("status", "start", "stop", "restart", "doctor", "enable",
                       "disable", "remove", "recover", "update-pause", "update-resume"):
            with self.subTest(action=action):
                result = healthy()
                if action == "doctor":
                    result = {"ok": True, "checks": [{"id": "profile_load", "status": "pass"}]}
                elif action == "update-pause":
                    result = {"ok": True, "update_pending": True}
                elif action == "remove":
                    result = {"ok": True, "configured": False}
                manager = Mock()
                manager.action.return_value = result
                with patch("telyx.tunnel.TunnelManager", return_value=manager):
                    for tty, flags in ((False, []), (True, ["--json"]), (False, ["--json"])):
                        manager.action.reset_mock()
                        code, output, error = self.execute(["tunnel", action, *flags], tty=tty)
                        self.assertEqual((code, output, error), (0, json.dumps(result, ensure_ascii=False) + "\n", ""))
                        manager.action.assert_called_once_with(action)
                    manager.action.reset_mock()
                    code, output, error = self.execute(["tunnel", action], tty=True)
                    self.assertEqual((code, error), (0, ""))
                    self.assertIn("Telyx", output)
                    self.assertIn("MCP Tunnel", output)
                    manager.action.assert_called_once_with(action)
                    code, output, error = self.execute(["tunnel", action, "--verbose"])
                    self.assertEqual((code, error), (0, ""))
                    self.assertIn("Details", output)

    def test_operator_management_modes_and_exit_codes(self):
        cases = [
            (["status"], "telyx.cli.request", AsyncMock(return_value={"ok": True, "accounts": {}})),
            (["configure", "registry.json"], "telyx.cli.configure", Mock(return_value={"ok": True, "accounts": {}})),
            (["backup", "verify", "snapshot.zip"], "telyx.backup.verify", Mock(return_value={"ok": True, "result": {"integrity_verified": True}})),
            (["backup", "export-settings", "settings.json"], "telyx.config.export_settings", Mock(return_value={"ok": True, "result": {"retention": {"events_days": None}}})),
            (["backup", "import-settings", "settings.json"], "telyx.config.import_settings", Mock(return_value={"ok": True, "result": {"retention": {"events_days": None}}})),
            (["retention"], "telyx.retention.cleanup", Mock(return_value={"ok": True, "result": {"applied": False}})),
        ]
        for args, target, fake in cases:
            with self.subTest(args=args), patch(target, fake):
                expected = fake.return_value
                code, output, error = self.execute(args)
                self.assertEqual((code, output, error), (0, json.dumps(expected, ensure_ascii=False) + "\n", ""))
                code, output, error = self.execute([*args, "--json"], tty=True)
                self.assertEqual((code, output, error), (0, json.dumps(expected, ensure_ascii=False) + "\n", ""))
                code, output, error = self.execute(args, tty=True)
                self.assertEqual((code, error), (0, ""))
                self.assertIn("Telyx", output)
        manager = Mock()
        manager.action.side_effect = TelyxError("tunnel_not_configured")
        with patch("telyx.tunnel.TunnelManager", return_value=manager):
            code, output, error = self.execute(["tunnel", "start"], tty=True)
            self.assertEqual((code, error), (1, ""))
            self.assertIn("Code: tunnel_not_configured", output)
            code, output, error = self.execute(["tunnel", "start", "--json"], tty=True)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(output), {"ok": False, "error": {"kind": "tunnel_not_configured"}})
        manager.action.side_effect = None
        manager.action.return_value = {"ok": False, "error": {"kind": "tunnel_start_failed"}}
        with patch("telyx.tunnel.TunnelManager", return_value=manager):
            code, output, _ = self.execute(["tunnel", "start"], tty=True)
            self.assertEqual(code, 1)
            self.assertIn("tunnel_start_failed", output)

    def test_unknown_optional_shape_does_not_change_success_or_repeat_action(self):
        manager = Mock()
        result = healthy()
        result["health"]["control_plane"] = ["unexpected", "future", "shape"]
        manager.action.return_value = result
        with patch("telyx.tunnel.TunnelManager", return_value=manager):
            code, output, error = self.execute(["tunnel", "start"], tty=True)
        self.assertEqual((code, error), (0, ""))
        self.assertIn("Summary unavailable for this result shape", output)
        self.assertIn("[1]: unexpected", output)
        manager.action.assert_called_once_with("start")

    def test_call_operator_call_and_poll_updates_are_json_even_on_tty(self):
        result = {"ok": True, "result": {"label": "fixture"}}
        for args in (["call", "capabilities"], ["operator-call", "account_operation"]):
            with patch("telyx.cli.request", AsyncMock(return_value=result)):
                code, output, error = self.execute(args, tty=True)
                self.assertEqual((code, output, error), (0, json.dumps(result, ensure_ascii=False) + "\n", ""))
        async def consume(_state, _options, *, follow, acknowledge, emit):
            emit({"phase": "page", "result": {"updates": []}})
            return result
        with patch("telyx.polling.consume_updates", consume):
            code, output, error = self.execute(["poll-updates", "--network", "test",
                                                "--account", "fixture", "--target", "bot"], tty=True)
        self.assertEqual((code, error), (0, ""))
        self.assertEqual([json.loads(line) for line in output.splitlines()],
                         [{"phase": "page", "result": {"updates": []}}, {"phase": "finished", **result}])

    def test_real_cli_pty_unconfigured_and_explicit_json(self):
        with tempfile.TemporaryDirectory() as state:
            command = [sys.executable, "-m", "telyx.cli", "--state", state, "tunnel", "status"]
            env = dict(os.environ, TERM="xterm", NO_COLOR="")
            code, output = pty_run(command, env=env)
            self.assertEqual(code, 0, output)
            self.assertIn("Tunnel is not configured.", output)
            self.assertNotIn("\x1b", output)
            code, output = pty_run([*command, "--json"], env=env)
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output), {"ok": True, "configured": False})


if __name__ == "__main__":
    unittest.main()
