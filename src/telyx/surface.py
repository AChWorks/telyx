# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Public method discovery and exact local runtime source identity."""
import hashlib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from pydantic import TypeAdapter

from .config import TelyxError
from .models import CORE_METHODS, MethodContract
from .bot_settings import SETTINGS
from .message_content import TYPED_ENTITIES
from .provider_catalog import native_type_catalog
from .scenario import ScenarioRun, ScenarioStatus, ScenarioList, ScenarioMatrix, SCENARIO_ACTIONS


PUBLIC_METHODS = {
    "status": MethodContract(None, "Discover configured account aliases, networks and bot targets."),
    **CORE_METHODS,
    "scenario_run": MethodContract(ScenarioRun, "Execute or recover an exact declarative scenario with a stable run ID.", "scenario"),
    "scenario_matrix_run": MethodContract(ScenarioMatrix, "Run explicit fixture/scope cases through the ordinary scenario journal; recover each original run ID.", "scenario"),
    "scenario_cancel": MethodContract(ScenarioStatus,"Request cooperative cancellation of an exact run; drain in-flight effects and run explicitly declared cleanup.", "local_write"),
    "scenario_status": MethodContract(ScenarioStatus, "Inspect durable scenario progress without executing a step."),
    "scenario_list": MethodContract(ScenarioList, "Discover recorded scenario summaries with status, scope and pagination; no Telegram call."),
}


def method_schema(spec):
    return (spec.model.model_json_schema() if spec.model is not None
            else {"type": "object", "properties": {}})


def installed_version(distribution):
    try:
        return version(distribution)
    except PackageNotFoundError:
        return None


def runtime_identity():
    # Hash the actual installed/source Python package, not a guessed Git SHA
    # or transient install directory. Capture once at Core startup.
    root = Path(__file__).resolve().parent
    source = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        name = path.relative_to(root).as_posix().encode("utf-8")
        content = path.read_bytes()
        for part in (name, content):
            source.update(len(part).to_bytes(8, "big"))
            source.update(part)
    return {"version": installed_version("telyx"),
            "source_sha256": source.hexdigest(), "source_basis": "runtime_python_package",
            "telethon_version": installed_version("Telethon"), "mcp_version": installed_version("mcp")}


def describe_methods(req, runtime, *, token_reference=None, target_kind=None):
    if req.method is not None and req.method not in PUBLIC_METHODS:
        raise TelyxError("unknown_method")
    actions = []
    for name, spec in PUBLIC_METHODS.items():
        if req.method is not None and req.method != name:
            continue
        item = {"method": name, "effect": spec.effect, "scenario": spec.scenario,
                "requires_token_reference": spec.token_reference}
        if req.method is not None:
            item["description"] = spec.description
        if req.include_schema:
            item["input_schema"] = method_schema(spec)
        actions.append(item)
    result = {"runtime": runtime, "basis": "local_contract_not_provider_verification",
              "actions": actions, "scenario_actions": sorted(SCENARIO_ACTIONS)}
    if req.provider_types is not None:
        result["provider_schema"] = native_type_catalog(req.provider_types, typed_entities=TYPED_ENTITIES)
    if req.include_schema and req.method in (None, "bot_configure", "bot_inspect"):
        result["bot_settings"] = {name: {"selectors": list(spec.selectors),
            "value_schema": TypeAdapter(spec.value_type).json_schema(),
            "native_getter": spec.getter, "native_setter": spec.setter}
            for name, spec in SETTINGS.items()}
    if req.scope is not None:
        result["scope"] = req.scope.model_dump()
        result["configured_token_reference"] = token_reference
        result["configured_target_kind"] = target_kind
    return result
