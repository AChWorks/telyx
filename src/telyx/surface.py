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
from .scenario import (ScenarioRunRequest, ScenarioStatusRequest, ScenarioStatus,
                       ScenarioList, ScenarioMatrixRequest, SCENARIO_ACTIONS)


PUBLIC_METHODS = {
    "status": MethodContract(None, "List configured accounts, networks and bot targets with local aliases; configuration only."),
    **CORE_METHODS,
    "scenario_run": MethodContract(ScenarioRunRequest, "Run reusable bot tests or execute and recover an interrupted declarative scenario using its stable run ID.", "scenario"),
    "scenario_matrix_run": MethodContract(ScenarioMatrixRequest, "Run explicit fixture/scope cases through the ordinary scenario journal; recover each original run ID.", "scenario"),
    "scenario_cancel": MethodContract(ScenarioStatus,"Cancel a running scenario cooperatively by exact run ID; drain in-flight effects and run explicitly declared cleanup.", "local_write"),
    "scenario_status": MethodContract(ScenarioStatusRequest, "Inspect failed test or current scenario status by run ID, with durable step results; no execution."),
    "scenario_list": MethodContract(ScenarioList, "List recorded scenarios by status (including failed scenarios and active runs), scope and pagination; no Telegram call."),
}


class CompactSchema(GenerateJsonSchema):
    """Omit only Pydantic's automatic field titles (not explicit metadata)."""

    def field_title_should_be_set(self, schema):
        return False


def method_schema(spec):
    # Keep one canonical generated schema per model. Callers (including
    # each MCP tool registration) receive an independent mutable copy.
    return deepcopy(_discovery_schema(spec.model))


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


def _word_forms(term):
    # Whole words and ordinary plural forms, not arbitrary substrings.
    forms = {term, term + "s", term + "es"}
    for suffix in ("s", "es"):
        if term.endswith(suffix) and len(term) > len(suffix):
            forms.add(term[:-len(suffix)])
    return forms


# Read/discovery verb synonyms are fallback evidence only; never blur
# mutation verbs or identities.
_READ_WORDS = frozenset({"read", "get", "show", "list", "inspect", "check"})
# Verification can be an observation or a declared effect-bearing operation.
# Recognize the intent without making "verify" an interchangeable read synonym.
_READ_INTENT_WORDS = _READ_WORDS | {"verify"}


def _search_rank(query_words, phrase, terms, forms, effect_starts,
                 name, description, read_fallback, label):
    """Rank literal matches first; allow a read synonym only as fallback."""
    name_words = _words(name)
    # For a read-led task, an incidental mention of readback or verification
    # is not evidence for a mutation. Keep an exact name or a declared action
    # explicitly requested at the start of the task or after "and".
    guard_effect = effect_starts is not None and not read_fallback and name_words != query_words
    if guard_effect and not effect_starts:
        return None
    description_words = [word for word in _words(description) if word not in _SEARCH_NOISE]
    label_words = [word for word in _words(label) if word not in _SEARCH_NOISE] if label else []
    # Terminal labels remain searchable without obscuring the canonical action.
    if guard_effect and effect_starts.isdisjoint(description_words[:1] + label_words[:1]):
        return None
    description_words = label_words + description_words
    name_terms = set(name_words)
    searchable = name_terms | set(description_words)
    missing = {term for term in terms if forms[term].isdisjoint(searchable)}
    if missing and (not read_fallback or not missing <= _READ_WORDS or
                    (name_terms | set(description_words[:1])).isdisjoint(_READ_WORDS)):
        return None

    def phrase_at(offset):
        return len(description_words) >= offset + len(phrase) and all(
            description_words[offset+i] in forms[term] for i,term in enumerate(phrase))

    # Prefer ordered task words and directional phrases such as "as bot"
    # versus "to bot". Extra words in a specialized tool name are not
    # evidence of the more general request.
    prefix = 0
    for term, word in zip(phrase, description_words):
        if word not in forms[term]:
            break
        prefix += 1
    pairs = sum(any(x in forms[a] and y in forms[b]
                    for x,y in zip(description_words,description_words[1:]))
                for a,b in zip(phrase,phrase[1:]))

    return (bool(missing),
            name_words != query_words,
            terms != name_terms,
            not phrase_at(0),
            not any(phrase_at(i) for i in range(len(description_words))),
            -pairs, -prefix,
            -sum(not forms[term].isdisjoint(name_terms) for term in terms),
            len(name_words), name)


def search_entries(query, entries):
    """Rank (key, name, description, read_fallback, label) from canonical contracts."""
    query = query.strip()
    if query.casefold().startswith("telyx_"):
        query = query[6:]
    words = _words(query)
    phrase = [word for word in words if word not in _SEARCH_NOISE]
    terms = set(phrase) - _SEARCH_CONNECTORS
    if not terms:
        return []
    # Build query forms once, rather than recomputing plural and synonym
    # comparisons for every word of every method. Do not cache user queries.
    forms = {word: _word_forms(word) for word in phrase}
    # A coordinated action ("read and mark ...") is explicit lexical evidence,
    # not a request to execute or split a compound workflow. Other mentions of
    # action words (e.g. "read send status") do not carry that intent.
    effect_starts = None
    if phrase[0] in _READ_INTENT_WORDS:
        effect_starts = ({phrase[0]} | {following for word, following in
                         zip(phrase, phrase[1:]) if word == "and"}) - _READ_WORDS
    ranked = []
    for key, name, description, read_fallback, label in entries:
        rank = _search_rank(words, phrase, terms, forms, effect_starts,
                            name, description, read_fallback, label)
        if rank is not None:
            ranked.append((rank, key))
    if not ranked:
        return []
    ranked.sort(key=lambda item:item[0])
    relaxed = ranked[0][0][0]
    return [key for rank,key in ranked if rank[0]==relaxed]


# These three scenario primitives have no corresponding public tool.
# Their search text describes the existing runner contract.
_SCENARIO_PRIMITIVES = {
    "assert": "Assert an expected value against actual evidence.",
    "backend_assert": "Check backend state through a configured assertion hook.",
    "fixture": "Provide literal fixture data for later steps.",
}


def search_methods(query, *, scenario=False):
    """Search existing names and descriptions; no extra executable registry."""
    names = SCENARIO_ACTIONS if scenario else PUBLIC_METHODS.keys()
    return search_entries(query, (
        (name, name, PUBLIC_METHODS[name].description if name in PUBLIC_METHODS
         else _SCENARIO_PRIMITIVES.get(name, ""),
         PUBLIC_METHODS[name].effect == "read" if name in PUBLIC_METHODS else True, "")
        for name in sorted(names)))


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
            item["input_schema"] = method_schema(spec)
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
