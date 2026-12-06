# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Portable local policy without state, authority or credential transfer."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from telyx.config import (FileLease, RetentionConfig, TelyxError, export_settings,
                          import_settings, load_config)
from fixture_core import config, private_write


class PortableSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir(mode=0o700)
        config(self.source)
        self.destination = self.root / "destination"
        self.destination.mkdir(mode=0o700)
        config(self.destination)
        self.settings = self.root / "settings.json"

    def cli(self, state, action, *options):
        result = subprocess.run([sys.executable, "-B", "-m", "telyx.cli", "--state",
            str(state), "backup", action, str(self.settings), *options],
            capture_output=True, text=True)
        self.assertEqual(result.stderr, "", result.stderr)
        return result.returncode, json.loads(result.stdout)

    def test_default_export_and_fresh_import_through_cli(self):
        expected = {"retention": RetentionConfig().model_dump()}
        before = (self.source / "config.json").read_bytes()
        self.assertEqual(self.cli(self.source, "export-settings", "--json"),
                         (0, {"ok": True, "result": expected}))
        self.assertEqual(json.loads(self.settings.read_text()), expected)
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.source / "config.json").read_bytes(), before)
        fresh = self.root / "fresh" / "state"
        self.assertEqual(self.cli(fresh, "import-settings"), (0, {"ok": True, "result": expected}))
        self.assertEqual(load_config(fresh / "config.json").registry_data(),
                         {"accounts": {}, **expected})
        self.assertEqual({p.name for p in fresh.iterdir()}, {"config.json", "core.lock"})
        from telyx.surface import PUBLIC_METHODS
        self.assertTrue({"backup", "export_settings", "import_settings"}.isdisjoint(PUBLIC_METHODS))

    def test_custom_null_roundtrip_preserves_existing_local_state(self):
        source_config = load_config(self.source / "config.json").registry_data()
        source_config["retention"] = {"events_days": None, "operations_days": 120,
            "scenarios_days": 14, "artifacts_days": 7, "message_peers_days": None}
        private_write(self.source / "config.json", source_config)
        data = load_config(self.destination / "config.json").registry_data()
        data["accounts"]["alice"]["user_id"] = 101
        data["accounts"]["alice"]["ai_access"] = {"mode": "read_only"}
        data["accounts"]["alice"]["targets"]["probe"].update(
            token_file="local-token", webhook_secret_file="local-webhook-secret")
        data["backend_hooks"] = {"evidence": {"kind": "json_file", "network": "main",
            "account": "alice", "target": "probe", "path": "backend.json"}}
        data["retention"] = {"events_days": 1}
        private_write(self.destination / "config.json", data)
        for name in ("local-token", "local-webhook-secret", "backend.json", "journal.sqlite3", "artifact"):
            p = self.destination / name
            p.write_bytes(b"synthetic local content")
            p.chmod(0o600)
        before = {p.name: (p.read_bytes(), p.stat().st_ino, p.stat().st_mode)
                  for p in self.destination.iterdir() if p.name != "config.json"}
        original = load_config(self.destination / "config.json").registry_data()
        expected = {"retention": source_config["retention"]}
        self.assertEqual(export_settings(self.source, self.settings), {"ok": True, "result": expected})
        self.assertEqual(json.loads(self.settings.read_text()), expected)
        for _ in range(2):
            self.assertEqual(import_settings(self.destination, self.settings), {"ok": True, "result": expected})
            self.assertEqual(load_config(self.destination / "config.json").registry_data(),
                             {**original, **expected})
            after = {p.name: (p.read_bytes(), p.stat().st_ino, p.stat().st_mode)
                     for p in self.destination.iterdir() if p.name not in ("config.json", "core.lock")}
            self.assertEqual(after, before)
        self.assertEqual(load_config(self.source / "config.json").registry_data(), source_config)

    def test_partial_policy_uses_existing_defaults(self):
        private_write(self.settings, {"retention": {"artifacts_days": None}})
        result = import_settings(self.destination, self.settings)
        self.assertEqual(result["result"], {"retention": RetentionConfig(artifacts_days=None).model_dump()})

    def test_invalid_settings_leave_registry_unchanged(self):
        marker = "synthetic-sensitive-value"
        before = (self.destination / "config.json").read_bytes()
        for value in ({"accounts": {"secret": marker}, "retention": {}},
                      {"retention": {"unknown": marker}}, {"retention": None},
                      {"retention": {"events_days": 0}}, {"retention": {"events_days": -1}},
                      {"retention": {"events_days": True}}, {"retention": {"events_days": "30"}}, {}):
            with self.subTest(value=value):
                private_write(self.settings, value)
                code, result = self.cli(self.destination, "import-settings", "--json")
                self.assertEqual(code, 1)
                self.assertEqual(result["error"]["kind"], "invalid_portable_settings")
                self.assertNotIn(marker, json.dumps(result))
                self.assertEqual((self.destination / "config.json").read_bytes(), before)
        self.settings.write_text("{")
        with self.assertRaisesRegex(TelyxError, "invalid_private_json"):
            import_settings(self.destination, self.settings)
        self.assertEqual((self.destination / "config.json").read_bytes(), before)

    def test_export_never_overwrites_existing_path(self):
        private_write(self.settings, {"old": True})
        config_path = self.source / "config.json"
        session_path = self.source / "alice.session"
        link = self.root / "existing-link"
        link.symlink_to(config_path)
        for path in (self.settings, config_path, session_path, link, self.destination):
            with self.subTest(path=path):
                before = path.read_bytes() if not path.is_dir() else None
                with self.assertRaisesRegex(TelyxError, "settings_destination_exists"):
                    export_settings(self.source, path)
                if before is not None:
                    self.assertEqual(path.read_bytes(), before)
        self.assertTrue(link.is_symlink())
        self.assertFalse(list(self.root.rglob(".telyx-*")))

    def test_import_respects_existing_owner_leases_and_private_input(self):
        before = (self.destination / "config.json").read_bytes()
        lease = FileLease(self.destination / "core.lock", create=True)
        try:
            # Export is a read of the atomically published registry, not a
            # full-state snapshot and does not require stopping the Core.
            self.assertTrue(export_settings(self.destination, self.settings)["ok"])
            with self.assertRaisesRegex(TelyxError, "session_owner_active"):
                import_settings(self.destination, self.settings)
        finally:
            lease.close()
        lease = FileLease(self.destination / "alice.session")
        try:
            with self.assertRaisesRegex(TelyxError, "session_owner_active"):
                import_settings(self.destination, self.settings)
        finally:
            lease.close()
        self.settings.chmod(0o644)
        with self.assertRaisesRegex(TelyxError, "private_state_permissions"):
            import_settings(self.destination, self.settings)
        self.settings.chmod(0o600)
        self.assertEqual((self.destination / "config.json").read_bytes(), before)
        self.assertTrue(import_settings(self.destination, self.settings)["ok"])
