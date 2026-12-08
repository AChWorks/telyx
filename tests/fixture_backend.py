# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared backend assertion setup and scenario payloads."""
import json
from fixture_core import private_write, SCOPE
from fixture_scenarios import step

def configure_hook(state, path="evidence.json", scope=SCOPE):
    file = state / "config.json"
    data = json.loads(file.read_text())
    data["backend_hooks"] = {"probe": {"kind": "json_file", **scope, "path": path}}
    private_write(file, data)

def assertion(correlation="challenge", *, hook="probe", path=None, equals="callback_accepted",
              scope=SCOPE, step_id="backend"):
    return step(step_id, "backend_assert", {
        "hook": hook, "correlation": correlation, "path": ["state"] if path is None else path,
        "equals": equals,
    }, scope)

def plan(run_id, *steps):
    return {"run_id": run_id, "steps": list(steps)}
