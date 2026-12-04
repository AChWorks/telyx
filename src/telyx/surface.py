# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Public method discovery and exact local runtime source identity."""
import hashlib
import re
from copy import deepcopy
from functools import cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from pydantic import TypeAdapter
from pydantic.json_schema import GenerateJsonSchema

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
    "scenario_cancel": MethodContract(ScenarioStatus,"Cancel a running scenario cooperatively by exact run ID; drain in-flight effects and run explicitly declared cleanup.", "local_write"),
    "scenario_status": MethodContract(ScenarioStatus, "Inspect failed test or current scenario status by run ID, with durable step results; no execution."),
    "scenario_list": MethodContract(ScenarioList, "Discover recorded scenario summaries with status, scope and pagination; no Telegram call."),
}


class CompactSchema(GenerateJsonSchema):
    """Omit only Pydantic's automatic field titles (not explicit metadata)."""

    def field_title_should_be_set(self, schema):
        return False


def method_schema(spec):
    return (spec.model.model_json_schema(schema_generator=CompactSchema)
            if spec.model is not None else {"type": "object", "properties": {}})


@cache
def _discovery_schema(model):
    return model.model_json_schema(schema_generator=CompactSchema) if model is not None else {"type":"object","properties":{}}


@cache
def _bot_setting_schemas():
    return {name: {"selectors": list(spec.selectors),
        "value_schema": TypeAdapter(spec.value_type).json_schema(schema_generator=CompactSchema),
        "native_getter": spec.getter, "native_setter": spec.setter}
        for name, spec in SETTINGS.items()}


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


def _words(value):
    return re.findall(r"[^\W_]+", value.casefold())


# Function words are weak lexical evidence, but retain direction and role
# in phrase ranking ("to a bot" and "as a bot" are different operations).
_SEARCH_NOISE = frozenset("a an the please i want can could would you how do me my what is".split())
_SEARCH_CONNECTORS = frozenset("to from as of for in on with by and".split())


def _term_matches(term, words):
    # Match whole words and ordinary singular/plural forms, not unrelated
    # substrings (e.g. "send" must not match "sender").
    return any(term == word or term + "s" == word or term + "es" == word
               or word + "s" == term or word + "es" == term for word in words)


def _search_rank(query_words, name, description=""):
    """Rank exact names and task phrases before incidental mentions."""
    phrase = [word for word in query_words if word not in _SEARCH_NOISE]
    terms = [word for word in phrase if word not in _SEARCH_CONNECTORS]
    name_words = _words(name)
    description_words = [word for word in _words(description) if word not in _SEARCH_NOISE]
    searchable = set(name_words) | set(description_words)
    if not terms or not all(_term_matches(term, searchable) for term in terms):
        return None

    def phrase_at(words, offset):
        return len(words) >= offset + len(phrase) and all(
            _term_matches(term, [words[offset+i]]) for i, term in enumerate(phrase))

    return (name_words != query_words,
            set(terms) != set(name_words),
            not phrase_at(description_words, 0),
            not any(phrase_at(description_words, i) for i in range(len(description_words))),
            -sum(_term_matches(term, name_words) for term in terms),
            len(name_words), name)


def search_entries(query, entries):
    """Rank (key, name, description) records without a separate search index."""
    query = query.strip()
    if query.casefold().startswith("telyx_"):
        query = query[6:]
    words = _words(query)
    ranked = []
    for key, name, description in entries:
        rank = _search_rank(words, name, description)
        if rank is not None:
            ranked.append((rank, key))
    return [key for _, key in sorted(ranked, key=lambda item: item[0])]


def search_methods(query, *, scenario=False):
    """Search existing names and descriptions; no extra executable registry."""
    names = SCENARIO_ACTIONS if scenario else PUBLIC_METHODS.keys()
    # Scenario-only primitives already have a dedicated typed runner; their
    # short explanations describe their actual behavior rather than new tools.
    primitives = {
        "assert": "Assert an expected value against actual evidence.",
        "backend_assert": "Check backend state through a configured assertion hook.",
        "fixture": "Provide literal fixture data for later steps.",
    }
    return search_entries(query, (
        (name, name, PUBLIC_METHODS[name].description if name in PUBLIC_METHODS
         else primitives.get(name, "")) for name in sorted(names)))


def describe_methods(req, runtime, *, token_reference=None, target_kind=None):
    if req.method is not None and req.method not in PUBLIC_METHODS:
        raise TelyxError("unknown_method")
    selected = ([(req.method, PUBLIC_METHODS[req.method])] if req.method is not None
                else list(PUBLIC_METHODS.items()))
    if req.query is not None:
        matches = search_methods(req.query)
        selected = [(name, PUBLIC_METHODS[name]) for name in matches
                    if req.method is None or name == req.method]
    filtered = req.method is not None or req.query is not None
    names = {name for name, _ in selected}
    actions = []
    for name, spec in selected:
        item = {"method": name, "effect": spec.effect, "scenario": spec.scenario,
                "requires_token_reference": spec.token_reference}
        if filtered:
            item["description"] = spec.description
        if req.include_schema:
            item["input_schema"] = deepcopy(_discovery_schema(spec.model))
        actions.append(item)
    scenario_actions = SCENARIO_ACTIONS
    if filtered:
        scenario_actions = SCENARIO_ACTIONS & names
        if req.method is None:
            # Scenario-only actions have no public MCP/REST method.
            scenario_actions |= set(search_methods(req.query, scenario=True)) - PUBLIC_METHODS.keys()
    result = {"runtime": runtime, "basis": "local_contract_not_provider_verification",
              "actions": actions, "scenario_actions": sorted(scenario_actions)}
    if req.provider_types is not None:
        result["provider_schema"] = native_type_catalog(req.provider_types, typed_entities=TYPED_ENTITIES)
    if req.include_schema and (not filtered or names & {"bot_configure", "bot_inspect"}):
        result["bot_settings"] = deepcopy(_bot_setting_schemas())
    if req.scope is not None:
        result["scope"] = req.scope.model_dump()
        result["configured_token_reference"] = token_reference
        result["configured_target_kind"] = target_kind
    return result
