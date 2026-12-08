# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Verify the real installed distribution rather than a source-only import."""
import importlib.metadata as metadata
from pathlib import Path
import re
import tomllib
import unittest

from telyx.surface import runtime_identity


class ReleaseMetadataTests(unittest.TestCase):
    def test_installed_metadata_source_and_legal_notices(self):
        root = Path(__file__).resolve().parents[1]
        project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
        installed = metadata.distribution(project["name"])
        expected = project.get("version")
        # The optimized lane recognizes ordinary static release versions.
        # Other valid PEP 440 spellings may be normalized by the backend.
        if isinstance(expected, str) and re.fullmatch(
                r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", expected):
            self.assertEqual(installed.version, expected)
        self.assertEqual(runtime_identity()["version"], installed.version)
        self.assertEqual(installed.metadata["License-Expression"], project["license"])
        self.assertIn("Repository, " + project["urls"]["Repository"],
                      installed.metadata.get_all("Project-URL"))
        for name in ("LICENSE", "NOTICE"):
            files = [f for f in installed.files or () if f.name == name and ".dist-info/" in f.as_posix()]
            self.assertEqual(len(files), 1, name)
            self.assertEqual(installed.locate_file(files[0]).read_bytes(), (root / name).read_bytes())
        entry = installed.entry_points.select(group="console_scripts", name="telyx")
        self.assertEqual([e.value for e in entry], [project["scripts"]["telyx"]])
        source = root / "src/telyx"
        package = Path(installed.locate_file("telyx"))
        paths = {p.relative_to(source) for p in source.rglob("*.py")}
        self.assertEqual(paths, {p.relative_to(package) for p in package.rglob("*.py")})
        for path in sorted(paths):
            self.assertEqual((source / path).read_bytes(), (package / path).read_bytes(), str(path))
